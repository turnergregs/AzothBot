# AzothBot — Project Context for AI Agents

AzothBot is a **Discord bot** (Python 3.11 + `nextcord`) that is the two-person
team's interface to the Supabase database behind **Azoth**, a roguelike
deckbuilder built in Godot 4.6. It handles content CRUD, bulk ingest, procedural
card-art rendering, and analytics reporting.

The game lives in a separate repo (`azoth`), usually available as an additional
working directory. Its `docs/` is the authority on game systems.

## Read This First

Three things cause more wrong conclusions here than anything else.

**1. Which Supabase key is loaded changes what you can see — silently.**
The deployed bot uses the **service-role** key: full read/write, RLS bypassed.
A local `.env` may hold the **anon** key, which cannot read `turns`,
`turn_nodes`, `levelups`, `rituals` or `reports`. (**Not** `macros` — it has a public read
policy and is genuinely empty. It is deliberately absent from
`ANON_UNREADABLE`.) PostgREST returns **HTTP 200 with an empty array**, not
an error. Check the key before concluding a table is empty.

**2. Supabase failures raise; `[]` now means genuinely empty.** Fixed
2026-08-26. `fetch_all` raises `SupabaseQueryError` on failure, and
`SupabaseUnreadableError` *before* querying a table the loaded key can't read.
`autocomplete_from_table` is the only caller that catches — check the console
when an autocomplete comes back empty.

**3. Code existing ≠ command existing.** Commands are attached to the cog by
`add_*_commands(cls)` calls in `azoth_commands/__init__.py`. A module whose
attacher is never called is dead code that still imports cleanly — that is how
two retired command modules went unnoticed for months.

## Documentation

All docs live in `docs/`. Read before changing a system.

| Doc | Covers |
|-----|--------|
| `AZOTH.md` | What the game is — vocabulary for the schema and content commands |
| `ARCHITECTURE.md` | Cog-attachment pattern, `safe_interaction`, Supabase helpers, known structural issues |
| `COMMANDS.md` | Every slash command, parameters, what it writes, what's broken |
| `DB_SCHEMA.md` | **Full schema mirror.** Read the query caveats before writing ANY query |
| `ANALYTICS.md` | `/stats` views, the daily report, and their defects |
| `CONTENT_PIPELINE.md` | Idea → JSON → database row |
| `CARD_RENDERING.md` | **How `/render` draws cards, aspects and rites.** Layout, symbols, animation, caching, the vendored assets, and **procedural art** (`image_data.art` from the game's Codex, ported from the shader and checked against GPU samples), and **solved art** (version 2, 2026-11-12: `azoth_logic/solved_art.py` solves the outline as the game does, bit for bit, checked against the game's `tools/SolvedArtReference.tscn` fixture) |
| `RENDERING.md` | ⚠️ Legacy renderers. Still current for art *generation* and the Storage buckets |
| `TESTING.md` | The pytest suite, what it guards, and how it was mutation-tested |
| `DEPLOYMENT.md` | Where it runs, config, security posture |

## Key Architecture Decisions

- **Cog attachment, not cog methods.** `AzothCommands` defines no commands. Each
  module's `add_*_commands(cls)` defines closures and assigns them onto the class.
  Both the assignment *and* the call from `__init__.py` are required.
- **`safe_interaction` is the security boundary.** With a service-role key, RLS
  protects nothing. `require_authorized=True` checked against
  `AUTHORIZED_USER_IDS` is the only guard on production writes. Every mutating
  command must set it.
- **Guild-scoped commands only.** Every command passes `guild_ids=[DEV_GUILD_ID]`
  and `bot.py` syncs to that guild. The global sync is commented out.
- **Commands return strings.** The decorator posts the return value as a followup.
  Commands sending their own files or embeds return `None`.
- **`deck_contents` is a universal join table** — `(deck_id, content_type,
  content_id)`. Because names collide across types, autocomplete encodes refs
  (`"card:447"`); use `encode_item_ref` / `parse_item_ref`.
- **The Rite table and type come from `rite_schema.current()` at call time.**
  The game's `2026-09-14_rename_events_to_rites.sql` renamed `events`/`event`
  to `rites`/`rite`, and migrations are hand-applied with no history, so the
  bot has to work on either side. Code that NAMES the table or type asks
  `current()` (never bind it at import); code that READS rows or refs accepts
  both spellings. Rites carry no art, so nothing uploads one.
- **Rituals use `challenge_name`, not `name`.** Use `get_display_name(obj, type)`
  and `name_column_for(content_type)`.
- **Art generation is random and destructive.** Uploads are flat-named and
  upserting, so regenerating destroys the previous image. No history, no seed.
  Because the name does not change, `art_cache.forget_art()` must be called at
  every upload site or the bot keeps drawing the old art for up to 7 days.
- **`/stats` reports are being redrawn as images** (2026-09-28): the drawing
  layer is `azoth_logic/stats_charts.py`, each report's layout
  `azoth_logic/stats_cards.py`, sent by `stats._send_card`. `/stats bosses` is
  the first. See `docs/ANALYTICS.md` § Reports as images. A card is 500pt wide;
  `/stats surveys` alone is two card-widths (`Card.width`, `Columns`), with a
  donut per question (2026-10-13).
- **`/stats item` reads split views that carry their own baseline**
  (2026-09-29). `boss_split_view`, `draft_item_split_view` and
  `hero_split_view` hold each item per (version | ritual | hero, cohort) WITH
  its kind's totals for that group on every row (item included; the bot
  subtracts). A lookup is one item's few rows. Don't widen the older views
  instead: every other report would fetch the multiplied rows. (`fetch_all`
  pages past PostgREST's 1000-row cap since 2026-09-29, which makes a big read
  correct, not cheap.)
- **`/stats draft` keeps content apart from play** (revised 2026-09-29).
  `pool` is content (the shipped draft decks, no cutoff, no cohort); `picks`
  and `items` are play (draft offers at `analytics_cutoff()`, with `players:`).
  Don't fold the pool into a play report: it would claim a cutoff and a cohort
  it does not have. Within play, merging is now fine, because each image states
  its own population per section: `picks` absorbed `breakdown` and
  `embellishments`, `items` replaced the text `rates`.
- **`/stats paths` is a Sankey, and the daily report's second image**
  (2026-10-08). Graph in `azoth_logic/run_paths.py`, drawn by
  `stats_charts.Flow`, an `ImageBlock`: it composites onto the image, since
  ImageDraw cannot blend or anti-alias. See `docs/ANALYTICS.md` § New player
  paths.
- **The daily report counts everyone but us** (2026-11-12): developers'
  rows are left out, the tutorial's runs are their own population, every
  read pages, and the day is a Central Time day with daylight saving. See
  `docs/ANALYTICS.md` § What it counts.
- **The daily report is four images** (2026-11-03): the day, the paths (the
  first run, then 4 more), the tutorial steps funnel (`azoth_logic/tutorial_steps.py`, from
  `tutorial_steps`) and the day's survey answers (by `created_at`). Each extra's
  read fails on its own. `/daily_reports` still posts survey answers on its own
  schedule until switched off in Discord; don't delete it, `/live_reports`
  starts from its state file. See `docs/ANALYTICS.md` § Drawn as one image.
- **Two commands cover all content lookup.** `/show` and `/render` dispatch on an
  encoded ref (`card:447`) from one autocomplete; the six typed `/get_*` and
  `/render_*` commands were retired 2026-08-26.
- **Only LIVE content is findable** (2026-08-28). `cards`/`aspects`/`rites` have
  no `archived_at`, so liveness is inferred as *in at least one unarchived deck*
  — 233 of 626 rows. `content_index` caches the deck membership beside the name
  index and every lookup path filters on it. Two invariants: `/place`'s item
  picker is NOT filtered (it is the only way back), and an empty live set means
  a failed read, so it filters nothing rather than hiding everything.
- **One pool deck per item** (2026-12-20, `azoth_logic/placement.py`). Every
  card, aspect and Rite the game deals is in exactly one pool deck: Base (the
  `draft` / `weighted` base deck), one `pack` deck, or Staging. `/place` puts
  it in one (adds there, then removes every other pool copy), `/remove` takes it out
  of all of them, and `/bulk_apply` refuses a second pool deck. An aspect, Rite,
  weapon or XP card in Base is dealt before its lesson, so Base needs
  `confirm_base` / `"base_only": true` for those. Replaced `/add_to_deck`,
  `/remove_from_deck`, `/bulk_add_to_deck`, `/stage` and `/merge_staging`,
  which let Twofold into Base with no pack copy.
- **A fixed set of columns cannot report an open set of values.** This view
  layer has been bitten twice: `draft_deck_view.events` was permanently zero
  because the Rites deck's usage type postdated the filter, and its `1v`–`6v`
  columns hid four cards above valence 6 plus 24 with no valence — a
  distribution describing 108 of 136 cards, which reads as complete rather than
  as short. Both are jsonb histograms keyed by the value now
  (`2026-09-03_draft_pool_histograms.sql`). A value with no column of its own is
  not reported as missing; it is not reported at all.
- **Rites are drafted, but they are templates, not pool members.** They are
  picked from a pack like anything else; what differs is that
  `_shuffle_in_injected_pools` draws them WITH REPLACEMENT into
  `floor(0.7·pool/6.3)` extra slots, so a template can appear twice or not at
  all. Never add `rite_templates` into a card count — the two are different
  quantities. A rite pick **rate** IS comparable to a card's (the offer
  denominator divides the injection budget out); a raw pick **count** is not,
  which is what `most_drafted` excludes them from.
- **A tutorial run is told by its prompts, never by `games.format`**
  (2026-12-26). The game relabels a new player's first run `boss_rush` as its
  first fight is won, so by format only the tutorials that failed read as
  tutorials. Use `run_paths.tutorial_games` / `is_tutorial`. A boss rush is
  measured in fights, not acts (three fights an act). See `docs/ANALYTICS.md`
  § Which runs are the tutorial's.
- **The daily report counts three populations, not one.** `_partition_games`
  drops opening-turn restarts (`result = 'restart'` **and `turns_played <= 1`** —
  `turn_count` increments at the *start* of a turn, so 1 means "abandoned during
  turn 1" and 2 already means one completed turn), splits tutorial runs onto
  their own rows (a tile, and how many got to and won fight 1), and every other figure
  derives from what is left. Developer
  iteration on the tutorial does **not** trip `TestingConfig.is_testing()`, which
  only fires on content overrides — that is why it has to be filtered here at
  all. An unreadable `decks` read classifies nothing as tutorial rather than
  everything. See `docs/ANALYTICS.md` § Three populations, not one.
- **The render cache evicts on write, not on a timer.** Size-capped LRU
  (`art_cache._evict`). A daily sweep was rejected: the bot is hand-started, so a
  timer may not fire for weeks, and growth is bursty rather than
  time-proportional. `mtime` means *last used* for renders (touched on hit) and
  *last fetched* for art (never touched — `ART_TTL` measures it). Don't unify them.
- **`{...}` placeholders resolve flat, in one place.** Card text carries run-time
  tokens (`{luck_chance.50}`, `{last_rite}`). `azoth_logic/placeholders.py` prints
  the authored odds with no Luck and `None` for an unspent Rite — the game's own
  out-of-run rendering — and leaves everything it cannot resolve visible, which
  is also the game's behaviour. It is applied inside `rich_text.tokenize`, the one
  function every drawn string passes through, so a new render surface cannot miss
  it; `/show` prints rather than draws and calls it itself.
- **Card text is laid out by a port of the game's typesetter** (2026-10-17):
  `azoth_logic/typesetter.py` (size 32-46, breaks, lobe margins, ink
  centring) over icons built by `azoth_logic/inline_icons.py` (numbers on
  blank bases, bonus / mult tags, weapon pointers). It is checked against
  what the game chose for every shipped text
  (`tests/fixtures/typeset_reference.json`); regenerate that fixture when the
  game's typesetter changes. Weapons and Magnify get corner badges hanging off
  the card's left edge, so a badged face is `BADGE_PAD` wider. See
  `docs/CARD_RENDERING.md` § Rules text and § Weapons and corner badges.
- **Renders must not run on the event loop.** They download art and run PIL/numpy
  for seconds at a time. `asyncio.wait_for` cannot interrupt blocking work, so a
  render left inline starves the gateway heartbeat *and* defeats its own timeout.
  Every render path goes through `asyncio.to_thread`.

## Running the Bot

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # then fill it in
python bot.py
```

Success is **two** lines — logged in, *and* commands synced to the dev guild.

Deployment is a teammate's Windows machine, started by hand, not reliably
always-on. See `docs/DEPLOYMENT.md`.

## Testing

**pytest, 1337 tests, all offline** (`docs/TESTING.md`):

```bash
.venv/bin/python -m pytest
```

Mostly regression tests for real production bugs, each naming its incident. The
suite is mutation-tested — reintroduce a bug and confirm the tests go red before
trusting them.

`test_command_registration.py` is the one to know about: it checks **what the cog
actually exposes** and that **no name in the command layer is undefined**. Both
bug classes shipped in the 2026-08-26 overhaul, and nothing else can see either —
a command with no `cls.x = x` imports cleanly, and a deleted module-level name
only raises when someone runs the command in Discord. It shells out to `pyflakes`
and fails on undefined names only.

Still uncovered: command BODIES are never executed, renders are not compared
against Godot pixel for pixel (procedural art's field is, and so are the
typesetter's chosen sizes and breaks: see `docs/CARD_RENDERING.md` § Procedural
art and § Rules text), and the turn-grain queries have
never run against live data. No
CI. See `docs/TESTING.md` § Gaps.

## Writing Queries

**Read `docs/DB_SCHEMA.md` § Query caveats first.** The ones that bite most:

- Filter `version_key(version) >= analytics_cutoff()` — `0.9.10` since
  2026-09-25. Earlier rows are a different dataset — no turn rows, `result`
  NULL on most, dominated by developer testing.
- **Never `avg()` a combo.** Exponentially growing BigNum stored as `text`. Use
  `turn_nodes.combo_log10`.
- `no_boss_key` counts as a **win**, with `victory`.
- Boss turns aren't comparable to regular turns — filter `turns.boss_id is null`.
- `left join turn_nodes`, never inner — inner drops zero-node turns.
- Add `game_type = 'solo'` unless you want co-op, which records one row per
  participant.
- Report censored metrics as two numbers: "cleared in 2.3 links, 78% of the time".

The cutoff moved to `0.9.10` on 2026-09-25 — the release that let in new
playtesters — so the trustworthy dataset starts over from their runs. Check a
reply's footer and game count before quoting it.

## Authoring Content

**`assets/game_data/` in the game repo is not authoritative.** It's a fallback
snapshot exported from Supabase. The database is the source of truth, and this bot
is how content gets into it.

For anything with real mechanics (`actions`, `triggers`, `properties` — all
`jsonb`), the `create_*` slash commands are insufficient. Produce a bulk JSON
per the game repo's `skills/content-creation/` contract and upload it with
`/bulk_apply` (one command since 2026-12-02, replacing `/bulk_insert` and
`/bulk_update`). One file has up to three sections, applied in one transaction:
`insert` (new rows by table, never an `id`), `update` (rows by table, each
matched by its numeric `id` only, never by name; partial fields; setting `name`
renames, `new_name` is refused) and `add_to_decks` (`{id, contents}`; a deck
entry gives `content_id`, or `name` only for a row the same file inserts). A new
card, aspect or rite may carry its own `add_to_decks: [deck ids]` instead,
lifted into that section before the call (2026-12-03).
See `docs/CONTENT_PIPELINE.md`.

## What NOT to Do

- Don't add a write command without `require_authorized=True`
- Don't assume a command exists because the code does — check `__init__.py`
- Don't trust an empty result — check which Supabase key is loaded
- Don't quote a `/stats` number as fact — see `docs/ANALYTICS.md` for why
- Don't write content into the game repo's `assets/game_data/` — hand over a
  `/bulk_apply` JSON instead
- Don't undo the daily-update safeguards — claim-before-send, the atomic state
  write, and the catch-everything sweep in `_send_due_channels` each fix a real
  bug, all commented at the site. The sweep looks like swallowing and is not: an
  exception reaching `tasks.Loop` stops the daily report until the process is
  restarted
- Don't reformat whole files over tabs vs spaces; indentation is inconsistent by
  file and history matters more
- Don't change the schema from here — it originates in the game repo's
  `db/migrations/`, and **Turner applies those by hand in the Supabase SQL
  editor**. There is no runner and no migration history, so a file existing
  proves nothing about the database: check the columns, write migrations that
  survive a re-run, and make the bot handle both sides while saying which side
  it is on. See `docs/DB_SCHEMA.md` § How a migration gets applied
- Don't add a taxonomy table back. Elements, card types, attributes and
  deck types live in `azoth_logic/taxonomy.py`, beside the game constants
  they mirror; adding a value is a code change in both repos
- Don't re-add a `/delete_*` command. All four were removed 2026-08-27 —
  `cards`/`aspects`/`rites` have no `archived_at`, so those deletes were
  unrecoverable and also pruned the game's offline snapshot. Retire content
  with `/remove` instead — since 2026-08-28 that also hides it from
  every lookup command; see `docs/COMMANDS.md` § Deletion
- Don't filter `/place`'s item picker to live content. Every other lookup
  is filtered; that one is the only route back for a retired row, and there is
  no `/delete_*` left to undo a mistake
- Don't add a command that puts content in one deck by name. Content goes
  through `/place` or `/bulk_apply`, both held to one pool deck per item
  (`azoth_logic/placement.py`)
- Don't uncomment `/postpone`: `/place deck:Staging` and `/remove` cover
  benching. Don't pin a deck id in new code: `placement.py` finds every deck by
  usage type
- Don't commit `.env`
- Don't add a command without assigning it onto the cog — `test_command_registration.py`
  will fail, and that is the point
- Don't run a render inline on the event loop; use `asyncio.to_thread`
- Don't tell anyone to run `sync_assets` for a missing aspect/rite background —
  those are shader output and it cannot produce them (`missing_asset_hint`)
