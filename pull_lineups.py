"""
pull_lineups.py

Fetches announced starting XIs (teams are usually named about an hour
before kick-off) from ESPN's public site API and saves them into the
announced_lineups table (in lineups.db, config.LINEUPS_DB_PATH), matched
to our fixtures and FBref player IDs.
generate_dashboard.py then shows each fixture's confirmed XI plus the
lineup_picks.py top-3 picks (fouled / commits a foul / shot on target / shot).

FBref only publishes lineups in its match report AFTER the game, which is
why this uses a second source. ESPN's API is unofficial (no key, no
sign-up) - if it ever changes shape this script just finds nothing new and
the dashboard carries on without picks.

Only looks at games kicking off within LOOKAHEAD_MINUTES, or already under
way, that don't have both lineups saved yet - so it's cheap to run every
10-15 minutes on a matchday (see matchday_lineups.ps1).

Usage:
    python pull_lineups.py              # leagues in config with an ESPN code
    python pull_lineups.py --any-time   # ignore the kick-off window (testing)

Also freezes each new lineup's top-3 picks into pick_log (lineup_picks.py),
so the dashboard's Review tab can later check them against the real stats.

Exit code 2 = new lineups/picks were saved (the dashboard needs rebuilding),
0 = nothing new.
"""

import argparse
import json
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

import config
from lineup_picks import freeze_missing_picks, match_player, team_similarity

ESPN_LEAGUES = {"EPL": "eng.1", "CHAMP": "eng.2", "L1": "eng.3", "SPFL": "sco.1", "MLS": "usa.1"}
ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
LOOKAHEAD_MINUTES = 120


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (player-stats-hub)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def ensure_table(conn):
    """announced_lineups lives in config.LINEUPS_DB_PATH, attached as `lu`."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lu.announced_lineups (
               league TEXT, espn_event_id TEXT, kickoff_utc TEXT, match_day TEXT,
               home_team TEXT, away_team TEXT, team TEXT, is_home INTEGER,
               espn_player_name TEXT, player_id TEXT, player_name TEXT, position TEXT,
               is_starter INTEGER, jersey TEXT, fetched_at TEXT,
               PRIMARY KEY (espn_event_id, team, espn_player_name))"""
    )


def find_fixture(conn, league, kickoff, espn_home, espn_away):
    """Our (home_team, away_team, match_day) for an ESPN event, matched on
    date (+/- 1 day, since FBref uses the local date and ESPN UTC) and the
    best word overlap of both team names."""
    day = kickoff.date()
    lo, hi = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat() + " 23:59:59"
    rows = conn.execute(
        "SELECT h.team, a.team, h.match_date FROM fixtures h JOIN fixtures a "
        "ON a.league = h.league AND a.match_id = h.match_id AND a.is_home = 0 "
        "WHERE h.league = ? AND h.is_home = 1 AND h.match_date BETWEEN ? AND ?",
        (league, lo, hi),
    ).fetchall()
    best, best_score = None, 0
    for home, away, match_date in rows:
        sh, sa = team_similarity(espn_home, home), team_similarity(espn_away, away)
        if sh > 0.3 and sa > 0.3 and sh + sa > best_score:
            best, best_score = (home, away, match_date.split(" ")[0]), sh + sa
    return best


def team_squad(conn, league, season, team):
    teams = [r[0] for r in conn.execute(
        "SELECT DISTINCT team FROM player_match_stats WHERE league = ? AND season = ?", (league, season))]
    best = max(teams, key=lambda t: team_similarity(t, team), default=None)
    if not best or team_similarity(best, team) == 0:
        return []
    return conn.execute(
        "SELECT DISTINCT player_id, player_name FROM player_match_stats WHERE league = ? AND season = ? AND team = ?",
        (league, season, best),
    ).fetchall()


def pull_league(conn, league, espn_code, any_time):
    season = config.LEAGUES[league]["current_season"]
    now = datetime.now(timezone.utc)
    saved = 0
    for day in (now.date(), now.date() + timedelta(days=1)):
        try:
            board = fetch_json(f"{ESPN_BASE}/{espn_code}/scoreboard?dates={day:%Y%m%d}")
        except Exception as e:
            print(f"[{league}] Couldn't fetch ESPN fixtures for {day}: {e}")
            continue
        for ev in board.get("events", []):
            state = ev["status"]["type"]["state"]  # pre / in / post
            kickoff = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
            if state == "post":
                continue
            if not any_time and state == "pre" and kickoff - now > timedelta(minutes=LOOKAHEAD_MINUTES):
                continue
            have = conn.execute(
                "SELECT COUNT(DISTINCT team) FROM lu.announced_lineups WHERE espn_event_id = ?", (ev["id"],)
            ).fetchone()[0]
            if have >= 2:
                continue

            try:
                summary = fetch_json(f"{ESPN_BASE}/{espn_code}/summary?event={ev['id']}")
            except Exception as e:
                print(f"[{league}] Couldn't fetch {ev['name']}: {e}")
                continue
            rosters = {r.get("homeAway"): r for r in summary.get("rosters", [])}
            if not all(sum(1 for p in (rosters.get(s) or {}).get("roster", []) if p.get("starter")) >= 11
                       for s in ("home", "away")):
                print(f"[{league}] {ev['name']} ({kickoff:%H:%M} UTC): lineups not announced yet")
                continue

            espn_home = rosters["home"]["team"]["displayName"]
            espn_away = rosters["away"]["team"]["displayName"]
            fixture = find_fixture(conn, league, kickoff, espn_home, espn_away)
            if not fixture:
                print(f"[{league}] {espn_home} v {espn_away}: no matching fixture in our data - skipped")
                continue
            home_team, away_team, match_day = fixture

            fetched_at = now.isoformat(timespec="seconds")
            unmatched = []
            for side, team, is_home in (("home", home_team, 1), ("away", away_team, 0)):
                squad = team_squad(conn, league, season, team)
                for p in rosters[side]["roster"]:
                    name = p["athlete"]["displayName"]
                    hit = match_player(name, squad)
                    if p.get("starter") and not hit:
                        unmatched.append(name)
                    conn.execute(
                        "INSERT OR REPLACE INTO lu.announced_lineups VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (league, ev["id"], kickoff.isoformat(), match_day, home_team, away_team, team, is_home,
                         name, hit[0] if hit else None, hit[1] if hit else name,
                         (p.get("position") or {}).get("abbreviation"), int(bool(p.get("starter"))),
                         p.get("jersey"), fetched_at),
                    )
            conn.commit()
            saved += 1
            note = f" (no stats for: {', '.join(unmatched)})" if unmatched else ""
            print(f"[{league}] Saved lineups: {home_team} v {away_team}{note}")
    return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--any-time", action="store_true", help="ignore the kick-off window")
    args = parser.parse_args()

    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("ATTACH DATABASE ? AS lu", (config.LINEUPS_DB_PATH,))
    ensure_table(conn)
    total = 0
    for league, cfg in config.LEAGUES.items():
        if cfg.get("active") and league in ESPN_LEAGUES:
            total += pull_league(conn, league, ESPN_LEAGUES[league], args.any_time)
    # Freeze the top-3 picks for any lineup that doesn't have them yet, for
    # the dashboard's weekly Review (picks vs what actually happened)
    frozen = freeze_missing_picks(conn, {lg: cfg["current_season"] for lg, cfg in config.LEAGUES.items()})
    conn.close()
    print(f"New lineups saved: {total}" + (f", picks frozen for {frozen} fixture(s)" if frozen else ""))
    sys.exit(2 if total or frozen else 0)


if __name__ == "__main__":
    main()
