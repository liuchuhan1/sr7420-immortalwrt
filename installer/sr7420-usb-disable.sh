#!/bin/sh
# Convenience entry point for removing the owned persistent stock hook.
set -eu
case "$0" in */*) directory=${0%/*};; *) directory=.;; esac
exec sh "$directory/sr7420-usb.sh" disable-persistent "$@"
