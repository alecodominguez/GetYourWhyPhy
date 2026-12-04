"""
File: migrations.py
Purpose: Versioned, idempotent schema migrations for data/campus_wifi.db.

SQLAlchemy's create_all() only creates tables that don't exist; it never adds
a column to a table that already does. So every schema change to an existing
table needs an explicit ALTER TABLE, and every change to stored data needs an
explicit UPDATE. This module does both, records what it applied in a
`schema_migrations` table, and backs the database up before touching it.

server.py calls upgrade() at startup (after create_all), so a deploy-on-push
migrates the live database automatically. You can also run it by hand:

    python migrations.py data/campus_wifi.db --dry-run   # report, change nothing
    python migrations.py data/campus_wifi.db             # back up, then apply

Every step is safe to re-run. Each migration runs in one transaction (SQLite
DDL is transactional), so a failure leaves the database exactly as it was.
"""
import csv
import os
import sqlite3
import sys
from datetime import datetime, timezone

import scoring

LEGACY_CONTRIBUTOR = "legacy-import-2026-11"
WINDOWS = "Windows"


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _add_column(conn, table, column, decl, log):
    if table in _tables(conn) and column not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        log(f"  + {table}.{column} {decl}")


def _migration_1_data_quality(conn, db_path, log):
    """Nov 2026 data-quality pass."""
    tables = _tables(conn)
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    summary = {}

    # -- New tables (normally already made by create_all; kept here so the
    #    script also works standalone against a copied database) --------------
    conn.execute("CREATE TABLE IF NOT EXISTS contributors (id VARCHAR PRIMARY KEY, "
                 "first_seen DATETIME, last_seen DATETIME)")
    conn.execute("CREATE TABLE IF NOT EXISTS bssid_votes ("
                 "contributor_id VARCHAR NOT NULL REFERENCES contributors(id), "
                 "bssid VARCHAR NOT NULL, building VARCHAR NOT NULL, voted_at DATETIME, "
                 "PRIMARY KEY (contributor_id, bssid))")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_bssid_votes_bssid ON bssid_votes (bssid)")
    conn.execute("CREATE TABLE IF NOT EXISTS bssid_seeds (bssid VARCHAR PRIMARY KEY, "
                 "building VARCHAR NOT NULL, seeded_at DATETIME)")

    # -- wifi_logs: new columns -------------------------------------------------
    if "wifi_logs" in tables:
        for col, decl in [("contributor_id", "VARCHAR REFERENCES contributors(id)"),
                          ("client_score", "FLOAT"), ("jitter_valid", "BOOLEAN"),
                          ("packet_loss_valid", "BOOLEAN"), ("client_version", "INTEGER"),
                          ("bssid", "VARCHAR"), ("score_adjusted", "FLOAT"),
                          ("device_os", "VARCHAR"), ("device_wifi_standard", "VARCHAR"),
                          ("source", "VARCHAR DEFAULT 'native'")]:
            _add_column(conn, "wifi_logs", col, decl, log)
        conn.execute("UPDATE wifi_logs SET source = 'native' WHERE source IS NULL")

        # Flag known-bad raw values. Every pre-fix native client reported
        # jitter = 0.0 (ping-parsing loop bug), and macOS/Linux ones reported
        # packet_loss = 20.0 (the ping COUNT). Web Lite measured both correctly.
        cur = conn.execute("""
            UPDATE wifi_logs SET jitter_valid =
                CASE WHEN source = 'web_lite' THEN 1
                     WHEN jitter IS NULL OR jitter = 0 THEN 0 ELSE 1 END
            WHERE jitter_valid IS NULL""")
        summary["jitter_rows_assessed"] = cur.rowcount
        cur = conn.execute(f"""
            UPDATE wifi_logs SET packet_loss_valid =
                CASE WHEN source = 'web_lite' THEN 1
                     WHEN packet_loss IS NULL THEN 0
                     WHEN packet_loss = 20 AND COALESCE(device_os, '') <> '{WINDOWS}' THEN 0
                     ELSE 1 END
            WHERE packet_loss_valid IS NULL""")
        summary["packet_loss_rows_assessed"] = cur.rowcount
        summary["jitter_flagged"] = conn.execute(
            "SELECT COUNT(*) FROM wifi_logs WHERE jitter_valid = 0").fetchone()[0]
        summary["packet_loss_flagged"] = conn.execute(
            "SELECT COUNT(*) FROM wifi_logs WHERE packet_loss_valid = 0").fetchone()[0]

        # Keep what the client claimed, then recompute the derived scores from
        # the raw inputs with the bad metrics left out. This is the payoff of
        # having stored raw metrics next to the derived score.
        conn.execute("UPDATE wifi_logs SET client_score = score WHERE client_score IS NULL")
        rows = conn.execute("""SELECT id, download, upload, latency, jitter, packet_loss,
                                      jitter_valid, packet_loss_valid, device_wifi_standard
                               FROM wifi_logs""").fetchall()
        changed = 0
        for (rid, dl, ul, lat, jit, loss, jv, lv, std) in rows:
            raw = {"download": dl, "upload": ul, "latency": lat,
                   "jitter": jit if jv else None, "packet_loss": loss if lv else None}
            new_score = scoring.compute_score(raw)
            new_adj = scoring.compute_adjusted_score(raw, std)
            cur = conn.execute("UPDATE wifi_logs SET score = ?, score_adjusted = ? WHERE id = ? "
                               "AND (score IS NOT ? OR score_adjusted IS NOT ?)",
                               (new_score, new_adj, rid, new_score, new_adj))
            changed += cur.rowcount
        summary["scores_recomputed"] = changed

        conn.execute("CREATE INDEX IF NOT EXISTS ix_wifi_logs_location_timestamp "
                     "ON wifi_logs (location, timestamp)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_wifi_logs_contributor_id ON wifi_logs (contributor_id)")

    # -- Old running-count table -> votes ---------------------------------------
    # bssid_mappings.confirmations was inflated (each run counted twice, and
    # passive benchmarks self-confirmed) and has no contributor behind it, so it
    # can't be trusted or recomputed. Each old mapping becomes ONE vote from a
    # placeholder contributor; the old table is kept, renamed, for reference.
    # Mappings that were "confirmed" are written to a CSV so an admin can
    # re-seed the ones they know are right via POST /admin/seed-bssid.
    if "bssid_mappings" in tables:
        legacy = conn.execute("SELECT bssid, building, confirmations FROM bssid_mappings").fetchall()
        conn.execute("INSERT OR IGNORE INTO contributors (id, first_seen, last_seen) VALUES (?, ?, ?)",
                     (LEGACY_CONTRIBUTOR, now, now))
        for bssid, building, _ in legacy:
            if bssid and building:
                conn.execute("INSERT OR IGNORE INTO bssid_votes (contributor_id, bssid, building, voted_at) "
                             "VALUES (?, ?, ?, ?)", (LEGACY_CONTRIBUTOR, bssid.lower(), building, now))
        conn.execute("ALTER TABLE bssid_mappings RENAME TO bssid_mappings_legacy")
        review = [r for r in legacy if (r[2] or 0) >= 3]
        summary["legacy_mappings_converted"] = len(legacy)
        summary["legacy_mappings_previously_confirmed"] = len(review)
        if review and db_path:
            out = os.path.join(os.path.dirname(os.path.abspath(db_path)), "legacy_bssid_review.csv")
            with open(out, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["bssid", "building", "old_confirmations"])
                w.writerows(review)
            summary["review_csv"] = out

    # -- drop_events: dedupe, then enforce the natural key ----------------------
    if "drop_events" in tables:
        _add_column(conn, "drop_events", "contributor_id", "VARCHAR REFERENCES contributors(id)", log)
        cur = conn.execute("""DELETE FROM drop_events WHERE id NOT IN
                              (SELECT MIN(id) FROM drop_events GROUP BY building, started_at)""")
        summary["duplicate_drop_events_removed"] = cur.rowcount
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_drop_events_building_started "
                     "ON drop_events (building, started_at)")

    return summary


# Building renames: old stored name -> new official name in locations.py.
BUILDING_RENAMES_V2 = {
    "Student Recreation Center": "South Rec",
}

# Every column that stores a building name.
_BUILDING_COLUMNS = [
    ("wifi_logs", "location"),
    ("bssid_votes", "building"),
    ("bssid_seeds", "building"),
    ("drop_events", "building"),
    ("bssid_mappings_legacy", "building"),
    ("probes", "building"),
]


def _rename_buildings(conn, renames):
    """Rename stored building names in every building column."""
    tables = _tables(conn)
    summary = {}
    for old, new in renames.items():
        for table, col in _BUILDING_COLUMNS:
            if table not in tables or col not in _columns(conn, table):
                continue
            # OR IGNORE: drop_events is unique on (building, started_at); if the
            # same event was somehow stored under both names, keep the new one
            # and remove the old duplicate below.
            cur = conn.execute(f"UPDATE OR IGNORE {table} SET {col} = ? WHERE {col} = ?", (new, old))
            leftover = conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (old,)).rowcount
            if cur.rowcount or leftover:
                summary[f"{table}.{col}: '{old}' -> '{new}'"] = cur.rowcount
            if leftover:
                summary[f"{table}.{col}: duplicate '{old}' rows removed"] = leftover
    return summary


def _migration_2_building_renames(conn, db_path, log):
    """Dec 2026: "Student Recreation Center" is now "South Rec"."""
    return _rename_buildings(conn, BUILDING_RENAMES_V2)


# Second round of renames (v4).
BUILDING_RENAMES_V4 = {
    "PSU": "Global Center",
}


def _migration_4_building_renames(conn, db_path, log):
    """Dec 2026: the Park Student Union ("PSU") is now the Global Center."""
    return _rename_buildings(conn, BUILDING_RENAMES_V4)


# Third round (v8): CALA West and CALA East are one building, CAPLA.
BUILDING_RENAMES_V8 = {
    "CALA West": "CAPLA",
    "CALA East": "CAPLA",
}


def _migration_8_building_renames(conn, db_path, log):
    """Dec 2026: "CALA West" and "CALA East" merge into "CAPLA" (College of
    Architecture, Planning and Landscape Architecture)."""
    return _rename_buildings(conn, BUILDING_RENAMES_V8)


def _migration_3_campus_network(conn, db_path, log):
    """Dec 2026: record whether each report came from UA's network.
    Existing rows stay NULL (recorded before the check existed) and remain
    on the leaderboard."""
    _add_column(conn, "wifi_logs", "campus_network", "BOOLEAN", log)
    existing = conn.execute("SELECT COUNT(*) FROM wifi_logs").fetchone()[0] \
        if "wifi_logs" in _tables(conn) else 0
    return {"existing_rows_marked_pre_check": existing}


# Speed test metadata sent by client version 3 (Dec 2026). All nullable:
# older clients and Web Lite don't send them.
SPEED_META_COLUMNS = [
    ("server_id", "INTEGER"),
    ("server_sponsor", "VARCHAR"),
    ("server_distance_km", "FLOAT"),
    ("latency_loaded_ms", "FLOAT"),
    ("st_ping_ms", "FLOAT"),
    ("engine", "VARCHAR"),
    ("latency_method", "VARCHAR"),
    ("gateway_jitter_ms", "FLOAT"),
    ("gateway_loss_pct", "FLOAT"),
]

# How each row's `latency` was measured. Must match latency_method_for() in
# server.py, which labels new rows.
LATENCY_METHOD_BACKFILL = """
    UPDATE wifi_logs SET latency_method = CASE
        WHEN source = 'web_lite' THEN 'browser_fetch_mean'
        WHEN client_version >= 3 THEN 'tcp_connect_median'
        ELSE 'st_http_half'
    END
    WHERE latency_method IS NULL
"""


def _migration_5_speed_metadata(conn, db_path, log):
    """Dec 2026: store which speed test server and engine produced each report,
    and how its latency was measured. Existing rows only get latency_method
    filled in; their latency values are never changed."""
    if "wifi_logs" not in _tables(conn):
        return {}
    for column, decl in SPEED_META_COLUMNS:
        _add_column(conn, "wifi_logs", column, decl, log)
    labelled = conn.execute(LATENCY_METHOD_BACKFILL).rowcount
    counts = dict(conn.execute(
        "SELECT latency_method, COUNT(*) FROM wifi_logs GROUP BY latency_method").fetchall())
    return {"rows_labelled": labelled, "latency_method_counts": counts}


def _migration_6_legacy_scores(conn, db_path, log):
    """Dec 2026: a legacy-comparable score for every row (see scoring.py), so
    the leaderboard can keep ranking client-v3 rows fairly against older ones.
    Derived from the stored raw metrics; nothing raw is changed."""
    if "wifi_logs" not in _tables(conn):
        return {}
    _add_column(conn, "wifi_logs", "score_legacy", "FLOAT", log)
    _add_column(conn, "wifi_logs", "score_adjusted_legacy", "FLOAT", log)
    # Rows from older clients and Web Lite: the legacy score IS the score, so
    # copy it - the leaderboard can't shift for any existing row on deploy.
    copied = conn.execute("""UPDATE wifi_logs
        SET score_legacy = score, score_adjusted_legacy = score_adjusted
        WHERE score_legacy IS NULL AND score IS NOT NULL
          AND COALESCE(latency_method, '') != 'tcp_connect_median'""").rowcount
    # Client-v3 rows: recompute from the stored raw metrics with st_ping_ms.
    rows = conn.execute("""SELECT id, download, upload, latency, jitter, packet_loss,
                                  jitter_valid, packet_loss_valid, device_wifi_standard,
                                  latency_method, st_ping_ms
                           FROM wifi_logs
                           WHERE score_legacy IS NULL
                             AND latency_method = 'tcp_connect_median'""").fetchall()
    filled = no_comparable = 0
    for (rid, dl, ul, lat, jit, loss, jv, lv, std, method, st_ping) in rows:
        raw = {"download": dl, "upload": ul, "latency": lat,
               "jitter": jit if jv else None, "packet_loss": loss if lv else None}
        legacy, legacy_adj = scoring.compute_legacy_scores(raw, method, st_ping, std)
        if legacy is None:
            no_comparable += 1
            continue
        conn.execute("UPDATE wifi_logs SET score_legacy = ?, score_adjusted_legacy = ? WHERE id = ?",
                     (legacy, legacy_adj, rid))
        filled += 1
    return {"legacy_scores_copied": copied, "legacy_scores_computed_v3": filled,
            "v3_rows_without_st_ping": no_comparable}


PROBES_DDL = """CREATE TABLE IF NOT EXISTS probes (
    id INTEGER NOT NULL PRIMARY KEY,
    label VARCHAR NOT NULL UNIQUE,
    building VARCHAR NOT NULL,
    token_sha256 VARCHAR NOT NULL UNIQUE,
    created_at DATETIME,
    last_seen DATETIME,
    active BOOLEAN NOT NULL DEFAULT 1
)"""


def _migration_7_probes(conn, db_path, log):
    """Dec 2026: registered automated probes. Probe reports are stored with
    source = 'probe' and the probe's id, and ranked in their own section.
    Adds a table and a nullable column; no existing row changes."""
    created = "probes" not in _tables(conn)
    conn.execute(PROBES_DDL)   # normally already made by create_all
    if created:
        log("  + table probes")
    if "wifi_logs" in _tables(conn):
        _add_column(conn, "wifi_logs", "probe_id", "INTEGER REFERENCES probes(id)", log)
        conn.execute("CREATE INDEX IF NOT EXISTS ix_wifi_logs_probe_id ON wifi_logs (probe_id)")
    return {"probes_table_created": created}


MIGRATIONS = [
    (1, "Nov 2026 data quality: contributors, bssid_votes, validity flags, score recompute",
     _migration_1_data_quality),
    (2, "Dec 2026 building renames: Student Recreation Center -> South Rec",
     _migration_2_building_renames),
    (3, "Dec 2026 campus network check: wifi_logs.campus_network",
     _migration_3_campus_network),
    (4, "Dec 2026 building renames: PSU -> Global Center",
     _migration_4_building_renames),
    (5, "Dec 2026 speed test metadata + latency_method (client version 3)",
     _migration_5_speed_metadata),
    (6, "Dec 2026 legacy-comparable scores for the leaderboard",
     _migration_6_legacy_scores),
    (7, "Dec 2026 registered automated probes: probes table + wifi_logs.probe_id",
     _migration_7_probes),
    (8, "Dec 2026 building renames: CALA West + CALA East -> CAPLA",
     _migration_8_building_renames),
]


def _backup(conn, db_path, version, log):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = f"{db_path}.pre-v{version}-{stamp}.bak"
    with sqlite3.connect(dest) as backup_conn:
        conn.backup(backup_conn)   # consistent online copy, even while in use
    log(f"[migrations] backed up database to {dest}")
    return dest


def upgrade(db_path, dry_run=False, log=print):
    conn = sqlite3.connect(db_path, isolation_level=None)  # we manage transactions
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                     "(version INTEGER PRIMARY KEY, description TEXT, applied_at TEXT)")
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        pending = [m for m in MIGRATIONS if m[0] not in applied]
        if not pending:
            return {}
        has_data = "wifi_logs" in _tables(conn) and \
            conn.execute("SELECT COUNT(*) FROM wifi_logs").fetchone()[0] > 0
        results = {}
        # A dry run applies every pending migration in ONE transaction and
        # rolls it back at the end, so a later migration can see the columns
        # an earlier one added. A real run commits each migration separately.
        if dry_run:
            conn.execute("BEGIN")
        try:
            for version, description, fn in pending:
                if has_data and not dry_run:
                    _backup(conn, db_path, version, log)
                log(f"[migrations] {'(dry run) ' if dry_run else ''}applying v{version}: {description}")
                if not dry_run:
                    conn.execute("BEGIN")
                try:
                    summary = fn(conn, None if dry_run else db_path, log)
                    conn.execute("INSERT INTO schema_migrations VALUES (?, ?, ?)",
                                 (version, description, datetime.now(timezone.utc).isoformat()))
                    if not dry_run:
                        conn.execute("COMMIT")
                except Exception:
                    if not dry_run:
                        conn.execute("ROLLBACK")
                    raise
                for k, v in summary.items():
                    log(f"    {k}: {v}")
                results[version] = summary
        finally:
            if dry_run:
                conn.execute("ROLLBACK")
        return results
    finally:
        conn.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    path = args[0] if args else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "campus_wifi.db")
    if not os.path.exists(path):
        sys.exit(f"No database at {path}")
    upgrade(path, dry_run="--dry-run" in sys.argv)
