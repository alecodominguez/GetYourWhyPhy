"""CALA West + CALA East are one building, CAPLA (migration 8)."""
import json
import sqlite3
from pathlib import Path

import pytest

import locations
import migrations

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", [
    "CAPLA", "capla", "C.A.P.L.A.", "CALA West", "cala east", "CALA", "Cala-West",
    "College of Architecture, Planning and Landscape Architecture",
    "college of architecture planning & landscape architecture",
    "College of Architecture", "Architecture", "arch", "Landscape Architecture",
])
def test_capla_names_resolve(name):
    assert locations.get_standard_name(name) == "CAPLA"


def test_old_names_gone_from_official_list():
    assert "CAPLA" in locations.CAMPUS_BUILDINGS
    assert "CALA West" not in locations.CAMPUS_BUILDINGS
    assert "CALA East" not in locations.CAMPUS_BUILDINGS


def test_outline_merged():
    names = [b["name"] for b in json.loads((ROOT / "static/campus-buildings.json").read_text())["buildings"]]
    assert names.count("CAPLA") == 1
    assert "CALA West" not in names and "CALA East" not in names


def test_migration_8_merges_stored_rows(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db, isolation_level=None)
    conn.execute("CREATE TABLE wifi_logs (id INTEGER PRIMARY KEY, location TEXT)")
    conn.execute("CREATE TABLE drop_events (id INTEGER PRIMARY KEY, building TEXT, started_at TEXT,"
                 " UNIQUE (building, started_at))")
    conn.executemany("INSERT INTO wifi_logs (location) VALUES (?)",
                     [("CALA West",), ("CALA East",), ("Education",)])
    # The same drop recorded under both halves collapses to one CAPLA row.
    conn.executemany("INSERT INTO drop_events (building, started_at) VALUES (?, ?)",
                     [("CALA West", "t1"), ("CALA East", "t1"), ("CALA East", "t2")])

    for _ in range(2):  # idempotent
        migrations._migration_8_building_renames(conn, str(db), print)

    assert sorted(r[0] for r in conn.execute("SELECT location FROM wifi_logs")) == \
        ["CAPLA", "CAPLA", "Education"]
    assert sorted(conn.execute("SELECT building, started_at FROM drop_events").fetchall()) == \
        [("CAPLA", "t1"), ("CAPLA", "t2")]
