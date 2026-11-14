#!/bin/sh
# Install (or reinstall) the daily launchd job for the current user.
set -e
cd "$(dirname "$0")/../.."
LABEL=local.yt-trend-pipeline.daily
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p logs "$HOME/Library/LaunchAgents"
plutil -lint "scripts/launchd/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true   # remove the old version if loaded
cp "scripts/launchd/$LABEL.plist" "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "Installed $LABEL. Next run: daily at 15:30. Logs: logs/daily.log"
