"""Scan bands and the band plan used to label detected signals.

Gains are RTL-SDR Blog V4 (R828D) steps. FM uses 8.7 dB because 19.7 dB
clipped on strong local stations during the 2026-11-01 bench test.
Override any band without editing this file by creating bands_override.json:
    {"fm": {"gain_db": 12.5}, "hf": {"enabled": false}}
"""
import json
from pathlib import Path

MHZ = 1e6

BANDS = [
    dict(id="hf", name="HF shortwave", start_hz=3 * MHZ, stop_hz=30 * MHZ, bin_hz=5e3,
         gain_db=40.2, integration_s=1, threshold_db=8,
         note="V4 built-in upconverter. A short whip hears very little here; needs a long wire."),
    dict(id="vhf_low", name="VHF low", start_hz=30 * MHZ, stop_hz=87.5 * MHZ, bin_hz=25e3,
         gain_db=28.0, integration_s=1, threshold_db=6, note="Land mobile, defence, 6 m amateur"),
    dict(id="fm", name="FM broadcast", start_hz=87.5 * MHZ, stop_hz=108.5 * MHZ, bin_hz=10e3,
         gain_db=8.7, integration_s=2, threshold_db=6, note="Wideband FM stations, 88-108 MHz"),
    dict(id="air", name="Aviation", start_hz=108 * MHZ, stop_hz=137 * MHZ, bin_hz=10e3,
         gain_db=28.0, integration_s=1, threshold_db=6, note="VOR/ILS nav, AM airband voice"),
    dict(id="vhf_high", name="VHF high", start_hz=137 * MHZ, stop_hz=174 * MHZ, bin_hz=10e3,
         gain_db=28.0, integration_s=1, threshold_db=6,
         note="Weather satellites, 2 m amateur, marine, land mobile"),
    dict(id="band3", name="VHF Band III", start_hz=174 * MHZ, stop_hz=230 * MHZ, bin_hz=25e3,
         gain_db=28.0, integration_s=1, threshold_db=6, note="DAB / TV Band III"),
    dict(id="uhf", name="UHF 400-470", start_hz=400 * MHZ, stop_hz=470 * MHZ, bin_hz=10e3,
         gain_db=28.0, integration_s=1, threshold_db=6,
         note="Radiosondes, 433 ISM, 70 cm amateur, PMR, land mobile"),
    dict(id="tv_uhf", name="UHF TV / 700", start_hz=470 * MHZ, stop_hz=806 * MHZ, bin_hz=100e3,
         gain_db=28.0, integration_s=1, threshold_db=5, floor_window_hz=20 * MHZ,
         note="DVB-T / UHF TV, LTE 700 (band 28)"),
    dict(id="cell", name="ISM 865 / Cellular 900", start_hz=806 * MHZ, stop_hz=960 * MHZ,
         bin_hz=25e3, gain_db=28.0, integration_s=1, threshold_db=6, floor_window_hz=5 * MHZ,
         note="India ISM / LoRa 865-867, LTE 850, GSM/LTE 900"),
    dict(id="lband", name="L-band", start_hz=960 * MHZ, stop_hz=1766 * MHZ, bin_hz=100e3,
         gain_db=40.2, integration_s=1, threshold_db=5, floor_window_hz=20 * MHZ,
         note="ADS-B 1090, GNSS, Inmarsat, LTE 1800 uplink. 1766 MHz is the V4 limit."),
]

# (low MHz, high MHz, service). First match wins, so specific entries come first.
BAND_PLAN = [
    (3.0, 30.0, "HF shortwave / amateur"),
    (30.0, 50.0, "VHF low land mobile"),
    (50.0, 54.0, "6 m amateur"),
    (54.0, 87.5, "VHF low land mobile / defence"),
    (87.5, 108.0, "FM broadcast"),
    (108.0, 118.0, "Aero navigation (VOR/ILS)"),
    (118.0, 137.0, "Airband voice (AM)"),
    (137.0, 138.0, "Weather satellites (NOAA/Meteor)"),
    (144.0, 146.0, "2 m amateur"),
    (156.0, 162.05, "Marine VHF"),
    (138.0, 174.0, "VHF land mobile"),
    (174.0, 230.0, "Band III TV / DAB"),
    (230.0, 400.0, "Military / UHF aero"),
    (400.0, 406.0, "Radiosonde / met aids"),
    (406.0, 406.1, "Distress beacons (EPIRB)"),
    (433.05, 434.79, "433 MHz ISM (remotes, sensors, LoRa)"),
    (430.0, 440.0, "70 cm amateur"),
    (446.0, 446.2, "PMR446 walkie-talkies"),
    (440.0, 470.0, "UHF land mobile"),
    (470.0, 698.0, "UHF TV broadcast"),
    (758.0, 803.0, "LTE 700 downlink (band 28)"),
    (698.0, 806.0, "LTE 700 / UHF"),
    (865.0, 867.0, "India ISM / LoRa 865"),
    (869.0, 894.0, "Cellular 850 downlink (band 5)"),
    (824.0, 849.0, "Cellular 850 uplink (phones)"),
    (880.0, 915.0, "GSM/LTE 900 uplink (phones)"),
    (925.0, 960.0, "GSM/LTE 900 downlink (towers)"),
    (1089.0, 1091.0, "ADS-B aircraft transponders"),
    (1029.0, 1031.0, "SSR interrogation"),
    (960.0, 1164.0, "Aero DME / transponders"),
    (1164.0, 1300.0, "GNSS L5/L2 / radar"),
    (1452.0, 1492.0, "L-band digital audio"),
    (1525.0, 1559.0, "Inmarsat / mobile satellite downlink"),
    (1559.0, 1610.0, "GNSS L1 (GPS/NavIC/Galileo)"),
    (1710.0, 1785.0, "LTE 1800 uplink (phones)"),
]


def service_for(freq_hz):
    mhz = freq_hz / MHZ
    for low, high, name in BAND_PLAN:
        if low <= mhz < high:
            return name
    return "Unallocated in this table"


def load_bands(override_path):
    bands = [dict(b) for b in BANDS]
    path = Path(override_path)
    if path.exists():
        overrides = json.loads(path.read_text())
        for band in bands:
            band.update(overrides.get(band["id"], {}))
    for band in bands:
        band.setdefault("enabled", True)
        band.setdefault("floor_window_hz", 2 * MHZ)
        band.setdefault("merge_gap_bins", 2)
    return [b for b in bands if b["enabled"]]
