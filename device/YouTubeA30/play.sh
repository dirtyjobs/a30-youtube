#!/bin/sh
# Entry point principal.sh runs after PyUI exits. All the work (mux + ytcedar,
# gamepad handling, seeking) lives in player.py; this just starts it and keeps
# output on the card.
STREAM=/mnt/SDCARD/App/YouTubeA30
LOG="$STREAM/youtube.log"
mkdir -p "$STREAM" 2>/dev/null
cd "$STREAM" || exit 1
echo "=== play $(date) ===" >> "$LOG"
exec >> "$LOG" 2>&1
exec /mnt/SDCARD/spruce/bin/python/bin/python3.10 /mnt/SDCARD/App/YouTubeA30/player.py
