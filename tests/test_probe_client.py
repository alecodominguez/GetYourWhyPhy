"""Client side of registered probes: passive_monitor.py sends X-Probe-Token,
where the token comes from, how `install` stores it, and what the monitor does
when the server refuses it. Nothing here pings, runs a speed test or contacts
whyphy.app; the one end-to-end test posts to the in-process test server."""
import os
import stat
import subprocess

import pytest
from fastapi.testclient import TestClient

import WhyPhy
import passive_monitor
import server
from tests.test_probes import register_with_token
from tests.test_server_log_wifi import ON_CAMPUS, last_row
from tests.test_whyphy_client import make_result


@pytest.fixture(autouse=True)
def no_env_token(monkeypatch):
    monkeypatch.delenv(passive_monitor.PROBE_TOKEN_ENV, raising=False)


@pytest.fixture
def measured(monkeypatch):
    """Fake measurements so run_full_benchmark produces a real v3 payload."""
    monkeypatch.setattr(WhyPhy, "fetch_client_config", lambda: None)
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: make_result())
    monkeypatch.setattr(WhyPhy, "measure_ping_stats", lambda *a, **k: (3.0, 0.5))
    monkeypatch.setattr(WhyPhy, "measure_gateway_stats", lambda *a, **k: (None, None))
    monkeypatch.setattr(WhyPhy, "get_signal_info", lambda: ("UAWiFi", "80%", "aa:bb:cc:dd:ee:ff"))
    monkeypatch.setattr(passive_monitor.device_profile, "get_device_profile",
                        lambda: {"os": "Linux", "wifi_standard": "Wi-Fi 6"})


@pytest.fixture
def to_test_server(monkeypatch):
    """Route WhyPhy's requests.post to the in-process server, as a campus client."""
    api = TestClient(server.app, client=ON_CAMPUS)

    def post(url, json, timeout, headers=None):
        assert url == f"{WhyPhy.SERVER_BASE}/log-wifi"
        return api.post("/log-wifi", json=json, headers=headers)

    monkeypatch.setattr(WhyPhy.requests, "post", post)


# --- End to end against the real /log-wifi -----------------------------------

def test_probe_benchmark_is_stored_as_probe(measured, to_test_server):
    pid, _, token = register_with_token("Main Library")
    # The client may name any building; the registration decides.
    status = passive_monitor.run_full_benchmark("Gould-Simpson", probe_token=token)
    assert status == 200
    row = last_row()
    assert (row.source, row.probe_id, row.location) == ("probe", pid, "Main Library")


def test_without_token_benchmark_stays_passive(measured, to_test_server):
    assert passive_monitor.run_full_benchmark("Main Library") == 200
    row = last_row()
    assert (row.source, row.probe_id) == ("passive", None)


def test_bad_token_returns_401_and_says_so(measured, to_test_server, capsys):
    assert passive_monitor.run_full_benchmark("Main Library", probe_token="nope") == 401
    assert "Probe token rejected" in capsys.readouterr().out


# --- Where the token comes from ------------------------------------------------

def test_no_token_anywhere_is_a_volunteer_run(tmp_path):
    assert passive_monitor.resolve_probe_settings(None, None, tmp_path / "p.json") == (None, None)
    assert passive_monitor.resolve_probe_settings(None, "Main Library", tmp_path / "p.json") == \
        (None, "Main Library")


def test_token_precedence_flag_then_env_then_file(tmp_path, monkeypatch):
    path = tmp_path / "probe.json"
    passive_monitor.save_probe_config("from-file", "Main Library", path)
    assert passive_monitor.resolve_probe_settings(None, None, path) == ("from-file", "Main Library")
    monkeypatch.setenv(passive_monitor.PROBE_TOKEN_ENV, "from-env")
    assert passive_monitor.resolve_probe_settings(None, None, path) == ("from-env", "Main Library")
    assert passive_monitor.resolve_probe_settings("from-flag", "Gould-Simpson", path) == \
        ("from-flag", "Gould-Simpson")


def test_blank_env_token_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv(passive_monitor.PROBE_TOKEN_ENV, "  ")
    assert passive_monitor.resolve_probe_settings(None, None, tmp_path / "p.json") == (None, None)


def test_corrupt_probe_file_is_treated_as_absent(tmp_path):
    path = tmp_path / "probe.json"
    path.write_text("{not json")
    assert passive_monitor.load_probe_config(path) == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_saved_token_is_owner_only_even_over_an_existing_file(tmp_path):
    path = tmp_path / "probe.json"
    path.write_text("old")
    path.chmod(0o644)
    passive_monitor.save_probe_config("secret", "Main Library", path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert passive_monitor.load_probe_config(path) == {"token": "secret", "building": "Main Library"}


# --- install / uninstall -------------------------------------------------------

class Args:
    def __init__(self, probe_token=None, building=None):
        self.probe_token, self.building = probe_token, building


@pytest.fixture
def service(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(passive_monitor, "PROBE_FILE", tmp_path / "probe.json")
    monkeypatch.setattr(passive_monitor, "_dispatch", calls.append)
    return calls


def test_install_saves_token_outside_the_service_definition(service):
    passive_monitor.cmd_install(Args("tok", "Main Library"))
    assert service == ["install"]
    assert passive_monitor.load_probe_config(passive_monitor.PROBE_FILE) == \
        {"token": "tok", "building": "Main Library"}
    # The service templates run plain `run`; the token never goes on a command line.
    for name in ("com.whyphy.monitor.plist.template", "whyphy-monitor.service.template"):
        assert "probe" not in passive_monitor._template(name).lower()


def test_install_probe_without_building_refuses(service):
    with pytest.raises(SystemExit):
        passive_monitor.cmd_install(Args("tok", None))
    assert service == [] and not passive_monitor.PROBE_FILE.exists()


def test_volunteer_install_writes_no_probe_file(service):
    passive_monitor.cmd_install(Args())
    assert service == ["install"] and not passive_monitor.PROBE_FILE.exists()


def test_install_saves_the_canonical_building(service):
    passive_monitor.cmd_install(Args("tok", "main library"))
    assert passive_monitor.load_probe_config()["building"] == "Main Library"


def test_install_refuses_an_unknown_building(service):
    with pytest.raises(SystemExit):
        passive_monitor.cmd_install(Args("tok", "Nowhere Hall"))
    assert service == [] and not passive_monitor.PROBE_FILE.exists()


def _failing_dispatch(monkeypatch, calls, error):
    def dispatch(action):
        calls.append(action)
        raise error
    monkeypatch.setattr(passive_monitor, "_dispatch", dispatch)


@pytest.mark.parametrize("error", [SystemExit(1), subprocess.CalledProcessError(1, "schtasks")])
def test_failed_install_removes_the_saved_token(service, monkeypatch, error):
    _failing_dispatch(monkeypatch, service, error)
    with pytest.raises(type(error)):
        passive_monitor.cmd_install(Args("tok", "Main Library"))
    assert service == ["install"] and not passive_monitor.PROBE_FILE.exists()


def test_failed_uninstall_still_removes_the_token(service, monkeypatch):
    passive_monitor.save_probe_config("tok", "Main Library")
    _failing_dispatch(monkeypatch, service, SystemExit(1))   # unsupported OS
    with pytest.raises(SystemExit):
        passive_monitor.cmd_uninstall(Args())
    assert not passive_monitor.PROBE_FILE.exists()


def test_uninstall_forgets_the_token(service):
    passive_monitor.cmd_install(Args("tok", "Main Library"))
    passive_monitor.cmd_uninstall(Args())
    assert service == ["install", "uninstall"] and not passive_monitor.PROBE_FILE.exists()


# --- The monitor loop in probe mode -----------------------------------------

class FakeQueue:
    def flush(self):
        return 0, 0


@pytest.fixture
def monitor_env(monkeypatch):
    monkeypatch.setattr(passive_monitor, "LocalDropQueue", FakeQueue)
    monkeypatch.setattr(passive_monitor, "_default_gateway", lambda: "192.0.2.1")
    monkeypatch.setattr(passive_monitor, "_ping_once", lambda host: True)
    runs = []
    return runs


def test_probe_mode_benchmarks_at_startup_with_token(monitor_env, monkeypatch):
    def bench(building, probe_token=None):
        monitor_env.append((building, probe_token))
        monitor.stop()          # end the loop after the first tick
        return 200
    monkeypatch.setattr(passive_monitor, "run_full_benchmark", bench)
    monitor = passive_monitor.Monitor(building_override="main library", probe_token="tok")
    monkeypatch.setattr(monitor.stop_event, "wait",
                        lambda timeout: pytest.fail("no benchmark before the first wait"))
    monitor.run()
    assert monitor_env == [("Main Library", "tok")]


def test_rejected_token_stops_the_monitor(monitor_env, monkeypatch):
    monkeypatch.setattr(passive_monitor, "run_full_benchmark", lambda b, probe_token=None: 401)
    statuses = []
    monitor = passive_monitor.Monitor(building_override="Main Library", probe_token="revoked",
                                      status_callback=lambda t, dropped=False: statuses.append(t))
    monkeypatch.setattr(monitor.stop_event, "wait",
                        lambda timeout: pytest.fail("kept running after a 401"))
    monitor.run()               # returns instead of looping forever
    assert monitor.stop_event.is_set()
    assert statuses[-1] == "probe token rejected"


def test_probe_mode_needs_a_building_and_never_prompts(monitor_env, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted"))
    monkeypatch.setattr(passive_monitor.bssid_resolver, "get_bssid",
                        lambda: pytest.fail("probe mode shouldn't look up the BSSID"))
    with pytest.raises(SystemExit, match="--building"):
        passive_monitor.Monitor(probe_token="tok").run()


def test_probe_mode_refuses_an_unknown_building(monitor_env, monkeypatch):
    monkeypatch.setattr(passive_monitor, "run_full_benchmark",
                        lambda *a, **k: pytest.fail("benchmarked for an unknown building"))
    with pytest.raises(SystemExit, match="not a recognized"):
        passive_monitor.Monitor(building_override="Nowhere Hall", probe_token="tok").run()


def test_volunteer_mode_does_not_benchmark_at_startup(monitor_env, monkeypatch):
    monkeypatch.setattr(passive_monitor, "run_full_benchmark",
                        lambda *a, **k: pytest.fail("benchmarked at startup"))
    monitor = passive_monitor.Monitor(building_override="Main Library")
    monkeypatch.setattr(monitor.stop_event, "wait", lambda timeout: monitor.stop())
    monitor.run()
