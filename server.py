import hmac
import json
import os
import subprocess
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, FastAPI, Request, HTTPException, Header
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import (create_engine, event, text, Column, Integer, String, Float, Boolean,
                        DateTime, ForeignKey, Index, TypeDecorator, desc, func)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import declarative_base, sessionmaker

import migrations
import scoring
from campus_network import request_is_on_campus
from locations import CAMPUS_BUILDINGS, aliases_by_building
from locations import get_standard_name
from manage_probes import probe_token_sha256

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_path = os.path.join(BASE_DIR, "static")
downloads_path = os.path.join(BASE_DIR, "downloads")
templates_path = os.path.join(BASE_DIR, "templates")
data_path = os.path.join(BASE_DIR, "data")

# Ensure the SQLite data directory exists before the engine tries to open a
# file inside it. It's empty, so it's never tracked in git - a fresh clone
# (like on the VPS) won't have it, and SQLite will refuse to create the .db
# file inside a directory that doesn't exist yet.
os.makedirs(data_path, exist_ok=True)

# Remote-admin auth token, the digital key to modify the server. Set as an
# environment variable on the server (e.g. in the systemd unit's
# Environment= line - see deploy/whyphy.service).
# NEVER hardcode a real token in source control.
ADMIN_TOKEN = os.environ.get("WHYPHY_ADMIN_TOKEN")


def _check_admin(x_admin_token):
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=503, detail="Admin endpoints disabled: WHYPHY_ADMIN_TOKEN not set.")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid admin token.")


# Database Configuration (absolute path, so it doesn't depend on the
# working directory the service happens to be started from).
# WHYPHY_DB_PATH lets tests point the app at a throwaway database.
DB_PATH = os.environ.get("WHYPHY_DB_PATH", os.path.join(data_path, "campus_wifi.db"))
DATABASE_URL = f"sqlite:///{DB_PATH}"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    # SQLite ignores REFERENCES clauses unless this is switched on per connection.
    dbapi_conn.execute("PRAGMA foreign_keys = ON")


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class UTCDateTime(TypeDecorator):
    """SQLite has no timezone-aware datetime type, and SQLAlchemy's DateTime
    silently drops tzinfo. That meant .isoformat() produced e.g.
    "2026-11-07T23:00:00" with no "Z", which browsers parse as LOCAL time, so
    in Arizona every report looked 7 hours younger than it was.

    Convention: the database stores UTC wall-clock time (same on-disk format as
    before, so SQL strftime() still works); this type converts to UTC on the
    way in and re-attaches UTC on the way out."""
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value  # naive values are assumed to already be UTC

    def process_result_value(self, value, dialect):
        if value is not None:
            value = value.replace(tzinfo=timezone.utc)
        return value


def _utcnow():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Database Models
# ---------------------------------------------------------------------------
class Contributor(Base):
    """One anonymous WhyPhy install (random ID from contributor.py, or a
    per-browser random ID for Web Lite). Exists so "N independent
    confirmations" can mean N different contributors."""
    __tablename__ = "contributors"
    id = Column(String, primary_key=True)
    first_seen = Column(UTCDateTime, default=_utcnow)
    last_seen = Column(UTCDateTime, default=_utcnow)


class WiFiLog(Base):
    __tablename__ = "wifi_logs"
    id = Column(Integer, primary_key=True, index=True)
    location = Column(String)
    ssid = Column(String)
    bssid = Column(String, nullable=True, index=True)  # automated mapping
    download = Column(Float)
    upload = Column(Float)
    latency = Column(Float)
    jitter = Column(Float, nullable=True)
    packet_loss = Column(Float, nullable=True)
    # Validity flags: False = the raw value is known-bad (e.g. jitter = 0.0 from
    # a client with the old ping-parsing bug) and is excluded from `score`.
    jitter_valid = Column(Boolean, nullable=True)
    packet_loss_valid = Column(Boolean, nullable=True)
    score = Column(Float)                            # derived: recomputed by the server
    client_score = Column(Float, nullable=True)      # what the client claimed (audit only)
    score_adjusted = Column(Float, nullable=True)    # derived: device-relative score
    device_os = Column(String, nullable=True)        # device profiling
    device_wifi_standard = Column(String, nullable=True)
    source = Column(String, default="native")        # "native", "web_lite", "passive" or "probe"
    # Set only for source = "probe" (a registered device, see Probe).
    probe_id = Column(Integer, ForeignKey("probes.id"), nullable=True, index=True)
    contributor_id = Column(String, ForeignKey("contributors.id"), nullable=True, index=True)
    client_version = Column(Integer, nullable=True)
    # Whether the submitting IP was on UA's network (campus_network.py).
    # Every report is checked since Dec 2026, so new rows are always True;
    # NULL = recorded before the check existed (kept and shown as-is).
    campus_network = Column(Boolean, nullable=True)
    # Speed test metadata (client version 3+, migration 5). NULL for older
    # clients and Web Lite.
    server_id = Column(Integer, nullable=True)           # speedtest.net server
    server_sponsor = Column(String, nullable=True)
    server_distance_km = Column(Float, nullable=True)
    latency_loaded_ms = Column(Float, nullable=True)     # RTT during the download (not scored)
    st_ping_ms = Column(Float, nullable=True)            # speedtest-cli's own latency figure
    engine = Column(String, nullable=True)               # e.g. "speedtest-cli/2.1.3"
    # How `latency` was measured: "st_http_half" (speedtest-cli, client <= 2),
    # "tcp_connect_median" (speed_engine, client 3+), "browser_fetch_mean" (Web Lite).
    latency_method = Column(String, nullable=True)
    gateway_jitter_ms = Column(Float, nullable=True)     # wireless hop only (not scored)
    gateway_loss_pct = Column(Float, nullable=True)
    # Legacy-comparable scores (migration 6, scoring.compute_legacy_scores):
    # equal to score / score_adjusted for older clients; for client v3 they use
    # st_ping_ms as latency and leave jitter out. Derived, like score.
    score_legacy = Column(Float, nullable=True)
    score_adjusted_legacy = Column(Float, nullable=True)
    timestamp = Column(UTCDateTime, default=_utcnow)

    # Leaderboard + time-of-day queries filter/group by building, then time.
    __table_args__ = (Index("ix_wifi_logs_location_timestamp", "location", "timestamp"),)


class BSSIDVote(Base):
    """The M:N relationship between Contributor and access point (BSSID), with
    the building as an attribute of each vote. The composite primary key means
    the DATABASE refuses a second vote from the same contributor for the same
    BSSID; a re-vote replaces that contributor's earlier answer.

    `confirmations` is no longer stored anywhere: it's
        SELECT building, COUNT(*) FROM bssid_votes WHERE bssid = ? GROUP BY building
    so there's no counter to double-increment or lose an update on."""
    __tablename__ = "bssid_votes"
    contributor_id = Column(String, ForeignKey("contributors.id"), primary_key=True)
    bssid = Column(String, primary_key=True, index=True)
    building = Column(String, nullable=False)
    voted_at = Column(UTCDateTime, default=_utcnow)


class BSSIDSeed(Base):
    """Admin-asserted BSSID -> building mappings (POST /admin/seed-bssid).
    Kept separate from votes so a seed is never confused with crowd evidence."""
    __tablename__ = "bssid_seeds"
    bssid = Column(String, primary_key=True)
    building = Column(String, nullable=False)
    seeded_at = Column(UTCDateTime, default=_utcnow)


class DropEvent(Base):
    """Connectivity-drop events reported by the passive monitor."""
    __tablename__ = "drop_events"
    id = Column(Integer, primary_key=True, index=True)
    building = Column(String)
    contributor_id = Column(String, ForeignKey("contributors.id"), nullable=True)
    started_at = Column(UTCDateTime)
    ended_at = Column(UTCDateTime)
    duration_seconds = Column(Float)
    reported_at = Column(UTCDateTime, default=_utcnow)

    # Natural key: the monitor retries until it sees a 200, so the same event
    # can arrive twice (POST succeeded, response timed out). The database
    # rejects the duplicate instead of storing it twice.
    __table_args__ = (Index("uq_drop_events_building_started", "building", "started_at", unique=True),)


class Probe(Base):
    """A project-owned device left in one building to benchmark on a schedule.
    Registered on the VPS with manage_probes.py, which prints the token once;
    only its SHA-256 is stored. A report carrying a valid X-Probe-Token is
    stored as source = 'probe' for the probe's registered building, whatever
    building the request names. Keep in step with migrations.PROBES_DDL."""
    __tablename__ = "probes"
    id = Column(Integer, primary_key=True)
    label = Column(String, nullable=False, unique=True)
    building = Column(String, nullable=False)
    token_sha256 = Column(String, nullable=False, unique=True)
    created_at = Column(UTCDateTime, default=_utcnow)
    last_seen = Column(UTCDateTime, nullable=True)
    active = Column(Boolean, nullable=False, default=True)


Base.metadata.create_all(bind=engine)   # creates any tables that don't exist yet
migrations.upgrade(DB_PATH)             # alters/backfills tables that already did

# FastAPI App Initialization
app = FastAPI()
app.mount("/static", StaticFiles(directory=static_path), name="static")
app.mount("/downloads", StaticFiles(directory=downloads_path, check_dir=False), name="downloads")
templates = Jinja2Templates(directory=templates_path)


def _utc_iso(dt):
    """Unambiguous UTC ISO-8601 ("...Z") for the browser's relative-time code."""
    if not dt:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


templates.env.filters["utc_iso"] = _utc_iso

# Brand icons live in static/brand/, but browsers, phones and link-preview
# crawlers look for them at the site root (/favicon.ico, /apple-touch-icon.png,
# /og-image.png), so expose those few files there too.
brand_path = os.path.join(static_path, "brand")
ROOT_BRAND_FILES = ("favicon.ico", "favicon.svg", "apple-touch-icon.png",
                    "icon-192.png", "icon-512.png", "og-image.png")


def _brand_file_route(filename):
    def serve():
        return FileResponse(os.path.join(brand_path, filename),
                            headers={"Cache-Control": "public, max-age=86400"})
    return serve


for _name in ROOT_BRAND_FILES:
    app.add_api_route(f"/{_name}", _brand_file_route(_name), methods=["GET"],
                      include_in_schema=False)


@app.get("/site.webmanifest", include_in_schema=False)
def web_manifest():
    """Lets Android/Chrome use the larger icons for home-screen shortcuts."""
    return JSONResponse(
        {
            "name": "WhyPhy",
            "short_name": "WhyPhy",
            "description": "Crowdsourced Wi-Fi scores for every campus building.",
            "start_url": "/",
            "display": "browser",
            "background_color": "#FFFFFF",
            "theme_color": "#0C234B",
            "icons": [
                {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
            ],
        },
        media_type="application/manifest+json",
    )

CONFIRMATION_THRESHOLD = 3  # distinct contributors needed before auto-resolution is trusted
CAMPUS_UTC_OFFSET = "-7 hours"  # Arizona doesn't observe DST, so this is fixed year-round

# speedtest-cli's get_best_server() records 3600 s for every latency probe that
# fails, then averages 3 probes over 6: (3 * 3600 / 6) * 1000 = 1,800,000.0 ms.
# So 1800000.0 isn't a measurement, it's "no speedtest server answered".
# Anything above MAX_PLAUSIBLE_LATENCY_MS is rejected so older clients that
# don't filter it themselves can't poison the averages.
SPEEDTEST_FAILED_LATENCY_MS = 1_800_000.0
MAX_PLAUSIBLE_LATENCY_MS = 10_000.0

def _contributor_field():
    # Random per-install ID (contributor.py) or per-browser ID (lite.js).
    return Field(default=None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class WiFiData(BaseModel):
    location: str
    download: float = Field(ge=0)
    upload: float = Field(ge=0)
    latency: float
    # None = "couldn't be measured". Web Lite approximates jitter/packet loss
    # from fetch() round-trips (browsers can't send ICMP).
    jitter: float | None = Field(default=None, ge=0)
    packet_loss: float | None = Field(default=None, ge=0, le=100)
    # The client's own score is accepted for backwards compatibility and kept
    # for auditing, but the stored score is recomputed from the raw metrics.
    score: float | None = None
    ssid: str = "Unknown (Web Lite)"
    bssid: str | None = None
    score_adjusted: float | None = None   # ignored: recomputed server-side
    device_os: str | None = None
    device_wifi_standard: str | None = None
    source: Literal["native", "web_lite", "passive"] = "native"
    contributor_id: str | None = _contributor_field()
    client_version: int | None = None     # None = pre-Nov-2026 client (buggy jitter/loss parsing)
    # Speed test metadata, client version 3+ (Dec 2026). All optional so older
    # clients and Web Lite still validate. Only stored, never scored directly.
    server_id: int | None = Field(default=None, ge=0)
    server_sponsor: str | None = Field(default=None, max_length=200)
    server_distance_km: float | None = Field(default=None, ge=0)
    latency_loaded_ms: float | None = Field(default=None, gt=0, lt=MAX_PLAUSIBLE_LATENCY_MS)
    st_ping_ms: float | None = Field(default=None, gt=0, lt=MAX_PLAUSIBLE_LATENCY_MS)
    engine: str | None = Field(default=None, max_length=64)
    gateway_jitter_ms: float | None = Field(default=None, ge=0)
    gateway_loss_pct: float | None = Field(default=None, ge=0, le=100)

    @field_validator("latency")
    @classmethod
    def latency_must_be_real(cls, v):
        if v <= 0 or v >= MAX_PLAUSIBLE_LATENCY_MS:
            raise ValueError(
                f"latency {v} ms is not a real measurement "
                f"(speedtest-cli reports {SPEEDTEST_FAILED_LATENCY_MS} ms when every latency probe fails)")
        return v

    @field_validator("bssid")
    @classmethod
    def normalise_bssid(cls, v):
        return v.strip().lower() if v else None


class BSSIDVoteIn(BaseModel):
    bssid: str
    building: str
    contributor_id: str | None = _contributor_field()


class DropEventIn(BaseModel):
    building: str
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)
    contributor_id: str | None = _contributor_field()

    @model_validator(mode="after")
    def ended_after_started(self):
        if _as_utc(self.ended_at) < _as_utc(self.started_at):
            raise ValueError("ended_at is before started_at")
        return self


def _as_utc(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def assess_validity(data):
    """Which raw metrics can be trusted. Pre-Nov-2026 native clients
    (client_version is None) had two parsing bugs: jitter always came out 0.0,
    and on macOS/Linux packet loss came out as the ping COUNT (20.0)."""
    legacy_native = data.client_version is None and data.source != "web_lite"
    jitter_valid = data.jitter is not None and not (legacy_native and data.jitter == 0)
    packet_loss_valid = data.packet_loss is not None and not (
        legacy_native and data.packet_loss == 20.0 and (data.device_os or "") != "Windows")
    return jitter_valid, packet_loss_valid


def latency_method_for(data):
    """How this report's latency was measured. Keep in step with
    migrations.LATENCY_METHOD_BACKFILL, which labels rows stored before."""
    if data.source == "web_lite":
        return "browser_fetch_mean"
    if (data.client_version or 0) >= 3:
        return "tcp_connect_median"
    return "st_http_half"


def _touch_contributor(db, contributor_id):
    if not contributor_id:
        return
    now = _utcnow()
    db.execute(sqlite_insert(Contributor)
               .values(id=contributor_id, first_seen=now, last_seen=now)
               .on_conflict_do_update(index_elements=["id"], set_={"last_seen": now}))


def _record_bssid_vote(db, contributor_id, bssid, building):
    """One vote per (contributor, BSSID): INSERT, or replace that contributor's
    earlier answer. A single atomic statement, so concurrent requests can't
    lose each other's updates the way the old read-increment-write could."""
    db.execute(sqlite_insert(BSSIDVote)
               .values(contributor_id=contributor_id, bssid=bssid, building=building, voted_at=_utcnow())
               .on_conflict_do_update(index_elements=["contributor_id", "bssid"],
                                      set_={"building": building, "voted_at": _utcnow()}))


OFF_CAMPUS_DETAIL = ("WhyPhy only accepts reports from UA's campus network. Connect to campus "
                     "Wi-Fi (not cellular data or a home network) and try again.")


def require_campus_network(request: Request):
    """Every data submission (benchmarks, BSSID votes, drop events) must come
    from UA's network; see campus_network.py. Admin endpoints are exempt:
    they're token-protected and need to work from anywhere."""
    if not request_is_on_campus(request):
        raise HTTPException(status_code=403, detail=OFF_CAMPUS_DETAIL)


def _active_probe(token):
    """The active probe this X-Probe-Token belongs to, or a 401. A request that
    sends the header with a bad token is refused rather than stored as a
    crowdsourced report, so a misconfigured probe shows up as an error."""
    db = SessionLocal()
    try:
        probe = db.query(Probe).filter(Probe.token_sha256 == probe_token_sha256(token),
                                       Probe.active.is_(True)).first()
    finally:
        db.close()
    if probe is None:
        raise HTTPException(status_code=401, detail="Unknown or revoked probe token.")
    return probe


@app.post("/log-wifi", dependencies=[Depends(require_campus_network)])
def log_wifi(data: WiFiData, x_probe_token: str | None = Header(default=None)):

    probe = _active_probe(x_probe_token) if x_probe_token is not None else None
    if probe:
        # A probe's building is fixed when it's registered; the request can't move it.
        requested = get_standard_name(data.location)
        if requested != probe.building:
            print(f"[log-wifi] probe '{probe.label}' named '{data.location}'; "
                  f"recorded for its registered building {probe.building}")
        standard_name = probe.building
        data = data.model_copy(update={"source": "probe"})
    else:
        standard_name = get_standard_name(data.location)
        if not standard_name:
            raise HTTPException(status_code=400, detail=f"'{data.location}' is not a recognized UofA building.")

    jitter_valid, packet_loss_valid = assess_validity(data)
    raw = {
        "download": data.download, "upload": data.upload, "latency": data.latency,
        "jitter": data.jitter if jitter_valid else None,
        "packet_loss": data.packet_loss if packet_loss_valid else None,
    }

    latency_method = latency_method_for(data)
    score_legacy, score_adjusted_legacy = scoring.compute_legacy_scores(
        raw, latency_method, data.st_ping_ms, data.device_wifi_standard)

    db = SessionLocal()
    try:
        _touch_contributor(db, data.contributor_id)
        db.add(WiFiLog(
            location=standard_name, ssid=data.ssid, bssid=data.bssid,
            download=data.download, upload=data.upload, latency=data.latency,
            jitter=data.jitter, packet_loss=data.packet_loss,
            jitter_valid=jitter_valid, packet_loss_valid=packet_loss_valid,
            score=scoring.compute_score(raw),
            client_score=data.score,
            score_adjusted=scoring.compute_adjusted_score(raw, data.device_wifi_standard),
            device_os=data.device_os, device_wifi_standard=data.device_wifi_standard,
            source=data.source, probe_id=probe.id if probe else None,
            contributor_id=data.contributor_id,
            client_version=data.client_version, campus_network=True,
            server_id=data.server_id, server_sponsor=data.server_sponsor,
            server_distance_km=data.server_distance_km,
            latency_loaded_ms=data.latency_loaded_ms, st_ping_ms=data.st_ping_ms,
            engine=data.engine, latency_method=latency_method,
            score_legacy=score_legacy, score_adjusted_legacy=score_adjusted_legacy,
            gateway_jitter_ms=data.gateway_jitter_ms, gateway_loss_pct=data.gateway_loss_pct,
        ))

        # Automated Mapping: a human-initiated run that carries a BSSID is that
        # contributor's vote for the building they confirmed. Passive-monitor
        # runs and probe runs don't vote (nobody confirmed the building that
        # run), and anonymous legacy clients can't vote (nothing to deduplicate on).
        voted = bool(data.bssid and data.contributor_id and data.source not in ("passive", "probe"))
        if voted:
            _record_bssid_vote(db, data.contributor_id, data.bssid, standard_name)
        if probe:
            db.query(Probe).filter(Probe.id == probe.id).update({"last_seen": _utcnow()})

        db.commit()
        return {"status": "success", "recorded_as": standard_name, "bssid_vote_recorded": voted}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


def _resolve(db, bssid):
    """Derives a BSSID's building from the evidence instead of reading a
    stored counter. An admin seed wins; otherwise the building with the most
    distinct-contributor votes, if it has >= CONFIRMATION_THRESHOLD of them
    and strictly beats the runner-up."""
    seed = db.get(BSSIDSeed, bssid)
    tallies = db.query(BSSIDVote.building, func.count().label("votes")) \
        .filter(BSSIDVote.bssid == bssid) \
        .group_by(BSSIDVote.building).order_by(desc("votes")).all()
    top_building, top_votes = (tallies[0] if tallies else (None, 0))
    runner_up = tallies[1][1] if len(tallies) > 1 else 0
    total = sum(t[1] for t in tallies)
    if seed:
        return {"confirmed": True, "building": seed.building, "via": "admin_seed",
                "confirmations": top_votes if top_building == seed.building else 0, "total_votes": total}
    confirmed = top_votes >= CONFIRMATION_THRESHOLD and top_votes > runner_up
    return {"confirmed": confirmed, "building": top_building, "via": "votes" if confirmed else None,
            "confirmations": top_votes, "total_votes": total}


@app.get("/resolve-bssid/{bssid}")
def resolve_bssid(bssid: str):
    db = SessionLocal()
    try:
        r = _resolve(db, bssid.strip().lower())
        if r["confirmed"]:
            return {"confirmed": True, "building": r["building"], "confirmations": r["confirmations"]}
        return {"confirmed": False}
    finally:
        db.close()


@app.post("/vote-bssid", dependencies=[Depends(require_campus_network)])
def vote_bssid(vote: BSSIDVoteIn):
    """Stand-alone vote, used by the passive monitor's one-time building
    prompt. Pre-Nov-2026 WhyPhy.py also called this right after /log-wifi
    (without a contributor_id), which double-counted every run; those calls
    are now acknowledged but ignored."""
    standard_name = get_standard_name(vote.building)
    if not standard_name:
        raise HTTPException(status_code=400, detail="Unrecognized building.")
    if not vote.contributor_id:
        return {"status": "ignored", "reason": "votes need a contributor_id (update your WhyPhy client)"}
    db = SessionLocal()
    try:
        _touch_contributor(db, vote.contributor_id)
        _record_bssid_vote(db, vote.contributor_id, vote.bssid.strip().lower(), standard_name)
        db.commit()
        return {"status": "recorded"}
    finally:
        db.close()


@app.get("/covers-building/{building}")
def covers_building(building: str):
    """
    Reverse lookup: given a building, list every BSSID currently associated
    with it. A room commonly has more than one access point (band-steering,
    enterprise Wi-Fi load-balancing clients across radios), so a building
    legitimately "covers" several BSSIDs.
    """
    standard_name = get_standard_name(building)
    if not standard_name:
        raise HTTPException(status_code=400, detail="Unrecognized building.")
    db = SessionLocal()
    try:
        candidates = {b for (b,) in db.query(BSSIDVote.bssid).filter(BSSIDVote.building == standard_name).distinct()}
        candidates |= {b for (b,) in db.query(BSSIDSeed.bssid).filter(BSSIDSeed.building == standard_name)}
        rows = []
        for bssid in sorted(candidates):
            r = _resolve(db, bssid)
            if r["building"] == standard_name:
                rows.append({"bssid": bssid, "confirmations": r["confirmations"],
                             "total_votes": r["total_votes"], "confirmed": r["confirmed"]})
        return {"building": standard_name, "bssid_count": len(rows), "bssids": rows}
    finally:
        db.close()


@app.post("/admin/seed-bssid")
def admin_seed_bssid(vote: BSSIDVoteIn, x_admin_token: str = Header(default=None)):
    """
    Bootstraps a BSSID -> building mapping straight to "trusted" without
    waiting on CONFIRMATION_THRESHOLD organic votes. Admin-gated because it
    can silently relabel a room going forward.
    """
    _check_admin(x_admin_token)
    standard_name = get_standard_name(vote.building)
    if not standard_name:
        raise HTTPException(status_code=400, detail="Unrecognized building.")
    db = SessionLocal()
    try:
        db.merge(BSSIDSeed(bssid=vote.bssid.strip().lower(), building=standard_name, seeded_at=_utcnow()))
        db.commit()
        return {"status": "seeded", "bssid": vote.bssid.strip().lower(), "building": standard_name}
    finally:
        db.close()


@app.post("/log-drop", dependencies=[Depends(require_campus_network)])
def log_drop(event: DropEventIn):
    # Used to fall back to storing whatever string was sent; now a drop must
    # belong to a real building, same as a benchmark.
    standard_name = get_standard_name(event.building)
    if not standard_name:
        raise HTTPException(status_code=400, detail=f"'{event.building}' is not a recognized UofA building.")
    db = SessionLocal()
    try:
        _touch_contributor(db, event.contributor_id)
        result = db.execute(
            sqlite_insert(DropEvent).values(
                building=standard_name, contributor_id=event.contributor_id,
                started_at=_as_utc(event.started_at), ended_at=_as_utc(event.ended_at),
                duration_seconds=event.duration_seconds, reported_at=_utcnow(),
            ).on_conflict_do_nothing(index_elements=["building", "started_at"]))
        db.commit()
        # 200 either way so the client stops retrying; "duplicate" means we
        # already had it (a retry after a lost response).
        return {"status": "success" if result.rowcount else "duplicate"}
    finally:
        db.close()


@app.get("/lite", response_class=HTMLResponse)
def lite(request: Request):
    """WhyPhy Web Lite: a browser-only, zero-install throughput/latency check."""
    return templates.TemplateResponse(
        request=request,
        name="lite.html",
        context={"buildings": sorted(CAMPUS_BUILDINGS), "building_aliases": aliases_by_building()},
    )


@app.get("/ping")
def ping():
    """Tiny no-cache endpoint Web Lite hits repeatedly to approximate
    latency/jitter via fetch() round-trip timing (browsers can't send ICMP)."""
    return Response(content=b"{}", media_type="application/json",
                    headers={"Cache-Control": "no-store"})


# 4 MB generated once at import time so the download test measures the
# network, not server-side random generation.
_SPEEDTEST_PAYLOAD = os.urandom(4 * 1024 * 1024)


@app.get("/speedtest-download")
def speedtest_download():
    return Response(content=_SPEEDTEST_PAYLOAD, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store"})


@app.post("/speedtest-upload")
async def speedtest_upload(request: Request):
    # Reads and discards the body; the client times the transfer itself.
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
    return {"received_bytes": size}


# ---------------------------------------------------------------------------
# Aggregation queries
#
# 1. Native and Web Lite measure different paths (nearest speedtest.net
#    server vs. HTTPS round trips to whyphy.app), so the SQL groups by
#    measurement METHOD as well as building, and merge_methods() then blends
#    the two into one ranking with Web Lite down-weighted (METHOD_WEIGHTS).
#    Volunteer passive-monitor runs use the native pipeline, so they share
#    its method. Registered probes (source = 'probe') get their own method
#    and section: they post every 30 minutes from one spot, so they'd
#    otherwise either swamp or quietly re-weight the crowdsourced ranking.
#    Probe cards average only the last PROBE_WINDOW_DAYS, since what they
#    show is recent conditions.
# 2. Two-step (nested) aggregation: average per contributor first, then
#    across contributors, so one passive monitor (~48 runs/day) or one
#    enthusiastic tester counts once. In relational algebra:
#      γ location,method; AVG(a) ( γ location,method,who; AVG(score)→a (WiFiLog) )
#    Rows from anonymous legacy clients have no contributor_id, so each such
#    row counts as its own contributor ('row:<id>').
# ---------------------------------------------------------------------------
_METHOD = ("CASE WHEN source = 'web_lite' THEN 'web_lite' "
           "WHEN source = 'probe' THEN 'probe' ELSE 'native' END")
# A probe counts as one contributor however it's configured ('probe:' || NULL is NULL).
_WHO = "COALESCE('probe:' || probe_id, contributor_id, 'row:' || id)"
_NOT_PROBE = "COALESCE(source, '') != 'probe'"
PROBE_WINDOW_DAYS = 7
_IN_WINDOW = f"({_NOT_PROBE} OR timestamp >= datetime('now', '-{PROBE_WINDOW_DAYS} days'))"
# Off-campus reports are rejected at submission, so this only matters if a
# row was ever stored with campus_network = 0. Rows from before the check
# existed (campus_network IS NULL) are trusted and shown.
_VISIBLE = "(campus_network IS NULL OR campus_network = 1)"

# Which score the leaderboard and hourly view average. "legacy" (default)
# keeps client-v3 rows comparable with older ones (see scoring.py); switch to
# "current" once most reports come from v3 clients - /api/data-quality shows
# the split by latency_method.
LEADERBOARD_SCORE = os.environ.get("WHYPHY_LEADERBOARD_SCORE", "legacy").strip().lower()
if LEADERBOARD_SCORE not in ("legacy", "current"):
    raise RuntimeError("WHYPHY_LEADERBOARD_SCORE must be 'legacy' or 'current'")
_SCORE, _SCORE_ADJ = (("score_legacy", "score_adjusted_legacy") if LEADERBOARD_SCORE == "legacy"
                      else ("score", "score_adjusted"))

LEADERBOARD_SQL = text(f"""
    WITH per_contributor AS (
        SELECT location, {_METHOD} AS method, {_WHO} AS who,
               AVG({_SCORE}) AS a, AVG({_SCORE_ADJ}) AS a_adj, COUNT(*) AS n
        FROM wifi_logs
        WHERE {_SCORE} IS NOT NULL AND {_VISIBLE} AND {_IN_WINDOW}
        GROUP BY location, method, who
    )
    SELECT location, method,
           AVG(a) AS avg_score, AVG(a_adj) AS avg_score_adjusted,
           SUM(n) AS test_count, COUNT(*) AS contributor_count,
           COUNT(a_adj) AS adjusted_contributor_count
    FROM per_contributor
    GROUP BY location, method
    ORDER BY method, avg_score DESC
""")

HOURLY_SQL = text(f"""
    WITH per_contributor AS (
        SELECT location, {_METHOD} AS method,
               CAST(strftime('%H', timestamp, '{CAMPUS_UTC_OFFSET}') AS INTEGER) AS hour,
               {_WHO} AS who, AVG({_SCORE}) AS a, COUNT(*) AS n
        FROM wifi_logs
        WHERE {_SCORE} IS NOT NULL AND location = :building AND {_VISIBLE}
        GROUP BY location, method, hour, who
    )
    SELECT method, hour, ROUND(AVG(a), 1) AS avg_score,
           SUM(n) AS test_count, COUNT(*) AS contributor_count
    FROM per_contributor
    GROUP BY method, hour
    ORDER BY method, hour
""")


# How much one contributor's average counts in the merged building score, by
# method. Web Lite counts half (Dec 2026): it measures a different path, and on
# the 20 buildings that had both it averaged ~3 points below native, close
# enough not to need a shift, but it spread buildings only about half as much
# (SD 5.7 vs 10.7) and nearly every Lite building had a single contributor.
# Raise web_lite toward 1 once Lite measures the same path as the desktop
# client (shared LibreSpeed backend, ROADMAP section 7). Methods not listed
# here (e.g. probes) are never merged into the crowdsourced ranking.
METHOD_WEIGHTS = {"native": 1.0, "web_lite": 0.5}


def _weighted(parts, value_key, count_key):
    """Weighted mean of per-method averages, each standing for count_key
    contributors' own averages, so the result is a weighted mean over
    contributors. None when no part has a value."""
    num = den = 0.0
    for p in parts:
        if p[value_key] is None or not p[count_key]:
            continue
        w = METHOD_WEIGHTS[p["method"]] * p[count_key]
        num += w * p[value_key]
        den += w
    return num / den if den else None


# Low-data buildings rank lower (Dec 2026). A building is RANKED by its
# average pulled toward the campus average, as if it had PRIOR_CONTRIBUTORS
# extra contributors scoring exactly that average:
#     rank_score = (w * score + k * campus_avg) / (w + k)
# where w is its weighted contributor count (METHOD_WEIGHTS) and k is
# PRIOR_CONTRIBUTORS. One desktop contributor keeps 1/3 of the gap to the
# campus average, one Web Lite contributor 1/5, twenty-one contributors ~91%.
# The page still SHOWS the measured average; rank_score only orders the list,
# and buildings with w < k are flagged as having limited data.
PRIOR_CONTRIBUTORS = 2.0


def merge_methods(stats):
    """One leaderboard entry per building from LEADERBOARD_SQL's per-method
    rows, ordered by the confidence-adjusted rank_score (see above). Each
    entry keeps its per-method rows under "methods" for the breakdown.
    Absolute and device-adjusted scores are merged separately and never into
    each other."""
    by_building = {}
    for s in stats:
        if s["method"] in METHOD_WEIGHTS:
            by_building.setdefault(s["location"], []).append(s)
    merged = []
    for location, parts in by_building.items():
        parts.sort(key=lambda p: list(METHOD_WEIGHTS).index(p["method"]))
        merged.append({
            "location": location,
            "score": _weighted(parts, "avg_score", "contributor_count"),
            "score_adjusted": _weighted(parts, "avg_score_adjusted", "adjusted_contributor_count"),
            "weight": sum(METHOD_WEIGHTS[p["method"]] * p["contributor_count"] for p in parts),
            "test_count": sum(p["test_count"] for p in parts),
            "contributor_count": sum(p["contributor_count"] for p in parts),
            "methods": parts,
        })
    total_weight = sum(m["weight"] for m in merged)
    # The contributor-weighted campus average (same weights as the buildings).
    campus_avg = sum(m["weight"] * m["score"] for m in merged) / total_weight if total_weight else 0.0
    k = PRIOR_CONTRIBUTORS
    for m in merged:
        m["rank_score"] = (m["weight"] * m["score"] + k * campus_avg) / (m["weight"] + k)
        m["limited_data"] = m["weight"] < k
    merged.sort(key=lambda m: (-m["rank_score"], m["location"]))
    return merged


def _latest_probe_readings(db):
    """Most recent probe report per building, for the "last reading" line."""
    newest = db.query(func.max(WiFiLog.id)).filter(WiFiLog.source == "probe") \
        .group_by(WiFiLog.location)
    return {row.location: row for row in db.query(WiFiLog).filter(WiFiLog.id.in_(newest))}


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    db = SessionLocal()
    try:
        # Probes post every 30 minutes, so they'd fill this table on their own.
        logs = db.query(WiFiLog).filter(text(_VISIBLE), text(_NOT_PROBE)) \
            .order_by(desc(WiFiLog.timestamp)).limit(20).all()
        stats = [dict(r._mapping) for r in db.execute(LEADERBOARD_SQL)]
        latest = _latest_probe_readings(db)
        probe_stats = [{**s, "latest": latest.get(s["location"])}
                       for s in stats if s["method"] == "probe"]
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "logs": logs,
                "ranking": merge_methods(stats),
                "method_weights": METHOD_WEIGHTS,
                "prior_contributors": PRIOR_CONTRIBUTORS,
                "probe_stats": probe_stats,
                "probe_window_days": PROBE_WINDOW_DAYS,
                "score_attr": _SCORE,
                "buildings": sorted(CAMPUS_BUILDINGS),
                "building_aliases": aliases_by_building(),
                "leaderboard_score": LEADERBOARD_SCORE,
            }
        )
    finally:
        db.close()


@app.get("/api/hourly/{building}")
def hourly(building: str):
    """Average score by hour of day (Arizona time) for one building - the
    "categorized by building and time of day" view. Fast because of the
    composite (location, timestamp) index."""
    standard_name = get_standard_name(building)
    if not standard_name:
        raise HTTPException(status_code=400, detail="Unrecognized building.")
    db = SessionLocal()
    try:
        rows = [dict(r._mapping) for r in db.execute(HOURLY_SQL, {"building": standard_name})]
        return {"building": standard_name, "timezone": "America/Phoenix", "hours": rows}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Client configuration (Slice 7, Dec 2026)
# ---------------------------------------------------------------------------
# Desktop clients fetch this at startup so the speed test servers can be pinned
# (and a newer client recommended) without a client release. It lives in a
# small JSON file on the server, outside git, read on every request so an edit
# takes effect immediately:
#     {"preferred_server_ids": [12345, 67890], "min_client_version": 3}
# A missing or invalid file serves the defaults (no pinning = auto-select).
CLIENT_CONFIG_PATH = os.environ.get("WHYPHY_CLIENT_CONFIG",
                                    os.path.join(data_path, "client_config.json"))
DEFAULT_CLIENT_CONFIG = {"preferred_server_ids": [], "min_client_version": 3}


def load_client_config(path=None):
    path = path or CLIENT_CONFIG_PATH
    config = dict(DEFAULT_CLIENT_CONFIG)
    try:
        with open(path) as f:
            stored = json.load(f)
    except FileNotFoundError:
        return config
    except (OSError, ValueError) as e:
        print(f"[client-config] ignoring unreadable {path}: {e}")
        return config
    ids = stored.get("preferred_server_ids", []) if isinstance(stored, dict) else None
    version = stored.get("min_client_version", config["min_client_version"]) \
        if isinstance(stored, dict) else None
    if not (isinstance(ids, list) and all(isinstance(i, int) and not isinstance(i, bool) and i > 0
                                          for i in ids)):
        print(f"[client-config] ignoring {path}: preferred_server_ids must be a list of positive integers")
        return config
    if not (isinstance(version, int) and not isinstance(version, bool) and version >= 0):
        print(f"[client-config] ignoring {path}: min_client_version must be a non-negative integer")
        return config
    return {"preferred_server_ids": ids, "min_client_version": version}


@app.get("/client-config")
def client_config():
    return load_client_config()


@app.get("/api/campus-check")
def campus_check(request: Request):
    """Lets Web Lite tell the visitor up front whether their report will be
    accepted, instead of after a 30-second test."""
    return {"on_campus_network": request_is_on_campus(request)}


@app.get("/api/data-quality")
def data_quality():
    """How much of the stored data is flagged, by source - handy for the
    showcase and for checking the effect of the Nov 2026 fixes."""
    db = SessionLocal()
    try:
        rows = db.execute(text("""
            SELECT source,
                   COUNT(*) AS rows,
                   SUM(CASE WHEN jitter_valid = 0 THEN 1 ELSE 0 END) AS jitter_flagged,
                   SUM(CASE WHEN packet_loss_valid = 0 THEN 1 ELSE 0 END) AS packet_loss_flagged,
                   SUM(CASE WHEN contributor_id IS NULL THEN 1 ELSE 0 END) AS anonymous_legacy_rows,
                   SUM(CASE WHEN campus_network = 1 THEN 1 ELSE 0 END) AS from_campus_network,
                   SUM(CASE WHEN campus_network = 0 THEN 1 ELSE 0 END) AS from_off_campus
            FROM wifi_logs GROUP BY source ORDER BY source
        """))
        by_method = db.execute(text("""
            SELECT latency_method, COUNT(*) AS rows FROM wifi_logs
            GROUP BY latency_method ORDER BY latency_method
        """))
        return {"by_source": [dict(r._mapping) for r in rows],
                "by_latency_method": [dict(r._mapping) for r in by_method],
                "leaderboard_score": LEADERBOARD_SCORE}
    finally:
        db.close()


@app.get("/view-log")
def view_log():
    with open("debug_log.txt", "r") as f:
        return f.read()


# ---------------------------------------------------------------------------
# Remote administration (see roadmap doc for the full security discussion).
# Deliberately narrow: report status and trigger a `systemctl restart`, and
# nothing else. No shell, no arbitrary commands, disabled unless
# WHYPHY_ADMIN_TOKEN is set. A convenience on top of SSH, not a replacement.
# ---------------------------------------------------------------------------
@app.get("/admin/status")
def admin_status(x_admin_token: str = Header(default=None)):
    _check_admin(x_admin_token)
    try:
        out = subprocess.check_output(
            ["systemctl", "is-active", "whyphy"], text=True, timeout=5
        ).strip()
    except subprocess.CalledProcessError as e:
        out = e.output.strip() if e.output else "unknown"
    except (OSError, subprocess.TimeoutExpired):   # no systemctl (dev machine) or hung
        out = "unknown"
    return {"service": "whyphy", "state": out, "probes": probe_health()}


# A probe benchmarks every 30 minutes; three missed runs means look at it.
PROBE_STALE_MINUTES = 90


def probe_health(now=None):
    """Read-only: each active probe's building, last report and whether it's
    gone quiet. Part of /admin/status, so no new admin capability."""
    now = now or _utcnow()
    db = SessionLocal()
    try:
        probes = db.query(Probe).filter(Probe.active.is_(True)).order_by(Probe.id).all()
    finally:
        db.close()
    return [{"label": p.label, "building": p.building, "last_seen": _utc_iso(p.last_seen) or None,
             "stale": p.last_seen is None
                      or (now - p.last_seen).total_seconds() > PROBE_STALE_MINUTES * 60}
            for p in probes]


@app.post("/admin/restart")
def admin_restart(x_admin_token: str = Header(default=None)):
    _check_admin(x_admin_token)
    # Requires passwordless sudo scoped ONLY to `systemctl restart whyphy`
    # (see deploy/README.md).
    subprocess.Popen(["sudo", "/bin/systemctl", "restart", "whyphy"])
    return {"status": "restart_triggered"}
