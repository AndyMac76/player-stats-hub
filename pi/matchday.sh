#!/bin/bash
# pi/matchday.sh - run from cron every 15 minutes on the Raspberry Pi.
#
# pull_lineups.py checks ESPN for starting XIs announced for games kicking
# off in the next 2 hours. Only when it saves new ones (exit code 2) does
# this rebuild and publish the dashboard (pi/publish.sh) with the confirmed
# XI and top-3 picks. Otherwise it's a quick no-op.
#
# Logs go to logs/matchday-YYYY-MM-DD.log, kept for 14 days.
#
# crontab line (crontab -e):
#   */15 * * * * bash $HOME/player-stats-hub/pi/matchday.sh

cd "$(dirname "$0")/.." || exit 1
export PYTHONIOENCODING=utf-8
mkdir -p logs
LOG="logs/matchday-$(date +%Y-%m-%d).log"
find logs -name 'matchday-*.log' -mtime +14 -delete

{
    echo "=== $(date +%H:%M) lineup check ==="
    .venv/bin/python pull_lineups.py
    if [ $? -eq 2 ]; then
        echo "--- New lineups - rebuilding and publishing"
        bash pi/publish.sh "Lineups update"
    fi
} >> "$LOG" 2>&1
