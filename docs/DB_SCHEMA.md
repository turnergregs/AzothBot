# Database Schema (Supabase)

Full mirror of the live Supabase schema, plus the domain knowledge a schema dump
can't carry. **Read [Query caveats](#query-caveats) before writing any query
against this data** — several of them turn a query that runs cleanly into a query
that answers the wrong question.

## About this mirror

This file is a **deliberate duplicate** of `docs/DB_SCHEMA.md` in the
[game repo](https://github.com/turnergregs/azoth), so AzothBot is self-contained.
The game repo's copy is the **upstream**: the game writes this data, so schema
changes originate there.

**When the schema changes, both copies must be updated.** There is no automation.
If the two disagree, trust the game repo's copy and fix this one.

Sections marked **[AzothBot]** exist only here — they cover what the *bot* can
see and do, which the game-side copy has no reason to describe.

There is no Supabase CLI in either project and no migration history in the
database. This file, its upstream twin, and the game repo's
[`db/migrations/*.sql`](https://github.com/turnergregs/azoth/blob/main/db/migrations)
are the only record of the schema and how it got that way.

## How a migration gets applied

**By hand, by Turner, pasted into the Supabase SQL editor.** There is no runner,
no CLI, no CI step, and no `schema_migrations` table. A `.sql` file in the game
repo is a *request* to change the schema; the change happens when a human opens
the dashboard and runs it.

Three consequences, and all three have already cost something:

1. **A migration file existing is not evidence it has run.** Check the columns
   before concluding anything from a query — `select *` against the view is the
   fastest test. Two views were written and reviewed on 2026-09-03 while the
   database still held the previous definitions.
2. **AzothBot has to tolerate both sides of every migration**, because the bot
   and the database are deployed by different acts. The established pattern:
   read the new shape when it is present, fall back to the old, and **say in the
   reply** that the answer is incomplete — `stats_format.MIGRATION_NOTE`, and
   the *"`<view>` is not migrated — run `<file>`"* replies on `/stats
   scoreboard` and `/stats draft breakdown`. Naming the file is the point;
   "not migrated" and "no data yet" are different problems with the same
   symptom.
3. **Write migrations so re-running them is safe.** `drop view if exists` then
   `create view`, or `create or replace`, inside `begin`/`commit`. Nobody
   tracks what has been applied, so the only safe assumption is that any file
   may be run again — or run for the first time long after it was written.

> **`events` -> `rites`, applied 2026-09-14.** The game repo's
> `db/migrations/2026-09-14_rename_events_to_rites.sql` renames the `events`
> table to `rites` and the `'event'` type value to `'rite'`, and
> `2026-09-14_riteimages_bucket.sql` adds the `riteimages` bucket. Both were
> applied 2026-09-14, and this file describes the database after them.
> Which side the live database is on is whatever `azoth_logic/rite_schema.py`
> detects: the bot prints `Rites schema: before/after the rename` on startup and
> on every change of side.

---

## [AzothBot] Which key you are holding

**This determines what the bot can see, and getting it wrong fails silently.**

| Key | Where it's used | What it can do |
|---|---|---|
| **service_role** | The deployed bot, on a teammate's machine | Full read/write on everything. **Bypasses RLS entirely.** |
| **anon** | Whatever a local `.env` happens to hold; also shipped inside the game binary | A subset of content tables, plus `games` / `drafts` / `draft_items` / `boss_fights` / `players`. Nothing else |

### The silent failure

The turn-grain tables (`turns`, `turn_nodes`, `levelups`) are **INSERT-only for
anon by design** — see [RLS posture](#rls-posture). PostgREST does not reject a
`select` against them. It applies the RLS predicate, matches nothing, and returns
**HTTP 200 with an empty array**.

`fetch_all()` then returns `[]`, exactly as it would for a genuinely empty table.
So with an anon key:

```
/stats  →  "❌ No data available."
```

…which is indistinguishable from "there is no data yet".

Three distinct causes (the first two verified 2026-08-26, see
[RLS posture](#rls-posture)):

| Cause | Tables |
|---|---|
| **INSERT-only policy** — anon may write, never read | `turns`, `turn_nodes`, `levelups`, `reports` |
| **RLS enabled with no policy at all** — deny-all | `rituals` |
| **`security_invoker` view, granted to `service_role` only** (2026-08-31) | `turn_clearing_view`, `player_act_view`, `player_info_view`, `turn_scoreboard_view` |

That third row is new, and it is the *fix* for a hole rather than a design
choice: those views read `turns` with no invoker flag and a `select` grant to
anon, so they ran as their owner and handed out the rows the INSERT-only policy
withholds — `turn_clearing_view` at one row per turn. Closing it means anon
cannot read them either, which is why they are guarded here.

`player_info_view` is the one that would have degraded to a **wrong answer**
rather than a missing one: `/stats player` replies "No stats found for X" on an
empty result, which reads as a player who has never played.

The six taxonomy tables that used to fill that second row — `card_attributes`,
`card_elements`, `card_types`, `deck_types`, `deck_content_types`,
`deck_usage_types` — were **dropped 2026-08-27**. Their vocabularies live in
`azoth_logic/taxonomy.py`. `rituals` and the retired second content table are
deliberately kept: nothing reads them, but they hold content worth referencing.

`macros` is the exception that proves the rule: it has a public read policy and
still returns nothing, so it is genuinely empty.

**If a query returns nothing, check which key you are holding before concluding
anything about the data.**

### Consequences for the bot

- **RLS is not a safety net here.** With the service key, the only thing
  preventing a guild member from deleting production content is
  `require_authorized` in `safe_interaction`. See
  [ARCHITECTURE.md](ARCHITECTURE.md#safe_interaction).
- **The bot can read the turn-grain tables in production.** Anything in the
  worked examples below is available to `/stats` — none of it is used yet.
- **Local analytics work needs the service key**, or it will look like the
  dataset is empty.

---

## [AzothBot] Views

The `/stats` commands do not query tables. They query **views**. There are nine
in `public`; AzothBot uses eight of them.

All nine were captured into version control on 2026-08-26 at
`db/migrations/2026-08-26_capture_existing_views.sql` in the game repo, recorded
verbatim with their defects annotated but not fixed.

| View | Rows | Columns |
|---|---|---|
| `player_info_view` | ~108 | `player`, `game_count`, `avg/max` × `turns`/`act`/`level`/`combo`, `most_drafted`, `most_picked_hero` |
| `player_activity_view` | ~13 | `player`, `game_count`, `hours_played`, `highest_combo`, `max_ritual` (2026-09-28) |
| `player_run_view` | — | One row per solo run at the cutoff: `player`, `hero`, `ritual`, `furthest_act` (survives abandonment), `cleared` (`run_cleared()`), `result`, `started_at`. **service_role only.** Added 2026-09-28 |
| `player_summary_view` | ~15 | One row per player at the cutoff: `player`, `cohort`, `runs`, `max_ritual`, `run_sec` (games; `run_sec` is summed `elapsed_sec`, idle included), `custom_run_sec`, `codex_sec`, `art_sec` (engagement_spans active time; NULL before a tracked build), `actions` (jsonb), `last_seen`. **service_role only.** Added 2026-09-28 |
| `breakdown_view` | ~100 | Per (`dimension` hero/ritual/version, `grp`, `cohort`, `furthest_act`): `runs`, `cleared`, `regular_turns`, `regular_skips`, `regular_links`, `regular_activations`, `boss_turns`, `boss_activations`. Counts only. **service_role only.** Added 2026-09-28 |
| `draft_offer_view` | ~40 | Per (`dimension` type/element/valence/embellished/kind, `bucket`, `cohort`): `offered`, `picked`. Uncensored. **service_role only.** Added 2026-09-29 |
| `draft_item_offer_view` | ~500 | Per (`item_type`, `item_id`, `item_name`, `cohort`): `offered`, `picked`. Uncensored. **service_role only.** Added 2026-09-29 |
| `boss_split_view` | — | Per (`boss_id`, `boss`, `act`, `dimension` version/ritual/hero, `grp`, `cohort`): `wins`, `finished`; `act_wins` / `act_finished` are every boss at that act in the same group and cohort, **this boss included**. **service_role only.** Added 2026-09-29 |
| `draft_item_split_view` | — | Per (`item_type`, `item_id`, `item_name`, `dimension` version/ritual/hero, `grp`, `cohort`): `offered`, `picked`; `type_offered` / `type_picked` are every item of that type in the group, **this one included**. **service_role only.** Added 2026-09-29 |
| `hero_split_view` | — | Per (`hero_id`, `hero`, `dimension` version/ritual, `grp`, `cohort`): `runs`, `cleared` (beat act 3); `all_runs` / `all_cleared` are every hero in the group, **this one included**. **service_role only.** Added 2026-09-29 |
| `leaderboard_best_view` | ~40 | Each player's best run per hero: `player`, `cohort`, `hero`, `combo`, `combo_numeric`, `ritual`, `act` (furthest), `started_at`. **service_role only.** Added 2026-09-29 |
| `boss_fight_view` | ~40 | Per (`boss`, `cohort`): `act`, `fights`, `wins`, `losses`, `unfinished` (player wins and losses; solo, cutoff, no restarts). An unfought live boss is one `cohort` NULL zero row. **service_role only.** Added 2026-09-28 |
| `player_cohort_view` | ~200 | `player_uuid`, `cohort`: `developer` (`players.developer`), `veteran` (a game below the cutoff) or `new`. Added 2026-09-28 |
| `active_players_view` | ~184 | `name` (autocomplete source) |
| `turn_clearing_view` | — | One row per regular turn with patterns to solve: `clear_index`, `links_before/after`, `seconds_before/after`. NULL `clear_index` = never cleared, kept so the denominator survives |
| `turn_scoreboard_view` | — | One row per (`act`, `axis`) plus an `act IS NULL` rollup per axis: `turns_sampled`, `avg_count`, `avg_threshold`, `times_hit`, `hit_rate`, `times_won`, `won_rate`, `avg_life_when_won`. Added 2026-08-31; surfaced by `/stats scoreboard`. **Do not `sum(turns_sampled)`** — each turn appears once per axis plus once in the rollup |
| `draft_deck_view` | 1 | `deck_name`, `cards`, `aspects`, plus `element_counts` and `valence_counts` — **jsonb histograms** keyed by the value, valence-less cards under `none`, elementless ones under `catalyst` (2026-09-03; they replace `anima`/`blood`/`sol`/`combo` and `1v`–`6v`, which could not report a value that had no column — four cards above valence 6 and 24 with none were counted by nothing). `cards`/`aspects` cover base, non-archived `usage_type = 'draft'` decks. **Rites are counted separately** as `rite_templates` + `rite_weight_counts` (jsonb, weight → templates carrying it): they are drawn WITH REPLACEMENT into ~`floor(0.7·pool/6.3)` injected slots, so they are templates rather than pool members and must never be added into `cards`. Surfaced by `/stats draft composition` |
| `decks_with_contents` | — | **Not used by AzothBot.** Deck rows with contents inlined as JSON; consumed by the game / Codex editor. Since 2026-12-02 its `updated_at` is the newest of the deck's own and every card, aspect and rite it holds (`2026-12-02_decks_content_updated_at.sql`), so an edit to a card by any command refreshes the game's cached copy of every deck holding it |

**Dropped 2026-09-29** (`2026-09-29_drop_retired_stats_views.sql` in the game repo), unread once the reports were redrawn as images: `run_act_view`, `hero_info_view`, `version_info_view`, `ritual_info_view`, `hero_ritual_view`, `player_turn_habits_view`, `player_link_view`, `player_act_view`, `player_engagement_view`, `player_engagement_actions_view`, `draft_dimension_rates_view`, `draft_embellishment_rates_view`, `draft_rates_view`, `leaderboard_view`. Each definition is still in the migration that created it.

**They predate the turn-grain schema and violate several caveats below** — every
one that touches `games` averages a `text` BigNum combo (caveat 7), none filters
`result` or `game_type`, and `draft_rates_view` computes no rate at all. Per-view
defects are annotated in the capture migration and summarised in
[ANALYTICS.md](ANALYTICS.md).

### The version filter is better than this document's advice

Five of them filter with a **numeric** encoding rather than a string compare:

```sql
  split_part(version,'.',1)::int * 1000000
+ split_part(version,'.',2)::int * 1000
+ split_part(version,'.',3)::int  >= 6007        -- i.e. >= 0.6.7
```

That already solves the `0.10.0`-sorts-below-`0.9.0` problem this document warns
about under **The analytics cutoff** above. Two real
problems remain: the **threshold is stale** (`6007` should be `9000`), and
`split_part('0.6','.',3)` returns `''`, which **raises** on `::integer` — a
two-component version string takes these views down. NULL versions are safe;
NULL propagates and the row is excluded.

### Only the turn-grain views set `security_invoker`

`reloptions` is NULL on the rest, so each runs with its **owner's** privileges
and **bypasses RLS** on the tables beneath it. Both directions matter:

- It is the mechanism for serving aggregates to a restricted role without
  exposing rows.
- **A view over `turns`, `turn_nodes`, `levelups` or `reports` silently becomes
  anon-readable**, defeating the INSERT-only policy those tables rely on. Set
  `security_invoker = true` on any new view over them unless that exposure is
  intended.

**Three views were doing exactly that until 2026-08-31**, when the game repo's
`db/migrations/2026-08-31_turn_view_rls.sql` flipped the flag on
`turn_clearing_view`, `player_act_view` and `player_info_view` and dropped their
anon grants. `turn_scoreboard_view` was built with it. Nothing changed for the
bot, which reads with the service key.

They had to move together: `player_info_view` and `player_act_view` select *from*
`turn_clearing_view`, and a definer view reading an invoker view resolves the
inner one against the outer view's owner — so flipping only the inner view leaves
the exposure open through the outer two while looking fixed.

---

## [AzothBot] Functions

| Function | Purpose |
|---|---|
| `version_key(text)` | Numeric sort key for a dotted version string; NULL if unparseable. `0.9.10` → `9010` |
| `analytics_cutoff()` | The cutoff in one place — currently `9010` (`0.9.10`, raised 2026-09-25). Bump this, not seven WHERE clauses |
| `combo_numeric(text)` | Safe numeric read of the BigNum-backed combo column; NULL rather than an error |
| `run_cleared(uuid)` | True when the run beat the **act 3 boss** — the milestone that grants the next ritual. Independent of how the run ended, so a run that cleared act 3 and died in act 4 is still cleared |
| `bulk_apply(jsonb)` | **All-or-nothing bulk insert / update / add-to-decks for AzothBot** (one argument since 2026-12-02). See below |

### `bulk_apply(payload jsonb)`

Added 2026-08-27 (`db/migrations/2026-08-27_bulk_apply_transactional.sql`) as
`bulk_apply(payload, mode)`, one mode per call. **Replaced 2026-12-02**
(`db/migrations/2026-12-02_bulk_apply_one_file.sql`, which drops the
two-argument function) by `bulk_apply(payload)`, behind the single
`/bulk_apply` command: one payload of up to three sections, `insert`
(`{table: [rows]}`, never an `id`), `update` (`{table: [{id, ...columns}]}`,
matched by `id` only, never by name; `name` is an ordinary column, `new_name`
refused, a record of only `id` refused) and `add_to_decks` (`[{id, contents}]`,
or `{name, contents}` for a deck the same payload inserts), applied in that
order as one statement, so a rejected record anywhere rolls every record back.
A deck entry gives `content_id`, or `name` only for a row the same payload
inserts; existing rows are never looked up by name. Every deck whose contents
the payload changes has its `updated_at` stamped. Returns
`[{section, table, index, id, name, before, after}]` (`before` null except on an
update; an `add_to_decks` record's `after` is
`{id, name, added: [{content_type, content_id, name}]}`); the bot builds its
report from those, per `section`.

Three things about it that are load-bearing:

- **`security invoker`, deliberately.** It takes a table name and builds dynamic
  SQL from it. As `security definer` it would be a write-anything endpoint for
  every role that can reach PostgREST. EXECUTE is also revoked from `anon` and
  `authenticated` and granted only to `service_role`.
- **Table names are checked against a fixed allowlist** inside the function —
  content tables only, no analytics tables. The allowlist lives *only* here; the
  bot deliberately does not keep a copy to drift against. It names `rites`
  (`events` before the rename migration, which rewrites it), so a
  `/bulk_apply` payload keys Rites as `"rites"`.
- **Only the columns present in each record are written.** The obvious
  formulation (`insert … select * from jsonb_populate_record(null::t, rec)`)
  names every column, so anything absent from the payload would be set to NULL
  instead of taking its default — `id` and `created_at` included.

Verified by `db/tests/bulk_apply_test.sql` against a throwaway Postgres, not by
the bot's pytest suite. Changing the function without running that script is
untested.

## Conventions

- Primary keys are `id bigint generated by default as identity`.
- **Children reference a business key, not the parent's `id`.** `games(uuid)`, `drafts(uuid)`, `turns(uuid)`. The uuid is generated client-side with `gen_random_uuid()` as a column-default fallback, so the client can build a whole payload offline without reading anything back.
- Analytics tables also carry a **second** unique constraint derived from game state (`turns_game_turn_key`, etc.) purely for idempotency — see [Re-flush safety](#re-flush-safety).
- The turn-grain chain is `ON DELETE CASCADE` (2026-08-26), so deleting a `games` row takes its turns, nodes and level-ups with it. `drafts`/`draft_items` and `boss_fights` are deliberately not cascaded — legacy paths, left alone.
- All integer measures are `bigint`. Booleans are real booleans.
- `created_at timestamptz not null default now()` on essentially every table.
- Content payloads (actions, triggers, properties, timelines) are `jsonb`. Boss
  stats are plain columns since 2026-09-24 (`hp`, `damage`, `timeline_1p`..`timeline_4p`, …);
  `bosses.visuals` is derived from them by trigger and a bulk payload that writes
  it is refused. The game repo's `docs/DB_SCHEMA.md` § Changes has the details.

## Regenerating

Run these in the Supabase SQL editor and update the tables below — **in both
copies of this file**.

```sql
-- columns
select table_name, column_name, data_type, is_nullable, column_default
from information_schema.columns
where table_schema = 'public' order by table_name, ordinal_position;

-- constraints
select conrelid::regclass::text as table_name, conname, pg_get_constraintdef(oid) as definition
from pg_constraint where connamespace = 'public'::regnamespace order by 1, 2;

-- RLS policies
select tablename, policyname, roles, cmd, qual, with_check
from pg_policies where schemaname = 'public' order by tablename, policyname;

-- views
select table_name, view_definition
from information_schema.views where table_schema = 'public' order by table_name;

-- sizes
select relname, n_live_tup as approx_rows, pg_size_pretty(pg_total_relation_size(relid)) as total
from pg_stat_user_tables order by pg_total_relation_size(relid) desc;
```

## Not captured here

- **Postgres functions.** At least one exists and the game depends on it: `get_player_uuid_from_id`, called via `rpc/`. The introspection queries only cover tables.
- **Content table columns.** `custom_actions`, `custom_properties`, `decks`, `rites` (`events` before the rename migration), `heroes`, `macros`, `rituals` exist with PKs and `created_by → players(id)` FKs, but their columns haven't been pulled. Fill in when needed. **This is the gap that matters most for AzothBot**, since the content CRUD commands write to exactly these tables.

---

## ⚑ The analytics cutoff is `0.9.10`

**Game version `0.9.10` is the current cutoff** — raised from `0.9.0` on
2026-09-25. `0.9.10` is the release that opened the game to new playtesters,
and the cutoff tracks it so `/stats` describes their play rather than pooling it
with developer runs on earlier builds. Expect thin or empty replies until they
have played. (The previous bump, `0.8.2` → `0.9.0` on 2026-08-28, cost 17 of
19 games.)

`0.8.2` remains the floor below which the data is not merely older but *wrong*:

- **`0.8.0`** introduced `turns`, `turn_nodes` and `levelups`, fixed
  `games.ritual` and froze `boss_fights` — but its rollout took several rounds
  of fixes, so its rows are debugging debris: runs with no turn rows, runs
  missing their nodes, runs missing their final turn, and phantom `games` rows
  from runs nobody actually played.
- **`0.8.1`** delivered reliably, but folded **Ascender's Bane into the ordinary
  pattern counts** — see [Ascender's Bane](#ascenders-bane). On any
  Ritual 5+ run its pattern metrics are unusable, and cannot be repaired: the
  two populations were never recorded apart.

Filter every analytics query with:

```sql
where version_key(g.version) >= analytics_cutoff()
```

Everything before `0.8.2` is a different dataset: no turn rows at all, `ritual`
reading 0 on all non-restart runs, `result` NULL on ~67% of rows, and a
population dominated by developer testing (median `turns_played` of 1). Pooling
across the boundary produces confident nonsense.

`version` is a `text` column, so a bare `>=` is a lexicographic compare. That is
correct through `0.9.x` but breaks at `0.10.0`, which sorts *below* `0.9.0` — and
the current cutoff sits one minor release away from that trap.

**In SQL, use the helpers instead** (added 2026-08-26):

```sql
where version_key(g.version) >= analytics_cutoff()
```

---

# The game model, in one paragraph

Azoth runs on a **three-then-one cadence**: three regular turns of setup, where
you're dealt two new patterns per turn and solve them to earn drafts, then a
fourth turn that is the act boss. **A boss fight IS one turn** — it doesn't end
until the player or the boss dies. Boss turns differ structurally: the bin
reshuffles into the deck instead of letting you overdraw, damage flows both ways
(weapon cards out, boss attacks in), and the end-turn button becomes a *skip*
that spends one timeline node to redraw your hand. Beating the boss advances
the act. Everything in the analytics schema follows from that shape.

---

## How the analytics tables join

```
games ──< turns ──< turn_nodes ──< levelups
  │         │            │
  │         │            └── levelups also FKs (turn_uuid, node_index)
  │         │
  │         └── turns.game_uuid  → games(uuid)      [ON DELETE CASCADE]
  │             turn_nodes.turn_uuid → turns(uuid)  [ON DELETE CASCADE]
  │             levelups.turn_uuid   → turns(uuid)  [ON DELETE CASCADE]
  │
  ├──< drafts ──< draft_items        (legacy, still written)
  └──< boss_fights                   (FROZEN — no longer written)
```

**Children join on the parent's business key, never its `id`:**

```sql
join turns      t on t.game_uuid = g.uuid      -- games.uuid,  not games.id
join turn_nodes n on n.turn_uuid = t.uuid      -- turns.uuid,  not turns.id
join levelups   l on l.turn_uuid = t.uuid
```

Deleting a `games` row now cascades through all three turn-grain tables.

## Writing a query: start here

A checklist that covers most mistakes. Details for each are in
[Query caveats](#query-caveats).

1. **Filter `version_key(g.version) >= analytics_cutoff()`.** Always. Earlier
   rows are a different dataset, not older data. The helpers avoid the
   lexicographic trap that breaks a bare `>= '0.9.0'` at `0.10.0`.
2. **Decide regular vs boss turns.** `t.boss_id is null` for regular. They are
   not comparable — a boss turn runs until someone dies and holds many times
   the nodes.
3. **`left join turn_nodes`, never inner.** An inner join silently drops
   zero-node turns, which is exactly the bias the `turns` table exists to
   prevent.
4. **Add `g.game_type = 'solo'`** unless you specifically want co-op. Each
   participant records the same session, so co-op multiplies every turn-grain
   row.
5. **Never `avg()` a combo.** Use `turn_nodes.combo_log10`. (The `/stats` views
   average `log10(games.highest_combo)` instead — same quantity, and it works
   before turn rows are plentiful.)
6. **Report censored metrics as two numbers.** "Cleared in 2.3 links, 78% of
   the time" — never the mean alone.
7. **Don't filter on `result` for turn-grain questions.** An abandoned run's
   completed turns are perfectly good data; only its outcome is unknown.

## Analytics tables

### `games` — one row per completed run

| Column | Type | Notes |
|---|---|---|
| `id` | bigint | PK |
| `uuid` | uuid | UNIQUE. **Nullable**, despite being what every child FKs to. |
| `player_uuid` | uuid NOT NULL | → `players(uuid)` |
| `starting_hero` / `starter_deck` | bigint | → `heroes(id)` / `decks(id)` |
| `started_at` | timestamptz | True run start, preserved across save/load. Reliable — NULL on no row since id 6000 |
| `finished_at` | timestamptz | Run end **only since 2026-09-08**. Before that nothing wrote it and it held the run's OPEN time — see [caveat 14](#query-caveats) |
| `elapsed_sec` | bigint | |
| `turns_played`, `act_reached`, `level_reached`, `deck_size` | bigint | Aggregates of series now held in `turns` |
| `highest_combo` | **text** | Whole digits, or E notation from a trillion up (game builds after 2026-12-27). Not numerically aggregatable. |
| `hero_activations` | bigint | |
| `created_at` | timestamptz NOT NULL | Insert time. `open_run` writes the row on the run's **first save**, so this is roughly run start |
| `result` | text | `death` / `patterned` / `no_boss_key` / `victory` / `restart`. NULL on legacy rows. |
| `ritual` | bigint NOT NULL default 0 | Unreliable before 2026-08-25 |
| `ascenders_bane_count` | bigint | Run contained the Bane, solved or not. Observed from the cards, not derived from `ritual`. Pair with `turn_nodes.banes_purged` — see [Ascender's Bane](#ascenders-bane) |
| `game_type` | text NOT NULL | CHECK: `solo` / `coop` / `pvp` |
| `shared_run_id` | text | Ties co-op participants; NULL for solo |
| `version` | text | **The standard analytics filter.** |

#### Planned deprecations on `games`

Five columns become derivable once turn rows are trusted, and the intent is to
stop writing them and eventually drop them. **Not yet** — see the sequence below.

| `games` column | Derivation |
|---|---|
| `hero_activations` | `sum(turns.hero_activations)` |
| `act_reached` | `max(turns.act)` |
| `turns_played` | `count(turns)` |
| `level_reached` | `max(levelups.level_before + cardinality(levelups.chosen))` |
| `highest_combo` | `max(turn_nodes.combo_log10)` — **in log space** |

Two that are *not* derivable and stay: `deck_size` and `elapsed_sec`.

`deck_size` is close — `turns.starting_deck_size` is measured on the same
consolidated basis (deck + hand + bin + exhaust, tokens excluded), so the last
turn's value is nearly the final total. But it misses whatever was drafted
during that last turn, and the final `reset_deck()` also folds in `board`. Near
enough to sanity-check against, not near enough to replace.

`elapsed_sec` can't come from `sum(turns.elapsed_sec)` — turn times don't cover
drafts, boss rewards, or act screens.

**Sequence — do not skip the validation step.** Dropping a column whose
replacement turns out to be wrong is unrecoverable on this plan.

1. **Now:** write both. Turn rows have to prove they land reliably first.
2. **After a few weeks of real data:** validate. Per run, compare each `games`
   column against its derivation and confirm they agree:
   ```sql
   select count(*) filter (where g.act_reached is distinct from d.act_reached) as act_mismatches,
          count(*) filter (where g.hero_activations is distinct from d.hero_acts) as hero_mismatches
   from games g
   join (select game_uuid, max(act) as act_reached, sum(hero_activations) as hero_acts
         from turns group by game_uuid) d on d.game_uuid = g.uuid
   where version_key(g.version) >= analytics_cutoff();
   ```
   Non-zero mismatches mean turn rows are being lost, not that the derivation is
   wrong — investigate before proceeding.
3. **Then:** stop writing them, and record the version that stopped here.
4. **Later:** drop the columns.

**Keep `turns_played` permanently**, even though it's derivable. It's the
cheapest possible data-loss canary: when `games.turns_played != count(turns)`,
you know a flush was dropped. Deliberate redundancy at run grain, one column, and
it's the only way to detect silent loss in the per-act flush.

Note the `highest_combo` trade: the derived value is log10, so the exact digits
are gone. That's fine for analytics — and the exact peak is still kept locally by
`RunHistoryManager` — but say so out loud before dropping the text column.

### `turns` — one row per turn

The denominator table. Turns with zero nodes exist here, which is what makes
"average links per turn" honest.

| Column | Notes |
|---|---|
| `uuid` | What `turn_nodes` and `levelups` reference |
| `game_uuid`, `turn_index`, `act` | |
| `boss_id` → `bosses(id)` | **NULL = regular turn.** Doubles as the boss-turn flag |
| `boss_result` | `win` / `loss`, NULL on regular turns |
| `started_at`, `elapsed_sec` | Real turn time — **not** `created_at` |
| `starting_life`, `starting_level`, `starting_power` | Snapshot |
| `starting_deck_size` | The **whole run deck** — deck + hand + bin + exhaust, tokens excluded. Not the `deck` zone, which mid-turn measures draw progress rather than deck size. Same basis as `games.deck_size` |
| `starting_patterns` | **Unsolved recurring patterns across deck + hand + bin + exhaust.** *Not* "patterns dealt this turn" (always 2), and **excludes Ascender's Bane** |
| `hero_activations` | |
| `created_at` | Insert time, **not** turn time — batched flushing means it can be minutes later |

**The snapshot is taken in `start_turn()`, immediately after
`settle_hand_size()`** — not at `handle_turn_start()`. By then
`create_patterns()` has dealt the turn's new patterns, `draw_opener()` has
filled the hand, and turn-start triggers have drawn on top. Anything sampled
earlier describes a state no player ever saw.

#### Ascender's Bane

**The Bane is excluded from every `patterns_*` column.** Its lifecycle is
recorded by one boolean: `turn_nodes.banes_purged`, on the single node that
solved it.

It appears at **Ritual 5+**, is injected once at run start, and is designed to
survive until act 3 or 4 — whereas regular patterns arrive two per turn and are
meant to be solved within a turn or two. Folded together it put a permanent
floor under everything:

```
turn 1   starting_patterns 3   lowest_unsolved 1     (2 regular + Bane)
turn 5   starting_patterns 3   lowest_unsolved 2     (Bane + carried debt)
```

so `patterns_after = 0` was unreachable by construction, and "links to clear all
patterns" honestly reported **zero cleared turns out of six** — a correct query
over an incoherent metric.

They're also two different questions. The recurring load is the per-turn pacing
dial. The Bane is the **act 4 → 5 gate**: purging it grants `boss_key`, and a run
that never clears it ends in `no_boss_key` however well it otherwise went. So
`banes_purged` is a signal in its own right — it marks the exact link that opened
the gate.

Identity is the card's **name**, via `PatternManager.FINAL_PATTERN_NAME` — the
same constant used to name it at creation. No analytics-only field was added to
the card's data.

**The card is called The Final Pattern as of 2026-09-14, and the game's GDScript
followed on 2026-09-15** — `FINAL_PATTERN_NAME`, `is_final_pattern()`,
`count_final_patterns()`, and the rung 5 ritual effect string (`final_pattern`,
read from `rituals.json`, never the DB). **These columns did not, and will not:**
renaming them would reject every row from a client still sending the old keys,
for no change anyone can see. So every query on this page is unaffected:
`ascenders_bane_count` and `banes_purged` are still spelled exactly as they were
on 2026-08-26.

Because identity is the display name, `PatternManager.FINAL_PATTERN_NAMES`
carries both spellings and `CardLogic.is_final_pattern()` matches either — a run
saved mid-flight before the rename still counts.

**Which runs even had a Bane?** `banes_purged` records an event, and an event
cannot record a non-event — so the two directions aren't symmetric:

- A `banes_purged` row **proves** one existed.
- **No** `banes_purged` row proves nothing. It means either "Ritual 5+, never
  solved it" or "no Bane at all" — opposite findings, and the first is the whole
  `no_boss_key` story.

**`games.ascenders_bane_count`** is the run-invariant half. Together they give
three unambiguous states:

| `ascenders_bane_count` | `banes_purged` row | Meaning |
|---|---|---|
| `0` | — | No Bane in this run |
| `> 0` | none | Had one, **never solved it** → the `no_boss_key` population |
| `> 0` | matching total | Solved, at those exact nodes |

**When it's captured:** with the run's first `games` write (`open_run`, on the
first save). The Bane is in the deck well before then —
`RitualManager.apply_ritual_effects()` runs in `main.gd::_ready()`, before
`start_game()` — and `save_requested` fires *before* a link resolves, so no
purge can precede it.

`open_run` also runs on resume, and it upserts, so it recounts and overwrites.
That's safe only because purged cards go to `trash`, `trash` is a configured
zone, and `CardZones.get_save_data()` persists every zone — so a Bane solved
before the reload is still found. `count_final_patterns()` scanning `trash` is
load-bearing here, not merely defensive: without it, resuming a run would
silently reset the count to 0.

It's **observed, not derived**. `ritual >= 5` would work today — the card comes
from ritual 5 (`assets/game_data/rituals/rituals.json` in the game repo, `effect:
"final_pattern"`) and `RitualManager.apply_ritual_effects` applies every ritual
from 1 up to the player's level, so effects are cumulative. But that rule lives
in a content file, and if the card is ever granted another way every historical
query built on the ritual level becomes silently wrong.
`CardLogic.count_final_patterns()` looks for the card instead, scanning
`trash` so the answer stays true after it's purged.

**Is the gate still shut on a given turn?** Derived, not stored — outstanding
from turn 1 until the node that purges it:

```sql
select t.turn_index,
       g.ritual >= 5
         and not exists (
           select 1 from turn_nodes n2
           join turns t2 on t2.uuid = n2.turn_uuid
           where t2.game_uuid = t.game_uuid
             and n2.banes_purged > 0
             and t2.turn_index <= t.turn_index
         ) as bane_outstanding
from turns t
join games g on g.uuid = t.game_uuid
where g.uuid = '<run uuid>'
order by t.turn_index;
```

A run with no `banes_purged` row anywhere and `ritual >= 5` never opened the
gate — those are the `no_boss_key` endings.

**When does the gate open?**

```sql
select g.ritual, t.act, t.turn_index, n.node_index
from turn_nodes n
join turns t on t.uuid = n.turn_uuid
join games g on g.uuid = t.game_uuid
where n.banes_purged > 0 and version_key(g.version) >= analytics_cutoff()
order by t.act, t.turn_index;
```

Compare against runs ending in `no_boss_key` — those are the ones where it never
opened.

### `turn_nodes` — one row per timeline node

A node is one slot on the turn timeline, consumed by a **link** or a **skip**.
Both advance the boss timeline, so "links played" and "nodes consumed" are
different numbers.

| Column | Notes |
|---|---|
| `turn_uuid`, `node_index`, `kind` | `kind` is `link` \| `skip` |
| `link_types`, `link_size`, `combo_log10` | NULL on skips |
| `patterns_before`, `patterns_after` | Unsolved **recurring** patterns: deck + hand + bin + exhaust. Bane excluded |
| `patterns_purged` | **Not** `before - after` — cards can *create* patterns mid-turn |
| `patterns_in_hand` | Recorded **after** the node. Separates "couldn't solve them" from "never drew them" |
| `banes_purged` | bigint — this node solved Ascender's Bane, i.e. opened the act 4 → 5 gate. Excluded from `patterns_purged` |
| `boss_attack`, `blocked`, `damage_dealt`, `damage_received` | NULL on regular turns — NULL means "not applicable", not zero |
| `started_at` | Node time. `created_at` is insert time |

Boss attacks land **on** nodes — every attack coincides with a link or a skip.
That's why attack/block/damage live here: fight totals are `sum()` over nodes,
but the *timing* only exists at this grain.

**`patterns_after` must be read after the queue drains.** `link_resolved` fires
at [card_manager.gd:646](https://github.com/turnergregs/azoth/blob/main/scripts/managers/card_manager.gd#L646) *before* the
queue is idle — purges applied, replacement draws pending. Counting there gives
half-settled numbers that look plausible and aren't. The correct point is after
the second `queue_idle` await, just before `discard_to_hand_size()`.

### `levelups` — one row per level-up pack

A link crossing thresholds pays out N level-ups at once; the player picks N
rewards from a pack of X (`cards_shown(N)`: 1→3, 2→5, 3→7, 5→10, 10→19).

| Column | Notes |
|---|---|
| `turn_uuid`, `node_index` | → `turn_nodes`. One pack per node |
| `level_before` | |
| `options` | Reward names **offered** — the denominator for pick rate |
| `chosen` | Reward names **taken** |

Twelve rewards. **Rare**: Hero, Grasp, Form, Mind, Adept. **Common**: Life,
Sight, Power, Luck, Growth, Cure, Craft. The pool is filtered by
`available_rewards()` before the draw (in practice only Hero ever exhausts), so
`options` records what run state made available, not just what luck dealt.

### `boss_fights` — **FROZEN 2026-08-25**

888 historical rows, no longer written to. Superseded by `turns.boss_id` /
`turns.boss_result` plus the boss columns on `turn_nodes`.

Most of it was turn-grain data summed prematurely: `links_played`, `attacks`,
`blocks`, `skips`, `hero_activations`, `damage_dealt`, `damage_received` are all
per-node quantities, and `starting_/ending_level`, `starting_/ending_power`, and
the timestamps are just series sampled at the fight's edges.

**Boss-fight history breaks into two eras at 2026-08-25.** A query spanning both
needs a UNION. Given the pre-cutoff rows are almost entirely developer testing,
this rarely matters.

### `drafts` / `draft_items`

`drafts` (`uuid`, `game_uuid`, `turn`, `act`, `available_drafts`, `pack_size`)
with `draft_items` (`draft_uuid`, `item_type`, `item_id`, `picked`, `reserved`,
`embellished`, `upgraded`, `attribute`, `enhancement`). `item_type` is
`card`/`aspect`/`rite`; the rename migration backfills history from `event`, as
it does `deck_contents.content_type`,
at ~6 rows per draft, matching `draft_window_size`.

Measured at ~4.7 `draft_items` rows and 0.5 kB per run. An earlier plan to
collapse these into arrays was **abandoned** — it would have saved fractions of
a kilobyte.

#### `reserved` is frozen (2026-09-04)

The draft reserve mechanic was removed from the game, so the client no longer
sends this field and every row from 2026-09-04 on carries **NULL**. It was kept
rather than dropped for the 510 true rows in 0.5/0.6, when the feature was
reachable — the same call `boss_fights` got.

⚠️ **NULL, `false` and `true` are three states, not two.** NULL is "not
applicable, the mechanic is gone"; `false` is "was offered and not held", a real
observation from an era when holding was possible. Do not `coalesce` them.

It had already been dead for three minor versions before removal — 1.72% of
28,938 offers in `0.6` across 27 distinct players, then **0 across 3,162
offers** in `0.7`–`0.9`, because the Retain-draft-cards button's container is
`visible = false` in `hud.tscn` and nothing ever showed it.

`draft_rates_view` still computes `times_reserved` and `reserve_rate`. Above the
cutoff both are now structurally 0, which reads as "nobody reserves" rather than
"the mechanic is gone"; dropping them is left for the next migration that
touches that view. AzothBot displays neither.

#### The four embellishment columns (2026-09-04)

A drafted card can arrive already upgraded, carrying a random attribute, or
wearing an enhancement — rolled per card off the **Craft** curve, which the
player raises with a level-up reward. Before these columns nothing recorded it,
so every card-level draft stat blends bare Invoke with Invoke+Glass at whatever
mix that run reached. **P(the drafted card carries something) runs 7.3% at
Craft 0 to 57.8% at Craft 3**, so the blend tracks how deep the run got — it
correlates with hero, act and skill rather than averaging out.

⚠️ **`embellished` is nullable and NULL is not `false`.** NULL means the row was
written by a client predating the feature; `false` means recorded,
and it carried nothing. The columns were added with **no default** precisely so
history is not backfilled with a claim we cannot make. Filter
`embellished is not null` to get the recorded era — this is deliberately legible
from the table rather than requiring a version cutoff.

⚠️ **`attribute` / `enhancement` are what the ROLL applied, not what the card
wears.** A card that *prints* an attribute or an enhancement is skipped by the
roll rather than overwritten, and the Augury event upgrades whole packs
independently of `upgraded`. Reading the card's own `properties` / `enhancements`
back would credit Craft with cards it never touched.

`false` / NULL on every aspect and rite row, which are logged through the same
path and can never be embellished.

Reported by `draft_embellishment_rates_view`.

### `players`

`id`, `name`, `created_at`, `updated_at`, `uuid`. No email or PII beyond a
display name.

### `reports`

Written by the game (`report_popup.gd` for manual reports, `ReportManager` for
crashes). INSERT-only for anon. Columns pulled 2026-09-25:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint | PK. `/live_reports` uses it as a per-channel watermark (`/daily_reports` did until 2026-10-07) |
| `player_uuid` | uuid | → `players(uuid)` |
| `report_type` | text | `crash` (automatic, numerous) or a manual type — `bug`, `feature_request`, `content_idea`, … |
| `category` | text | The popup's dropdown value, e.g. `Bug Report`, `Feature Request`, `Vision`, `General Suggestion` |
| `description` | text | The player's free text |
| `contact_info` | text | Optional, player-entered |
| `game_version` | text | |
| `game_state` | text | |
| `os_info` | text | |
| `error_message` | text | Mostly crashes |
| `event_log` | jsonb | |
| `extra_context` | jsonb | |
| `created_at` | timestamptz | |

---

## Re-flush safety

Stats are flushed per act, not once at run end, so a save/reload can re-send
turns that already landed. Two mechanisms guard this:

1. **`turns_game_turn_key unique (game_uuid, turn_index)`** — derived from game
   state, so it can't drift. A duplicate turn is rejected regardless of what
   uuid the client generated.
2. **The generated `turns.uuid` must be persisted in `GameStats.get_save_data()`.**
   If it isn't, a re-flush after reload gets its turn row rejected by (1), and
   then its nodes reference a uuid that doesn't exist and orphan on the FK.
   `drafts` already works this way — its generated uuids live in the persisted
   `drafts` array.

Insert order per flush is **turns → turn_nodes → levelups**; each FKs the one
above, and each stage fires only on the previous one's success.

### How the flush works

`GameStats.flush_turn_grain()` runs at every act boundary
(`main.gd::start_new_act()`) and once more at run end, after the `games` upsert.

- **Rows leave the buffer only on a 2xx.** A failed act-1 flush rides along with
  the act-2 flush at no cost. This is what makes the FK-ordered chain safe —
  the legacy `games → drafts → draft_items → boss_fights` chain lost everything
  downstream of a failure (caveat 11); this one only delays it.
- **The open turn is never flushed.** It has no `elapsed_sec` yet and its nodes
  are still arriving, so it goes out with the next act.
- **Children wait for their parent.** A node whose turn is still buffered is
  held back rather than landing before the row it references.
- **Writes are upserts** — `Prefer: return=minimal,resolution=merge-duplicates`.
  `minimal` stops Supabase echoing every inserted row back as egress (the
  binding constraint on the free tier); `merge-duplicates` turns a re-flush from
  a constraint error into a no-op.
- **`games` is upserted twice** — a stub on the run's first save (`open_run()`) so turn
  rows have a parent, then the full row at run end merging onto the same uuid.
  No PATCH-vs-POST branching, and an offline run start can't orphan the run.

---

### `deck_contents.position` and `deck_contents.weight`

Two columns that surface only through `decks_with_contents`, verified 2026-08-26.

| Column | State |
|---|---|
| `position` | Set on **11 of 379** rows. Written by the Codex editor's reorder UI (`codex.gd`); nothing else reads it |
| `weight` | Set on **14 of 379** rows, all in deck 32 "Reactants" — which is archived. Values 0.01–2.0 |

**Neither is consumed by gameplay.** `Utils.pick_random_weighted()` is the only
weight-aware picker and it has no callers. AzothBot's `/place` (`homes.place_apply`) does not
write either column, which is therefore *not* currently a bug — but it would
become one the moment weight is wired into drafting, because 365 of 379 rows are
NULL.

A trap if that happens: `decks_with_contents` always emits a `weight` key, so
`item.get("weight", 1)` returns **null**, not the default — the key exists. In
Godot 4.6 `float(null)` then raises *"Invalid call. Nonexistent 'float'
constructor."* `Utils._entry_weight()` handles the missing-key and present-NULL
cases separately for exactly this reason; covered by
`tests/unit/autoloads/test_utils_weighted_pick.gd`.

## RLS posture

*Verified against `pg_policies`, `pg_class.relrowsecurity` and
`information_schema.role_table_grants` on 2026-08-26.*

The **anon key ships inside the game binary**
([api_manager.gd:6](https://github.com/turnergregs/azoth/blob/main/scripts/autoloads/api_manager.gd#L6))
and is trivially extractable. Any policy granted to `anon` is granted to every
player who has ever installed the game.

### Grants are wide open; RLS is the only gate

`anon` and `authenticated` hold **all seven privileges** — SELECT, INSERT,
UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER — on every table and view in
`public`. That is Supabase's default `GRANT ALL ON ALL TABLES ... TO anon,
authenticated`, and it has not been narrowed.

So grants restrict nothing. **RLS is doing all of the work.** It is enabled on
all 28 tables (`relrowsecurity = true`); only `games` additionally has it
*forced* (`relforcerowsecurity`).

The practical consequence: **removing or misconfiguring one policy exposes a
table completely**, because there is no second layer behind it. Treat every
policy change as a security change.

### Tables with policies

| Table group | anon policies | Assessment |
|---|---|---|
| `cards`, `aspects`, `bosses`, `rites`, `heroes`, `decks`, `deck_contents`, `macros`, `custom_actions`, `custom_properties` | SELECT only | ✅ No vandalism path — confirmed, not assumed |
| `games` | SELECT + INSERT + UPDATE `using (result is null)` | ⚠️ World-readable run history. The UPDATE lets `send_stats` close the stub row `open_run` wrote; a finished run can never be rewritten |
| `drafts`, `draft_items`, `boss_fights` | SELECT + INSERT | ⚠️ Any player can read every other player's draft history |
| `players` | SELECT + INSERT | ⚠️ World-readable, though it holds no PII beyond a display name |
| `reports` | INSERT only | ✅ **The correct pattern** |
| `turns`, `turn_nodes`, `levelups` | INSERT only | ✅ Follows `reports` |
| `survey_responses` | INSERT only | ✅ Follows `reports` (2026-10-04). `/live_reports` posts its comments, `/daily_reports` a daily image of its answers |
| `launches` | INSERT only | ✅ Follows `reports` (2026-10-07, game repo `2026-10-07_sessions_and_registration.sql`). One row per game launch; `/stats sessions` reads it with the service-role key |
| `announcements` | SELECT only, and only rows with `archived_at` NULL | ✅ Like content: no vandalism path. News a hero says on the title screen, read by the game and written here by `/announce` (2026-10-12, game repo `2026-10-12_announcements.sql`) |

No UPDATE or DELETE policy exists anywhere except the narrow `games` one, so
anon can add and read but never modify or destroy.

### Tables with RLS enabled and NO policy

**RLS on with no policy means deny-all.** Two tables are in this state:
`rituals`, and one retired content table. The rename migration adds a third,
**`events_archive`**: its pre-rename snapshot of `events`, with `anon` and
`authenticated` grants also revoked. Only the service role can read it, and
nothing does.

> The retired one is **`consumables`**, named here once because the schema
> mirror has to be accurate about what exists. It is the only mention left in
> this repo. The concept is gone: as of 2026-09-09 no code in AzothBot or the
> game names it, and it is deliberately absent from `ANON_NO_POLICY`. Do not
> re-add it — the Rites bar is the live equivalent and reads `rites`.

It was nine until 2026-08-27. `fate_types` went on 2026-08-26; the six taxonomy
tables were dropped when their vocabularies moved into `azoth_logic/taxonomy.py`.

This is what produces the empty reads described in
[Which key you are holding](#azothbot-which-key-you-are-holding) — they are not
empty tables, they are invisible ones. It also means the
game itself cannot read them over the anon key, so either it doesn't need them or
something is quietly broken; worth confirming which.

`macros` is the opposite case: it *has* a public read policy and still returns
nothing, so that table is genuinely empty.

### Two consequences of INSERT-only turn-grain tables

Both cost a debugging cycle during the 0.8.0 rollout:

- **No upsert.** Any `Prefer: resolution=…` makes PostgREST emit `ON CONFLICT`,
  which must read the conflicting row and therefore needs SELECT.
- **`return=minimal` is mandatory**, not an optimisation. The default
  `return=representation` returns the inserted rows, which also needs SELECT.

Both fail with the same `42501 new row violates row-level security policy` as a
missing policy would.

**New analytics tables must be INSERT-only for anon and must not grant SELECT.**
The `games`/`drafts` pattern is the one to avoid, not the one to copy. And note
that a **view** over such a table bypasses this entirely unless it sets
`security_invoker = true` — see [Views](#azothbot-views).

### [AzothBot] None of this applies to the bot

The deployed bot holds the **service-role** key, which bypasses RLS completely.
Every restriction in this section — INSERT-only turn-grain tables, no UPDATE, no
DELETE — is invisible to it. The bot can read, rewrite and delete anything.

That is what makes `require_authorized` in `safe_interaction` the real access
control: a stray write from an authorized user has no database-level backstop.
It is also why the four `/delete_*` commands were removed on 2026-08-27 rather
than guarded — the guard was already the only thing there. See [ARCHITECTURE.md](ARCHITECTURE.md#safe_interaction).

**New analytics tables must be INSERT-only for anon and must not grant SELECT.**
The `games`/`drafts` pattern is the one to avoid, not the one to copy.

---

## Query caveats

**1. Always filter by `version`.** Old rows predate columns, predate bug fixes,
and include developer testing recorded before the `testing` guard was tightened.

**2. `result IS NULL` means two different things, split by version.**

- **Before `0.8.0`** — legacy rows written before the column existed (~4,338 of
  6,480 as of 2026-08-25). Noise; exclude them.
- **From `0.8.0`** — an **abandoned run**. `open_run()` writes the row when the
  run starts, so a NULL result now means the player quit, crashed, or is *still
  playing*. This is real data, not noise: it's the only way to see runs that
  never reached an outcome, which the end-of-run-only path could never record.

Distinguish "abandoned" from "in progress" by the last turn's timestamp:

```sql
select g.uuid, max(t.started_at) as last_turn
from games g join turns t on t.game_uuid = g.uuid
where g.result is null and version_key(g.version) >= analytics_cutoff()
group by g.uuid
having max(t.started_at) < now() - interval '1 day';
```

Completion-rate questions must therefore say which population they mean.
`where result is not null` answers "among runs that finished"; including NULLs
answers "among runs that started" — and those are very different numbers.

**3. `no_boss_key` counts as a WIN.** It means the player beat act 4 but wasn't
at a high enough level to unlock the final boss. Any win-rate calculation must
treat `no_boss_key` and `victory` together. `victory` (defeating the act 5 boss)
is a rarer extra achievement — and as of 2026-08-25 that boss is overtuned, so
`victory` legitimately has zero rows.

**4. `restart` is a different population.** Written by
`SaveManager.clear_save` on abandonment, not a terminal game end.

**5. Most historical rows are developer testing.** Median `turns_played` is 1 —
the developers opening the game, confirming something, closing it. Filter on
`turns_played` and `version` or you're measuring dev workflow.

**6. `ritual` is unreliable before 2026-08-25.** `main.gd:404` had the field
commented out of the `send_stats` body, so normal runs fell through to the
column default of 0 while `clear_save` sent the real value. Non-zero rituals
before that date are almost all restarts.

**7. `highest_combo` is text and can't be averaged.** Combo is an
arbitrary-precision BigNum growing exponentially; even cast to numeric, a
linear-space mean is dominated by the largest observation. Use
`turn_nodes.combo_log10`.

**8. Boss turns and regular turns are not comparable.** A boss turn runs until
someone dies and holds many times the nodes of a regular turn. Pooling them
makes per-turn averages meaningless. Filter on `turns.boss_id is null`.

**9. Co-op runs are recorded once per participant — turn rows included.** Rows
sharing a `shared_run_id` describe one session from several clients, and each
client writes its own `games`, `turns` and `turn_nodes`. So an N-player co-op
session multiplies **every** turn-grain row by N.

This is worse than it is on `games`, because per-turn averages silently absorb
it: a co-op boss turn appears N times with near-identical numbers, dragging any
mean toward co-op pacing. Either restrict to `game_type = 'solo'` or dedupe on
`shared_run_id` before aggregating anything at turn grain.

```sql
-- the simple, safe default for balance questions
where g.game_type = 'solo'
```

**10. Custom-content runs are never recorded.** `GlobalVars.testing` is set at
startup by `main.gd::_check_for_custom_content()` when any custom deck, hero, or
boss exists, and suppresses `send_stats` entirely. Headless bot runs go through
`HeadlessMain` and never reach the send path. The dataset is players on stock
content only.

**11. Later tables under-record (legacy chain).** `send_stats` chained
sequentially — `games` → `drafts` → `draft_items` → `boss_fights` — each firing
only on the previous one's success
([game_stats.gd:395](https://github.com/turnergregs/azoth/blob/main/scripts/autoloads/game_stats.gd#L395)). Any failure
partway meant every downstream table silently got nothing, so absence of a
`boss_fights` row is not evidence that no boss was fought.

**11b. No turns or drafts from 2026-09-30 22:00 to 2026-10-03 ~03:00 UTC.**
The client began sending `turns.bonus_money` and `drafts.available_money`
(commit f4f7ce74, 2026-09-30 21:52 UTC) about two days before
`2026-09-29_shop_money.sql` added them, so PostgREST rejected every turn and
draft batch in between: 0.10.0, 0.10.1 and early 0.10.2, 100% of runs. The
`games` rows are intact (result, act, time, combo). A run in that window with no
turns or drafts is **not** abandoned and **not** a run that never shopped.
Exclude the window from any turn- or draft-grain question:

```sql
and not (g.started_at >= '2026-09-30 21:52+00' and g.started_at < '2026-10-03 04:00+00')
```

The rows cannot be recovered: rejected rows lived only in the client until the
run ended. (The `0.9.12` version string predates the commit by a day, so early
0.9.12 runs are fine; filter on time, not version.)

`run_cleared()` does not need the window excluded: a run with no act 3 boss
turn falls back to `act_reached >= 4` (game repo
`2026-10-06_run_cleared_lost_turns.sql`).

**12. `created_at` is not when the thing happened.** With per-act flushing it's
the insert time, potentially many minutes later. Use `started_at` for anything
time-series.

**14. `finished_at` before 2026-09-08 is the run's OPEN time, not its end.**
The game wrote nothing to that column until then, and it carried `default
now()`, so it held the moment `GameStats.open_run()` INSERTED the stub row — the
run's first save, a few seconds into the turn-1 animation. The outcome upsert is
ON CONFLICT DO UPDATE, where a column default never fires again.

Measured over the 124 most recent rows on 2026-09-08: `finished_at` =
`created_at` **to the microsecond on 124 of 124**, at a median of 8s after
`started_at`. So `finished_at − started_at` measured the opening animation, and
a 25-minute run was indistinguishable from a 30-second one by it. `started_at`
and `elapsed_sec` were always correct — this one column was not.

Fixed game-side by `GameStats.stamp_run_timing()`, and by
`db/migrations/2026-09-08_games_finished_at.sql` in the game repo, which drops
the default so an open run reads NULL. **Turner applies that by hand**, so write
queries that work on both sides of it — check the column rather than assuming.

⚠️ Older rows are **not** backfilled: there is no way to recover a true end time
for them (`started_at + elapsed_sec` isn't it — `elapsed_sec` is accumulated
play time, so a run resumed the next day ended long after that sum). And once
the default is dropped, `where finished_at between …` **silently drops abandoned
runs** — the population `open_run` exists to make visible. Bucket time-series
work on `started_at`; the daily report was moved to it on 2026-09-08.

**15. Never store or trust a ratio.** Record numerator and denominator; divide
in SQL. Averaging per-run averages weights a 3-turn run equally with a 40-turn
one.

---

## Worked examples

### Links per regular turn, with variance

The question this schema was reshaped to answer.

```sql
select count(*)          as turns_sampled,
       avg(n)            as mean_links,
       var_samp(n)       as variance,
       stddev_samp(n)    as stddev
from (
  select t.id, count(tn.id) filter (where tn.kind = 'link') as n
  from turns t
  join games g on g.uuid = t.game_uuid
  left join turn_nodes tn on tn.turn_uuid = t.uuid
  where t.boss_id is null            -- regular turns only (caveat 8)
    and g.result is not null         -- exclude legacy rows (caveat 2)
    and g.version >= '<cutoff>'      -- (caveat 1)
  group by t.id
) x;
```

The `left join` is load-bearing. An inner join drops zero-link turns and
reintroduces the exact bias this design exists to prevent.

### Nodes until patterns cleared

**Right-censored** — turns that never clear contribute no numerator, so a bare
mean is biased optimistic precisely where difficulty is highest. Always report
both numbers.

```sql
with per_turn as (
  select t.uuid,
         min(tn.node_index) filter (where tn.patterns_after = 0) as nodes_to_clear
  from turns t
  left join turn_nodes tn on tn.turn_uuid = t.uuid
  where t.boss_id is null
  group by t.uuid
)
select count(*)               as turns_total,
       count(nodes_to_clear)  as turns_cleared,
       avg(nodes_to_clear)    as mean_when_cleared
from per_turn;
```

"Cleared in 2.3 nodes, 78% of the time" is the honest statement. "2.3" alone is
not.

### Level-up pick rate

```sql
select o.reward,
       count(*)                                              as times_offered,
       count(*) filter (where o.reward = any(l.chosen))      as times_taken,
       count(*) filter (where o.reward = any(l.chosen))::float / count(*) as pick_rate
from levelups l, unnest(l.options) as o(reward)
group by o.reward
order by pick_rate desc;
```

Raw pick counts are uninterpretable without `options` — common rewards look
popular purely because they're offered more.

---

## Changes

| Date | Change |
|---|---|
| 2026-12-11 | **Boss rush reporting** (game repo `2026-12-11_boss_rush_reporting.sql`). **Applied 2026-12-11.** Additive, no row touched. `run_cleared()` clears a boss rush only on `boss_rush_complete`; `breakdown_view`, `hero_split_view`, `leaderboard_best_view` and `boss_fight_view` gain `mode` (`boss_rush` / `classic`, grouped by; `boss_fight_view` also `kind`: combat / elite / final / classic), which `/stats bosses`, `/stats breakdown` and `/stats leaderboard` filter with their `mode:` option (default Boss Rush), `/stats bosses` also `fights:`. A row from before the migration has no `mode` and counts in every choice (`stats_cards.in_mode`), so the reports read the same either side of it. `WIN_RESULTS` and `run_paths.WINS` count `boss_rush_complete`. |
| 2026-12-02 | **`bulk_apply(payload)` replaces `bulk_apply(payload, mode)`** (game repo `2026-12-02_bulk_apply_one_file.sql`, which drops the old function). One payload of `insert` / `update` / `add_to_decks`, updates matched by `id` only, deck `updated_at` stamped on every membership change. **Apply it and deploy the AzothBot build with `/bulk_apply` together**: the old `/bulk_insert` and `/bulk_update` call the dropped function. **`decks_with_contents.updated_at`** is the newest of the deck and its contents (`2026-12-02_decks_content_updated_at.sql`). |
| 2026-10-12 | **`announcements`** (game repo `2026-10-12_announcements.sql`). **Applied; the table and both policies were in the database on 2026-10-13.** News said by a hero on the game's title screen, one row each: `body` (BBCode, CHECK 1 to 400 characters), `speaker_hero_id` (→ `heroes`, NULL for the default speaker), `starts_at` (default `now()`), `ends_at` (CHECK after `starts_at`), `min_version`, `max_version`, `created_at`, `archived_at` (set to pull a row; the anon policy hides it). Read-only for anon, written with the service key by `/announce`. Which players confirmed which row is **not** in the database (a list of ids on each player's machine), so a row is never edited: pull it and post a new one. Full notes: the game repo's `docs/ANNOUNCEMENTS.md`. |
| 2026-10-09 | **`card_conversion_view`** (game repo `2026-10-09_card_conversion_view.sql`). **Applied 2026-10-09.** Cards and aspects new players drafted in their first session, with how many of those players came back, and the all-new-player totals on every row. `security_invoker`, service_role only, in `SERVICE_ROLE_ONLY_VIEWS`. Serves `/stats card_conversions`. |
| 2026-10-06 | **`run_cleared()` survives lost turn rows** (game repo `2026-10-06_run_cleared_lost_turns.sql`). **Not yet applied.** When a run has no act 3 boss turn at all, `run_cleared()` falls back to `games.act_reached >= 4`; a recorded act 3 boss turn still decides. Fixes the two caveat 11b runs that reached act 4 without counting as beating act 3. Signature unchanged, so `/stats player`, `/stats breakdown` and `/stats item` pick it up with no bot change. |
| 2026-10-04 | **`survey_answer_view`** (game repo `2026-10-04_survey_answer_view.sql`). **Applied 2026-10-04.** Survey responses per (cohort, question, moment, run 1/3 slot, outcome, answer) with `responses` and `comments`; left joins `player_cohort_view` (a missing player counts as `new`). `security_invoker`, service_role only, in `SERVICE_ROLE_ONLY_VIEWS`. Serves `/stats surveys`. |
| 2026-10-04 | **`survey_responses`** (game repo `2026-10-04_survey_responses.sql`). **Applied 2026-10-04.** One row per in-game survey question shown: `question_id`, `answer`, `comment`, `has_comment` (generated from `comment`), `outcome`, `moment`, and the run's context. bigint `id` plus a unique client `uuid`. INSERT-only for anon. `/daily_reports` posts the rows with `has_comment` as a second message on their own watermark, `last_survey_id`; until the table exists it posts the reports alone. Full column notes: the game repo's `docs/SURVEYS.md`. |
| 2026-09-25 | **Analytics cutoff `0.9.0` → `0.9.10`** (`2026-09-25_bump_analytics_cutoff.sql`), the release that let in new playtesters. `analytics_cutoff()` alone; no view touched. Eligible population not measured at apply time. |
| 2026-09-14 | **Dropped `rites.foresight`** (by hand in the SQL editor; no migration file). Nothing in the game read it. The Codex Rite templates, the content validator and AzothBot's `/create_rite` / `/update_rite` stopped writing it in the same change, so a payload carrying it is now rejected by `bulk_apply` as an unknown column. The old values are kept in `events_archive`. |
| 2026-09-14 | **Renamed `events` to `rites`** (`2026-09-14_rename_events_to_rites.sql`). **Applied 2026-09-14.** In place, so ids survive; snapshots `events_archive` first. Backfills `deck_contents.content_type` and `draft_items.item_type` from `'event'` to `'rite'`, rewrites content payloads (`"zone": "events"`, `max_events`, `{last_event.`), the views' `'event'` literal and the `bulk_apply` allowlist. Safe to re-run. The `riteimages` bucket is `2026-09-14_riteimages_bucket.sql`; Rites carry no image files, so none were copied. The bot handles both sides through `azoth_logic/rite_schema.py`. |
| 2026-09-04 | **Retired the draft reserve mechanic** (`2026-09-04_retire_draft_reserve.sql`). It had been unreachable since ~0.7 — the Retain-draft-cards button's container is `visible = false` in `hud.tscn` and nothing showed it — which the data confirms exactly: 1.72% of 28,938 offers reserved in `0.6` across 27 players, then **0 across 3,162 offers** in `0.7`–`0.9`. `draft_items.reserved` is **frozen, not dropped** (510 real rows from 0.5/0.6) and made nullable, because the client stops sending the field and PostgREST omits absent keys — a NOT NULL column with no default would have rejected every insert. NULL now means "not applicable", distinct from the `false` that means "offered, not held". |
| 2026-09-04 | **Draft embellishments recorded** (`2026-09-04_draft_item_embellishments.sql`): four columns on `draft_items` plus `draft_embellishment_rates_view`, surfaced by `/stats draft embellishments`. Cutoff unmoved; the view filters `embellished is not null`. It excludes reserved offers, measured a no-op (0 of 1,002 eligible), so the older views were deliberately left unchanged — and the mechanic was retired the same day. |
| 2026-08-28 | **Analytics cutoff `0.8.2` → `0.9.0`** (`2026-08-28_bump_analytics_cutoff.sql`), tracking the game's `config/version`. `analytics_cutoff()` alone; no view touched. 19 eligible games → 2. |
| 2026-08-26 | **Captured the nine views into `db/migrations/`**; they had existed only in the live database. |
| 2026-08-26 | **Rebuilt the eight analytics views.** Cutoff `0.6.7` → `0.8.2`, `restart`/co-op excluded, `avg_combo` → `avg_combo_log10`, `draft_rates_view` reshaped to one row per item. 1,836 games → 2. |
| 2026-08-26 | Added `version_key()`, `analytics_cutoff()`, `combo_numeric()`. |
| 2026-08-25 | **Bumped project version to `0.8.0` — the analytics cutoff.** Every query should filter `version >= '0.8.2'`. |
| 2026-08-25 | Added `turns`, `turn_nodes`, `levelups` (`db/migrations/2026-08-25_add_turn_grain.sql` in the game repo). |
| 2026-08-25 | `starting_patterns` / `patterns_*` count `exhaust` as well — exhausted cards shuffle back into the deck at end of turn, so an exhausted pattern is still unsolved. |
| 2026-08-25 | Per-act flush added. `games` rows are now opened at **run start**, so `result IS NULL` on a 0.8.0+ row means abandoned or in-progress — see caveat 2. |
| 2026-08-25 | Stats writes switched to `return=minimal` — Supabase no longer echoes inserted rows back as egress. |
| 2026-08-26 | Turn-grain writes reverted to **plain INSERT**. Upsert (`resolution=…`) and the default `return=representation` both require SELECT, which these INSERT-only tables deliberately withhold. Idempotency moved client-side: 409 is treated as success. |
| 2026-08-26 | Fixed `turn_nodes` batches being rejected with `PGRST102` — link and skip rows had different key sets. Rows are now projected onto a fixed column list. |
| 2026-08-26 | Fixed the run-end flush losing a race against `GameStats.initialize()`. It ran from an async callback, so every run that didn't cross an act boundary lost **all** of its turn data, silently. Now flushed synchronously before the POST. |
| 2026-08-26 | Added a `FLUSH_EVERY_TURNS` (5) trigger — act boundaries alone are too sparse for short sessions. |
| 2026-08-26 | `send_stats` now honours `GlobalVars.testing` itself rather than trusting callers. |
| 2026-08-26 | The run's `games` row is opened on its **first save**, not at `start_game()` — starting a run and backing out no longer writes a phantom row. |
| 2026-08-26 | `ON DELETE CASCADE` across `games → turns → turn_nodes → levelups` (`2026-08-26_cascade_turn_grain.sql` in the game repo). |
| 2026-08-26 | Both Bane fields are **counts, not flags** — multiple Banes per run is a design under consideration. |
| 2026-08-26 | Added `games.ascenders_bane_count` — the run-invariant half. `banes_purged` alone can't distinguish "never solved it" from "no Bane". |
| 2026-08-26 | Dropped `turns.bane_outstanding` — derivable from `games.ritual` plus `turn_nodes.banes_purged`; storing derived state is what this schema exists to avoid. |
| 2026-08-26 | **Ascender's Bane separated** from the recurring pattern load — `turn_nodes.banes_purged` (`2026-08-26_separate_ascenders_bane.sql` in the game repo). Cutoff moved to **0.8.2**: 0.8.1's pattern metrics are unusable on Ritual 5+ runs and can't be repaired. |
| 2026-08-25 | Froze `boss_fights` — 888 rows retained, no longer written. |
| 2026-08-25 | Dropped `cards_duplicate` (stale copy of `cards`), by hand. |
| 2026-08-25 | Dropped `card_stats` (unused) and `games.player_id` (superseded by `player_uuid`) (`db/migrations/2026-08-25_cleanup.sql` in the game repo). |
| 2026-08-25 | Fixed `games.ritual` never being sent on normal runs (`scripts/main.gd:404` in the game repo). |
| 2026-08-25 | Reverted an earlier `turns`/`links` draft before any rows were written — it modelled a boss fight as spanning many turns (it spans exactly one) and had no concept of skips. |

## Deferred

- **`turn_nodes.card_ids bigint[]`** — which cards were played in each link. The core card-balance question. Held back pending a check on whether boss weapon tokens have `cards(id)` rows.
- **`turns.starting_resources` / `starting_stats` jsonb** — full `GlobalVars` dicts for the long tail. Cheap, and the one category that can't be backfilled, so **add before launch** rather than "later."
- **Retention.** Nothing prunes. Not needed until roughly 100k real runs, but the schema grows without bound until something does.

---

## [AzothBot] Keeping this mirror current

| When | Do |
|---|---|
| The game repo's `DB_SCHEMA.md` changes | Copy the change here, preserving the `[AzothBot]` sections |
| A view is added or altered | Update [Views](#azothbot-views) **and** [ANALYTICS.md](ANALYTICS.md) |
| A new analytics table appears | Check whether the bot's key can read it, and note it under [Which key you are holding](#azothbot-which-key-you-are-holding) |
| Content table columns get pulled | Fill in [Not captured here](#not-captured-here) — the CRUD commands depend on those columns |

The `[AzothBot]` sections have no upstream equivalent and should not be pushed
back to the game repo.
