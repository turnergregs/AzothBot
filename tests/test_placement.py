"""`azoth_logic/placement.py` — one pool deck per item: `/place`, `/remove`, `/bulk_apply`'s check.

The incident (2026-12-18): Twofold, an aspect, went into the Base Draft Deck with
no copy in its pack, so the game dealt it from the tutorial's first shop, before
aspects were taught. `/add_to_deck` wrote one deck and knew nothing of packs, and
`/merge_staging` would have done the same (it sent every aspect to the deck
holding the most aspects). These pin the replacement: an item is in one pool
deck, found by usage type, and Base is a stated choice for a kind a lesson
teaches.

The database is faked at the `supabase_helpers` entry points the module touches.
"""
import pytest

import supabase_helpers
from azoth_logic import placement
from azoth_logic.placement import PlacementError


def _deck(deck_id, name, usage_type, archived=False, deck_type="base"):
    return {"id": deck_id, "name": name, "type": deck_type, "usage_type": usage_type,
            "archived_at": "2026-01-01" if archived else None}


DECKS = [
    _deck(3, "Base Pool", "draft"),
    _deck(36, "Rite Pool", "weighted"),
    _deck(42, "Aspect Pack", "pack"),
    _deck(47, "Echo Pack", "pack"),
    _deck(21, "Holding", "staging"),
    # Not pool decks: never written, named when they hold the item.
    _deck(29, "Starter", "starter"),
    _deck(37, "Curses", "curse"),
    _deck(63, "Old Echo", "pack", archived=True),
    _deck(90, "Someone's", "draft", deck_type="custom"),
]

WEAPON = [{"name": "Weapon", "damage": 4}]
CARDS = [
    {"id": 100, "name": "Plain", "actions": [{"action": "draw", "amount": 1}],
     "triggers": [], "properties": []},
    {"id": 101, "name": "Blade", "actions": [], "triggers": [], "properties": WEAPON},
    {"id": 102, "name": "Spark", "actions": [], "properties": [],
     "triggers": [{"event": "link_played", "actions": [{"action": "gain", "resource": "Combo"}]}]},
    {"id": 103, "name": "Retired", "actions": [], "triggers": [], "properties": []},
]
ASPECTS = [{"id": 216, "name": "Twofold"}, {"id": 217, "name": "Packed"}]
RITES = [{"id": 85, "name": "Rite"}]


def _row(row_id, deck_id, content_type, content_id):
    return {"id": row_id, "deck_id": deck_id, "content_type": content_type,
            "content_id": content_id}


ROWS = [
    _row(1, 3, "card", 100),
    _row(2, 3, "aspect", 217), _row(3, 42, "aspect", 217),    # an old base copy
    _row(4, 3, "aspect", 216),                                  # Twofold: Base only
    _row(5, 47, "card", 101), _row(6, 29, "card", 101),         # a starter copy too
    _row(7, 63, "card", 101),                                   # an archived pack
    _row(8, 36, "rite", 85), _row(9, 44, "rite", 85),           # 44: no such deck
    _row(10, 21, "card", 102),
]


@pytest.fixture
def db(monkeypatch):
    state = {
        "decks": [dict(d) for d in DECKS], "cards": CARDS, "aspects": ASPECTS, "rites": RITES,
        "deck_contents": [dict(r) for r in ROWS],
        "inserts": [], "deleted": [], "stamped": [],
        "fail_insert": False, "fail_delete": False,
    }

    def matches(row, filters):
        for key, value in (filters or {}).items():
            if isinstance(value, list):
                if row.get(key) not in value:
                    return False
            elif row.get(key) != value:
                return False
        return True

    def fetch_all(table, columns=None, filters=None, sort=None, limit=None):
        return [dict(r) for r in state[table] if matches(r, filters)]

    def create_record(table, data):
        if state["fail_insert"]:
            raise supabase_helpers.SupabaseQueryError("boom")
        state["inserts"].append((table, data))
        state["deck_contents"].append({"id": 1000 + len(state["inserts"]), **data})
        return [data]

    def delete_deck_contents(row_ids):
        if state["fail_delete"]:
            raise supabase_helpers.SupabaseQueryError("boom")
        state["deleted"].append(sorted(row_ids))
        state["deck_contents"] = [r for r in state["deck_contents"] if r["id"] not in row_ids]
        return []

    def update_record(table, record_id, data):
        state["stamped"].append((table, record_id))
        return [{"id": record_id}]

    monkeypatch.setattr(supabase_helpers, "fetch_all", fetch_all)
    monkeypatch.setattr(supabase_helpers, "create_record", create_record)
    monkeypatch.setattr(supabase_helpers, "delete_deck_contents", delete_deck_contents)
    monkeypatch.setattr(supabase_helpers, "update_record", update_record)
    return state


def _decks_holding(db, content_type, content_id):
    return sorted(r["deck_id"] for r in db["deck_contents"]
                  if r["content_type"] == content_type and r["content_id"] == content_id)


# ---------------------------------------------------------------------------
# /place
# ---------------------------------------------------------------------------

def test_placing_in_a_pack_leaves_only_the_pack(db):
    """The Twofold fix as one command: into its pack, out of Base."""
    plan = placement.place_plan("aspect:216", "pack:42")
    placement.place_apply(plan)
    assert _decks_holding(db, "aspect", 216) == [42]


def test_the_new_deck_is_added_before_anything_is_removed(db, monkeypatch):
    """Never out of the game halfway: a failed delete leaves it in both decks,
    and the reply says to run it again."""
    db["fail_delete"] = True
    plan = placement.place_plan("aspect:216", "pack:42")
    with pytest.raises(PlacementError) as err:
        placement.place_apply(plan)
    assert _decks_holding(db, "aspect", 216) == [3, 42]
    assert "again" in str(err.value)


def test_a_failed_add_changes_nothing(db):
    db["fail_insert"] = True
    plan = placement.place_plan("aspect:216", "pack:42")
    with pytest.raises(PlacementError):
        placement.place_apply(plan)
    assert db["deleted"] == [] and _decks_holding(db, "aspect", 216) == [3]


def test_an_item_already_in_the_deck_only_loses_the_other_copies(db):
    """Packed sits in its pack and still has an old base copy: no second pack
    copy, the base one goes."""
    plan = placement.place_plan("aspect:217", "pack:42")
    assert plan["add"] is False
    placement.place_apply(plan)
    assert db["inserts"] == [] and _decks_holding(db, "aspect", 217) == [42]


def test_placing_where_it_already_only_lives_changes_nothing(db):
    plan = placement.place_plan("card:100", "base")
    assert plan["add"] is False and plan["remove"] == []
    assert placement.place_apply(plan) == []
    assert db["inserts"] == [] and db["deleted"] == [] and db["stamped"] == []


def test_non_pool_decks_are_left_and_named(db):
    """A starter or curse copy, or one in an archived pack, is not a pool deck."""
    plan = placement.place_plan("card:101", "staging", confirm_base=True)
    placement.place_apply(plan)
    assert _decks_holding(db, "card", 101) == [21, 29, 63]
    assert "Starter" in placement.place_report(plan)


def test_base_means_the_deck_that_deals_the_kind(db):
    """No ids: a Rite's Base is the weighted deck, a card's the draft deck."""
    rite = placement.place_plan("rite:85", "base", confirm_base=True)
    card = placement.place_plan("card:103", "base")
    assert rite["target"]["id"] == 36 and card["target"]["id"] == 3


def test_every_touched_deck_is_stamped(db):
    placement.place_apply(placement.place_plan("aspect:217", "pack:47"))
    assert sorted(i for _, i in db["stamped"]) == [3, 42, 47]


@pytest.mark.parametrize("ref, why", [
    ("aspect:216", "an aspect"),
    ("rite:85", "a Rite"),
    ("card:101", "a weapon"),
    ("card:102", "XP"),
])
def test_base_is_refused_for_what_a_lesson_teaches(db, ref, why):
    with pytest.raises(PlacementError) as err:
        placement.place_plan(ref, "base")
    assert why in str(err.value) and "confirm_base" in str(err.value)


def test_the_refusal_names_the_pack_holding_most_of_the_kind(db):
    with pytest.raises(PlacementError) as err:
        placement.place_plan("aspect:216", "base")
    assert "Aspect Pack" in str(err.value)


def test_confirm_base_allows_it(db):
    placement.place_apply(placement.place_plan("card:102", "base", confirm_base=True))
    assert _decks_holding(db, "card", 102) == [3]


def test_a_plain_card_goes_to_base_unasked(db):
    placement.place_apply(placement.place_plan("card:103", "base"))
    assert _decks_holding(db, "card", 103) == [3]


@pytest.mark.parametrize("deck", ["pack:63", "pack:3", "Nowhere"])
def test_a_deck_that_is_not_a_live_pool_deck_is_refused(db, deck):
    with pytest.raises(PlacementError):
        placement.place_plan("card:103", deck)


def test_a_pack_can_be_typed_by_name(db):
    assert placement.place_plan("card:103", "echo pack")["target"]["id"] == 47


def test_the_picker_offers_base_staging_and_only_live_packs(db):
    values = list(placement.deck_choices("").values())
    assert values == ["base", "staging", "pack:42", "pack:47"]


# ---------------------------------------------------------------------------
# /remove
# ---------------------------------------------------------------------------

def test_remove_empties_every_pool_deck_and_only_those(db):
    plan = placement.remove_plan("card:101")
    placement.remove_apply(plan)
    assert _decks_holding(db, "card", 101) == [29, 63]
    assert "Starter" in placement.remove_report(plan)


def test_remove_takes_base_and_pack_copies_together(db):
    placement.remove_apply(placement.remove_plan("aspect:217"))
    assert _decks_holding(db, "aspect", 217) == []
    assert len(db["deleted"]) == 1, "one request"


def test_a_typed_name_matching_several_items_is_refused(db, monkeypatch):
    db["cards"] = CARDS + [{"id": 104, "name": "Twofold", "actions": [], "triggers": [],
                            "properties": []}]
    with pytest.raises(PlacementError):
        placement.remove_plan("Twofold")


# ---------------------------------------------------------------------------
# /bulk_apply's check
# ---------------------------------------------------------------------------

def _refused(payload) -> str:
    with pytest.raises(PlacementError) as err:
        placement.check_bulk(payload)
    return str(err.value)


def test_a_new_aspect_into_base_is_refused(db):
    assert "an aspect" in _refused({
        "insert": {"aspects": [{"name": "New"}]},
        "add_to_decks": [{"id": 3, "contents": [{"content_type": "aspect", "name": "New"}]}]})


def test_base_only_on_the_row_or_the_entry_allows_it(db):
    placement.check_bulk({
        "insert": {"aspects": [{"name": "New", "base_only": True}]},
        "add_to_decks": [{"id": 3, "contents": [{"content_type": "aspect", "name": "New"}]}]})
    placement.check_bulk({
        "insert": {"aspects": [{"name": "New"}]},
        "add_to_decks": [{"id": 3, "contents": [
            {"content_type": "aspect", "name": "New", "base_only": True}]}]})


def test_a_new_item_into_a_pack_passes(db):
    placement.check_bulk({
        "insert": {"aspects": [{"name": "New"}]},
        "add_to_decks": [{"id": 42, "contents": [{"content_type": "aspect", "name": "New"}]}]})


def test_two_pool_decks_for_one_item_is_refused(db):
    assert "2 pool decks" in _refused({
        "insert": {"cards": [{"name": "New"}]},
        "add_to_decks": [{"id": 3, "contents": [{"name": "New"}]},
                         {"id": 47, "contents": [{"name": "New"}]}]})


def test_one_deck_named_twice_is_a_copy_too_many(db):
    assert "2 times" in _refused({
        "insert": {"cards": [{"name": "New"}]},
        "add_to_decks": [{"id": 47, "contents": [{"name": "New"}, {"name": "New"}]}]})


def test_an_existing_item_in_a_pool_deck_is_pointed_at_place(db):
    assert "/place" in _refused(
        {"add_to_decks": [{"id": 47, "contents": [{"content_type": "aspect", "content_id": 216}]}]})


def test_a_second_copy_in_the_same_deck_is_refused(db):
    assert "already in" in _refused(
        {"add_to_decks": [{"id": 3, "contents": [{"content_id": 100}]}]})


def test_a_retired_item_may_be_put_back(db):
    placement.check_bulk({"add_to_decks": [{"id": 47, "contents": [{"content_id": 103}]}]})


def test_a_new_pool_deck_and_raw_deck_contents_are_checked_too(db):
    assert "/place" in _refused({"insert": {"decks": [
        {"name": "New Pack", "type": "base", "usage_type": "pack",
         "contents": [{"content_type": "aspect", "content_id": 216}]}]}})
    assert "/place" in _refused({"insert": {"deck_contents": [
        {"deck_id": 47, "content_type": "card", "content_id": 100}]}})


def test_non_pool_decks_are_not_checked(db):
    """A starter deck may hold what also lives in a pack."""
    placement.check_bulk({"add_to_decks": [{"id": 29, "contents": [{"content_id": 100}]}]})


def test_every_problem_is_listed_at_once(db):
    message = _refused({
        "insert": {"aspects": [{"name": "New"}]},
        "add_to_decks": [{"id": 3, "contents": [
            {"content_type": "aspect", "name": "New"},
            {"content_type": "aspect", "content_id": 217}]}]})
    assert "an aspect" in message and "/place" in message


def test_a_file_putting_nothing_in_a_deck_reads_nothing(db, monkeypatch):
    monkeypatch.setattr(supabase_helpers, "fetch_all",
                        lambda *a, **k: pytest.fail("read the database"))
    placement.check_bulk({"insert": {"cards": [{"name": "A"}]}})


def test_base_only_is_stripped_before_the_call():
    out = placement.strip_base_only({
        "insert": {"cards": [{"name": "A", "base_only": True}],
                   "decks": [{"name": "D", "contents": [{"name": "A", "base_only": True}]}]},
        "add_to_decks": [{"id": 3, "contents": [{"name": "A", "base_only": True}]}]})
    assert "base_only" not in repr(out)
