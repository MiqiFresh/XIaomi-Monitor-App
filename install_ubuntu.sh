#!/usr/bin/env bash
# Monitor Control - one-time Ubuntu setup. Safe to run more than once.
#
#   ./install_ubuntu.sh
#
# Run it as yourself (not with sudo): it asks for your password only for the
# system parts. It installs ddcutil, loads i2c-dev at every boot, lets your user
# talk to the monitor without sudo (i2c group + udev rule), applies ddcutil's
# NVIDIA fix when the NVIDIA driver is in use, and adds the app to the app menu
# and Desktop.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME="${SUDO_USER:-$USER}"
if [ "$(id -u)" -eq 0 ] && [ -z "${SUDO_USER:-}" ]; then
    echo "Run this as your normal user: ./install_ubuntu.sh" >&2
    exit 1
fi
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

echo "== 1/6 Packages (ddcutil, python3, python3-tk, zenity)"
NEED=()
for p in ddcutil python3 python3-tk zenity libnotify-bin; do
    dpkg -s "$p" >/dev/null 2>&1 || NEED+=("$p")
done
if [ ${#NEED[@]} -gt 0 ]; then
    $SUDO apt-get update
    $SUDO apt-get install -y "${NEED[@]}"
else
    echo "   already installed"
fi

echo "== 2/6 Load i2c-dev now and at every boot"
echo "i2c-dev" | $SUDO tee /etc/modules-load.d/i2c-dev.conf >/dev/null
$SUDO modprobe i2c-dev

echo "== 3/6 i2c group for $USER_NAME"
$SUDO groupadd -f i2c
if id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx i2c; then
    echo "   $USER_NAME is already in i2c"
else
    $SUDO usermod -aG i2c "$USER_NAME"
    echo "   added $USER_NAME to i2c (takes effect after you log out and back in)"
fi

echo "== 4/6 udev rule: /dev/i2c-* readable by the i2c group (and the logged-in user)"
# GROUP/MODE as in ddcutil's documentation; uaccess gives the person at the screen access
# straight away, before the group membership applies
RULE='KERNEL=="i2c-[0-9]*", GROUP="i2c", MODE="0660", TAG+="uaccess"'
echo "$RULE" | $SUDO tee /etc/udev/rules.d/45-monitor-control-i2c.rules >/dev/null
$SUDO udevadm control --reload-rules
$SUDO udevadm trigger --action=change --subsystem-match=i2c-dev
$SUDO udevadm settle || true

echo "== 5/6 NVIDIA DDC/CI fix (only if the NVIDIA driver is loaded)"
NV_CONF=/etc/modprobe.d/nvidia-ddcutil.conf
if lsmod | grep -q '^nvidia '; then
    # ddcutil's documented workaround for DDC/CI over the NVIDIA proprietary driver
    echo 'options nvidia NVreg_RegistryDwords=RMUseSwI2c=0x01;RMI2cSpeed=100' | $SUDO tee "$NV_CONF" >/dev/null
    echo "   written $NV_CONF (reboot for it to take effect)"
else
    echo "   NVIDIA driver not loaded: nothing to do"
fi

echo "== 6/6 App menu + Desktop entry"
if [ "$(id -u)" -eq 0 ]; then
    sudo -u "$USER_NAME" python3 "$HERE/app.py" --install
else
    python3 "$HERE/app.py" --install
fi

echo
echo "Monitors ddcutil can reach:"
ddcutil detect --terse 2>&1 | sed 's/^/   /' || true
echo
echo "Done. Open \"Monitor Control\" from the app menu or run: python3 \"$HERE/app.py\""
