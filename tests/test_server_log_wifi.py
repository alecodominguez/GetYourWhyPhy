"""/log-wifi with v2, v3 and Web Lite payloads, plus migration 5.
Uses a throwaway database (see conftest.py) and the real campus-network check."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import migrations
import server

ON_CAMPUS = ("127.0.0.1", 50000)
OFF_CAMPUS = ("8.8.8.8", 50000)

V2_PAYLOAD = {
    "location": "Main Library", "download": 120.0, "upload": 25.0, "latency": 31.0,
    "jitter": 2.5, "packet_loss": 0.0, "score": 72.0, "ssid": "UAWiFi",
    "device_os": "macOS", "device_wifi_standard": "Wi-Fi 6",
    "contributor_id": "test-contributor-1", "client_version": 2, "source": "native",
}

V3_PAYLOAD = {
    **V2_PAYLOAD, "latency": 12.5, "jitter": 1.2, "client_version": 3,
    "server_id": 1234, "server_sponsor": "Test ISP", "server_distance_km": 3.1,
    "latency_loaded_ms": 48.0, "st_ping_ms": 21.7, "engine": "speedtest-cli/2.1.3",
    "bytes_received": 50_000_000, "bytes_sent": 10_000_000, "attempts": 1,
    "gateway_jitter_ms": 0.8, "gateway_loss_pct": 0.0,
}

LITE_PAYLOAD = {
    "location": "Main Library", "download": 80.0, "upload": 15.0, "latency": 22.0,
    "jitter": 3.0, "packet_loss": 0.0, "source": "web_lite",
}


@pytest.fixture
def campus():
    return TestClient(server.app, client=ON_CAMPUS)


def last_row():
    db = server.SessionLocal()
    try:
        return db.query(server.WiFiLog).order_by(server.WiFiLog.id.desc()).first()
    finally:
        db.close()


def test_v2_payload_still_accepted(campus):
    r = campus.post("/log-wifi", json=V2_PAYLOAD)
    assert r.status_code == 200, r.text
    row = last_row()
    assert row.latency == 31.0 and row.latency_method == "st_http_half"
    assert row.server_id is None and row.engine is None and row.st_ping_ms is None


def test_v3_payload_stores_metadata(campus):
    r = campus.post("/log-wifi", json=V3_PAYLOAD)
    assert r.status_code == 200, r.text
    row = last_row()
    assert row.latency_method == "tcp_connect_median"
    assert (row.server_id, row.server_sponsor, row.server_distance_km) == (1234, "Test ISP", 3.1)
    assert (row.latency_loaded_ms, row.st_ping_ms) == (48.0, 21.7)
    assert row.engine == "speedtest-cli/2.1.3"
    assert (row.gateway_jitter_ms, row.gateway_loss_pct) == (0.8, 0.0)


def test_web_lite_payload_labelled_browser_fetch(campus):
    r = campus.post("/log-wifi", json=LITE_PAYLOAD)
    assert r.status_code == 200, r.text
    assert last_row().latency_method == "browser_fetch_mean"


@pytest.mark.parametrize("field,value", [
    ("latency_loaded_ms", 10_000), ("latency_loaded_ms", 0),
    ("st_ping_ms", 1_800_000.0), ("gateway_loss_pct", 101), ("server_distance_km", -1),
])
def test_implausible_metadata_rejected(campus, field, value):
    r = campus.post("/log-wifi", json={**V3_PAYLOAD, field: value})
    assert r.status_code == 422


def test_off_campus_still_403():
    r = TestClient(server.app, client=OFF_CAMPUS).post("/log-wifi", json=V3_PAYLOAD)
    assert r.status_code == 403


def test_migration_5_is_idempotent_and_keeps_latency():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, source VARCHAR, "
                 "client_version INTEGER, latency FLOAT)")
    conn.executemany("INSERT INTO wifi_logs (source, client_version, latency) VALUES (?, ?, ?)", [
        ("native", None, 35.2), ("native", 2, 31.0), ("passive", 2, 28.4),
        ("web_lite", None, 22.0), ("native", 3, 12.5)])
    quiet = lambda *a: None
    first = migrations._migration_5_speed_metadata(conn, None, quiet)
    second = migrations._migration_5_speed_metadata(conn, None, quiet)
    assert first["rows_labelled"] == 5 and second["rows_labelled"] == 0
    rows = conn.execute("SELECT latency, latency_method FROM wifi_logs ORDER BY id").fetchall()
    assert rows == [(35.2, "st_http_half"), (31.0, "st_http_half"), (28.4, "st_http_half"),
                    (22.0, "browser_fetch_mean"), (12.5, "tcp_connect_median")]


def test_server_and_backfill_agree_on_latency_method():
    # latency_method_for() labels new rows; the migration labels old ones.
    cases = [("native", None), ("native", 2), ("passive", 2), ("web_lite", None),
             ("native", 3), ("passive", 3)]
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, source VARCHAR, "
                 "client_version INTEGER, latency_method VARCHAR)")
    conn.executemany("INSERT INTO wifi_logs (source, client_version) VALUES (?, ?)", cases)
    conn.execute(migrations.LATENCY_METHOD_BACKFILL)
    backfilled = [r[0] for r in conn.execute("SELECT latency_method FROM wifi_logs ORDER BY id")]
    live = [server.latency_method_for(server.WiFiData(**{**LITE_PAYLOAD, "source": s,
                                                         "client_version": v}))
            for s, v in cases]
    assert backfilled == live


def test_dry_run_with_several_pending_migrations_changes_nothing(tmp_path):
    # Migration 6 reads a column migration 5 adds; a dry run must still work.
    db = tmp_path / "pre_v5.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                 "description TEXT, applied_at TEXT)")
    conn.executemany("INSERT INTO schema_migrations VALUES (?, 'old', 'x')", [(1,), (2,), (3,), (4,)])
    conn.execute("""CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, source VARCHAR,
        client_version INTEGER, download FLOAT, upload FLOAT, latency FLOAT, jitter FLOAT,
        packet_loss FLOAT, jitter_valid BOOLEAN, packet_loss_valid BOOLEAN,
        device_wifi_standard VARCHAR, score FLOAT, score_adjusted FLOAT)""")
    conn.execute("INSERT INTO wifi_logs (source, client_version, download, upload, latency, score) "
                 "VALUES ('native', 2, 100, 20, 30, 70)")
    conn.commit()
    conn.close()
    results = migrations.upgrade(str(db), dry_run=True, log=lambda *a: None)
    assert set(results) == {v for v, _, _ in migrations.MIGRATIONS if v >= 5}
    conn = sqlite3.connect(db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wifi_logs)")}
    assert "latency_method" not in cols and "score_legacy" not in cols
    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4
    assert not list(tmp_path.glob("*.bak"))              # dry run makes no backup
