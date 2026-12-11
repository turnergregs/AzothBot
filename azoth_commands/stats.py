import asyncio
import io
import os
import re
from datetime import datetime, timedelta, timezone
import json
import nextcord
import aiohttp
import nextcord
from nextcord.ext import commands
from nextcord import SlashOption, Interaction
from azoth_commands.helpers import safe_interaction, record_to_json
from azoth_commands.autocomplete import autocomplete_from_table
from constants import DEV_GUILD_ID
from supabase_helpers import fetch_all, SupabaseError, SupabaseQueryError, SupabaseUnreadableError
from azoth_logic import stats_format as sf
from azoth_logic import stats_cards
from azoth_logic import run_paths
from azoth_logic import tutorial_steps


# Every report /stats all runs, in order, with the options it runs them with.
# `None` is passed explicitly for optional filters: a callback invoked directly
# receives its SlashOption DEFAULT OBJECT for anything left out, not the
# default value. test_command_registration checks that every /stats report is
# listed here, so a new one cannot be missed.
ALL_REPORTS = [
    ("players", "stats_players", {"players": "new"}),
    ("leaderboard", "stats_leaderboard", {"limit": 10, "hero": None, "players": "all",
                                         "mode": "boss_rush"}),
    ("player", "stats_player", {}),     # player filled in at run time
    ("breakdown by:hero", "stats_breakdown", {"by": "hero", "players": "new", "mode": "boss_rush"}),
    ("breakdown by:ritual", "stats_breakdown", {"by": "ritual", "players": "new", "mode": "boss_rush"}),
    ("breakdown by:version", "stats_breakdown", {"by": "version", "players": "new",
                                                "mode": "boss_rush"}),
    ("bosses", "stats_bosses", {"players": "new", "mode": "boss_rush", "fights": "all"}),
    ("links", "stats_links", {"players": "new"}),
    ("surveys", "stats_surveys", {"players": "players"}),
    ("surveys_histograms", "stats_surveys_histograms", {"players": "players"}),
    ("paths", "stats_paths", {"days": 14, "runs": 5}),
    ("sessions", "stats_sessions", {}),
    ("card_conversions", "stats_card_conversions", {}),
    ("item", "stats_item", {"by": "version", "players": "new"}),   # item filled in at run time
    ("scoreboard", "stats_scoreboard", {}),
    ("draft picks", "stats_draft_picks", {"players": "new"}),
    ("draft items", "stats_draft_items", {"players": "new"}),
    ("draft pool", "stats_draft_pool", {}),
]


class _Deferred:
    """`interaction.response` for a report run inside /stats all.

    Every report's safe_interaction defers first, and an interaction can only
    be deferred once -- /stats all already has. The second defer is the only
    call that needs absorbing."""
    async def defer(self, *args, **kwargs):
        pass


class _Followup:
    """`interaction.followup`, noting which reports replied with text.

    A report answers with an embed when it works. Text is an error, a "not
    migrated", or "no data" -- exactly what a preview run is looking for, so
    they are collected for the summary at the end."""
    def __init__(self, followup):
        self._followup = followup
        self.label = None
        self.text_replies = []

    async def send(self, content=None, **kwargs):
        if content and not kwargs.get("embed"):
            self.text_replies.append(self.label)
            content = f"**{self.label}:** {content}"
        return await self._followup.send(content, **kwargs)


class _Preview:
    """An interaction that hands every report the real channel, once deferred."""
    def __init__(self, interaction):
        self._interaction = interaction
        self.response = _Deferred()
        self.followup = _Followup(interaction.followup)

    def __getattr__(self, name):
        return getattr(self._interaction, name)


# /stats item looks up bosses and heroes beside the content index's cards,
# aspects and rites. Those two have `archived_at`, so live means unarchived.
_ITEM_TABLES = {"boss": "bosses", "hero": "heroes"}
# Their refs (`boss:8`, `hero:7`) are parsed HERE, not by parse_item_ref: that
# one accepts deck content only, on purpose, so a boss ref can never resolve
# in the deck commands. Relying on it left every boss and hero the
# autocomplete offered unresolvable (2026-09-29, `boss:8` for Veln).
_BOSS_HERO_REF = re.compile(r"^(boss|hero):(\d+)$")


def _item_choices(query: str, limit: int = 25) -> dict:
    """{label: ref} over live bosses, heroes, cards, aspects and rites, exact
    and prefix matches first (content_index.choices' ranking)."""
    from azoth_logic import content_index
    from supabase_helpers import encode_item_ref

    entries = []
    for kind, table in _ITEM_TABLES.items():
        # autocomplete_from_table's rule: an autocomplete has no error channel,
        # so a failed read is logged and offers nothing rather than raising.
        try:
            rows = fetch_all(table, ["id", "name"], {"archived_at": None})
        except SupabaseError as e:
            print(f"AUTOCOMPLETE FAILED on `{table}`: {e}")
            rows = []
        entries += [(kind, r["id"], r["name"]) for r in rows if r.get("name")]
    try:
        entries += [(content_index.ref_type(k), i, n) for k, i, n in content_index.entries()]
    except SupabaseError as e:
        print(f"AUTOCOMPLETE FAILED on the content index: {e}")

    needle = (query or "").strip().lower()
    scored = []
    for kind, item_id, name in entries:
        low = str(name).lower()
        if needle and needle not in low:
            continue
        rank = 0 if low == needle else (1 if low.startswith(needle) else 2)
        scored.append((rank, low, kind, item_id, name))
    scored.sort(key=lambda r: (r[0], r[1]))
    return {content_index.label(content_index.KIND_FOR_REF.get(k, k), i, n): encode_item_ref(k, i)
            for _, _, k, i, n in scored[:limit]}


def _resolve_item(value: str):
    """An encoded ref or a typed name -> (kind, row), or (None, None).
    Bosses and heroes first by name, then the content index."""
    from azoth_logic import content_index
    from supabase_helpers import parse_item_ref

    name = (value or "").strip()
    own = _BOSS_HERO_REF.match(name)
    if own:
        kind = own.group(1)
        rows = fetch_all(_ITEM_TABLES[kind], filters={"id": int(own.group(2)), "archived_at": None})
        return (kind, rows[0]) if rows else (None, None)
    if parse_item_ref(name)[0]:
        return content_index.resolve(name)
    for kind, table in _ITEM_TABLES.items():
        rows = fetch_all(table, filters={"name": name, "archived_at": None}) if name else []
        if rows:
            return kind, rows[0]
    return content_index.resolve(name)


async def _send_card(interaction, card, filename, *, colour=0x5865F2):
    """A report drawn as an image, in an embed with nothing else in it.

    The image states everything, its population and version cutoff in the
    header. No text footer (2026-10-02, Turner): it repeated the header and
    added notes nobody read. Drawn off the event loop: PIL blocks for a
    noticeable moment, which would stall the gateway heartbeat.
    """
    data = await asyncio.to_thread(card.png)
    embed = nextcord.Embed(colour=colour)
    embed.set_image(url=f"attachment://{filename}")
    await interaction.followup.send(embed=embed,
                                    file=nextcord.File(io.BytesIO(data), filename=filename))


def _player_surveys(name: str) -> list:
    """The in-game survey rows of the player(s) called `name`, for /stats
    player's Surveys section. An extra like the profile's other sources: a read
    that fails costs the section, not the reply.

    Survey rows carry the player's uuid, not their name, so the uuids come from
    `players` first. A name two players share counts both, as player_run_view's
    `player` column already does.
    """
    try:
        uuids = [r["uuid"] for r in fetch_all("players", ["uuid"], {"name": name}) if r.get("uuid")]
        if not uuids:
            return []
        return fetch_all("survey_responses",
                         ["question_id", "moment", "outcome", "answer", "run_number",
                          "has_comment", "comment", "created_at"],
                         {"player_uuid": uuids})
    except SupabaseError as e:
        print(f"/stats player: surveys skipped for {name}: {e}")
        return []


def _read_failed(e: SupabaseError, views, *migrations: str) -> str:
    """The reply for a report whose view (or views, a tuple) could not be read.

    "Not migrated", naming the files under the game's db/migrations/ to run in
    order, only when the view or a column asked of it is not in the database.
    Any other failure is the database's own error and is said as such: on
    2026-10-12 one bad row under `player_summary_view` raised an integer cast
    error, and /stats players answered "not migrated" for a view that had been
    in place for two weeks. A key that cannot read the view says that instead,
    or a local anon run would read as "migrate" too.
    """
    names = (views,) if isinstance(views, str) else tuple(views)
    shown = " / ".join(f"`{name}`" for name in names)
    if isinstance(e, SupabaseUnreadableError):
        return f"❌ {e}"
    if isinstance(e, SupabaseQueryError) and e.missing:
        files = f"`db/migrations/{migrations[0]}`" + "".join(f" then `{m}`" for m in migrations[1:])
        return f"❌ {shown} {'is' if len(names) == 1 else 'are'} not migrated — run {files}."
    print(f"/stats: reading {shown} failed: {e}")
    detail = getattr(e, "detail", None) or str(e)
    code = getattr(e, "code", None)
    return f"❌ {shown} could not be read: {detail}" + (f" ({code})" if code else "")


PATH_COLUMNS = ["uuid", "player_uuid", "started_at", "starting_hero", "ritual", "format",
                "act_reached", "result", "version"]
# Uuids per `in` filter: they travel in the URL, and a launch week could bring
# hundreds of new players.
_UUID_BATCH = 100


def _in_batches(table: str, columns: list, uuids: list, filters: dict,
                key: str = "player_uuid") -> list:
    rows = []
    for i in range(0, len(uuids), _UUID_BATCH):
        rows += fetch_all(table, columns, {**filters, key: uuids[i:i + _UUID_BATCH]})
    return rows


def _mark_boss_wins(by_player: dict) -> None:
    """Set `boss_won_act` on each run, the highest act whose boss turn it won,
    and `boss_lost_act`, the highest it lost one in (2026-11-12: the paths'
    tutorial row tells Lost to the boss from Left early).

    `games.act_reached` lags a boss win (run_paths.acts_beaten says when), so a
    tutorial left right after its act 1 boss read as Died. `boss_result` is
    NULL on regular turns, so `win` and `loss` pick the finished boss turns."""
    games = {g["uuid"]: g for runs in by_player.values() for g in runs if g.get("uuid")}
    for t in _in_batches("turns", ["uuid", "game_uuid", "act", "boss_result"], sorted(games),
                         {"boss_result": ["win", "loss"]}, key="game_uuid"):
        g = games.get(t.get("game_uuid"))
        if g is None or t.get("act") is None:
            continue
        key = "boss_won_act" if t.get("boss_result") == "win" else "boss_lost_act"
        g[key] = max(g.get(key) or 0, int(t["act"]))


def new_player_paths(until: datetime, days: int, runs: int, version: str | None = None):
    """`(paths, since)`: the run_paths graph of the new players who arrived in
    the `days` before `until`. Shared by /stats paths and the daily report.
    `version` keeps only the players whose first run was on that build
    (2026-11-12), to see one build's onboarding on its own.

    Four reads: the window's solo runs, which of their players had ANY run
    before it (they arrived earlier), those players' cohorts, and the boss
    turns their runs won. The last is `turns`, so this needs the service-role
    key, as the daily report's turn figures already do. Raises SupabaseError
    like fetch_all.
    """
    by_player, since = _new_arrivals(until, days)
    if version:
        by_player = {p: r for p, r in by_player.items() if r and r[0].get("version") == version}
    _mark_boss_wins(by_player)
    return run_paths.build(by_player, until, runs), since


def _new_arrivals(until: datetime, days: int):
    """`(by_player, since)`: run_paths.new_arrivals for the `days` before
    `until`. Three reads: the window's solo runs, which of their players had
    ANY run before it (they arrived earlier), and those players' cohorts."""
    since = until - timedelta(days=days)
    games = [g for g in fetch_all("games", PATH_COLUMNS,
                                  {"game_type": "solo", "started_at": ("gte", since.isoformat())})
             if g.get("started_at") and run_paths.parse_time(g["started_at"]) < until]
    uuids = sorted({g["player_uuid"] for g in games if g.get("player_uuid")})
    earlier = {r["player_uuid"] for r in _in_batches(
        "games", ["player_uuid"], uuids, {"started_at": ("lt", since.isoformat())})}
    cohorts = {r["player_uuid"]: r["cohort"] for r in _in_batches(
        "player_cohort_view", ["player_uuid", "cohort"], uuids, {})}
    return run_paths.new_arrivals(games, earlier, cohorts), since


STEP_COLUMNS = ["game_uuid", "tutorial", "step", "step_index", "turn_index", "closed"]
STEP_TURN_COLUMNS = ["game_uuid", "turn_index", "act", "boss_id", "boss_result"]


def new_player_tutorial_steps(until: datetime, days: int):
    """`(funnel, since)`: the tutorial_steps funnel of the new players who
    arrived in the `days` before `until` and whose first run was a tutorial.
    The arrivals' reads, then those runs' `tutorial_steps`, and the `turns` of
    those runs and of the players' later tutorials (was a replay won?), both
    service-role only. Raises SupabaseError like fetch_all."""
    by_player, since = _new_arrivals(until, days)
    firsts = tutorial_steps.first_tutorials(by_player, until)
    games = sorted(g["uuid"] for g in firsts.values())
    replays = tutorial_steps.later_tutorials(by_player, firsts)
    steps = _in_batches("tutorial_steps", STEP_COLUMNS, games, {}, key="game_uuid")
    turns = _in_batches("turns", STEP_TURN_COLUMNS, sorted(set(games + replays)), {}, key="game_uuid")
    return tutorial_steps.build(by_player, steps, turns, until), since


LAUNCH_COLUMNS = ["player_uuid", "version", "new_install", "started_at"]


def new_player_sessions(now: datetime) -> list:
    """stats_cards.session_groups for every new player who has launched the
    game. Three reads: the new-install launches (who is new), every
    non-editor launch of those players, and their cohorts. `launches` is
    INSERT-only for anon, so this needs the service-role key. Raises
    SupabaseError like fetch_all.
    """
    firsts = fetch_all("launches", ["player_uuid"], {"new_install": "true", "is_editor": "false"})
    uuids = sorted({r["player_uuid"] for r in firsts if r.get("player_uuid")})
    launches = _in_batches("launches", LAUNCH_COLUMNS, uuids, {"is_editor": "false"})
    cohorts = {r["player_uuid"]: r["cohort"] for r in _in_batches(
        "player_cohort_view", ["player_uuid", "cohort"], uuids, {})}
    return stats_cards.session_groups(launches, cohorts, now)


def add_stats_commands(cls):

    # Top-level group for stats commands
    @nextcord.slash_command(name="stats", description="Statistics and data analysis", guild_ids=[DEV_GUILD_ID])
    async def stats_cmd(self, interaction: Interaction):
        pass

    # --- Players ---
    # The engagement side, drawn as an image (2026-09-28): who plays and how
    # each player splits their time between runs and the Codex, from
    # player_summary_view. It replaced /stats active_players (a text table of
    # games and hours) and /stats engagement, whose developer list by name is
    # now the `developer` cohort. See stats_cards § /stats players.
    @stats_cmd.subcommand(name="players", description="Who is playing, and where their time goes")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch players.")
    async def stats_players(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose rows to show (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("player_summary_view")
        except SupabaseError as e:
            return _read_failed(e, "player_summary_view", "2026-09-28_player_summary_view.sql")

        wanted = stats_cards.COHORTS[players]
        rows = [r for r in rows if r.get("cohort") in wanted]
        if not rows:
            return "❌ No players recorded yet."

        await _send_card(interaction,
                         stats_cards.players_card(rows, stats_cards.COHORT_LABELS[players]),
                         "players.png", colour=0x3498DB)

    # --- Leaderboard ---
    # A ranked table of PLAYERS by their best run, drawn as an image
    # (2026-09-29) from leaderboard_best_view. Everyone by default: it is the
    # community board. `player:` and `version:` went with the text version: a
    # player's own best is on their card, and every run is at the cutoff.
    @stats_cmd.subcommand(name="leaderboard", description="Top combos, best run per player")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch leaderboard.")
    async def stats_leaderboard(
        self,
        interaction: Interaction,
        limit: int = SlashOption(description="How many players to show (default 10)",
                                 default=10, min_value=1, max_value=25),
        hero: str = SlashOption(description="Only runs with this hero", required=False,
                                autocomplete=True),
        players: str = SlashOption(
            description="Whose runs to rank (default: everyone)",
            required=False,
            default="all",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
        mode: str = SlashOption(
            description="Which runs to count (default: boss rush)",
            required=False,
            default="boss_rush",
            choices={label: key for key, label in stats_cards.MODE_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("leaderboard_best_view")
        except SupabaseError as e:
            return _read_failed(e, "leaderboard_best_view", "2026-09-29_leaderboard_best_view.sql")
        wanted = stats_cards.COHORTS[players]
        rows = [r for r in rows if r.get("cohort") in wanted and stats_cards.in_mode(r, mode)]
        if not stats_cards.leaderboard_rows(rows, hero):
            return "❌ No runs to rank" + (f" with {hero}." if hero else ".")

        population = stats_cards.population(players, True, mode)
        await _send_card(interaction,
                         stats_cards.leaderboard_card(rows, population, hero, limit),
                         "leaderboard.png", colour=0xF1C40F)

    # --- Player ---
    # One player's profile, drawn as an image (2026-09-28): runs, wins (the act 4 boss),
    # best combo and time; a bar per hero split by furthest act; what they
    # drafted most and made in the Codex. See stats_cards § /stats player for
    # what the ten-section text card it replaced carried, and why it went.
    @stats_cmd.subcommand(name="player", description="One player's profile")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch player stats.")
    async def stats_player(
        self,
        interaction: Interaction,
        player: str = SlashOption(description="Player name", required=True, autocomplete=True)
    ):
        try:
            runs = fetch_all("player_run_view", filters={"player": player}, sort=["started_at"])
        except SupabaseError as e:
            return _read_failed(e, "player_run_view", "2026-09-28_ritual_stats.sql")
        # The profile's other two sources are extras: without them the card
        # loses a tile or a section, not the reply.
        try:
            summary = next(iter(fetch_all("player_summary_view", filters={"player": player})), None)
        except SupabaseError as e:
            print(f"/stats player: summary skipped for {player}: {e}")
            summary = None
        try:
            info = next(iter(fetch_all("player_info_view", filters={"player": player})), None)
        except SupabaseError as e:
            print(f"/stats player: info skipped for {player}: {e}")
            info = None
        surveys = _player_surveys(player)
        if not runs and not summary and not surveys:
            return f"❌ No stats found for `{player}`."

        await _send_card(interaction, stats_cards.player_card(player, runs, summary, info, surveys),
                         "player.png", colour=0x5865F2)

    # --- Breakdown ---
    # Runs grouped by hero, ritual or version, drawn as an image (2026-09-28).
    # It replaced a text table per grouping (hero_info_view, version_info_view,
    # ritual_info_view) and /stats habits. See stats_cards § /stats breakdown
    # for what each grouping shows and why.
    @stats_cmd.subcommand(name="breakdown", description="Runs grouped by hero, ritual or version")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch breakdown.")
    async def stats_breakdown(
        self,
        interaction: Interaction,
        by: str = SlashOption(
            description="What to group the runs by",
            required=True,
            choices={"Hero": "hero", "Ritual": "ritual", "Version": "version"},
        ),
        players: str = SlashOption(
            description="Whose runs to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
        mode: str = SlashOption(
            description="Which runs to count (default: boss rush)",
            required=False,
            default="boss_rush",
            choices={label: key for key, label in stats_cards.MODE_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("breakdown_view", filters={"dimension": by})
        except SupabaseError as e:
            return _read_failed(e, "breakdown_view", "2026-09-28_breakdown_view.sql")

        rows, filtered = stats_cards.select_cohort(
            rows, players, ("dimension", "grp", "furthest_act"), stats_cards.BREAKDOWN_COUNTS,
            where=lambda r: stats_cards.in_mode(r, mode))
        if not stats_cards.breakdown_groups(rows, by):
            return "❌ No runs recorded for these players yet."

        population = stats_cards.population(players, filtered, mode)
        await _send_card(interaction, stats_cards.breakdown_card(rows, by, population),
                         f"breakdown_{by}.png", colour=0xE67E22)

    # --- Everything ---
    # For checking the reports after a view or formatting change: every one,
    # with its default options, in the channel. Authorized only because it
    # posts ~16 messages at once. The daily report comes last as a PREVIEW --
    # built the same way, but it never touches daily_update_state.json, so it
    # cannot claim or skip a scheduled send.
    @stats_cmd.subcommand(name="all", description="Run every stats report (for checking changes)")
    @safe_interaction(timeout=180, error_message="❌ /stats all stopped.", require_authorized=True)
    async def stats_all(
        self,
        interaction: Interaction,
        player: str = SlashOption(description="Player for the player card (default: most games)",
                                  required=False, autocomplete=True),
        daily: bool = SlashOption(description="Include a preview of yesterday's daily report",
                                  required=False, default=True),
    ):
        if not player:
            top = fetch_all("player_activity_view", ["player"], sort=["-game_count"], limit=1)
            player = top[0]["player"] if top else None

        preview = _Preview(interaction)
        for label, attr, kwargs in ALL_REPORTS:
            if attr == "stats_player":
                if not player:
                    continue
                kwargs = {"player": player}
                label = f"player ({player})"
            if attr == "stats_item":
                # The most-fought boss: the one most likely to have data.
                try:
                    fights: dict = {}
                    for r in fetch_all("boss_fight_view", ["boss", "fights"]):
                        fights[r["boss"]] = fights.get(r["boss"], 0) + int(r.get("fights") or 0)
                except SupabaseError as e:
                    print(f"/stats all: item skipped, boss_fight_view unread: {e}")
                    fights = {}
                if not any(fights.values()):
                    continue
                boss = max(fights, key=fights.get)
                kwargs = {**kwargs, "item": boss}
                label = f"item ({boss})"
            preview.followup.label = label
            # The report's own safe_interaction catches and posts its errors,
            # so one failing report never stops the rest.
            await getattr(cls, attr).callback(self, preview, **kwargs)

        count = len(ALL_REPORTS)
        if daily:
            # Off the event loop: _fetch_daily_stats is a dozen blocking HTTP
            # calls. Nothing is claimed, so it never touches the scheduler.
            from azoth_commands import daily_update as du
            preview.followup.label = "daily report"
            try:
                day = du._today_cst() - timedelta(days=1)
                messages = await asyncio.to_thread(
                    lambda: du._build_update_messages(du._fetch_daily_stats(day), day))
                for message in messages:
                    embed = message["embed"]
                    embed.title = f"{embed.title or 'Daily report'} (preview)"
                    await interaction.followup.send(**message)
            except Exception as e:
                await preview.followup.send(f"❌ failed\n```{e}```")
            count += 1

        failed = preview.followup.text_replies
        summary = f"✅ {count} reports run."
        if failed:
            summary += f" {len(failed)} replied with text instead of an embed: " + ", ".join(failed)
        await interaction.followup.send(summary)

    # --- Bosses ---
    # 2026-09-28, the first report drawn as an image (stats_charts). Each boss's
    # win rate, read against its act's overall rate: Caleb's addition to the
    # first draft, since later acts are meant to be harder.
    @stats_cmd.subcommand(name="bosses", description="Boss win rates, by act")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch boss stats.")
    async def stats_bosses(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose fights to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
        mode: str = SlashOption(
            description="Which runs to count (default: boss rush)",
            required=False,
            default="boss_rush",
            choices={label: key for key, label in stats_cards.MODE_LABELS.items()},
        ),
        fights: str = SlashOption(
            description="Which boss rush fights to count (default: all)",
            required=False,
            default="all",
            choices={label: key for key, label in stats_cards.FIGHT_KIND_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("boss_fight_view")
        except SupabaseError as e:
            return _read_failed(e, "boss_fight_view", "2026-09-28_player_cohorts.sql",
                                "2026-09-28_boss_fight_view.sql")
        if not rows:
            return "❌ No bosses found."

        rows, filtered = stats_cards.select_cohort(
            rows, players, "boss", stats_cards.BOSS_COUNTS,
            where=lambda r: stats_cards.in_mode(r, mode) and stats_cards.in_kind(r, fights))
        population = stats_cards.population(players, filtered, mode)
        if fights != "all":
            population += f" · {stats_cards.FIGHT_KIND_LABELS[fights]}"
        await _send_card(interaction, stats_cards.bosses_card(rows, population), "bosses.png",
                         colour=0xC0392B)

    # --- Links ---
    # 2026-10-03. How many links a turn holds (regular vs boss, zero-link
    # turns included), which types they are, and how long each type runs.
    # Two count views, summed over the cohorts asked for. See stats_cards
    # § /stats links and docs/ANALYTICS.md § Links.
    @stats_cmd.subcommand(name="links", description="Links per turn, link types and length")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch link stats.")
    async def stats_links(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose turns to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            turn_rows = fetch_all("link_turn_view")
            type_rows = fetch_all("link_type_view")
        except SupabaseError as e:
            return _read_failed(e, ("link_turn_view", "link_type_view"), "2026-10-02_link_views.sql")

        turn_rows, filtered = stats_cards.select_cohort(
            turn_rows, players, ("turn_type", "links"), stats_cards.LINK_TURN_COUNTS)
        type_rows, _ = stats_cards.select_cohort(
            type_rows, players, ("turn_type", "link_types", "link_size"),
            stats_cards.LINK_TYPE_COUNTS)
        if not any(int(r.get("turns") or 0) for r in turn_rows):
            return "❌ No turns recorded for these players yet."

        population = stats_cards.COHORT_LABELS[players] if filtered else "Everyone"
        await _send_card(interaction, stats_cards.links_card(turn_rows, type_rows, population),
                         "links.png", colour=0x1ABC9C)

    # --- Surveys ---
    # 2026-10-04. The game's one-click survey questions: where each was shown
    # and what players did with it, then each question's answers. Defaults to
    # everyone but us rather than new playtesters: the surveys started after
    # the cutoff, so almost no "new" player has answered one yet. See
    # stats_cards § Surveys and the game repo's docs/SURVEYS.md.
    @stats_cmd.subcommand(name="surveys", description="In-game survey answers and response rates")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch survey stats.")
    async def stats_surveys(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose answers to count (default: everyone but us)",
            required=False,
            default="players",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            rows = [r for r in fetch_all("survey_answer_view") if stats_cards.is_survey(r)]
        except SupabaseError as e:
            return _read_failed(e, "survey_answer_view", "2026-10-04_survey_answer_view.sql")

        rows, _ = stats_cards.select_cohort(rows, players, stats_cards.SURVEY_MERGE,
                                            stats_cards.SURVEY_COUNTS)
        if not any(int(r.get("responses") or 0) for r in rows):
            return "❌ No surveys shown to these players yet."
        await _send_card(interaction, stats_cards.surveys_card(rows, stats_cards.COHORT_LABELS[players]),
                         "surveys.png", colour=0x9B59B6)

    # 2026-10-14, Caleb. The same answers as histograms: the first-run
    # question as an average score per run, and the run / fight questions and
    # visuals / UI each in one chart. See stats_cards § surveys_histograms.
    @stats_cmd.subcommand(name="surveys_histograms", description="In-game survey answers as histograms")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch survey stats.")
    async def stats_surveys_histograms(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose answers to count (default: everyone but us)",
            required=False,
            default="players",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            rows = [r for r in fetch_all("survey_answer_view") if stats_cards.is_survey(r)]
        except SupabaseError as e:
            return _read_failed(e, "survey_answer_view", "2026-10-04_survey_answer_view.sql")

        rows, _ = stats_cards.select_cohort(rows, players, stats_cards.SURVEY_MERGE,
                                            stats_cards.SURVEY_COUNTS)
        if not any(int(r.get("responses") or 0) for r in rows if r.get("outcome") == "answered"):
            return "❌ No survey answers from these players yet."
        await _send_card(interaction,
                         stats_cards.surveys_histograms_card(rows, stats_cards.COHORT_LABELS[players]),
                         "survey_histograms.png", colour=0x9B59B6)

    # --- Paths ---
    # 2026-10-08, Caleb. New players' paths: how far the tutorial got, then
    # whether each run beat their best on that hero and ritual, until they
    # stop. New players only: a veteran's path starts partway through. See
    # azoth_logic/run_paths.py and docs/ANALYTICS.md § New player paths.
    @stats_cmd.subcommand(name="paths", description="New players' tutorial and lessons, then each run: did it beat their best?")
    @safe_interaction(timeout=30, error_message="❌ Failed to build player paths.")
    async def stats_paths(
        self,
        interaction: Interaction,
        days: int = SlashOption(
            description="Players who started in the last N days (default 14)",
            required=False, default=14, min_value=1, max_value=90,
        ),
        runs: int = SlashOption(
            description="Regular runs shown after the tutorial and lessons (default 4)",
            required=False, default=4, min_value=1, max_value=12,
        ),
        version: str = SlashOption(
            description="Only players whose first run was on this build, e.g. 0.15.0",
            required=False, default=None,
        ),
    ):
        until = datetime.now(timezone.utc)
        version = (version or "").strip() or None
        try:
            paths, since = await asyncio.to_thread(new_player_paths, until, days, runs, version)
        except SupabaseError as e:
            return f"❌ {e}"
        if not paths.players:
            build = f" on {version}" if version else ""
            return f"❌ No new players started{build} in the last {days} days."
        await _send_card(interaction, stats_cards.paths_card(paths, since, until, runs, version),
                         "paths.png", colour=0x9085E9)

    # --- Sessions ---
    # 2026-10-09, Turner. Of the new players whose first launch was on each
    # patch version, the share who launched the game again. New players only,
    # so no `players:` option. Reads `launches`, recorded from 0.10.5. See
    # stats_cards § /stats sessions and docs/ANALYTICS.md § Sessions.
    @stats_cmd.subcommand(name="sessions", description="New players by first version: how many launched again")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch sessions.")
    async def stats_sessions(self, interaction: Interaction):
        try:
            groups = await asyncio.to_thread(new_player_sessions, datetime.now(timezone.utc))
        except SupabaseError as e:
            return f"❌ {e}"
        if not groups:
            return "❌ No new players have launched the game yet."
        await _send_card(interaction, stats_cards.sessions_card(groups),
                         "sessions.png", colour=0x3987E5)

    # --- Card conversions ---
    # 2026-10-09, Turner. Which cards and aspects new players drafted in their
    # first session, ranked by how many of those players came back. New
    # players only, so no `players:` option. See stats_cards § /stats
    # card_conversions and docs/ANALYTICS.md § Card conversions.
    @stats_cmd.subcommand(name="card_conversions",
                          description="Cards and aspects new players drafted: did they come back?")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch card conversions.")
    async def stats_card_conversions(self, interaction: Interaction):
        try:
            rows = fetch_all("card_conversion_view")
        except SupabaseError as e:
            return _read_failed(e, "card_conversion_view", "2026-10-09_card_conversion_view.sql")
        if not rows:
            return "❌ No new player has drafted a card or aspect yet."
        await _send_card(interaction, stats_cards.conversions_card(rows),
                         "card_conversions.png", colour=0x3987E5)

    # --- One item ---
    # 2026-09-29, after Veln: its hp was halved in 0.9.11 and /stats bosses,
    # pooling every version, still ranked it the hardest. One boss, card,
    # aspect, rite or hero, its rate per version (or ritual, or hero), each
    # against the rest of its kind in that same group. See stats_cards
    # § /stats item and docs/ANALYTICS.md § One item.
    @stats_cmd.subcommand(name="item", description="One boss, card, aspect, rite or hero, split by version")
    @safe_interaction(timeout=30, error_message="❌ Failed to fetch item stats.")
    async def stats_item(
        self,
        interaction: Interaction,
        item: str = SlashOption(description="The boss, card, aspect, rite or hero", autocomplete=True),
        by: str = SlashOption(
            description="What to split it by (default: version)",
            required=False,
            default="version",
            choices={"Version": "version", "Ritual": "ritual", "Hero": "hero"},
        ),
        players: str = SlashOption(
            description="Whose games to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        from azoth_logic import stats_thumbs

        kind, row = await asyncio.to_thread(_resolve_item, item)
        if not row:
            return f"❌ Could not find a live boss, card, aspect, rite or hero called `{item}`."
        name = row.get("name") or item
        if by not in stats_cards.ITEM_AXES[kind]:
            return f"❌ {name} is a hero: split it by version or ritual."

        view, id_column, counts = stats_cards.ITEM_SPLITS[kind]
        filters = {id_column: row["id"], "dimension": by}
        if view == "draft_item_split_view":
            filters["item_type"] = kind
        try:
            rows = fetch_all(view, filters=filters)
        except SupabaseError as e:
            return _read_failed(e, view, "2026-09-29_item_split_views.sql")
        rows, _ = stats_cards.select_cohort(rows, players, "grp", counts)
        groups = [g for g in stats_cards.item_groups(rows, kind) if g["n"]]
        if not groups:
            unit = stats_cards.ITEM_MEASURES[kind][1]
            return f"❌ No {unit} recorded for {name} yet, for these players."

        act = row.get("act") if kind == "boss" else None
        colour = stats_cards.item_colour(kind, row, act)
        thumb = await asyncio.to_thread(stats_thumbs.thumbnail, kind, row, colour)
        card = stats_cards.item_card(name, kind, groups, by, stats_cards.COHORT_LABELS[players],
                                     act=act, colour=colour, thumb=thumb)
        await _send_card(interaction, card, "item.png", colour=int(colour[1:], 16))

    @stats_item.on_autocomplete("item")
    async def autocomplete_stats_item(self, interaction: Interaction, input: str):
        await interaction.response.send_autocomplete(await asyncio.to_thread(_item_choices, input))

    # --- Turn Scoreboard ---
    @stats_cmd.subcommand(name="scoreboard", description="End-of-turn bonus thresholds, by act")
    @safe_interaction(timeout=10, error_message="❌ Failed to fetch scoreboard stats.")
    async def stats_scoreboard(self, interaction: Interaction):
        # No sort: turn_scoreboard_view carries `order by act nulls last, axis`,
        # and asking PostgREST for `act.asc` would sort the rollup row (act
        # NULL) to the top. The renderer re-orders anyway; this just avoids
        # fighting the view.
        #
        # Caught the way the image reports catch theirs: an unmigrated view
        # is PGRST205, and "not migrated" is a different answer from "no turns
        # yet". Naming the file is the whole value of catching it, so only a
        # missing view gets that answer (_read_failed).
        try:
            records = fetch_all("turn_scoreboard_view")
        except SupabaseError as e:
            return _read_failed(e, "turn_scoreboard_view", "2026-08-31_turn_scoreboard.sql")

        if not records:
            return ("❌ No turn scoreboards recorded yet. These columns postdate "
                    "`0.9.1`, so runs played before that build carry none.")

        # A boss rush (the only mode since 2026-12-04) has no regular turns, so
        # no scoreboard: every row here is a classic run's.
        embed = nextcord.Embed(title="Turn scoreboard (classic runs)", colour=0xE91E63,
                               description="Boss rush runs have no regular turns, so none "
                                           "are counted here.")
        embed.add_field(name="Threshold hit rate", inline=False,
                        value=sf.scoreboard_hits(records))
        embed.add_field(name="Average count / threshold", inline=False,
                        value=sf.scoreboard_counts(records))
        embed.add_field(name="Which axis paid", inline=False,
                        value=sf.scoreboard_paid(records))
        await interaction.followup.send(embed=embed)

    # --- Draft ---------------------------------------------------------
    # A subcommand GROUP: picks and items are play (draft offers, with the
    # players: filter); pool is content (what the shipped draft decks hold),
    # with no cohort. Each is its own image, so each states what it rests on.
    # Redrawn 2026-09-29: picks replaced `breakdown` and `embellishments`,
    # items replaced the text `rates`, pool is the renamed `composition`.
    @stats_cmd.subcommand(name="draft", description="The draft pool and how it is picked")
    async def stats_draft(self, interaction: Interaction):
        pass

    @stats_draft.subcommand(name="picks", description="Pick rates by type, pack, element, valence and embellishment")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch draft picks.")
    async def stats_draft_picks(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose drafts to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("draft_offer_view")
        except SupabaseError as e:
            return _read_failed(e, "draft_offer_view", "2026-09-29_draft_offer_views.sql")
        rows, _ = stats_cards.select_cohort(rows, players, ("dimension", "bucket"),
                                            stats_cards.DRAFT_COUNTS)
        if not any(r.get("offered") for r in rows):
            return "❌ No draft offers recorded for these players yet."
        await _send_card(interaction,
                         stats_cards.draft_picks_card(rows, stats_cards.COHORT_LABELS[players]),
                         "draft_picks.png", colour=0x1ABC9C)

    @stats_draft.subcommand(name="items", description="The most and least picked items")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch draft items.")
    async def stats_draft_items(
        self,
        interaction: Interaction,
        players: str = SlashOption(
            description="Whose drafts to count (default: new playtesters)",
            required=False,
            default="new",
            choices={label: key for key, label in stats_cards.COHORT_LABELS.items()},
        ),
    ):
        try:
            rows = fetch_all("draft_item_offer_view")
        except SupabaseError as e:
            return _read_failed(e, "draft_item_offer_view", "2026-09-29_draft_offer_views.sql")
        rows, _ = stats_cards.select_cohort(rows, players, ("item_type", "item_id", "item_name"),
                                            stats_cards.DRAFT_COUNTS)
        rows = [r for r in rows if r.get("offered")]
        if not rows:
            return "❌ No draft offers recorded for these players yet."
        await _send_card(interaction,
                         stats_cards.draft_items_card(rows, stats_cards.COHORT_LABELS[players]),
                         "draft_items.png", colour=0x1ABC9C)

    @stats_draft.subcommand(name="pool", description="What the draft pool holds")
    @safe_interaction(timeout=20, error_message="❌ Failed to fetch the draft pool.")
    async def stats_draft_pool(self, interaction: Interaction):
        records = fetch_all("draft_deck_view")
        if not records:
            return "❌ No draft pool data available."
        await _send_card(interaction, stats_cards.draft_pool_card(records[0]), "draft_pool.png",
                         colour=0x2ECC71)


    @stats_player.on_autocomplete("player")
    @stats_all.on_autocomplete("player")
    async def autocomplete_active_player(self, interaction: Interaction, input: str):
        suggestions = autocomplete_from_table(table_name="active_players_view", input=input)
        await interaction.response.send_autocomplete(suggestions[:25])


    @stats_leaderboard.on_autocomplete("hero")
    async def autocomplete_hero(self, interaction: Interaction, input: str):
        suggestions = autocomplete_from_table(table_name="heroes", input=input, filters={"archived_at": None})
        await interaction.response.send_autocomplete(suggestions[:25])


    # Expose on class
    cls.stats_cmd = stats_cmd
    cls.stats_players = stats_players
    cls.stats_leaderboard = stats_leaderboard
    cls.stats_player = stats_player
    cls.stats_breakdown = stats_breakdown
    cls.stats_all = stats_all
    cls.stats_bosses = stats_bosses
    cls.stats_links = stats_links
    cls.stats_surveys = stats_surveys
    cls.stats_surveys_histograms = stats_surveys_histograms
    cls.stats_paths = stats_paths
    cls.stats_sessions = stats_sessions
    cls.stats_card_conversions = stats_card_conversions
    cls.stats_item = stats_item
    cls.stats_scoreboard = stats_scoreboard
    # The group AND each of its subcommands. Assigning only the group would
    # leave the three bodies unreachable in exactly the way
    # test_command_registration.py exists to catch.
    cls.stats_draft = stats_draft
    cls.stats_draft_picks = stats_draft_picks
    cls.stats_draft_items = stats_draft_items
    cls.stats_draft_pool = stats_draft_pool
