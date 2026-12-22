#!/bin/sh
set -e
# Render needs an open HTTP port on a free web service.
python keepalive.py &
# PO Token provider server (bgutil) on localhost, used by the yt-dlp plugin.
node /pot/server/build/main.js --port 4416 &
exec python bot.py
