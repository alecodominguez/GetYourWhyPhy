r"""
File: WhyPhy.py
Purpose: This file mainly gets the current WiFi data from the connection between any given device
in the form of ssid, signal strength, upload speed, download speed, and latency using the 3rd party library
"speedtest.cli". Furthermore, the program has methods to measure jitter, and packet loss based off the
"host" measure. This requires more precise calculations that measure the ates of change over time but are
key to proper WiFi. All these data points are too much to process for a user so we create a rating that takes all of
these into a single value. We take this values, convert them to a value within a range (0-100) and
finally apply them to a weighted scale to have an accurate final value of WiFi quality. This file
prints the individual WiFi assesment report for the user to see. Lastly, we take the adapted raw
data and export it to the server as a "request".

CHANGELOG (Dec 2026, client version 3 - speed engine):
  - The speed test now runs through speed_engine.py: retries with backoff, a
    per-attempt deadline and a total time budget, and a latency check BEFORE
    download/upload instead of after.
  - Latency is now the median TCP-connect round-trip time to the test server.
    speedtest-cli's own figure (one new HTTPS connection per probe, summed and
    divided by 6) came out ~1.5-2x the real RTT. It is still sent as
    st_ping_ms so the server can keep older rows comparable.
  - Also sent: the test server (id, sponsor, distance), latency under load,
    bytes moved, the number of attempts and the engine name.
  - At startup the client asks whyphy.app/client-config (3 s timeout) which
    speed test servers to prefer, so every building is tested against the
    same servers; if that fails it falls back to auto-selection. It also says
    when a newer WhyPhy should be downloaded.
  - A failed speed test or any unexpected error prints a message and the
    window stays open until Enter (it used to crash and close).
  - Jitter: the SCORED jitter now comes from speed_engine - the mean absolute
    difference between consecutive TCP-connect RTTs to the same server the
    throughput test used. (v2 scored the standard deviation of ICMP pings to
    8.8.8.8, so v2 and v3 jitter aren't directly comparable.)
  - Packet loss: one 20-ping run to 8.8.8.8 (it used to be two runs, 10 + 20
    pings). That run is now only used for packet loss.
  - Also sent, not scored: jitter and loss to the default gateway, which
    isolates the wireless hop. None when the gateway can't be found or
    doesn't answer pings.

CHANGELOG (Nov 2026, data-quality pass):
  - measure_jitter() parsed only the last ping line, so jitter was always 0.0.
  - measure_packet_loss() returned the packet COUNT (20) on macOS/Linux.
  - Removed the extra /vote-bssid call: /log-wifi already records the vote,
    so each run was counted as two confirmations.
  - Payload now carries an anonymous contributor_id and client_version.
  - Scoring moved to scoring.py (shared with the server).

CHANGELOG (previous revision):
  - Added BSSID capture to get_signal_info() so bssid_resolver.py can attempt
    Automated Mapping before falling back to the manual building prompt.
  - Added device_profile integration so the exported payload carries a
    device-relative score alongside the original absolute score.
  - export_to_server() now points at the whyphy.app deployment
    instead of the ngrok tunnel (see deploy/README.md for the migration).

requirements (install via conda/pip):
    1. clone the repository
    2. "cd [INSERT FILEPATH]"
    3. activate virtual environment
        a. "macOS --> source .venv/bin/activate"
        b. "Windows --> .\venv\Scripts\Activate"
            i. if error, run: "Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process"
    4. "pip install -r requirements.txt"
        a. this contains speedtest-cli and other dependencies
    5. python WhyPhy.py
"""
import requests  # needed to "push" data collected to database
import time  # this is used to time how long the speed test takes
import socket  # low-level networking (imported but available for future use maybe)
import subprocess  # lets us run terminal commands like "ping" from within Python
import platform  # detects the OS (Windows / macOS / Linux) so we use the right commands
import psutil  # reads system info like network stats (this has to be installed separately)
import datetime  # gives each run a specific date
import re
import locations  # Verify the location is on campus
import os
import certifi
from concurrent.futures import ThreadPoolExecutor

import bssid_resolver     # Automated Mapping
import contributor        # anonymous per-install ID (for one-vote-per-contributor)
import device_profile     # Device Profiling
import net_helpers        # default gateway + ping parsing (shared with passive_monitor)
import scoring

# fix to set the SSL certificate path to the one provided by the certifi bundle
os.environ['SSL_CERT_FILE'] = certifi.where()

# DEPENDENCIES
# ensure speedtest.cli is installed (speed_engine imports it). We catch the
# error to help the user install it.
try:
    import speed_engine
except ImportError:
    print(
        "Missing dependency. Install all dependencies by running ")
    raise SystemExit(1)

# SCORING
# Weights, thresholds and the 0-100 linear mapping now live in scoring.py so the
# client, the passive monitor and the server all use one definition (the
# server recomputes the stored score from the raw metrics).
from scoring import WEIGHTS, THRESHOLDS, clamp, score_metric  # noqa: E402  (re-exported)

# Bumped whenever the measurement code changes in a way the server should know
# about. 2 = jitter/packet-loss parsing fixed (Nov 2026); clients that send no
# version are treated as having the old parsing bugs. 3 = speed_engine:
# latency is the median TCP-connect RTT, plus test-server metadata (Dec 2026).
CLIENT_VERSION = 3

SERVER_BASE = "https://whyphy.app"
CLIENT_CONFIG_TIMEOUT_S = 3

# Fields from speed_engine.SpeedResult that are uploaded alongside the metrics.
SPEED_META_FIELDS = ("server_id", "server_sponsor", "server_distance_km",
                     "latency_loaded_ms", "st_ping_ms", "engine",
                     "bytes_received", "bytes_sent", "attempts")
# Wireless-hop measurements (ping to the default gateway). Sent, not scored.
GATEWAY_FIELDS = ("gateway_jitter_ms", "gateway_loss_pct")


# NETWORK MEASUREMENT FUNCTIONS
def fetch_client_config():
    """The server's client config, or None if it can't be fetched in time.
    Never raises: a missing config just means auto-selecting servers."""
    try:
        resp = requests.get(f"{SERVER_BASE}/client-config", timeout=CLIENT_CONFIG_TIMEOUT_S)
        resp.raise_for_status()
        config = resp.json()
    except (requests.exceptions.RequestException, ValueError):
        return None
    return config if isinstance(config, dict) else None


def preferred_server_ids(config, log=print):
    """Pinned speed test server IDs from the config; None = use
    speed_engine.PREFERRED_SERVER_IDS (empty = auto-select). Also tells the
    user when the server asks for a newer client."""
    if not config:
        return None
    min_version = config.get("min_client_version")
    if isinstance(min_version, int) and CLIENT_VERSION < min_version:
        log(f"[i] A newer WhyPhy is available (you have version {CLIENT_VERSION}). "
            f"Download it from {SERVER_BASE} for the most accurate results.")
    ids = config.get("preferred_server_ids")
    if isinstance(ids, list) and all(isinstance(i, int) for i in ids):
        return ids
    return None


def measure_speed(preferred_ids=None):
    """Runs the speed test through speed_engine (retries, deadline, server
    metadata). Returns a speed_engine.SpeedResult, or None if no speed test
    server could be reached. Never raises."""
    return speed_engine.run_speedtest(preferred_ids=preferred_ids)


def measure_ping_stats(host="8.8.8.8", count=20):
    """One ping run to `host`. Returns (jitter_ms, loss_pct); either is None
    when it couldn't be measured, so a failed measurement is never scored as
    perfect.

    Jitter uses the same definition as speed_engine.jitter_ms (mean absolute
    difference of consecutive RTTs). Since Dec 2026 (client v3) the SCORED
    jitter comes from speed_engine; this run to 8.8.8.8 supplies packet loss.

    Earlier bugs, fixed Nov 2026: jitter parsed only the last line of output
    (always 0.0), and packet loss returned the packet count (20) on
    macOS/Linux. The regexes in net_helpers read every reply line and the
    number in front of the "%".
    """
    rtts, loss = net_helpers.ping_stats(host, count=count)
    jitter = speed_engine.jitter_ms(rtts)
    return (round(jitter, 2) if jitter is not None else None), loss


def measure_gateway_stats(count=20):
    """(jitter_ms, loss_pct) to the default gateway - the wireless hop only.
    (None, None) if there's no gateway or it doesn't answer pings (many
    campus gateways drop ICMP, which would otherwise look like 100% loss)."""
    gateway = net_helpers.default_gateway()
    if not gateway:
        return None, None
    rtts, loss = net_helpers.ping_stats(gateway, count=count)
    if not rtts:
        return None, None
    jitter = speed_engine.jitter_ms(rtts)
    return (round(jitter, 2) if jitter is not None else None), loss


# Kept for anything that still imports the old names.
def measure_jitter(host="8.8.8.8", count=10):
    return measure_ping_stats(host, count)[0]


def measure_packet_loss(host="8.8.8.8", count=20):
    return measure_ping_stats(host, count)[1]


def get_signal_info():
    """Returns (ssid, signal, bssid). BSSID is what powers Automated Mapping
    in bssid_resolver.py - it's the MAC address of the specific access point
    radio the device is associated with, which stays fixed to a physical
    location even though signal strength and SSID name don't."""
    os_name = platform.system()
    ssid = "Unknown"
    signal = "N/A"
    bssid = None

    try:
        if os_name == "Windows":
            # Windows: uses 'netsh'
            cmd = "netsh wlan show interfaces"
            output = subprocess.check_output(cmd, shell=True).decode('cp1252')

            for line in output.split('\n'):
                if " SSID" in line and "BSSID" not in line:
                    ssid = line.split(":")[1].strip()
                if "Signal" in line:
                    signal = line.split(":")[1].strip()  # Returns percentage (e.g. 90%)
                if "BSSID" in line:
                    bssid = line.split(":", 1)[1].strip().lower()

        elif os_name == "Darwin":
            try:
                cmd = "/usr/sbin/system_profiler SPAirPortDataType"
                output = subprocess.check_output(cmd, shell=True).decode()
                lines = [line.strip() for line in output.split('\n') if line.strip()]
                for i in range(len(lines)):
                    # 1. Improved SSID Parsing
                    # 'Current Network Information:' is the parent label.
                    # The very next line in system_profiler is usually the SSID itself.
                    if "Current Network Information:" in lines[i]:
                        if i + 1 < len(lines):
                            # The SSID usually ends in a colon in the profiler; we remove it
                            potential_ssid = lines[i + 1].replace(":", "").strip()
                            if "Network Type" not in potential_ssid:
                                ssid = potential_ssid
                    # 2. Signal to Percentage Math
                    if "Signal / Noise:" in lines[i]:
                        raw_dbm = lines[i].split(":")[1].split("/")[0].strip().replace(" dBm", "")
                        dbm_int = int(raw_dbm)
                        # Linear mapping: -50dBm (100%) to -100dBm (0%)
                        quality = max(0, min(100, 2 * (dbm_int + 100)))
                        signal = f"{quality}%"
                    # 3. BSSID
                    if "BSSID:" in lines[i]:
                        bssid = lines[i].split(":", 1)[1].strip().lower()
            except Exception:
                pass

        elif os_name == "Linux":
            # Linux: uses 'nmcli' (Network Manager)
            cmd = "nmcli -t -f active,ssid,signal,bssid dev wifi"
            output = subprocess.check_output(cmd, shell=True).decode()

            for line in output.split('\n'):
                if line.startswith("yes"):
                    parts = line.split(":")
                    ssid = parts[1]
                    signal = f"{parts[2]}%"
                    if len(parts) > 3:
                        bssid = parts[3].lower()

    except Exception:
        # If a command fails or a tool isn't installed, we fail gracefully
        pass

    return ssid, signal, bssid


# SHARED PIPELINE (used by run_once() below and passive_monitor.run_full_benchmark)
def collect_measurements(progress=print):
    """Speed test, then the two ping runs side by side. Returns a dict with
    "speed" (speed_engine.SpeedResult), "raw" (the five scored metrics) and
    the unscored gateway fields - or None if no speed test server answered,
    in which case nothing should be scored or uploaded."""
    ids = preferred_server_ids(fetch_client_config(), log=progress)
    progress("[1/2] Speed Test...")
    speed = measure_speed(preferred_ids=ids)
    if speed is None:
        return None

    progress("[2/2] Packet Loss (and the Wi-Fi hop to your router)...")
    # Both ping runs take ~20 s, so run them side by side.
    with ThreadPoolExecutor(max_workers=2) as pool:
        internet = pool.submit(measure_ping_stats)
        gateway = pool.submit(measure_gateway_stats)
        _, packet_loss = internet.result()
        gateway_jitter, gateway_loss = gateway.result()

    raw = {
        "download": speed.download_mbps, "upload": speed.upload_mbps,
        "latency": speed.latency_ms,
        "jitter": speed.jitter_ms,   # scored jitter: same server as the throughput test
        "packet_loss": packet_loss,
    }
    return {"speed": speed, "raw": raw,
            "gateway_jitter_ms": gateway_jitter, "gateway_loss_pct": gateway_loss}


def build_export(measured, ssid, bssid, profile):
    """Everything export_to_server() sends, from collect_measurements()'s
    result. Scores come from scoring.py (the server recomputes them anyway);
    the absolute and device-relative scores are kept separate."""
    raw = measured["raw"]
    data = dict(raw)
    data["score"] = scoring.compute_score(raw)
    data["score_adjusted"] = scoring.compute_adjusted_score(raw, profile["wifi_standard"])
    data["ssid"] = ssid
    data["bssid"] = bssid
    data["device_os"] = profile["os"]
    data["device_wifi_standard"] = profile["wifi_standard"]
    data.update({k: getattr(measured["speed"], k) for k in SPEED_META_FIELDS})
    data.update({k: measured[k] for k in GATEWAY_FIELDS})
    return data


# UI / FORMATTIng
def bar(score, width=30):
    """Generates a visual progress bar: [████░░░]"""
    filled = int(clamp(score, 0, 100) / 100 * width)
    return "█" * filled + "░" * (width - filled)


def grade(score):
    """Maps the 0-100 numerical score to a traditional letter grade."""
    if score >= 90: return "A+", "Excellent"
    if score >= 80: return "A", "Great"
    if score >= 70: return "B", "Good"
    if score >= 60: return "C", "Fair"
    if score >= 45: return "D", "Poor"
    return "F", "Very Poor"


def export_to_server(data, location_name, source="native", probe_token=None):
    """
    Sends the collected metrics to the FastAPI central server. Returns the
    HTTP status code, or None if the server couldn't be reached.

    The server records the BSSID -> building vote itself from this one request
    (once per contributor per BSSID), so there is no separate /vote-bssid call
    any more. Sending both used to count every run as two confirmations.

    probe_token: a registered probe's token (passive_monitor only), sent as
    X-Probe-Token. The server then stores the report as source='probe' for the
    probe's registered building; `source` here stays "passive".
    """
    URL = f"{SERVER_BASE}/log-wifi"
    payload = {
        "location": location_name,
        "download": data["download"],
        "upload": data["upload"],
        "latency": data["latency"],
        "jitter": data["jitter"],            # None = couldn't be measured
        "packet_loss": data["packet_loss"],  # None = couldn't be measured
        "score": data["score"],              # informational; server recomputes
        "ssid": data["ssid"],
        "bssid": data.get("bssid"),
        "score_adjusted": data.get("score_adjusted"),
        "device_os": data.get("device_os"),
        "device_wifi_standard": data.get("device_wifi_standard"),
        "contributor_id": contributor.get_contributor_id(),
        "client_version": CLIENT_VERSION,
        "source": source,
    }
    # Speed test metadata (client version 3+). Older servers ignore these.
    payload.update({k: data.get(k) for k in SPEED_META_FIELDS + GATEWAY_FIELDS})

    headers = {"X-Probe-Token": probe_token} if probe_token else None

    try:
        response = requests.post(URL, json=payload, headers=headers, timeout=10)
        try:
            server_response = response.json()
        except ValueError:
            server_response = {}
        if response.status_code == 200 and server_response.get("status") == "success":
            print(f"\n[✓] Data successfully synced to central database.")
        elif response.status_code in (400, 403, 422):
            # 403 = not on UA's campus network (the server only accepts
            # reports from campus Wi-Fi); the detail says what to do.
            print(f"\n[!] Rejected: {server_response.get('detail')}")
        elif response.status_code == 401:
            # Only sent with a probe token: wrong, or revoked on the server.
            print(f"\n[!] Probe token rejected: {server_response.get('detail')}")
        else:
            print(f"\n[!] Server error: {response.status_code}")
        return response.status_code

    except requests.exceptions.RequestException:
        print(f"\n[!] Connection failed: Could not reach the server.")
        return None


# MAIN EXECUTION
def main():
    """Runs one test. Whatever happens, the window stays open until Enter, so a
    double-clicked client never vanishes before the user can read why."""
    try:
        run_once()
    except KeyboardInterrupt:
        print("\n[!] Cancelled.")
        return
    except Exception as e:
        print(f"\n[!] Something went wrong and the test stopped ({type(e).__name__}: {e}).")
        print("    Nothing was uploaded. Please try again.")
    # keeps terminal open so user can view personalized report
    try:
        input("\nPress Enter to close this window...")
    except (EOFError, KeyboardInterrupt):
        pass


def run_once():
    # 1. Initialization and Signal Check
    ssid, signal, bssid = get_signal_info()
    print("-" * 30)
    print(f"Connected to: {ssid}")
    print(f"Signal Strength: {signal}")
    print("-" * 30)

    # NEW: try Automated Mapping via BSSID before falling back to manual entry
    location_name = bssid_resolver.resolve_building(bssid)
    if location_name:
        print(f"[i] Auto-detected building from BSSID: {location_name}")
        confirm = input("Press Enter to confirm, or type a different building: ").strip()
        if confirm:
            location_name = confirm
    else:
        location_name = input("Enter your current building/location: ").strip()

    # 2. Data Gathering
    measured = collect_measurements()
    if measured is None:
        print("\n[!] Couldn't reach a speed test server, so nothing was measured or uploaded.")
        print("    Check that you're connected to Wi-Fi, then try again.")
        return
    speed, raw_data = measured["speed"], measured["raw"]
    download, upload, latency = raw_data["download"], raw_data["upload"], raw_data["latency"]
    jitter, packet_loss = raw_data["jitter"], raw_data["packet_loss"]
    gateway_jitter, gateway_loss = measured["gateway_jitter_ms"], measured["gateway_loss_pct"]

    # 3. Scoring Logic (shared with the server via scoring.py; a metric that
    # couldn't be measured is left out and the remaining weights renormalised).
    # Device Profiling - device-relative score, shown alongside (never
    # instead of) the absolute score so the leaderboard stays comparable.
    profile = device_profile.get_device_profile()
    export_data = build_export(measured, ssid, bssid, profile)
    sub_scores = scoring.sub_scores(raw_data)
    total = export_data["score"]
    score_adjusted = export_data["score_adjusted"]
    letter, label = grade(total)

    # 4. Final Report Output
    SEP = "═" * 58
    print(f"\n{SEP}\n  DETAILED NETWORK REPORT\n{SEP}")

    # This dictionary maps your raw keys to human-readable names and units
    display_labels = {
        "download": ("Download Speed", f"{download} Mbps"),
        "upload": ("Upload Speed", f"{upload} Mbps"),
        "latency": ("Latency (Ping)", f"{latency} ms"),
        "jitter": ("Jitter", f"{jitter} ms" if jitter is not None else "n/a"),
        "packet_loss": ("Packet Loss", f"{packet_loss}%" if packet_loss is not None else "n/a"),
    }

    # The loop that brings back the [███░░] bars
    for metric, (name, measured) in display_labels.items():
        w = WEIGHTS[metric]
        if metric not in sub_scores:
            print(f"  {name:<18} {measured:>12}   (not measured - left out of the score, weight {w}%)")
            continue
        s = sub_scores[metric]
        print(f"  {name:<18} {measured:>12}   [{bar(s, 20)}] {s:5.1f}/100  (weight {w}%)")

    loaded = f"{speed.latency_loaded_ms} ms" if speed.latency_loaded_ms is not None else "n/a"
    print(f"  {'Latency under load':<18} {loaded:>12}   (not scored: latency while downloading)")
    if gateway_jitter is not None:
        print(f"  {'Wi-Fi hop':<18} {gateway_jitter:>9} ms   (not scored: jitter to your router,"
              f" {gateway_loss}% loss)")
    print(f"  Test server: {speed.server_sponsor} ({speed.server_name}), "
          f"{speed.server_distance_km} km away")

    print(SEP)
    print(f"  OVERALL SCORE: {total}/100 [{letter}] - {label}")
    print(f"  {bar(total, 50)}")
    if score_adjusted is not None:
        print(f"  (Relative to your {profile['wifi_standard']} adapter: {score_adjusted}/100)")
    print(SEP)

    matched_building = locations.get_standard_name(location_name)

    if matched_building:
        # If found, use the matched_building (e.g., "the rec" -> "South Rec")
        # /log-wifi also records this run as this contributor's BSSID vote.
        export_to_server(export_data, matched_building)
    else:
        print(f"\n[!] '{location_name}' isn't a recognized UofA building, so this run wasn't uploaded.")

if __name__ == "__main__":
    main()
