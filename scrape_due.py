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

Exit code 0 = scrape due, 1 = nothing to do. Prints the reason either way.
"""

import sqlite3
import sys
from datetime import date, timedelta

import config

LOOKBACK_DAYS = 4  # a postponed game stops counting after this, so it can't trigger scrapes forever


def main():
    today = date.today()
    since = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
    conn = sqlite3.connect(config.DB_PATH)
    due = []
    for league, cfg in config.LEAGUES.items():
        if not cfg.get("active"):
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
