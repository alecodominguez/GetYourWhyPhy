"""
File: speed_engine.py
Purpose: Hardened wrapper around speedtest-cli 2.1.3 for WhyPhy.

Why it exists (see the Nov 30 2026 audit):
  * speedtest-cli's `results.ping` is not a round-trip time. get_best_server()
    opens a NEW connection per probe (TCP + TLS handshake with secure=True),
    times 3 probes, then divides the sum by 6. The number it gives you is
    roughly 1.5-2x the real RTT on HTTPS, and is 1,800,000 ms when every
    probe fails.
  * The old client only checked for that failure AFTER it had already run
    download + upload against a server that never answered.
  * Exceptions (403 on config, NoMatchedServers, socket errors) were
    uncaught, so the double-clicked client crashed and its window closed.
  * There was no record of WHICH server was used, so you can't tell
    "Building A is slow" apart from "Building A's run hit a slow server".

What this module does instead:
  * Retries with backoff on the failures that clear up on their own.
  * Prefers a pinned list of server IDs (consistent target across buildings),
    falling back to auto-selection if none of them are available.
  * Checks latency before spending ~20 s on throughput, and if none of the 5
    closest servers answers, tries the next 5 (up to 15). Since Dec 2026 some
    Ookla servers no longer serve speedtest-cli's HTTP protocol at all (HTTP
    500 on every endpoint), so a whole batch can be dead. If pinned servers
    are all dead, it falls back to auto-selection.
  * Measures latency itself: median TCP-connect RTT to the chosen server
    (DNS resolved once, no TLS, no HTTP), plus jitter from the same samples
    and a "loaded" latency sampled while the download runs (bufferbloat).
  * Enforces a hard wall-clock deadline per attempt via speedtest-cli's
    shutdown_event, and a total time budget across all attempts.
  * Returns a SpeedResult with server metadata, or None on total failure,
    so callers never have to catch speedtest-specific exceptions.

Drop-in for WhyPhy.measure_speed():

    r = speed_engine.run_speedtest()
    if r is None:
        return None                          # caller prints a friendly message
    return r.download_mbps, r.upload_mbps, r.latency_ms
"""
from __future__ import annotations

import socket
import statistics
import threading
import time
from dataclasses import asdict, dataclass

import speedtest

ENGINE = f"speedtest-cli/{getattr(speedtest, '__version__', '?')}"

# Ookla server IDs to prefer, closest-first. Pick them once by running
#   speedtest-cli --secure --list | head -20
# from campus Wi-Fi. Better still, serve this list from whyphy.app
# (e.g. GET /client-config) so it can change without a client release.
PREFERRED_SERVER_IDS: list[int] = []

FAILED_PING_MS = 10_000        # anything at/above this from speedtest-cli is a failed probe
SERVER_BATCH = 5               # servers latency-probed together (speedtest-cli's default)
MAX_SERVER_BATCHES = 3         # so at most the 15 closest servers are tried
DEFAULT_DEADLINE_S = 90        # hard cap on one attempt (config + select + DL + UL)
TOTAL_BUDGET_S = 180           # hard cap on all attempts plus backoff
MIN_ATTEMPT_S = 20             # don't start an attempt with less time than this left
IDLE_RTT_SAMPLES = 20         # one spike counts twice in the jitter; 10 samples was too noisy
IDLE_GAP_S = 0.1               # pause between idle RTT probes

_now = time.monotonic          # indirection so tests can drive a fake clock


class SpeedTestFailed(Exception):
    """One attempt failed in a way worth retrying."""


class _ShutdownEvent(threading.Event):
    # speedtest-cli 2.1.3 calls the deprecated Event.isSet(); keep it working
    # without the DeprecationWarning, and survive its eventual removal.
    def isSet(self):  # noqa: N802
        return self.is_set()


@dataclass
class SpeedResult:
    download_mbps: float
    upload_mbps: float
    latency_ms: float                  # median idle TCP-connect RTT to the test server
    jitter_ms: float | None            # mean |delta| between consecutive idle RTT samples
    latency_loaded_ms: float | None    # median RTT while the download is running
    st_ping_ms: float                  # speedtest-cli's own figure, kept for continuity with old rows
    server_id: int
    server_sponsor: str
    server_name: str
    server_distance_km: float
    bytes_received: int
    bytes_sent: int
    attempts: int
    duration_s: float
    engine: str = ENGINE

    def as_payload(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Latency / jitter
# ---------------------------------------------------------------------------
def _resolve(host: str, port: int):
    family, _, _, _, sockaddr = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
    return family, sockaddr


def _tcp_rtt_ms(family, sockaddr, timeout=2.0) -> float | None:
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        start = time.perf_counter()
        s.connect(sockaddr)
        return (time.perf_counter() - start) * 1000
    except OSError:
        return None
    finally:
        s.close()


def _idle_samples(family, sockaddr, n=IDLE_RTT_SAMPLES, gap=None) -> list[float]:
    gap = IDLE_GAP_S if gap is None else gap
    out = []
    for _ in range(n):
        r = _tcp_rtt_ms(family, sockaddr)
        if r is not None:
            out.append(r)
        time.sleep(gap)
    return out


def jitter_ms(samples: list[float]) -> float | None:
    """Mean absolute difference between consecutive samples (the definition
    LibreSpeed and RFC 3550-style tools use). Less sensitive to one slow
    outlier or slow drift than a standard deviation."""
    if len(samples) < 2:
        return None
    return statistics.fmean(abs(b - a) for a, b in zip(samples, samples[1:]))


class _LoadedSampler(threading.Thread):
    """Samples RTT every `gap` seconds until stopped (run it during a transfer)."""

    def __init__(self, family, sockaddr, gap=0.25):
        super().__init__(daemon=True)
        self.family, self.sockaddr, self.gap = family, sockaddr, gap
        self.samples: list[float] = []
        # Not "_stop": on Python <= 3.12 Thread.join() calls the private method
        # self._stop(), and the Windows build runs 3.12.
        self._halt = threading.Event()

    def run(self):
        while not self._halt.wait(self.gap):
            r = _tcp_rtt_ms(self.family, self.sockaddr)
            if r is not None:
                self.samples.append(r)

    def stop(self):
        self._halt.set()
        self.join(timeout=3)


def _host_port(server: dict) -> tuple[str, int]:
    host, sep, port = server["host"].rpartition(":")
    return (host, int(port)) if sep else (server["host"], 8080)


# ---------------------------------------------------------------------------
# Server selection
# ---------------------------------------------------------------------------
def _pick_server(st):
    """The lowest-latency server that answers speedtest-cli's latency probes,
    trying the closest SERVER_BATCH servers first, then the next batch, up to
    MAX_SERVER_BATCHES. None if none of them answered."""
    # speedtest-cli appends to st.closest without clearing it; start fresh so a
    # second call (after falling back from pinned servers) isn't polluted.
    del st.closest[:]
    closest = list(st.get_closest_servers(limit=SERVER_BATCH * MAX_SERVER_BATCHES))
    batches = [closest[i:i + SERVER_BATCH] for i in range(0, len(closest), SERVER_BATCH)]
    for batch in batches:
        best = st.get_best_server(servers=batch)
        if st.results.ping < FAILED_PING_MS:
            return best
    return None


# ---------------------------------------------------------------------------
# One attempt
# ---------------------------------------------------------------------------
def _attempt(preferred_ids, timeout, threads, deadline_s, attempt_no) -> SpeedResult:
    shutdown = _ShutdownEvent()
    watchdog = threading.Timer(deadline_s, shutdown.set)
    watchdog.daemon = True
    watchdog.start()
    t0 = time.perf_counter()
    try:
        # Speedtest() fetches the config in __init__, so it can raise too.
        st = speedtest.Speedtest(secure=True, timeout=timeout, shutdown_event=shutdown)

        best = None
        if preferred_ids:
            try:
                # get_servers() rewrites the list it is given; pass a copy.
                st.get_servers(list(preferred_ids))
                best = _pick_server(st)
            except speedtest.NoMatchedServers:
                pass                           # none of the pinned servers listed
        if best is None:                       # no pinning, or every pinned server failed
            st.get_servers()
            best = _pick_server(st)

        # Fail fast: don't run 20 s of throughput against a dead server.
        if best is None:
            raise SpeedTestFailed(
                f"none of the {SERVER_BATCH * MAX_SERVER_BATCHES} closest speedtest servers "
                "answered the latency probes")

        family, sockaddr = _resolve(*_host_port(best))
        idle = _idle_samples(family, sockaddr)
        if len(idle) < 3:
            raise SpeedTestFailed("test server stopped answering TCP connects")

        sampler = _LoadedSampler(family, sockaddr)
        sampler.start()
        try:
            st.download(threads=threads)
        finally:
            sampler.stop()
        st.upload(threads=threads)

        if shutdown.is_set():
            raise SpeedTestFailed(f"test exceeded the {deadline_s}s deadline (partial result discarded)")
        if not st.results.bytes_received or not st.results.bytes_sent:
            raise SpeedTestFailed("transfer moved no data")

        return SpeedResult(
            download_mbps=round(st.results.download / 1e6, 2),
            upload_mbps=round(st.results.upload / 1e6, 2),
            latency_ms=round(statistics.median(idle), 2),
            jitter_ms=round(jitter_ms(idle), 2),
            latency_loaded_ms=round(statistics.median(sampler.samples), 2) if sampler.samples else None,
            st_ping_ms=round(st.results.ping, 2),
            server_id=int(best["id"]),
            server_sponsor=best.get("sponsor", ""),
            server_name=best.get("name", ""),
            server_distance_km=round(float(best.get("d", 0.0)), 1),
            bytes_received=int(st.results.bytes_received),
            bytes_sent=int(st.results.bytes_sent),
            attempts=attempt_no,
            duration_s=round(time.perf_counter() - t0, 1),
        )
    finally:
        watchdog.cancel()


RETRYABLE = (SpeedTestFailed, speedtest.SpeedtestException, OSError) + tuple(speedtest.HTTP_ERRORS)


def run_speedtest(preferred_ids=None, retries=2, timeout=10, threads=None,
                  deadline_s=DEFAULT_DEADLINE_S, total_budget_s=TOTAL_BUDGET_S,
                  log=print) -> SpeedResult | None:
    """Run a speed test with retries. Returns None (never raises) on total failure.

    Each attempt gets at most deadline_s, and all attempts plus backoff share
    total_budget_s; a retry is skipped when less than MIN_ATTEMPT_S would be left.

    threads=None keeps speedtest.net's configured thread counts; pass e.g. 16
    to try harder on fast links (see the audit - Python per-chunk reads are
    usually the real ceiling, not the thread count)."""
    ids = list(preferred_ids if preferred_ids is not None else PREFERRED_SERVER_IDS)
    start = _now()
    for attempt in range(1, retries + 2):
        remaining = total_budget_s - (_now() - start)
        try:
            return _attempt(ids, timeout, threads, min(deadline_s, remaining), attempt)
        except RETRYABLE as e:
            log(f"[speedtest] attempt {attempt} failed: {type(e).__name__}: {e}")
        except Exception as e:  # a bug or an unexpected reply: don't retry, don't crash the caller
            log(f"[speedtest] unexpected error, giving up: {type(e).__name__}: {e}")
            return None
        if attempt > retries:
            break
        backoff = 2 ** attempt                  # 2 s, 4 s
        if total_budget_s - (_now() - start) - backoff < MIN_ATTEMPT_S:
            log(f"[speedtest] giving up: less than {MIN_ATTEMPT_S}s of the {total_budget_s}s budget left")
            break
        time.sleep(backoff)
    return None


if __name__ == "__main__":
    r = run_speedtest()
    print(r.as_payload() if r else "Speed test failed after retries.")
