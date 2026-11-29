"""
scrape_due.py

Decides whether the full scrape (run_weekly_scrape.ps1) should run this
morning - called by scrape_if_due.ps1 from a daily scheduled task, so each
league's round gets scraped (and the dashboard's Review tab filled in) the
morning after it finishes, instead of waiting for a fixed weekday.

A scrape is due when any active league has fixtures from the last
LOOKBACK_DAYS days that our database still has as unplayed (i.e. not
scraped yet) AND no fixtures of its own today - so a Sat/Sun/Mon Premier
League round is picked up on Tuesday morning, not half-way through on
Monday. FBref usually has match reports up within a few hours of full time,
so the morning after is safe; anything it hasn't got yet is simply picked up
by the next scrape.

The Premier League uses the official Fantasy Premier League API instead:
due once FPL marks a new gameweek as finished AND data_checked (its stats
confirmed, normally the morning after the last game) - that also copes with
postponed/rearranged games, which plain dates can't. The last gameweek
handled is kept in logs/fpl_last_gameweek.txt. If FPL can't be reached, the
Premier League falls back to the fixture-date rule like the other leagues.

Exit code 0 = scrape due, 1 = nothing to do. Prints the reason either way.
"""

import json
import os
import sqlite3
import sys
import urllib.request
from datetime import date, timedelta

import config

LOOKBACK_DAYS = 4  # a postponed game stops counting after this, so it can't trigger scrapes forever
FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FPL_STATE_FILE = os.path.join("logs", "fpl_last_gameweek.txt")


def latest_checked_fpl_gameweek():
    """Highest FPL gameweek that's finished with its data checked, or None if FPL is unreachable."""
    try:
        req = urllib.request.Request(FPL_URL, headers={"User-Agent": "Mozilla/5.0 (player-stats-hub)"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            events = json.load(resp)["events"]
    except Exception as e:
        print(f"[EPL] Couldn't reach the FPL API ({e}) - using fixture dates instead")
        return None
    done = [e["id"] for e in events if e["finished"] and e["data_checked"]]
    return max(done, default=0)


def epl_due_by_fpl():
    """True/False from FPL, or None to fall back to the fixture-date rule."""
    latest = latest_checked_fpl_gameweek()
    if latest is None:
        return None
    try:
        with open(FPL_STATE_FILE) as f:
            last = int(f.read().strip())
    except (OSError, ValueError):
        # First run: everything up to now has already been scraped weekly
        last = latest
    os.makedirs(os.path.dirname(FPL_STATE_FILE), exist_ok=True)
    with open(FPL_STATE_FILE, "w") as f:
        f.write(str(latest))
    if latest > last:
        print(f"[EPL] FPL gameweek {latest} finished and checked - scrape due")
        return True
    print(f"[EPL] No newly finished FPL gameweek (last done: {latest})")
    return False


def main():
    today = date.today()
    since = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
    conn = sqlite3.connect(config.DB_PATH)
    due = []
    for league, cfg in config.LEAGUES.items():
        if not cfg.get("active"):
            continue
        if league == "EPL":
            by_fpl = epl_due_by_fpl()
            if by_fpl is not None:
                if by_fpl:
                    due.append(league)
                continue
        unscraped = conn.execute(
            "SELECT COUNT(DISTINCT match_id) FROM fixtures WHERE league = ? AND is_played = 0 "
            "AND match_date >= ? AND match_date < ?",
            (league, since, today.isoformat()),
        ).fetchone()[0]
        if not unscraped:
            continue
        playing_today = conn.execute(
            "SELECT COUNT(DISTINCT match_id) FROM fixtures WHERE league = ? AND match_date LIKE ?",
            (league, today.isoformat() + "%"),
        ).fetchone()[0]
        if playing_today:
            print(f"[{league}] {unscraped} game(s) to scrape, but the round's still going ({playing_today} today) - waiting")
        else:
            print(f"[{league}] round finished: {unscraped} game(s) to scrape")
            due.append(league)
    conn.close()

    if due:
        print(f"Scrape due ({', '.join(due)}).")
        sys.exit(0)
    print("No finished rounds waiting - no scrape today.")
    sys.exit(1)


if __name__ == "__main__":
    main()
