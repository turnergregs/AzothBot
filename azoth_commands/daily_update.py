import asyncio
import io
import json
import math
import os
import re
import tempfile
import traceback
import nextcord
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from nextcord import Interaction, SlashOption
from nextcord.ext import tasks
from azoth_commands.helpers import safe_interaction, AUTHORIZED_USER_IDS
from azoth_logic import rite_schema
from azoth_logic import run_paths
from azoth_logic import stats_cards
from constants import DEV_GUILD_ID
from supabase_client import SUPABASE_ROLE
from supabase_helpers import SupabaseError, fetch_all
from azoth_commands.stats import new_player_paths, new_player_tutorial_steps

# State file stores per-channel config:
# {
#   "channels": {
#     "<channel_id>": {
#       "send_hour_utc": 18,
#       "send_minute_utc": 0,
#       "last_sent_date": "2026-03-19",       # CST day the last report was SENT;
#                                             # it covered the day before
#       "failure_notice_for": "2026-03-17"    # report date whose failure was posted
#     }
#   }
# }
STATE_FILE = os.path.join(os.path.dirname(__file__), "..", "daily_update_state.json")

# Default send time: 12:00 PM CST = 18:00 UTC
DEFAULT_SEND_HOUR = 12
DEFAULT_UTC_OFFSET = -6


def _load_state() -> dict:
    try:
        with open(STATE_FILE, "r") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    data.setdefault("channels", {})
    return data


def _save_state(state: dict):
    _atomic_write_json(STATE_FILE, state)


def _atomic_write_json(path: str, data: dict):
    # Atomic write: dump to a temp file in the same dir, then os.replace() (atomic
    # on the same filesystem). Prevents a crash mid-write from truncating/corrupting
    # the state file, which _load_state would otherwise silently reset to empty.
    # Shared with daily_reports.py, whose state file has the same failure mode.
    dir_ = os.path.dirname(path) or "."
    prefix = "." + os.path.splitext(os.path.basename(path))[0] + "."
    fd, tmp_path = tempfile.mkstemp(dir=dir_, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# The report's day is a Central Time day, daylight saving included (2026-11-12:
# a fixed UTC-6 until then, so from March to November each "day" ran 1am to
# 1am). A host without the time zone database falls back to the fixed offset
# rather than failing to start; `tzdata` in requirements.txt supplies it.
try:
    from zoneinfo import ZoneInfo
    CENTRAL = ZoneInfo("America/Chicago")
except Exception as e:  # ZoneInfoNotFoundError, or no zoneinfo at all
    print(f"Daily update: no America/Chicago time zone ({e}); using UTC-6 all year")
    CENTRAL = timezone(timedelta(hours=-6))
CST = CENTRAL

# How far back a missed report is still sent. A report covers one CST day, and
# every day the bot missed is sent on recovery, oldest first -- but not without
# limit: a channel disabled for a month, or a bot down for one, would otherwise
# post a month of reports in a row. Older days are dropped with a console line.
MAX_BACKFILL_DAYS = 7


def _day_range_utc(day: date):
    """Return (start, end) ISO strings for one Central Time day: midnight to
    midnight, so 23 or 25 hours on the days the clocks change."""
    after = day + timedelta(days=1)
    start = datetime(day.year, day.month, day.day, tzinfo=CENTRAL)
    end = datetime(after.year, after.month, after.day, tzinfo=CENTRAL)
    return start.isoformat(), end.isoformat()


def _today_cst() -> date:
    return datetime.now(timezone.utc).astimezone(CENTRAL).date()


def _today_cst_str():
    return _today_cst().isoformat()


def _reports_due(config: dict, today: date, past_send_time: bool) -> list[date]:
    """The report dates this channel is owed, oldest first.

    `last_sent_date` is the CST day a report was SENT, covering the day before
    it, so the last report date covered is `last_sent_date - 1`. Today's report
    (covering yesterday) is due once the send time has passed; before that the
    newest one due is yesterday's.

    Every date between the last one covered and the newest due is owed, so a
    bot that was down, or a report that would not build, catches up on ALL the
    days it missed rather than only the most recent. Capped at
    MAX_BACKFILL_DAYS.

    A channel with no `last_sent_date` (just registered) is owed only today's
    report, and only once the send time has passed: registering is not a
    request for history.
    """
    newest = today - timedelta(days=1 if past_send_time else 2)
    try:
        last_covered = date.fromisoformat(config["last_sent_date"]) - timedelta(days=1)
    except (KeyError, TypeError, ValueError):
        return [newest] if past_send_time else []

    first = last_covered + timedelta(days=1)
    oldest_kept = newest - timedelta(days=MAX_BACKFILL_DAYS - 1)
    if first < oldest_kept:
        print(f"Daily update: {(oldest_kept - first).days} report(s) from {first} on are "
              f"older than {MAX_BACKFILL_DAYS} days and will not be sent")
        first = oldest_kept
    return [first + timedelta(days=i) for i in range((newest - first).days + 1)]


def _is_past_send_time_utc(hour_utc: int, minute_utc: int) -> bool:
    """Check if current UTC time is past the given hour:minute."""
    now = datetime.now(timezone.utc).time()
    return now >= time(hour=hour_utc, minute=minute_utc)


def _parse_send_time(send_time: str, utc_offset: int) -> tuple[int, int]:
    """Parse a 'HH:MM' local time + UTC offset into (hour_utc, minute_utc)."""
    parts = send_time.strip().split(":")
    local_hour = int(parts[0])
    local_minute = int(parts[1]) if len(parts) > 1 else 0

    if not (0 <= local_hour <= 23 and 0 <= local_minute <= 59):
        raise ValueError("Time must be HH:MM with hour 0-23 and minute 0-59.")

    utc_hour = (local_hour - utc_offset) % 24
    return utc_hour, local_minute


def _format_utc_to_local(hour_utc: int, minute_utc: int, utc_offset: int) -> str:
    """Format a UTC hour:minute back to local time string for display."""
    local_hour = (hour_utc + utc_offset) % 24
    return f"{local_hour:02d}:{minute_utc:02d}"


# ---------------------------------------------------------------------------
# Supabase data fetching
# ---------------------------------------------------------------------------

# A combo of a trillion or more, as the game writes it since 2026-12-27:
# "1.234567e26000". The exponent is held to five digits, as combo_numeric() holds
# it: the column is written by players' machines, and a longer one would take all
# the memory there is to write out.
_E_NOTATION = re.compile(r"\d+(\.\d+)?e\+?\d{1,5}")


def _to_number(value, default=0):
    """Coerce a possibly-stringified numeric DB value to int/float.

    PostgREST returns large numeric columns (e.g.
    `highest_combo`, and sometimes `elapsed_sec` / `turns_played`) as strings,
    which breaks arithmetic like sum()/+/max(). Falls back to `default` for
    non-numeric values (e.g. a serialized BigNum object) so stats never crash.

    E notation becomes a whole number, because float() makes it infinity past
    about 1e308.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and _E_NOTATION.fullmatch(value):
        return int(Decimal(value))
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        return number if math.isfinite(number) else default


# Every read here goes through fetch_all, which pages (2026-11-12). Until then
# each was one PostgREST request, which stops at 1,000 rows without saying so:
# a busy day's `games`, or the turns of a chunk of 50 games, came back cut
# short and the report counted what it got.
IN_BATCH = 50


def _read_in(table: str, columns: list, key: str, values, filters: dict | None = None) -> list:
    """Every `table` row whose `key` is one of `values`, asked in batches of
    IN_BATCH (a long `in` list would pass PostgREST's URL limit), each read
    paged. Raises SupabaseError like fetch_all."""
    values = list(values)
    rows = []
    for i in range(0, len(values), IN_BATCH):
        rows += fetch_all(table, columns, {**(filters or {}), key: values[i:i + IN_BATCH]})
    return rows


def _fetch_developer_uuids() -> set[str]:
    """Turner's and Caleb's player uuids (`players.developer`): left out of the
    whole report since 2026-11-12. Every editor launch on record is one of
    theirs, so this leaves out editor runs too. Raises SupabaseError."""
    return {r["uuid"] for r in fetch_all("players", ["uuid"], {"developer": True})}


def _content_item_types() -> set[str]:
    """The `draft_items.item_type` values that name a row in a `<type>s` table.

    Not every draft item is content. A booster pack (2026-09-29) is
    `item_type 'pack'` with `item_id` NULL, and a shop level-up (2026-09-30) is
    `'shopreward'`, also with no id. Building a table name from those asked
    PostgREST for `public.packs`, which raised on every cycle: the report was
    lost on every day anyone was offered a pack (2026-09-29 and -30).
    """
    return {"card", "aspect", "ritual"} | set(rite_schema.CONTENT_TYPES)


# The shop's Upgrade pack (game 2026-09-30): logged as a draft item with
# `pack_type 'upgrade'` when bought, its rewards as `shopreward` items in a
# draft of their own, each named by `reward_name`.
UPGRADE_PACK = "upgrade"
SHOP_REWARD = "shopreward"


def _shop_upgrade_stats(items: list[dict]) -> dict:
    """How many Upgrade packs were bought, and each shop level-up's pick rate:
    taken over offered, as the level-up picks are read, since the common ones
    are simply offered more."""
    bought = sum(1 for i in items if i["item_type"] == "pack" and i.get("pack_type") == UPGRADE_PACK)
    offered, taken = {}, {}
    for item in items:
        name = item.get("reward_name")
        if item["item_type"] != SHOP_REWARD or not name:
            continue
        offered[name] = offered.get(name, 0) + 1
        if item.get("picked"):
            taken[name] = taken.get(name, 0) + 1
    rates = {name: {"taken": taken.get(name, 0), "offered": n, "rate": taken.get(name, 0) / n}
             for name, n in offered.items()}
    return {"bought": bought,
            "rewards": sorted(rates.items(), key=lambda kv: (-kv[1]["rate"], -kv[1]["offered"], kv[0]))}


def _item_name(item: dict, name_map: dict) -> str | None:
    """A draft item's display name, or None for a kind the report does not rank.

    A pack is named by its kind, as printed on it (the type tag says it is a
    pack). A shop level-up is a reward, not a draft pick, and is left out, and
    so is the Upgrade pack that holds it: it is logged as a pack only when
    bought, so it read as picked every time, and it has its own section
    (_shop_upgrade_stats).
    """
    kind = item["item_type"]
    if kind == "pack":
        if item.get("pack_type") == UPGRADE_PACK:
            return None
        return stats_cards.PACK_LABELS.get(item.get("pack_type"), item.get("pack_type") or "Unknown")
    if kind not in _content_item_types() or item.get("item_id") is None:
        return None
    return name_map.get((kind, item["item_id"]), f"{kind}#{item['item_id']}")


def _resolve_item_names(items: list[dict]) -> dict[tuple[str, int], str]:
    """Given draft_items rows, resolve (item_type, item_id) -> display name.

    Content types only (see _content_item_types); anything else is never looked
    up, so a new kind of draft item cannot take the report down again.
    """
    content = _content_item_types()
    grouped = {}
    for item in items:
        if item["item_type"] in content and item.get("item_id") is not None:
            grouped.setdefault(item["item_type"], set()).add(item["item_id"])

    name_map = {}
    for item_type, ids in grouped.items():
        table = f"{item_type}s"
        name_col = "challenge_name" if item_type == "ritual" else "name"
        for r in _read_in(table, ["id", name_col], "id", sorted(ids)):
            name_map[(item_type, r["id"])] = r.get(name_col, f"Unknown {item_type}")

    return name_map


# How many entries each draft ranking shows. Three, not five: over a day of a
# handful of runs most entries sit at 100% or 0% and a longer list is mostly
# ties padded out to length.
RANK_LIMIT = 3

# An item needs this many OFFERS before it can be called least-picked. A single
# 0/2 is indistinguishable from noise; the most-picked side inherits the >= 2
# floor applied when `pick_rates` is built.
LEAST_PICKED_MIN_OFFERS = 3


def _rank_most(rates: dict, limit: int = RANK_LIMIT) -> list:
    """Highest pick rate first, ties broken by the larger sample."""
    ranked = sorted(rates.items(), key=lambda kv: (-kv[1]["rate"], -kv[1]["offered"]))
    return [(name, s) for (_type, name), s in ranked][:limit]


def _rank_least(rates: dict, limit: int = RANK_LIMIT) -> list:
    """Lowest pick rate first, ties broken by the larger sample."""
    ranked = sorted(
        [(k, v) for k, v in rates.items() if v["offered"] >= LEAST_PICKED_MIN_OFFERS],
        key=lambda kv: (kv[1]["rate"], -kv[1]["offered"]),
    )
    return [(name, s) for (_type, name), s in ranked][:limit]


def _fetch_draft_stats(game_uuids: list[str], game_by_uuid: dict) -> dict:
    """Compute draft pick analytics for a set of games."""
    if not game_uuids:
        return {}

    all_drafts = _read_in("drafts", ["uuid", "game_uuid"], "game_uuid", game_uuids)

    if not all_drafts:
        return {}

    draft_uuids = [d["uuid"] for d in all_drafts]
    draft_to_game = {d["uuid"]: d["game_uuid"] for d in all_drafts}

    all_items = _read_in("draft_items", ["id", "draft_uuid", "item_type", "item_id", "picked",
                                         "pack_type", "reward_name"], "draft_uuid", draft_uuids)

    if not all_items:
        return {}

    # Resolve names
    name_map = _resolve_item_names(all_items)

    # Pick rate: how often each item was picked when offered.
    #
    # Keyed by (item_type, name), never by name alone: names collide across
    # content types (the same reason `deck_contents` refs are encoded), and a
    # collision here would silently pool a card's offers with a Rite's.
    offer_count = {}   # (item_type, name) -> times offered
    pick_count = {}    # (item_type, name) -> times picked
    for item in all_items:
        name = _item_name(item, name_map)
        if name is None:
            continue
        key = (item["item_type"], name)
        offer_count[key] = offer_count.get(key, 0) + 1
        if item.get("picked"):
            pick_count[key] = pick_count.get(key, 0) + 1

    pick_rates = {}
    for key, offered in offer_count.items():
        picked = pick_count.get(key, 0)
        if offered >= 2:  # only include items offered at least twice for meaningful rates
            pick_rates[key] = {"picked": picked, "offered": offered, "rate": picked / offered}

    # Two rankings: cards and aspects together, and Rites on their own.
    #
    # Rites are kept out of the main list. A Rite is a template, not a pool
    # member: `_shuffle_in_injected_pools` draws them WITH REPLACEMENT into
    # extra slots, so one can be offered twice in a run or not at all. The RATE
    # is still comparable to a card's -- the offer denominator divides the
    # injection budget out -- but raw counts are not, so never rank either list
    # by volume (CLAUDE.md).
    #
    # Rites are matched against BOTH spellings (`rite`/`event`): the rename
    # migration backfills `draft_items.item_type`, but this bot has to work on
    # either side of it (azoth_logic/rite_schema.py).
    cards = {k: v for k, v in pick_rates.items() if k[0] in ("card", "aspect")}
    rites = {k: v for k, v in pick_rates.items() if k[0] in rite_schema.CONTENT_TYPES}
    # Every item with a rate, all types together, for the image report
    # (2026-09-29), which ranks cards, aspects and rites on one list: a RATE is
    # comparable across them (above). `rite` whichever spelling the row used.
    item_rates = [{"item_type": "rite" if kind in rite_schema.CONTENT_TYPES else kind,
                   "item_name": name, "picked": v["picked"], "offered": v["offered"]}
                  for (kind, name), v in pick_rates.items()]

    # Performance correlation: for each picked item, the typical combo of the
    # games it appeared in.
    #
    # This was `level_reached + highest_combo`, which added a linear quantity to
    # an exponential one -- combo grows exponentially, so it
    # swamped the level term completely and the "score" was combo with noise.
    # (Same class of error as the avg_combo the analytics views used to report;
    # see docs/ANALYTICS.md.)
    #
    # Now log10(combo), averaged in log space, i.e. a geometric mean. Read it as
    # an order of magnitude. Level is dropped rather than rescaled: the two
    # aren't commensurable and combining them needed a justification nobody had.
    #
    # This remains a CORRELATION, not an effect. An item's combo is mostly the
    # run it landed in, and good players draft differently -- it says "appeared
    # in high-combo games", never "causes high combos".
    item_game_scores = {}  # name -> list of log10(combo)
    for item in all_items:
        if not item.get("picked"):
            continue
        name = name_map.get((item["item_type"], item.get("item_id")))
        if not name:
            continue
        game_uuid = draft_to_game.get(item["draft_uuid"])
        if not game_uuid:
            continue
        game = game_by_uuid.get(game_uuid)
        if not game:
            continue
        combo = _to_number(game.get("highest_combo"))
        if combo <= 0:
            continue
        item_game_scores.setdefault(name, []).append(math.log10(combo))

    # Items that appear in at least 2 games for meaningful averages
    performance = {}
    for name, scores in item_game_scores.items():
        if len(scores) >= 2:
            performance[name] = {"avg_combo_log10": sum(scores) / len(scores), "games": len(scores)}

    top_performers = sorted(performance.items(), key=lambda x: -x[1]["avg_combo_log10"])[:5]

    return {
        "total_drafts": len(all_drafts),
        "total_picks": sum(pick_count.values()),
        "item_rates": item_rates,
        "most_picked_cards": _rank_most(cards),
        "least_picked_cards": _rank_least(cards),
        "most_picked_rites": _rank_most(rites, limit=1),
        "least_picked_rites": _rank_least(rites, limit=1),
        "top_performers": top_performers,
        "shop_upgrades": _shop_upgrade_stats(all_items),
    }


def _fetch_tutorial_deck_ids() -> set[int]:
    """Deck ids whose `usage_type` is 'tutorial'.

    Only the fallback for rows from before `games.format` existed; see
    _partition_games. An empty set means "classify nothing by deck", and that is the
    deliberate failure mode: an unreadable or empty `decks` read leaves every
    game in the regular population, which OVER-reports real activity rather than
    hiding it. Same reasoning as the live-content filter in `content_index` --
    an empty live set filters nothing rather than hiding everything.
    """
    try:
        rows = fetch_all("decks", ["id", "usage_type"], {"usage_type": "tutorial"})
    except Exception:
        return set()
    return {r["id"] for r in rows if r.get("id") is not None}


def is_lesson(g: dict) -> bool:
    """A lesson or practice run (game 2026-11-06 to 0.16.1): `format`
    `lesson_2` .. `lesson_5` or `practice`. Only a repost of an old day has any."""
    fmt = str(g.get("format") or "")
    return fmt.startswith("lesson_") or fmt == "practice"


def _fetch_steps(game_uuids: list[str]) -> list[dict]:
    """The day's runs' tutorial_steps rows, which say which runs were the
    tutorial's (run_paths.tutorial_games). Unreadable, it is no rows and a
    console line: only `format` then splits tutorials out, which over-reports
    regular play rather than losing the report."""
    try:
        return _read_in("tutorial_steps", ["game_uuid", "step_index", "tutorial", "step"],
                        "game_uuid", game_uuids)
    except SupabaseError as e:
        print(f"Daily update: tutorial prompts unreadable, tutorials told by format only: {e}")
        return []


def _partition_games(games: list[dict], tutorial_deck_ids: set[int],
                     tutorial_uuids: set[str] = frozenset()) -> tuple[list, list, list]:
    """Split a day's `games` rows into (regular, tutorial, opening_turn_restarts).

    **Opening-turn restarts** -- `result = 'restart'` with `turns_played <= 1`.
    `GlobalVars.turn_count` is incremented at the START of a turn
    (`main.gd::handle_turn_start`) and `SaveManager.clear_save` reports the value
    from the save, so 1 means the run was abandoned DURING turn 1; 2 already
    means one completed turn. Getting that boundary backwards is easy and
    silently drops real runs, so it is asserted in the tests.

    `turns_played` is required to be present: NULL is "unknown", not "turn 1",
    and a row that cannot say how far it got is kept rather than assumed short.

    **Tutorial games** -- a run in `tutorial_uuids` (it showed the tutorial's
    prompts), or `format = 'tutorial'`, or a run on a deck whose `usage_type` is
    'tutorial', or a lesson (is_lesson). The prompts are the real signal since
    game 0.17.0 (2026-12-17): the first run turns from `tutorial` to
    `boss_rush` as its first fight is won, so by `format` alone every tutorial
    that went well counted as a regular run (2026-12-26). `format` still says it
    for a run whose prompts never reached the database, and the deck for days
    before 2026-09-11, when `format` reads 'standard' on every row.

    They are their own population because the first run plays with most of the
    game held back: its fights, picks and length are not comparable to a
    regular run's. Reported on their own lines rather than dropped, because a
    player working through the tutorial is still activity.

    Order matters: the opening-turn drop is applied FIRST, so a tutorial run
    abandoned on turn 1 is excluded outright rather than inflating the tutorial
    line.
    """
    regular, tutorial, dropped = [], [], []
    for g in games:
        turns = g.get("turns_played")
        if g.get("result") == "restart" and turns is not None and _to_number(turns, 99) <= 1:
            dropped.append(g)
        elif (g.get("uuid") in tutorial_uuids or g.get("format") == "tutorial"
              or g.get("starter_deck") in tutorial_deck_ids or is_lesson(g)):
            tutorial.append(g)
        else:
            regular.append(g)
    return regular, tutorial, dropped


def _versions(games: list[dict]) -> dict[str, int]:
    """`{version: runs}` over `games`, the builds the report counted."""
    out: dict = {}
    for g in games:
        v = str(g.get("version") or "unknown")
        out[v] = out.get(v, 0) + 1
    return out


def _fetch_turn_grain_stats(solo_game_uuids: list[str]) -> dict:
    """Turn-grain aggregates for a set of games: boss outcomes, links per turn,
    and level-up reward pick rates.

    Returns a dict with an "error" key set when the data could not be read, so
    callers can say "unavailable" instead of printing a zero. That distinction
    matters here: `turns` is INSERT-only for anon, so PostgREST answers a blocked
    read with HTTP 200 and an empty array -- identical in shape to "nothing
    happened yesterday". Reporting 0 for an unreadable table is the exact bug
    that made the frozen `boss_fights` look fine for weeks.

    Correctness notes, all from docs/DB_SCHEMA.md:

    * Regular and boss turns are counted SEPARATELY. A boss fight IS one turn and
      runs until someone dies, so it holds many times the nodes of a regular turn
      -- pooling them makes both averages meaningless (caveat 8).
    * Turns with ZERO nodes are in the denominator. That is the whole reason the
      `turns` table exists; counting only turns that produced nodes reintroduces
      the bias it was built to remove.
    * A node is a link OR a skip, so "links played" and "nodes consumed" differ.
      Only `kind = 'link'` counts here.
    * Callers pass SOLO uuids only. Co-op records one row per participant, which
      would multiply every turn-grain row (caveat 9).
    * `result` is deliberately NOT filtered. An abandoned or restarted run's
      completed turns are perfectly good data; only its outcome is unknown.
    """
    if SUPABASE_ROLE != "service_role":
        return {"error": f"needs the service-role key (loaded key is `{SUPABASE_ROLE}`)"}
    if not solo_game_uuids:
        return {}

    try:
        turns = _read_in("turns", ["uuid", "game_uuid", "boss_id", "boss_result", "elapsed_sec",
                                   "rush_fight", "rush_kind", "rating_grade"],
                         "game_uuid", solo_game_uuids)
        turn_uuids = [t["uuid"] for t in turns if t.get("uuid")]
        # `node_index` too: rows equal on every column read are one row to
        # fetch_all's paging tiebreak, and two links of one turn would be.
        nodes = _read_in("turn_nodes", ["turn_uuid", "node_index", "kind"], "turn_uuid", turn_uuids)

        # Boss names for the per-boss record. One small read; a failure here is
        # a failure of the whole turn-grain block, reported as "unavailable".
        boss_ids = sorted({t["boss_id"] for t in turns if t.get("boss_id") is not None})
        boss_names = {}
        if boss_ids:
            boss_names = {b["id"]: b["name"] for b in _read_in("bosses", ["id", "name"], "id", boss_ids)}

        levelups = _read_in("levelups", ["turn_uuid", "node_index", "options", "chosen"],
                            "turn_uuid", turn_uuids)
    except Exception as e:
        return {"error": str(e)}

    # Seed every turn at zero so no-node turns stay in the denominator.
    links_by_turn = {t["uuid"]: 0 for t in turns if t.get("uuid")}
    for n in nodes:
        if n.get("kind") == "link" and n["turn_uuid"] in links_by_turn:
            links_by_turn[n["turn_uuid"]] += 1

    regular = [links_by_turn[t["uuid"]] for t in turns
               if t.get("uuid") and t.get("boss_id") is None]
    boss = [links_by_turn[t["uuid"]] for t in turns
            if t.get("uuid") and t.get("boss_id") is not None]

    boss_rows = [t for t in turns if t.get("boss_id") is not None]
    # [player wins, finished fights], per kind of fight and, for normal fights,
    # per boss: an elite is the same boss made harder. Unfinished fights (no
    # result) are left out, as /stats bosses does. A boss turn with no kind is
    # from before 2026-12-11, and a normal one.
    boss_record, fight_kinds, grades = {}, {}, {}
    # Per run: the furthest fight it reached, and the time its turns took. A
    # fight's number is `rush_fight`; before it was recorded, the count.
    run_fights, run_seconds, met = {}, {}, {}
    for t in turns:
        run_seconds[t["game_uuid"]] = run_seconds.get(t["game_uuid"], 0) + _to_number(t.get("elapsed_sec"))
    for t in boss_rows:
        game = t["game_uuid"]
        met[game] = met.get(game, 0) + 1
        run_fights[game] = max(run_fights.get(game, 0), met[game], int(t.get("rush_fight") or 0))
        if t.get("rating_grade"):
            grades[t["rating_grade"]] = grades.get(t["rating_grade"], 0) + 1
        if t.get("boss_result") not in ("win", "loss"):
            continue
        kind = t.get("rush_kind") or "combat"
        records = [fight_kinds.setdefault(kind, [0, 0])]
        if kind == "combat":
            records.append(boss_record.setdefault(
                boss_names.get(t["boss_id"], f"boss #{t['boss_id']}"), [0, 0]))
        for rec in records:
            rec[0] += 1 if t["boss_result"] == "win" else 0
            rec[1] += 1

    # Level-up rewards. `options` is the denominator -- raw pick counts are
    # uninterpretable without it, because common rewards are simply offered more.
    offered, taken = {}, {}
    for lu in levelups:
        for reward in (lu.get("options") or []):
            offered[reward] = offered.get(reward, 0) + 1
        for reward in (lu.get("chosen") or []):
            taken[reward] = taken.get(reward, 0) + 1

    reward_rates = {
        name: {"taken": taken.get(name, 0), "offered": count,
               "rate": taken.get(name, 0) / count}
        for name, count in offered.items() if count > 0
    }
    top_rewards = sorted(
        reward_rates.items(), key=lambda kv: (-kv[1]["rate"], -kv[1]["offered"])
    )[:5]

    return {
        "boss_turns": len(boss_rows),
        "boss_record": boss_record,
        "fight_kinds": fight_kinds,
        "grades": grades,
        "run_fights": run_fights,
        "run_seconds": run_seconds,
        "winning_runs": sorted({t["game_uuid"] for t in boss_rows if t.get("boss_result") == "win"}),
        "boss_wins": sum(1 for t in boss_rows if t.get("boss_result") == "win"),
        "boss_losses": sum(1 for t in boss_rows if t.get("boss_result") == "loss"),
        "regular_turns": len(regular),
        "avg_links_regular": (sum(regular) / len(regular)) if regular else 0,
        # The spread behind that average, for the chart: {links: turns}.
        "links_distribution": {n: regular.count(n) for n in set(regular)},
        "boss_turn_count": len(boss),
        "avg_links_boss": (sum(boss) / len(boss)) if boss else 0,
        "levelup_packs": len(levelups),
        "top_rewards": top_rewards,
    }


def _count_runs(games: list[dict]) -> tuple[int, int, int, int]:
    """`(solo runs, co-op runs, PvP matches, legacy runs)` in a day's regular rows.

    Co-op and PvP count SESSIONS, not rows: every participant writes their own
    `games` row, and rows sharing a shared_run_id are one. A row with no id
    (older builds) counts as its own rather than vanishing. Legacy is the
    `format` axis, orthogonal to the rest (docs/DB_SCHEMA.md § Format), so a
    legacy co-op session counts once, like any other co-op run.
    """
    def run_key(g):
        if g.get("game_type") != "solo":
            return g.get("shared_run_id") or f"row:{g.get('uuid')}"
        return f"row:{g.get('uuid')}"

    solo = sum(1 for g in games if g.get("game_type") == "solo")
    coop = len({run_key(g) for g in games if g.get("game_type") == "coop"})
    pvp = len({run_key(g) for g in games if g.get("game_type") == PVP})
    legacy = len({run_key(g) for g in games if g.get("format") == "legacy"})
    return solo, coop, pvp, legacy


# A win (game 2026-11-12): the act 4 boss put down. An act 4 clear with no boss
# key ends the run in act 4 as `no_boss_key`, and one with a key goes on to act
# 5, so a run beat it when it ended in one of these or reached act 5.
# A boss rush won (game 2026-12-04, the only mode since) ends as
# `boss_rush_complete`, whatever act its last fight was in.
WIN_RESULTS = ("victory", "no_boss_key", "boss_rush_complete")
WIN_ACT = stats_cards.WIN_ACT
# A PvP match (game 2026-12-03, docs/PVP_PLAN.md § Records) is a boss rush
# whose `result` is the match's outcome: `victory` won it, `death` lost it and
# `draw` drew it. None of them is an act 4 clear, so PvP rows are never wins
# here, and their results are kept apart in `game_results` (PVP_RESULT_PREFIX).
PVP = "pvp"
PVP_RESULT_PREFIX = "pvp "


def _run_won(g: dict) -> bool:
    """Whether a run put the act 4 boss down, however it then ended. A PvP row
    never did: its `result` is the match's."""
    return g.get("game_type") != PVP and (
        g.get("result") in WIN_RESULTS or _to_number(g.get("act_reached")) > WIN_ACT)


def _fights_reached(games: list[dict], run_fights: dict) -> dict:
    """{furthest fight, or "won": runs} over solo runs. Every run is in it: one
    left unfinished by the fights it played, one given up on the map before its
    first fight under fight 1. A run that got to act 5 and lost there is under
    the fight it lost."""
    out: dict = {}
    for g in games:
        fight = max(run_fights.get(g.get("uuid"), 0), 1)
        lost_past_final = fight > run_paths.FINAL_FIGHT and g.get("result") not in WIN_RESULTS
        key = "won" if _run_won(g) and not lost_past_final else fight
        out[key] = out.get(key, 0) + 1
    return out


def _fetch_daily_stats(day: date):
    """Query supabase for one CST day's game activity stats.

    Bucketed on `games.started_at` -- runs STARTED in the CST day. See the
    comment on the query itself for why not `finished_at`.
    """
    start, end = _day_range_utc(day)

    # Runs STARTED that day, bucketed on `started_at`.
    #
    # This used to filter on `finished_at`, which was never a finish time. The
    # game wrote nothing to that column until 2026-09-08 and it carries
    # `default now()`, so it held the moment `open_run()` inserted the stub row
    # -- a median of 8 seconds into turn 1. It equalled `created_at` to the
    # microsecond on all 124 rows measured, which is to say the report was
    # already bucketing by run start; it just did not know that.
    #
    # `started_at` is the true run start, is what the section header claims to
    # count, and is the only choice that works on BOTH sides of
    # `db/migrations/2026-09-08_games_finished_at.sql`: once that drops the
    # default, an abandoned run has `finished_at` NULL and a finished_at window
    # would silently drop the abandoned-run population that `open_run` exists to
    # make visible. It is NULL on no row since id 6000.
    games = fetch_all("games", ["id", "uuid", "player_uuid", "level_reached", "highest_combo",
                                "turns_played", "elapsed_sec", "result", "act_reached", "game_type",
                                "version", "starter_deck", "shared_run_id", "format"],
                      {"started_at": ("between", (start, end))})

    # Players created that day (new players).
    new_players = fetch_all("players", ["uuid"], {"created_at": ("between", (start, end))})

    # Turner's and Caleb's own play is left out of everything below
    # (2026-11-12): over the 30 days before, 240 of 868 runs were theirs, most
    # of it testing, which moved every average and win rate the report shows.
    developers = _fetch_developer_uuids()
    games = [g for g in games if g.get("player_uuid") not in developers]
    new_players = [p for p in new_players if p.get("uuid") not in developers]

    # Split off the two populations that are not a person playing a run: runs
    # abandoned during turn 1, which are dropped outright, and tutorial-deck runs,
    # which are reported on their own line. See _partition_games for why each.
    #
    # EVERYTHING below derives from `regular`. That is the point of doing this
    # here rather than at each call site -- the turn-grain and draft fetches used
    # to be handed the raw day, and a scripted tutorial turn is no more
    # comparable to a drafted one than a boss turn is to a regular one.
    steps = _fetch_steps([g["uuid"] for g in games if g.get("uuid")])
    regular, tutorial_games, dropped_games = _partition_games(
        games, _fetch_tutorial_deck_ids(), run_paths.tutorial_games(steps))

    # Turn-grain data: boss outcomes, links per turn, level-up rewards.
    #
    # `boss_fights` was FROZEN 2026-08-25, so the old boss section here reported
    # zero every single day. Boss data now comes from `turns` -- a boss fight IS
    # one turn, flagged by turns.boss_id with the outcome in turns.boss_result.
    #
    # Solo uuids only: co-op records one row per participant and would multiply
    # every turn-grain row (docs/DB_SCHEMA.md caveat 9).
    solo_uuids = [g["uuid"] for g in regular if g.get("uuid") and g.get("game_type") == "solo"]
    turn_grain = _fetch_turn_grain_stats(solo_uuids)

    # The tutorial runs' own fights, read the same way and kept out of
    # `turn_grain`: they would move every win rate.
    tutorial_uuids = [g["uuid"] for g in tutorial_games
                      if g.get("uuid") and g.get("game_type") == "solo"]
    tutorial_grain = _fetch_turn_grain_stats(tutorial_uuids)

    # Draft data for yesterday's games
    game_uuids = [g["uuid"] for g in regular if g.get("uuid")]
    game_by_uuid = {g["uuid"]: g for g in regular if g.get("uuid")}
    draft_stats = _fetch_draft_stats(game_uuids, game_by_uuid)

    total_games = len(regular)
    # Unique players spans regular AND tutorial rows: someone who only played the
    # tutorial yesterday still played. Only the dropped opening-turn restarts are
    # outside every count.
    unique_players = len({g["player_uuid"] for g in regular + tutorial_games})
    new_player_count = len(new_players)

    # Within the regular population, COUNTS stay inclusive -- a restart that got
    # past the opening turn is still someone playing, and this is an activity
    # report. AVERAGES do not: a restart is usually a few seconds and a couple of
    # turns, so pooling them drags every mean toward zero. Same reasoning for
    # co-op, which records one row per participant (docs/DB_SCHEMA.md caveat 9).
    # The embed labels which population each number describes.
    measured = [
        g for g in regular
        if g.get("result") != "restart" and g.get("game_type") == "solo"
    ]
    restarts = sum(1 for g in regular if g.get("result") == "restart")
    coop_rows = sum(1 for g in regular if g.get("game_type") != "solo")
    solo_runs, coop_sessions, pvp_matches, legacy_runs = _count_runs(regular)

    tutorial_restarts = sum(1 for g in tutorial_games if g.get("result") == "restart")
    tutorial_players = len({g["player_uuid"] for g in tutorial_games})

    max_level = max((_to_number(g.get("level_reached")) for g in measured), default=0)
    max_combo = max((_to_number(g.get("highest_combo")) for g in measured), default=0)
    max_act = max((_to_number(g.get("act_reached")) for g in measured), default=0)

    durations = [_to_number(g["elapsed_sec"]) for g in measured if g.get("elapsed_sec")]
    avg_duration = sum(durations) / len(durations) if durations else 0
    # Playtime keeps restarts in -- time spent on a run that was later abandoned
    # was still time spent -- and, since 2026-12-26, tutorial runs: the first
    # run goes on as a full one. `elapsed_sec` is only written as a run ends, so
    # an unfinished run is the sum of its turns.
    turn_seconds = {**(turn_grain.get("run_seconds") or {}), **(tutorial_grain.get("run_seconds") or {})}
    total_playtime = sum(_to_number(g.get("elapsed_sec")) or turn_seconds.get(g.get("uuid"), 0)
                         for g in regular + tutorial_games)
    turns = [_to_number(g["turns_played"]) for g in measured if g.get("turns_played")]
    avg_turns = sum(turns) / len(turns) if turns else 0

    # NULL result on a 0.8.0+ row means the run was abandoned or is still in
    # progress -- it is real data, not a gap. "unknown" implied a defect.
    # A PvP row's result is the match's (victory / death / draw), keyed apart
    # so a match won is never read as a run won.
    results = {}
    for g in regular:
        r = g.get("result") or "abandoned / in progress"
        if g.get("game_type") == PVP:
            r = PVP_RESULT_PREFIX + r
        results[r] = results.get(r, 0) + 1

    # How far solo runs got, in fights: one run is up to eleven of them, and
    # `act_reached` is only written as a run ends, so by acts (until 2026-12-26)
    # every unfinished run was missing. None when the turns could not be read.
    fights_reached = None if turn_grain.get("error") else _fights_reached(
        [g for g in regular if g.get("game_type") == "solo"], turn_grain.get("run_fights") or {})
    # How many tutorial runs got to the first fight, and won it.
    tutorial_won = tutorial_at_fight = None
    if not tutorial_grain.get("error"):
        fight_turns = tutorial_grain.get("run_fights") or {}
        at_fight = {r["game_uuid"] for r in steps
                    if r.get("step") == run_paths.FIGHT_STEP and not run_paths.is_aside(r)} | set(fight_turns)
        tutorial_at_fight = sum(1 for g in tutorial_games if g.get("uuid") in at_fight)
        tutorial_won = len(set(tutorial_grain.get("winning_runs") or ()))

    boss_error = turn_grain.get("error")
    total_boss_fights = turn_grain.get("boss_turns", 0)
    boss_wins = turn_grain.get("boss_wins", 0)
    boss_losses = turn_grain.get("boss_losses", 0)

    return {
        "total_games": total_games,
        "unique_players": unique_players,
        "new_players": new_player_count,
        "max_level": max_level,
        "max_combo": max_combo,
        "max_act": max_act,
        "avg_duration_sec": avg_duration,
        "total_playtime_sec": total_playtime,
        "avg_turns": avg_turns,
        "game_results": results,
        "fights_reached": fights_reached,
        "measured_games": len(measured),
        "restarts": restarts,
        "coop_rows": coop_rows,
        "solo_runs": solo_runs,
        "coop_sessions": coop_sessions,
        "pvp_matches": pvp_matches,
        "legacy_runs": legacy_runs,
        "tutorial_games": len(tutorial_games),
        "tutorial_restarts": tutorial_restarts,
        "tutorial_players": tutorial_players,
        "tutorial_at_fight": tutorial_at_fight,
        "tutorial_won": tutorial_won,
        "tutorial_grain": tutorial_grain,
        "versions": _versions(regular + tutorial_games),
        "dropped_opening_turn": len(dropped_games),
        "boss_error": boss_error,
        "turn_grain": turn_grain,
        "total_boss_fights": total_boss_fights,
        "boss_wins": boss_wins,
        "boss_losses": boss_losses,
        "draft": draft_stats,
        "paths": _fetch_paths(day),
        "tutorial_steps": _fetch_tutorial_steps(day),
        "surveys": _fetch_day_surveys(day),
    }


# The new player paths card (/stats paths) follows the day's image: 2026-10-08,
# Caleb. The players who arrived in the 14 days up to the end of the reported
# day, so a backfilled report shows the paths as they stood that day.
PATHS_DAYS = 14
# Four runs after the first, then Later.
PATHS_RUNS = 4


def _fetch_paths(day: date):
    """`(paths, since, until)` for the daily report, or None when it could not
    be read. An extra beside the day's own figures: a failed read costs this
    image, with a console line, not the whole report."""
    until = datetime.fromisoformat(_day_range_utc(day)[1])
    try:
        paths, since = new_player_paths(until, PATHS_DAYS, PATHS_RUNS)
    except SupabaseError as e:
        print(f"Daily update: player paths skipped for {day}: {e}")
        return None
    return paths, since, until


def _paths_messages(stats: dict) -> list[dict]:
    found = stats.get("paths")
    if not found or not found[0].players:
        return []
    paths, since, until = found
    data = stats_cards.paths_card(paths, since, until, PATHS_RUNS).png()
    return [_image_message(data, "paths.png", 0x9085E9)]


# The tutorial steps card follows the paths (2026-11-03, Turner): the same new
# players, those whose first run was the tutorial, prompt by prompt. Same
# window as the paths, and the same failure rule.
def _fetch_tutorial_steps(day: date):
    """`(funnel, since, until)` for the daily report, or None when it could not
    be read."""
    until = datetime.fromisoformat(_day_range_utc(day)[1])
    try:
        funnel, since = new_player_tutorial_steps(until, PATHS_DAYS)
    except SupabaseError as e:
        print(f"Daily update: tutorial steps skipped for {day}: {e}")
        return None
    return funnel, since, until


def _tutorial_steps_messages(stats: dict) -> list[dict]:
    found = stats.get("tutorial_steps")
    if not found or not found[0].players:
        return []
    funnel, since, until = found
    return [_image_message(stats_cards.tutorial_steps_card(funnel, since, until).png(),
                           "tutorial_steps.png", 0x9085E9)]


# The survey answers card ends the report (2026-11-03, Turner): every survey
# the day's rows hold, by `created_at`, the database's own clock, so a survey a
# player's spool sends a day late is counted on the day it arrived, never
# twice and never lost. /daily_reports still posts the same card on its own
# schedule ("since the last post") until it is switched off in Discord.
SURVEY_COLUMNS = ["id", "player_uuid", "question_id", "moment", "outcome", "answer",
                  "run_number", "has_comment", "created_at"]


def _fetch_day_surveys(day: date):
    """The day's survey_responses rows, or None when they could not be read.
    Developers' are left out, as from the rest of the report, and so are the
    onboarding's choices (stats_cards.is_survey: rows in the table, but not
    surveys)."""
    start, end = _day_range_utc(day)
    try:
        rows = fetch_all("survey_responses", SURVEY_COLUMNS, {"created_at": ("between", (start, end))})
        developers = _fetch_developer_uuids()
    except SupabaseError as e:
        print(f"Daily update: survey answers skipped for {day}: {e}")
        return None
    return [r for r in rows if stats_cards.is_survey(r) and r.get("player_uuid") not in developers]


def _survey_messages(stats: dict, day: date) -> list[dict]:
    rows = stats.get("surveys") or []
    if not any(r.get("outcome") == "answered" for r in rows):
        return []      # shown but skipped by everyone: nothing to read (2026-12-26)
    card = stats_cards.survey_answers_card(stats_cards.survey_tally(rows),
                                           period=f"{day.isoformat()} · Central time",
                                           cohort="players")
    if card is None:
        return []
    return [_image_message(card.png(), "survey_answers.png", 0x9B59B6)]


def _image_message(data: bytes, filename: str, color: int) -> dict:
    embed = nextcord.Embed(color=color)
    embed.set_image(url=f"attachment://{filename}")
    return {"embed": embed, "file": nextcord.File(io.BytesIO(data), filename=filename)}


def _extra_messages(stats: dict, day: date) -> list[dict]:
    """The images after the day's own: paths, tutorial steps, survey answers."""
    return _paths_messages(stats) + _tutorial_steps_messages(stats) + _survey_messages(stats, day)


# ---------------------------------------------------------------------------
# Embed building
# ---------------------------------------------------------------------------

def _format_duration(seconds):
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours = minutes // 60
    mins = minutes % 60
    return f"{hours}h {mins}m"


def _build_update_messages(stats: dict, day: date) -> list[dict]:
    """The daily report as `channel.send(**message)` keyword sets.

    One image since 2026-09-29 (stats_cards.daily_card), with no text under
    it: who it counts is in the image's header. A quiet day stays one line of
    text: there is nothing to draw, and an empty card would be the empty
    legend again. Built -- image rendered included -- BEFORE the day is
    claimed, so a drawing failure never uses up the day's send.
    """
    yesterday = day.isoformat()     # the day reported on; "yesterday" when on schedule
    color = 0x7B2D8E

    # "Nothing happened" has to consider the split-out populations too. A day of
    # pure tutorial play, or of nothing but opening-turn restarts, has
    # total_games == 0 and is NOT a quiet day -- reporting one would hide the
    # very rows this split exists to make visible.
    if stats["total_games"] == 0 and not stats.get("tutorial_games"):
        lines = ["No runs were played that day."]
        if stats.get("dropped_opening_turn"):
            lines.append(
                f"({stats['dropped_opening_turn']} restart"
                f"{'' if stats['dropped_opening_turn'] == 1 else 's'} in the opening "
                f"turn, excluded.)"
            )
        return [{"embed": nextcord.Embed(title=f"Daily Report — {yesterday}",
                                         description="\n".join(lines), color=color)}
                ] + _extra_messages(stats, day)

    data = stats_cards.daily_card(stats, yesterday).png()
    embed = nextcord.Embed(color=color)
    embed.set_image(url="attachment://daily.png")
    return [{"embed": embed, "file": nextcord.File(io.BytesIO(data), filename="daily.png")}
            ] + _extra_messages(stats, day)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

# The loop and the startup catch-up both run as soon as the bot is ready, each
# loading its own copy of the state, and a backlog sends several reports with an
# await between each. Without this, the second pass can load the state while the
# first is mid-backlog and send the same day again. Held across load -> claim ->
# send -> save for the whole sweep. (Until the backlog, the claim relied on
# _fetch_daily_stats being synchronous; that was enough for one report and is
# not for several.) Same lock, same reason, as daily_reports._SEND_LOCK.
_SEND_LOCK = asyncio.Lock()

FAILURE_COLOR = 0xC0392B


async def _claim_and_send(channel, state: dict, channel_id: str, config: dict, day: date) -> None:
    """Send the report for one CST day, claiming it BEFORE sending.

    The claim (`last_sent_date`, the day after `day`: the day it would normally
    have been sent) is persisted before the first channel.send, so a partial or
    failed send can never cause the next cycle to re-send it (the cause of the
    duplicate-message flood). Trade-off: a genuine send failure means that
    report is skipped rather than retried -- a safe failure mode for a
    single-instance bot.

    Raises on a data or build error BEFORE claiming, so that day stays owed
    and is retried next cycle.
    """
    stats = _fetch_daily_stats(day)
    messages = _build_update_messages(stats, day)

    config["last_sent_date"] = (day + timedelta(days=1)).isoformat()
    state["channels"][channel_id] = config
    _save_state(state)

    try:
        for message in messages:
            await channel.send(**message)
        print(f"Daily update sent to channel {channel_id} for {day}")
    except Exception as e:
        print(f"Daily update send FAILED for channel {channel_id} for {day} after "
              f"claiming it; will NOT retry, to avoid duplicate spam: {e}")


async def _post_failure(channel, state: dict, channel_id: str, config: dict,
                        day: date, error: Exception) -> None:
    """Say in the channel that a report would not build, once per report date.

    A report that will not build is retried every 10 minutes and the reason is
    printed to the console -- which nobody watches, so the report for
    2026-09-29 and -30 simply never appeared and nobody knew why. The notice
    is claimed before it is sent, like the report, so it cannot repeat.
    """
    if config.get("failure_notice_for") == day.isoformat():
        return
    config["failure_notice_for"] = day.isoformat()
    state["channels"][channel_id] = config
    _save_state(state)

    reason = f"{type(error).__name__}: {error}".replace("`", "'")[:400]
    embed = nextcord.Embed(
        title=f"Daily Report — {day} failed",
        description=(f"The report would not build:\n```{reason}```\n"
                     f"It is retried every 10 minutes and posts as soon as it builds. "
                     f"Later days wait behind it so they stay in order."),
        color=FAILURE_COLOR)
    try:
        await channel.send(embed=embed)
    except Exception as e:
        print(f"Daily update: could not post the failure notice for {day} to "
              f"channel {channel_id}: {e}")


async def _send_backlog(bot, state: dict, channel_id: str, config: dict,
                        today: date, past_send_time: bool) -> int | None:
    """Send every report this channel is owed, oldest first. Caller holds _SEND_LOCK.

    Returns how many were sent, or None when the channel could not be resolved
    (nothing claimed; retried next cycle).

    A report that fails to BUILD stops the backlog for this cycle: it is posted
    as a failure once, left unclaimed, and retried next cycle with every later
    day queued behind it. Skipping past it would advance `last_sent_date` and
    lose it for good; waiting keeps the reports in order and loses nothing,
    and the failure notice is what makes the wait visible.
    """
    days = _reports_due(config, today, past_send_time)
    if not days:
        return 0

    channel = bot.get_channel(int(channel_id))
    if not channel:
        print(f"Daily update: channel {channel_id} not found; will retry next cycle")
        return None

    sent = 0
    for day in days:
        try:
            await _claim_and_send(channel, state, channel_id, config, day)
        except Exception as e:
            traceback.print_exc()
            print(f"Daily update: the report for {day} would not build for channel "
                  f"{channel_id} ({type(e).__name__}: {e}). It was NOT claimed; the "
                  f"next cycle will retry it.")
            await _post_failure(channel, state, channel_id, config, day, e)
            break
        sent += 1
    return sent


# ---------------------------------------------------------------------------
# The due-channel sweep
# ---------------------------------------------------------------------------

async def _send_due_channels(bot, source: str) -> None:
    """Send every channel the reports it is owed.

    Shared by the 10-minute loop, the startup catch-up pass, and enabling a
    channel.

    ⚠️ NOTHING may propagate out of here, and that is load-bearing.

    nextcord's `tasks.Loop` only tolerates the five connection-ish types in its
    `_valid_exception` tuple; anything else is printed to stderr and
    **re-raised**, which ends the loop for the life of the process. So an
    escaping error did not postpone one report -- it silently stopped every
    future one, because the retry the unclaimed day was waiting for no longer
    existed (2026-09-01).

    Caught per channel as well as per cycle, so one unreachable or misconfigured
    channel cannot take the others down with it.

    `asyncio.CancelledError` derives from BaseException, so shutdown still
    cancels this cleanly.
    """
    try:
        async with _SEND_LOCK:
            state = _load_state()
            channels = state.get("channels") or {}
            today = _today_cst()

            for channel_id, config in list(channels.items()):
                try:
                    # A hand-edited or partially-written state file can hold
                    # something that is not a dict; .get() on it would be an
                    # AttributeError that used to kill the loop.
                    if not isinstance(config, dict):
                        print(f"Daily update [{source}]: channel {channel_id} has a "
                              f"malformed state entry ({type(config).__name__}); skipping")
                        continue
                    if config.get("disabled"):
                        continue

                    past = _is_past_send_time_utc(config.get("send_hour_utc", 18),
                                                  config.get("send_minute_utc", 0))
                    await _send_backlog(bot, state, channel_id, config, today, past)
                except Exception as e:
                    traceback.print_exc()
                    print(f"Daily update [{source}]: channel {channel_id} failed with "
                          f"{type(e).__name__}: {e}. The next cycle will retry it.")
    except Exception as e:
        traceback.print_exc()
        print(f"Daily update [{source}]: cycle aborted with {type(e).__name__}: {e}. "
              f"The schedule is intact; the next cycle will retry.")


def _enable_channel(state: dict, channel_id: str, hour_utc: int, minute_utc: int,
                    today: date) -> dict:
    """Register (or re-enable) a channel. Returns its config.

    Re-enabling keeps `last_sent_date`, so toggling off and on the same day does
    not re-send. But a channel that was off for a while must not be handed the
    backlog of the days it was off for -- those were not missed, they were
    declined -- so its watermark moves up to yesterday at the earliest: it is
    owed today's report and nothing older.
    """
    config = state["channels"].get(channel_id)
    if not isinstance(config, dict):
        config = {}
    if config.pop("disabled", None) and config.get("last_sent_date"):
        floor = (today - timedelta(days=1)).isoformat()
        config["last_sent_date"] = max(config["last_sent_date"], floor)
    config["send_hour_utc"] = hour_utc
    config["send_minute_utc"] = minute_utc
    state["channels"][channel_id] = config
    return config


def _parse_report_date(text: str, today: date) -> date:
    """A past CST day from 'YYYY-MM-DD'. Today has not finished, so it is refused."""
    try:
        day = date.fromisoformat(text.strip())
    except ValueError:
        raise ValueError("Use a date like 2026-09-29.")
    if day >= today:
        raise ValueError(f"Pick a day before today ({today}); a report covers a finished day.")
    return day


# ---------------------------------------------------------------------------
# Commands and background task
# ---------------------------------------------------------------------------

def add_daily_update_commands(cls):

    @nextcord.slash_command(name="daily_update", description="Toggle daily activity reports", guild_ids=[DEV_GUILD_ID])
    @safe_interaction(timeout=30, error_message="Failed to update daily report setting.", require_authorized=True)
    async def daily_update_cmd(
        self,
        interaction: Interaction,
        enabled: bool = SlashOption(description="Enable or disable daily updates", required=True),
        send_time: str = SlashOption(
            description="Time to send the update (HH:MM), default 12:00",
            required=False,
            default="12:00",
        ),
        utc_offset: int = SlashOption(
            description="Your UTC offset (e.g. -6 for CST, +8 for China), default -6",
            required=False,
            default=-6,
            min_value=-12,
            max_value=14,
        ),
    ):
        channel_id = str(interaction.channel_id)

        if enabled:
            try:
                hour_utc, minute_utc = _parse_send_time(send_time, utc_offset)
            except (ValueError, IndexError):
                return "Invalid time format. Use HH:MM (e.g. 12:00, 14:30)."

            async with _SEND_LOCK:
                state = _load_state()
                _enable_channel(state, channel_id, hour_utc, minute_utc, _today_cst())
                _save_state(state)

            # Anything already due goes out through the ordinary sweep, in the
            # background: a backlog of several reports can outlast this
            # command's timeout, and the sweep is what holds the lock and
            # catches every error.
            asyncio.get_running_loop().create_task(_send_due_channels(self.bot, "enable"))

            local_time = _format_utc_to_local(hour_utc, minute_utc, utc_offset)
            return (f"Daily updates **enabled** for this channel. Reports will be sent daily at "
                    f"{local_time} (UTC{utc_offset:+d}); one already due posts in a moment.")
        else:
            # Mark channel as disabled but preserve last_sent_date to prevent
            # re-sending if toggled back on the same day
            async with _SEND_LOCK:
                state = _load_state()
                config = state["channels"].get(channel_id)
                config = config if isinstance(config, dict) else {}
                state["channels"][channel_id] = {
                    "disabled": True,
                    "last_sent_date": config.get("last_sent_date"),
                }
                _save_state(state)
            return "Daily updates **disabled** for this channel."

    @nextcord.slash_command(name="daily_update_repost",
                            description="Post the daily report for one past day here",
                            guild_ids=[DEV_GUILD_ID])
    @safe_interaction(timeout=90, error_message="Failed to build that day's report.", require_authorized=True)
    async def daily_update_repost_cmd(
        self,
        interaction: Interaction,
        day: str = SlashOption(name="date", description="The day to report on (YYYY-MM-DD, CST)",
                               required=True),
    ):
        # For a day the schedule lost: a report that was skipped after a failed
        # send, or days older than the backlog keeps. Touches no state, so it
        # can neither re-send nor block the scheduled report.
        try:
            report_day = _parse_report_date(day, _today_cst())
        except ValueError as e:
            return str(e)
        # Off the event loop, as /stats all does: a dozen blocking HTTP calls,
        # and nothing is claimed, so no lock is needed.
        messages = await asyncio.to_thread(
            lambda: _build_update_messages(_fetch_daily_stats(report_day), report_day))
        for message in messages:
            await interaction.followup.send(**message)
        return None

    # Background task — runs every 10 minutes to check all registered channels.
    #
    # The body is _send_due_channels, which swallows everything: an exception
    # reaching tasks.Loop does not skip one report, it stops the loop for the
    # life of the process. See the warning there.
    @tasks.loop(minutes=10)
    async def daily_update_task(self):
        await _send_due_channels(self.bot, "loop")

    # Startup check for missed updates across all channels
    async def _check_missed_updates(self):
        await self.bot.wait_until_ready()
        await _send_due_channels(self.bot, "startup")

    # Override cog init to start the task
    original_init = cls.__init__

    def new_init(self, bot):
        original_init(self, bot)
        self._daily_update_task = daily_update_task
        self._daily_update_task.start(self)
        bot.loop.create_task(_check_missed_updates(self))

    cls.__init__ = new_init

    cls.daily_update_cmd = daily_update_cmd
    cls.daily_update_repost_cmd = daily_update_repost_cmd
    cls._daily_update_task_func = daily_update_task
    cls._check_missed_updates = _check_missed_updates
