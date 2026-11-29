#!/bin/bash
# pi/publish.sh - rebuild dashboard.html and push it to GitHub Pages.
#
# The Raspberry Pi is the ONLY machine that publishes the dashboard (the PC
# just scrapes and sends the database over), so there's never a clash
# between two machines pushing dashboard.html. Called by:
#   - pi/matchday.sh, when new lineups have been saved
#   - run_weekly_scrape.ps1 on the PC (over SSH), after it copies across a
#     fresh player_stats.db
# Pulls first, so code changes pushed from the PC go live automatically.
#
# Usage: bash pi/publish.sh ["commit message prefix"]

set -u
cd "$(dirname "$0")/.." || exit 1
export PYTHONIOENCODING=utf-8

# One publish at a time - a weekly update and a lineup update could land together
exec 9>/tmp/player-stats-hub-publish.lock
flock 9

git checkout -- dashboard.html 2>/dev/null   # the last build is about to be replaced anyway
git pull --ff-only -q || echo "WARNING: git pull failed - building with the code already here"

.venv/bin/python generate_dashboard.py | grep -v "Building squads"

git add dashboard.html
if git diff --cached --quiet; then
    echo "No changes to dashboard.html - nothing to publish."
else
    git commit -q -m "${1:-Auto-update} dashboard.html ($(date +%Y-%m-%d_%H-%M))"
    git push -q && echo "Published to GitHub Pages." || echo "WARNING: git push failed"
fi
