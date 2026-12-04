"""Offline tests for WhyPhy.py's main flow. Every network call is faked:
nothing here runs a speed test, pings, or posts to whyphy.app."""
import pytest

import WhyPhy
import speed_engine


def make_result(**overrides):
    fields = dict(
        download_mbps=250.0, upload_mbps=40.0, latency_ms=12.5, jitter_ms=1.2,
        latency_loaded_ms=48.0, st_ping_ms=21.7, server_id=1234,
        server_sponsor="Test ISP", server_name="Tucson, AZ", server_distance_km=3.1,
        bytes_received=50_000_000, bytes_sent=10_000_000, attempts=1, duration_s=25.0,
    )
    fields.update(overrides)
    return speed_engine.SpeedResult(**fields)


@pytest.fixture
def client(monkeypatch):
    """Fake every outside call; record prompts and exports."""
    state = {"prompts": [], "exports": [], "answers": ["Main Library", ""]}

    def fake_input(prompt=""):
        state["prompts"].append(prompt)
        if not state["answers"]:
            raise EOFError
        return state["answers"].pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(WhyPhy, "fetch_client_config", lambda: None)
    monkeypatch.setattr(WhyPhy, "get_signal_info", lambda: ("UAWiFi", "80%", "aa:bb:cc:dd:ee:ff"))
    monkeypatch.setattr(WhyPhy.bssid_resolver, "resolve_building", lambda bssid: None)
    monkeypatch.setattr(WhyPhy, "measure_ping_stats", lambda *a, **k: (3.0, 0.5))
    monkeypatch.setattr(WhyPhy, "measure_gateway_stats", lambda *a, **k: (0.8, 0.0))
    monkeypatch.setattr(WhyPhy.device_profile, "get_device_profile",
                        lambda: {"os": "macOS", "wifi_standard": "Wi-Fi 6"})
    monkeypatch.setattr(WhyPhy, "export_to_server",
                        lambda data, building, source="native": state["exports"].append((data, building)))
    return state


def enter_prompt_reached(state):
    return any("Press Enter to close" in p for p in state["prompts"])


def test_success_exports_engine_latency_and_metadata(client, monkeypatch, capsys):
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: make_result())
    WhyPhy.main()
    (data, building), = client["exports"]
    assert building == "Main Library"
    assert data["latency"] == 12.5                     # engine RTT, not st_ping_ms
    for field in WhyPhy.SPEED_META_FIELDS:
        assert field in data
    assert data["st_ping_ms"] == 21.7 and data["server_id"] == 1234
    assert data["jitter"] == 1.2                       # engine jitter, not the 8.8.8.8 ping's 3.0
    assert data["packet_loss"] == 0.5                  # from the 8.8.8.8 ping
    assert (data["gateway_jitter_ms"], data["gateway_loss_pct"]) == (0.8, 0.0)
    out = capsys.readouterr().out
    assert "Latency under load" in out and "48.0 ms" in out
    assert enter_prompt_reached(client)


def test_no_server_prints_message_skips_upload_and_waits(client, monkeypatch, capsys):
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: None)
    WhyPhy.main()
    assert client["exports"] == []
    assert "Couldn't reach a speed test server" in capsys.readouterr().out
    assert enter_prompt_reached(client)


def test_unexpected_error_keeps_window_open(client, monkeypatch, capsys):
    def boom(**k):
        raise RuntimeError("wifi went away")
    monkeypatch.setattr(WhyPhy, "measure_speed", boom)
    WhyPhy.main()
    out = capsys.readouterr().out
    assert "Something went wrong" in out and "RuntimeError" in out
    assert "Traceback" not in out
    assert client["exports"] == []
    assert enter_prompt_reached(client)


def test_closed_stdin_does_not_raise(client, monkeypatch):
    # A PyInstaller smoke test with stdin closed (./dist/WhyPhy < /dev/null)
    # hits EOF at the building prompt and again at the Enter prompt.
    client["answers"] = []
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: make_result())
    WhyPhy.main()                                       # must not raise
    assert client["exports"] == []


def test_export_payload_carries_v3_fields(monkeypatch):
    sent = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"status": "success"}

    def fake_post(url, json, timeout, headers=None):
        sent.update(json)
        return FakeResponse()

    monkeypatch.setattr(WhyPhy.requests, "post", fake_post)
    monkeypatch.setattr(WhyPhy.contributor, "get_contributor_id", lambda: "test-id")
    data = {"download": 1, "upload": 1, "latency": 10, "jitter": None, "packet_loss": None,
            "score": 50, "ssid": "x", "server_id": 1234, "engine": "speedtest-cli/2.1.3"}
    WhyPhy.export_to_server(data, "Main Library")
    assert sent["client_version"] == 3
    assert sent["server_id"] == 1234 and sent["engine"] == "speedtest-cli/2.1.3"
    assert set(WhyPhy.SPEED_META_FIELDS + WhyPhy.GATEWAY_FIELDS) <= set(sent)
    assert sent["gateway_jitter_ms"] is None           # missing from data -> None


def test_gateway_that_drops_icmp_reports_none(monkeypatch):
    monkeypatch.setattr(WhyPhy.net_helpers, "default_gateway", lambda: "10.0.0.1")
    monkeypatch.setattr(WhyPhy.net_helpers, "ping_stats", lambda host, count=20: ([], 100.0))
    assert WhyPhy.measure_gateway_stats() == (None, None)


def test_no_gateway_reports_none(monkeypatch):
    monkeypatch.setattr(WhyPhy.net_helpers, "default_gateway", lambda: None)
    assert WhyPhy.measure_gateway_stats() == (None, None)


def test_ping_stats_uses_engine_jitter_definition(monkeypatch):
    monkeypatch.setattr(WhyPhy.net_helpers, "ping_stats",
                        lambda host, count=20: ([10, 12, 11, 30, 11], 0.0))
    assert WhyPhy.measure_ping_stats() == (10.25, 0.0)
    assert WhyPhy.measure_jitter() == 10.25 and WhyPhy.measure_packet_loss() == 0.0


# --- /client-config (Slice 7) ------------------------------------------------
def test_pinned_ids_from_config_reach_the_engine(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(WhyPhy, "fetch_client_config",
                        lambda: {"preferred_server_ids": [111, 222], "min_client_version": 3})
    def fake_run(preferred_ids=None, **k):
        seen["ids"] = preferred_ids
        return make_result()
    monkeypatch.setattr(WhyPhy.speed_engine, "run_speedtest", fake_run)
    WhyPhy.main()
    assert seen["ids"] == [111, 222]
    assert len(client["exports"]) == 1


def test_config_unreachable_falls_back_to_engine_default(client, monkeypatch):
    seen = {}
    def fake_run(preferred_ids=None, **k):
        seen["ids"] = preferred_ids
        return make_result()
    monkeypatch.setattr(WhyPhy.speed_engine, "run_speedtest", fake_run)
    WhyPhy.main()                                   # fixture: fetch_client_config -> None
    assert seen["ids"] is None                      # engine uses PREFERRED_SERVER_IDS


def test_fetch_client_config_times_out_quietly(monkeypatch):
    calls = {}
    def slow_get(url, timeout):
        calls["url"], calls["timeout"] = url, timeout
        raise WhyPhy.requests.exceptions.Timeout()
    monkeypatch.setattr(WhyPhy.requests, "get", slow_get)
    assert WhyPhy.fetch_client_config() is None
    assert calls == {"url": "https://whyphy.app/client-config", "timeout": 3}


def test_newer_client_notice_and_bad_ids():
    logs = []
    assert WhyPhy.preferred_server_ids({"preferred_server_ids": [], "min_client_version": 99},
                                       log=logs.append) == []
    assert "newer WhyPhy" in logs[0]
    assert WhyPhy.preferred_server_ids({"preferred_server_ids": "1234"}, log=logs.append) is None
    assert WhyPhy.preferred_server_ids(None) is None
