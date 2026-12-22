#!/usr/bin/env bash
# Turn the Pi's onboard Wi-Fi into the payload downlink access point.
#   bash setup_hotspot.sh on  <SSID> <password>   # password: 8+ characters
#   bash setup_hotspot.sh off                      # back to normal Wi-Fi client
# While the hotspot is on, the Pi is 10.42.0.1 and the dashboard is
# http://10.42.0.1:8080. Wi-Fi network scanning is unavailable in this mode
# (the radio is busy being the access point); Bluetooth scanning still works.
set -euo pipefail
CON=payload-downlink

case "${1:-}" in
  on)
    SSID="${2:?SSID required}"; PASS="${3:?password required}"
    [[ ${#PASS} -ge 8 ]] || { echo "Password must be at least 8 characters"; exit 1; }
    echo "Your SSH session over Wi-Fi will drop. Reconnect to Wi-Fi '$SSID', then ssh to 10.42.0.1"
    sudo nmcli connection delete "$CON" 2>/dev/null || true
    sudo nmcli connection add type wifi ifname wlan0 con-name "$CON" autoconnect yes ssid "$SSID" \
        802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
        ipv4.method shared ipv6.method ignore \
        wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" \
        connection.autoconnect-priority 100
    sudo nmcli connection up "$CON"
    ;;
  off)
    sudo nmcli connection modify "$CON" connection.autoconnect no 2>/dev/null || true
    sudo nmcli connection down "$CON" 2>/dev/null || true
    echo "Hotspot off. The Pi will rejoin its saved Wi-Fi network."
    ;;
  *)
    echo "usage: $0 on <SSID> <password> | off"; exit 1 ;;
esac
