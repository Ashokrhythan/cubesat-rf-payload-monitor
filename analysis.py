"""Spectrum analysis for rtl_power sweeps.

Pipeline per band: parse -> uniform grid -> noise floor -> detect -> classify.
Levels are relative dB from the SDR, not calibrated dBm.
"""
import csv

import numpy as np

from bands import service_for

STRONG_DB = 30
MEDIUM_DB = 15
RTL_XTAL_HZ = 28.8e6  # RTL-SDR reference; harmonics show up as internal spurs
SPLIT_PROMINENCE_DB = 10  # valley depth needed to call two peaks separate signals
XDB_BANDWIDTH_DB = 26     # width measured at peak - 26 dB (ITU-style x-dB bandwidth)
SINGLE_BIN_EXTRA_DB = 3   # a 1-bin detection must clear the threshold by this much more

FM_LOW_MHZ, FM_HIGH_MHZ, FM_STEP_MHZ = 88.0, 108.0, 0.1
FM_WEAK_DB = 6
FM_MIN_PROMINENCE_DB = 3


# ---------------------------------------------------------------- parsing
def parse_rtl_power(path):
    """Average all rows of an rtl_power CSV in power. Returns (hz, dB) sorted."""
    totals, counts = {}, {}
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if len(row) < 7:
                continue
            try:
                low_hz = float(row[2])
                step_hz = float(row[4])
            except ValueError:
                continue
            for i, value in enumerate(row[6:]):
                try:
                    level_db = float(value)
                except ValueError:  # Windows builds write NaN as "-nan(ind)"
                    continue
                if not np.isfinite(level_db):
                    continue
                hz = round(low_hz + i * step_hz)
                totals[hz] = totals.get(hz, 0.0) + 10 ** (level_db / 10)
                counts[hz] = counts.get(hz, 0) + 1
    if not totals:
        raise ValueError(f"No usable sweep data in {path}")
    keys = sorted(totals)
    hz = np.array(keys, dtype=float)
    power = np.array([totals[k] / counts[k] for k in keys])
    return hz, 10 * np.log10(power)


def to_uniform_grid(hz, levels):
    """Resample onto evenly spaced bins so hop gaps don't break signal runs."""
    step = float(np.median(np.diff(hz)))
    count = int(round((hz[-1] - hz[0]) / step)) + 1
    grid = hz[0] + np.arange(count) * step
    return grid, np.interp(grid, hz, levels), step


# ------------------------------------------------------------ noise floor
def _quiet_median(values, fraction=0.3):
    s = np.sort(values)
    return s[: max(1, int(s.size * fraction))]


def global_floor(levels):
    """Median of the quietest 30% of bins: the part of the band with no signals."""
    quiet = _quiet_median(levels)
    floor = float(np.median(quiet))
    spread = float(1.4826 * np.median(np.abs(quiet - floor)))
    return floor, spread


def local_floor(levels, step_hz, gfloor, window_hz, max_rise_db=3.0):
    """Floor that follows slow tilt across a wide band.

    Clamped to at most max_rise_db above the global floor so a block filled by
    one wide signal (a TV channel) can't lift the floor and hide that signal.
    """
    n = levels.size
    window = max(16, int(window_hz / step_hz))
    if n <= 2 * window:
        return np.full(n, gfloor)
    centres, values = [], []
    for start in range(0, n, window):
        seg = levels[start:start + window]
        if seg.size < window // 2 and centres:
            break
        centres.append(start + seg.size / 2)
        values.append(np.median(_quiet_median(seg)))
    local = np.interp(np.arange(n), centres, values)
    return np.clip(local, gfloor - 10, gfloor + max_rise_db)


# -------------------------------------------------------------- detection
def detect_signals(grid, levels, floor, threshold_db, step_hz, merge_gap_bins=2):
    """Contiguous runs of bins above floor + threshold, small gaps merged."""
    above = levels > floor + threshold_db
    idx = np.flatnonzero(above)
    if idx.size == 0:
        return []
    runs, start, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i - prev <= merge_gap_bins + 1:
            prev = i
            continue
        runs.append((start, prev))
        start = prev = i
    runs.append((start, prev))

    smooth = np.convolve(levels, np.ones(3) / 3, mode="same")
    line = floor + threshold_db
    found = []
    for a, b in runs:
        for lo, hi, peak in _split_run(smooth, line, a, b):
            if hi == lo and levels[peak] - floor[peak] < threshold_db + SINGLE_BIN_EXTRA_DB:
                continue  # lone noisy bin: ask for more evidence
            seg = levels[lo:hi + 1]
            weight = 10 ** (seg / 10)
            centre = float(np.sum(grid[lo:hi + 1] * weight) / np.sum(weight))
            found.append(dict(
                freq_hz=centre,
                peak_freq_hz=float(grid[peak]),
                width_hz=float((hi - lo + 1) * step_hz),
                bins=int(hi - lo + 1),
                peak_db=float(levels[peak]),
                floor_db=float(floor[peak]),
                snr_db=float(levels[peak] - floor[peak]),
            ))
    return found


def _split_run(s, line, a, b):
    """Split one above-threshold run into separate emissions.

    A secondary peak counts only if the valley between it and every stronger
    accepted peak dips SPLIT_PROMINENCE_DB below it, so skirt ripple on a strong
    station isn't reported as extra signals. Width is the contiguous region
    within XDB_BANDWIDTH_DB of the peak (and above the threshold line), bounded
    by the valley toward any neighbouring peak.
    """
    if b - a < 2:
        return [(a, b, a + int(np.argmax(s[a:b + 1])))]
    idx = np.arange(a, b + 1)
    is_max = np.ones(idx.size, bool)
    is_max[1:] &= s[idx[1:]] >= s[idx[:-1]]
    is_max[:-1] &= s[idx[:-1]] >= s[idx[1:]]
    candidates = sorted(idx[is_max], key=lambda i: -s[i])
    peaks = []
    for p in candidates:
        if all(s[min(p, q):max(p, q) + 1].min() <= s[p] - SPLIT_PROMINENCE_DB for q in peaks):
            peaks.append(p)
    peaks.sort()
    out = []
    for k, p in enumerate(peaks):
        left_lim = a if k == 0 else peaks[k - 1] + int(np.argmin(s[peaks[k - 1]:p + 1]))
        right_lim = b if k == len(peaks) - 1 else p + int(np.argmin(s[p:peaks[k + 1] + 1]))
        cut = np.maximum(line, s[p] - XDB_BANDWIDTH_DB)
        lo = hi = p
        while lo > left_lim and s[lo - 1] > cut[lo - 1]:
            lo -= 1
        while hi < right_lim and s[hi + 1] > cut[hi + 1]:
            hi += 1
        out.append((lo, hi, p))
    return out


# --------------------------------------------------------- classification
def strength(snr_db):
    if snr_db > STRONG_DB:
        return "Strong"
    if snr_db > MEDIUM_DB:
        return "Medium"
    return "Weak"


def emission_class(width_hz, bins, band_id):
    if band_id == "fm":
        return "Wideband FM (broadcast)" if width_hz >= 80e3 else "Narrow (weak FM / spur)"
    if bins <= 1:
        return "Carrier / narrow (1 bin)"
    if width_hz < 25e3:
        return "Narrowband (NFM / AM voice, telemetry)"
    if width_hz < 300e3:
        return "Medium-band (WFM / digital data)"
    if width_hz < 2e6:
        return "Wideband digital (DAB / GSM / burst cluster)"
    return "Very wideband (LTE / DVB-T / TV)"


def is_spur(freq_hz, bins, step_hz):
    nearest = round(freq_hz / RTL_XTAL_HZ) * RTL_XTAL_HZ
    return nearest > 0 and bins <= 2 and abs(freq_hz - nearest) <= max(step_hz, 10e3)


def classify(sig, band_id, step_hz):
    sig = dict(sig)
    sig.update(
        band=band_id,
        freq_mhz=round(sig["freq_hz"] / 1e6, 4),
        width_khz=round(sig["width_hz"] / 1e3, 1),
        strength=strength(sig["snr_db"]),
        emission=emission_class(sig["width_hz"], sig["bins"], band_id),
        service=service_for(sig["freq_hz"]),
        spur=bool(is_spur(sig["freq_hz"], sig["bins"], step_hz)),
    )
    for key in ("peak_db", "floor_db", "snr_db"):
        sig[key] = round(sig[key], 1)
    return sig


# ------------------------------------------------- FM station channeliser
def fm_stations(freqs_mhz, levels):
    """Per-100 kHz channel survey (same method as sdr_fm/fm_survey.py)."""
    count = round((FM_HIGH_MHZ - FM_LOW_MHZ) / FM_STEP_MHZ) + 1
    centres = FM_LOW_MHZ + np.arange(count) * FM_STEP_MHZ
    channel = np.full(count, np.nan)
    for i, c in enumerate(centres):
        inside = np.abs(freqs_mhz - c) <= FM_STEP_MHZ / 2
        if inside.any():
            channel[i] = np.median(levels[inside])
    valid = channel[np.isfinite(channel)]
    if valid.size == 0:
        return [], None
    floor = float(np.median(_quiet_median(valid)))
    bin_khz = float(np.median(np.diff(freqs_mhz))) * 1000

    def level_at(i):
        return channel[i] if 0 <= i < count and np.isfinite(channel[i]) else -np.inf

    def width_khz(centre):
        i = int(np.argmin(np.abs(freqs_mhz - centre)))
        up = levels > floor + 3
        if not up[i]:
            return 0
        lo = hi = i
        while lo > 0 and up[lo - 1]:
            lo -= 1
        while hi < levels.size - 1 and up[hi + 1]:
            hi += 1
        return round((freqs_mhz[hi] - freqs_mhz[lo]) * 1000 + bin_khz)

    stations = []
    for i, c in enumerate(centres):
        lvl = level_at(i)
        snr = lvl - floor
        if snr < FM_WEAK_DB or lvl < level_at(i - 1) or lvl < level_at(i + 1):
            continue
        if lvl - max(level_at(i - 2), level_at(i + 2)) < FM_MIN_PROMINENCE_DB:
            continue
        if stations and c - stations[-1]["freq_mhz"] < FM_STEP_MHZ * 1.5:
            continue
        stations.append(dict(freq_mhz=round(float(c), 1), level_db=round(float(lvl), 1),
                             snr_db=round(float(snr), 1), width_khz=width_khz(c),
                             category=strength(snr)))
    return stations, floor


# ------------------------------------------------------------- band entry
def analyse_band(grid, levels, step_hz, cfg):
    gfloor, spread = global_floor(levels)
    floor = local_floor(levels, step_hz, gfloor, cfg["floor_window_hz"])
    threshold = cfg["threshold_db"]
    raw = detect_signals(grid, levels, floor, threshold, step_hz, cfg["merge_gap_bins"])
    signals = [classify(s, cfg["id"], step_hz) for s in raw]
    result = dict(
        floor_db=round(gfloor, 1),
        noise_spread_db=round(spread, 2),
        threshold_db=threshold,
        peak_db=round(float(levels.max()), 1),
        occupancy_pct=round(100 * float(np.mean(levels > floor + threshold)), 1),
        floor=floor,
        signals=signals,
    )
    if cfg["id"] == "fm":
        result["fm_stations"], result["fm_floor_db"] = fm_stations(grid / 1e6, levels)
    return result


# --------------------------------------------------- signals across sweeps
class Tracker:
    """Matches detections between sweeps to tell continuous from bursty signals."""

    def __init__(self, expire_s=1800):
        self.items = []
        self.expire_s = expire_s
        self._next_id = 1

    def update(self, band_id, sweep, signals, now, step_hz):
        mine = [t for t in self.items if t["band"] == band_id]
        for t in mine:
            t["active"] = False
        used = set()
        for s in signals:
            tol = max(s["width_hz"] / 2, 2 * step_hz, 15e3)
            best, best_d = None, None
            for t in mine:
                d = abs(t["freq_hz"] - s["freq_hz"])
                if t["id"] not in used and d <= tol and (best_d is None or d < best_d):
                    best, best_d = t, d
            if best is None:
                best = dict(id=self._next_id, band=band_id, first_seen=now,
                            first_sweep=sweep, hits=0, peak_db_max=-999.0)
                self._next_id += 1
                self.items.append(best)
                mine.append(best)
            best.update(s)
            best["hits"] += 1
            best["last_seen"] = now
            best["active"] = True
            best["peak_db_max"] = max(best["peak_db_max"], s["peak_db"])
            used.add(best["id"])
        for t in mine:
            observed = sweep - t["first_sweep"] + 1
            t["sweeps_observed"] = observed
            t["duty_pct"] = round(100 * t["hits"] / observed)
            if observed < 3:
                t["temporal"] = "New"
            elif t["duty_pct"] >= 80:
                t["temporal"] = "Continuous"
            elif t["duty_pct"] >= 30:
                t["temporal"] = "Intermittent"
            else:
                t["temporal"] = "Bursty"
        self.items = [t for t in self.items if now - t["last_seen"] <= self.expire_s]
