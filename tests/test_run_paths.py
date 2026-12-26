"""New player paths (/stats paths, and the daily report's second image).

The rules behind each node: what the first row says, when a run counts as
Improved, when a path ends, and who counts as a new arrival. Appearance is
judged by eye in Discord; the card is only checked to render.
"""
import io
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import supabase_helpers as h
from azoth_commands import stats
from azoth_logic import run_paths as rp
from azoth_logic import stats_cards
from azoth_logic import stats_charts as sc

NOW = datetime(2026, 10, 8, 20, 0, tzinfo=timezone.utc)


def run(hours_ago, *, fmt="boss_rush", hero=1, won=0, at_fight=None, result="death", version="0.17.0"):
    return {"player_uuid": "p", "started_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
            "starting_hero": hero, "ritual": 0, "format": fmt, "fights_won": won,
            "at_fight": won > 0 if at_fight is None else at_fight,
            "result": result, "version": version}


def tutorial(hours_ago, **kw):
    return run(hours_ago, fmt="tutorial", **kw)


def kinds(runs):
    return [k for _, k in rp.steps(runs, NOW)]


# --- What each step says ----------------------------------------------------

def test_a_won_run_won_every_fight_even_with_a_turn_missing():
    assert rp.fights_won({"fights_won": 9, "result": "boss_rush_complete"}) == rp.FINAL_FIGHT
    assert rp.fights_won({"fights_won": 3, "result": "death"}) == 3
    assert rp.fights_won({"result": None}) == 0


def test_a_tutorial_relabelled_boss_rush_is_still_the_tutorial():
    """REGRESSION (2026-12-26): the game turns the first run from `tutorial` to
    `boss_rush` as its first fight is won, so every player who got through read
    as "No tutorial": 7 of 19 on the 2026-12-25 report, all of whom played it."""
    first = dict(run(100), uuid="g1")
    later = dict(run(50), uuid="g2")
    rows = [{"game_uuid": "g1", "tutorial": "link_basics", "step": "meet_hero"},
            {"game_uuid": "g1", "tutorial": "boss_rush", "step": "shop"},
            {"game_uuid": "g2", "tutorial": "boss_rush", "step": "elites"}]
    turns = [{"game_uuid": "g1", "boss_id": None, "boss_result": None},      # the training drill
             {"game_uuid": "g1", "boss_id": 7, "boss_result": "win"},
             {"game_uuid": "g2", "boss_id": 7, "boss_result": "loss"}]
    rp.mark_runs([first, later], rows, turns)
    assert (rp.is_tutorial(first), rp.is_tutorial(later)) == (True, False)
    assert (first["fights_won"], later["fights_won"]) == (1, 0)
    assert kinds([first, later]) == [rp.WON, rp.SHORT]


def test_the_first_row_is_the_furthest_any_tutorial_got():
    assert kinds([tutorial(100), tutorial(90, at_fight=True)]) == [rp.AT_FIGHT]
    assert kinds([tutorial(100, won=4), tutorial(90)]) == [rp.WON], "a replay is on no later row"
    assert kinds([tutorial(100)]) == [rp.TRAINING]


def test_a_player_who_started_with_a_regular_run_has_no_tutorial():
    assert kinds([run(100, won=1)]) == [rp.NO_TUTORIAL, rp.IMPROVED]


def test_a_run_is_read_against_every_run_before_it():
    """In fights, whatever the hero, the tutorial's run included: until
    2026-12-26 winning one of act 1's three fights counted as beating it."""
    path = kinds([tutorial(100, won=3), run(99, won=3), run(98, won=1, hero=2), run(97, won=5)])
    assert path == [rp.WON, rp.SAME, rp.SHORT, rp.IMPROVED]


def test_a_resultless_run_from_the_last_two_hours_is_left_out():
    """It may still be going, and would read as Lost before it ends."""
    assert kinds([tutorial(100), run(1, result=None)]) == [rp.TRAINING]


def test_an_older_resultless_run_was_abandoned_and_counts():
    """REGRESSION (2026-10-08): the prototype hid every resultless last run by
    a player active in the last 3 days, which hid four post-tutorial runs 23
    to 44 hours old."""
    assert kinds([tutorial(100), run(24, result=None)]) == [rp.TRAINING, rp.SAME]


def test_players_from_before_this_onboarding_are_left_out():
    players = {"old": [run(100, version="0.16.1"), run(9)], "new": [run(100)]}
    assert set(rp.on_this_onboarding(players)) == {"new"}


# --- Where a path ends ------------------------------------------------------

def _graph(players, runs_shown=5):
    return rp.build({f"p{i}": runs for i, runs in enumerate(players)}, NOW, runs_shown)


def _ends(graph):
    return {n.kind: n.players for row in graph.rows for n in row
            if n.kind in (rp.STOPPED, rp.PLAYED_ON)}


def test_a_player_idle_for_three_days_stopped():
    assert _ends(_graph([[tutorial(80)]])) == {rp.STOPPED: 1}


def test_a_player_who_ran_in_the_last_three_days_has_no_end_yet():
    """Their next run, or three idle days, shows up in a later report."""
    graph = _graph([[tutorial(30)]])
    assert _ends(graph) == {} and graph.links == {}


def test_a_path_longer_than_the_rows_shown_played_on():
    long = [tutorial(200)] + [run(199 - i) for i in range(7)]
    graph = _graph([long], runs_shown=3)
    assert len(graph.rows) == rp.FIRST_RUN_ROW + 4 and _ends(graph) == {rp.PLAYED_ON: 1}


def test_every_bar_holds_what_flows_into_it():
    graph = _graph([[tutorial(100), run(99, won=3), run(98)],
                    [tutorial(100, won=3), run(99, won=6)],
                    [tutorial(90)]])
    for row in graph.rows[1:]:
        for n in row:
            assert n.players == sum(c for (a, b), c in graph.links.items() if b is n)
    assert graph.players == 3


def test_only_new_players_who_arrived_in_the_window_count():
    games = [dict(run(50), player_uuid=p) for p in ("new", "earlier", "dev", "vet", "unknown")]
    arrived = rp.new_arrivals(games, earlier={"earlier"},
                              cohorts={"new": "new", "dev": "developer", "vet": "veteran"})
    assert set(arrived) == {"new", "unknown"}, "a player missing from the cohort view is new"


def test_runs_below_the_cutoff_are_left_out():
    arrived = rp.new_arrivals([run(50, version="0.9.9"), run(40, version="0.10.0")], set(), {})
    assert len(arrived["p"]) == 1


def test_a_players_runs_are_put_in_start_order():
    arrived = rp.new_arrivals([run(10, won=6), run(50, won=1)], set(), {})
    assert [g["fights_won"] for g in arrived["p"]] == [1, 6]


@pytest.mark.parametrize("text", ["2026-10-08T12:00:00.12+00:00", "2026-10-08T12:00:00Z",
                                  "2026-10-08T12:00:00.123456+00:00", "2026-10-08T12:00:00"])
def test_postgrest_timestamps_parse(text):
    """PostgREST trims the fraction's trailing zeros, which Python 3.10's
    fromisoformat refuses."""
    assert rp.parse_time(text) == datetime(2026, 10, 8, 12, tzinfo=timezone.utc)


# --- The fetch --------------------------------------------------------------

def test_the_fetch_reads_only_the_window(monkeypatch, fake_supabase):
    """A window on started_at, not all 7,000 solo runs; and a player with an
    earlier run arrived earlier, whatever the window shows of them."""
    since = NOW - timedelta(days=14)
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({
        "games": [dict(run(24 * 20), player_uuid="old", game_type="solo"),
                  dict(run(50), player_uuid="old", game_type="solo"),
                  dict(tutorial(50), player_uuid="fresh", game_type="solo")],
        "player_cohort_view": [{"player_uuid": "old", "cohort": "new"},
                               {"player_uuid": "fresh", "cohort": "new"}],
    })
    monkeypatch.setattr(h, "supabase", fs)
    paths, got_since = stats.new_player_paths(NOW, 14, 5)
    assert got_since == since
    assert ("gte", "started_at", since.isoformat()) in fs.log["games"]["filters"]
    assert paths.players == 1


def test_the_fetch_reads_the_prompts_and_turns_of_the_players_runs(monkeypatch, fake_supabase):
    left = dict(run(50, result=None), uuid="g1", player_uuid="fresh", game_type="solo")
    fs = fake_supabase({
        "games": [left],
        "player_cohort_view": [{"player_uuid": "fresh", "cohort": "new"}],
        "tutorial_steps": [{"game_uuid": "g1", "tutorial": "link_basics", "step": "boss", "step_index": 1}],
        "turns": [{"game_uuid": "g1", "turn_index": 3, "boss_id": 7, "boss_result": "win"}],
    })
    monkeypatch.setattr(h, "supabase", fs)
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    paths, _ = stats.new_player_paths(NOW, 14, 5)
    assert ("in", "game_uuid", ["g1"]) in fs.log["turns"]["filters"]
    assert [n.label for n in paths.rows[0]] == ["Won fight 1"]


# --- The card ---------------------------------------------------------------

def test_the_card_renders():
    graph = _graph([[tutorial(100), run(99, won=3), run(98)],
                    [tutorial(100, won=3)], [run(90, won=6)]])
    png = stats_cards.paths_card(graph, NOW - timedelta(days=14), NOW, 5).png()
    assert Image.open(io.BytesIO(png)).width == sc.WIDTH * sc.SCALE


def test_the_header_names_the_last_day_inside_the_window():
    """The daily report's window ends at the midnight its day ends at: the
    report for Oct 7 must not say Oct 8."""
    until = datetime(2026, 10, 8, tzinfo=timezone.utc)
    card = stats_cards.paths_card(_graph([[tutorial(100)]]), until - timedelta(days=14), until, 5)
    assert "Sep 24 – Oct 7" in card.subtitle


def test_the_legend_lists_only_what_is_drawn():
    """House rule (Turner, 2026-09-28): a legend is not a list of what might be."""
    card = stats_cards.paths_card(_graph([[tutorial(100), run(99, won=3)]]),
                                  NOW - timedelta(days=14), NOW, 5)
    labels = [label for b in card.blocks if isinstance(b, sc.Legend) for label, _ in b.items]
    assert labels == ["Won more fights than before", "Stopped"]


def test_an_image_block_is_drawn_through_draw_on():
    """ImageBlocks composite onto the image; plain draw is refused rather than
    silently drawing nothing."""
    with pytest.raises(TypeError):
        sc.Flow([[sc.FlowNode(1, "#ffffff")]], {}, ["A"]).draw(None, 0)
