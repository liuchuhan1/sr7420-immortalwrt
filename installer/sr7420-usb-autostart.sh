#!/bin/sh
# Convenience entry point for the persistent installation in the same launcher.
set -eu
case "$0" in */*) directory=${0%/*};; *) directory=.;; esac
exec sh "$directory/sr7420-usb.sh" install --persistent "$@"
