"""Summaries for `/bulk_apply`.

The bulk commands used to reply with a count -- "Updated 5 record(s) in
`cards`" -- which tells you the write landed but not what it did. These build a
report of the actual change, so a bulk edit can be checked without opening the
database.

Since 2026-12-02 one `/bulk_apply` file can insert, update and add to decks at
once, so the report is driven by each result's `section`, not by which command
ran: updates get a field diff each, inserts a line per new row, deck additions
a line per deck (`apply_report`).

Pure functions over dicts. The commands do the I/O.
"""
from __future__ import annotations

# Tables whose rows can be drawn, and the kind each maps to.
# `events` is the Rite table on a database the rename migration has not reached.
RENDERABLE = {"cards": "card", "aspects": "aspect", "rites": "rite", "events": "rite"}

# The jsonb blobs that define the MECHANIC. Never diffed field by field.
#
# They used to print their shape -- `properties`: 1 entry → 0 entries -- which
# is three words that say nothing anyone can act on, on every record, for every
# blob. A nine-record update ran to 36 lines of which 27 were shape.
#
# What actually changed is visible in the RULES TEXT, which the author edits in
# the same payload. So these are collapsed into one note, and that note is only
# worth printing when the text did NOT move -- see `diff`.
_QUIET = ("actions", "triggers", "properties", "upgrades", "image_data",
          # A boss's attack timelines, one column per player count (2026-09-24).
          "timeline_1p", "timeline_2p", "timeline_3p", "timeline_4p")

# Written by the bot or the database, not by the author -- noise in a diff.
# `visuals` is a boss's pre-2026-09-24 shape, now derived by a DB trigger from
# the stat and timeline columns, so it moves whenever they do.
_IGNORED = ("updated_at", "created_at", "created_by", "id", "visuals")

MAX_VALUE_CHARS = 60


def _short(value, limit: int = MAX_VALUE_CHARS) -> str:
    text = "∅" if value in (None, "", [], {}) else str(value)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _face(value) -> str:
    """A `split` payload as the second face reads on the card.

    `split` is the one jsonb column that is player-facing -- it IS an element
    and a valence -- so it is diffed rather than counted. `/show` renders it the
    same way.
    """
    if not isinstance(value, dict):
        return _short(value)
    element = value.get("element")
    return (f"{str(element).capitalize() if element else 'Colourless'} "
            f"valence {value.get('valence', '?')}")


def describe_change(field: str, old, new, limit: int = MAX_VALUE_CHARS) -> str | None:
    """One line of diff, or None when nothing changed.

    Truncated, because one long rules text should not push every other change
    out of the reply. `_QUIET` fields never reach here; `diff` collapses them.
    """
    if old == new:
        return None
    if field == "split":
        return f"`{field}`: {_face(old)} → {_face(new)}"
    return f"`{field}`: {_short(old, limit)} → {_short(new, limit)}"


def diff(before: dict, after: dict, limit: int = MAX_VALUE_CHARS) -> list:
    """What the update altered, as a reader needs it.

    Two tiers, because the old flat diff buried the readable changes under the
    unreadable ones:

      * **Player-facing fields** -- `text`, `name`, `element`, `valence`,
        `subtypes`, `split`, everything that is not a mechanic blob -- print
        `old → new`. Anything not explicitly quieted lands here, so a column
        nobody anticipated is shown rather than silently dropped. That direction
        matters: a write report that hides a change is worse than a noisy one.

      * **Mechanic blobs** (`_QUIET`) collapse into a single trailing note, and
        only when the rules text did NOT change. An edit to `actions` shows up
        as an edit to `text`, and saying so twice is what made the report long.

    ⚠️ The corollary is deliberate: when the text DID change, a blob edit is not
    reported at all. A payload that rewrites the text and clears `properties` by
    accident reads as a text edit. That is the cost of the collapse.

    `limit` is the most characters of a value to print: short for a bulk report,
    longer when the reply is about one row (`helpers.update_reply`).
    """
    lines, quiet = [], []
    for field in after:
        if field in _IGNORED:
            continue
        old, new = before.get(field), after.get(field)
        if old == new:
            continue
        if field in _QUIET:
            quiet.append(field)
            continue
        line = describe_change(field, old, new, limit)
        if line:
            lines.append(line)

    text_changed = "text" in after and before.get("text") != after.get("text")
    if quiet and not text_changed:
        # Italic, so it reads as a note about the record rather than as another
        # `field: old → new` line.
        lines.append(f"*{', '.join(quiet)} updated*")
    return lines


def summarize_new(table: str, row: dict) -> str:
    """One line describing a newly inserted row.

    Names the attributes that identify the thing, so a bulk insert can be
    eyeballed for a wrong element or a missing valence without rendering
    anything -- which matters because art is usually uploaded AFTER the insert.
    """
    # Not a row: what the `add_to_decks` section added to a deck,
    # `{id, name, added: [{content_type, content_id, name}]}` (game repo,
    # db/migrations/2026-12-02_bulk_apply_one_file.sql).
    if table == "add_to_decks":
        added = row.get("added") or []
        names = ", ".join(str(item.get("name") or item.get("content_id")) for item in added)
        ident = f" `#{row['id']}`" if row.get("id") is not None else ""
        return f"• **{row.get('name') or '(unnamed)'}**{ident} ← {len(added)} added: {names}"

    bits = []
    element = row.get("element")
    if "element" in row:
        bits.append(str(element).capitalize() if element else "Colourless")
    if row.get("valence") is not None:
        bits.append(f"v{row['valence']}")
    if row.get("subtypes"):
        bits.append(", ".join(str(s) for s in row["subtypes"]))
    # Rites have no art to be missing: their face is a pattern coloured from
    # `image_data`, so "no art" on every one would be noise.
    if not row.get("image") and table not in ("rites", "events"):
        bits.append("no art")

    name = row.get("name") or "(unnamed)"
    ident = f" `#{row['id']}`" if row.get("id") is not None else ""
    detail = f" — {' · '.join(bits)}" if bits else ""
    return f"• **{name}**{ident}{detail}"


def fit(lines, limit: int = 1024) -> str:
    """Join lines into one Discord field value, trimming with a count.

    Silent truncation in a write report is the worst case: it reads as "that is
    everything that changed" when it is not.
    """
    if not lines:
        return "—"
    out, used = [], 0
    for i, line in enumerate(lines):
        tail = f"\n… and {len(lines) - i} more"
        if used + len(line) + 1 + len(tail) > limit:
            out.append(f"… and {len(lines) - i} more")
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def _tables(groups) -> set:
    """The tables a report's groups cover."""
    return {table for table, _ in groups}


def report_fields(groups, empty_note: str = "no detail") -> list:
    """`groups` -> the embed fields that show it, as (label, value, inline).

    `groups` maps (table, label) -> lines, one entry per RECORD (an updated row,
    or a deck `add_to_decks` added to).

    A record label names its table only when the groups span more than one.
    Names collide across types -- `deck_contents` exists because of it -- so the
    table cannot simply be dropped; but `· cards` repeated down a nine-card
    update disambiguates nothing, and the report is read as a column of names.
    Single-table groups say it once, in the footer (`table_note`).
    """
    multi = len(_tables(groups)) > 1
    return [(f"{label} · {table}" if multi else label,
             fit(lines) if lines else f"*{empty_note}*", False)
            for (table, label), lines in groups.items()]


def table_note(groups, what: str = "records") -> str | None:
    """Where a single-table report's rows live, said once. None otherwise --
    a multi-table report carries the table on every label instead.
    """
    tables = _tables(groups)
    return f"All {what} are in {next(iter(tables))}." if len(tables) == 1 else None


# ---------------------------------------------------------------------------
# /bulk_apply
# ---------------------------------------------------------------------------

def _section(result: dict) -> str:
    """A result's section. Every result from the 2026-12-02 function names one;
    should one ever come back without, a `before` can only mean an update."""
    return result.get("section") or ("update" if result.get("before") else "insert")


def _record_label(result: dict) -> str:
    """An updated row's label: its name and id. Updates match by id, so two
    records may share a name -- the id is what tells them apart."""
    name = result.get("name") or (result.get("after") or {}).get("name")
    ident = result.get("id")
    if ident is None:
        ident = (result.get("after") or {}).get("id")
    ident = f"#{ident}" if ident is not None else ""
    return " ".join(part for part in (name, ident) if part) or "(unnamed)"


def apply_title(results) -> str:
    """`Bulk apply — 2 inserted · 3 updated · 1 deck added to`, the sections
    that are present, in the order they were applied."""
    counts = {"insert": 0, "update": 0, "add_to_decks": 0}
    for result in results:
        section = _section(result)
        counts[section] = counts.get(section, 0) + 1
    parts = []
    if counts["insert"]:
        parts.append(f"{counts['insert']} inserted")
    if counts["update"]:
        parts.append(f"{counts['update']} updated")
    if counts["add_to_decks"]:
        n = counts["add_to_decks"]
        parts.append(f"{n} deck{'' if n == 1 else 's'} added to")
    parts += [f"{n} {section}" for section, n in counts.items()
              if n and section not in ("insert", "update", "add_to_decks")]
    return "Bulk apply — " + " · ".join(parts) if parts else "Bulk apply"


def apply_report(results) -> tuple[list, list, list]:
    """What a `/bulk_apply` did, as `(fields, notes, touched)`.

    `fields` are embed fields in the order the sections were applied:

      * **insert** -- one field per table, `New cards (3)`, a line per new row
        with its id and identifying attributes (`summarize_new`). Not rendered:
        art is uploaded AFTER an insert, so every card would come back with a
        hole in the middle, which reads as a broken render rather than as "no
        art yet". The line flags `no art` instead.
      * **update** -- one field per record, labelled with its name and id, the
        player-facing field diff as its value (`diff`). The table goes on the
        label only when the updates span several tables (`report_fields`).
      * **add_to_decks** -- one field, `Added to decks (2)`, a line per deck.

    `notes` are footer lines. `touched` is `(row, kind)` for every UPDATED row
    that can be drawn -- the updated items are rendered, the new ones are not.
    """
    inserted: dict[str, list[str]] = {}
    updated: dict[tuple, list[str]] = {}
    added: list[str] = []
    other: dict[str, list[str]] = {}
    touched: list = []

    for result in results:
        section = _section(result)
        table = result.get("table") or section
        after = result.get("after") or {}
        if section == "insert":
            inserted.setdefault(table, []).append(summarize_new(table, after))
        elif section == "update":
            # `before` and `after` come back from the function precisely so the
            # field diff can be built here, where the tests can reach it.
            updated[(table, _record_label(result))] = diff(result.get("before") or {}, after)
            if table in RENDERABLE:
                touched.append((after, RENDERABLE[table]))
        elif section == "add_to_decks":
            added.append(summarize_new("add_to_decks", after))
        else:
            # A section this build does not know. Shown, never dropped.
            other.setdefault(section, []).append(summarize_new(table, after))

    fields = [(f"New {table} ({len(lines)})", fit(lines), False)
              for table, lines in inserted.items()]
    fields += report_fields(updated, "no field changed")
    if added:
        fields.append((f"Added to decks ({len(added)})", fit(added), False))
    fields += [(f"{section} ({len(lines)})", fit(lines), False)
               for section, lines in other.items()]

    notes = []
    if updated:
        note = table_note(updated, "updated records")
        if note:
            notes.append(note)
    if any(table in RENDERABLE for table in inserted):
        notes.append("New rows are not rendered: art is uploaded separately.")
    return fields, notes, touched
