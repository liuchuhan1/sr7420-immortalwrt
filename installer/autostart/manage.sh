#!/bin/sh
# Remove only the owned nativeC state installed by legacy launchers.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
state=/Plugin/sr7420-usb-autostart
self=${0%/*}

log() { printf '%s\n' "SR7420-AUTOSTART: $*"; }
die() { log "ERROR: $*" >&2; exit 1; }
[ "$#:${1:-}" = 1:disable ] || die 'legacy nativeC configuration supports only disable'
[ "$(id -u)" = 0 ] || die 'use the stock host root shell'
[ "$(tr -d '\000\r\n' </proc/device-tree/model)" = 'ZTE 133' ] || die 'unexpected stock board'
awk '$2=="/" && $3=="jffs2" {root=1} $2=="/var" && $3=="tmpfs" {ram=1}
     $2=="/Plugin" && $3=="jffs2" && $4 ~ /(^|,)rw(,|$)/ {plugin=1}
     END {exit !(root && ram && plugin)}' /proc/mounts || die 'unexpected stock mounts'
[ "$(readlink -f /apps)" = /Plugin ] || die 'unexpected nativeC backing storage'
[ -f "$self/guest-config.sh" ] && [ ! -L "$self/guest-config.sh" ] || die 'incomplete legacy cleanup payload'

if [ -e "$state" ] || [ -L "$state" ]; then
 [ -d "$state" ] && [ ! -L "$state" ] && [ -f "$state/managed" ] && [ ! -L "$state/managed" ] &&
  [ "$(cat "$state/managed")" = sr7420-usb-autostart-v1 ] || die 'unknown stock autostart directory'
 rm -f "$state/enabled"
 sync
fi
script=$(cat "$self/guest-config.sh")
if ! result=$(lxc-attach -n nativeC -- /bin/sh -c "$script" sh remove </dev/null 2>&1) ||
   [ "$result" != SR7420_GUEST_CONFIG:remove ]; then
 printf '%s\n' "$result" >&2
 die 'autostart is disarmed; nativeC cleanup still required'
fi
if [ -d "$state" ]; then
 rm -f "$state/enable.new" "$state/host.sh" "$state/sha256" "$state/sr7420-usb.sh" \
       "$state/usb-serial" "$state/usb-pin" "$state/guest-config.sh" "$state/manage.sh" "$state/managed"
 rmdir "$state"
fi
sync
log 'legacy autostart disabled and saved Telnet login removed'
