"""Registered automated probes: migration 7, manage_probes.py, /log-wifi with
X-Probe-Token, the separate leaderboard section and /admin/status health.
Uses a throwaway database (see conftest.py)."""
import sqlite3

import pytest

import manage_probes
import migrations
import server

QUIET = lambda *a: None


# --- Slice 1: schema + registration ------------------------------------------

def test_migration_7_is_idempotent_and_keeps_rows():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, source VARCHAR, score FLOAT)")
    conn.execute("INSERT INTO wifi_logs (source, score) VALUES ('native', 70)")
    first = migrations._migration_7_probes(conn, None, QUIET)
    second = migrations._migration_7_probes(conn, None, QUIET)
    assert first == {"probes_table_created": True}
    assert second == {"probes_table_created": False}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wifi_logs)")}
    assert "probe_id" in cols
    assert conn.execute("SELECT source, score, probe_id FROM wifi_logs").fetchall() == \
        [("native", 70.0, None)]
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(wifi_logs)")}
    assert "ix_wifi_logs_probe_id" in indexes


def test_migration_7_matches_the_model():
    # The migration's DDL and the SQLAlchemy model must agree on columns.
    conn = sqlite3.connect(":memory:")
    conn.execute(migrations.PROBES_DDL)
    ddl_cols = {r[1] for r in conn.execute("PRAGMA table_info(probes)")}
    assert ddl_cols == {c.name for c in server.Probe.__table__.columns}


@pytest.fixture
def probe_db(tmp_path):
    db = tmp_path / "probes.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, source VARCHAR)")
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                 "description TEXT, applied_at TEXT)")
    conn.executemany("INSERT INTO schema_migrations VALUES (?, 'old', 'x')",
                     [(v,) for v in range(1, 7)])
    conn.commit()
    migrations.upgrade(str(db), log=QUIET)
    yield conn
    conn.close()


def test_add_list_revoke(probe_db):
    building, token = manage_probes.add_probe(probe_db, "lib-2f", "main library")
    assert building == "Main Library" and len(token) >= 40
    (row,) = probe_db.execute("SELECT label, building, token_sha256, active FROM probes").fetchall()
    assert row == ("lib-2f", "Main Library", manage_probes.probe_token_sha256(token), 1)
    assert token not in str(row)                        # only the hash is stored
    assert manage_probes.list_probes(probe_db)[0][:3] == ("lib-2f", "Main Library", 1)
    assert manage_probes.revoke_probe(probe_db, "lib-2f") is True
    assert manage_probes.revoke_probe(probe_db, "lib-2f") is False   # already revoked


def test_add_rejects_unknown_building_and_duplicate_label(probe_db):
    with pytest.raises(ValueError, match="not a recognized"):
        manage_probes.add_probe(probe_db, "x", "Hogwarts")
    manage_probes.add_probe(probe_db, "dup", "Main Library")
    with pytest.raises(ValueError, match="already exists"):
        manage_probes.add_probe(probe_db, "dup", "Main Library")


def test_cli_refuses_missing_db(tmp_path):
    with pytest.raises(SystemExit):
        manage_probes.main(["--db", str(tmp_path / "nope.db"), "list"])


# --- Slice 2: /log-wifi with X-Probe-Token -------------------------------------
from datetime import timedelta                     # noqa: E402

from fastapi.testclient import TestClient          # noqa: E402

from tests.test_server_log_wifi import V3_PAYLOAD, ON_CAMPUS, OFF_CAMPUS, last_row   # noqa: E402


@pytest.fixture
def campus():
    return TestClient(server.app, client=ON_CAMPUS)


_labels = iter(range(10_000))


def register_with_token(building):
    conn = sqlite3.connect(server.DB_PATH)
    try:
        label = f"test-probe-{next(_labels)}"
        _, token = manage_probes.add_probe(conn, label, building)
        pid = conn.execute("SELECT id FROM probes WHERE label = ?", (label,)).fetchone()[0]
        return pid, label, token
    finally:
        conn.close()


def test_probe_report_uses_registered_building(campus):
    pid, label, token = register_with_token("Main Library")
    r = campus.post("/log-wifi", headers={"X-Probe-Token": token},
                    json={**V3_PAYLOAD, "location": "Global Center", "source": "passive",
                          "bssid": "AA:BB:CC:DD:EE:01"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recorded_as"] == "Main Library" and body["bssid_vote_recorded"] is False
    row = last_row()
    assert (row.source, row.probe_id, row.location) == ("probe", pid, "Main Library")
    assert row.latency_method == "tcp_connect_median"
    db = server.SessionLocal()
    try:
        assert db.get(server.Probe, pid).last_seen is not None
    finally:
        db.close()


def test_probe_may_send_an_unrecognized_location(campus):
    _, _, token = register_with_token("Main Library")
    r = campus.post("/log-wifi", headers={"X-Probe-Token": token},
                    json={**V3_PAYLOAD, "location": "somewhere"})
    assert r.status_code == 200 and r.json()["recorded_as"] == "Main Library"


@pytest.mark.parametrize("token", ["", "not-a-real-token"])
def test_bad_probe_token_is_refused_not_stored(campus, token):
    before = last_row().id if last_row() else 0
    r = campus.post("/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD)
    assert r.status_code == 401
    assert (last_row().id if last_row() else 0) == before


def test_revoked_probe_is_refused(campus):
    _, label, token = register_with_token("Main Library")
    conn = sqlite3.connect(server.DB_PATH)
    try:
        assert manage_probes.revoke_probe(conn, label)
    finally:
        conn.close()
    r = campus.post("/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD)
    assert r.status_code == 401


def test_client_cannot_claim_probe_source(campus):
    r = campus.post("/log-wifi", json={**V3_PAYLOAD, "source": "probe"})
    assert r.status_code == 422


def test_probe_still_needs_campus_network():
    _, _, token = register_with_token("Main Library")
    r = TestClient(server.app, client=OFF_CAMPUS).post(
        "/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD)
    assert r.status_code == 403


def test_reports_without_token_unchanged(campus):
    r = campus.post("/log-wifi", json={**V3_PAYLOAD, "source": "passive"})
    assert r.status_code == 200
    row = last_row()
    assert (row.source, row.probe_id) == ("passive", None)


# --- Slice 3: leaderboard + dashboard ---------------------------------------------

def board(building):
    db = server.SessionLocal()
    try:
        return {s["method"]: s for s in (dict(r._mapping) for r in db.execute(server.LEADERBOARD_SQL))
                if s["location"] == building}
    finally:
        db.close()


def test_probe_rows_ranked_separately(campus):
    building = "Likins"
    _, _, token = register_with_token(building)
    for _ in range(3):
        assert campus.post("/log-wifi", headers={"X-Probe-Token": token},
                           json={**V3_PAYLOAD, "download": 900.0}).status_code == 200
    assert campus.post("/log-wifi", json={**V3_PAYLOAD, "location": building,
                                          "contributor_id": "human-likins"}).status_code == 200
    stats = board(building)
    assert set(stats) == {"native", "probe"}
    assert stats["native"]["test_count"] == 1                 # the human report only
    assert (stats["probe"]["test_count"], stats["probe"]["contributor_count"]) == (3, 1)


def test_probe_contributor_is_the_probe_not_the_install(campus):
    building = "Villa del Puente"
    _, _, token = register_with_token(building)
    for who in ("install-aaaa-1", "install-bbbb-2"):
        assert campus.post("/log-wifi", headers={"X-Probe-Token": token},
                           json={**V3_PAYLOAD, "contributor_id": who}).status_code == 200
    assert board(building)["probe"]["contributor_count"] == 1


def test_probe_window_drops_old_readings_only_for_probes(campus):
    building = "Epsilon Eta Rainwater Garden"
    pid, _, token = register_with_token(building)
    assert campus.post("/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD).status_code == 200
    assert campus.post("/log-wifi", json={**V3_PAYLOAD, "location": building}).status_code == 200
    old = server._utcnow() - timedelta(days=server.PROBE_WINDOW_DAYS + 1)
    db = server.SessionLocal()
    try:
        db.query(server.WiFiLog).filter(server.WiFiLog.location == building) \
            .update({"timestamp": old})
        db.commit()
    finally:
        db.close()
    stats = board(building)
    assert "probe" not in stats and stats["native"]["test_count"] == 1


def test_dashboard_shows_probe_section_and_hides_probe_rows_from_recent(campus):
    building = "Global Center"
    _, _, token = register_with_token(building)
    for _ in range(25):   # more than the 20-row recent table
        assert campus.post("/log-wifi", headers={"X-Probe-Token": token},
                           json=V3_PAYLOAD).status_code == 200
    page = campus.get("/")
    assert page.status_code == 200
    assert "Automated monitoring" in page.text and "last reading" in page.text
    db = server.SessionLocal()
    try:
        humans = db.query(server.WiFiLog).filter(server.WiFiLog.source != "probe").count()
    finally:
        db.close()
    rows = page.text.count('<td data-label="Location">')
    assert rows == min(20, humans)


def test_hourly_has_a_probe_series(campus):
    _, _, token = register_with_token("Main Library")
    assert campus.post("/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD).status_code == 200
    assert campus.post("/log-wifi", json=V3_PAYLOAD).status_code == 200
    hours = campus.get("/api/hourly/Main Library").json()["hours"]
    assert {"probe", "native"} <= {h["method"] for h in hours}


# --- Slice 4: health in /admin/status -----------------------------------------------

def test_admin_status_reports_probe_health(campus, monkeypatch):
    monkeypatch.setattr(server, "ADMIN_TOKEN", "test-admin-token")
    _, quiet_label, _ = register_with_token("Main Library")       # never reported
    _, live_label, token = register_with_token("Main Library")
    assert campus.post("/log-wifi", headers={"X-Probe-Token": token}, json=V3_PAYLOAD).status_code == 200
    assert campus.get("/admin/status").status_code == 401
    status = campus.get("/admin/status", headers={"X-Admin-Token": "test-admin-token"}).json()
    probes = {p["label"]: p for p in status["probes"]}
    assert probes[quiet_label]["stale"] is True and probes[quiet_label]["last_seen"] is None
    assert probes[live_label]["stale"] is False and probes[live_label]["last_seen"].endswith("Z")
    later = server._utcnow() + timedelta(minutes=server.PROBE_STALE_MINUTES + 1)
    assert {p["label"]: p["stale"] for p in server.probe_health(now=later)}[live_label] is True


def test_admin_status_omits_revoked_probes(monkeypatch):
    _, label, _ = register_with_token("Main Library")
    conn = sqlite3.connect(server.DB_PATH)
    try:
        manage_probes.revoke_probe(conn, label)
    finally:
        conn.close()
    assert label not in {p["label"] for p in server.probe_health()}
