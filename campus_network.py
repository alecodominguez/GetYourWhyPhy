"""
File: campus_network.py
Purpose: Decide whether a request came from the University of Arizona network.

WhyPhy Web Lite results only count when the browser that ran them was on UA's
network (campus Wi-Fi), so off-campus results never reach the leaderboard.
The check uses the visitor's public IP address, which the server sees for
itself; nothing the browser sends can change it.

UA_NETWORKS is UA's published geofeed (https://telcom.static.arizona.edu/geofeed.csv,
referenced from the ARIN records for 128.196.0.0/16 and 150.135.0.0/16),
as of Dec 2026. 150.135.0.0/16 is ARIN's "UA-STU-NET" (student network).
If UA adds ranges, update this list, or set WHYPHY_CAMPUS_NETWORKS on the
server to a comma-separated list that replaces it (also handy for local
testing, e.g. WHYPHY_CAMPUS_NETWORKS=127.0.0.1/32,::1/128).

Note: someone off campus on the UA VPN also gets a UA address, so this proves
"on UA's network", not "physically on campus". Web Lite's location step
narrows that further on the browser side.
"""
import ipaddress
import os

UA_NETWORKS = [
    "128.196.0.0/16", "150.135.0.0/16", "192.12.69.0/24", "192.33.140.0/23",
    "192.80.43.0/24", "198.151.212.0/24", "198.60.144.0/24", "198.60.145.0/24",
    "198.60.152.0/24", "198.60.159.0/24", "198.60.160.0/24", "199.104.128.0/18",
    "199.104.208.0/20", "199.104.224.0/19", "204.229.236.0/22", "206.207.32.0/20",
    "206.207.153.0/24", "206.207.154.0/24", "206.207.224.0/19", "206.207.240.0/23",
    "206.207.250.0/24", "206.207.252.0/24", "206.207.42.0/24", "206.207.51.0/24",
    "208.68.28.0/22", "208.75.160.0/21",
    "2607:f088::/32",
]

# Caddy runs on the same machine and reverse-proxies to the app on 127.0.0.1,
# so every request reaches FastAPI from localhost. Only for those requests do
# we read the client address from X-Forwarded-For.
TRUSTED_PROXIES = {"127.0.0.1", "::1"}


def _load_networks():
    override = os.environ.get("WHYPHY_CAMPUS_NETWORKS", "").strip()
    cidrs = [c.strip() for c in override.split(",") if c.strip()] if override else UA_NETWORKS
    return [ipaddress.ip_network(c, strict=False) for c in cidrs]


CAMPUS_NETWORKS = _load_networks()


def client_ip(request):
    """The visitor's real IP address.

    Caddy sets X-Forwarded-For and appends the address it actually received
    the connection from as the LAST entry, so take the last one: anything
    earlier in the header could have been typed in by the client.
    """
    host = request.client.host if request.client else None
    if host in TRUSTED_PROXIES:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            return hops[-1]
    return host


def is_campus_ip(ip):
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:   # ::ffff:128.196.x.x
        addr = addr.ipv4_mapped
    return any(addr in net for net in CAMPUS_NETWORKS)


def request_is_on_campus(request):
    return is_campus_ip(client_ip(request))
