# Command Reference

Every slash command AzothBot registers. All are scoped to the dev guild
(`DEV_GUILD_ID`) — none are global.

**🔒 = `require_authorized=True`.** Restricted to `AUTHORIZED_USER_IDS`. Because
the deployed bot uses a service-role key, these write directly to production with
no database-level guard. See [ARCHITECTURE.md § safe_interaction](ARCHITECTURE.md#safe_interaction).

**⚠️ = registered but broken.** Details in the notes.

---

## Content lookup

| Command | Access | Parameters |
|---|---|---|
| `/show` | — | `name`* — any card, aspect or rite |
| `/render` | — | `name`*, `show_upgrade?` — any card, aspect or rite |
| `/rules` | — | `name`* — the mechanics JSON, as a file |

**One command each, across all content types.** Replaced the six typed
`/get_*` and `/render_*` commands on 2026-08-26.

The autocomplete disambiguates by type and id — `Diversity (Card #447)` — which
matters because **17 names exist on more than one content type**: "Anima
Shrinker" is both a Card and an Aspect. The old split handled that by making you
pick the right command; now the label does it.

The value behind each choice is the same encoded ref the deck commands use
(`card:447`), so one lookup path serves both. Rites label as **Rite**; their ref
uses the database's own spelling, `rite:82` after the rename migration and
`event:82` before it (`content_index.ref_type`). An old `event:` ref still
resolves on either side.

Autocomplete is served from an in-process index
(`azoth_logic/content_index.py`) with a 60s TTL — Discord fires it on every
keystroke and reading the tables live costs 0.85–2.3s. `create_*` and
`update_*` invalidate it, so new content is selectable immediately; the TTL is
the backstop for edits made in the Codex or by direct SQL.

### ⚑ Only live content is findable

Since 2026-08-28, `/show`, `/render`, `/rules`, `/search` and the `/update_*`
name pickers cover **only content that is reachable in game**. That is
**233 of 626 rows** — 154 of 400 cards, 58 of 149 aspects, 21 of 77 rites. The
rest is retired work that nobody can encounter, and it used to fill two thirds
of every autocomplete.

`cards`, `aspects` and `rites` have **no `archived_at`** — they hard-delete,
and an unused row just sits there. So liveness is inferred:

> **live == in at least one deck whose `archived_at` is null**

which is exactly what the game does: it reaches all of its content through
`decks_with_contents` and drops archived decks on sync
([CONTENT_LOADING.md](../../azoth/docs/CONTENT_LOADING.md)). The deck membership
is read alongside the index, cached in the same snapshot, and costs ~0.4s per
refresh.

- **`/place` is deliberately NOT filtered.** Placing an item in a deck is
  what makes it live, so its item picker still offers every row — it is the
  way back, and the only one, since the `/delete_*` commands were retired.
- **A retired item does not read as missing.** Pasting its ref into `/show`
  answers *"X is not in any active deck… put it in a deck with `/place` to bring it back"*,
  not "could not find" — which for a row that plainly exists would read as data
  loss.
- **If the deck read fails, nothing is filtered.** An empty live set means "the
  bot cannot see the decks", not "no content is live"; concluding the latter
  would hide the entire catalogue behind a message that is false for all 626
  rows. Same stance the game's importer takes on an empty reconcile set.
- **Heroes filter their own `archived_at`** — 19 of 20 hero rows are archived
  and all 20 were being offered.

`/show` returns a **detail embed**, accented in the item's own colour: rules text
as the body, and only the attributes that define the thing — element, valence,
subtypes or split face, whichever apply. Empty and null
values are dropped rather than printed.

It used to dump the raw database row as JSON. Deliberately **not** shown now:

| Omitted | Why |
|---|---|
| `upgrades` | A nested blob that dwarfs the card, and its rules text reads as the card's own. **`/rules` carries it** |
| `created_at` / `updated_at` / `created_by` | Audit metadata |
| `image` / `image_data` | Rendering internals — `/render` is the view |
| `actions` / `triggers` / `properties` | `jsonb`, and past Discord's 2000-char limit on their own |
| `attunement` (aspects) | The field is gone — every aspect takes one slot on the bar |

Its rules text carries the same `{...}` placeholder substitution the rendered
face does — Recollection reads *Create last used Rite (None)*, not
`({last_rite})`. `/show` is the one surface that does not draw its text, so it
resolves them itself; see
[CARD_RENDERING.md § Display placeholders](CARD_RENDERING.md#display-placeholders).
`/search` still matches the **raw** authored text, so `{luck_chance` is findable.

`type` is shown only when it is *not* `spell` — 328 of 400 cards are spells, so
printing it on each is noise; a catalyst is the exception worth naming. A null
element reads as **Colourless** rather than blank, which is what 64 cards have.

### `/render` and the upgrade comparison

`/render` draws the single face by default. **`show_upgrade:True`** draws it
**beside its upgraded state**, captioned `Base` / `Upgraded` — the only view that
shows what an upgrade actually does. 197 of 400 cards have one.

Opt-in rather than automatic: the plain face is what `/render` is usually for,
and a comparison costs a second face's art and drawing. `show_upgrade:True` on a
card with no upgrade says so rather than returning one face and leaving you to
wonder which one it is.

(Discord option names are lowercase with no spaces, so the flag reads
`show_upgrade` rather than `Show Upgrade`.)

**A card can upgrade into an aspect** — it transforms and moves to the aspect
bar — so the upgraded face is drawn by the *aspect* renderer and captioned
`Upgraded (Aspect)`. 28 cards do this. Drawing that face as a card would show a
card that cannot exist.

**The comparison animates.** Both faces run their eigenfunction art at once, and
a still side simply holds its frame while the other moves — which is the common
shape, since an animated `.exr` card often upgrades into a flat-art aspect. When
neither side animates it falls back to a PNG (16 of the 197).

This is the one multi-face layout here that is not static, and it earns it: two
faces, not a hundred. Measured across 60 comparisons — **largest GIF 0.71 MB
against Discord's 10 MB cap, slowest render 4.5s against a 30s timeout.** GIFs
are cached like any other animated render, so a repeat is instant.

`show_upgrade:False` is the default and gives the single face on its own.

The merge follows the engine exactly (`GameContentData.apply_upgrade`):
`_added` keys append and everything else replaces, replacements land before
additions, and a string `x_added` is dropped when `x` is replaced in the same
entry. Tiers are cumulative. `azoth_logic/upgrades.py` is the transcription, and
the game is the authority — a disagreement is a bug there, not here.

---

### `/rules`

The four `jsonb` fields `/show` deliberately omits — `actions`, `triggers`,
`properties`, `upgrades` — as a **file attachment**, which has no 2,000-character
limit. The richest card currently runs to 5.8 KB, nearly 3× what a message can
carry, which is why this is a file and not an embed.

Empty fields are dropped rather than printed as `[]`: "no triggers" and "does not
use triggers" are different claims. 27 cards have no mechanics at all, and the
command says so instead of sending an empty file.

`upgrades` is included, and is often the most interesting part — **a card can
upgrade into an aspect**, transforming and moving to the aspect bar, and the
upgrade payload is the only place that transformation is visible.

Until this existed, the documented way to read any of these was "query the
database directly" — for the fields that actually define the mechanic.

---

## Cards

| Command | Access | Parameters |
|---|---|---|
| `/create_card` | 🔒 | `name`, `type`*, `valence`, `element`*, `text`, `attributes?`, `subtypes?`, `deck?`*, `quantity?` |
| `/update_card` | 🔒 | `name`*, `new_name?`, `type?`*, `valence?`, `element?`*, `text?`, `subtypes?`, `attributes?`, `regenerate_image?` |

`*` = autocompleted. `?` = optional.

- `attributes` and `subtypes` are comma-separated strings.
- `create_card` optionally adds the new card straight into a deck (`deck` +
  `quantity`) in the same call.
- `update_card` only regenerates art when `regenerate_image=True`; otherwise the
  existing image is kept. When it does, the newly uploaded art is dropped from
  the render cache first — Storage names are flat and upserting, so the same
  filename now holds different bytes.
- Every `/update_*` replies with only the fields it changed, `old → new`
  (`helpers.update_reply`, 2026-12-22). They used to print the whole row, and a
  card with long `upgrades` or `image_data` went past Discord's 2000-char limit,
  so the reply said the update failed after it had been saved.
- `create_card` and `update_card` (with `regenerate_image`) reply with the
  rendered card. To look one up without touching it, use `/show` or `/render`.
- To read `actions`, `triggers` or `properties`, use **`/rules`**. `/show` omits
  them on purpose — each is past Discord's 2000-char limit on its own. `/search`
  also reaches inside them.

## Aspects

| Command | Access | Parameters |
|---|---|---|
| `/create_aspect` | 🔒 | `name`, `text`, `image?`, `deck?`*, `quantity?` |
| `/update_aspect` | 🔒 | `name`*, `new_name?`, `text?`, `image?` |

Aspects take an existing image name in the `aspectimages` bucket rather than
generating art. `update_aspect` has its `regenerate_image` parameter commented
out. Render one with `/render`.

## Rites

> **The database was renamed to match on 2026-09-14.** The game repo's
> `db/migrations/2026-09-14_rename_events_to_rites.sql` turned the `events`
> table and the `event` `content_type` into `rites` and `rite`. Migrations are
> applied by hand, so the bot asks `azoth_logic/rite_schema.py` which side it
> is on at call time. Rites carry no art: `/create_rite` and `/update_rite`
> neither generate nor upload an image. See [CARD_RENDERING.md](CARD_RENDERING.md#naming-rite-vs-event).

| Command | Access | Parameters |
|---|---|---|
| `/create_rite` | 🔒 | `name`, `text`, `deck?`*, `quantity?` |
| `/update_rite` | 🔒 | `name`*, `new_name?`, `text?` |

## Heroes ⚠️ RETIRED

All `/*_hero` commands were unregistered 2026-08-26. `azoth_commands/heroes.py`
still exists but its attacher is **deliberately** not called from
`azoth_commands/__init__.py` — unlike the unregistered-module case, this is not
an oversight to fix. Hero cards were also never ported to the new renderer, so
`/render_hero` would draw the wrong frame.

## Deletion — removed 2026-08-27

**There is no longer any command that deletes content.** `/delete_card`,
`/delete_aspect`, `/delete_rite` and `/delete_deck` are all commented out in
their modules, and `tests/test_command_registration.py` asserts they stay off the
cog.

Three of the four hard-deleted. `cards`, `aspects` and `rites` have **no
`archived_at` column** — the row was gone, with no undo and no backups configured
from this repo. Worse, the game's `prune_content_dirs()` reads a missing row as
the deletion signal, so one misclick also tore the item out of the offline
snapshot in `assets/game_data/` (game repo,
[CONTENT_LOADING.md](../../azoth/docs/CONTENT_LOADING.md) § Archive-based deletion).

`/delete_deck` was the safe member of the set — it set `archived_at` via
`soft_delete_record` — and went with the others for consistency. **Archiving a
deck is still possible:** `/update_deck` takes an `archived` parameter.

**To retire content, take it out of the game** with `/remove` (every pool
deck at once, since 2026-12-20). It leaves the row intact and recoverable, and
since 2026-08-28 a row in no live deck is also **hidden from every lookup
command** — see [Only live content is
findable](#-only-live-content-is-findable). That is the closest thing to a
delete, and `/place` undoes it.

Restoring a real delete command means deciding what "delete" should mean first:
the honest version adds `archived_at` to the three content tables and switches
the commands to `soft_delete_record`. The `content_index` / `/search` filtering
that entry also called for **is now done** — by deck membership rather than by a
column, since the column still does not exist.

---

## Decks

| Command | Access | Parameters |
|---|---|---|
| `/decks` | — | *(none)* — every unarchived deck, grouped by usage type |
| `/create_deck` | 🔒 | `name`, `description`, `type`*, `usage_type`* |
| `/update_deck` | 🔒 | `name`*, `new_name?`, `description?`, `type?`*, `usage_type?`*, `archived?` |
| `/show_deck` | — | `name`* — details plus contents |
| `/render_deck` | — | `name`* — every card, tiled, static (120s timeout) |
| `/render_hand` | — | `name`*, `hand_size?` (default 6) — a fanned sample draw, static |

`/decks` lists the **8 live decks** with their ids and contents, grouped by usage
type. Unarchived only — 20 of the 28 rows are archived, and a list that is
two-thirds dead content is not one you can scan; `/show_deck` still opens an
archived deck by name. The **id** is shown because it is the thing you cannot get
anywhere else and the thing that keeps mattering: the old staging commands
were parked until they were rebuilt without them, precisely because they pinned
ids that had since moved.

`type` and `usage_type` autocomplete from `azoth_logic/taxonomy.py`, not from the
database. The six taxonomy tables were dropped 2026-08-27 — see
[Taxonomy](#taxonomy-lives-in-code).

`content_type` was **removed** the same day along with the `decks.content_type`
column. `deck_contents` carries the type per row, so a deck holds anything and
there was nothing left for a deck-level type to mean.

The create commands (`/create_card`, `/create_aspect`, `/create_rite`) have no
deck option since 2026-12-20: a new row is in no deck until `/place` puts it in
one.

### Deck curation: one pool deck per item

Rebuilt 2026-12-20 (`azoth_logic/placement.py`). With a dozen content packs,
"which deck" became "which pack", and the deck-at-a-time commands made you pick
it right or track it down: Twofold (aspect 216) went into the Base Draft Deck
with no pack copy, so it was dealt before aspects were taught.

| Command | Access | Parameters |
|---|---|---|
| `/place` | 🔒 | `item_name`* (every row, live or not), `deck`* (Base, Staging or a pack), `confirm_base?` |
| `/remove` | 🔒 | `item_name`* (live items) — out of every pool deck |

**Every card, aspect and Rite the game deals is in exactly one pool deck:**

- **Base**: the unarchived base deck of the usage type that deals its kind,
  `draft` for cards and aspects, `weighted` for Rites. Dealt in every run, the
  tutorial's first included.
- **A pack**: an unarchived `pack` deck, a lesson's or a content pack's. The
  game holds it back until the player has the pack, then adds it to the pool
  (game repo, docs/ONBOARDING_PLAN.md § Pack decks).
- **Staging**: the unarchived `staging` deck. Every build downloads it, none
  deals it: content uploaded ahead of its release.

Decks are found by usage type, never by id. Starter, curse and custom decks are
not pool decks: neither command touches them, and both replies name them when
they still hold the item.

**`/place`** makes `deck` the item's only pool deck: it adds the item there,
then removes it from every other pool deck (Base included, so a pack item's old
base copy goes too) in one request. Add first, so it is never out of the game
halfway; a failure between the two leaves it in both, and running `/place`
again finishes. The item picker lists **every row, live or not**: `/place` is
the way back for retired content, the only one since the `/delete_*` commands
went. The `deck` picker lists Base, Staging and each live pack with what it
holds.

**Base refuses what a lesson teaches**: an aspect, a Rite, a weapon (the
`Weapon` property) or a card that grants XP (a combo resource anywhere in its
actions or triggers) is dealt before its lesson in Base, so `/place` refuses it
there unless `confirm_base` is set, and names the pack holding the most of its
kind. This mirrors the game's `OnboardingRules.required_systems`, which the
game skips once pack decks exist.

**`/remove`** takes the item out of every pool deck: Base, any pack and
Staging, one request. Its picker lists live items only. The reply names the
decks it left, so `/place` can put it back.

**Why no base copies.** The base decks used to hold a copy of every pack item
for builds from before onboarding, which read no `pack` deck. Those builds are
no longer played (every game in the ten days before 2026-12-20 was 0.16.1 or
later), and the copy is what made a missing pack copy invisible. About 200
items still have one from before; `/place` drops it when it moves one, and a
one-time cleanup of the rest is still to do.

**Replaced 2026-12-20:** `/add_to_deck`, `/remove_from_deck`,
`/bulk_add_to_deck` (`/bulk_apply`'s `add_to_decks` covers it), `/stage` and
`/merge_staging` (`/place deck:Staging`, then `/place` into the release's
deck). `/merge_staging` sent every aspect to the deck holding the most
aspects, which was always Base, and `/stage` left pack copies where they were,
so a staged pack item was still dealt. The create commands' `deck` and
`quantity` options went too: a new row is in no deck until it is placed.

**A deck name means the live deck** (2026-11-13). Deck names are not unique:
every pack deck has an archived draft twin of the same name. Every command
that takes a deck by name resolves it through `supabase_helpers.pick_deck`:
the one unarchived deck with that name, never an archived twin. Two live decks
sharing a name are refused with both ids rather than guessed. `/update_deck`,
`/show_deck`, `/render_deck` and `/render_hand` take an archived deck when no
live one has the name, so it can be read or unarchived.

### Hidden 2026-08-27: `/postpone`

The last of the **balance workflow** is commented out in
`azoth_commands/decks.py`, not deleted. **`/postpone`** removed every copy of an
item from all active base draft decks and moved them into the "Removed" decks.
Used when benching content.

`/stage` and `/merge_staging` were hidden with it, rebuilt 2026-10-13 without
deck ids, and replaced by `/place` and `/remove` 2026-12-20 (above).

⚠️ **Do not simply uncomment it.** `/postpone` hardcodes the "Removed" decks'
ids (`26`, `27`) and deletes before it inserts. Benching is `/place
deck:Staging` or `/remove` now, so it can simply be deleted.

The body must stay **commented**, not merely unattached:
`tests/test_command_registration.py` fails a command that a module defines but
never assigns onto the cog, and a separate test asserts the name stays off the
cog.

## Taxonomy lives in code

The small fixed vocabularies — card elements, card types, card attributes, deck
types, deck usage types — are in `azoth_logic/taxonomy.py`. They were six
database tables (`card_elements`, `card_types`, `card_attributes`, `deck_types`,
`deck_content_types`, `deck_usage_types`) until 2026-08-27.

They are enumerations the engine defines, and the game already hardcodes every
one of them in GDScript. The tables were a second copy that could only lag: a new
element is a code change, and the database row was the half nobody was reminded
to add. It showed — `deck_usage_types` had no `rite`, and `rite` is a large part
of why the Rites deck was invisible to `draft_deck_view` for its entire life.

**Autocomplete offers the canonical list plus anything actually in use.**
Hardcoding drifts too, so a value present in the data can never be missing from
the picker even when someone forgets to update the file. And because Discord
autocomplete is a suggestion rather than a constraint, a genuinely new value can
still be typed in to create the first row that uses it.

Adding a value: edit `taxonomy.py`, keeping it in step with the game constant
named in the comment above each list.

**"In use" means in use now.** The deck vocabularies only union values from
**unarchived** decks. Without that, removing a value would be impossible — the
retired `reactant` / `boon_a` / `boon_b` / `boon_c` usage types all still have
decks carrying them (32–35, all archived), and the union would hand them
straight back.

---

## Bulk ingest

| Command | Access | Parameters |
|---|---|---|
| `/bulk_apply` | 🔒 | `json_file` (attachment) |

**One command since 2026-12-02**, replacing `/bulk_insert` and `/bulk_update`
(removed, no aliases). One file carries up to three sections:

```json
{
  "insert": {"cards": [{"name": "Brand New Card", "...": "..."}]},
  "update": {"cards": [{"id": 89, "text": "Draw 2"}],
             "aspects": [{"id": 412, "name": "Renamed"}]},
  "add_to_decks": [{"id": <pack deck id>, "contents": [
      {"content_type": "card", "name": "Brand New Card"},
      {"content_type": "aspect", "content_id": 412}]}]
}
```

`<pack deck id>` is a placeholder for the deck chosen for the content
(`/decks` lists the ids). There is no default deck: see
[Deck curation](#deck-curation-one-pool-deck-per-item).

- **`insert`**: new rows keyed by table. A record never carries `id`; the
  database assigns it. A new deck's `contents` may name rows the same file
  inserts.
- **`update`**: keyed by table, every record by its numeric **`id`**, the only
  way a row is matched (never by name). Every other key replaces that column (a
  partial update); `name` is an ordinary column, so setting it renames.
  `new_name` is refused, and so is a record with nothing but `id`.
- **`add_to_decks`**: a list of `{id, contents}` adding to existing live decks
  (`{name, contents}` only for a deck the same file inserts). A new card,
  aspect or rite may instead carry its own `"add_to_decks": [<deck id>, ...]`,
  turned into this section before the call (docs/CONTENT_PIPELINE.md §
  `add_to_decks`), so rows bound for different decks share one file.
- A deck entry gives `content_id`, or `name` only for a row the same file
  inserts. Existing rows are never looked up by name.
- **One pool deck per item** (2026-12-20, [Deck curation](#deck-curation-one-pool-deck-per-item)):
  before the call, the file is refused if it puts an item in two pool decks
  (Base, a pack, Staging), puts an existing item in a pool deck when it already
  is in one (use `/place` to move it), or puts an aspect, Rite, weapon or XP
  card in Base without `"base_only": true` on the inserted row or the deck
  entry. Every problem is listed at once. `base_only` is not a column; it is
  stripped before the call. This is the one check that reads the database
  first, and only when the file puts something in a deck: the `add_to_decks`
  section (rows' own decks included), a new pool deck's `contents`, and
  inserted `deck_contents` rows. An update that moves a `deck_contents` row is
  not checked.

A file keyed by table at the top level (the old shape) is refused with a
message saying to put its records under `insert` or `update`.

**Transactional** (since 2026-08-27). The payload goes to the
`bulk_apply(payload)` database function and applies in one statement, in the
order insert → update → add_to_decks, so a rejected record anywhere rolls the
whole file back — there is no half-applied state. The reply names the section,
the table, the record index and what was wrong. `azoth_logic/bulk_apply.py`
catches the common shape mistakes before the round trip; the function is the
authority. Every deck whose contents the file changes has its `updated_at`
stamped by the function, so the game refreshes its cached copy.

This replaced a Python loop that issued one request per record. PostgREST wraps
each *request* in a transaction, so 60 records meant 60 transactions and a
failure at record 40 left 39 rows written — with no command able to remove them
once `/delete_*` was retired the same day.

The reply is an embed titled with what each section did (`Bulk apply — 2
inserted · 3 updated · 1 deck added to`), its fields in the order applied:
**new rows** one field per table (`New cards (2)`), a line per row with its id
and attributes, **not rendered** because art is uploaded after an insert;
**updated rows** one field per record (`Recall #89`, with `· cards` when the
updates span several tables) holding the field diff of the **player-facing**
fields — the mechanic blobs (`actions`, `triggers`, `properties`, `upgrades`)
collapse into one note, and only when the rules text did not move — **and the
updated items rendered** as one grid under the last embed; and **Added to
decks**, a line per deck naming what went into it. Any truncation is announced.
See [CONTENT_PIPELINE.md](CONTENT_PIPELINE.md#what-the-reply-tells-you).

Full format specification and workflow: [CONTENT_PIPELINE.md](CONTENT_PIPELINE.md).

---

## Search

| Command | Access | Parameters |
|---|---|---|
| `/search` | — | `query?`, `content_type?`, `element?`, `valence?`, `subtype?`*, `card_type?`*, `action?`*, `sort?`, `limit?` |

Finds cards, aspects and rites and renders the matches as a grid. Every filter is
optional and they AND together. The pool is **live content only** (233 rows, not
626) — see [Only live content is findable](#-only-live-content-is-findable).

**`query` mirrors the Codex's search** (`content_search.gd` in the game repo): it
scans name, rules text, type, subtypes and valence — **and deep-
searches the `actions` / `triggers` / `properties` JSON**. That last part is the
useful bit: `query: Magnify` finds every card carrying that property even though
the word appears in no flat column, and `query: {link.size}` finds every card
using that placeholder.

`subtype`, `card_type` and `action` autocomplete from live content, so a new
subtype or action shows up without a code change — and they are scoped to the
same live pool `/search` covers, so a suggestion cannot return zero results. `action` walks nested actions
and triggers, so a `Recall` inside a `Split` inside a trigger still matches. It
does **not** match properties — the free-text query is what reaches those.

Results are **static**, like `/render_deck`: twenty animated cards would be tens
of megabytes and unreadable at grid scale. Default 20 results, hard cap 40 —
rendering is ~0.7s per item on a cold cache. Truncation is always reported
(`showing 20 of 47`), never silent.

---

## Cache

| Command | Access | Parameters |
|---|---|---|
| `/cache status` | — | — |
| `/cache clear` | 🔒 | `which?` — everything / renders only / art only |

The on-disk render cache (`cache/`, gitignored). `status` shows both caches
against their size caps; `clear` drops them — always safe, but the next render of
each item pays full price again.

Eviction is automatic and size-capped, so clearing by hand is for forcing a
redraw rather than for reclaiming space. **`renders` alone is usually the one you
want** — art is expensive to re-download and bounded anyway, while a render is
what you would want to force. Full policy:
[CARD_RENDERING.md § Eviction](CARD_RENDERING.md#eviction).

---

## Announcements

| Command | Access | Parameters |
|---|---|---|
| `/announce` | 🔒 | `body`, `speaker?`*, `starts?`, `ends?`, `min_version?`, `max_version?`, `preview?` |

News a hero says in a speech bubble on the game's title screen: an update, new
content, an event. One row of `announcements` is one announcement, and the game
reads the table when the title loads, so **a post is live for every player from
their next launch, with no build**. The game repo's `docs/ANNOUNCEMENTS.md` is
the authority on what the game does with each column.

| Option | Meaning |
|---|---|
| `body` | What the hero says. BBCode; `[term]…[/term]` is the gold of game terms. Up to the table's 400 characters. About 110 fit the small box; the game widens the box for more, to about 240 in three lines, and past that it grows down over the logo, which draws a warning in the reply |
| `speaker` | Whose bubble it is. Autocompletes the unarchived heroes. Left out, **Lumis** (hero 7, `DEFAULT_SPEAKER_ID`: the first hero of the game's unlock chain, the one every player has), written into the row. Were that hero ever archived, the column is left NULL, which the game reads as the same fallback |
| `starts` | When it goes live. `2026-10-20` or `2026-10-20 18:00`, **read as UTC** unless it carries an offset (`2026-10-20 18:00-05:00`). Left out, the database's `now()` |
| `ends` | When it stops being shown, same format. Left out, never |
| `min_version` / `max_version` | The builds it is for, inclusive. Announce a new mode with `min_version`, so a build without the mode never promises it |
| `preview` | Reply with what would be posted and write nothing |

The reply prints every time as a Discord timestamp, which each reader sees in
their own zone: a time typed as local and read as UTC shows up wrong there
first. **Use `preview:True` for anything scheduled.**

Refused before anything is written (`azoth_logic/announcements.py`): an empty or
over-long body, `[term]` tags that do not pair up or are not lower case (the
game swaps them for colour tags by plain replacement, so it would print or
bleed the mistake), a version that is not dotted numbers (the game reads each
part with `int()`, so `v0.11` compares as zero), an `ends` that is not after
`starts` or is already past, and a `min_version` above `max_version`.

**There is no update command, on purpose.** Which announcements a player has
confirmed is a list of ids on the player's own machine, so an edited row keeps
its id and is never shown again to anyone who confirmed it. To correct one, set
`archived_at` on the row in Supabase (the game asks only for rows where it is
NULL) and post a new one. Pulling and listing are still done in the dashboard.

---

## Analytics

| Command | Access | Parameters |
|---|---|---|
| `/stats players` | — | `players?` (New playtesters / Everyone but us / Everyone, default New playtesters). Who is playing and where their time goes, drawn as an image. Replaced `/stats active_players` and `/stats engagement` 2026-09-28 |
| `/stats leaderboard` | — | `limit?` (default 10, max 25), `hero?`*, `players?` (default Everyone), `mode?` (Boss Rush / Classic runs / Both modes, default Boss Rush, game 2026-12-11). Each player's best run, ranked, drawn as an image. `player:` and `version:` were dropped 2026-09-29 |
| `/stats player` | — | `player`*. One player's profile, drawn as an image: runs, wins (beat act 4), best combo and time; a bar per hero split by furthest act; most drafted and what they made in the Codex; their survey answers and newest comments |
| `/stats breakdown` | — | `by`* (hero / ritual / version), `players?` (New playtesters / Everyone but us / Everyone, default New playtesters), `mode?` (default Boss Rush). Drawn as an image. Replaced `/stats hero` and `/stats version`, then `/stats habits`, 2026-09-28 |
| `/stats bosses` | — | `players?` (New playtesters / Everyone but us / Everyone, default New playtesters), `mode?` (default Boss Rush), `fights?` (All fights / Combat and final / Elites, default All). Every boss's win rate by act, drawn as an image |
| `/stats links` | — | `players?` (default New playtesters). Links per regular and boss turn, link types (one-card links their own row) and average length by type. Image |
| `/stats surveys` | — | `players?` (default Everyone but us). In-game survey answers: response rate by screen, then a donut per question. A wide image (two card-widths) |
| `/stats surveys_histograms` | — | `players?` (default Everyone but us). The same answers for trends, every question a smoothed distribution: "I understood how to play" a curve per run, run / fight fun and visuals / UI overlapping, run and fight difficulty summed. A square image, three charts across |
| `/stats paths` | — | `days?` (default 14), `runs?` (default 4), `version?` (only players whose first run was on that build). New players who started in the last `days`: their tutorial (beat / lost to / left before its boss), each lesson they played (finished, kept playing to an act, or left), then each regular run, blue if it beat their best on that hero and ritual, amber if it ended in the same act, red-orange if earlier, until they stop. A player who skipped the lessons goes straight to Run 1. Image. Also the daily report's second image (4 runs) |
| `/stats sessions` | — | none. New players by the patch version of their first launch: the share who launched the game 2+ times, one column per version (newest 10), outlined while a player on it started under a day ago. From 0.10.5, when launches began recording. Image. Service-role key only |
| `/stats card_conversions` | — | none. Cards and aspects new players drafted in their first session, ranked together by the share of those players who played a game in a later session: seven most, seven least, flagged against the players who did not draft each one. Needs `2026-10-09_card_conversion_view.sql`. Image. Service-role key only |
| `/stats item` | — | `item`* (a live boss, card, aspect, rite or hero), `by?` (version / ritual / hero, default version; not hero for a hero), `players?` (default New playtesters). One item's rate per group against the rest of its kind there, in its own colour beside its face or art. Image |
| `/stats all` | 🔒 | `player?`* (default: most games), `daily?` (default true). Runs every report above with its defaults (`/stats item` on the most-fought boss), then a preview of yesterday's daily report, then a summary naming every report that replied with text (an error, "not migrated" or "no data") instead of an embed. For checking the reports after a change. The daily preview never touches `daily_update_state.json`, so it cannot claim or skip a scheduled send. `stats.ALL_REPORTS` is the list; `test_command_registration` fails if a new report is missing from it |
| `/stats scoreboard` | — | — |
| `/stats draft picks` | — | `players?` (default New playtesters). Pick rates by type (packs included, where picked means opened), each kind of draft pack, element, valence, and each embellishment kind against bare cards. Image |
| `/stats draft items` | — | `players?`. The five most and five least picked cards, then aspects, then rites, each against its own type (5+ offers). Image |
| `/stats draft pool` | — | — (content, no cohort). What the shipped draft decks hold, in the element colours. Image |
| `/daily_update` | 🔒 | `enabled`, `send_time?` (HH:MM, default 12:00), `utc_offset?` (default -6) |
| `/daily_update_repost` | 🔒 | `date` (YYYY-MM-DD, Central Time, before today). Posts that day's daily report here. Touches no schedule state |
| `/daily_reports` | 🔒 | `enabled`, `send_time?` (HH:MM, default 12:00), `utc_offset?` (default -6). The daily survey-answers image, since its last post. The daily report carries the same card for its day since 2026-11-03 |
| `/live_reports` | 🔒 | `enabled`. New player reports, survey comments and crashes (not developers'), every 10 minutes |

All `/stats` subcommands reply with an **embed** — an aligned table for the
multi-row views, labelled fields for the single-row ones. They are open to anyone
in the guild. They dumped raw `json.dumps` into a code fence until 2026-08-27,
which was complete and nearly unreadable.

What the formatting fixes rather than decorates:

- **`avg_combo_log10` renders as `10^4.8`.** It is an order of magnitude, not an
  average. Printed raw as `4.78` beside `max_combo: 652298` it reads as an
  average combo of about five, which is the exact misreading
  [ANALYTICS.md](ANALYTICS.md) warns about.
- **Every image report states its population and version cutoff in its
  header** and its counts beside its numbers. None carries a text footer since
  2026-10-02. `/stats breakdown by:version` respects the cutoff too since
  2026-09-28: comparing the releases the current playtesters played (fixes,
  rebalances, a new wave let in) is its job, not comparing with 0.7.0.

Big combos are compacted (`652.3K`, `53.3T`), playtime reads as time (`13m`,
`2.1h`), and an empty value is `—` rather than `None`.

`/stats scoreboard` (2026-08-31) reports the end-of-turn bonus axes — Precision,
Overdraw, Overload — as three tables of act x axis: how often each crossed its
threshold, what it averaged against the threshold in force, and which one
actually paid. Only the winner pays, never the sum, so the "which axis paid"
row sums to 100%: an axis can clear its threshold constantly and still never pay
because another crowds it out, which is invisible in the hit rates alone.

It reads `turn_scoreboard_view`, the one view that does not apply the cutoff,
and states no cutoff. The view filters
`bonus_key is not null` rather than a version — the columns postdate `0.9.1`
and are NULL on every earlier run, so they date themselves. An unmigrated view
is named in the reply rather than shown as "no data": "not migrated" and "no
turns yet" are different problems. Every `/stats` report does the same, and
only for a view that is really absent: any other failed read replies with the
database's own error (`stats._read_failed`, see
[ARCHITECTURE.md](ARCHITECTURE.md#failures-raise-only-genuine-emptiness-returns-)).

The turn counts sit in a caption under the hit-rate table instead of a fifth
column, and the thresholds under the counts table, purely for width — both
tables land at 21 characters, inside the measured wrap point. `sum()` of
`turns_sampled` is NOT the sample size: every scored turn produces one row per
axis plus a rollup row, so the column totals six times the real count.
`stats_format.scoreboard_sample()` reads it off a single rollup row instead.

The three draft replies were grouped under **`/stats draft`** on 2026-09-03 —
`composition`, `rates` and `breakdown`. They are grouped, **not merged**: the
composition is content with no games behind it and no cutoff, the two rate
replies are games at `0.9.10`+, and one reply states one population. See
[ANALYTICS.md](ANALYTICS.md#why-these-are-three-commands-and-not-one).

`/stats draft breakdown` is new: card pick rate by element and by valence, from
`draft_dimension_rates_view`. It aggregates from `draft_items` rather than
grouping `draft_rates_view`, whose `having count(*) >= 5` floor would bias every
bucket toward frequently-offered cards. An unmigrated view is named in the reply
rather than shown as "no data".

`/stats draft embellishments` (2026-09-04) reads
`draft_embellishment_rates_view`: bare vs embellished pick rate, the gap between
them stated in percentage **points**, then break-downs by kind, by enhancement
name and by attribute name. It is the first reply that can say whether the
**Craft** level-up reward buys anything.

Two things about it that are not true of its neighbours:

- **It excludes reserved offers**, which no other draft view does. This changes
  nothing — the reserve mechanic was retired on 2026-09-04 and had been
  unreachable since 0.7, so no offer above the cutoff is reserved (see
  [ANALYTICS.md](ANALYTICS.md#embellished-cards)). The reply does not warn about
  it for that reason.
- **An empty reply is expected for a while.** The view filters
  `embellished is not null`, so it holds nothing until runs from the first
  client version that records the columns land.
  The reply distinguishes that from an unmigrated view, which it names.

⚠️ **`/stats draft rates` was showing no numbers at all.** `draft_rates` had no
entry in `stats.COLUMNS`, so `table()` kept the view's own column order —
`item_type`, `item_id`, `item_name`, `element`, `valence`, and only then the
five rate columns — and trimmed from the right until it fitted. Every rate came
off, leaving a list ranked by a number it did not show. Fixed 2026-09-03; this
is the exact failure the `COLUMNS` dict was introduced to prevent for
`avg_combo_log10`, and the entry was simply never added.

`/stats draft composition` was `/stats draft_pool`, and `/stats draft_deck`
before that. It still reads
`draft_deck_view` — the command was renamed, the view was not, so the bot works
whether or not the migration below has been applied. Its `events` column was
permanently zero until `db/migrations/2026-08-27_draft_pool_include_rites.sql`
in the game repo widened the view to `usage_type in ('draft', 'rite')`; the Rites
deck (id 36) was excluded by a filter that predated its usage type. That usage
type is `weighted` since 2026-09-15, and the view reads only `weighted`
(`2026-09-15_drop_rite_usage_type.sql`).

Since 2026-09-03 it renders the element and valence splits as **bar charts**,
the element one coloured to the game's own element colours inside an ` ```ansi `
fence. They are distributions, and `1v 23 · 2v 26 · 3v 20` makes you do the
division yourself to see the shape.

**Rites get their own field**, never the contents line. They *are* drafted, but
they are templates drawn with replacement into `floor(0.7·pool/6.3)` ≈ 21
injected slots, not pool members present once each — so `22` and `136` are
different quantities and their sum is meaningless. The field reports templates,
weights, and the share of templates that miss a given run (~38%). See
[ANALYTICS.md](ANALYTICS.md#rites-templates-not-pool-members).

`/stats draft breakdown` compares card, aspect and rite **pick rates** directly.
That is fair where a raw pick count is not: a rate is conditional on the item
being offered, so the injection budget divides out.

⚠️ **The valence field used to be short by 28 cards.** It read `range(1, 7)`
against a view that had a column per valence and only six of them, so the four
pool cards above valence 6 and the 24 with no valence were counted by nothing
and shown by nothing — 108 of 136 cards, presented as a complete distribution.
`db/migrations/2026-09-03_draft_pool_histograms.sql` in the game repo replaces
those columns (and `anima`/`blood`/`sol`/`combo`) with jsonb histograms keyed by
the value, so nothing can fall outside them. **Until it runs**, the command
falls back to the old columns and says *"incomplete"* under both charts rather
than drawing a partial distribution as a whole one. Full account in
[ANALYTICS.md](ANALYTICS.md#the-draft-pool-2026-09-03).

> The views behind `/stats` were rebuilt on 2026-08-26 — a cutoff enforced in
> one place, `restart` runs and co-op duplicates excluded, and combo averaged in
> log space as **`avg_combo_log10`** (an order of magnitude, not a linear mean).
> The cutoff moved to `0.9.10` on 2026-09-25. Read [ANALYTICS.md](ANALYTICS.md)
> before quoting a number: the trustworthy dataset is still only a couple of runs
> deep, so most of these will be thin or empty until there is play at `0.9.10`+.

`/daily_update` posts one image since 2026-09-29 (see ANALYTICS.md § The daily report). It is per-channel: enabling it in a channel registers that channel
with its own send time, and the report covers the previous day (Central Time, daylight saving included). Every day
it missed (bot down, or a report that would not build) is sent late, oldest
first, up to 7; a report that will not build is said in the channel once.
Disabling preserves the dedup date so re-enabling the same day doesn't re-send,
and re-enabling does not backfill the days it was off. `/daily_update_repost`
posts any one past day by hand.

The report reads the turn-grain tables for links-per-turn, boss outcomes and
level-up pick rates. Those are **service-role only** — on an anon key those
sections say "unavailable" rather than silently reporting zero. See
[ANALYTICS.md](ANALYTICS.md#the-daily-report).

`/live_reports` (2026-10-07) posts new **player reports**, **survey comments**
and **crashes** to the channels it is enabled in, every 10 minutes
(`azoth_commands/live_reports.py`). Each cycle sends at most one embed of each
kind, oldest first, a row per field, and **nothing** when nothing is new.

- **Player text is never cut** (since 2026-10-08; it was cut to 200
  characters, the email to 40). A row whose text runs past Discord's 1024 per
  field continues in more fields (named with a zero-width space), always
  whole rows to a message. A row too long for a whole message (6000) posts on
  its own with a note and its full text attached as `<kind>-<id>.txt`.
- **Player reports**: every `report_type` but `crash` (bug, feature request,
  accessibility, content idea). The field is named by the type and category,
  then holds the player's text and player · version · time · contact.
- **Survey comments**: survey rows with a comment, named by the question, then
  the comment and answer · player · version · time · contact (the email the
  card offers after a negative answer; since 2026-10-08). The one-click
  answers are counted in the daily image below.
- **Crashes**: `report_type = 'crash'`, **except developer accounts**
  (`players.developer`, Turner and Caleb). Measured 2026-10-07, ~700 crash
  reports in two weeks came from our own sessions (GUT runs, dev probes,
  scratch scripts) against ~9 from anyone else. A crash with no player (sent
  before the install registered) is posted: that is a new player. The field is
  `Crash #id · game_state`, then the error line and its `at:` line pulled out
  of `error_message` (an unclean exit with nothing found in the log says so),
  then player · version · time · OS. The developer filter is done in Python
  over a read of up to 200 crashes, because PostgREST cannot join `players`
  and this postgrest has no `or_` to keep the rows with no player.
- **Per channel, a watermark per kind** (`last_report_id`, `last_survey_id`,
  `last_crash_id`, in `live_reports_state.json`), each advanced only after a
  message is out and only past the rows it carried. The crash watermark also
  moves past developer crashes once read, without a message. A failed send is
  retried the next cycle; a failure on one kind never holds another back, and
  crashes go last so a burst of them never delays a report a player wrote. No
  day is claimed: posting is what every cycle is for.
- **A backlog** (the bot was down) drains at three embeds of ten per kind per
  cycle, with a footer saying how many are still waiting. The startup pass runs
  one cycle at once.
- **A missing watermark** starts at the highest `last_report_id` /
  `last_survey_id` in `daily_reports_state.json`, which is where the daily post
  stopped carrying them, so the switch neither repeats nor drops anything.
  Crashes, which the daily post never carried, and a bot with no daily state
  start at the newest row, never id 0. A table that cannot be read leaves its
  watermark unset until a later cycle can.

`/daily_reports` posts **one image a day** (`stats_cards.survey_answers_card`):
every survey shown since the last post, everyone included, a line per question
with its answers and answered/shown. Until 2026-10-07 it was the daily feedback
post and also carried ten reports and ten survey comments a day; those moved to
`/live_reports`. Its old `last_report_id` / `last_survey_id` stay in its state
file, unread by it, as `/live_reports`' starting point.

It keeps its own state (`daily_reports_state.json`) with two fields that fail in
opposite directions on purpose: the day is claimed *before* sending, so a failed
send never re-fires every 10 minutes, while `last_survey_tally_id` advances only
after the image is out and covers every row it counted, so a failed send or a
day the bot was down is counted in the next post instead of lost.

Questions and answers come from `azoth_logic/survey_labels.py`; **add a new game
question there**, or it shows as its raw id. Player text is truncated,
markdown-escaped and sent with `AllowedMentions.none()` — anyone holding the
anon key can insert a report. Both need the service-role key; on anon they fail
loudly rather than posting nothing.

---

## Quick index

**Open to any guild member:** `/show`, `/render`, `/rules`, `/search`,
`/decks`, `/show_deck`, `/render_deck`, `/render_hand`, `/cache status`, and all
of `/stats`.

**Authorized users only:** every `create_*` and `update_*`, `/place`,
`/remove`, `/cache clear`, `/bulk_apply`, `/announce`, `/daily_update`, `/daily_update_repost`, `/daily_reports`, `/live_reports`.

**Removed 2026-08-26:** all 10 commands for the two retired content types, along with their
modules. Both content types are retired — see [AZOTH.md](AZOTH.md#ritual-means-two-different-things-one-of-them-is-dead).

**Renamed 2026-08-27:** `/get` → `/show`, `/get_deck` → `/show_deck`,
`/stats draft_deck` → `/stats draft_pool` → `/stats draft composition`, and
`/stats draft_rates` → `/stats draft rates`. The old names are asserted gone in
`tests/test_command_registration.py`.

**Removed 2026-08-27:** all four `/delete_*` commands — see
[Deletion](#deletion--removed-2026-08-27). Nothing deletes content now.

**Merged 2026-12-02:** `/bulk_insert` and `/bulk_update` → `/bulk_apply`
(see [Bulk ingest](#bulk-ingest)). The old names are asserted gone in
`tests/test_command_registration.py`.

**Hidden 2026-08-27:** `/postpone` — commented out in
`azoth_commands/decks.py`, see [Deck curation](#hidden-2026-08-27-postpone).
`/stage` and `/merge_staging` were hidden with it and rebuilt 2026-10-13.

**Replaced 2026-12-20:** `/add_to_deck`, `/remove_from_deck`,
`/bulk_add_to_deck`, `/stage` and `/merge_staging` → `/place` and `/remove`
(see [Deck curation](#deck-curation-one-pool-deck-per-item)). The old names are
asserted gone in `tests/test_command_registration.py`.

**Retired 2026-08-26:** all `/*_hero` commands. `heroes.py` is deliberately not
attached in `azoth_commands/__init__.py` — see
[CARD_RENDERING.md § Retired](CARD_RENDERING.md#retired).
