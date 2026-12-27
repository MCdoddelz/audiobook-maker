#!/bin/sh
# Turns off the computer when the app in Docker asks for it. The argument is the folder with the request.
# A systemd service runs this; docker-setup.sh installs it.
request=$1/power-off
[ -e "$request" ] || exit 0
new=$(find "$request" -mmin -2)
rm -f "$request"
[ -n "$new" ] || exit 0
problem=$(systemctl poweroff --no-ask-password 2>&1) || echo "$problem" > "$1/power-off-failed"
