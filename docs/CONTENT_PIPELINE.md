# Content Pipeline

How a piece of Azoth content gets from an idea to a row in the production
database, and what AzothBot's role is at each step.

## The one thing to know

**The Supabase database is authoritative. The game repo's `assets/game_data/`
JSON is not.**

Those files are a fallback snapshot exported from Supabase so the game plays
offline and the test suite has fixtures. The running game pulls content from the
database. Writing a JSON file into `assets/game_data/` does **not** add content to
the game — it desynchronises the fallback from the real store.

AzothBot is how content actually enters the authoritative store.

## Three routes in

| Route | Use when | Scale |
|---|---|---|
| **Slash commands** (`/create_card`, …) | Making or tweaking one thing, interactively | 1 item |
| **`/bulk_apply`** | A batch: new content, changes to live content and the decks to put it in, in one file | Many items, many tables |
| **Direct SQL** | Anything the above can't express | Escape hatch |

`/bulk_apply` replaced `/bulk_insert` and `/bulk_update` on 2026-12-02. One file
can now insert, update and add to decks at once, in one transaction.

---

## Slash-command route

`/create_card`, `/create_aspect`, `/create_rite` (and, once
registered, the retired content commands).

Each one:

1. Validates and assembles the row.
2. Generates card art via the eigenfunction renderer — see [RENDERING.md](RENDERING.md).
3. Uploads the image to the matching Supabase Storage bucket.
4. Inserts the row with `created_by = BOT_PLAYER_ID`.
5. Optionally adds the item straight to a deck (`deck` + `quantity` parameters).

`/update_*` only regenerates art when `regenerate_image=True`.

**Limitation:** these commands cover the flat scalar fields — name, text, element,
valence, colour. They cannot author `actions`, `triggers`
or `properties`, which are `jsonb`. Anything with real mechanics goes through
`/bulk_apply`.

---

## Bulk route

`/bulk_apply` takes a **JSON file attachment** of up to three sections, applied
in this order (since 2026-12-02):

```json
{
  "insert": {
    "cards":   [{"name": "Brand New Card", "...": "..."}],
    "decks":   [{"name": "New Deck", "contents": [{"name": "Brand New Card"}]}]
  },
  "update": {
    "cards":   [{"id": 89, "text": "Draw 2"}],
    "aspects": [{"id": 412, "name": "Renamed Aspect"}]
  },
  "add_to_decks": [
    {"id": <pack deck id>, "contents": [
      {"content_type": "card", "name": "Brand New Card"},
      {"content_type": "aspect", "content_id": 412}]}
  ]
}
```

`<pack deck id>` stands for the id of the deck the content's author chose
(`/decks` lists them). Which deck is a choice, not a default: the game repo's
`skills/content-creation/references/EXPORT_FORMAT.md` § Which deck, and
[One pool deck per item](#add_to_decks) below.

Each section is optional; the file needs at least one record. `insert` and
`update` are keyed by Supabase table name (`cards`, `aspects`, `rites`,
`heroes`, `bosses`, `decks`, `deck_contents`, `macros`, `custom_actions`,
`custom_properties`, `custom_triggers`; the function holds the allowlist), each
a non-empty list of records. **A table at the top level is the pre-2026-12-02
shape** and is refused with a message saying to put it under `insert` or
`update`.

> **The full specification lives in the game repo**, at
> `skills/content-creation/references/EXPORT_FORMAT.md` — field-by-field minimums
> per table, which runtime fields to strip, and worked examples. This document
> covers what the *bot* does; that one covers what to put in the file.

The whole file is handed to the `bulk_apply(payload)` database function and
applied in **one transaction**. `azoth_logic/bulk_apply.py` checks the shape
first so the common mistakes come back without a round trip; the function
re-checks everything and is the authority.

### `insert`

Each entry **is the row**, so every key must be a real column.

- **Never send `id`** — Supabase assigns it. An insert with an `id` is refused
  (it is almost always an update in the wrong section).
- **Never send** `created_at` / `updated_at` / `archived_at`, or runtime-only
  fields (`custom`, `editable`, `instance_id`, `phantom`, `upgraded`, and the rest
  listed in the spec).
- `decks` go after every other table, so a new deck's `contents` can name a row
  the same file inserts.

### `update`

Finds each row **by its numeric `id`** and PATCHes it. The id is the only way a
row is matched, never the name: names are not unique (a pack deck has an
archived twin of the same name, and nothing stops two cards sharing one).

1. **`id` is required and is the match key.** It picks the row and is never
   written. An id that matches no row aborts the file.
2. **It's partial.** Send only what's changing. Unsent columns keep their values.
   A record with nothing but `id` is refused.
3. **`name` is an ordinary column**, so setting it renames. `new_name` (the old
   rename key) is refused.
4. **Don't send `updated_at`** — the function stamps it.

To replace a repeated field, send the whole new array (`"triggers": [...]`
overwrites); to clear one, send `[]`.

### `add_to_decks`

A list of `{id, contents}`, adding to existing **live** decks (an archived deck
is refused; the game never loads it). `{name, contents}` names a deck only when
the same file inserts it. Added rows go after what the deck already holds.

**A new row may name its own decks** (2026-12-03): an inserted card, aspect or
rite can carry `"add_to_decks": [<deck id>, ...]`, so a batch of new cards for
different content packs is one file rather than one per deck. It is not a
column: `azoth_logic/bulk_apply.py` (`expand`) lifts it into this section before
the call, one entry per deck (joining an entry the file already has for that
id), each naming the row by its `name`. So the deck checks and the rollback are
this section's: an unknown or archived deck id refuses the whole file. A row
carrying it needs a `name` no other new row of its table shares, and an
`update` row may not carry it (give an existing row by `content_id` here).

**One pool deck per item** (2026-12-20): a file that puts an item in a second pool
deck (Base, a pack or Staging), or an existing item into a pool deck when it
is already in one, is refused before the call; `/place` moves an item. An
aspect, Rite, weapon or XP card going into Base needs `"base_only": true` on the
inserted row or on its deck entry, a mark stripped before the call. See
`azoth_logic/placement.py`.

### Deck entries

A deck entry — in a new deck's `contents` or an `add_to_decks` deck's — is
`{content_type, content_id}` or `{content_type, name}`, `content_type` card
(default), aspect or rite, one entry per copy. **`name` is only for a row the
same file inserts**; an existing row is always given by `content_id`. An entry
giving both must agree.

### Decks the game re-reads

The game rewrites a deck's cached copy only when the deck's `updated_at` moves.
The function stamps `updated_at` on every deck whose contents the file changes
(an `add_to_decks` deck, or a deck a `deck_contents` insert or update touches).
And since 2026-12-02 `decks_with_contents` reports the newest `updated_at` of the
deck **and its contents** (game repo,
`db/migrations/2026-12-02_decks_content_updated_at.sql`), so an edit to a card,
aspect or rite by any command refreshes the players' cached decks that hold it.

### What the reply tells you

`/bulk_apply` reports what the file actually did, not just a count. The embed's
title counts each section (`Bulk apply — 2 inserted · 3 updated · 1 deck added
to`) and its fields come in the order applied: new rows, then updated rows,
then deck additions. What each part shows is decided by each result's `section`
(`bulk_report.apply_report`).

**Updated rows** show a **per-record diff** — the fields that changed, old → new
— and are **rendered** as a grid (up to 12). The function returns both rows: the
one it matched by id, and the row the write produced.

The diff is **two tiers**, since 2026-08-28. Before that it was flat, and a real
nine-card update came back 36 lines long, 27 of which were blob shape:

- **Player-facing fields print `old → new`** — `text`, `name`, `element`,
  `valence`, `subtypes`, `split`, and anything else not listed below. The
  fallback direction is deliberate: a column nobody anticipated is *shown*, not
  silently dropped.
- **The mechanic blobs are quiet.** `actions`, `triggers`, `properties`,
  `upgrades` and `image_data` never print a diff of their own. They collapse
  into one trailing note — *`actions, triggers updated`* — and that note appears
  **only when the rules text did not change**, because an edit to `actions` is
  already visible as an edit to `text`.
  - ⚠️ **The corollary:** when the text *did* change, a blob edit is not
    reported at all. A payload that rewrites the text and clears `properties` by
    accident reads as a plain text edit. That is the cost of the collapse; the
    game is the check, not the report.
  - `split` is **not** in that group. It is a jsonb column, but it *is* a second
    element and valence, so it diffs as a face: `∅ → Sol valence 4`.
- `updated_at`, `created_at`, `created_by` and `id` are excluded. `updated_at`
  changes on every write, so reporting it would put a spurious line on every
  record.
- **Each record is labelled by its name and id** (`Recall #89`), since two
  updated rows may share a name. **The table is named once**: it moves to the
  footer ("All updated records are in cards."), and goes back onto every label —
  `Recall #89 · cards` — when the updates span more than one table.
- Long values truncate, and truncation is **always announced**. Silent
  truncation in a write report reads as "that is everything that changed" when
  it is not.

**New rows** are one field per table (`New cards (2)`), a line per row with its
id and identifying attributes —
`• **Newbie** #501 — Sol · v3 · Wild · no art` — so a wrong element or a missing
valence is visible without opening anything.

They are **not rendered**, on purpose: art is uploaded *after* an insert, not with
it, so every card would come back with a hole in the middle. That reads as a
broken renderer rather than as "no art yet". The per-row summary flags `no art`
instead, and the footer says why.

**Added to decks** is one field with a line per deck: its name and id, how many
rows were added and what they were.

The command invalidates the content index, so new or renamed items are selectable in
`/show`, `/render` and `/search` immediately.

### Bulk gotchas

- **All-or-nothing since 2026-08-27.** The command calls one database function
  in a single transaction. If any record is rejected, every record in every
  section is rolled back — there is never a half-applied payload to clean up.
  Before this, a failure at record 40 of 60 left 39 rows written.
- **Rows are matched by id, never by name** (2026-12-02). Before, `/bulk_update`
  matched by `name` and refused a name shared by two rows; now the id decides,
  and a missing id aborts the file rather than being skipped.
- **An update never inserts.** An id matching no row aborts the file.
- **You get one error, not a list.** The transaction stops at the first bad
  record, so the reply names that record and nothing further. A payload with
  three mistakes takes three uploads to clear.
- **`/bulk_apply` is 🔒 authorized-only**, and the deployed bot's service-role key means
  there is no database-level guard behind that check.

---

## Where content is authored

The game repo carries a `content-creation` **skill** (`skills/content-creation/`)
that turns a prose pitch — "a card that purges a pattern when discarded" — into a
valid bulk payload. It knows the action catalog, trigger events,
placeholder paths, and the complexity limits of the engine.

That skill is the recommended front end for anything non-trivial. It writes to
`generated_content/<slug>.bulk.json` (insert) or
`generated_content/<slug>.bulk_update.json` (update), and the file gets uploaded
here with `/bulk_apply`. Since 2026-12-02 the bot takes only the sectioned
shape above, so a file written for the old commands (tables at the top level,
updates by `name`) must be put under `insert` / `update` first, its updates
given ids.

The game also has an in-game **Codex editor** that exports the same format —
`docs/CODEX_EDITOR.md` in the game repo.

---

## The full loop

```
  idea
   │
   ├─ content-creation skill ─┐
   ├─ Codex editor exporter ──┤──→  <slug>.bulk.json
   └─ hand-written JSON ──────┘            │
                                           ▼
                                   /bulk_apply   (AzothBot)
                                           │
                                           ▼
                                  Supabase  ← authoritative
                                           │
                        ┌──────────────────┴──────────────────┐
                        ▼                                     ▼
              game pulls at runtime              asset re-export refreshes
                                                 assets/game_data/ fallback
```

After rows exist, the game repo's asset re-export refreshes
`assets/game_data/` so the offline fallback and the test fixtures stay in sync.
**That step is separate and manual** — new content is live in the game before the
fallback snapshot knows about it.

---

## Checklist for adding content

1. Author the payload — skill, Codex export, or by hand.
2. Confirm it's the right shape: new rows under `insert`, changes under `update`
   by id, deck additions under `add_to_decks`.
3. Upload via `/bulk_apply`.
4. **Read the reply.** The write is all or nothing; the reply is where you check
   that what landed is what you meant.
5. Verify with `/show` — note it omits `actions`,
   `triggers` and `properties`, so check those in the database directly.
6. Put it in **one pool deck** if it should be draftable: Base, one pack, or Staging
   (`docs/COMMANDS.md` § Deck curation). `add_to_decks` in the same file (the
   section, or a list of deck ids on each new row), or `/place` afterwards.
   Pick the pack deliberately: an item in Base is dealt from the tutorial's
   first shop, so an aspect, Rite, weapon or XP card there is refused without
   `"base_only": true`. **Content not in a deck never appears in the game.**
7. Trigger an asset re-export in the game repo when convenient, to resync the
   fallback snapshot.
