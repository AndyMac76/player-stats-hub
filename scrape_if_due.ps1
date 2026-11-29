# scrape_if_due.ps1
#
# Daily morning check (Windows Task Scheduler, "PlayerStats Weekly Scrape"
# task): runs the full scrape - run_weekly_scrape.ps1, which also sends the
# database to the Pi to publish - only when scrape_due.py says a league's
# round has finished and hasn't been scraped yet (Premier League: FPL marks
# the gameweek finished and data-checked; other leagues: no games today and
# unscraped ones from the last few days). Most days it's a few seconds and
# nothing else happens.

$env:PYTHONIOENCODING = "utf-8"

$ProjectDir = "C:\Users\andym\OneDrive\Projects\Player Stats Hub"
$PythonExe  = "C:\Users\andym\AppData\Local\Programs\Python\Python314\python.exe"
$LogDir     = Join-Path $ProjectDir "logs"
$LogFile    = Join-Path $LogDir "scrape_checks.log"

if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}
Set-Location $ProjectDir

"`n=== $(Get-Date -Format 'yyyy-MM-dd HH:mm') scrape check ===" | Tee-Object -FilePath $LogFile -Append
& $PythonExe "scrape_due.py" 2>&1 | Tee-Object -FilePath $LogFile -Append
if ($LASTEXITCODE -eq 0) {
    & (Join-Path $ProjectDir "run_weekly_scrape.ps1")
}
