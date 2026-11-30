#!/bin/sh
# Install or remove the owned override of the stock speed-test plugin.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
LC_ALL=C
export PATH LC_ALL
umask 077
dlspeed_state=/Plugin/apps/.sr7420-usb-dlspeed
old_state=/Plugin/sr7420-usb-autostart
state=$dlspeed_state
overlay=/Plugin/apps/dlspeed_rt.tar.gz
component=/etc/dlspeed_rt.tar.gz
init=/etc/init.norm
lock=/var/sr7420-usb-dlspeed.setup
self=${0%/*}
managed=sr7420-usb-dlspeed-v3
previous=sr7420-usb-dlspeed-v2
legacy=sr7420-usb-autostart-v1
marker=sr7420-usb44-dlspeed

log() { printf '%s\n' "SR7420-AUTOSTART: $*"; }
die() { log "ERROR: $*" >&2; exit 1; }
regular() { [ -f "$1" ] && [ ! -L "$1" ]; }
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }
owner() {
 [ -d "$state" ] && [ ! -L "$state" ] && regular "$state/managed" && cat "$state/managed"
}
matching() { regular "$overlay" && regular "$state/$1" && cmp -s "$overlay" "$state/$1"; }
known_overlay() { matching overlay.tar.gz || matching overlay.next; }
disarm() { rm -f "$state/enabled"; sync; }
check_state() {
 for path in "$state"/* "$state"/.[!.]* "$state"/..?*; do
  absent "$path" && continue
  case "${path##*/}" in
   managed|enabled|enable.new|overlay.tar.gz|overlay.next|overlay.new|overlay.publish|host.sh|sha256|sr7420-usb.sh|manage.sh|usb-serial|usb-pin|payload.sha256|component.sha256|.update) :;;
   *) die 'unrecognized file in managed autostart state';;
  esac
  if [ "$path" = "$state/.update" ]; then
   [ -d "$path" ] && [ ! -L "$path" ] || die 'invalid persistent setup stage'
  else
   regular "$path" || die 'invalid file in managed autostart state'
  fi
 done
}
clear_update() {
 stage=$state/.update
 [ -d "$stage" ] || return 0
 rm -f "$stage/host.sh" "$stage/sha256" "$stage/sr7420-usb.sh" "$stage/usb-serial" \
       "$stage/usb-pin" "$stage/payload.sha256" "$stage/component.sha256"
 rmdir "$stage"
}
remove_owned() {
 disarm
 if ! absent "$overlay"; then
  known_overlay || die 'autostart disarmed; the speed-test override has changed and requires manual review'
  rm -f "$overlay"
 fi
 clear_update
 rm -f "$state/overlay.tar.gz" "$state/overlay.next" "$state/overlay.new" "$state/overlay.publish" "$state/enable.new" \
       "$state/usb-serial" "$state/usb-pin" "$state/host.sh" "$state/sha256" "$state/sr7420-usb.sh" \
       "$state/manage.sh" "$state/payload.sha256" "$state/component.sha256" "$state/managed"
 rmdir "$state"
 sync
}
cleanup() {
 status=$?
 trap - EXIT
 [ -z "$new_state" ] || { rm -f "$new_state/managed"; rmdir "$new_state"; }
 rm -rf "$lock"
 exit "$status"
}

[ "$(id -u)" = 0 ] || die 'use the stock host root shell'
[ "$(tr -d '\000\r\n' </proc/device-tree/model)" = 'ZTE 133' ] &&
 tr '\000' '\n' </proc/device-tree/compatible | grep -qx 'zte,133' || die 'unexpected stock board'
awk '$2=="/" && $3=="jffs2" {root=1} $2=="/var" && $3=="tmpfs" {ram=1}
     $2=="/Plugin" && $3=="jffs2" && $4 ~ /(^|,)rw(,|$)/ {plugin=1}
     END {exit !(root && ram && plugin)}' /proc/mounts || die 'unexpected stock mounts'
mkdir -m 700 "$lock" || die 'another speed-test autostart operation is running'
new_state=
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
run=$lock

case "${1:-}" in
 disable) [ "$#" = 1 ] || die 'invalid autostart disable arguments';;
 check|install) [ "$#" = 4 ] || die 'invalid persistent installer arguments';;
 *) die 'invalid persistent configuration action';;
esac
action=$1
[ -d /Plugin/apps ] && [ ! -L /Plugin/apps ] || die 'unsupported speed-test plugin storage'
if ! absent "$old_state"; then
 absent "$dlspeed_state" || die 'both legacy and dlspeed autostart state exist; review ownership before continuing'
 state=$old_state
fi
current=$(owner || :)
case "$current" in
 "$managed") [ "$state" = "$dlspeed_state" ] || die 'unexpected location for managed dlspeed state'; check_state;;
 "$previous") check_state;;
 "$legacy") [ "$state" = "$old_state" ] || die 'unexpected location for legacy nativeC state';;
 '') absent "$state" || die 'unknown stock autostart state';;
 *) die 'unknown stock autostart state';;
esac
if [ "$action" = disable ]; then
 case "$current" in
  "$managed"|"$previous") remove_owned;;
  "$legacy") sh "$self/manage.sh" disable;;
 esac
 log 'persistent host launch disabled'
 exit 0
fi

launcher=$2 serial=$3 pin=$4
case "$serial" in ''|*[!A-Za-z0-9_.:-]*) die 'unsupported USB serial';; esac
if [ "$action" = install ]; then
 printf '%s\n' "$pin" | grep -Eq '^[0-9a-f]{64}(:[0-9a-f]{64}){3}$' || die 'invalid USB manifest pin'
fi
[ "$(readlink -f /apps)" = /Plugin ] ||
 die 'unsupported speed-test plugin storage'
if ! absent "$overlay"; then
 case "$current" in
  "$managed"|"$previous") known_overlay || die 'the managed speed-test override has changed; run disable-persistent and review it';;
  *) die 'an existing speed-test override is managed by another tool';;
 esac
fi
for file in "$self/dlspeed-hook.sh" "$self/host.sh" "$launcher/sr7420-usb.sh" "$launcher/sha256" "$launcher/dlspeed-tar-check"; do
 regular "$file" || die 'incomplete persistent launcher payload'
done
[ -x "$launcher/sha256" ] && [ -x "$launcher/dlspeed-tar-check" ] || die 'persistent launcher tools are unavailable'
regular "$component" && regular "$init" || die 'stock speed-test startup or archive is unavailable'
hash() { "$launcher/sha256" "$1" | awk '{print $1}'; }
# Stock init prefers its writable override over the built-in package and
# extracts either archive to the plugin runtime directory.
awk '
 /^[[:space:]]*#/ {next}
 /^[[:space:]]*if[[:space:]]/ && /\/(apps|Plugin)\/apps\/dlspeed_rt\.tar\.gz/ {branch=1; next}
 /^[[:space:]]*elif[[:space:]]/ && /\/etc\/dlspeed_rt\.tar\.gz/ && override {branch=2; next}
 /(^|[[:space:]\/])tar[[:space:]]/ && /-C[[:space:]]+\/dlspeedPlugin\/?([[:space:];]|$)/ {
  if (branch==1 && /\/(apps|Plugin)\/apps\/dlspeed_rt\.tar\.gz/) override=1
  if (branch==2 && /\/etc\/dlspeed_rt\.tar\.gz/) builtin=1
 }
 /^[[:space:]]*(else|fi)([[:space:];]|$)/ {branch=0}
 END {exit !(override && builtin)}
' "$init" || die 'stock startup does not expose the supported dlspeed override capability'
busybox --list | grep -qx setsid || die 'stock cannot detach the launcher'
[ -x /sbin/reboot ] || die 'stock cannot provide handover recovery'
[ "$(wc -c <"$component")" -le 8388608 ] || die 'stock speed-test archive is too large'
cp "$component" "$run/component.tar.gz"
# BusyBox and Bash can express the file-size limit in different block sizes.
# The validator independently limits the decoded archive to 8 MiB.
(ulimit -f 16384; gzip -dc "$run/component.tar.gz" >"$run/component.tar") || die 'cannot unpack bounded stock speed-test archive'
"$launcher/dlspeed-tar-check" "$run/component.tar" || die 'unsupported stock speed-test archive structure'
mkdir "$run/tree"
tar -xof "$run/component.tar" -C "$run/tree" || die 'cannot extract stock speed-test plugin'
monitor=$run/tree/dlspeed_rt/dlspeed_monitor.sh
regular "$monitor" && [ "$(head -n 1 "$monitor")" = '#!/bin/sh' ] || die 'unsupported stock speed-test monitor'
component_hash=$(hash "$run/component.tar.gz")
[ "$component_hash" = "$(hash "$component")" ] || die 'stock speed-test component changed during inspection'

if [ "$action" = install ] && [ "$current" = "$managed" ] && matching overlay.tar.gz &&
   [ "$(cat "$state/enabled" 2>/dev/null)" = "$marker" ] &&
   [ "$(cat "$state/component.sha256" 2>/dev/null)" = "$component_hash" ] &&
   [ "$(cat "$state/usb-serial" 2>/dev/null)" = "$serial" ] && [ "$(cat "$state/usb-pin" 2>/dev/null)" = "$pin" ] &&
   cmp -s "$self/host.sh" "$state/host.sh" && cmp -s "$launcher/sr7420-usb.sh" "$state/sr7420-usb.sh" &&
   cmp -s "$launcher/sha256" "$state/sha256" && regular "$state/payload.sha256"; then
 log 'persistent installation is already enabled for this USB disk'
 exit 0
fi

cp -p "$monitor" "$run/monitor"
{ cat "$self/dlspeed-hook.sh"; tail -n +2 "$monitor"; } >"$run/monitor"
sh -n "$run/monitor" || die 'modified speed-test monitor does not parse'
mv "$run/monitor" "$monitor"
(cd "$run/tree"; tar -cf "$run/override.tar" dlspeed_rt)
"$launcher/dlspeed-tar-check" "$run/override.tar" || die 'repacked speed-test archive is invalid'
gzip -c "$run/override.tar" >"$run/override.tar.gz"
mkdir "$run/readback"
tar -xzof "$run/override.tar.gz" -C "$run/readback"
cmp -s "$monitor" "$run/readback/dlspeed_rt/dlspeed_monitor.sh" || die 'modified monitor did not survive repacking'
archive_kb=$((($(wc -c <"$run/override.tar.gz") + 1023) / 1024))
df -Pk /Plugin | awk -v need="$((2 * archive_kb + 512))" 'NR==2 && $4 >= need {ok=1} END {exit !ok}' ||
 die 'insufficient space to stage the speed-test override in /Plugin'
if [ "$action" = check ]; then exit 0; fi

if [ "$current" = "$legacy" ]; then
 sh "$self/manage.sh" disable </dev/null || die 'legacy nativeC removal did not complete'
 current=
 state=$dlspeed_state
elif [ "$state" = "$old_state" ]; then
 # The old hook looks only at old_state. Disarm it before moving its ownership
 # records, so interruption leaves either location safe to retry.
 disarm
 absent "$dlspeed_state" || die 'dlspeed state appeared during migration'
 mv "$old_state" "$dlspeed_state"
 state=$dlspeed_state
 sync
fi
if [ -z "$current" ]; then
 new_state=$(mktemp -d /Plugin/apps/.sr7420-usb-dlspeed.XXXXXX)
 printf '%s\n' "$managed" >"$new_state/managed"
 absent "$state" || die 'autostart state appeared during setup'
 mv "$new_state" "$state"
 new_state=
fi
# From here setup is safely disarmed until the new payload and override are durable.
disarm
if matching overlay.next; then mv -f "$state/overlay.next" "$state/overlay.tar.gz"; fi
rm -f "$state/overlay.next" "$state/overlay.new" "$state/overlay.publish"
clear_update
stage=$state/.update
mkdir -m 700 "$stage"
cp "$self/host.sh" "$launcher/sr7420-usb.sh" "$launcher/sha256" "$stage/"
chmod 700 "$stage/sha256"
printf '%s\n' "$serial" >"$stage/usb-serial"
printf '%s\n' "$pin" >"$stage/usb-pin"
printf '%s\n' "$component_hash" >"$stage/component.sha256"
for name in host.sh sr7420-usb.sh sha256 usb-serial usb-pin; do
 digest=$(hash "$stage/$name")
 [ "${#digest}" = 64 ] || die 'cannot checksum persistent launcher state'
 printf '%s  %s\n' "$digest" "$name" >>"$stage/payload.sha256"
done
for name in host.sh sr7420-usb.sh sha256 usb-serial usb-pin component.sha256 payload.sha256; do
 mv -f "$stage/$name" "$state/$name"
done
rmdir "$stage"
cp "$run/override.tar.gz" "$state/overlay.next"
cp "$run/override.tar.gz" "$state/overlay.publish"
chmod 644 "$state/overlay.publish"
cmp -s "$state/overlay.next" "$state/overlay.publish" || die 'cannot verify staged speed-test override'
sync
if absent "$overlay"; then
 # Do not replace an override created after preflight.
 ln "$state/overlay.publish" "$overlay" || die 'could not publish the speed-test override'
 rm "$state/overlay.publish"
else
 matching overlay.tar.gz || die 'speed-test override changed during setup'
 mv -f "$state/overlay.publish" "$overlay"
fi
matching overlay.next || die 'speed-test override read-back failed'
sync
mv -f "$state/overlay.next" "$state/overlay.tar.gz"
printf '%s\n' "$managed" >"$state/enable.new"
mv -f "$state/enable.new" "$state/managed"
rm -f "$state/manage.sh"
printf '%s\n' "$marker" >"$state/enable.new"
sync
mv -f "$state/enable.new" "$state/enabled"
sync
log 'persistent installation enabled for the next stock boot'
