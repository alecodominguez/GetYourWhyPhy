# WhyPhy
[Click here to check it out](https://whyphy.app/)

**WhyPhy** (get it — the PHY layer, decoded for students) is a distributed WiFi performance mapping tool built for the University of Arizona campus. It crowdsources network metrics—such as Signal Strength, Download/Upload speeds, Latency, and Packet Loss—to identify the best (and worst) study spots across campus buildings.

The system consists of three main components working together to map campus connectivity:
1.  **The Client (`WhyPhy.py`):** A Python script run by users to perform localized network diagnostics.
2.  **The Backend (`server.py`):** A FastAPI server that receives results and stores them in a database.
3.  **The Server:** Hosted at `whyphy.app` behind a reverse proxy with automatic HTTPS (see `deploy/README.md`) — no more ngrok tunnel or dependence on a laptop staying awake.

## Research Paper

Our full paper, detailing the distributed software architecture, network normalization algorithm, and evaluation metrics, was prepared for the *University of Arizona Research Showcase (May 2026)*.

* **[Read the Full PDF Paper](./paper/GetYourWhyPhy_Paper.pdf)** (published under the project's original name, GetYourWhyPhy)
* **[View LaTeX Source Files](./paper/)**

## Setup for Contributors
The users gain knowledge on campus WiFi in exchange for their current WiFi information and Campus building location. Reports are only accepted from UA's campus network (campus Wi-Fi), so run the tools while connected to it. Follow these steps:

### 1. Install Dependencies
You will need Python 3 and a few libraries. From the repository folder, run:
```bash
pip install -r requirements.txt
```

### 2. Run the Collection Script
Execute the script and enter your current building or campus location when prompted:
```bash
python WhyPhy.py
```
*You get to know your WiFi rating plus tips in exchange for your WiFi speed data*

A run takes about a minute: a speed test, then two 20-ping runs side by side. If no speed test server answers, it retries twice and then says so instead of crashing; the window always stays open until you press Enter.

#### What the numbers mean
| Metric | How it's measured (client version 3, Dec 2026) | Scored? |
|---|---|---|
| Download / Upload | speedtest.net throughput test via `speedtest-cli`, through `speed_engine.py` | Yes (35% / 20%) |
| Latency | Median of 20 TCP-connect round-trip times to the same speed test server (no TLS, no HTTP), so it's the real round trip | Yes (30%) |
| Jitter | Mean absolute difference between consecutive round-trip times from those same 20 samples | Yes (10%) |
| Packet loss | One run of 20 pings to 8.8.8.8 | Yes (5%) |
| Latency under load | Median round-trip time sampled *while* the download runs (bufferbloat) | No |
| Wi-Fi hop | Jitter and loss of 20 pings to your default gateway: just the wireless link, the PHY layer, with nothing from the wider internet mixed in. Blank if the gateway ignores pings | No |

The report also names the speed test server it used and how far away it is. Each report sends that server's ID, so differences between servers can be told apart from differences between buildings.

### 3. (Optional) Passive background monitoring
For continuous connectivity-drop detection instead of one-off manual runs:
```bash
python passive_monitor.py run --building "Main Library"   # try it in the foreground first
python passive_monitor.py install                         # register as a login-time service
python passive_monitor.py status                          # check it's running
python passive_monitor.py uninstall                       # remove it
```
Opt-in only, visibly running, network-liveness only (no traffic inspection) - see the top of `passive_monitor.py` for the full transparency notes. For a menu-bar/tray status indicator: `pip install -r requirements-monitor.txt` first. If the building can't be auto-detected from the Wi-Fi access point, the installed service has nobody to ask, so confirm it works with `run` first.

### 4. (Optional) No install at all - WhyPhy Web Lite
For a 30-second throughput/latency check with nothing to download, visit [whyphy.app/lite](https://whyphy.app/lite). It covers less ground than the full tool (no BSSID auto-mapping, no real jitter/packet-loss), but there's nothing to install and no OS security warning. It can use your browser's location to fill in your building; the coordinates stay in your browser and only the building name is sent.

## Developer Setup (Server-side)
To run the central server on your own machine (needed to be running in real-time to gather data):

1.  **Environment:** Create and activate a virtual environment.
    ```bash
    python3 -m venv venv
    source venv/bin/activate
    ```
2.  **Install Requirements:**
    ```bash
    pip install -r requirements.txt
    ```
3.  **Start FastAPI:**
    ```bash
    uvicorn server:app --host 0.0.0.0 --port 8000
    ```
    The server only accepts reports from UA's network (`campus_network.py`), so local test submissions are rejected with a 403. To test locally, allow your own machine:
    ```bash
    WHYPHY_CAMPUS_NETWORKS=127.0.0.1/32,::1/128 uvicorn server:app --host 0.0.0.0 --port 8000
    ```
    Other optional settings: `WHYPHY_DB_PATH` (database file), `WHYPHY_ADMIN_TOKEN` (enables `/admin/*`), `WHYPHY_CLIENT_CONFIG` (path of the JSON file served at `/client-config`; default `data/client_config.json`) and `WHYPHY_LEADERBOARD_SCORE` (`legacy`, the default, or `current`; see `docs/UPDATING.md`).
4.  **Tests:** the client-side measurement code has an offline pytest suite (no speed tests, pings or uploads are run):
    ```bash
    pip install -r requirements-dev.txt
    python -m pytest
    ```
5.  **Desktop downloads:** the macOS and Windows zips in `downloads/` are built by the **Build desktop clients** GitHub Action (Actions tab → Run workflow); see "Rebuilding the desktop downloads" in `docs/UPDATING.md`.
6.  **Production deployment:** for the live `whyphy.app` deployment, see `deploy/README.md` — it covers hosting on an always-on VPS with Caddy + automatic HTTPS. For updating the live server after a push, see `docs/UPDATING.md`.

## Data & Analysis
The project stores logs in a SQLite database (`data/campus_wifi.db`, created automatically on first run). We use this data to:
* Generate a "Leaderboard" of the fastest campus buildings.
* Identify consistent dead zones in older campus infrastructure.
* **Potentially:** Build a Machine Learning model to predict network congestion based on the day of the week and time.

## Known Limitations
* **"On UA's network" is not "on campus."** The server accepts reports by checking the sender's IP address against UA's network ranges (`campus_network.py`). Someone off campus connected to the UA VPN also gets a UA address and passes the check, even though their result measures their home internet plus the VPN.
* **The building is still self-reported.** The network check proves a report came from UA's network, not which building it came from. The desktop client's BSSID mapping and Web Lite's location lookup help, but a contributor can still pick a different building.
* **Web Lite's location is approximate.** Phones usually locate within about 5-20 m; laptops (Wi-Fi based) more like 20-100 m. Lite fills in the closest building and offers the next closest as one-tap corrections, so double-check it between neighboring buildings.
* **Some buildings have no outline for location lookup.** `static/campus-buildings.json` (from UA's public campus map, plus OpenStreetMap for UAMC and the Visitor Center) covers 127 of the 141 buildings. Missing: restaurants inside other buildings (85 North, Cactus Grill, Radicchio, Slot Canyon Café), the Nanofabrication Core Facility, and Abrams, Biomedical Research Lab, Chavez, Comstock, Corleone Center, Geronimo, Jimenez Field, Sancet Stadium and Sierra. These can still be typed in by hand.
* **Probe readings are a different kind of data.** Registered probes (`manage_probes.py`) test one fixed spot every 30 minutes, so they're shown in their own "Automated monitoring" section over the last 7 days and never averaged into the crowdsourced ranking. One probe describes one spot in a building, not the whole building.
* **UA's IP ranges are a fixed list.** `campus_network.py` uses UA's published geofeed as of Dec 2026. If UA adds network ranges, on-campus reports from them will be rejected until the list is updated (or `WHYPHY_CAMPUS_NETWORKS` is set on the server).
* **Reports from before Dec 2026 were never network-checked.** They were recorded by the maintainers and are kept and shown as trusted (`campus_network` is empty for those rows).
* **Latency and jitter changed definition in client version 3 (Dec 2026).** Earlier clients reported speedtest-cli's own latency figure, which opens a new HTTPS connection per probe and divides the sum of three by six, so it came out about 1.5-2x the real round trip. Earlier jitter was the standard deviation of pings to 8.8.8.8. Version 3 numbers are therefore lower than older reports for the same network. Version 3 still sends speedtest-cli's figure (`st_ping_ms`), and the leaderboard ranks every report on a legacy-comparable score (version 3 reports scored with that figure and without jitter), so newer reports don't outrank older ones just for measuring latency correctly. Each report's own score is unchanged.
* **The speed test server can differ between runs** unless servers are pinned. speedtest-cli picks the lowest-latency of the five closest servers each time. Reports record which server was used, and the desktop app asks `whyphy.app/client-config` for a list of servers to prefer (empty until it's filled in).
* **The desktop app depends on speedtest.net servers that are being phased out for it.** It uses `speedtest-cli`, which is no longer maintained, and since Dec 2026 some speed test servers reject its requests outright. The app skips past dead servers (up to the 15 closest), but if every server near you has moved, it can't measure and says so. A self-hosted alternative is on the roadmap.
* **Older desktop downloads show a vague error off campus.** Builds from before Dec 2026 report a rejected off-campus submission as "Server error: 403"; rebuild the macOS/Windows downloads to get the clearer message.

---
*Maintained by Aleco Dominguez, Jaden Beil, RJ Edwards | University of Arizona*
