#!/bin/sh
set -eu

python3 /opt/psff/yt_dlp_server.py &
python3 /opt/psff/torrent_control_plane.py &
