#!/bin/sh
# Install (or reinstall) the daily launchd job for the current user.
set -e
cd "$(dirname "$0")/../.."
LABEL=local.yt-trend-pipeline.daily
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p logs "$HOME/Library/LaunchAgents"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true   # remove the old version if loaded
# The plist in git uses __PROJECT_DIR__ so it works on any machine; fill in this folder's path.
sed "s#__PROJECT_DIR__#$(pwd)#g" "scripts/launchd/$LABEL.plist" > "$DEST"
plutil -lint "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "Installed $LABEL. Next run: daily at 15:30. Logs: logs/daily.log"
