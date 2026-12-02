"""Tests for the `/bulk_apply` report (and the label rules `/bulk_add_to_deck`
shares).

The bulk commands used to reply with a count -- "Updated 5 record(s) in `cards`" -- which
confirms the write landed but not what it did. These pin the report that
replaced it, and in particular the two things a write report must never do:
show a change that did not happen, or hide one that did.
"""
import pytest

from azoth_logic import bulk_report as br


# ---------------------------------------------------------------------------
# Diffing
# ---------------------------------------------------------------------------

def test_only_changed_fields_appear():
    lines = br.diff({"text": "a", "valence": 2}, {"text": "b", "valence": 2})
    assert lines == ["`text`: a → b"], "an unchanged field is not a change"


def test_bookkeeping_columns_are_ignored():
    """`updated_at` changes on EVERY write. Reporting it would put a spurious
    line on every record and bury the real edits."""
    lines = br.diff({"updated_at": "x", "created_at": "c", "created_by": 1, "id": 5},
                    {"updated_at": "y", "created_at": "c", "created_by": 2, "id": 5})
    assert lines == []


# ---------------------------------------------------------------------------
# The mechanic blobs are quiet
# ---------------------------------------------------------------------------
# They used to print their shape on every record -- `properties`: 1 entry → 0
# entries -- which says nothing anyone can act on. A real nine-card update came
# back 36 lines long, 27 of them shape. What changed is in the rules text.

@pytest.mark.parametrize("field", ["actions", "triggers", "properties",
                                   "upgrades", "image_data"])
def test_a_mechanic_blob_is_not_diffed_field_by_field(field):
    lines = br.diff({field: [1, 2]}, {field: [1, 2, 3]})
    assert lines == [f"*{field} updated*"], "shape is not worth a line of its own"


@pytest.mark.parametrize("field", ["actions", "triggers", "properties",
                                   "upgrades", "image_data"])
def test_blob_contents_never_leak(field):
    """An actions array runs to hundreds of characters and would bury every
    other change in the report."""
    line = br.diff({field: []}, {field: [{"deeply": {"nested": "payload"}}]})[0]
    assert "nested" not in line


def test_several_blobs_collapse_into_one_note():
    lines = br.diff({"actions": [1], "properties": [1], "upgrades": [1]},
                    {"actions": [2], "properties": [], "upgrades": [2]})
    assert lines == ["*actions, properties, upgrades updated*"]


def test_a_blob_change_is_silent_when_the_text_moved():
    """The whole point: an edit to `actions` shows up as an edit to `text`, so
    saying it twice is what made the report long."""
    lines = br.diff({"text": "Recall 1, Exhaust", "properties": [{"p": 1}], "upgrades": [1]},
                    {"text": "Recall 1", "properties": [], "upgrades": [2]})
    assert lines == ["`text`: Recall 1, Exhaust → Recall 1"]


def test_a_blob_change_is_reported_when_the_text_did_not_move():
    """The case the collapse must NOT swallow: mechanics changed and nothing
    player-facing did, so the report is the only place it is visible."""
    lines = br.diff({"text": "Recall 1", "actions": [1]},
                    {"text": "Recall 1", "actions": [2]})
    assert lines == ["*actions updated*"]


def test_an_unchanged_blob_is_not_announced():
    assert br.diff({"text": "a", "actions": [1]}, {"text": "b", "actions": [1]}) \
        == ["`text`: a → b"]


def test_text_absent_from_the_payload_counts_as_unmoved():
    """A partial update that touches only `properties` never mentions `text`.
    Treating a missing key as 'changed' would silence the note entirely."""
    assert br.diff({"properties": [1]}, {"properties": []}) == ["*properties updated*"]


# ---------------------------------------------------------------------------
# Player-facing fields are still diffed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field,old,new", [
    ("text", "Draw 1", "Draw 2"),
    ("name", "Recall", "Reclaim"),
    ("element", "sol", "luna"),
    ("valence", 2, 3),
    ("subtypes", ["Sacred"], ["Wild"]),
])
def test_player_facing_fields_show_old_and_new(field, old, new):
    assert br.diff({field: old}, {field: new}) == [f"`{field}`: {old} → {new}"]


def test_split_is_diffed_as_a_face_not_counted():
    """`split` is the one jsonb column that is player-facing -- it IS a second
    element and valence -- so it stays out of `_QUIET`."""
    line = br.diff({"split": None}, {"split": {"element": "sol", "valence": 4}})[0]
    assert line == "`split`: ∅ → Sol valence 4"


def test_an_unanticipated_column_is_shown_rather_than_dropped():
    """Only the listed blobs are quiet. A column nobody thought about is louder
    than it needs to be, which is the safe direction for a write report."""
    assert br.diff({"rarity": "common"}, {"rarity": "rare"}) == \
        ["`rarity`: common → rare"]


def test_long_values_are_truncated():
    line = br.diff({"text": "a"}, {"text": "x" * 500})[0]
    assert len(line) < 120 and line.endswith("…")


def test_empty_values_read_as_empty_not_none():
    """`None → Draw 1` is clearer than `null → Draw 1`, and an empty list should
    not print as `[]`."""
    assert "∅" in br.diff({"text": None}, {"text": "Draw 1"})[0]
    assert "∅" in br.diff({"subtypes": []}, {"subtypes": ["Wild"]})[0]


def test_a_field_added_by_the_update_counts_as_a_change():
    assert br.diff({}, {"valence": 3}) == ["`valence`: ∅ → 3"]


def test_no_changes_gives_no_lines():
    assert br.diff({"text": "a"}, {"text": "a"}) == []


# ---------------------------------------------------------------------------
# Insert summaries
# ---------------------------------------------------------------------------

def test_new_row_names_its_identifying_attributes():
    line = br.summarize_new("cards", {"id": 501, "name": "Newbie", "element": "sol",
                                      "valence": 3, "subtypes": ["Wild"], "image": "a.exr"})
    assert "Newbie" in line and "#501" in line
    assert "Sol" in line and "v3" in line and "Wild" in line


def test_missing_art_is_flagged():
    """Art is uploaded AFTER an insert, so `no art` is the expected state --
    and it is the reason inserts are not rendered."""
    assert "no art" in br.summarize_new("cards", {"id": 1, "name": "X", "image": None})
    assert "no art" not in br.summarize_new("cards", {"id": 1, "name": "X", "image": "a.exr"})


def test_colourless_is_named():
    assert "Colourless" in br.summarize_new("cards", {"id": 1, "name": "X", "element": None})


def test_a_rite_is_not_reported_as_missing_art():
    """Rites have no art column in use -- their face is a pattern coloured from
    `image_data` -- and no stat since `foresight` was dropped."""
    assert br.summarize_new("rites", {"id": 1, "name": "R", "image_data": {}}) == "• **R** `#1`"


def test_a_stale_attunement_key_is_not_reported():
    # The field is gone. Rows written before the migration still carry it.
    assert "attune" not in br.summarize_new("aspects", {"id": 1, "name": "A", "attunement": 1})


def test_zero_valence_is_shown():
    assert "v0" in br.summarize_new("cards", {"id": 1, "name": "X", "valence": 0})


def test_unnamed_row_does_not_crash():
    assert "(unnamed)" in br.summarize_new("cards", {"id": 1})


# ---------------------------------------------------------------------------
# Fitting to Discord's limits
# ---------------------------------------------------------------------------

def test_truncation_is_always_announced():
    """Silent truncation is the worst case for a write report: it reads as
    'that is everything that changed' when it is not."""
    out = br.fit(["x" * 200] * 20)
    assert len(out) <= 1024
    assert "more" in out


def test_short_lists_pass_through_whole():
    assert br.fit(["a", "b"]) == "a\nb"


def test_empty_list_has_a_placeholder():
    assert br.fit([]) == "—"


def test_renderable_tables_map_to_kinds():
    """Only these three can be drawn; a bosses or custom_actions row cannot."""
    assert br.RENDERABLE == {"cards": "card", "aspects": "aspect", "rites": "rite", "events": "rite"}
    assert "bosses" not in br.RENDERABLE


def test_render_cap_is_bounded():
    from azoth_commands.misc import MAX_RENDERED
    assert 1 <= MAX_RENDERED <= 25, "rendering is ~0.7s each on a cold cache"


# ---------------------------------------------------------------------------
# Labels: the table is named once, not on every record
# ---------------------------------------------------------------------------
# A nine-card update read "Accretion · cards", "Confluence · cards", nine times.
# The suffix disambiguates nothing when every row is a card -- but it cannot
# just be dropped, because names DO collide across types (`deck_contents` is a
# universal join table for exactly that reason).

def _update_groups(*names, table="cards"):
    return {(table, n): ["`text`: a → b"] for n in names}


def test_a_single_table_update_labels_records_by_name_alone():
    labels = [f[0] for f in br.report_fields(_update_groups("Recall", "Grasp"))]
    assert labels == ["Recall", "Grasp"]


def test_a_single_table_update_names_its_table_in_the_footer():
    assert br.table_note(_update_groups("Recall")) == "All records are in cards."


def test_a_multi_table_update_keeps_the_table_on_every_label():
    """Two things called Recall in different tables are two different things."""
    groups = {("cards", "Recall"): ["x"], ("aspects", "Recall"): ["y"]}
    assert [f[0] for f in br.report_fields(groups)] == ["Recall · cards", "Recall · aspects"]


def test_a_multi_table_update_has_no_footer_note():
    """It would have to name both tables, which the labels already do."""
    assert br.table_note({("cards", "A"): ["x"], ("aspects", "B"): ["y"]}) is None


def test_a_record_with_no_changes_says_so():
    """An empty field value is a Discord 400. It also has to read as 'nothing
    changed' rather than as a rendering failure."""
    label, value, _ = br.report_fields({("cards", "Grasp"): []}, "no field changed")[0]
    assert (label, value) == ("Grasp", "*no field changed*")


def test_table_note_can_name_what_it_covers():
    assert br.table_note({("cards", "A"): []}, "updated records") == \
        "All updated records are in cards."


# ---------------------------------------------------------------------------
# /bulk_apply: one report, driven by each result's section
# ---------------------------------------------------------------------------
# Since 2026-12-02 one file inserts, updates and adds to decks. The report must
# show each the way its old command did: an insert as a line per new row (not
# rendered, the art comes later), an update as a field diff per record (and
# rendered), and a deck addition as what went into which deck.

def _insert(table, row, index=0):
    return {"section": "insert", "table": table, "index": index, "id": row.get("id"),
            "name": row.get("name"), "before": None, "after": row}


def _update(table, before, after, index=0):
    return {"section": "update", "table": table, "index": index, "id": after.get("id"),
            "name": after.get("name"), "before": before, "after": after}


def _added(deck_id, name, *items):
    return {"section": "add_to_decks", "table": "add_to_decks", "index": 0, "id": deck_id,
            "name": name, "before": None,
            "after": {"id": deck_id, "name": name, "added": [
                {"content_type": "card", "content_id": i, "name": n} for i, n in items]}}


MIXED = [
    _insert("cards", {"id": 501, "name": "Newbie", "element": "sol", "valence": 3}),
    _insert("cards", {"id": 502, "name": "Second", "element": "luna", "valence": 1}, 1),
    _update("cards", {"id": 89, "name": "Recall", "text": "Draw 1"},
            {"id": 89, "name": "Recall", "text": "Draw 2"}),
    _update("aspects", {"id": 412, "name": "Old"}, {"id": 412, "name": "Renamed"}),
    _added(3, "Base Draft Deck", (501, "Newbie"), (502, "Second")),
]


def test_sections_come_in_the_order_applied():
    labels = [label for label, _, _ in br.apply_report(MIXED)[0]]
    assert labels == ["New cards (2)", "Recall #89 · cards", "Renamed #412 · aspects",
                      "Added to decks (1)"]


def test_an_insert_lists_each_new_row_with_its_id():
    fields = br.apply_report(MIXED)[0]
    value = fields[0][1]
    assert "Newbie" in value and "#501" in value and "Sol" in value
    assert "Second" in value and "#502" in value


def test_an_update_shows_its_field_diff():
    fields = dict((label, value) for label, value, _ in br.apply_report(MIXED)[0])
    assert fields["Recall #89 · cards"] == "`text`: Draw 1 → Draw 2"
    assert fields["Renamed #412 · aspects"] == "`name`: Old → Renamed"


def test_only_updated_items_are_rendered():
    """Art is uploaded after an insert, so a new card would render with a hole
    where its art goes. The updated ones are drawn."""
    touched = br.apply_report(MIXED)[2]
    assert [(row["id"], kind) for row, kind in touched] == [(89, "card"), (412, "aspect")]


def test_a_deck_addition_says_what_went_where():
    value = br.apply_report(MIXED)[0][-1][1]
    assert "Base Draft Deck" in value and "#3" in value
    assert "2 added" in value and "Newbie" in value and "Second" in value


def test_two_updates_sharing_a_name_stay_apart():
    """Updates match by id, so two rows of one name can both be in a file. A
    report keyed by name alone would show one and drop the other."""
    results = [_update("cards", {"id": 1, "name": "Twin", "text": "a"}, {"id": 1, "name": "Twin", "text": "b"}),
               _update("cards", {"id": 2, "name": "Twin", "text": "c"}, {"id": 2, "name": "Twin", "text": "d"}, 1)]
    labels = [label for label, _, _ in br.apply_report(results)[0]]
    assert labels == ["Twin #1", "Twin #2"]


def test_a_single_table_update_names_its_table_once():
    results = [_update("cards", {"id": 1, "name": "A", "text": "a"}, {"id": 1, "name": "A", "text": "b"})]
    fields, notes, _ = br.apply_report(results)
    assert fields[0][0] == "A #1"
    assert "All updated records are in cards." in notes


def test_new_renderable_rows_explain_why_they_are_not_drawn():
    notes = br.apply_report([_insert("cards", {"id": 1, "name": "A"})])[1]
    assert any("not rendered" in note for note in notes)
    assert not any("not rendered" in note for note in
                   br.apply_report([_insert("bosses", {"id": 1, "name": "B"})])[1])


def test_an_update_that_changed_nothing_says_so():
    results = [_update("cards", {"id": 1, "name": "A", "text": "a"}, {"id": 1, "name": "A", "text": "a"})]
    assert br.apply_report(results)[0][0][1] == "*no field changed*"


def test_a_result_without_a_section_is_still_reported():
    """The function always names one; should a result ever come back without,
    it is placed by its `before` rather than dropped."""
    results = [{"table": "cards", "index": 0, "id": 1, "name": "A", "before": {"text": "a"},
                "after": {"id": 1, "name": "A", "text": "b"}},
               {"table": "cards", "index": 0, "id": 2, "name": "B", "before": None,
                "after": {"id": 2, "name": "B"}}]
    labels = [label for label, _, _ in br.apply_report(results)[0]]
    assert labels == ["New cards (1)", "A #1"]


def test_the_title_counts_each_section():
    assert br.apply_title(MIXED) == "Bulk apply — 2 inserted · 2 updated · 1 deck added to"
    assert br.apply_title(MIXED[2:3]) == "Bulk apply — 1 updated"
