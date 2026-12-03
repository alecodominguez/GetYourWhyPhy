"""Parsing tests for net_helpers.py, using real-shaped output from each OS."""
import net_helpers

MACOS_PING = """PING 8.8.8.8 (8.8.8.8): 56 data bytes
64 bytes from 8.8.8.8: icmp_seq=0 ttl=117 time=12.345 ms
64 bytes from 8.8.8.8: icmp_seq=1 ttl=117 time=14.345 ms
Request timeout for icmp_seq 2
64 bytes from 8.8.8.8: icmp_seq=3 ttl=117 time=13.345 ms

--- 8.8.8.8 ping statistics ---
4 packets transmitted, 3 packets received, 25.0% packet loss
round-trip min/avg/max/stddev = 12.345/13.345/14.345/0.816 ms
"""

LINUX_PING = """PING 8.8.8.8 (8.8.8.8) 56(84) bytes of data.
64 bytes from 8.8.8.8: icmp_seq=1 ttl=117 time=10.1 ms
64 bytes from 8.8.8.8: icmp_seq=2 ttl=117 time=11.1 ms

--- 8.8.8.8 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 1001ms
rtt min/avg/max/mdev = 10.100/10.600/11.100/0.500 ms
"""

WINDOWS_PING = """Pinging 192.168.1.1 with 32 bytes of data:
Reply from 192.168.1.1: bytes=32 time<1ms TTL=64
Reply from 192.168.1.1: bytes=32 time=2ms TTL=64

Ping statistics for 192.168.1.1:
    Packets: Sent = 2, Received = 2, Lost = 0 (0% loss),
Approximate round trip times in milli-seconds:
    Minimum = 0ms, Maximum = 2ms, Average = 1ms
"""

ALL_LOST = """PING 10.0.0.1 (10.0.0.1): 56 data bytes
Request timeout for icmp_seq 0
Request timeout for icmp_seq 1

--- 10.0.0.1 ping statistics ---
2 packets transmitted, 0 packets received, 100.0% packet loss
"""


def test_macos_ping():
    assert net_helpers.parse_ping_output(MACOS_PING) == ([12.345, 14.345, 13.345], 25.0)


def test_linux_ping_ignores_summary_time():
    # "time 1001ms" on the summary line is not a reply.
    assert net_helpers.parse_ping_output(LINUX_PING) == ([10.1, 11.1], 0.0)


def test_windows_ping():
    assert net_helpers.parse_ping_output(WINDOWS_PING) == ([1.0, 2.0], 0.0)


def test_all_lost_and_garbage():
    assert net_helpers.parse_ping_output(ALL_LOST) == ([], 100.0)
    assert net_helpers.parse_ping_output("ping: unknown host") == ([], None)


MACOS_NETSTAT = """Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
default            link#17            UCSIg               utun3
default            10.138.0.1         UGScg                 en0
127                127.0.0.1          UCS                   lo0
"""

LINUX_NETSTAT = """Kernel IP routing table
Destination     Gateway         Genmask         Flags   MSS Window  irtt Iface
0.0.0.0         192.168.1.1     0.0.0.0         UG        0 0          0 wlan0
192.168.1.0     0.0.0.0         255.255.255.0   U         0 0          0 wlan0
"""

WINDOWS_IPCONFIG = """Ethernet adapter Ethernet:

   Media State . . . . . . . . . . . : Media disconnected
   Default Gateway . . . . . . . . . :

Wireless LAN adapter Wi-Fi:

   IPv4 Address. . . . . . . . . . . : 10.138.5.20
   Default Gateway . . . . . . . . . : 10.138.0.1
"""


def test_gateway_macos_skips_vpn_link_entry():
    assert net_helpers.parse_default_gateway(MACOS_NETSTAT, "Darwin") == "10.138.0.1"


def test_gateway_linux():
    assert net_helpers.parse_default_gateway(LINUX_NETSTAT, "Linux") == "192.168.1.1"


def test_gateway_windows_skips_empty_adapter():
    assert net_helpers.parse_default_gateway(WINDOWS_IPCONFIG, "Windows") == "10.138.0.1"


def test_no_gateway():
    assert net_helpers.parse_default_gateway("Routing tables\n", "Darwin") is None
