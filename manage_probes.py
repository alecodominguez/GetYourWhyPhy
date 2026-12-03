"""
File: manage_probes.py
Purpose: Register, list and revoke automated probes (project-owned devices
that benchmark one building on a schedule). Run on the VPS as the database
owner; there is deliberately no HTTP endpoint for this (admin endpoints stay
limited to status + restart).

    sudo -u whyphy venv/bin/python manage_probes.py add --label lib-2f --building "Main Library"
    sudo -u whyphy venv/bin/python manage_probes.py list
    sudo -u whyphy venv/bin/python manage_probes.py revoke lib-2f

`add` prints the probe's token ONCE; only its SHA-256 is stored. Give it to
the device (passive_monitor.py sends it as the X-Probe-Token header). A lost
token can't be recovered: revoke the probe and add a new one.

The database path is WHYPHY_DB_PATH, or data/campus_wifi.db next to this file.
"""
import argparse
import hashlib
import os
import secrets
import sqlite3
import sys
from datetime import datetime, timezone

import migrations
from locations import get_standard_name


def probe_token_sha256(token):
    """What the probes table stores, and what /log-wifi looks a token up by."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def default_db_path():
    return os.environ.get("WHYPHY_DB_PATH", os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "campus_wifi.db"))


def _now():
    # Same on-disk format SQLAlchemy uses for the UTCDateTime columns.
    return datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def add_probe(conn, label, building):
    """Returns (standard building name, token). Raises ValueError on bad input."""
    standard = get_standard_name(building)
    if not standard:
        raise ValueError(f"'{building}' is not a recognized UofA building.")
    if conn.execute("SELECT 1 FROM probes WHERE label = ?", (label,)).fetchone():
        raise ValueError(f"A probe labelled '{label}' already exists (labels are never reused).")
    token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("INSERT INTO probes (label, building, token_sha256, created_at, active) "
                     "VALUES (?, ?, ?, ?, 1)", (label, standard, probe_token_sha256(token), _now()))
    return standard, token


def revoke_probe(conn, label):
    """Returns True if an active probe was revoked. Its stored reports stay."""
    with conn:
        return conn.execute("UPDATE probes SET active = 0 WHERE label = ? AND active = 1",
                            (label,)).rowcount == 1


def list_probes(conn):
    return conn.execute("SELECT p.label, p.building, p.active, p.created_at, p.last_seen, "
                        "(SELECT COUNT(*) FROM wifi_logs w WHERE w.probe_id = p.id) "
                        "FROM probes p ORDER BY p.id").fetchall()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Manage WhyPhy automated probes.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="register a probe and print its token once")
    add.add_argument("--label", required=True, help="unique name, e.g. lib-2f")
    add.add_argument("--building", required=True, help="the building the probe sits in")
    sub.add_parser("list", help="list probes")
    rev = sub.add_parser("revoke", help="stop accepting a probe's reports (keeps its data)")
    rev.add_argument("label")
    parser.add_argument("--db", default=default_db_path(), help="database path")
    args = parser.parse_args(argv)

    if not os.path.exists(args.db):
        sys.exit(f"No database at {args.db} (start the server once to create it).")
    migrations.upgrade(args.db)   # makes sure the probes table exists
    conn = sqlite3.connect(args.db)
    try:
        if args.cmd == "add":
            try:
                building, token = add_probe(conn, args.label, args.building)
            except ValueError as e:
                sys.exit(str(e))
            print(f"Registered probe '{args.label}' for {building}.")
            print(f"Token (shown once, store it on the device): {token}")
        elif args.cmd == "revoke":
            if not revoke_probe(conn, args.label):
                sys.exit(f"No active probe labelled '{args.label}'.")
            print(f"Revoked '{args.label}'. Its stored reports are kept.")
        else:
            rows = list_probes(conn)
            if not rows:
                print("No probes registered.")
            for label, building, active, created, last_seen, reports in rows:
                state = "active" if active else "revoked"
                print(f"{label:<20} {building:<35} {state:<8} reports={reports:<6} "
                      f"last_seen={last_seen or 'never'} created={created}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
