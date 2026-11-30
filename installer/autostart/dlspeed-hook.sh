#!/bin/sh
if [ -f /Plugin/apps/.sr7420-usb-dlspeed/enabled ] && [ "$(id -u)" = 0 ]; then
 /bin/sh /Plugin/apps/.sr7420-usb-dlspeed/host.sh </dev/null >/dev/null 2>&1 &
fi
