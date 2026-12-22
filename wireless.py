"""Wi-Fi and Bluetooth LE scans using the Pi's onboard radio (not the SDR).

The RTL-SDR stops at 1766 MHz, so 2.4 GHz Wi-Fi and Bluetooth are out of its
range. The Pi 3's own Wi-Fi/BT chip covers them instead.
"""
import re
import shutil
import subprocess

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x01|\x02")
DEVICE_LINE = re.compile(r"\[(NEW|CHG)\]\s+Device\s+([0-9A-Fa-f:]{17})\s*(.*)")
RSSI = re.compile(r"RSSI:\s*(?:0x[0-9a-fA-F]+\s*\()?(-?\d+)")


def _run(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def scan_wifi():
    """Returns (networks, error). Fails while wlan0 is the downlink hotspot."""
    if not shutil.which("nmcli"):
        return [], "nmcli not found (NetworkManager not installed)"
    fields = "IN-USE,SSID,BSSID,CHAN,FREQ,SIGNAL,SECURITY"
    try:
        proc = _run(["nmcli", "-t", "-f", fields, "dev", "wifi", "list", "--rescan", "yes"], 40)
        if proc.returncode != 0:
            proc = _run(["nmcli", "-t", "-f", fields, "dev", "wifi", "list"], 20)
    except subprocess.TimeoutExpired:
        return [], "Wi-Fi scan timed out"
    if proc.returncode != 0:
        return [], (proc.stderr.strip() or "nmcli failed")[:200]
    nets = []
    for line in proc.stdout.splitlines():
        parts = [p.replace("\\:", ":").replace("\\\\", "\\")
                 for p in re.split(r"(?<!\\):", line)]
        if len(parts) < 7:
            continue
        in_use, ssid, bssid, chan, freq, signal, security = parts[:7]
        try:
            freq_mhz = int(freq.split()[0])
        except (ValueError, IndexError):
            freq_mhz = None
        nets.append(dict(
            ssid=ssid or "(hidden)", bssid=bssid, channel=chan, freq_mhz=freq_mhz,
            band="5 GHz" if freq_mhz and freq_mhz > 4000 else "2.4 GHz",
            signal_pct=int(signal) if signal.isdigit() else None,
            security=security or "open", connected=in_use.strip() == "*"))
    nets.sort(key=lambda n: -(n["signal_pct"] or 0))
    if not nets:
        return [], "No networks reported (wlan0 may be in hotspot/downlink mode)"
    return nets, None


def scan_ble(seconds=8):
    """Returns (devices, error) from a short bluetoothctl LE scan."""
    if not shutil.which("bluetoothctl"):
        return [], "bluetoothctl not found (install bluez)"
    try:
        _run(["bluetoothctl", "power", "on"], 10)
        proc = _run(["bluetoothctl", "--timeout", str(seconds), "scan", "on"], seconds + 15)
    except subprocess.TimeoutExpired:
        return [], "Bluetooth scan timed out"
    devices = {}
    for raw in proc.stdout.splitlines():
        line = ANSI.sub("", raw)
        m = DEVICE_LINE.search(line)
        if not m:
            continue
        kind, mac, rest = m.group(1), m.group(2).upper(), m.group(3).strip()
        dev = devices.setdefault(mac, dict(mac=mac, name="", rssi=None, seen_live=False))
        r = RSSI.search(rest)
        if r:
            dev["rssi"] = int(r.group(1))
            dev["seen_live"] = True
        elif rest.startswith(("Name:", "Alias:")):
            dev["name"] = rest.split(":", 1)[1].strip()
        elif kind == "NEW" and rest and rest.replace("-", ":").upper() != mac:
            dev["name"] = rest
        if kind == "CHG":
            dev["seen_live"] = True
    # Devices listed only as [NEW] at start-up are BlueZ's cache, not this scan.
    live = [d for d in devices.values() if d["seen_live"]]
    live.sort(key=lambda d: -(d["rssi"] if d["rssi"] is not None else -200))
    if proc.returncode != 0 and not live:
        return [], (proc.stderr.strip() or "bluetoothctl failed")[:200]
    return live, None
