"""All-or-nothing bulk writes, via the `public.bulk_apply` database function.

WHY THIS IS NOT A PYTHON LOOP

The bulk commands used to iterate the payload here and issue one PostgREST
request per record. PostgREST wraps each REQUEST in a transaction, so a
60-record payload was 60 transactions -- a failure at record 40 left 39 rows
written, and after the `/delete_*` commands were retired on 2026-08-27 there was
no way to take them back out from Discord.

Everything is now one RPC: one statement, one transaction. The function raises on
the first bad record, which rolls back everything it did. There is no partial
state to report and no cleanup to do, which is why this module has no
error-accumulation machinery -- a payload either lands whole or not at all.

ONE FILE, THREE SECTIONS (2026-12-02)

`/bulk_insert` and `/bulk_update` were one command each, with one `mode` per
call, so a content drop that added cards, changed live ones and put the new ones
into decks was three files and three transactions. And an update found its row
by `name`, which is not unique: a pack deck has an archived twin of the same
name, and nothing stops two cards from sharing one. Now one file carries

    {"insert": {table: [rows]},              new rows, never an `id`
     "update": {table: [{id, ...columns}]},  rows by `id` only; `name` renames
     "add_to_decks": [{id, contents}]}       existing decks, by `id`

applied in that order in one transaction by `/bulk_apply`. A deck entry gives
`content_id`, or `name` only for a row the same file inserts, so the last section
can point at what the first one made without anyone knowing its id yet.

EACH NEW ROW NAMES ITS OWN DECKS (2026-12-03)

A batch of new cards often goes into several content packs, each card into its
own, and the section above is one list per deck: the author had to regroup the
rows by deck, or send one file per deck. So an inserted card, aspect or rite may
also carry `add_to_decks: [<deck id>, ...]`, the existing decks it goes into (at
most one pool deck, `placement.check_bulk`):

    {"insert": {"cards": [{"name": "Stockfang", ..., "add_to_decks": [<pack id>]}]}}

That is not a column. `expand` lifts it off the row and into the file's
`add_to_decks` section, one entry per deck (joining an entry the file already
has for that deck), each naming the row as a row this file inserts. So the
database function never sees the per-row form, and every check on a deck (it
exists, it is not archived) and the all-or-nothing transaction are the ones the
section already has. The row is named by its `name`, which is why a row carrying
decks needs one, and why two rows of one table sharing a name are refused here
when either carries decks: the function could not tell them apart.

ONE POOL DECK PER ITEM (2026-12-20)

Before the call, `placement.check_bulk` refuses a file that would put an item in a
second pool deck (Base, a pack or Staging), and one that puts an aspect, Rite,
weapon or XP card in Base without `"base_only": true` on the row or the deck
entry. That mark is not a column: it is read there and stripped before the
call. It is the one check here that reads the database, and only when the file
puts something in a deck. See azoth_logic/placement.py.

WHAT STAYS HERE

Shape checks that need no round trip, and the translation of a database error
into something readable in Discord. The table allowlist deliberately lives in
the function ONLY: duplicating it here would give it two places to drift, and the
database is the half that actually enforces it. That is also why a table name at
the top level is caught here as "not a section" rather than as a table.

See db/migrations/2026-12-02_bulk_apply_one_file.sql in the game repo, and
db/tests/bulk_apply_test.sql for what the function guarantees.
"""
from __future__ import annotations

from supabase_client import supabase
from azoth_logic import placement

SECTIONS = ("insert", "update", "add_to_decks")

# Keys an update record may carry that are not a change: the row's `id` picks
# it, and the function stamps `updated_at` itself.
_NOT_A_CHANGE = ("id", "updated_at")

_DECK_KEYS = ("id", "name", "contents")

# The per-row form of `add_to_decks` (see "EACH NEW ROW NAMES ITS OWN DECKS").
ROW_DECKS_KEY = "add_to_decks"

# What a deck can hold: the table each kind of deck content is a row of, to the
# `content_type` a deck entry gives. Not a table allowlist (that is the
# function's alone): which inserted rows may carry ROW_DECKS_KEY.
_DECK_CONTENT_TABLES = {"cards": "card", "aspects": "aspect", "rites": "rite"}


class BulkApplyError(Exception):
    """A payload was rejected. Nothing was written."""


def _readable(error: Exception) -> str:
    """The useful sentence out of a PostgREST error.

    supabase-py raises an APIError carrying the `raise exception` message from
    plpgsql, but reaches it differently across versions -- attribute on some,
    mapping key on others -- so try both before falling back to `str`.
    """
    message = getattr(error, "message", None)
    if not message and isinstance(error, dict):
        message = error.get("message")
    if not message:
        args = getattr(error, "args", None)
        if args and isinstance(args[0], dict):
            message = args[0].get("message")
    text = str(message or error).strip()

    # The function prefixes every message so it is identifiable in Postgres logs.
    # In Discord that prefix is noise on every line.
    prefix = "bulk_apply: "
    return text[len(prefix):] if text.startswith(prefix) else text


def _is_id(value) -> bool:
    """A JSON number. `bool` is an `int` in Python but a boolean in JSON."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_tables(section: str, tables) -> int:
    """`insert` / `update`: tables to non-empty lists of non-empty objects.
    Returns how many records the section holds."""
    if not isinstance(tables, dict):
        raise BulkApplyError(
            f"`{section}` must be an object keyed by table name, "
            f"got {type(tables).__name__}.")

    count = 0
    for table, records in tables.items():
        where = f"{section}.{table}"
        if not isinstance(records, list):
            raise BulkApplyError(
                f"`{where}` must be a list of records, got {type(records).__name__}.")
        if not records:
            raise BulkApplyError(f"`{where}` has an empty record list.")
        for index, record in enumerate(records):
            at = f"`{where}[{index}]`"
            if not isinstance(record, dict):
                raise BulkApplyError(f"{at} must be an object, got {type(record).__name__}.")
            if not record:
                raise BulkApplyError(f"{at} is empty.")

            if section == "insert":
                if "id" in record:
                    raise BulkApplyError(
                        f"{at} has an `id`. An insert never does: the database "
                        f"assigns it. To change an existing row, put it under `update`.")
                if ROW_DECKS_KEY in record:
                    _check_row_decks(table, records, index, at)
                continue

            if ROW_DECKS_KEY in record:
                raise BulkApplyError(
                    f"{at} has `{ROW_DECKS_KEY}`. Only a new row names its decks; to "
                    f"put a row that exists into a deck, give it by `content_id` in "
                    f"the file's own `add_to_decks`.")

            # update: the id is the only way a row is matched, never the name.
            if "id" not in record:
                raise BulkApplyError(
                    f"{at} has no `id`. An update finds its row by id, never by name.")
            if not _is_id(record["id"]):
                raise BulkApplyError(
                    f"{at} `id` must be a number, got {type(record['id']).__name__}.")
            if "new_name" in record:
                raise BulkApplyError(
                    f"{at} has `new_name`. The row is found by its id, so set "
                    f"`name` to rename it.")
            if not any(key not in _NOT_A_CHANGE for key in record):
                raise BulkApplyError(
                    f"{at} changes nothing: give at least one column besides `id`.")
        count += len(records)
    return count


def _check_row_decks(table: str, records: list, index: int, at: str) -> None:
    """An inserted row's own `add_to_decks`: a non-empty list of distinct deck
    ids, on a card, aspect or rite with a name no other row of its table in the
    file has (the deck entry `expand` makes finds the row by that name)."""
    record = records[index]
    if table not in _DECK_CONTENT_TABLES:
        raise BulkApplyError(
            f"{at} has `{ROW_DECKS_KEY}`, but a deck holds only cards, aspects and "
            f"rites, not `{table}` rows.")
    decks = record[ROW_DECKS_KEY]
    if not isinstance(decks, list) or not decks:
        raise BulkApplyError(
            f"{at} `{ROW_DECKS_KEY}` must be a non-empty list of deck ids.")
    for deck in decks:
        if not _is_id(deck):
            raise BulkApplyError(
                f"{at} `{ROW_DECKS_KEY}` holds {deck!r}; each must be a deck's "
                f"numeric `id`.")
    if len(set(decks)) != len(decks):
        raise BulkApplyError(
            f"{at} `{ROW_DECKS_KEY}` names a deck more than once.")
    name = record.get("name")
    if not isinstance(name, str) or not name:
        raise BulkApplyError(
            f"{at} has `{ROW_DECKS_KEY}` but no `name`: its decks find the new "
            f"row by name.")
    twins = [other for other_index, other in enumerate(records)
             if other_index != index and isinstance(other, dict)
             and other.get("name") == name]
    if twins:
        raise BulkApplyError(
            f"{at} has `{ROW_DECKS_KEY}`, but `{table}` has another new row named "
            f"`{name}`, so its decks could not tell which to add. Give each a "
            f"different name.")


def _check_add_to_decks(decks) -> int:
    """`add_to_decks`: a list of `{id | name, contents}`. Returns its length."""
    if not isinstance(decks, list):
        raise BulkApplyError(
            f"`add_to_decks` must be a list, got {type(decks).__name__}.")

    for index, deck in enumerate(decks):
        at = f"`add_to_decks[{index}]`"
        if not isinstance(deck, dict):
            raise BulkApplyError(f"{at} must be an object, got {type(deck).__name__}.")
        unknown = [key for key in deck if key not in _DECK_KEYS]
        if unknown:
            raise BulkApplyError(
                f"{at} has unknown key(s) {', '.join(f'`{k}`' for k in unknown)}; expected "
                f"`id` (or `name`, for a deck this file inserts) and `contents`.")
        if "id" in deck:
            if not _is_id(deck["id"]):
                raise BulkApplyError(
                    f"{at} `id` must be a number, got {type(deck['id']).__name__}.")
        elif not deck.get("name"):
            raise BulkApplyError(f"{at} needs the deck's `id`.")

        contents = deck.get("contents")
        if not isinstance(contents, list) or not contents:
            raise BulkApplyError(f"{at} needs a non-empty `contents` list.")
        for entry_index, entry in enumerate(contents):
            entry_at = f"{at} contents[{entry_index}]"
            if not isinstance(entry, dict):
                raise BulkApplyError(
                    f"{entry_at} must be an object, got {type(entry).__name__}.")
            if "content_id" not in entry and not entry.get("name"):
                raise BulkApplyError(
                    f"{entry_at} needs a `content_id` (or a `name`, for a row this "
                    f"file inserts).")
    return len(decks)


def check(payload) -> None:
    """Reject what is obviously malformed before spending a round trip.

    Intentionally shallow. The function re-checks everything here and more, and
    is the authority; this exists so the common mistakes -- the pre-2026-12-02
    shape with tables at the top level, an update keyed by name, an insert
    carrying an id -- come back instantly rather than as a database error.
    """
    if not isinstance(payload, dict):
        kind = type(payload).__name__
        raise BulkApplyError(
            f"JSON must be an object with `insert`, `update` and/or `add_to_decks`, "
            f"got a {kind}.")

    if not payload:
        raise BulkApplyError("JSON object is empty — nothing to apply.")

    for key in payload:
        if key not in SECTIONS:
            raise BulkApplyError(
                f"`{key}` is not a section; expected `insert`, `update` and/or "
                f"`add_to_decks`. A table's records go under `insert` (new rows) "
                f"or `update` (rows by id).")

    records = 0
    for section in ("insert", "update"):
        if section in payload:
            records += _check_tables(section, payload[section])
    if "add_to_decks" in payload:
        records += _check_add_to_decks(payload["add_to_decks"])

    if not records:
        raise BulkApplyError("The payload holds no records — nothing to apply.")


def expand(payload: dict) -> dict:
    """`payload` with every inserted row's own `add_to_decks` lifted into the
    file's `add_to_decks` section, which is the only form the function takes.

    Each deck gets one entry, in the order the decks are first named: the entry
    the file already has for that deck id when there is one (the rows join the
    end of its `contents`), else a new one after the file's own. A payload with
    no per-row decks comes back as it was given. `payload` is not changed; call
    after `check`.
    """
    insert = payload.get("insert")
    if not isinstance(insert, dict) or not any(
            isinstance(record, dict) and ROW_DECKS_KEY in record
            for records in insert.values() if isinstance(records, list)
            for record in records):
        return payload

    out = dict(payload)
    out["insert"] = {}
    sections = [dict(deck) for deck in payload.get("add_to_decks", [])]
    by_id = {}
    for deck in sections:
        if _is_id(deck.get("id")) and deck["id"] not in by_id:
            deck["contents"] = list(deck["contents"])
            by_id[deck["id"]] = deck

    for table, records in insert.items():
        rows = []
        for record in records:
            if ROW_DECKS_KEY not in record:
                rows.append(record)
                continue
            row = {key: value for key, value in record.items() if key != ROW_DECKS_KEY}
            rows.append(row)
            entry = {"content_type": _DECK_CONTENT_TABLES[table], "name": row["name"]}
            for deck_id in record[ROW_DECKS_KEY]:
                if deck_id not in by_id:
                    by_id[deck_id] = {"id": deck_id, "contents": []}
                    sections.append(by_id[deck_id])
                by_id[deck_id]["contents"].append(dict(entry))
        out["insert"][table] = rows

    out["add_to_decks"] = sections
    return out


def apply(payload) -> list[dict]:
    """Apply a whole payload, or none of it.

    Returns one entry per record, in the order applied (insert, update,
    add_to_decks): `{section, table, index, id, name, before, after}`. `before`
    is None except on an update; an add_to_decks entry's `after` is
    `{id, name, added: [{content_type, content_id, name}]}`; the rows' own
    `add_to_decks` report there too, since `expand` makes them entries. Raises
    BulkApplyError if anything was rejected, in which case the database is
    unchanged.
    """
    check(payload)
    payload = expand(payload)
    # One pool deck per item (azoth_logic/placement.py): reads the decks only when the
    # file puts something in one, then drops the `base_only` marks it read.
    try:
        placement.check_bulk(payload)
    except placement.PlacementError as error:
        raise BulkApplyError("\n".join(error.lines)) from error
    payload = placement.strip_base_only(payload)

    try:
        response = supabase.rpc("bulk_apply", {"payload": payload}).execute()
    except Exception as error:      # noqa: BLE001 - re-raised as BulkApplyError
        raise BulkApplyError(_readable(error)) from error

    results = getattr(response, "data", None)
    if not results:
        # The function raises rather than returning empty, so this means the
        # call did not reach it -- a missing function or a role without EXECUTE.
        raise BulkApplyError(
            "The database returned nothing. Is the `bulk_apply` migration "
            "applied, and is the bot holding the service-role key?")
    return results
