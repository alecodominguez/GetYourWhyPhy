"""Tests for speed_engine.py.

speedtest.Speedtest is replaced by a scripted fake, so nothing here touches the
network. The test server's "host" points at a local TCP listener, so the real
TCP-connect RTT code in speed_engine runs against 127.0.0.1.
"""
import socket
import threading
import warnings

import pytest
import speedtest

import speed_engine


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def tcp_server():
    """A local listener that accepts and immediately closes connections."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(128)
    srv.settimeout(0.2)
    stop = threading.Event()

    def accept_loop():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
                conn.close()
            except OSError:
                continue

    t = threading.Thread(target=accept_loop, daemon=True)
    t.start()
    yield srv.getsockname()[1]
    stop.set()
    t.join(timeout=1)
    srv.close()


@pytest.fixture
def sleeps(monkeypatch):
    """Skip backoff delays (>= 1 s) and record them; keep short sleeps short."""
    real_sleep = speed_engine.time.sleep
    recorded = []

    def fake_sleep(seconds):
        if seconds >= 1:
            recorded.append(seconds)
        else:
            real_sleep(min(seconds, 0.001))

    monkeypatch.setattr(speed_engine.time, "sleep", fake_sleep)
    return recorded


class Script:
    """Per-attempt behaviour for FakeSpeedtest, plus a call log."""

    def __init__(self, port, attempts=None, missing_ids=False):
        self.port = port
        self.attempts = attempts or [{}]   # one dict per Speedtest() instance
        self.missing_ids = missing_ids
        self.instances = 0
        self.get_servers_calls = []
        self.download_calls = 0
        self.upload_calls = 0

    def behaviour(self, n):
        return self.attempts[min(n, len(self.attempts) - 1)]


@pytest.fixture
def fake_speedtest(monkeypatch, tcp_server):
    """Install a FakeSpeedtest driven by a Script; returns a factory for scripts."""
    holder = {}

    class FakeResults:
        ping = download = upload = 0
        bytes_received = bytes_sent = 0

    class FakeSpeedtest:
        def __init__(self, secure=False, timeout=10, shutdown_event=None, **_):
            script = holder["script"]
            self.n = script.instances
            script.instances += 1
            self.b = script.behaviour(self.n)
            self.shutdown = shutdown_event
            self.results = FakeResults()
            if self.b.get("config_error"):
                raise speedtest.ConfigRetrievalError("HTTP Error 403: Forbidden")

        def get_servers(self, servers=None, exclude=None):
            script = holder["script"]
            script.get_servers_calls.append(servers)
            # Real speedtest-cli 2.1.3 converts the caller's list in place.
            for i, s in enumerate(servers or []):
                servers[i] = int(s)
            if servers and script.missing_ids:
                raise speedtest.NoMatchedServers()
            return {}

        def get_closest_servers(self, limit=5):
            return []

        def get_best_server(self, servers=None):
            if self.b.get("best_error"):
                raise self.b["best_error"]
            self.results.ping = self.b.get("ping", 42.0)
            return {"id": "1234", "host": f"127.0.0.1:{holder['script'].port}",
                    "sponsor": "Test ISP", "name": "Tucson, AZ", "d": 3.14159}

        def download(self, callback=None, threads=None):
            holder["script"].download_calls += 1
            if self.b.get("hang_download"):
                # Behave like speedtest-cli: transfers stop once shutdown is set.
                self.shutdown.wait(5)
            self.results.download = 250e6
            self.results.bytes_received = 50_000_000
            return self.results.download

        def upload(self, callback=None, pre_allocate=True, threads=None):
            holder["script"].upload_calls += 1
            self.results.upload = 40e6
            self.results.bytes_sent = 10_000_000
            return self.results.upload

    monkeypatch.setattr(speed_engine.speedtest, "Speedtest", FakeSpeedtest)
    monkeypatch.setattr(speed_engine, "IDLE_GAP_S", 0.001)

    def make(**kwargs):
        holder["script"] = Script(tcp_server, **kwargs)
        return holder["script"]

    return make


def quiet(*_args, **_kwargs):
    pass


# ---------------------------------------------------------------------------
# The cases from the plan
# ---------------------------------------------------------------------------
def test_success(fake_speedtest, sleeps):
    script = fake_speedtest()
    r = speed_engine.run_speedtest(preferred_ids=[], log=quiet)
    assert r is not None
    assert (r.download_mbps, r.upload_mbps) == (250.0, 40.0)
    assert r.server_id == 1234 and r.server_sponsor == "Test ISP"
    assert r.server_distance_km == 3.1
    assert r.st_ping_ms == 42.0
    assert 0 < r.latency_ms < 1000          # real TCP connect to 127.0.0.1
    assert r.jitter_ms is not None
    assert r.attempts == 1
    assert r.engine.startswith("speedtest-cli/")
    assert script.get_servers_calls == [None]
    assert sleeps == []


def test_pinned_ids_missing_falls_back_to_auto_select(fake_speedtest, sleeps):
    script = fake_speedtest(missing_ids=True)
    r = speed_engine.run_speedtest(preferred_ids=[999], log=quiet)
    assert r is not None and r.attempts == 1
    assert script.get_servers_calls == [[999], None]


def test_config_error_then_success_on_retry(fake_speedtest, sleeps):
    fake_speedtest(attempts=[{"config_error": True}, {}])
    logs = []
    r = speed_engine.run_speedtest(preferred_ids=[], log=logs.append)
    assert r is not None
    assert r.attempts == 2
    assert sleeps == [2]
    assert "ConfigRetrievalError" in logs[0]


def test_ping_sentinel_gives_none_without_running_download(fake_speedtest, sleeps):
    script = fake_speedtest(attempts=[{"ping": 1_800_000.0}])
    r = speed_engine.run_speedtest(preferred_ids=[], retries=2, log=quiet)
    assert r is None
    assert script.instances == 3            # first try + 2 retries
    assert script.download_calls == 0
    assert script.upload_calls == 0
    assert sleeps == [2, 4]


def test_deadline_discards_partial_result(fake_speedtest, sleeps):
    script = fake_speedtest(attempts=[{"hang_download": True}])
    logs = []
    r = speed_engine.run_speedtest(preferred_ids=[], retries=0, deadline_s=0.3, log=logs.append)
    assert r is None
    assert script.download_calls == 1
    assert "deadline" in logs[0]


def test_jitter_is_mean_absolute_consecutive_difference():
    assert speed_engine.jitter_ms([10, 12, 11, 30, 11]) == 10.25
    assert speed_engine.jitter_ms([5.0]) is None
    assert speed_engine.jitter_ms([]) is None


# ---------------------------------------------------------------------------
# Regressions for problems found while reviewing speed_engine.py
# ---------------------------------------------------------------------------
def test_loaded_sampler_does_not_shadow_thread_stop():
    # On Python <= 3.12 (the Windows build uses 3.12) Thread.join() calls the
    # private method self._stop(); an Event stored there makes join() raise
    # "'Event' object is not callable".
    sampler = speed_engine._LoadedSampler(socket.AF_INET, ("127.0.0.1", 9))
    assert "_stop" not in vars(sampler)


def test_unexpected_exception_returns_none_instead_of_raising(fake_speedtest, sleeps):
    fake_speedtest(attempts=[{"best_error": KeyError("host")}])
    logs = []
    r = speed_engine.run_speedtest(preferred_ids=[], log=logs.append)
    assert r is None
    assert "KeyError" in logs[0]


def test_total_budget_stops_retries(fake_speedtest, sleeps, monkeypatch):
    # A fake clock that each failed attempt pushes forward by 140 s.
    clock = {"t": 0.0}
    monkeypatch.setattr(speed_engine, "_now", lambda: clock["t"])
    script = fake_speedtest(attempts=[{"ping": 1_800_000.0}])
    real_attempt = speed_engine._attempt

    def slow_attempt(*args, **kwargs):
        clock["t"] += 140
        return real_attempt(*args, **kwargs)

    monkeypatch.setattr(speed_engine, "_attempt", slow_attempt)
    r = speed_engine.run_speedtest(preferred_ids=[], retries=5, total_budget_s=150, log=quiet)
    assert r is None
    assert script.instances == 1            # 140 s used + 2 s backoff leaves 8 s < MIN_ATTEMPT_S


def test_callers_server_id_list_is_not_mutated(fake_speedtest, sleeps):
    fake_speedtest()
    ids = ["1234"]
    speed_engine.run_speedtest(preferred_ids=ids, log=quiet)
    assert ids == ["1234"]


def test_shutdown_event_isset_has_no_deprecation_warning():
    ev = speed_engine._ShutdownEvent()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ev.isSet() is False
        ev.set()
        assert ev.isSet() is True
