"""
File: passive_monitor.py
Purpose: Passive Testing - a software revival of the original "IoT Ghost" idea,
running as a lightweight background process on a contributor's own machine.

Consent and transparency:
  - Must be explicitly installed by the user (`install`), visible (`status`, or
    the tray icon if pystray/Pillow are installed) and stoppable with one
    command (`uninstall`, or the tray menu). Never bundled with or started
    silently by WhyPhy.py.
  - Measures NETWORK health only (gateway reachability, periodic benchmark).
    No traffic, browsing, DNS or other on-device inspection.

CLI:
    python passive_monitor.py run           # foreground (Ctrl+C to stop)
    python passive_monitor.py install       # register as a login/boot service
    python passive_monitor.py uninstall     # remove that service
    python passive_monitor.py status        # installed/running? queued events?
    python passive_monitor.py run --no-tray # no tray icon even if available

Registered probes (project-owned devices; see docs/UPDATING.md):
    python passive_monitor.py run --probe-token TOKEN --building "Main Library"
    python passive_monitor.py install --probe-token TOKEN --building "Main Library"
  The token can also come from WHYPHY_PROBE_TOKEN. `install` saves token and
  building to ~/.whyphy/probe.json (owner-only) so the service can read them
  without the token appearing in the service definition or the process list.
  With a token, each benchmark carries X-Probe-Token and the server records it
  for the probe's registered building. The first benchmark runs at startup.
  A rejected (401) token stops the monitor instead of retrying forever.

What `run` does:
  - Every CHECK_INTERVAL seconds: one ping to the default gateway.
  - FAILURE_THRESHOLD consecutive failures = a "drop event"; when connectivity
    returns it is reported to the server. If the server is unreachable, the
    event is queued in a local SQLite file (LocalDropQueue) and retried every tick.
  - Every FULL_TEST_INTERVAL seconds: one full WhyPhy benchmark, reusing
    WhyPhy.py's measurement and scoring so passive data stays comparable.
"""
import argparse
import getpass
import json
import os
import platform
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

import requests

import WhyPhy
import bssid_resolver
import contributor
import device_profile
import net_helpers
from locations import get_standard_name

CHECK_INTERVAL = 30           # seconds between lightweight gateway pings
FAILURE_THRESHOLD = 3         # consecutive failures before we call it a "drop"
FULL_TEST_INTERVAL = 30 * 60  # seconds between full benchmarks
SERVER_BASE = "https://whyphy.app"

WHYPHY_HOME = Path.home() / ".whyphy"
QUEUE_DB = WHYPHY_HOME / "drop_queue.db"
LEGACY_QUEUE_FILE = WHYPHY_HOME / "drop_queue.jsonl"   # pre-Nov-2026 format, imported once
LOG_DIR = WHYPHY_HOME / "logs"
PROBE_FILE = WHYPHY_HOME / "probe.json"   # {"token": ..., "building": ...}, mode 0600
PROBE_TOKEN_ENV = "WHYPHY_PROBE_TOKEN"

SERVICE_NAME = "com.whyphy.monitor"     # macOS launchd label
SYSTEMD_UNIT_NAME = "whyphy-monitor"    # Linux systemd --user unit
WINDOWS_TASK_NAME = "WhyPhyMonitor"     # Windows Task Scheduler task


# ---------------------------------------------------------------------------
# Local drop-event queue (survives the WhyPhy server being unreachable)
# ---------------------------------------------------------------------------
class LocalDropQueue:
    """Drop events waiting to reach the server, in a local SQLite file
    (~/.whyphy/drop_queue.db).

    This used to be a JSON-lines file that flush() rewrote in place, which had
    two problems a DBMS solves for free:
      - Durability: a crash or power loss mid-rewrite could truncate the file
        and lose every queued event. SQLite commits are atomic.
      - Duplicates: the same event could be queued twice. The primary key
        (building, started_at) makes enqueue idempotent. The server enforces
        the same natural key, so a POST that succeeded but timed out before we
        saw the 200 is rejected as a duplicate on retry instead of stored twice.

    Any events left in the old drop_queue.jsonl are imported on first use.
    """

    def __init__(self, path=QUEUE_DB, legacy_path=LEGACY_QUEUE_FILE):
        self.path = path
        self.legacy_path = legacy_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS drop_queue (
                    building   TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    payload    TEXT NOT NULL,
                    PRIMARY KEY (building, started_at)
                )""")
        self._import_legacy_jsonl()

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def _import_legacy_jsonl(self):
        if not self.legacy_path.exists():
            return
        for line in self.legacy_path.read_text().splitlines():
            try:
                self.enqueue(json.loads(line))
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
        self.legacy_path.rename(self.legacy_path.with_suffix(".jsonl.imported"))

    def enqueue(self, payload):
        with self._connect() as conn:  # `with` = one atomic transaction
            conn.execute(
                "INSERT OR IGNORE INTO drop_queue (building, started_at, payload) VALUES (?, ?, ?)",
                (payload["building"], payload["started_at"], json.dumps(payload)))

    def flush(self):
        """Resend every queued event. Returns (sent, still_queued)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT building, started_at, payload FROM drop_queue").fetchall()
        sent = 0
        for building, started_at, payload in rows:
            try:
                resp = requests.post(f"{SERVER_BASE}/log-drop", json=json.loads(payload), timeout=5)
            except requests.exceptions.RequestException:
                continue  # server unreachable: keep it, retry next tick
            if resp.status_code == 200 or 400 <= resp.status_code < 500:
                # 200 = stored (or already stored: the server dedupes).
                # 4xx = the server will never accept it (e.g. unknown
                # building), so retrying forever would just spin.
                if resp.status_code != 200:
                    print(f"[!] Server rejected queued drop event ({resp.status_code}); discarding it.")
                with self._connect() as conn:
                    conn.execute("DELETE FROM drop_queue WHERE building = ? AND started_at = ?",
                                 (building, started_at))
                sent += resp.status_code == 200
        return sent, self.pending_count()

    def pending_count(self):
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM drop_queue").fetchone()[0]


# ---------------------------------------------------------------------------
# Network measurement helpers
# ---------------------------------------------------------------------------
def _default_gateway():
    # Stable public fallback if the gateway can't be determined.
    return net_helpers.default_gateway() or "8.8.8.8"


def _ping_once(host):
    system = platform.system()
    if system == "Windows":
        cmd = ["ping", "-n", "1", "-w", "2000", host]
    elif system == "Darwin":
        cmd = ["ping", "-c", "1", "-t", "2", host]   # macOS: -t is the timeout
    else:
        cmd = ["ping", "-c", "1", "-W", "2", host]   # Linux: -W is the timeout
    try:
        return subprocess.run(cmd, capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Registered-probe settings
# ---------------------------------------------------------------------------
def load_probe_config(path=None):
    """The saved {"token", "building"} from `install --probe-token`, or {}."""
    try:
        data = json.loads(Path(path or PROBE_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_probe_config(token, building, path=None):
    """Writes the probe settings readable by this user only. The token is a
    credential: it stays out of the launchd plist / systemd unit / scheduled
    task, which other local users or `ps` could read."""
    path = Path(path or PROBE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"token": token, "building": building}, f)
    os.chmod(path, 0o600)   # O_CREAT's mode doesn't apply to an existing file


def resolve_probe_settings(cli_token=None, cli_building=None, path=None):
    """(token, building) for this run. The token comes from --probe-token, then
    WHYPHY_PROBE_TOKEN, then the saved file; the building from --building, then
    the saved file. No token anywhere = (None, cli_building): a volunteer run."""
    saved = load_probe_config(path)
    token = (cli_token or os.environ.get(PROBE_TOKEN_ENV) or saved.get("token") or "").strip() or None
    building = cli_building or (saved.get("building") if token else None)
    return token, building


def run_full_benchmark(building, probe_token=None):
    """Same measurement pipeline as WhyPhy.py's interactive flow, no prompts.

    Uploaded with source="passive" so the server can tell scheduled monitor
    runs apart from human-initiated ones: passive runs don't count as BSSID
    votes, and the leaderboard averages per contributor first, so one monitor
    running every 30 minutes counts as one contributor, not ~48 reports a day.
    With probe_token, the server stores it as source="probe" instead.

    Returns the server's HTTP status, or None if nothing was sent or it
    couldn't be reached.
    """
    measured = WhyPhy.collect_measurements(progress=lambda msg: print(f"[monitor] {msg}"))
    # None = no speed test server answered (speed_engine already retried).
    if measured is None:
        print("[monitor] Skipping benchmark: the speed test couldn't reach a server.")
        return None
    ssid, _, bssid = WhyPhy.get_signal_info()
    payload = WhyPhy.build_export(measured, ssid, bssid, device_profile.get_device_profile())
    return WhyPhy.export_to_server(payload, building, source="passive", probe_token=probe_token)


# ---------------------------------------------------------------------------
# The monitor loop
# ---------------------------------------------------------------------------
class Monitor:
    def __init__(self, building_override=None, status_callback=None, probe_token=None):
        self.queue = LocalDropQueue()
        self.stop_event = threading.Event()
        self.building_override = building_override
        self.probe_token = probe_token
        self.status_callback = status_callback or (lambda text, dropped=False: None)

    def _resolve_building(self):
        if self.probe_token:
            # A probe sits in the building it was registered for; don't guess
            # from the BSSID or prompt (it usually runs with no terminal).
            if not self.building_override:
                raise SystemExit(
                    "Probe mode needs the building this probe was registered for: "
                    "add --building \"<building>\" (the one `manage_probes.py add` used).")
            building = get_standard_name(self.building_override)
            if not building:
                # Drop events go out without the token, filed under this name.
                raise SystemExit(f"'{self.building_override}' is not a recognized UofA building; "
                                 "use the name the probe was registered with.")
            return building
        bssid = bssid_resolver.get_bssid()
        building = self.building_override or bssid_resolver.resolve_building(bssid)
        if not building:
            if not sys.stdin or not sys.stdin.isatty():
                # Running as a background service: there is nobody to answer a
                # prompt. Fail loudly instead of hanging forever.
                raise SystemExit(
                    "Couldn't auto-detect your building and there's no terminal to ask. "
                    "Run `python passive_monitor.py run --building \"Main Library\"` once "
                    "(or seed this BSSID), then re-run install.")
            building = input("Couldn't auto-detect your building yet. "
                             "Enter it once so this session can be tagged: ").strip()
            building = get_standard_name(building) or building
            bssid_resolver.submit_bssid_vote(bssid, building)
        return building

    def report_drop_event(self, started_at, ended_at, building):
        payload = {
            "building": building,
            "contributor_id": contributor.get_contributor_id(),
            "started_at": started_at.isoformat(),
            "ended_at": ended_at.isoformat(),
            "duration_seconds": (ended_at - started_at).total_seconds(),
        }
        try:
            status = requests.post(f"{SERVER_BASE}/log-drop", json=payload, timeout=5).status_code
            if status == 200:
                return
            if 400 <= status < 500:
                print(f"[!] Server rejected drop event ({status}); not queuing it.")
                return
        except requests.exceptions.RequestException:
            pass
        self.queue.enqueue(payload)  # don't lose the report

    def stop(self):
        self.stop_event.set()

    def _benchmark(self, building):
        try:
            status = run_full_benchmark(building, probe_token=self.probe_token)
        except Exception as e:
            print(f"[!] Scheduled benchmark failed: {e}")
            return
        if status == 401 and self.probe_token:
            # Wrong or revoked token: every later run would be refused too.
            print("[!] The server rejected this probe's token (wrong or revoked). "
                  "Stopping. Re-register with manage_probes.py and reinstall with the new token.")
            self.status_callback("probe token rejected", dropped=True)
            self.stop()

    def run(self):
        print("[WhyPhy Passive Monitor] Starting. Ctrl+C, the tray menu, or "
              "'python passive_monitor.py uninstall' will stop it.")
        if self.probe_token:
            print("[i] Probe mode: benchmarks are sent with this probe's token.")

        gateway = _default_gateway()
        building = self._resolve_building()

        sent, remaining = self.queue.flush()
        if sent:
            print(f"[i] Delivered {sent} previously-queued drop event(s).")
        if remaining:
            print(f"[i] {remaining} drop event(s) still queued - will keep retrying.")

        consecutive_failures = 0
        drop_started = None
        self.status_callback("monitoring")
        if self.probe_token:
            # Report straight away, so a new or restarted probe shows up (and a
            # bad token fails) now rather than 30 minutes later.
            print("[i] Running the first probe benchmark...")
            self._benchmark(building)
        last_full_test = time.time()

        while not self.stop_event.is_set():
            if _ping_once(gateway):
                if drop_started:
                    now = datetime.now(timezone.utc)
                    self.report_drop_event(drop_started, now, building)
                    print(f"[OK] Connectivity restored after {(now - drop_started).total_seconds():.0f}s")
                    drop_started = None
                    self.status_callback("monitoring")
                consecutive_failures = 0
            else:
                consecutive_failures += 1
                if consecutive_failures >= FAILURE_THRESHOLD and not drop_started:
                    drop_started = datetime.now(timezone.utc)
                    print(f"[!] Connectivity drop detected at {drop_started.isoformat()}")
                    self.status_callback("connection dropped", dropped=True)

            self.queue.flush()  # cheap no-op when the queue is empty

            if time.time() - last_full_test >= FULL_TEST_INTERVAL:
                print("[i] Running scheduled full benchmark...")
                self._benchmark(building)
                last_full_test = time.time()

            self.stop_event.wait(CHECK_INTERVAL)

        print("\n[WhyPhy Passive Monitor] Stopped.")


# ---------------------------------------------------------------------------
# `run` - with or without the tray icon
# ---------------------------------------------------------------------------
def cmd_run(args):
    token, building = resolve_probe_settings(args.probe_token, args.building)
    monitor = Monitor(building_override=building, probe_token=token)

    use_tray = not args.no_tray
    if use_tray:
        try:
            import tray_icon
            use_tray = tray_icon.TRAY_AVAILABLE
        except ImportError:
            use_tray = False

    if not use_tray:
        if not args.no_tray:
            print("[i] pystray/Pillow not installed - running without a tray icon. "
                  "Install with 'pip install -r requirements-monitor.txt' for a status indicator.")
        try:
            monitor.run()
        except KeyboardInterrupt:
            monitor.stop()
        return

    import tray_icon
    tray = tray_icon.WhyPhyTray(
        on_stop=monitor.stop,
        on_open_dashboard=webbrowser.open,
        dashboard_url=SERVER_BASE,
    )
    monitor.status_callback = tray.set_status
    tray.run(setup=lambda: tray_icon.run_in_background_thread(monitor.run))


# ---------------------------------------------------------------------------
# install / uninstall / status - OS service wrapper
# ---------------------------------------------------------------------------
def _template(name):
    return (Path(__file__).parent / "client_service" / name).read_text()


def _install_macos():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    filled = (_template("com.whyphy.monitor.plist.template")
              .replace("{{PYTHON}}", sys.executable)
              .replace("{{SCRIPT}}", str(Path(__file__).resolve()))
              .replace("{{LOG_DIR}}", str(LOG_DIR)))
    plist_dir = Path.home() / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)
    plist_path = plist_dir / f"{SERVICE_NAME}.plist"
    plist_path.write_text(filled)
    subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
    subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=True)
    print(f"[OK] Installed as a LaunchAgent ({plist_path}); starts at every login.")


def _forget_probe():
    if PROBE_FILE.exists():
        PROBE_FILE.unlink()
        print(f"[OK] Removed the saved probe token ({PROBE_FILE}).")


def _uninstall_macos():
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_NAME}.plist"
    subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
    plist_path.unlink(missing_ok=True)
    print("[OK] Uninstalled.")


def _status_macos():
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    print(f"[OK] {SERVICE_NAME} is registered with launchd." if SERVICE_NAME in out
          else f"[i] {SERVICE_NAME} is not installed.")


def _install_linux():
    filled = (_template("whyphy-monitor.service.template")
              .replace("{{PYTHON}}", sys.executable)
              .replace("{{SCRIPT}}", str(Path(__file__).resolve())))
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / f"{SYSTEMD_UNIT_NAME}.service"
    unit_path.write_text(filled)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT_NAME], check=True)
    # Keeps the service alive with no login session (survives logout).
    subprocess.run(["loginctl", "enable-linger", getpass.getuser()], capture_output=True)
    print(f"[OK] Installed as a systemd --user unit ({unit_path}); lingering enabled.")


def _uninstall_linux():
    subprocess.run(["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT_NAME], capture_output=True)
    (Path.home() / ".config" / "systemd" / "user" / f"{SYSTEMD_UNIT_NAME}.service").unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    print("[OK] Uninstalled.")


def _status_linux():
    out = subprocess.run(["systemctl", "--user", "is-active", SYSTEMD_UNIT_NAME],
                         capture_output=True, text=True).stdout.strip()
    print(f"[i] {SYSTEMD_UNIT_NAME}: {out or 'not installed'}")


def _install_windows():
    script = str(Path(__file__).resolve())
    pythonw = Path(sys.executable).parent / "pythonw.exe"
    interpreter = str(pythonw) if pythonw.exists() else sys.executable
    subprocess.run(["schtasks", "/create", "/tn", WINDOWS_TASK_NAME,
                    "/tr", f'"{interpreter}" "{script}" run',
                    "/sc", "onlogon", "/rl", "limited", "/f"], check=True)
    subprocess.run(["schtasks", "/run", "/tn", WINDOWS_TASK_NAME], capture_output=True)
    print(f"[OK] Installed as a Scheduled Task ({WINDOWS_TASK_NAME}); starts at every login.")


def _uninstall_windows():
    subprocess.run(["schtasks", "/end", "/tn", WINDOWS_TASK_NAME], capture_output=True)
    subprocess.run(["schtasks", "/delete", "/tn", WINDOWS_TASK_NAME, "/f"], capture_output=True)
    print("[OK] Uninstalled.")


def _status_windows():
    result = subprocess.run(["schtasks", "/query", "/tn", WINDOWS_TASK_NAME],
                            capture_output=True, text=True)
    print(result.stdout if result.returncode == 0 else f"[i] {WINDOWS_TASK_NAME} is not installed.")


_OS_HANDLERS = {
    "Darwin": {"install": _install_macos, "uninstall": _uninstall_macos, "status": _status_macos},
    "Linux": {"install": _install_linux, "uninstall": _uninstall_linux, "status": _status_linux},
    "Windows": {"install": _install_windows, "uninstall": _uninstall_windows, "status": _status_windows},
}


def _dispatch(action):
    handlers = _OS_HANDLERS.get(platform.system())
    if not handlers:
        print(f"[!] Unsupported OS: {platform.system()}")
        sys.exit(1)
    handlers[action]()


def cmd_install(args):
    token = (args.probe_token or os.environ.get(PROBE_TOKEN_ENV) or "").strip()
    if not token:
        if args.building:
            print("[i] --building is only saved for probes; a volunteer monitor detects its building.")
        _dispatch("install")
        return

    if not args.building:
        print('[!] Installing as a probe needs --building "<registered building>".')
        sys.exit(2)
    building = get_standard_name(args.building)
    if not building:
        # The server pins benchmarks to the registered building, but drop
        # events carry no token and are filed under this name.
        print(f"[!] '{args.building}' is not a recognized UofA building; "
              "use the name the probe was registered with.")
        sys.exit(2)
    # Saved before the service is registered: install starts it straight
    # away, and it reads this file at startup.
    save_probe_config(token, building)
    print(f"[OK] Saved the probe token and building ({building}) to {PROBE_FILE} (readable by you only).")
    try:
        _dispatch("install")
    except BaseException:
        # No service will use it (unsupported OS, launchctl/systemctl/schtasks
        # failed): don't leave the credential on disk.
        _forget_probe()
        raise


def cmd_uninstall(args):
    try:
        _dispatch("uninstall")
    finally:
        _forget_probe()   # even if the service step fails or the OS is unsupported


def cmd_status(args):
    _dispatch("status")
    saved = load_probe_config()
    if saved.get("token"):
        print(f"[i] Probe mode: registered for {saved.get('building')} (token saved in {PROBE_FILE}).")
    pending = LocalDropQueue().pending_count()
    if pending:
        print(f"[i] {pending} drop event(s) queued locally, waiting for the server.")


def main():
    parser = argparse.ArgumentParser(description="WhyPhy passive connectivity monitor")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run in the foreground (also the installed service's entry point)")
    run_p.add_argument("--building", default=None, help="Skip auto-detection/prompt and use this building")
    run_p.add_argument("--no-tray", action="store_true", help="Disable the tray icon even if available")
    run_p.add_argument("--probe-token", default=None,
                       help=f"Registered probe token (or set {PROBE_TOKEN_ENV}); needs --building")
    run_p.set_defaults(func=cmd_run)

    install_p = sub.add_parser("install", help="Start automatically at login/boot")
    install_p.add_argument("--probe-token", default=None,
                           help=f"Install as a registered probe (or set {PROBE_TOKEN_ENV}); "
                                "saved to ~/.whyphy/probe.json, not the service definition")
    install_p.add_argument("--building", default=None, help="The probe's registered building")
    install_p.set_defaults(func=cmd_install)
    sub.add_parser("uninstall", help="Remove the auto-start registration").set_defaults(func=cmd_uninstall)
    sub.add_parser("status", help="Is it installed/running?").set_defaults(func=cmd_status)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
