#!/usr/bin/env bash
# Autor: Brian Leschke — https://github.com/bleschke
# Aumenta a memória que o Linux reserva para USB (16 MB por padrão, para todos os aparelhos juntos).
# Cada RTL-SDR usa perto de 4 MB. Vale já e a cada boot, por systemd-tmpfiles. Para desfazer, apague $CONF.
set -euo pipefail
MB=128
PARAM=${PARAM:-/sys/module/usbcore/parameters/usbfs_memory_mb}
CONF=${CONF:-/etc/tmpfiles.d/urutau-usb.conf}
SUDO=sudo; [ "$(id -u)" = 0 ] && SUDO=
[ -e "$PARAM" ] || { echo "usbfs_memory_mb: n/a"; exit 0; }
now=$(cat "$PARAM")
if [ "$now" != 0 ] && [ "$now" -lt "$MB" ]; then echo "$MB" | $SUDO tee "$PARAM" >/dev/null; else MB=$now; fi
$SUDO mkdir -p "$(dirname "$CONF")"
echo "w $PARAM - - - - $MB" | $SUDO tee "$CONF" >/dev/null
echo "usbfs_memory_mb: $now -> $(cat "$PARAM")"
