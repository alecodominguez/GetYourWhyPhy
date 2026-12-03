"""
File: net_helpers.py
Purpose: Small network helpers shared by WhyPhy.py and passive_monitor.py.

  * default_gateway(): the IP of this machine's default gateway (normally the
    Wi-Fi access point's router), or None. Pinging it measures only the
    wireless hop - the PHY-layer part of the connection - with nothing from
    the wider internet mixed in.
  * ping_stats(): one ping run -> (round-trip times, % loss), parsed for
    macOS, Linux and Windows output.
"""
import ipaddress
import platform
import re
import subprocess

# "time=12.3 ms" (macOS/Linux), "time=12ms" and "time<1ms" (Windows)
_RTT_RE = re.compile(r"time[=<]\s*([\d.]+)")
# "0.0% packet loss" (macOS/Linux), "(0% loss)" (Windows)
_LOSS_RE = re.compile(r"([\d.]+)%\s*(?:packet\s+)?loss")


def _ip_or_none(value):
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def parse_default_gateway(output, system):
    """Pull the default gateway's IP out of `ipconfig` (Windows) or
    `netstat -rn` (macOS/Linux) output. Returns None if there isn't one
    (entries like "link#17" on a VPN are skipped)."""
    for line in output.splitlines():
        if system == "Windows":
            if "Default Gateway" in line and ":" in line:
                ip = _ip_or_none(line.split(":", 1)[1])
                if ip:
                    return ip
        elif line.startswith("default") or line.startswith("0.0.0.0"):
            parts = line.split()
            if len(parts) > 1:
                ip = _ip_or_none(parts[1])
                if ip:
                    return ip
    return None


def default_gateway():
    """IP of the default gateway, or None if it can't be determined."""
    system = platform.system()
    cmd = "ipconfig" if system == "Windows" else "netstat -rn"
    try:
        out = subprocess.check_output(cmd, shell=True, timeout=10).decode(errors="ignore")
    except Exception:
        return None
    return parse_default_gateway(out, system)


def parse_ping_output(stdout):
    """(rtts_ms, loss_pct) from ping's output; loss_pct is None if the summary
    line is missing."""
    text = stdout.lower()
    rtts = [float(m) for m in _RTT_RE.findall(text)]
    m = _LOSS_RE.search(text)
    return rtts, (round(float(m.group(1)), 1) if m else None)


def ping_stats(host, count=20, timeout=60):
    """Ping `host` `count` times in one run. Returns (rtts_ms, loss_pct);
    ([], None) if ping couldn't run at all."""
    flag = "-n" if platform.system() == "Windows" else "-c"
    try:
        result = subprocess.run(["ping", flag, str(count), host],
                                capture_output=True, text=True, timeout=timeout)
    except Exception:
        return [], None
    return parse_ping_output(result.stdout)
