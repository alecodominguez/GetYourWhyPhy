# Updating the live server

## Push-to-deploy (normal path)
Pushing to `main` deploys automatically via `.github/workflows/deploy.yml`:
pull -> pip install -> restart -> service check -> public site check.
Watch it under the repo's **Actions** tab; a failed deploy turns red, shows the
last 30 service log lines, and GitHub emails you. Pushes that only touch
`paper/`, `docs/`, `*.md` or `.idea/` don't deploy. To redeploy without a new
commit: Actions -> "Deploy to whyphy.app" -> **Run workflow**.

The manual steps below are the fallback if Actions is down or a deploy fails.

### Push-to-deploy setup (one time)
On the VPS (as `aleco`):
```bash
# 1. whyphy needs a login shell for SSH (service accounts often have nologin)
getent passwd whyphy                       # last field is the shell
sudo usermod -s /bin/bash whyphy           # only if it showed nologin/false

# 2. Deploy-only SSH key, authorized for whyphy
sudo -u whyphy ssh-keygen -t ed25519 -N "" -C github-deploy -f /tmp/deploy_key
WH=$(getent passwd whyphy | cut -d: -f6)
sudo -u whyphy mkdir -p "$WH/.ssh" && sudo -u whyphy chmod 700 "$WH/.ssh"
sudo -u whyphy sh -c "cat /tmp/deploy_key.pub >> $WH/.ssh/authorized_keys && chmod 600 $WH/.ssh/authorized_keys"
sudo cat /tmp/deploy_key                   # copy ALL of this into DEPLOY_SSH_KEY
sudo rm /tmp/deploy_key /tmp/deploy_key.pub

# 3. Let whyphy restart the service and read its logs - nothing else
echo 'whyphy ALL=(root) NOPASSWD: /usr/bin/systemctl restart whyphy, /bin/systemctl restart whyphy, /usr/bin/journalctl -u whyphy -n 30 --no-pager' \
  | sudo tee /etc/sudoers.d/whyphy-deploy
sudo chmod 440 /etc/sudoers.d/whyphy-deploy
sudo visudo -cf /etc/sudoers.d/whyphy-deploy   # must say "parsed OK"
```
On GitHub: repo **Settings -> Secrets and variables -> Actions -> New repository secret**:
`DEPLOY_HOST` = `whyphy.app`, `DEPLOY_USER` = `whyphy`, `DEPLOY_SSH_KEY` = the private key above.

## Manual fallback

After pushing to `main`:

```bash
ssh aleco@whyphy.app
cd /opt/GetYourWhyPhy
sudo -u whyphy git pull origin main
sudo -u whyphy .venv/bin/pip install -r requirements.txt
sudo systemctl restart whyphy              # applies any pending migrations (see below)
sudo systemctl status whyphy
curl -s https://whyphy.app | head -c 200
```

## Database schema changes
`git pull` never touches the database, and `Base.metadata.create_all()` only
creates missing *tables*, not missing *columns*. Column changes and data
backfills are numbered migrations in `migrations.py`, and **the server
applies any pending ones when it starts** - so the restart at the end of a
deploy migrates the live database. Before each migration it writes a backup
next to the database (`campus_wifi.db.pre-v<N>-<time>.bak`). Every migration
is idempotent, and each one is a single transaction: if it fails, the
database is left as it was and the service fails to start (the deploy goes
red and shows the log).

**Before merging a schema change, dry-run it against a copy of the live
database** on your Mac (never the live file):
```bash
scp aleco@whyphy.app:/opt/GetYourWhyPhy/data/campus_wifi.db /tmp/live-copy.db
python migrations.py /tmp/live-copy.db --dry-run    # reports, changes nothing
```

The database file is owned by the `whyphy` user, so **run anything that
writes to it as `whyphy`** (`sudo -u whyphy ...`). Running it as `aleco`
fails with `attempt to write a readonly database`.

To undo a migration, stop the service, copy the `.pre-v<N>-...bak` file back
over `campus_wifi.db` as `whyphy`, deploy the previous code, and start it.

### Dec 2026: migrations 5 and 6 (speed engine, client version 3)
- **5** adds the speed test metadata columns and labels every existing row's
  `latency_method` (`st_http_half`, or `browser_fetch_mean` for Web Lite).
  No latency values change.
- **6** adds `score_legacy` / `score_adjusted_legacy`. Existing rows copy their
  current score, so the leaderboard doesn't move on deploy.
- After the deploy, check: `curl -s https://whyphy.app/api/data-quality`
  should list `by_latency_method` and `"leaderboard_score": "legacy"`.

### Dec 2026: migration 7 (registered probes)
- **7** adds the `probes` table and a nullable `wifi_logs.probe_id`. No existing
  row changes, and the leaderboard doesn't move until a probe reports.

## Server settings (environment variables)
Set them in a systemd drop-in, not in the committed `deploy/whyphy.service`:
```bash
sudo systemctl edit whyphy        # add lines under [Service], e.g.
#   Environment=WHYPHY_LEADERBOARD_SCORE=current
sudo systemctl restart whyphy
```
- `WHYPHY_LEADERBOARD_SCORE` - `legacy` (default) ranks every report on its
  legacy-comparable score so client-v3 reports don't outrank older ones just
  for measuring latency correctly. Switch to `current` once most reports are
  `tcp_connect_median` in `/api/data-quality`. Switching changes no data.
- `WHYPHY_CLIENT_CONFIG` - path of the file served at `/client-config`
  (default `data/client_config.json`).

## Pinning speed test servers (`/client-config`)
1. From campus Wi-Fi, list nearby servers: `speedtest-cli --secure --list | head -20`.
2. Write the chosen IDs (closest first) on the VPS, as `whyphy`:
   ```bash
   sudo -u whyphy tee /opt/GetYourWhyPhy/data/client_config.json <<'JSON'
   {"preferred_server_ids": [12345, 67890], "min_client_version": 3}
   JSON
   curl -s https://whyphy.app/client-config     # takes effect immediately, no restart
   ```
   Clients that started before the change pick it up on their next run.
   Invalid JSON is ignored (logged) and the defaults are served: no pinning.

Check the current columns (read-only, fine as `aleco`):

```bash
python3 -c "import sqlite3; c=sqlite3.connect('/opt/GetYourWhyPhy/data/campus_wifi.db'); print([r[1] for r in c.execute('PRAGMA table_info(wifi_logs)')])"
```

## Rebuilding the desktop downloads
Rebuild both zips whenever client code changes (`WhyPhy.py`, `speed_engine.py`,
`bssid_resolver.py`, `device_profile.py`, `net_helpers.py`, `scoring.py`,
`locations.py`, `contributor.py`); they have the server URL and the building
list compiled in.

1. Actions tab → **Build desktop clients** → **Run workflow** on `main` (it also
   runs on any pull request that touches client code).
2. When it's green, download the `WhyPhy_Windows.zip` and `WhyPhy_Mac.zip`
   artifacts from the run page. Each comes wrapped in an outer zip from GitHub;
   unzip it once to get the real file.
3. Copy them into `downloads/`, commit (mention the run ID), and merge. **Merging
   deploys**, and the new zips are live once the deploy is green.
4. Download one from https://whyphy.app and run it once from campus.

Each build embeds the WhyPhy icon (`static/brand/icon-512.png`). The Mac icon is
a Finder custom icon kept in the zip's `__MACOSX/` entry: it shows after a
double-click unzip, not after command-line `unzip`. The CI smoke check runs each
binary with no input, so it stops at the building prompt and never uploads.
Builds are unsigned: Gatekeeper/SmartScreen warnings still appear.

## Registering an automated probe
A probe is a device the project owns, left in one building to benchmark every
30 minutes. Its reports are ranked in their own "Automated monitoring" section
(last 7 days), never mixed into the crowdsourced ranking, and its building is
the one it was registered for, whatever the device sends. Get UITS's OK before
leaving hardware on campus Wi-Fi.

```bash
cd /opt/GetYourWhyPhy
sudo -u whyphy venv/bin/python manage_probes.py add --label lib-2f --building "Main Library"
sudo -u whyphy venv/bin/python manage_probes.py list
sudo -u whyphy venv/bin/python manage_probes.py revoke lib-2f   # stops accepting it; keeps its data
```
- `add` prints the token **once**; only its SHA-256 is stored. Lost token = revoke
  and add a new label (labels are never reused).
- The device sends it as the `X-Probe-Token` header on `POST /log-wifi`. A wrong or
  revoked token gets 401 (it is not stored as a crowdsourced report). Probes still
  have to be on UA's network.
- Health: `curl -s https://whyphy.app/admin/status -H "X-Admin-Token: $TOKEN"` lists
  each active probe's `last_seen` and `stale` (no report for 90 minutes).

On the device (a checkout of this repo with `requirements.txt` installed, on campus Wi-Fi):
```bash
# Try it in the foreground first: the first benchmark runs straight away.
WHYPHY_PROBE_TOKEN=<token> python passive_monitor.py run --building "Main Library" --no-tray
# Then make it permanent (starts at login/boot; Linux keeps it running after logout).
python passive_monitor.py install --probe-token <token> --building "Main Library"
python passive_monitor.py status      # shows "Probe mode: registered for ..."
python passive_monitor.py uninstall   # also deletes the saved token
```
- `install` saves the token and building to `~/.whyphy/probe.json` (mode 600),
  not to the launchd plist / systemd unit / scheduled task, so the token never
  sits on a command line. Precedence: `--probe-token`, then `WHYPHY_PROBE_TOKEN`,
  then that file.
- Probe mode needs `--building` (the registered one; an unrecognized name is
  refused) and never prompts or uses BSSID lookup. Drop events are still sent
  per building, without the token.
- If `install` fails, the saved token is deleted again; `uninstall` deletes it
  even when removing the service fails.
- If the server answers 401 (wrong or revoked token), the monitor stops with a
  message instead of retrying every 30 minutes. Revoke, `add` a new label, then
  `install` again with the new token.

## Gotchas learned the hard way
- `attempt to write a readonly database` = you ran a write as `aleco`. Re-run
  it with `sudo -u whyphy`. The `apport_python_hook` / `FileNotFoundError`
  text printed after it is Ubuntu's crash reporter choking on `python3 -c`
  one-liners; ignore it, the line above it is the real error.
- If you replace `data/campus_wifi.db` while the service is running, restart
  the service afterward - the running process keeps the old file open.
- `scp` runs on your Mac, not inside an SSH session.
- Keep `WHYPHY_ADMIN_TOKEN` only in `/etc/systemd/system/whyphy.service` on
  the server, never in the committed `deploy/whyphy.service`.
- Set `DEPLOY_USER` to `whyphy` (not `aleco`) if you use `deploy/deploy.yml`.
