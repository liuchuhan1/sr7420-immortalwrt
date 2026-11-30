#!/bin/sh
# Run through lxc-attach as the stock administrator to remove the old hook.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
table=/etc/inittab
dir=/etc/sr7420-usb-autostart
entry='::once:/bin/sh /etc/sr7420-usb-autostart/guest.sh boot'

die() { printf '%s\n' "SR7420-AUTOSTART: $*" >&2; exit 1; }
contains() { awk -v entry="$entry" '$0==entry {found=1} END {exit !found}' "$table"; }
[ "$#:${1:-}" = 1:remove ] || die 'legacy nativeC configuration supports only remove'
[ -f "$table" ] && [ ! -L "$table" ] || die 'unexpected nativeC inittab'
awk '$5=="/" && $(NF-2)=="overlay" && $NF ~ /(^|,)upperdir=\/apps\/apps(,|$)/ {ok=1} END {exit !ok}' /proc/self/mountinfo || die 'unexpected nativeC overlay'
if [ -e "$dir" ] || [ -L "$dir" ]; then
 [ -d "$dir" ] && [ ! -L "$dir" ] && [ -f "$dir/managed" ] && [ ! -L "$dir/managed" ] &&
  [ "$(cat "$dir/managed")" = sr7420-usb-autostart-v1 ] || die 'unknown nativeC autostart files'
fi
if contains "$entry"; then
 temp=$(mktemp /etc/.sr7420-usb-inittab.XXXXXX)
 trap 'rm -f "$temp"' EXIT
 cp -p "$table" "$temp"
 awk -v entry="$entry" '$0!=entry' "$table" >"$temp"
 mv -f "$temp" "$table"
fi
if [ -d "$dir" ]; then
 rm -f "$dir/login" "$dir/guest.sh" "$dir/managed"
 rmdir "$dir"
fi
if contains "$entry"; then die 'nativeC startup entry remains'; fi
printf '%s\n' SR7420_GUEST_CONFIG:remove
