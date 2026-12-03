"""Slice 6: legacy-comparable scores keep client-v3 rows ranked fairly
against older rows. Throwaway database (conftest.py)."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import migrations
import scoring
import server
from tests.test_server_log_wifi import ON_CAMPUS, V2_PAYLOAD, V3_PAYLOAD, last_row

RAW = {"download": 150.0, "upload": 40.0, "latency": 12.5, "jitter": 1.2, "packet_loss": 0.0}


def test_older_rows_legacy_score_equals_score():
    for method in ("st_http_half", "browser_fetch_mean"):
        legacy, legacy_adj = scoring.compute_legacy_scores(RAW, method, None, "Wi-Fi 6")
        assert legacy == scoring.compute_score(RAW)
        assert legacy_adj == scoring.compute_adjusted_score(RAW, "Wi-Fi 6")


def test_v3_legacy_score_uses_st_ping_and_drops_jitter():
    legacy, _ = scoring.compute_legacy_scores(RAW, "tcp_connect_median", 31.0, "Wi-Fi 6")
    expected = scoring.compute_score({**RAW, "latency": 31.0, "jitter": None})
    assert legacy == expected
    assert legacy < scoring.compute_score(RAW)        # the inflated latency costs points


def test_v3_without_st_ping_has_no_legacy_score():
    assert scoring.compute_legacy_scores(RAW, "tcp_connect_median", None, "Wi-Fi 6") == (None, None)


@pytest.fixture
def campus():
    return TestClient(server.app, client=ON_CAMPUS)


def test_log_wifi_stores_legacy_scores(campus):
    assert campus.post("/log-wifi", json=V2_PAYLOAD).status_code == 200
    v2 = last_row()
    assert (v2.score_legacy, v2.score_adjusted_legacy) == (v2.score, v2.score_adjusted)

    assert campus.post("/log-wifi", json=V3_PAYLOAD).status_code == 200
    v3 = last_row()
    raw = {k: V3_PAYLOAD[k] for k in RAW}
    assert v3.score == scoring.compute_score(raw)     # the real score is untouched
    assert v3.score_legacy == scoring.compute_score({**raw, "latency": 21.7, "jitter": None})


def test_leaderboard_averages_legacy_scores(campus):
    building = "Global Center"
    for payload, who in ((V2_PAYLOAD, "board-test-v2"), (V3_PAYLOAD, "board-test-v3")):
        r = campus.post("/log-wifi", json={**payload, "location": building, "contributor_id": who})
        assert r.status_code == 200
    db = server.SessionLocal()
    try:
        rows = db.query(server.WiFiLog).filter(server.WiFiLog.location == building).all()
        board = [dict(r._mapping) for r in db.execute(server.LEADERBOARD_SQL)]
    finally:
        db.close()
    (stat,) = [s for s in board if s["location"] == building and s["method"] == "native"]
    assert stat["avg_score"] == pytest.approx(sum(r.score_legacy for r in rows) / len(rows))
    assert stat["avg_score"] != pytest.approx(sum(r.score for r in rows) / len(rows))


def test_dashboard_and_data_quality(campus):
    page = campus.get("/")
    assert page.status_code == 200 and "original latency method" in page.text
    dq = campus.get("/api/data-quality").json()
    assert dq["leaderboard_score"] == "legacy"
    assert {m["latency_method"] for m in dq["by_latency_method"]} >= {"st_http_half", "tcp_connect_median"}


def test_migration_6_is_idempotent_and_derived_from_raw():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, download FLOAT, upload FLOAT,
        latency FLOAT, jitter FLOAT, packet_loss FLOAT, jitter_valid BOOLEAN,
        packet_loss_valid BOOLEAN, device_wifi_standard VARCHAR, latency_method VARCHAR,
        st_ping_ms FLOAT, score FLOAT, score_adjusted FLOAT)""")
    conn.executemany("""INSERT INTO wifi_logs (download, upload, latency, jitter, packet_loss,
        jitter_valid, packet_loss_valid, device_wifi_standard, latency_method, st_ping_ms,
        score, score_adjusted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", [
        (120, 25, 31.0, 0.0, 20.0, 0, 0, "Wi-Fi 6", "st_http_half", None, 55.5, 60.1),  # older row
        (150, 40, 12.5, 1.2, 0.0, 1, 1, "Wi-Fi 6", "tcp_connect_median", 21.7, 90.0, 91.0),
        (150, 40, 12.5, 1.2, 0.0, 1, 1, "Wi-Fi 6", "tcp_connect_median", None, 90.0, 91.0),
    ])
    quiet = lambda *a: None
    first = migrations._migration_6_legacy_scores(conn, None, quiet)
    second = migrations._migration_6_legacy_scores(conn, None, quiet)
    assert first == {"legacy_scores_copied": 1, "legacy_scores_computed_v3": 1,
                     "v3_rows_without_st_ping": 1}
    assert second == {"legacy_scores_copied": 0, "legacy_scores_computed_v3": 0,
                      "v3_rows_without_st_ping": 1}
    got = [r[0] for r in conn.execute("SELECT score_legacy FROM wifi_logs ORDER BY id")]
    assert got[0] == 55.5                                # older rows: copied, never rescored
    assert conn.execute("SELECT score_adjusted_legacy FROM wifi_logs WHERE id = 1").fetchone()[0] == 60.1
    assert got[1] == scoring.compute_score({"download": 150, "upload": 40, "latency": 21.7,
                                            "packet_loss": 0.0})
    assert got[2] is None
    assert [r[0] for r in conn.execute("SELECT latency FROM wifi_logs ORDER BY id")] == [31.0, 12.5, 12.5]
