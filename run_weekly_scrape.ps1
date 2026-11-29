# run_weekly_scrape.ps1
#
# Weekly refresh for the Player Stats Hub project - covers every active
# league in config.LEAGUES (currently MLS and EPL) in a single run, since
# each pipeline script loops over active leagues by default:
#   1. Pulls each league's full season schedule into fixtures
#      (cheap, catches newly-assigned match-report IDs for fixtures that
#      were previously only "pending-...")
#   2. Scrapes any newly completed matches into player_match_stats,
#      lineups, and match_events
#   3. Backfills lineups/events for any match that has player_match_stats
#      but is still missing lineups/events - catches matches where step 2
#      saved the stats but a transient error skipped lineups/events for
#      that match (scrape_player_match_stats.py won't retry it on its own,
#      since its resumability check is keyed off player_match_stats already
#      being present)
#   4. Pulls season-level aggregates into player_season_stats
#   5. Recalculates the rolling 5-match averages into player_rolling_stats
#   6. Reviews last gameweek's locked-in MLS predictions against this
#      run's freshly-scraped real results (mls_prediction_reviews),
#      then locks in fresh predictions for the upcoming MLS gameweek
#      (mls_predictions) using the now-up-to-date history - see
#      mls_predictions.py/predict_mls_gameweek.py/review_mls_predictions.py.
#      Standalone research, not wired into the dashboard yet - only the 5
#      markets that beat a naive baseline in validate_mls_predictions.py
#      (corners/cards/fouls/shots/SOT) are predicted; goals/result/BTTS/
#      over-under didn't clear that bar and are deliberately left out.
#   7. Regenerates dashboard.html from the refreshed data - without this
#      step the database stays current but the actual page everyone looks
#      at (including the desktop shortcuts and the live GitHub Pages copy)
#      would silently go stale
#   8. Sends the fresh player_stats.db (plus ..\fbref_common\fixture_helpers.py)
#      to the Raspberry Pi and has it rebuild + publish the dashboard
#      (pi/publish.sh). Since 2026-11-29 the Pi is the ONLY machine that
#      pushes dashboard.html to GitHub Pages
#      (andymac76.github.io/player-stats-hub) - it also adds confirmed
#      lineups and picks on matchdays (pi/matchday.sh, every 15 min via
#      cron) - so this PC never commits dashboard.html itself. Non-fatal if
#      it fails (e.g. Pi offline), just logged and skipped.
#
# The OLD betting predictions (both the in-house corners/cards/fouls/shots
# models and The Corner Kick's EPL model) were pulled out of this pipeline
# and the dashboard on 2026-09-22 - accuracy wasn't good enough to trust.
# Nothing reads train_betting_models.py/predict_betting_stats.py anymore;
# step 6 above is a from-scratch replacement, built with an accuracy
# review loop from day one.
#
# Logs output to a timestamped file so a failure overnight is easy to
# check the next day.

# Player/team names routinely contain non-ASCII characters (accents,
# Balkan/Scandinavian names, etc.) - without this, Python's stdout defaults
# to the Windows console's codepage (cp1252) on this machine, which can't
# encode them. Any print() of such a name then crashes mid-match, aborting
# that match's processing before anything gets saved.
$env:PYTHONIOENCODING = "utf-8"

$ProjectDir = "C:\Users\andym\OneDrive\Projects\Player Stats Hub"
$PythonExe  = "C:\Users\andym\AppData\Local\Programs\Python\Python314\python.exe"
$LogDir     = Join-Path $ProjectDir "logs"

if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}

$Timestamp = Get-Date -Format "yyyy-MM-dd_HH-mm"
$LogFile   = Join-Path $LogDir "scrape_$Timestamp.log"

Set-Location $ProjectDir

Write-Output "=== Starting weekly run: $Timestamp ===" | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Pulling full schedules ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "pull_full_schedule.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Scraping newly completed matches ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "scrape_player_match_stats.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Backfilling any missed lineups/events ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "backfill_lineups_events.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Pulling season aggregates ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "pull_season_aggregates.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Recalculating rolling stats ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "rolling_stats.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Reviewing last gameweek's MLS predictions ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "review_mls_predictions.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Locking in MLS predictions for the upcoming gameweek ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "predict_mls_gameweek.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Regenerating dashboard.html ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "generate_dashboard.py" 2>&1 | Tee-Object -FilePath $LogFile -Append

Write-Output "=== Sending database to the Pi, which publishes the dashboard ===" | Tee-Object -FilePath $LogFile -Append
$Pi = "andymac76@andypi.local"
# Copy to a temporary name, then swap it in with one atomic mv, so a
# matchday lineup check on the Pi never reads a half-copied database.
scp -q player_stats.db "${Pi}:player-stats-hub/player_stats.db.incoming" 2>&1 | Tee-Object -FilePath $LogFile -Append
$dbSent = ($LASTEXITCODE -eq 0)
scp -q "..\fbref_common\fixture_helpers.py" "${Pi}:fbref_common/fixture_helpers.py" 2>&1 | Tee-Object -FilePath $LogFile -Append
if ($dbSent) {
    ssh $Pi "cd ~/player-stats-hub && mv player_stats.db.incoming player_stats.db && bash pi/publish.sh 'Auto-update'" 2>&1 | Tee-Object -FilePath $LogFile -Append
} else {
    Write-Output "WARNING: couldn't copy the database to the Pi - live dashboard not updated this week." | Tee-Object -FilePath $LogFile -Append
}

Write-Output "=== Done: $(Get-Date -Format 'yyyy-MM-dd_HH-mm') ===" | Tee-Object -FilePath $LogFile -Append
