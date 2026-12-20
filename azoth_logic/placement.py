"""Which pool deck each draftable item is in: `/place`, `/remove`, and `/bulk_apply`'s check.

ONE POOL DECK PER ITEM (2026-12-20)

A card, aspect or Rite the game deals from a pool is in exactly ONE pool deck:

  * **Base**: the unarchived base deck of the usage type that deals its kind
    (`draft` for cards and aspects, `weighted` for Rites). Dealt in every run,
    the tutorial's first included.
  * **A pack**: an unarchived `pack` deck, a lesson's (New: Aspects, ...) or a
    content pack. The game holds a pack's content back until the player has the
    pack, and adds it to the pool once they do (game repo,
    docs/ONBOARDING_PLAN.md § Pack decks, `OnboardingRules.withheld_from_run` /
    `pack_additions`).
  * **Staging**: the unarchived deck of usage type `staging`. Every build
    downloads it and none deals from it.

Until 2026-12 the base decks also held a copy of every pack item, for builds
from before onboarding that read no `pack` deck. Those builds are no longer
played, and a copy in Base beside one in a pack is what let Twofold (aspect 216)
be dealt before aspects were taught when its pack copy was never made: the base
deck alone looks complete. So placing an item removes it from every other pool
deck, the base copy included, and `/bulk_apply` refuses a second pool deck.

Decks are found by usage type, never by id: a pack added, renamed or
renumbered needs no change here. Starter, curse and custom decks are not pool
decks; nothing here writes to them, and a reply names them when they still hold
the item.

BASE IS A CHOICE FOR SOME KINDS

An aspect, a Rite, a weapon or a card that grants XP (a combo resource) in Base
is dealt before its lesson teaches it. Placing one there is refused unless the
call says so (`confirm_base`, or `base_only: true` in a `/bulk_apply` file). This
mirrors the game's `OnboardingRules.required_systems`, which the game skips once
pack decks exist, so the deck an item is in is the only thing that gates it.

WRITES

`/place` adds the item to its new deck BEFORE deleting the other copies, so it
is never out of the game halfway: a failure leaves it in two decks, and running
the command again finishes the move. The deletes are one request. PostgREST has
no transaction across requests, which is why the order matters.
"""
from __future__ import annotations

import supabase_helpers
from azoth_logic import rite_schema, weapons

# The usage types of the decks an item can live in.
BASE_USAGE = {"card": "draft", "aspect": "draft", "rite": "weighted"}
PACK_USAGE = "pack"
STAGING_USAGE = "staging"
POOL_USAGES = frozenset({*BASE_USAGE.values(), PACK_USAGE, STAGING_USAGE})

# The game's `OnboardingRules.COMBO_RESOURCES`: XP and the stats that feed it.
COMBO_RESOURCES = frozenset(
    {"combo", "combomult", "combobonus", "permacombo", "permamult", "permabonus"})

# `/bulk_apply`: on an inserted row or a deck entry, "Base is meant".
BASE_ONLY_KEY = "base_only"

# The values the `deck` picker sends for the two choices that are not one pack.
DECK_BASE = "base"
DECK_STAGING = "staging"
_PACK_PREFIX = "pack:"

_ITEM_COLUMNS = {
    "card": ["id", "name", "actions", "triggers", "properties"],
    "aspect": ["id", "name"],
    "rite": ["id", "name"],
}

_KIND_WORD = {"card": "cards", "aspect": "aspects", "rite": "Rites"}


class PlacementError(Exception):
    """Refused or failed. `lines` says what, and what state it left."""

    def __init__(self, lines: list[str]):
        self.lines = list(lines)
        super().__init__("\n".join(self.lines))


# ---------------------------------------------------------------------------
# Decks and items
# ---------------------------------------------------------------------------

def content_type_of(raw) -> str | None:
    """A `deck_contents.content_type` as card / aspect / rite, None for anything else."""
    if rite_schema.is_rite(raw):
        return "rite"
    return raw if raw in ("card", "aspect") else None


def _table(content_type: str) -> str:
    return supabase_helpers._db_content_type(content_type) + "s"


def is_pool_deck(deck: dict) -> bool:
    return (not deck.get("archived_at") and deck.get("type") == "base"
            and deck.get("usage_type") in POOL_USAGES)


def pool_decks() -> dict:
    """`id -> deck` for every pool deck."""
    return {d["id"]: d for d in supabase_helpers.fetch_all("decks", filters={"archived_at": None})
            if is_pool_deck(d)}


def _only_deck(decks: dict, usage_type: str, what: str) -> dict:
    found = [d for d in decks.values() if d.get("usage_type") == usage_type]
    if not found:
        raise PlacementError([f"No unarchived base deck has the usage type `{usage_type}` ({what})."])
    if len(found) > 1:
        names = ", ".join(f"`{d['name']}` (#{d['id']})" for d in found)
        raise PlacementError([f"{len(found)} decks have the usage type `{usage_type}` ({names}), "
                         f"so {what} is not one deck; archive all but one first."])
    return found[0]


def base_deck(decks: dict, content_type: str) -> dict:
    """The base deck that deals `content_type`. Raises PlacementError unless exactly one."""
    return _only_deck(decks, BASE_USAGE[content_type], f"the base deck for {_KIND_WORD[content_type]}")


def staging_deck(decks: dict) -> dict:
    return _only_deck(decks, STAGING_USAGE, "Staging")


def is_base(deck: dict) -> bool:
    return deck.get("usage_type") in BASE_USAGE.values()


def describe(deck: dict) -> str:
    """A deck as a reply names it: `New: Aspects` (pack), `Base Draft Deck` (base)."""
    usage = deck.get("usage_type")
    tag = {PACK_USAGE: "pack", STAGING_USAGE: "staging"}.get(usage, "base")
    return f"`{deck.get('name')}` ({tag})"


def _grants_combo(value) -> bool:
    """Whether `value` (actions or triggers, nested) gains a combo resource
    anywhere: the game's `OnboardingRules._grants_combo`."""
    if isinstance(value, dict):
        resource = value.get("resource")
        if isinstance(resource, str) and resource.lower() in COMBO_RESOURCES:
            return True
        return any(_grants_combo(item) for item in value.values())
    if isinstance(value, list):
        return any(_grants_combo(item) for item in value)
    return False


def needs_pack(content_type: str, row: dict) -> str | None:
    """Why `row` should not live in Base (a phrase for the reply), or None.

    Each is something a lesson teaches: in Base it is dealt before then."""
    if content_type == "aspect":
        return "an aspect"
    if content_type == "rite":
        return "a Rite"
    if content_type == "card":
        if weapons.is_weapon(row):
            return "a weapon"
        if _grants_combo(row.get("actions")) or _grants_combo(row.get("triggers")):
            return "a card that grants XP"
    return None


def resolve_item(value: str) -> tuple[str, dict]:
    """`(content_type, row)` for a picked ref (`card:447`) or a typed name.

    A typed name matching more than one row, of one type or across types, is
    refused rather than taking the first: the old `/add_to_deck` took the first
    match, and the wrong item moved is the wrong item gone from the game.
    """
    ref_type, ref_id = supabase_helpers.parse_item_ref(value)
    if ref_type:
        content_type = content_type_of(ref_type)
        rows = supabase_helpers.fetch_all(
            _table(content_type), columns=_ITEM_COLUMNS[content_type], filters={"id": ref_id})
        if not rows:
            raise PlacementError([f"No {content_type} #{ref_id}."])
        return content_type, rows[0]

    name = (value or "").strip()
    matches = [
        (content_type, row)
        for content_type in ("card", "aspect", "rite")
        for row in supabase_helpers.fetch_all(
            _table(content_type), columns=_ITEM_COLUMNS[content_type],
            filters={supabase_helpers.name_column_for(content_type): name})]
    if not matches:
        raise PlacementError([f"No card, aspect or rite is named `{name}`."])
    if len(matches) > 1:
        found = ", ".join(f"{content_type} #{row['id']}" for content_type, row in matches)
        raise PlacementError([f"`{name}` names {len(matches)} items ({found}); pick one from the list."])
    return matches[0]


def _item_rows(content_type: str, item_id) -> list[dict]:
    """Every `deck_contents` row holding the item, in any deck."""
    return [r for r in supabase_helpers.fetch_all(
                "deck_contents", columns=["id", "deck_id", "content_type"],
                filters={"content_id": item_id})
            if content_type_of(r["content_type"]) == content_type]


def _other_decks(rows: list[dict], pools: dict) -> list[str]:
    """Names of the non-pool decks holding the item (starter, curse, custom, archived)."""
    ids = {r["deck_id"] for r in rows if r["deck_id"] not in pools}
    if not ids:
        return []
    return sorted(d["name"] for d in supabase_helpers.fetch_all("decks", filters={"id": list(ids)}))


def _by_deck(rows: list[dict], pools: dict) -> list[dict]:
    """The pool-deck rows, grouped: `[{deck, ids}]` by deck name."""
    grouped: dict = {}
    for row in rows:
        deck = pools.get(row["deck_id"])
        if deck is not None:
            grouped.setdefault(deck["id"], {"deck": deck, "ids": []})["ids"].append(row["id"])
    return sorted(grouped.values(), key=lambda g: g["deck"]["name"])


def _stamp(decks: list[dict], warnings: list[str]) -> None:
    """`updated_at` on every deck whose contents changed, so the game refreshes it."""
    for deck in decks:
        try:
            supabase_helpers.update_record("decks", deck["id"], {})
        except supabase_helpers.SupabaseQueryError as e:
            warnings.append(f"`{deck['name']}` changed but its `updated_at` was not stamped "
                            f"({e}); the game may keep its cached copy until the next change.")


def _delete(groups: list[dict]) -> None:
    ids = [row_id for group in groups for row_id in group["ids"]]
    if ids:
        supabase_helpers.delete_deck_contents(ids)


# ---------------------------------------------------------------------------
# The deck picker
# ---------------------------------------------------------------------------

def deck_choices(text: str) -> dict:
    """`label -> value` for `/place`'s `deck` autocomplete: Base, Staging, then each pack
    by name with what it holds. At most 25 (Discord's cap)."""
    decks = pool_decks()
    counts: dict = {}
    for row in supabase_helpers.fetch_all(
            "deck_contents", columns=["deck_id", "content_type"],
            filters={"deck_id": list(decks)} if decks else None):
        kind = content_type_of(row["content_type"])
        if kind:
            counts.setdefault(row["deck_id"], {}).setdefault(kind, 0)
            counts[row["deck_id"]][kind] += 1

    def held(deck_id) -> str:
        kinds = counts.get(deck_id, {})
        return ", ".join(f"{n} {_KIND_WORD[k]}" for k, n in sorted(kinds.items())) or "empty"

    choices = {
        "Base: dealt in every run, the tutorial included": DECK_BASE,
        "Staging: downloaded, never dealt": DECK_STAGING,
    }
    packs = sorted((d for d in decks.values() if d.get("usage_type") == PACK_USAGE),
                   key=lambda d: d["id"])
    for deck in packs:
        choices[f"Pack: {deck['name']} (#{deck['id']}) · {held(deck['id'])}"[:100]] = \
            f"{_PACK_PREFIX}{deck['id']}"
    needle = (text or "").lower()
    return {label: value for label, value in choices.items() if needle in label.lower()}


def _target_deck(value: str, content_type: str, decks: dict) -> dict:
    """The deck a `deck` value means for an item of `content_type`."""
    value = (value or "").strip()
    if value.lower() == DECK_BASE:
        return base_deck(decks, content_type)
    if value.lower() == DECK_STAGING:
        return staging_deck(decks)
    if value.startswith(_PACK_PREFIX) and value[len(_PACK_PREFIX):].isdigit():
        deck = decks.get(int(value[len(_PACK_PREFIX):]))
        if deck is None or deck.get("usage_type") != PACK_USAGE:
            raise PlacementError([f"No live pack deck #{value[len(_PACK_PREFIX):]}."])
        return deck
    # Typed: a pack's name.
    packs = [d for d in decks.values()
             if d.get("usage_type") == PACK_USAGE and d["name"].lower() == value.lower()]
    if len(packs) == 1:
        return packs[0]
    if len(packs) > 1:
        raise PlacementError([f"{len(packs)} live packs are named `{value}`; pick one from the list."])
    raise PlacementError([f"`{value}` is not a pool deck. Pick Base, Staging or a pack from the list."])


def _suggest_pack(content_type: str, decks: dict) -> str:
    """The pack holding the most of `content_type`, as a hint for a refusal."""
    packs = [d for d in decks.values() if d.get("usage_type") == PACK_USAGE]
    if not packs:
        return ""
    counts: dict = {}
    for row in supabase_helpers.fetch_all(
            "deck_contents", columns=["deck_id", "content_type"],
            filters={"deck_id": [d["id"] for d in packs]}):
        if content_type_of(row["content_type"]) == content_type:
            counts[row["deck_id"]] = counts.get(row["deck_id"], 0) + 1
    if not counts:
        return ""
    best = max(counts, key=lambda deck_id: (counts[deck_id], -deck_id))
    return f" The pack holding the most {_KIND_WORD[content_type]} is {describe(decks[best])}."


# ---------------------------------------------------------------------------
# /place
# ---------------------------------------------------------------------------

def place_plan(item_value: str, deck_value: str, confirm_base: bool = False) -> dict:
    """What `/place` would do. Reads only. Raises PlacementError.

    Returns `{"content_type", "item", "target", "add": whether the target gets a
    copy, "remove": [{deck, ids}] the other pool decks' rows, "elsewhere": names
    of non-pool decks holding it}`. Nothing to do when `add` is false and
    `remove` empty.
    """
    decks = pool_decks()
    content_type, item = resolve_item(item_value)
    target = _target_deck(deck_value, content_type, decks)

    if is_base(target) and not confirm_base:
        reason = needs_pack(content_type, item)
        if reason:
            raise PlacementError([
                f"`{item['name']}` is {reason}: in Base it is dealt in every run, before "
                f"the lesson that teaches it. Pick its pack, or set `confirm_base` if Base "
                f"is meant.{_suggest_pack(content_type, decks)}"])

    rows = _item_rows(content_type, item["id"])
    pool_rows = [r for r in rows if r["deck_id"] in decks]
    in_target = [r for r in pool_rows if r["deck_id"] == target["id"]]
    others = [r for r in pool_rows if r["deck_id"] != target["id"]]
    # Extra copies in the target go too: one deck, one copy.
    extra = in_target[1:]
    return {"content_type": content_type, "item": item, "target": target,
            "add": not in_target,
            "remove": _by_deck(others + extra, decks),
            "elsewhere": _other_decks(rows, decks)}


def place_apply(plan: dict) -> list[str]:
    """Carry out `place_plan()`. Returns warnings; raises PlacementError on a failed write."""
    target = plan["target"]
    if plan["add"]:
        try:
            supabase_helpers.create_record("deck_contents", {
                "deck_id": target["id"],
                "content_id": plan["item"]["id"],
                "content_type": supabase_helpers._db_content_type(plan["content_type"])})
        except supabase_helpers.SupabaseQueryError as e:
            raise PlacementError([f"Adding to {describe(target)} failed: {e}",
                             "Nothing was changed."]) from e
    try:
        _delete(plan["remove"])
    except supabase_helpers.SupabaseQueryError as e:
        left = ", ".join(describe(g["deck"]) for g in plan["remove"])
        raise PlacementError([
            f"`{plan['item']['name']}` was added to {describe(target)}, but removing it "
            f"from {left} failed: {e}",
            "It is in both for now. Run `/place` again to finish the move."]) from e
    warnings: list[str] = []
    touched = ([target] if plan["add"] else []) + [g["deck"] for g in plan["remove"]]
    _stamp(touched, warnings)
    return warnings


def place_report(plan: dict, warnings: list[str] = ()) -> str:
    name = f"`{plan['item']['name']}`"
    target = describe(plan["target"])
    if not plan["add"] and not plan["remove"]:
        lines = [f"ℹ️ {name} is already only in {target}. Nothing was changed."]
    else:
        lines = [f"📦 Placed {name} in {target}"]
        if plan["remove"]:
            out_of = ", ".join(
                describe(g["deck"]) + (f" ×{len(g['ids'])}" if len(g["ids"]) > 1 else "")
                for g in plan["remove"])
            lines.append(f"• Out of: {out_of}")
        elif plan["add"]:
            lines.append("• It was in no pool deck")
    if plan["elsewhere"]:
        still = ", ".join(f"`{deck}`" for deck in plan["elsewhere"])
        lines.append(f"• Also in: {still} (not pool decks; left as they are)")
    lines += [f"⚠️ {warning}" for warning in warnings]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# /remove
# ---------------------------------------------------------------------------

def remove_plan(item_value: str) -> dict:
    """What `/remove` would do. Reads only. Raises PlacementError.

    Returns `{"content_type", "item", "remove": [{deck, ids}], "elsewhere"}`."""
    decks = pool_decks()
    content_type, item = resolve_item(item_value)
    rows = _item_rows(content_type, item["id"])
    return {"content_type": content_type, "item": item,
            "remove": _by_deck(rows, decks),
            "elsewhere": _other_decks(rows, decks)}


def remove_apply(plan: dict) -> list[str]:
    try:
        _delete(plan["remove"])
    except supabase_helpers.SupabaseQueryError as e:
        raise PlacementError([f"Removing `{plan['item']['name']}` failed: {e}",
                         "Nothing was changed."]) from e
    warnings: list[str] = []
    _stamp([g["deck"] for g in plan["remove"]], warnings)
    return warnings


def remove_report(plan: dict, warnings: list[str] = ()) -> str:
    name = f"`{plan['item']['name']}`"
    if not plan["remove"]:
        lines = [f"ℹ️ {name} is in no pool deck. Nothing was changed."]
    else:
        out_of = ", ".join(describe(g["deck"]) for g in plan["remove"])
        lines = [f"🗑️ Removed {name} from the game",
                 f"• Out of: {out_of}",
                 f"• To bring it back: `/place` it in one of them"]
    if plan["elsewhere"]:
        still = ", ".join(f"`{deck}`" for deck in plan["elsewhere"])
        lines.append(f"• Still in: {still} (not pool decks; `/remove` leaves them)")
    lines += [f"⚠️ {warning}" for warning in warnings]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# /bulk_apply
# ---------------------------------------------------------------------------

_INSERT_TABLES = {"cards": "card", "aspects": "aspect", "rites": "rite"}


def _without_mark(value):
    return {k: v for k, v in value.items() if k != BASE_ONLY_KEY} if isinstance(value, dict) else value


def _contents_without_mark(deck):
    if isinstance(deck, dict) and isinstance(deck.get("contents"), list):
        return {**deck, "contents": [_without_mark(e) for e in deck["contents"]]}
    return deck


def strip_base_only(payload: dict) -> dict:
    """`payload` without the `base_only` marks, which are not columns: on inserted
    cards, aspects and rites, and on deck entries. Call after `check_bulk`, which
    reads them."""
    out = dict(payload)
    insert = payload.get("insert")
    if isinstance(insert, dict):
        out["insert"] = {}
        for table, records in insert.items():
            if not isinstance(records, list):
                out["insert"][table] = records
            elif table == "decks":
                out["insert"][table] = [_contents_without_mark(d) for d in records]
            elif table in _INSERT_TABLES:
                out["insert"][table] = [_without_mark(r) for r in records]
            else:
                out["insert"][table] = records
    if isinstance(payload.get("add_to_decks"), list):
        out["add_to_decks"] = [_contents_without_mark(d) for d in payload["add_to_decks"]]
    return out


def has_pool_writes(payload: dict) -> bool:
    """Whether `payload` puts anything in a deck at all (so `check_bulk` needs reads)."""
    insert = payload.get("insert") or {}
    return bool(payload.get("add_to_decks")) or bool(insert.get("deck_contents")) or any(
        isinstance(d, dict) and d.get("contents") for d in insert.get("decks", []) or [])


def check_bulk(payload: dict) -> None:
    """Refuse a `/bulk_apply` file that would put an item in two pool decks, or put a
    kind that waits for a lesson in Base without `base_only: true`. Every problem
    at once. Call on the EXPANDED payload (`bulk_apply.expand`), after `check`.

    Reads the decks and the named items' current deck rows. Covers the
    `add_to_decks` section (rows' own decks included, once expanded), new decks'
    `contents` when the new deck is a pool deck, and inserted `deck_contents`
    rows.
    """
    if not has_pool_writes(payload):
        return
    decks = pool_decks()
    insert = payload.get("insert") or {}

    # New rows by (content_type, name), for entries that name them.
    new_rows: dict = {}
    for table, content_type in _INSERT_TABLES.items():
        for record in insert.get(table, []) or []:
            if isinstance(record, dict) and record.get("name"):
                new_rows[(content_type, record["name"])] = record

    # Every write into a pool deck: (deck, content_type, key, label, entry).
    writes: list = []

    def add(deck, entry, at):
        content_type = content_type_of(entry.get("content_type", "card")) or "card"
        if "content_id" in entry:
            key = (content_type, "id", entry["content_id"])
            label = f"{content_type} #{entry['content_id']}"
        else:
            key = (content_type, "new", entry.get("name"))
            label = f"new {content_type} `{entry.get('name')}`"
        writes.append((deck, content_type, key, label, entry, at))

    for index, deck_entry in enumerate(payload.get("add_to_decks", []) or []):
        deck = decks.get(deck_entry.get("id")) if "id" in deck_entry else None
        if deck is None:
            continue
        for entry in deck_entry.get("contents", []):
            if isinstance(entry, dict):
                add(deck, entry, f"`add_to_decks[{index}]`")

    for index, new_deck in enumerate(insert.get("decks", []) or []):
        if not isinstance(new_deck, dict) or not new_deck.get("contents"):
            continue
        shape = {"type": new_deck.get("type", "base"), "usage_type": new_deck.get("usage_type"),
                 "archived_at": new_deck.get("archived_at")}
        if not is_pool_deck(shape):
            continue
        deck = {"id": None, "name": new_deck.get("name"), **shape}
        for entry in new_deck["contents"]:
            if isinstance(entry, dict):
                add(deck, entry, f"`insert.decks[{index}]`")

    for index, row in enumerate(insert.get("deck_contents", []) or []):
        deck = decks.get(row.get("deck_id")) if isinstance(row, dict) else None
        if deck is not None:
            add(deck, row, f"`insert.deck_contents[{index}]`")

    if not writes:
        return

    # Where the existing items already live.
    existing: dict = {}
    ids_by_type: dict = {}
    for _, content_type, key, _, _, _ in writes:
        if key[1] == "id":
            ids_by_type.setdefault(content_type, set()).add(key[2])
    rows_by_item: dict = {}
    if ids_by_type:
        all_ids = sorted({i for ids in ids_by_type.values() for i in ids})
        for row in supabase_helpers.fetch_all(
                "deck_contents", columns=["id", "deck_id", "content_id", "content_type"],
                filters={"content_id": all_ids}):
            content_type = content_type_of(row["content_type"])
            if content_type and row["content_id"] in ids_by_type.get(content_type, ()):
                rows_by_item.setdefault((content_type, "id", row["content_id"]), []).append(row)
        for content_type, ids in ids_by_type.items():
            for item in supabase_helpers.fetch_all(
                    _table(content_type), columns=_ITEM_COLUMNS[content_type],
                    filters={"id": sorted(ids)}):
                existing[(content_type, "id", item["id"])] = item

    problems: list[str] = []
    seen: dict = {}
    for deck, content_type, key, label, entry, at in writes:
        seen.setdefault(key, []).append((deck, label, at))

    for key, targets in seen.items():
        label = targets[0][1]
        distinct = {(deck.get("id"), deck.get("name")): deck for deck, _, _ in targets}
        if len(distinct) > 1:
            deck_names = ", ".join(describe(deck) for deck in distinct.values())
            problems.append(f"{label} goes into {len(distinct)} pool decks ({deck_names}). "
                            f"An item is in one: Base, one pack, or Staging.")
            continue
        if len(targets) > 1:
            problems.append(f"{label} goes into {describe(targets[0][0])} {len(targets)} times; "
                            f"one copy is enough.")
            continue
        deck = targets[0][0]
        current = [r for r in rows_by_item.get(key, []) if r["deck_id"] in decks]
        if current:
            current_decks = ", ".join(sorted({describe(decks[r["deck_id"]]) for r in current}))
            name = existing.get(key, {}).get("name")
            named = f"`{name}` ({label})" if name else label
            if all(r["deck_id"] == deck.get("id") for r in current):
                problems.append(f"{named} is already in {current_decks}. Leave it out of "
                                f"the file.")
            else:
                problems.append(f"{named} is already in {current_decks}. To move it to "
                                f"{describe(deck)}, use `/place` instead.")

    for deck, content_type, key, label, entry, at in writes:
        if not is_base(deck) or entry.get(BASE_ONLY_KEY) is True:
            continue
        row = existing.get(key) if key[1] == "id" else new_rows.get((content_type, key[2]))
        if row is None:
            continue
        if key[1] == "new" and row.get(BASE_ONLY_KEY) is True:
            continue
        reason = needs_pack(content_type, row)
        if reason:
            name = row.get("name")
            problems.append(
                f"`{name}` ({at}) is {reason} going into {describe(deck)}: in Base it is "
                f"dealt in every run, before the lesson that teaches it. Put it in its pack, "
                f"or mark it `\"{BASE_ONLY_KEY}\": true` if Base is meant.")

    if problems:
        raise PlacementError(problems)
