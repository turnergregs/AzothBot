# Testing

AzothBot uses **pytest**. 1294 tests, all offline — nothing in the suite touches
the live database.

```bash
.venv/bin/python -m pytest              # everything
.venv/bin/python -m pytest tests/test_daily_update.py
.venv/bin/python -m pytest -k "flood"   # by name
```

Added 2026-08-26. Before that there was no suite at all.

| File | Tests | Covers |
|---|---|---|
| `tests/test_card_render.py` | 81 | The card face: geometry from `card.tscn`, the inline icons (one symbol height, the hexagon anchor, tags that widen, numbers on a shared base, weapon tokens with no table entry, and / or as bold words), the blob border (element colour, the catalyst rainbow, the badge lobe, a split on the mirrored blobs), the corner badges (damage in the element colour past the card's edge, the upgraded number, Magnify and Magnify below the damage), the escalate leading the text, the measured constants |
| `tests/test_typesetter.py` | 7 | The port of the game's typesetter, **against the game**: every shipped text's size and breaks as the game chose them (`tests/fixtures/typeset_reference.json`), centring on the ink, the lone icon, the lobe margins and their running minimum, the smallest-size spill, clinging words |
| `tests/test_weapons.py` | 2 | A weapon's numbers (the row's own key over the Weapon property, as an upgrade tier writes). The escalate is authored text since the game's 2026-10-27 rollout; `test_card_render` checks the old fields add nothing |
| `tests/test_fate_render.py` | 58 | Aspects and rites: backgrounds, mask recolouring, the reversed aspect palette, and that `rites.py` binds no table name |
| `tests/test_rite_schema.py` | 12 | Which side of the `events` -> `rites` rename the database is on: a missing-table error (PGRST205 or 42P01) means before, any other failure raises rather than guessing old, the answer is cached yet a migration applied while running is picked up, a change of side is printed, and both spellings map to the current one |
| `tests/test_supabase_helpers.py` | 46 | The access layer: the RLS pre-flight guard, raise-don't-swallow, query construction, deck item refs |
| `tests/test_daily_update.py` | 87 | The daily report: turn-grain aggregation, send/claim ordering, state file, scheduling, embed limits, the due-channel sweep surviving a failure, the backlog of missed days, the failure notice, and draft packs |
| `tests/test_helpers.py` | 39 | Key-role detection, autocomplete degradation, filename slugging, embed packing, replies kept to one message, missing-asset guidance |
| `tests/test_search.py` | 30 | `/search` filters, the deep `actions`/`triggers`/`properties` scan, sort orders |
| `tests/test_bulk_report.py` | 57 | Bulk diffs: changed-fields-only, jsonb shape not contents, announced truncation; the `/bulk_apply` report driven by each result's `section` (new rows listed, updates diffed and rendered, deck additions listed, updates labelled by id so two of one name stay apart) |
| `tests/test_placement.py` | 36 | One pool deck per item (`/place`, `/remove`, `/bulk_apply`'s check): decks found by usage type with no deck id, `/place` adding to the new deck before removing every other pool copy (Base included) and leaving starter / curse decks alone, extra copies in the deck dropped, Base refused for an aspect, Rite, weapon or XP card without `confirm_base`, `/remove` emptying every pool deck, and `check_bulk` refusing two pool decks, a second copy, an existing item already in another pool deck, and Base for those kinds without `base_only` (which is stripped before the call) |
| `tests/test_command_registration.py` | 53 | **What the cog actually exposes**, and that no name in it is undefined at runtime (and that `/bulk_insert` / `/bulk_update` are gone and `/bulk_apply` is reachable, 2026-12-02; that the five deck commands `/place` and `/remove` replaced are gone, 2026-12-20) |
| `tests/test_art_cache.py` | 32 | Both caches: content-hash render keys, art TTL, invalidation after a re-upload |
| `tests/test_content_get.py` | 31 | The `/show` embed: which fields show, which are deliberately omitted — plus `/rules`, which carries exactly the four `jsonb` fields `/show` drops |
| `tests/test_stats_format.py` | 36 | `/stats` rendering: `avg_combo_log10` as an order of magnitude, compacted combos, the scoreboard carrying its denominator |
| `tests/test_holo.py` | 18 | The holographic sheen: constants taken from the MATERIAL not the shader defaults, `_metallicness` extrapolating past 1, white tinting (the catalyst bug) while staying weaker than saturated colour |
| `tests/test_upgrades.py` | 33 | The engine's upgrade rules, transcribed: tier selection and gaps, `_added` append semantics, replace-before-add ordering, and cards that upgrade into aspects |
| `tests/test_taxonomy.py` | 26 | The vocabularies that were six tables: canonical lists match the game, in-use values are unioned in, a failed read never loses the hardcoded list |
| `tests/test_bulk_apply.py` | 54 | The client half of the transactional bulk write: a file the one-pool-deck check refuses never reaching the function and `base_only` stripped before it, payload passed through unmangled with no `mode`, malformed input refused without a round trip (the pre-2026-12-02 tables-at-the-top shape, an insert with an `id`, an update without a numeric `id`, `new_name`, an update of only `id`, a malformed `add_to_decks`), a new row's own `add_to_decks` lifted into the section (one entry per deck, the key off the row, the caller's payload untouched) and refused when malformed, database errors made readable |
| `tests/test_content_index.py` | 31 | The autocomplete index: TTL, explicit invalidation, ref encoding, match ranking — and **liveness**: retired content hidden, `/place` still seeing it, a live name beating a retired one, and the empty-live-set fallback that stops a failed deck read from hiding all 626 rows |
| `tests/test_deck_render.py` | 39 | Grid and hand layout (a badged card drawn the size of its neighbours, its badge in a shared margin), art deduplication, per-kind bucket routing — plus the upgrade comparison: gif-vs-png selection, a still side holding while the other animates, and cache keys that cover both faces |
| `tests/test_placeholders.py` | 25 | The `{...}` display placeholders, transcribed from the game's own suite: flat odds for every live row, Godot's half-away-from-zero rounding, and a malformed or run-state token staying visible |
| `tests/test_sync_assets.py` | 13 | The vendored-asset sync, the two files it parses out of the game (the border's blobs, negative offsets included, and the weapon badge's wording), and the shader-exported backgrounds it deliberately cannot sync |
| `tests/test_procedural_art.py` | 60 | Procedural art (`image_data.art`): the numpy port against GPU samples of the game's own shader (`tests/fixtures/procedural_art_reference.json`) for every family, silhouette, warp, Neumann circles and the wobble, colour zones included; and the routing: art wins over `image`, is never downloaded, animates with no bytes, and misses the render cache when it changes |
| `tests/test_announcements.py` | 40 | `/announce`: what is refused before it reaches every player (an over-long body, unpaired or mis-cased `[term]` tags, a version that is not dotted numbers, an end that is past or not after the start), times stored in UTC, only the given columns sent so the table's defaults apply, and the command body itself run against a fake interaction: unauthorized, preview and refused input all write nothing |

## What these tests are for

Most are **regression tests for specific production bugs**, each named at its
site with the date and the failure. Four came from real incidents:

| Incident | Pinned by |
|---|---|
| **2026-06-30** — `unsupported operand type(s) for +: 'int' and 'str'` when enabling the daily update. `level_reached` (bigint) + `highest_combo` (**text**) | `test_draft_stats_survives_a_text_combo_end_to_end` |
| **2026-06-19** — ~30 duplicate messages. The day was claimed only *after* a successful send, so a send that failed partway left nothing claimed and the 10-minute loop retried forever | `test_failed_send_does_not_re_fire` |
| **2026-09-01** — the daily report stopped silently and permanently. An exception out of `_claim_and_send` reached `tasks.Loop`, which prints and **re-raises** anything outside its five connection-ish types, ending the loop for the life of the process | `test_a_failing_channel_does_not_kill_the_sweep`, `test_the_sweep_retries_on_the_next_cycle_after_a_failure` |
| **2026-09-29/30** — two reports never arrived with the bot up. A pack offer (`item_type 'pack'`, no `item_id`) made the name lookup query `public.packs`; every retry raised, the day moved on at midnight, and only the newest day was ever sent | `test_a_pack_is_named_by_its_kind_and_never_looked_up`, `test_a_report_that_will_not_build_holds_the_later_days_and_says_so`, `test_every_missed_day_is_owed_oldest_first` |

The rest guard invariants that are easy to break while producing plausible
numbers — zero-node turns staying in the denominator, skips not counting as
links, boss and regular turns staying apart, reward rates dividing by offers.

## The suite is mutation-tested

A passing suite proves nothing on its own. Every fixed bug was **reintroduced**
one at a time to confirm the tests actually fail:

```
June 30: int + str combo score            CAUGHT
June 19: claim AFTER send                 CAUGHT
zero-node turns dropped from denominator  CAUGHT
skips counted as links                    CAUGHT
boss + regular turns pooled               CAUGHT
reward rate = raw pick count              CAUGHT
fetch_all swallows errors                 CAUGHT
RLS pre-flight guard removed              CAUGHT
unknown key treated as privileged         CAUGHT
soft_delete returns None again            CAUGHT
retired types parse as deck refs          CAUGHT
limit no longer pushed to server          CAUGHT
```

The 2026-09-01 round, on the daily-report loop:

```
per-channel guard removed (the original bug)  CAUGHT
per-cycle guard removed                       CAUGHT
malformed state entry surfaces as a traceback CAUGHT
```

The third needed the test rewritten to catch it. As first written it asserted
only that the good channel still went out — which the per-channel guard already
delivers, so removing the `isinstance` check left it green. What that check
actually buys is a *message* saying the config is malformed instead of an
`AttributeError` traceback, and the test had to assert that to mean anything.
**A guard that no mutant can kill is either redundant or mis-tested; find out
which before keeping the test.**

The 2026-08-27 round, covering the render overhaul's own defects:

```
create_card calls a deleted `renderer`     CAUGHT   (undefined-name scan)
/render defined but never attached to cog  CAUGHT
retired hero commands re-attached          CAUGHT
bulk report packed into one oversized embed CAUGHT
rite art fetched from the cards bucket     CAUGHT
aspect_colors rejects hex again            CAUGHT
forget_art becomes a no-op                 CAUGHT
sync_assets exits 0 on a missing background CAUGHT
```

The 2026-09-29 round, on `fetch_all` paging past PostgREST's 1000-row cap:

```
one request, no paging (the bug)          CAUGHT
paging over a sort with ties (no tiebreak) CAUGHT
range end read as inclusive               CAUGHT
unordered first page continued            CAUGHT
json column put in the tiebreak           CAUGHT
limit above the cap ignored               CAUGHT
small limit no longer one request         CAUGHT
```

The fake had to change first: its `range` only logged, and it returned every
row whatever was asked, so a one-request `fetch_all` passed against it. It now
caps a response at 1000 rows, reads `range` with 0.10.7's exclusive end, sorts
by the requested order, and can shuffle tied rows per request (`shuffle=`).

The first pass **missed** the June 30 mutant: the test exercised `_to_number` in
isolation while the bug lived at the call site. That is the failure mode to watch
for — a test of the helper is not a test of the code that uses it. An end-to-end
test through `_fetch_draft_stats` fixed it.

**Do this again after fixing a bug worth a test.** Reintroduce it, confirm red,
revert.

## Conventions

- **No network.** `tests/conftest.py` stubs the environment *before* any project
  module imports — `constants.py` calls `int(os.getenv(...))` unguarded at import
  and `supabase_client.py` raises on missing credentials, so a populated
  environment is required just to import. `load_dotenv()` does not override
  variables that are already set, so the stubs beat a developer's real `.env`.
  The stub `SUPABASE_URL` is a fake host: a test that accidentally makes a
  request fails loudly instead of writing to production.
- **The stub key decodes to `anon`.** Tests needing privileged reads
  `monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")` explicitly, which
  also documents which paths need it.
- **Fake PostgREST, not mocks.** `FakeSupabase` / `FakeQuery` in `conftest.py`
  mimic the query-builder chain and record calls, so tests can assert on the
  request that *would* have been sent (`fs.log["cards"]["filters"]`, and every
  executed request in `fs.log["cards"]["requests"]`). Like the server, it
  answers at most 1000 rows, reads `range` with an exclusive end and applies
  `order`.
- **Name the bug in the test.** A regression test whose docstring doesn't say
  what broke gets deleted by the next person who finds it inconvenient.
- **`pyflakes` is a test dependency.** `test_command_registration.py` shells out
  to it and fails on **undefined names only** — unused imports are historical,
  harmless and noisy, and failing on them would make the test something people
  disable. It is the only thing that sees a name deleted out from under its call
  sites without a live Supabase and a live gateway.

## Gaps

Honest list of what is **not** covered:

- **`public.bulk_apply` is not covered by pytest**, and cannot be — it is a
  plpgsql function, and the whole point of it is transaction behaviour the
  offline suite has no database to observe. It has its own verification instead:
  `db/tests/bulk_apply_test.sql` in the **game repo**, run against a throwaway
  Postgres. Its scenarios include the rollback cases that are the reason the
  function exists, and since 2026-12-02 the one-argument `bulk_apply(payload)`
  (sections, updates by id, deck stamps) and `decks_with_contents`' `updated_at`.

  ```bash
  createdb bulk_apply_scratch
  psql -q bulk_apply_scratch -f db/tests/bulk_apply_test.sql
  dropdb bulk_apply_scratch
  ```

  `tests/test_bulk_apply.py` covers only the client half. **Change the SQL and
  the pytest suite stays green** — run the script.
- **The turn-grain queries have never run against live `turns`.** The aggregation
  is tested against fixtures; the actual PostgREST calls are unverified because
  the tables need the service-role key. First real daily report is the check.
- **Command BODIES are still not executed.** `test_command_registration.py`
  checks two things about them statically — that every defined command reaches
  the cog, and that no name in the module is undefined — but nothing runs a
  command end to end, because that needs a Discord interaction harness. So a
  logic error inside a body still ships.

  Two consequences worth naming, because both are call sites whose *helper* is
  tested and whose *use* is not — the exact gap that let the June 30 mutant
  through on the first pass:

  | Untested call site | Tested helper |
  |---|---|
  | `cards.py` dropping cached art after `regenerate_image` | `art_cache.forget_art` |
  | `misc.py` sending a multi-embed bulk report | `helpers.pack_fields_into_embeds` |

- **Renders are not compared against Godot.** The layout constants are pinned, and
  the renders are checked for shape, colour and determinism — but no golden-file
  comparison against the game's own output runs in the suite. The calibration was
  done by hand with `tools/CardRenderTool.tscn` in the azoth repo, which needs a
  real display driver and so cannot run headless. Layout drift in `card.tscn`
  therefore fails only if it moves something a constant test asserts on.
  **The exception is procedural art's field**, which IS compared against the
  game: `tools/procedural_art_reference.gd` in the azoth repo samples the real
  shader on a GPU into a fixture, and `test_procedural_art.py` holds the port to
  it. The card around the art is still checked only as above.
- **The legacy renderers are uncovered.** `card_renderer.py` and
  `fate_renderer.py` (2,700 lines) have no tests. Both are archives, unreachable
  at runtime — see [CARD_RENDERING.md § Retired](CARD_RENDERING.md#retired) — so
  this is deliberate rather than outstanding.
- **No CI.** The suite runs locally only.
