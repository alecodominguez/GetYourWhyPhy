"""passive_monitor.run_full_benchmark must use the same pipeline as the
interactive client. Everything outside the process is faked."""
import pytest

import WhyPhy
import passive_monitor
from tests.test_whyphy_client import make_result


@pytest.fixture
def fakes(monkeypatch):
    sent = []
    monkeypatch.setattr(WhyPhy, "fetch_client_config", lambda: None)
    monkeypatch.setattr(WhyPhy, "measure_ping_stats", lambda *a, **k: (3.0, 0.5))
    monkeypatch.setattr(WhyPhy, "measure_gateway_stats", lambda *a, **k: (None, None))
    monkeypatch.setattr(WhyPhy, "get_signal_info", lambda: ("UAWiFi", "80%", "aa:bb:cc:dd:ee:ff"))
    monkeypatch.setattr(passive_monitor.device_profile, "get_device_profile",
                        lambda: {"os": "macOS", "wifi_standard": "Wi-Fi 6"})
    monkeypatch.setattr(WhyPhy, "export_to_server",
                        lambda data, building, source="native", probe_token=None:
                        sent.append((data, building, source)))
    return sent


def test_skips_cleanly_when_no_server(fakes, monkeypatch):
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: None)
    passive_monitor.run_full_benchmark("Main Library")
    assert fakes == []


def test_uploads_same_payload_as_client_with_passive_source(fakes, monkeypatch):
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: make_result())
    passive_monitor.run_full_benchmark("Main Library")
    (data, building, source), = fakes
    assert (building, source) == ("Main Library", "passive")
    expected = WhyPhy.build_export(WhyPhy.collect_measurements(progress=lambda m: None),
                                   "UAWiFi", "aa:bb:cc:dd:ee:ff",
                                   {"os": "macOS", "wifi_standard": "Wi-Fi 6"})
    assert data == expected
    assert data["jitter"] == 1.2 and data["latency"] == 12.5   # from the engine
    assert data["packet_loss"] == 0.5
    assert data["server_id"] == 1234


def test_client_and_monitor_scores_match(fakes, monkeypatch):
    monkeypatch.setattr(WhyPhy, "measure_speed", lambda **k: make_result())
    passive_monitor.run_full_benchmark("Main Library")
    data = fakes[0][0]
    assert data["score"] == WhyPhy.scoring.compute_score(
        {k: data[k] for k in ("download", "upload", "latency", "jitter", "packet_loss")})
