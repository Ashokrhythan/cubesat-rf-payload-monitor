#!/usr/bin/env bash
# Payload RF monitor installer for Raspberry Pi OS (Bookworm or newer).
#   bash install.sh                  # full install (driver + service)
#   bash install.sh --rebuild-driver # force a fresh RTL-SDR Blog driver build
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
REBUILD=0
[[ "${1:-}" == "--rebuild-driver" ]] && REBUILD=1

echo "== 1/5 System packages"
sudo apt-get update
sudo apt-get install -y git cmake build-essential pkg-config libusb-1.0-0-dev \
    python3 python3-numpy bluez

echo "== 2/5 RTL-SDR Blog driver (the stock Debian rtl-sdr does not support the V4 properly)"
if [[ $REBUILD -eq 1 || ! -e /usr/local/lib/librtlsdr.so && ! -e /usr/local/lib/aarch64-linux-gnu/librtlsdr.so && ! -e /usr/local/lib/arm-linux-gnueabihf/librtlsdr.so ]]; then
    sudo apt-get purge -y 'librtlsdr*' 'rtl-sdr' || true
    sudo rm -rf /usr/lib/librtlsdr* /usr/include/rtl-sdr* \
        /usr/local/lib/librtlsdr* /usr/local/include/rtl-sdr* /usr/local/include/rtl_* /usr/local/bin/rtl_*
    BUILD_DIR="$(mktemp -d)"
    git clone --depth 1 https://github.com/rtlsdrblog/rtl-sdr-blog "$BUILD_DIR/rtl-sdr-blog"
    mkdir "$BUILD_DIR/rtl-sdr-blog/build"
    (cd "$BUILD_DIR/rtl-sdr-blog/build" && cmake .. -DINSTALL_UDEV_RULES=ON && make -j"$(nproc)")
    (cd "$BUILD_DIR/rtl-sdr-blog/build" && sudo make install)
    sudo cp "$BUILD_DIR/rtl-sdr-blog/rtl-sdr.rules" /etc/udev/rules.d/
    sudo ldconfig
    rm -rf "$BUILD_DIR"
else
    echo "   already built from source; skipping (use --rebuild-driver to force)"
fi

echo "== 3/5 Stop the DVB-TV kernel driver from grabbing the dongle"
echo 'blacklist dvb_usb_rtl28xxu' | sudo tee /etc/modprobe.d/blacklist-dvb_usb_rtl28xxu.conf >/dev/null
sudo modprobe -r dvb_usb_rtl28xxu 2>/dev/null || true
sudo udevadm control --reload-rules && sudo udevadm trigger
sudo usermod -aG plugdev,bluetooth,netdev "$RUN_USER" || true

echo "== 4/5 systemd service (starts on boot, restarts on failure)"
sudo tee /etc/systemd/system/sdr-dashboard.service >/dev/null <<EOF
[Unit]
Description=Payload RF monitor (RTL-SDR scanner + Wi-Fi dashboard)
After=network.target bluetooth.target
Wants=bluetooth.target

[Service]
User=$RUN_USER
WorkingDirectory=$APP_DIR
ExecStart=/usr/bin/python3 $APP_DIR/sdr_monitor.py --port 8080
Restart=always
RestartSec=5
Nice=5

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable sdr-dashboard.service
sudo systemctl restart sdr-dashboard.service

echo "== 5/5 Check"
which rtl_power && echo "   rtl_power OK"
sleep 3
systemctl --no-pager --lines=5 status sdr-dashboard.service || true
echo
echo "Dashboard: http://$(hostname).local:8080  or  http://$(hostname -I | awk '{print $1}'):8080"
echo "If the SDR shows 'held by the DVB-T kernel driver', reboot once: sudo reboot"
