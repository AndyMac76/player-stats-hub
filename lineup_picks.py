"""
lineup_picks.py

Once a starting XI is announced (pull_lineups.py), ranks each team's
starters by how likely they are to record at least one of:

    fouled     - be fouled            (player_match_stats.fouls_drawn)
    fouls      - commit a foul        (player_match_stats.fouls)
    sot        - have a shot on target (player_match_stats.shots_on_target)
    shots      - have a shot          (player_match_stats.shots)

Method, per player and stat:
  1. Current-season rate per minute, shrunk toward the league average for
     the player's position group (GK/DF/MF/FW) with PRIOR_MINUTES of
     "phantom" average minutes - so a player with one 20-minute cameo and a
     lucky shot doesn't top the list.
  2. Expected minutes = his average minutes in this season's starts
     (DEFAULT_START_MINUTES if he has fewer than 2 starts), capped at 90.
  3. Opponent factor - how much the opponent gives up of that stat
     compared with the league average per game (fouls committed by them
     for "fouled", fouls their opponents commit for "fouls", shots/SOT
     conceded for the shooting stats), shrunk toward 1.0 and clamped so one
     odd game can't swing it.
  4. Expected count lambda = rate x minutes x factor, and
     P(at least one) = 1 - exp(-lambda) (Poisson) - also P(2+) and P(3+)
     from the same Poisson, shown alongside on the dashboard. Ranking is by
     P(1+), which orders players the same as lambda does.

Used by generate_dashboard.py when it builds the Fixtures view.
"""

import math
import re
import unicodedata
from datetime import datetime, timezone

import pandas as pd

PICK_STATS = {
    # key: (player_match_stats column, team_match_stats column for the opponent
    #       factor, whose rows count: "opp" = the opponent's own rows,
    #       "vs_opp" = rows of teams playing AGAINST the opponent)
    "fouled": ("fouls_drawn", "fouls", "opp"),
    "fouls": ("fouls", "fouls", "vs_opp"),
    "sot": ("shots_on_target", "shots_on_target", "vs_opp"),
    "shots": ("shots", "shots_total", "vs_opp"),
}
TOP_N = 3
PRIOR_MINUTES = 270          # three full games of position-average "phantom" data
DEFAULT_START_MINUTES = 78   # typical minutes for a starter with too few starts to judge
FACTOR_PRIOR_GAMES = 5       # opponent factor shrinks toward 1.0 with this many phantom games
FACTOR_RANGE = (0.75, 1.35)

_STOP_WORDS = {"fc", "afc", "cf", "sc", "the", "and", "hove", "albion", "hotspur", "de"}


# ---------------------------------------------------------------------------
# Name matching (ESPN names vs FBref names)
# ---------------------------------------------------------------------------

def norm_text(s):
    s = unicodedata.normalize("NFKD", str(s).replace("ß", "ss"))  # ß has no ASCII form: Groß -> gross.encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", " ", s).split()


def team_tokens(name):
    words = ["united" if w == "utd" else w for w in norm_text(name.replace("&", " "))]
    return {w for w in words if w not in _STOP_WORDS}


def team_similarity(a, b):
    """0..1 word overlap between two team names, e.g. 'Brighton & Hove Albion'
    vs 'Brighton' = 1.0, 'Manchester City' vs 'Manchester Utd' = 0.33."""
    ta, tb = team_tokens(a), team_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def match_player(espn_name, candidates):
    """Match an ESPN display name to one of the team's FBref players.
    candidates: list of (player_id, player_name). Tries exact (accent- and
    case-insensitive), then a unique surname, then unique initial+surname.
    Returns (player_id, player_name) or None."""
    words = norm_text(espn_name)
    if not words:
        return None
    full = " ".join(words)
    by_full = [c for c in candidates if " ".join(norm_text(c[1])) == full]
    if len(by_full) == 1:
        return by_full[0]
    surname = words[-1]
    by_last = [c for c in candidates if norm_text(c[1])[-1:] == [surname]]
    if len(by_last) == 1:
        return by_last[0]
    by_initial = [c for c in by_last if norm_text(c[1])[0][:1] == words[0][:1]]
    if len(by_initial) == 1:
        return by_initial[0]
    # Players FBref knows by one name ("Alisson" for ESPN's "Alisson Becker")
    by_mononym = [c for c in candidates if len(norm_text(c[1])) == 1 and norm_text(c[1])[0] in words]
    if len(by_mononym) == 1:
        return by_mononym[0]
    return None


# ---------------------------------------------------------------------------
# Rates
# ---------------------------------------------------------------------------

def at_least(lam, n):
    """[P(>=1), P(>=2), ... P(>=n)] for a Poisson count with mean lam."""
    out, below, term = [], 0.0, math.exp(-lam)  # term = P(exactly k), starting at k=0
    for k in range(n):
        below += term
        out.append(round(max(0.0, 1 - below), 3))
        term *= lam / (k + 1)
    return out


def position_group(pos):
    """FBref ('CB', 'FW,MF'...) or ESPN ('G', 'CD-L', 'AM'...) position -> GK/DF/MF/FW."""
    p = (pos if isinstance(pos, str) else "").split(",")[0].strip().upper()
    if p in ("GK", "G"):
        return "GK"
    if p.startswith(("CB", "LB", "RB", "WB", "DF", "CD", "D", "SW")):
        return "DF"
    if p.startswith(("FW", "LW", "RW", "F", "CF", "ST", "W")):
        return "FW"
    return "MF"


class LeagueModel:
    """Season data for one league, loaded once and reused for every fixture."""

    def __init__(self, conn, league, season):
        self.league = league
        stats = pd.read_sql(
            "SELECT player_id, team, position, minutes_played, fouls, fouls_drawn, shots, shots_on_target "
            "FROM player_match_stats WHERE league = ? AND season = ?",
            conn, params=(league, season),
        )
        stats["group"] = stats["position"].map(position_group)
        cols = [c for c, _, _ in PICK_STATS.values()]

        totals = stats.groupby("player_id")[["minutes_played"] + cols].sum()
        totals["group"] = stats.groupby("player_id")["group"].agg(lambda g: g.mode().iat[0])
        self.players = totals

        by_group = stats.groupby("group")[["minutes_played"] + cols].sum()
        self.group_rates = {
            g: {c: (row[c] / row["minutes_played"]) if row["minutes_played"] else 0 for c in cols}
            for g, row in by_group.iterrows()
        }

        starts = pd.read_sql(
            "SELECT player_id, minutes_played FROM lineups "
            "WHERE league = ? AND season = ? AND is_starter = 1 AND minutes_played IS NOT NULL",
            conn, params=(league, season),
        )
        agg = starts.groupby("player_id")["minutes_played"].agg(["mean", "count"])
        self.start_minutes = {pid: min(90.0, r["mean"]) for pid, r in agg.iterrows() if r["count"] >= 2}

        # Players per team this season, for name matching
        self.squads = {}
        for team, grp in pd.read_sql(
            "SELECT DISTINCT team, player_id, player_name FROM player_match_stats WHERE league = ? AND season = ?",
            conn, params=(league, season),
        ).groupby("team"):
            self.squads[team] = list(zip(grp["player_id"], grp["player_name"]))

        self.team_games = pd.read_sql(
            "SELECT team, opponent, fouls, shots_on_target, shots_total "
            "FROM team_match_stats WHERE league = ? AND season = ?",
            conn, params=(league, season),
        )

    def squad_for(self, team):
        """FBref players for the team whose name best matches `team`."""
        best = max(self.squads, key=lambda t: team_similarity(t, team), default=None)
        if best is None or team_similarity(best, team) == 0:
            return []
        return self.squads[best]

    def opponent_factor(self, opponent, tm_col, whose):
        tg = self.team_games
        if tg.empty:
            return 1.0
        names = tg["team"] if whose == "opp" else tg["opponent"]
        sims = names.map(lambda n: team_similarity(n, opponent))
        rows = tg[sims == sims.max()] if sims.max() > 0 else tg.iloc[0:0]
        league_avg = tg[tm_col].mean()
        if rows.empty or not league_avg:
            return 1.0
        n = len(rows)
        raw = rows[tm_col].mean() / league_avg
        shrunk = (raw * n + FACTOR_PRIOR_GAMES) / (n + FACTOR_PRIOR_GAMES)
        return max(FACTOR_RANGE[0], min(FACTOR_RANGE[1], shrunk))

    def player_rate(self, player_id, col, fallback_group):
        """Per-minute rate shrunk toward the position-group average."""
        if player_id in self.players.index:
            row = self.players.loc[player_id]
            prior = self.group_rates.get(row["group"], {}).get(col, 0)
            return (row[col] + prior * PRIOR_MINUTES) / (row["minutes_played"] + PRIOR_MINUTES)
        return self.group_rates.get(fallback_group, {}).get(col, 0)

    def picks(self, starters, opponent):
        """starters: list of dicts with player_id (or None), player_name, position.
        Returns {stat_key: [{"player_name", "prob", "has_data"}...top N]}."""
        out = {}
        for key, (col, tm_col, whose) in PICK_STATS.items():
            factor = self.opponent_factor(opponent, tm_col, whose)
            ranked = []
            for p in starters:
                pid = p.get("player_id")
                group = position_group(p.get("position"))
                rate = self.player_rate(pid, col, group)
                minutes = self.start_minutes.get(pid, DEFAULT_START_MINUTES)
                lam = rate * minutes * factor
                ranked.append({
                    "player_id": pid,
                    "player_name": p["player_name"],
                    "prob": round(1 - math.exp(-lam), 3),
                    "probs": at_least(lam, 3),
                    "has_data": pid in self.players.index,
                })
            ranked.sort(key=lambda r: r["prob"], reverse=True)
            out[key] = ranked[:TOP_N]
        return out


# ---------------------------------------------------------------------------
# Frozen picks - saved once, when the lineup is announced, so the weekly
# review checks exactly what was shown before kick-off (recomputing later
# would quietly use stats from the game being reviewed).
# ---------------------------------------------------------------------------

PICK_LOG_SQL = """CREATE TABLE IF NOT EXISTS lu.pick_log (
    league TEXT, match_day TEXT, home_team TEXT, away_team TEXT, team TEXT,
    stat TEXT, rank INTEGER, player_id TEXT, player_name TEXT,
    p1 REAL, p2 REAL, p3 REAL, made_at TEXT,
    PRIMARY KEY (league, match_day, home_team, team, stat, rank))"""


def freeze_missing_picks(conn, seasons):
    """Compute and save picks for every announced lineup that has none yet.
    conn has lineups.db attached as `lu`; seasons = {league: current_season}.
    Returns how many fixtures got picks."""
    conn.execute(PICK_LOG_SQL)
    todo = conn.execute(
        "SELECT DISTINCT league, match_day, home_team, away_team FROM lu.announced_lineups a "
        "WHERE NOT EXISTS (SELECT 1 FROM lu.pick_log p WHERE p.league = a.league "
        "AND p.match_day = a.match_day AND p.home_team = a.home_team)"
    ).fetchall()
    models = {}
    made_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for league, day, home, away in todo:
        if league not in models:
            models[league] = LeagueModel(conn, league, seasons[league])
        for is_home, team, opponent in ((1, home, away), (0, away, home)):
            starters = [
                {"player_id": pid, "player_name": name, "position": pos}
                for pid, name, pos in conn.execute(
                    "SELECT player_id, player_name, position FROM lu.announced_lineups "
                    "WHERE league = ? AND match_day = ? AND home_team = ? AND is_home = ? AND is_starter = 1",
                    (league, day, home, is_home),
                )
            ]
            for stat, ranked in models[league].picks(starters, opponent).items():
                for rank, p in enumerate(ranked, 1):
                    conn.execute(
                        "INSERT OR REPLACE INTO lu.pick_log VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (league, day, home, away, team, stat, rank, p["player_id"], p["player_name"],
                         *p["probs"], made_at),
                    )
    conn.commit()
    return len(todo)
