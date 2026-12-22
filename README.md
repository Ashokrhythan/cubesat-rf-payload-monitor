# Payload RF Monitor: Raspberry Pi + RTL-SDR Blog V4

The Pi scans every band the SDR can tune, measures each band's noise floor, finds and
classifies signals (with FM broadcast stations listed separately), scans Bluetooth LE and
Wi-Fi with the Pi's own radio, and serves all of it as a web dashboard over the Pi's
onboard Wi-Fi (the downlink).

```
 Antenna ── RTL-SDR V4 ──USB── Raspberry Pi 3 ──onboard Wi-Fi──> ground laptop / phone
                                  │                             http://<pi>:8080
                                  └─ onboard BT/Wi-Fi radio: BLE + Wi-Fi scans
```

## What the hardware can and cannot see

| Range | Seen by | Notes |
|---|---|---|
| 0.5–28.8 MHz (HF) | SDR (V4 built-in upconverter) | Needs a long-wire antenna; the whip hears almost nothing |
| 24–1766 MHz | SDR | FM, airband, VHF/UHF, 433/865 ISM, GSM/LTE downlinks, ADS-B |
| 2.4 GHz Bluetooth / Wi-Fi | **Pi's onboard radio** | Above the SDR's 1766 MHz limit, so the SDR cannot receive these at all |

The magnetic whip in the photo is a Wi-Fi-type antenna. It still picks up strong FM, but it is not
tuned for 88–108 MHz. For better FM results, use a ~75 cm dipole or the V4 kit's telescopic dipole.

## Files

| File | Purpose |
|---|---|
| `sdr_monitor.py` | Main program: scan loop, Wi-Fi/BLE loop, Pi health, web server |
| `analysis.py` | rtl_power parsing, noise floor, signal detection, classification, FM station finder |
| `bands.py` | Scan bands (range, bin size, gain) and the band plan used to label signals |
| `wireless.py` | BLE (`bluetoothctl`) and Wi-Fi (`nmcli`) scans |
| `static/index.html` | Dashboard (works offline, no internet needed) |
| `install.sh` | Builds the V4 driver, blacklists the TV driver, installs the auto-start service |
| `setup_hotspot.sh` | Turns the Pi's Wi-Fi into the payload downlink access point |

---

## Step-by-step

Replace `<user>` and `<pi>` with the username and hostname you set in Raspberry Pi Imager
(for example `pi` and `raspberrypi`).

### Step 1: Connect to the Pi from your Windows laptop

The laptop and the Pi must be on the same Wi-Fi network. In PowerShell:

```bash
ssh <user>@<pi>.local
```

If `.local` does not resolve, find the Pi's IP in your router's device list and use that.

### Step 2: Check that the Pi sees the SDR

On the Pi:

```bash
lsusb
```

You should see a line with `0bda:2838 Realtek ... RTL2838UHIDIR`. If it isn't there, reseat
the USB cable. The V4 draws about 300 mA, so use a 5 V / 2.5 A supply for the Pi.

### Step 3: Get the code onto the Pi

On the Pi (needs internet), clone this repository:

```bash
git clone https://github.com/Ashokrhythan/cubesat-rf-payload-monitor.git ~/pi_sdr_dashboard
```

Or, from a laptop that already has the folder, copy it over SSH:

```bash
scp -r pi_sdr_dashboard <user>@<pi>.local:~/
```

To update later: `cd ~/pi_sdr_dashboard && git pull && sudo systemctl restart sdr-dashboard`.

### Step 4: Install the software (about 5–10 minutes)

Back in the SSH session:

```bash
cd ~/pi_sdr_dashboard && bash install.sh
```

This installs packages, builds the **RTL-SDR Blog** driver (the stock Debian `rtl-sdr` package
does not handle the V4 properly), blocks the DVB-TV driver that otherwise grabs the dongle, and
sets up the `sdr-dashboard` service so it starts on every boot. When it finishes:

```bash
sudo reboot
```

### Step 5: Confirm the driver sees the V4

After the reboot, SSH back in. Stop the service briefly, because only one program can use the
dongle at a time:

```bash
sudo systemctl stop sdr-dashboard && rtl_test -t
```

Look for `RTL-SDR Blog V4 Detected` and `Found Rafael Micro R828D tuner`. Then restart the service:

```bash
sudo systemctl start sdr-dashboard
```

### Step 6: Open the dashboard

On any laptop or phone on the same Wi-Fi, open `http://<pi>.local:8080`.
The first full pass over all 10 bands takes about 1–2 minutes. What you will see:

* **Header chips**: SDR status, which band is being scanned, CPU temperature and throttling, downlink link status.
* **Bands table**: noise floor, spread, % occupied and signal count for each band. Click a row to plot that band.
* **Spectrum + waterfall**: blue trace, orange noise floor, red dashed detection threshold, shaded detected signals.
* **FM broadcast stations**: per-100 kHz channel survey, rated Strong (>30 dB SNR), Medium (>15 dB) or Weak.
* **Signal categories**: counts by emission width, likely service and behaviour.
* **Detected signals**: every signal, with width, SNR, emission class, likely service,
  Continuous / Intermittent / Bursty, and duty %. Filter it, or download it as CSV.
* **Bluetooth LE / Wi-Fi**: nearby devices and networks found by the Pi's own radio.

**This band only** makes the SDR stay on the selected band, which updates it every few seconds
(useful for catching bursty 433/865 MHz devices). **All bands** goes back to the full sweep.

Live log: `journalctl -u sdr-dashboard -f`. Daily signal logs: `~/pi_sdr_dashboard/data/` (kept for 7 days).

### Step 7: Check the FM results against known stations

Bench tests on 1 November found 93.5, 98.3, 100.1, 101.4, 102.3 and 106.4 MHz as strong stations.
They should appear in the FM table. If the strongest ones look flat-topped or you see extra
"stations" between them, the gain is too high. Create `bands_override.json` next to `sdr_monitor.py`:

```json
{"fm": {"gain_db": 7.7}, "hf": {"enabled": false}}
```

Then run `sudo systemctl restart sdr-dashboard`. Any band setting in `bands.py` can be overridden
this way (`gain_db`, `threshold_db`, `bin_hz`, `enabled`).

### Step 8: Payload downlink mode (Pi as its own Wi-Fi hotspot)

Inside the structure there is no router, so the Pi becomes the access point. Do this last,
because it drops your current SSH connection:

```bash
bash ~/pi_sdr_dashboard/setup_hotspot.sh on SPG-PAYLOAD <choose-an-8+-char-password>
```

Connect the ground laptop to Wi-Fi `SPG-PAYLOAD`, then open **http://10.42.0.1:8080**
(SSH: `ssh <user>@10.42.0.1`). The hotspot comes back automatically after every reboot.
To return to your normal Wi-Fi: `bash ~/pi_sdr_dashboard/setup_hotspot.sh off`.

In hotspot mode the Wi-Fi network list is empty, because the radio is busy being the access point.
Bluetooth scanning still works. If the hotspot will not start, set the Wi-Fi country first:
`sudo raspi-config` → Localisation → WLAN Country → IN.

For a low-bandwidth link, `http://10.42.0.1:8080/api/summary` returns about 1 KB of JSON:
noise floors, signal counts, FM stations, the top 15 signals, CPU temperature and disk space.

---

## Payload integration notes

* **The metal structure blocks Wi-Fi.** The Pi 3's Wi-Fi/BT antenna is a tiny chip antenna on the
  board. Inside a closed aluminium frame the downlink may barely get out. Mount the Pi with that
  board edge facing an opening or a non-metal panel, or use a USB Wi-Fi adapter with an external
  antenna. Test the range with the structure closed.
* **The SDR antenna must be outside the structure.** Run the SMA cable through a panel and keep it
  away from the Pi, whose HDMI and SD lines radiate noise the SDR can pick up.
* **Power**: allow roughly 3–5 W for the Pi 3 plus the V4 together (measure yours with a USB meter).
  The dashboard shows `LOW V` if the Pi reports under-voltage. Brown-outs corrupt SD cards.
* **Heat**: the V4 runs warm, and the Pi 3 slows itself down at 80 °C. The CPU chip turns orange
  above 70 °C and red at 80 °C or when throttled. Give both parts some airflow or a thermal path
  to the frame.
* **Recovery**: the service restarts within 5 s if it crashes. If the SDR is unplugged, the dashboard
  shows the fault and scanning resumes by itself when the SDR is reconnected.
* **Shutdown**: use `sudo shutdown now` before cutting power when you can.

## Testing without the SDR

```bash
python3 sdr_monitor.py --simulate --port 8091
```

This serves synthetic spectra, clearly marked **SIMULATED DATA**, on any machine with Python and numpy.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "held by the DVB-T kernel driver" | `sudo reboot` (the blacklist takes effect at boot) |
| "RTL-SDR not detected on USB" | Reseat the cable; check `lsusb`; use a 2.5 A supply |
| `rtl_power: command not found` | Run `bash install.sh --rebuild-driver` again |
| Frequencies a few kHz off | Add `--ppm N` to `ExecStart` in `/etc/systemd/system/sdr-dashboard.service` |
| BLE list empty | `sudo systemctl status bluetooth`; `bluetoothctl show` should report `Powered: yes` |
| Dashboard not reachable | `systemctl status sdr-dashboard`; try the IP instead of `.local` |

Levels are relative dB from the SDR, not calibrated dBm. "Likely service" comes from the band plan,
not from decoding the signal, so confirm interesting signals by listening (for example with SDR++
on a laptop).
