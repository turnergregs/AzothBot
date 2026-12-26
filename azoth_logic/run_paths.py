"""New players' paths, run by run: the graph behind /stats paths.

Caleb's design, 2026-10-08, from the game repo's player-paths prototype
(docs/USER_BEHAVIOR_VISUALS_PLAN.md there). Rebuilt 2026-12-26 for the boss
rush onboarding (game docs/ONBOARDING_RUSH_PLAN.md § One new thing a run): the
first run is the only tutorial and goes on as a real run once its first fight
is won, and there are no lesson runs. Until then the card had a row per lesson,
and read a tutorial that got through its first fight as "No tutorial".

  * Row 0 is the tutorial's run, by the furthest any of the player's tutorial
    runs got: WON its first fight, left AT_FIGHT 1 (lost to it or not), or left
    in TRAINING before it. A player with no tutorial run starts at "No tutorial".
  * Every row after it is one later run: IMPROVED when it won more fights than
    any of the player's runs before it, the tutorial's included and whatever
    the hero; SAME when it won as many; SHORT when it won fewer. A tutorial
    replayed is on no later row.
  * A path ends in STOPPED once the player has gone 3 days without a run, or
    PLAYED ON past the last run shown. A player who ran in the last 3 days has
    no end node: their path stops at their latest run until their next run, or
    3 idle days, shows up in a later report.

Which runs are a tutorial's cannot be read off `games.format`: the game
relabels the run `boss_rush` as its first fight is won. mark_runs reads it off
the prompts the run showed.

Pure: game rows in, a `Paths` out. The drawing is stats_cards.paths_card.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from azoth_logic.stats_format import CUTOFF_VERSION

ACTIVE = timedelta(days=3)       # a player with a run this recent has not stopped
IN_PROGRESS = timedelta(hours=2) # a resultless last run this recent may still be going
WINS = {"victory", "no_boss_key", "boss_rush_complete"}
FINAL_FIGHT = 11                 # a boss rush's last fight before act 5's (game assets/boss_rush.json)

# The first build whose first run is the tutorial and then a real run. Players
# who started on an earlier one had lessons, and are left out.
ONBOARDING_FROM = "0.17.0"

# Node kinds, in the order a row lists them.
WON, AT_FIGHT, TRAINING, NO_TUTORIAL, IMPROVED, SAME, SHORT, STOPPED, PLAYED_ON = (
    "won", "at_fight", "training", "no_tutorial", "improved", "same", "short", "stopped", "played_on")
_KIND_ORDER = {WON: 0, AT_FIGHT: 1, TRAINING: 2, NO_TUTORIAL: 3,
               IMPROVED: 0, SAME: 1, SHORT: 2, STOPPED: 3, PLAYED_ON: 4}
NODE_LABELS = {WON: "Won fight 1", AT_FIGHT: "Left at fight 1", TRAINING: "Left in training",
               NO_TUTORIAL: "No tutorial", PLAYED_ON: "Played on"}

TUTORIAL_FORMAT = "tutorial"
TUTORIAL_ROW = 0
FIRST_RUN_ROW = 1
# The tutorial's prompt that opens its first fight: a player can leave there
# before the fight's turn is ever sent.
FIGHT_STEP = "boss"

# `tutorial_steps.tutorial` is a tutorial's own name (`link_basics`) on its
# steps, and the run's format on everything else (a hero's line, a look at
# Tutorial So Far). Only the first kind says the run was a tutorial.
_RUN_FORMATS = {"tutorial", "boss_rush", "standard", "legacy", "practice"}


def is_aside(row: dict) -> bool:
    """A tutorial_steps row that is not one of the tutorial's own steps."""
    name = str(row.get("tutorial") or "")
    return name in _RUN_FORMATS or name.startswith("lesson_")


def tutorial_games(steps: list) -> set:
    """The game uuids among tutorial_steps rows that showed a tutorial's steps."""
    return {r["game_uuid"] for r in steps if r.get("game_uuid") and not is_aside(r)}


def is_tutorial(game: dict) -> bool:
    """Whether a run was the tutorial's: marked by mark_runs, or still labelled
    one (its first fight never won, or no prompt row reached the database)."""
    return bool(game.get("tutorial_run")) or game.get("format") == TUTORIAL_FORMAT


def mark_runs(games: list, steps: list, turns: list) -> None:
    """Set on each run, from its tutorial_steps and turns rows: `tutorial_run`,
    `fights_won`, and `at_fight`, whether it reached a real fight. The
    training drill has no boss, so it is neither a fight won nor one reached."""
    by_uuid = {g["uuid"]: g for g in games if g.get("uuid")}
    tutorials = tutorial_games(steps)
    for uuid, g in by_uuid.items():
        g["tutorial_run"] = uuid in tutorials
        g["fights_won"] = 0
        g["at_fight"] = False
    for r in steps:
        if r.get("game_uuid") in by_uuid and r.get("step") == FIGHT_STEP and not is_aside(r):
            by_uuid[r["game_uuid"]]["at_fight"] = True
    for t in turns:
        g = by_uuid.get(t.get("game_uuid"))
        if g is None or t.get("boss_id") is None:
            continue
        g["at_fight"] = True
        g["fights_won"] += 1 if t.get("boss_result") == "win" else 0


@dataclass(eq=False)
class Node:
    row: int
    kind: str
    label: str = ""          # the tutorial row's names, and "Played on"
    players: int = 0


@dataclass
class Paths:
    """`rows[r]` lists row r's nodes in display order; `links` maps a
    (from, to) pair of nodes to the players who took that step."""
    players: int
    rows: list = field(default_factory=list)
    links: dict = field(default_factory=dict)


def _version_key(version) -> list:
    return [int(p) if p.isdigit() else -1 for p in str(version or "").split(".")]


def parse_time(value) -> datetime:
    """A `started_at` as a datetime. PostgREST trims trailing zeros from the
    fraction (`.12+00:00`), which Python 3.10's fromisoformat refuses, so the
    fraction is dropped: a second is finer than anything here measures."""
    if isinstance(value, datetime):
        return value
    text = re.sub(r"\.\d+", "", str(value)).replace("Z", "+00:00")
    when = datetime.fromisoformat(text)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def fights_won(game: dict) -> int:
    """The fights a run won. A won run won them all, even if a turn is missing."""
    won = int(game.get("fights_won") or 0)
    return max(won, FINAL_FIGHT) if game.get("result") in WINS else won


def tutorial_kind(tutorials: list) -> str:
    """The first row's node for a player's tutorial runs, by the furthest."""
    if any(fights_won(g) for g in tutorials):
        return WON
    return AT_FIGHT if any(g.get("at_fight") for g in tutorials) else TRAINING


def finished_runs(runs: list, until: datetime) -> list:
    """`runs` without a last one that may still be going: no result, and
    started within IN_PROGRESS of `until`."""
    if runs and runs[-1].get("result") is None and until - parse_time(runs[-1]["started_at"]) < IN_PROGRESS:
        return runs[:-1]
    return runs


def steps(runs: list, until: datetime) -> list:
    """One player's steps, top row first: `(row, kind)`. `runs` are the
    player's games in start order, marked by mark_runs. An old resultless run
    was abandoned and counts; one that may still be going does not."""
    runs = finished_runs(runs, until)
    if not runs:
        return []
    tutorials = [g for g in runs if is_tutorial(g)]
    out = [(TUTORIAL_ROW, tutorial_kind(tutorials) if tutorials else NO_TUTORIAL)]
    best = max((fights_won(g) for g in tutorials), default=0)
    for i, g in enumerate(g for g in runs if not is_tutorial(g)):
        won = fights_won(g)
        out.append((FIRST_RUN_ROW + i, IMPROVED if won > best else SAME if won == best else SHORT))
        best = max(best, won)
    return out


def new_arrivals(games: list, earlier: set, cohorts: dict) -> dict:
    """player_uuid -> their solo runs at the cutoff, oldest first, for the
    players who ARRIVED in the window `games` covers.

    `games` are the solo runs started in the window; `earlier` the players with
    any run before it (they arrived earlier); `cohorts` player_uuid -> cohort
    from player_cohort_view, where a player missing from the view is new (as
    survey_answer_view counts them). Developers and veterans are left out: a
    veteran's path starts partway through.
    """
    by_player: dict = {}
    for g in games:
        p = g.get("player_uuid")
        if not p or p in earlier or cohorts.get(p, "new") != "new" or not g.get("started_at"):
            continue
        if _version_key(g.get("version")) < _version_key(CUTOFF_VERSION):
            continue
        by_player.setdefault(p, []).append(g)
    for runs in by_player.values():
        runs.sort(key=lambda g: parse_time(g["started_at"]))
    return by_player


def on_this_onboarding(by_player: dict) -> dict:
    """The players whose first run was on ONBOARDING_FROM or later."""
    return {p: runs for p, runs in by_player.items()
            if runs and _version_key(runs[0].get("version")) >= _version_key(ONBOARDING_FROM)}


def build(by_player: dict, until: datetime, runs_shown: int = 4) -> Paths:
    """The graph: the tutorial's row, then `runs_shown` run rows, then a row
    for the paths that go on past the last run shown. A path's end node sits in
    the row after its last step."""
    nodes: dict = {}
    links: dict = {}

    def node(row, kind):
        return nodes.setdefault((row, kind), Node(row, kind, NODE_LABELS.get(kind, "")))

    last_row = FIRST_RUN_ROW + runs_shown - 1
    players = 0
    for runs in by_player.values():
        path = steps(runs, until)
        if not path:
            continue
        players += 1
        shown = [s for s in path if s[0] <= last_row]
        prev = None
        for row, kind in shown:
            n = node(row, kind)
            n.players += 1
            if prev is not None:
                links[(prev, n)] = links.get((prev, n), 0) + 1
            prev = n
        end_row = shown[-1][0] + 1
        if len(path) > len(shown):
            end = node(end_row, PLAYED_ON)
        elif until - parse_time(runs[-1]["started_at"]) >= ACTIVE:
            end = node(end_row, STOPPED)
        else:
            continue     # ran in the last 3 days: no end node yet
        end.players += 1
        links[(prev, end)] = links.get((prev, end), 0) + 1

    depth = max((n.row for n in nodes.values()), default=-1) + 1
    rows = [sorted((n for n in nodes.values() if n.row == r),
                   key=lambda n: _KIND_ORDER[n.kind]) for r in range(depth)]
    return Paths(players, rows, links)
