"""New players' first tutorial, prompt by prompt: the graph behind the daily
report's tutorial steps card.

Turner, 2026-11-03: where in the tutorial do new players leave, and do they
come back? The game writes one `tutorial_steps` row per prompt a run shows
(game repo docs/DB_SCHEMA.md § tutorial_steps). Each new player whose first run
was the tutorial on the current onboarding (run_paths.ONBOARDING_FROM) is
followed through what that run teaches: training I (the scripted turn), training
II (the drill of attacks), the first fight, then the first shop. After that it
is a run like any other, and the funnel ends.

  * They REACHED every prompt that run showed.
  * The run ended in one of three ways. They FINISHED what it teaches (saw the
    last line, or won a second fight); LOST the first fight and never won it;
    or left at a prompt: the one still on screen when they left (`closed =
    false`), or, left between prompts, the last one shown.
  * Every ending is split by what the player did next, as /stats paths ends a
    path: replayed the tutorial, split by whether a replay won its first fight
    (REPLAYED_WON) or none did (REPLAYED); PLAYED_AGAIN (other runs only, or
    any run after finishing the first); STOPPED (3 days without a run); or
    RECENT (none of those yet).

A run is the tutorial's by its prompts, not its format, which becomes
`boss_rush` as the first fight is won (run_paths.mark_runs). Until 2026-12-26
the card read the format, so every player who got through was missing from it
and it showed little but the ones who left.

The hero's lines count beside the tutorial's own steps where they are part of
what the first run teaches (LINES). The "Need help?" reminder, looks at
Tutorial So Far and lines about cards met later are left out.

Prompts are added and renamed as the tutorial changes, so their order is read
from the rows (mean `step_index`), not fixed here.

Pure: rows in, a `Funnel` out. The drawing is stats_cards.tutorial_steps_card.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from azoth_logic import run_paths as rp

# The parts of the first run, in order.
TRAINING_1, TRAINING_2, FIGHT, SHOP = "training 1", "training 2", "fight", "shop"
GROUPS = (TRAINING_1, TRAINING_2, FIGHT, SHOP)
# The hero's lines the first run teaches with. The shop's are all shown while
# the turn count still reads the fight's, so they are filed by name.
SHOP_LINES = {"rating", "shop", "weapons", "all_learned"}
LINES = {"training_done", "vulnerable"} | SHOP_LINES
LAST_LINE = "all_learned"

REPLAYED_WON, REPLAYED = "replayed_won", "replayed"
PLAYED_AGAIN, STOPPED, RECENT = "played_again", "stopped", "recent"
ENDS = (STOPPED, REPLAYED, REPLAYED_WON, PLAYED_AGAIN, RECENT)
FINISHED, LOST = "finished", "lost"


@dataclass
class Step:
    key: str
    group: str               # one of GROUPS
    reached: int = 0
    left: dict = field(default_factory=lambda: dict.fromkeys(ENDS, 0))


@dataclass
class Funnel:
    """`steps` in tutorial order; `over` the runs that ended off a prompt
    (FINISHED / LOST) -> {end: players}. `players` is every player counted."""
    players: int
    steps: list = field(default_factory=list)
    over: dict = field(default_factory=dict)


def is_step(row: dict) -> bool:
    """A prompt of the first run's teaching: the tutorial's own, or one of LINES."""
    return bool(row.get("step")) and (not rp.is_aside(row) or row["step"] in LINES)


def first_tutorials(by_player: dict, until: datetime) -> dict:
    """player_uuid -> their first run, for the players whose first run was the
    tutorial. One that may still be going is left out, as /stats paths does."""
    return {p: runs[0] for p, runs in by_player.items()
            if rp.finished_runs(runs[:1], until) and rp.is_tutorial(runs[0])}


def after(runs: list, until: datetime, finished: bool = False) -> str:
    """What a player did after their first run. One who `finished` it had
    nothing left to replay for, so any later run is playing again."""
    replays = [g for g in runs[1:] if rp.is_tutorial(g)]
    if replays and not finished:
        return REPLAYED_WON if any(rp.fights_won(g) for g in replays) else REPLAYED
    if len(runs) > 1:
        return PLAYED_AGAIN
    return STOPPED if until - rp.parse_time(runs[-1]["started_at"]) >= rp.ACTIVE else RECENT


def _group(row: dict) -> str:
    """The part of the run a prompt was shown in. The opening prompts show
    before turn 1 starts, at turn_count 0."""
    if row["step"] in SHOP_LINES:
        return SHOP
    turn = int(row.get("turn_index") or 0)
    return TRAINING_1 if turn <= 1 else TRAINING_2 if turn == 2 else FIGHT


def build(by_player: dict, steps: list, turns: list, until: datetime) -> Funnel:
    """The funnel of each new player's first tutorial.

    `by_player`'s runs are marked by run_paths.mark_runs; `steps` are the
    tutorial_steps rows (game_uuid, tutorial, step, step_index, turn_index,
    closed) and `turns` the turns rows of those runs. A run with no prompt rows
    is left out: it showed none the game could send (a crash, or a quit flush
    that ran out of time), and counting it nowhere is better than counting it
    as a quit at the first prompt.
    """
    firsts = first_tutorials(by_player, until)
    games = {g["uuid"]: p for p, g in firsts.items()}
    rows_by_game: dict = {}
    for r in steps:
        if r.get("game_uuid") in games and is_step(r):
            rows_by_game.setdefault(r["game_uuid"], []).append(r)
    lost = {t["game_uuid"] for t in turns
            if t.get("boss_id") is not None and t.get("boss_result") == "loss"}

    # Order and group from every row: mean position, and the part most were in
    # (a node played again after a Continue has later turn numbers).
    index, group_of = {}, {}
    for rows in rows_by_game.values():
        for r in rows:
            index.setdefault(r["step"], []).append(int(r.get("step_index") or 0))
            group_of.setdefault(r["step"], Counter())[_group(r)] += 1
    groups = {k: c.most_common(1)[0][0] for k, c in group_of.items()}
    order = sorted(index, key=lambda k: (GROUPS.index(groups[k]), sum(index[k]) / len(index[k]), k))
    by_key = {k: Step(k, groups[k]) for k in order}

    funnel = Funnel(0, [by_key[k] for k in order])
    for game_uuid, rows in rows_by_game.items():
        p = games[game_uuid]
        funnel.players += 1
        rows.sort(key=lambda r: int(r.get("step_index") or 0))
        shown = {r["step"] for r in rows}
        for k in shown:
            by_key[k].reached += 1
        won = rp.fights_won(firsts[p])
        finished = LAST_LINE in shown or won > 1
        end = after(by_player[p], until, finished)
        over = FINISHED if finished else LOST if not won and game_uuid in lost else None
        if over:
            funnel.over.setdefault(over, dict.fromkeys(ENDS, 0))[end] += 1
            continue
        open_rows = [r for r in rows if r.get("closed") is False]
        by_key[(open_rows or rows)[-1]["step"]].left[end] += 1
    return funnel
