"""device_profile.get_wifi_standard parsing. The OS commands are faked."""
import pytest

import device_profile

# Trimmed from real `system_profiler SPAirPortDataType` output (macOS, 2026).
MAC_OUT = """Wi-Fi:
      Interfaces:
        en0:
          Card Type: Wi-Fi  (0x14E4, 0x4378)
          Supported PHY Modes: 802.11 a/b/g/n/ac/ax
          Status: Connected
          Current Network Information:
            SomeNetwork:
              PHY Mode: 802.11ac
"""


def _fake(monkeypatch, system, out):
    calls = []
    monkeypatch.setattr(device_profile.platform, "system", lambda: system)

    def run(cmd, timeout=5):
        calls.append((cmd, timeout))
        return out
    monkeypatch.setattr(device_profile, "_run", run)
    return calls


def test_mac_uses_adapter_capability_not_current_link(monkeypatch):
    _fake(monkeypatch, "Darwin", MAC_OUT)
    assert device_profile.get_wifi_standard() == "802.11ax"


def test_mac_gives_system_profiler_more_than_5s(monkeypatch):
    # system_profiler often takes 5-6 s; a 5 s timeout made every Mac "unknown".
    calls = _fake(monkeypatch, "Darwin", MAC_OUT)
    device_profile.get_wifi_standard()
    assert calls and calls[0][1] > 5


@pytest.mark.parametrize("modes,expected", [
    ("802.11 a/b/g/n/ac/ax/be", "802.11be"),
    ("802.11 a/b/g/n/ac", "802.11ac"),
    ("802.11 a/b/g/n", "802.11n"),
])
def test_mac_supported_modes(monkeypatch, modes, expected):
    _fake(monkeypatch, "Darwin", f"          Supported PHY Modes: {modes}\n")
    assert device_profile.get_wifi_standard() == expected


def test_mac_falls_back_to_current_phy_mode(monkeypatch):
    _fake(monkeypatch, "Darwin", "              PHY Mode: 802.11ax\n")
    assert device_profile.get_wifi_standard() == "802.11ax"


def test_mac_timeout_or_empty_output_is_unknown(monkeypatch):
    _fake(monkeypatch, "Darwin", "")
    assert device_profile.get_wifi_standard() == "unknown"
