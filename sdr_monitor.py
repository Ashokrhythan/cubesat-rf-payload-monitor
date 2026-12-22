#!/usr/bin/env python3
"""RTL-SDR band scanner + Wi-Fi downlink dashboard for the payload Raspberry Pi.

    python3 sdr_monitor.py               # live: needs rtl_power and the RTL-SDR
    python3 sdr_monitor.py --simulate    # no hardware: synthetic spectra for UI tests

Dashboard: http://<pi-address>:8080   Compact downlink JSON: /api/summary
Runs headless under systemd (see install.sh) and recovers from SDR unplug/replug.
"""
import argparse
import csv
import datetime as dt
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

import analysis
import bands as bandplan
import wireless

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
DATA = HERE / "data"
WINDOWS_TOOLS = HERE.parent / "sdr_fm" / "rtl_sdr_blog_v1.4.0" / "x64"
RTL_USB_IDS = {("0bda", "2838"), ("0bda", "2832")}
DISPLAY_POINTS = 1200
WATERFALL_POINTS = 400
WATERFALL_ROWS = 60
LOG_FIELDS = ["time", "band", "freq_mhz", "width_khz", "peak_db", "snr_db", "strength",
              "emission", "service", "spur"]

log = logging.getLogger("sdr")


# ------------------------------------------------------------------ helpers
def find_rtl_power(explicit):
    if explicit:
        return explicit
    return shutil.which("rtl_power") or shutil.which("rtl_power", path=str(WINDOWS_TOOLS))


def detect_sdr_usb():
    """(True/False/None, text). None means this OS has no sysfs to check."""
    root = Path("/sys/bus/usb/devices")
    if not root.exists():
        return None, "USB check not available on this OS"
    for dev in root.iterdir():
        try:
            ids = ((dev / "idVendor").read_text().strip(), (dev / "idProduct").read_text().strip())
        except OSError:
            continue
        if ids in RTL_USB_IDS:
            def attr(name):
                try:
                    return (dev / name).read_text().strip()
                except OSError:
                    return ""
            return True, f"{attr('manufacturer')} {attr('product')} [{ids[0]}:{ids[1]}]".strip()
    return False, "No RTL-SDR found on USB"


def decimate_max(values, n):
    """Max-hold decimation so narrow peaks survive on the plot."""
    if values.size <= n:
        return values
    edges = np.linspace(0, values.size, n + 1).astype(int)[:-1]
    return np.maximum.reduceat(values, edges)


def rounded(values, digits=1):
    return [round(float(v), digits) for v in values]


def read_text(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def pi_health():
    """Housekeeping for the payload: temperature, throttling, load, storage."""
    h = {}
    temp = read_text("/sys/class/thermal/thermal_zone0/temp")
    h["cpu_temp_c"] = round(int(temp) / 1000, 1) if temp.isdigit() else None
    h["throttled"] = None
    if shutil.which("vcgencmd"):
        try:
            out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True,
                                 text=True, timeout=5).stdout
            flags = int(out.strip().split("=")[1], 16)
            h["throttled"] = {
                "raw": hex(flags),
                "under_voltage_now": bool(flags & 0x1),
                "throttled_now": bool(flags & 0x4),
                "under_voltage_since_boot": bool(flags & 0x10000),
                "throttled_since_boot": bool(flags & 0x40000),
            }
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            pass
    up = read_text("/proc/uptime")
    h["uptime_s"] = int(float(up.split()[0])) if up else None
    try:
        h["load_1m"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        h["load_1m"] = None
    usage = shutil.disk_usage(HERE)
    h["disk_free_mb"] = usage.free // 2**20
    mem = read_text("/proc/meminfo")
    for line in mem.splitlines():
        if line.startswith("MemAvailable:"):
            h["mem_free_mb"] = int(line.split()[1]) // 1024
    return h


# --------------------------------------------------------------- simulator
class Simulator:
    """Synthetic spectra for testing the dashboard without the dongle."""

    def __init__(self):
        self.rng = np.random.default_rng()
        # (centre MHz, width kHz, SNR dB, probability present per sweep)
        self.signals = [
            (93.5, 180, 38, 1), (98.3, 180, 32, 1), (100.1, 180, 41, 1), (101.4, 160, 22, 1),
            (102.3, 170, 27, 1), (106.4, 150, 14, 1), (104.8, 120, 8, 0.6),
            (125.35, 8, 18, 0.3), (127.1, 8, 14, 0.15), (137.1, 40, 12, 0.2),
            (144.0, 1, 12, 1), (156.8, 12, 16, 0.25), (202.928, 1500, 15, 1),
            (433.92, 20, 22, 0.25), (446.05, 10, 14, 0.2), (538.0, 7600, 18, 1),
            (865.2, 125, 20, 0.3), (875.0, 10000, 14, 1), (937.4, 200, 24, 1),
            (944.6, 200, 20, 1), (951.8, 200, 26, 1), (1090.0, 1000, 9, 0.5),
        ]

    def spectrum(self, cfg):
        step = cfg["bin_hz"]
        grid = np.arange(cfg["start_hz"], cfg["stop_hz"] + step / 2, step)
        noise = -55 + 0.8 * self.rng.standard_normal(grid.size)
        noise += 1.0 * np.sin(grid / 2.4e6 * np.pi) ** 2  # hop scalloping
        lin = 10 ** (noise / 10)
        for mhz, khz, snr, prob in self.signals:
            fc = mhz * 1e6
            if not cfg["start_hz"] <= fc <= cfg["stop_hz"] or self.rng.random() > prob:
                continue
            half = max(khz * 1e3, step) / 2
            amp = 10 ** ((-55 + snr + self.rng.normal(0, 1)) / 10)
            if khz >= 1000:  # flat-topped digital block
                shape = 1 / (1 + ((grid - fc) / half) ** 12)
            else:
                shape = np.exp(-0.5 * ((grid - fc) / (half / 1.5)) ** 2)
            lin += amp * shape
        time.sleep(min(2, cfg["integration_s"]))
        return grid, 10 * np.log10(lin)


# ------------------------------------------------------------------ monitor
class BandState:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sweeps = 0
        self.result = None
        self.display = None
        self.waterfall = deque(maxlen=WATERFALL_ROWS)
        self.last_scan = None
        self.scan_seconds = None
        self.error = None


class Monitor:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.stop = threading.Event()
        cfgs = bandplan.load_bands(HERE / "bands_override.json")
        self.bands = {c["id"]: BandState(c) for c in cfgs}
        self.order = list(self.bands)
        self.focus = None
        self.current = None
        self.cycle = 0
        self.started = time.time()
        self.tracker = analysis.Tracker()
        self.sim = Simulator() if args.simulate else None
        self.rtl_power = None if self.sim else find_rtl_power(args.rtl_power)
        self.sdr = dict(mode="simulate" if self.sim else "live", present=None, usb="",
                        tuner="", rtl_power=self.rtl_power, last_error=None, last_ok=None)
        self.wifi = dict(networks=[], error="not scanned yet", updated=None)
        self.ble = dict(devices=[], error="not scanned yet", updated=None)
        self.health = {}
        DATA.mkdir(exist_ok=True)

    # ---------------------------------------------------------- scanning
    def scan_loop(self):
        idx = 0
        while not self.stop.is_set():
            if not self.sim:
                present, text = detect_sdr_usb()
                with self.lock:
                    self.sdr["present"], self.sdr["usb"] = present, text
                if present is False:
                    self._error("RTL-SDR not detected on USB. Check the cable; retrying.")
                    self.stop.wait(5)
                    continue
                if not self.rtl_power:
                    self._error("rtl_power not installed. Run install.sh.")
                    self.stop.wait(10)
                    continue
            with self.lock:
                focus = self.focus
            if focus:
                band_id = focus
            else:
                band_id = self.order[idx % len(self.order)]
                idx += 1
                if idx % len(self.order) == 0:
                    self.cycle += 1
            self.scan_band(self.bands[band_id])

    def _error(self, text):
        with self.lock:
            self.sdr["last_error"] = text
        log.warning(text)

    def capture(self, cfg):
        fd, path = tempfile.mkstemp(prefix="rtlp_", suffix=".csv")
        os.close(fd)
        try:
            cmd = [self.rtl_power,
                   "-f", f"{int(cfg['start_hz'])}:{int(cfg['stop_hz'])}:{int(cfg['bin_hz'])}",
                   "-g", str(cfg["gain_db"]), "-d", str(self.args.device),
                   "-i", f"{cfg['integration_s']}s", "-c", "20%", "-1"]
            if self.args.ppm:
                cmd += ["-p", str(self.args.ppm)]
            cmd.append(path)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
            self._note_tuner(proc.stderr)
            if proc.returncode != 0 or os.path.getsize(path) == 0:
                raise RuntimeError(self._explain(proc.stderr, proc.returncode))
            return analysis.parse_rtl_power(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _note_tuner(self, stderr):
        hits = [ln.strip() for ln in stderr.splitlines()
                if "tuner" in ln.lower() or "Detected" in ln]
        if hits:
            with self.lock:
                self.sdr["tuner"] = "; ".join(dict.fromkeys(hits))[:160]

    @staticmethod
    def _explain(stderr, code):
        if "usb_claim_interface" in stderr or "Kernel driver is active" in stderr:
            return ("The dongle is held by the DVB-T kernel driver or another program "
                    "(SDR++, rtl_tcp). install.sh blacklists dvb_usb_rtl28xxu; reboot after it.")
        if "No supported devices" in stderr:
            return "rtl_power cannot see the dongle (USB power or cable?)."
        tail = " | ".join(stderr.strip().splitlines()[-3:])
        return f"rtl_power exit {code}: {tail}"[:300]

    def scan_band(self, band):
        cfg = band.cfg
        t0 = time.monotonic()  # wall clock jumps when the Pi syncs time after boot
        with self.lock:
            self.current = cfg["id"]
        try:
            freqs, levels = self.sim.spectrum(cfg) if self.sim else self.capture(cfg)
            grid, levels, step = analysis.to_uniform_grid(freqs, levels)
            result = analysis.analyse_band(grid, levels, step, cfg)
        except Exception as exc:  # keep flying: report and move on
            with self.lock:
                band.error = str(exc)
            self._error(f"{cfg['name']}: {exc}")
            self.stop.wait(3)
            return
        now = time.time()
        with self.lock:
            band.sweeps += 1
            self.tracker.update(cfg["id"], band.sweeps, result["signals"], now, step)
            band.result = result
            band.error = None
            disp_levels = decimate_max(levels, DISPLAY_POINTS)
            disp_floor = decimate_max(result["floor"], DISPLAY_POINTS)
            band.display = dict(start_hz=float(grid[0]), stop_hz=float(grid[-1]),
                                levels=rounded(disp_levels), floor=rounded(disp_floor))
            band.waterfall.appendleft(rounded(decimate_max(levels, WATERFALL_POINTS)))
            band.last_scan = now
            band.scan_seconds = round(time.monotonic() - t0, 1)
            self.sdr["last_ok"] = now
            self.sdr["last_error"] = None
        self._log_signals(cfg["id"], result["signals"], now)

    def _log_signals(self, band_id, signals, now):
        if not signals:
            return
        stamp = dt.datetime.fromtimestamp(now)
        path = DATA / f"signals_{stamp:%Y-%m-%d}.csv"
        new = not path.exists()
        try:
            with open(path, "a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=LOG_FIELDS, extrasaction="ignore")
                if new:
                    w.writeheader()
                for s in signals:
                    w.writerow({**s, "time": stamp.isoformat(timespec="seconds")})
        except OSError as exc:
            log.warning("log write failed: %s", exc)

    def prune_logs(self):
        """Keep the SD card from filling: drop logs older than --keep-days."""
        cutoff = time.time() - self.args.keep_days * 86400
        for p in DATA.glob("signals_*.csv"):
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)

    # ------------------------------------------------- wireless + health
    def wireless_loop(self):
        while not self.stop.is_set():
            if self.sim:
                nets, werr = [dict(ssid="SIMULATED-AP", bssid="00:00:00:00:00:01", channel="6",
                                   freq_mhz=2437, band="2.4 GHz", signal_pct=72,
                                   security="WPA2", connected=False)], None
                ble, berr = [dict(mac="00:00:00:00:00:AA", name="SIMULATED-BLE",
                                  rssi=-64, seen_live=True)], None
            else:
                nets, werr = wireless.scan_wifi()
                ble, berr = ([], "disabled") if self.args.no_ble else \
                    wireless.scan_ble(self.args.ble_seconds)
            now = time.time()
            with self.lock:
                self.wifi = dict(networks=nets, error=werr, updated=now)
                self.ble = dict(devices=ble, error=berr, updated=now)
            self.stop.wait(self.args.wireless_interval)

    def health_loop(self):
        while not self.stop.is_set():
            h = pi_health()
            with self.lock:
                self.health = h
            self.prune_logs()
            self.stop.wait(10)

    # --------------------------------------------------------- API views
    def set_focus(self, band_id):
        with self.lock:
            self.focus = band_id if band_id in self.bands else None
            return self.focus

    def _band_summary(self, b):
        r = b.result or {}
        return dict(id=b.cfg["id"], name=b.cfg["name"], note=b.cfg["note"],
                    start_mhz=b.cfg["start_hz"] / 1e6, stop_mhz=b.cfg["stop_hz"] / 1e6,
                    bin_khz=b.cfg["bin_hz"] / 1e3, gain_db=b.cfg["gain_db"],
                    floor_db=r.get("floor_db"), noise_spread_db=r.get("noise_spread_db"),
                    threshold_db=r.get("threshold_db"), occupancy_pct=r.get("occupancy_pct"),
                    n_signals=len(r.get("signals", [])), sweeps=b.sweeps,
                    last_scan=b.last_scan, scan_seconds=b.scan_seconds, error=b.error)

    @staticmethod
    def _signal_view(t):
        keys = ("id", "band", "freq_mhz", "width_khz", "peak_db", "peak_db_max", "snr_db",
                "floor_db", "strength", "emission", "service", "spur", "temporal",
                "duty_pct", "hits", "first_seen", "last_seen", "active")
        return {k: t.get(k) for k in keys}

    def state(self):
        with self.lock:
            fm = self.bands.get("fm")
            fm_res = fm.result if fm and fm.result else {}
            signals = sorted((self._signal_view(t) for t in self.tracker.items),
                             key=lambda s: (not s["active"], s["freq_mhz"]))
            return dict(
                time=time.time(), uptime_s=round(time.time() - self.started),
                sdr=dict(self.sdr), focus=self.focus, current_band=self.current,
                cycle=self.cycle, health=dict(self.health),
                bands=[self._band_summary(self.bands[i]) for i in self.order],
                signals=signals,
                fm=dict(stations=fm_res.get("fm_stations", []),
                        floor_db=fm_res.get("fm_floor_db"),
                        last_scan=fm.last_scan if fm else None),
                wifi=dict(self.wifi), ble=dict(self.ble))

    def summary(self):
        """Small payload for a low-bandwidth downlink."""
        with self.lock:
            active = [t for t in self.tracker.items if t["active"]]
            fm = self.bands.get("fm")
            stations = (fm.result or {}).get("fm_stations", []) if fm else []
            return dict(
                t=round(time.time()), mode=self.sdr["mode"], sdr_ok=self.sdr["last_error"] is None,
                err=self.sdr["last_error"], cycle=self.cycle,
                temp_c=self.health.get("cpu_temp_c"), disk_mb=self.health.get("disk_free_mb"),
                floors={i: (b.result or {}).get("floor_db") for i, b in self.bands.items()},
                counts={i: len((b.result or {}).get("signals", [])) for i, b in self.bands.items()},
                fm=[[s["freq_mhz"], s["snr_db"], s["category"][0]] for s in stations],
                top=[[t["band"], t["freq_mhz"], t["width_khz"], t["snr_db"]] for t in
                     sorted(active, key=lambda t: -t["snr_db"])[:15]],
                ble=len(self.ble["devices"]), wifi=len(self.wifi["networks"]))

    def band_detail(self, band_id):
        with self.lock:
            b = self.bands.get(band_id)
            if b is None:
                return None
            sigs = [dict(self._signal_view(t), freq_hz=t["freq_hz"], width_hz=t["width_hz"])
                    for t in self.tracker.items if t["band"] == band_id and t["active"]]
            return dict(summary=self._band_summary(b), display=b.display,
                        waterfall=list(b.waterfall), signals=sigs)

    def signals_csv(self):
        with self.lock:
            rows = [self._signal_view(t) for t in self.tracker.items]
        lines = [",".join(LOG_FIELDS[1:] + ["temporal", "duty_pct", "active"])]
        for s in rows:
            vals = [s.get(k) for k in LOG_FIELDS[1:]] + [s["temporal"], s["duty_pct"], s["active"]]
            lines.append(",".join(f'"{v}"' if isinstance(v, str) else str(v) for v in vals))
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    server_version = "SDRDashboard/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, ctype, code=200):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, separators=(",", ":")), "application/json", code)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        m = self.server.monitor
        if url.path in ("/", "/index.html"):
            self._send((STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            self._json(m.state())
        elif url.path == "/api/summary":
            self._json(m.summary())
        elif url.path == "/api/band":
            detail = m.band_detail(q.get("id", [""])[0])
            self._json(detail if detail else {"error": "unknown band"}, 200 if detail else 404)
        elif url.path == "/api/signals.csv":
            self._send(m.signals_csv(), "text/csv")
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/api/focus":
            band = parse_qs(url.query).get("band", ["all"])[0]
            self._json({"focus": self.server.monitor.set_focus(band)})
        else:
            self._json({"error": "not found"}, 404)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--simulate", action="store_true", help="no SDR: synthetic spectra")
    p.add_argument("--rtl-power", help="path to rtl_power if not on PATH")
    p.add_argument("--device", type=int, default=0, help="RTL-SDR device index")
    p.add_argument("--ppm", type=int, default=0, help="frequency correction")
    p.add_argument("--no-ble", action="store_true", help="skip Bluetooth LE scans")
    p.add_argument("--ble-seconds", type=int, default=8)
    p.add_argument("--wireless-interval", type=int, default=60, help="seconds between scans")
    p.add_argument("--keep-days", type=int, default=7, help="days of signal logs to keep")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    monitor = Monitor(args)
    for target in (monitor.scan_loop, monitor.wireless_loop, monitor.health_loop):
        threading.Thread(target=target, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    server.monitor = monitor
    log.info("Dashboard on port %d (%s mode)", args.port, monitor.sdr["mode"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
