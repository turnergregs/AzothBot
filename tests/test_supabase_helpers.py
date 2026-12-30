"""Tests for the Supabase access layer.

Most of these are REGRESSION tests for specific bugs, named at each site. The
theme is the one that cost the most debugging time: **a failure must never look
like an empty result.** Every call site in this codebase renders `[]` as
"not found", so a swallowed error is silently wrong rather than loudly broken.
"""
import pytest

import json

import supabase_helpers as h


def test_a_number_of_any_length_can_be_read_from_a_reply():
    """combo_numeric comes with every digit; Python stops at 4,300 by default."""
    assert json.loads("9" * 26001) > 10 ** 26000


# ---------------------------------------------------------------------------
# The pre-flight guard
# ---------------------------------------------------------------------------
# RLS denial is NOT an exception: PostgREST answers a blocked SELECT with HTTP
# 200 and an empty array. No amount of error handling catches that, so the table
# is checked against the loaded key's capabilities BEFORE the query is sent.

@pytest.mark.parametrize("table", sorted(h.ANON_INSERT_ONLY))
def test_insert_only_tables_are_refused_under_anon(monkeypatch, table):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "anon")
    with pytest.raises(h.SupabaseUnreadableError) as e:
        h.fetch_all(table)
    assert "INSERT-only" in str(e.value)
    assert table in str(e.value)


@pytest.mark.parametrize("table", sorted(h.ANON_NO_POLICY))
def test_no_policy_tables_are_refused_under_anon(monkeypatch, table):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "anon")
    with pytest.raises(h.SupabaseUnreadableError) as e:
        h.fetch_all(table)
    assert "no SELECT policy" in str(e.value)


@pytest.mark.parametrize("view", sorted(h.SERVICE_ROLE_ONLY_VIEWS))
def test_turn_grain_views_are_refused_under_anon(monkeypatch, view):
    """REGRESSION (2026-08-31): these were readable by anon.

    A view over the INSERT-only turn tables WITHOUT `security_invoker` runs as
    its owner and hands out exactly the rows the policy withholds -- and
    `turn_clearing_view` is one row per turn. They are invoker-run and
    service_role-only now, which means an anon key cannot read them either, so
    they belong in the guard for the same reason the tables do.
    """
    monkeypatch.setattr(h, "SUPABASE_ROLE", "anon")
    with pytest.raises(h.SupabaseUnreadableError) as e:
        h.fetch_all(view)
    assert "service_role only" in str(e.value)
    assert view in str(e.value)


def test_the_player_card_view_fails_loudly_rather_than_reading_empty(monkeypatch):
    """The one that would otherwise become a WRONG ANSWER, not a missing one.

    `/stats player` replies "No stats found for X" on an empty result. Under an
    anon key that would read as a player who has never played, rather than as a
    key that cannot see them -- the precise failure this guard exists to stop.
    """
    monkeypatch.setattr(h, "SUPABASE_ROLE", "anon")
    with pytest.raises(h.SupabaseUnreadableError):
        h.fetch_all("player_info_view")


def test_service_role_may_read_everything(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    monkeypatch.setattr(h, "supabase", fake_supabase({"turns": [{"uuid": "t1"}]}))
    assert h.fetch_all("turns") == [{"uuid": "t1"}]


def test_unknown_role_is_treated_as_not_proven(monkeypatch):
    # An unrecognised key format must NOT be assumed privileged -- guessing
    # "probably service_role" reintroduces the silent-empty failure.
    monkeypatch.setattr(h, "SUPABASE_ROLE", "unknown")
    with pytest.raises(h.SupabaseUnreadableError):
        h.fetch_all("turns")


def test_unguarded_tables_are_unaffected(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "anon")
    monkeypatch.setattr(h, "supabase", fake_supabase({"cards": [{"id": 1}]}))
    assert h.fetch_all("cards") == [{"id": 1}]


def test_dropped_table_is_not_in_the_guard():
    # fate_types was dropped 2026-08-26. A dropped table already fails loudly
    # with PGRST205; listing it here would misreport it as a permissions problem.
    assert "fate_types" not in h.ANON_UNREADABLE


# ---------------------------------------------------------------------------
# Failures raise; only genuine emptiness returns []
# ---------------------------------------------------------------------------

def test_query_failure_raises_rather_than_returning_empty(monkeypatch, fake_supabase):
    # REGRESSION: fetch_all used to catch everything and return []. A missing
    # table, an RLS denial and an empty result were indistinguishable.
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    monkeypatch.setattr(h, "supabase", fake_supabase(raises={"cards": RuntimeError("boom")}))
    with pytest.raises(h.SupabaseQueryError) as e:
        h.fetch_all("cards")
    assert "cards" in str(e.value) and "boom" in str(e.value)


def test_genuinely_empty_still_returns_empty(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    monkeypatch.setattr(h, "supabase", fake_supabase({"cards": []}))
    assert h.fetch_all("cards") == []


def test_both_error_types_share_a_base_class():
    # Callers that only want "did the database work" catch one thing.
    assert issubclass(h.SupabaseQueryError, h.SupabaseError)
    assert issubclass(h.SupabaseUnreadableError, h.SupabaseError)


# ---------------------------------------------------------------------------
# Query construction
# ---------------------------------------------------------------------------

def test_filters_dispatch_by_value_type(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"cards": []})
    monkeypatch.setattr(h, "supabase", fs)
    h.fetch_all("cards", filters={"archived_at": None, "id": [1, 2], "name": "X"})
    kinds = {f[0] for f in fs.log["cards"]["filters"]}
    assert kinds == {"is", "in", "eq"}, "None -> is null, list -> in, scalar -> eq"


def test_a_tuple_filter_is_a_comparison(monkeypatch, fake_supabase):
    """2026-10-08: /stats paths reads a window of `games` by `started_at`."""
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"games": [{"started_at": "2026-10-01"}, {"started_at": "2026-10-07"}]})
    monkeypatch.setattr(h, "supabase", fs)
    rows = h.fetch_all("games", filters={"started_at": ("gte", "2026-10-05")})
    assert ("gte", "started_at", "2026-10-05") in fs.log["games"]["filters"]
    assert rows == [{"started_at": "2026-10-07"}]


def test_an_unknown_comparison_is_refused(monkeypatch, fake_supabase):
    """Not passed through as an attribute name: a typo would otherwise call
    whatever method of the query builder it happened to name."""
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    monkeypatch.setattr(h, "supabase", fake_supabase({"games": []}))
    with pytest.raises(ValueError):
        h.fetch_all("games", filters={"started_at": ("select", "x")})


def test_sort_prefix_controls_direction(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"games": []})
    monkeypatch.setattr(h, "supabase", fs)
    h.fetch_all("games", sort=["-created_at", "name"])
    assert fs.log["games"]["order"] == [("created_at.desc,name.asc", False)]


def test_multi_column_sort_is_one_request_parameter(monkeypatch, fake_supabase):
    """REGRESSION (2026-08-27): every column after the first was ignored.

    postgrest-py's .order() does `params.add("order", ...)`, so a call per column
    sends `order=a&order=b` and PostgREST honours only the first. `/decks` asked
    for `["usage_type", "name"]` and got decks grouped by usage type and then
    ordered arbitrarily inside each group -- which reads as a working sort until
    you look at it. PostgREST wants one `order=a.asc,b.asc`.
    """
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"decks": []})
    monkeypatch.setattr(h, "supabase", fs)
    h.fetch_all("decks", sort=["usage_type", "name"])
    assert len(fs.log["decks"]["order"]) == 1, "one call, not one per column"
    assert fs.log["decks"]["order"][0][0] == "usage_type.asc,name.asc"


def test_a_single_column_sort_still_carries_its_direction(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"games": []})
    monkeypatch.setattr(h, "supabase", fs)
    h.fetch_all("games", sort=["-created_at"])
    assert fs.log["games"]["order"] == [("created_at.desc", False)]


def test_limit_is_pushed_to_the_server(monkeypatch, fake_supabase):
    # REGRESSION: the leaderboard fetched with no limit and sliced in Python,
    # hitting PostgREST's 1000-row default against a larger view.
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"leaderboard_view": [{"n": i} for i in range(50)]})
    monkeypatch.setattr(h, "supabase", fs)
    rows = h.fetch_all("leaderboard_view", limit=10)
    assert fs.log["leaderboard_view"]["limit"] == 10
    assert len(rows) == 10


# --- Paging past PostgREST's row cap (2026-09-29) ----------------------------------
# REGRESSION: fetch_all sent one request, and PostgREST answers at most 1000
# rows without saying it stopped. `draft_item_offer_view` (read in full by
# /stats draft items) was ~500 rows and growing: past 1000 the report would
# have ranked a partial sample with no error. The fake enforces the cap.

def _paged(monkeypatch, fake_supabase, table, rows, shuffle=None):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({table: rows}, shuffle=shuffle)
    monkeypatch.setattr(h, "supabase", fs)
    return fs


def test_a_read_past_the_row_cap_comes_back_whole(monkeypatch, fake_supabase):
    fs = _paged(monkeypatch, fake_supabase, "cards", [{"id": i} for i in range(2500)])
    rows = h.fetch_all("cards")
    assert [r["id"] for r in rows] == list(range(2500))
    requests = fs.log["cards"]["requests"]
    # A probe that came back full, then three pages under a total order.
    assert [r["range"] for r in requests[1:]] == [(0, 1000), (1000, 2000), (2000, 3000)]
    assert all(r["order"] == "id.asc" for r in requests[1:])


def test_a_read_that_fits_one_page_is_one_request(monkeypatch, fake_supabase):
    fs = _paged(monkeypatch, fake_supabase, "cards", [{"id": i} for i in range(999)])
    assert len(h.fetch_all("cards")) == 999
    assert len(fs.log["cards"]["requests"]) == 1


def test_a_limit_is_still_one_request(monkeypatch, fake_supabase):
    fs = _paged(monkeypatch, fake_supabase, "cards", [{"id": i} for i in range(2500)])
    assert len(h.fetch_all("cards", limit=10)) == 10
    assert fs.log["cards"]["requests"] == [{"order": None, "range": None, "limit": 10}]


def test_a_limit_above_the_cap_pages_up_to_it(monkeypatch, fake_supabase):
    _paged(monkeypatch, fake_supabase, "cards", [{"id": i} for i in range(2500)])
    assert [r["id"] for r in h.fetch_all("cards", limit=1500)] == list(range(1500))


def test_pages_are_read_over_a_total_order(monkeypatch, fake_supabase):
    """Offset paging over a sort with ties can return a row twice and skip
    another: Postgres may order tied rows differently on each request. A view
    with no key column, sorted on a column with ties, shuffled per request."""
    import random
    calls = iter(range(100))

    def shuffle(rows):
        random.Random(next(calls)).shuffle(rows)
        return rows

    rows = [{"grp": i // 7, "n": i, "data": {"k": i}} for i in range(2500)]
    fs = _paged(monkeypatch, fake_supabase, "draft_item_offer_view", rows, shuffle=shuffle)
    got = h.fetch_all("draft_item_offer_view", sort=["-grp"])
    assert sorted(r["n"] for r in got) == list(range(2500))          # none twice, none missed
    order = fs.log["draft_item_offer_view"]["requests"][-1]["order"]
    assert order == "grp.desc,n.asc"   # the sort asked for leads; no json column


def test_a_query_failure_while_paging_still_raises(monkeypatch, fake_supabase):
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"cards": [{"id": i} for i in range(2500)]},
                       raises={"cards": RuntimeError("boom")})
    monkeypatch.setattr(h, "supabase", fs)
    with pytest.raises(h.SupabaseQueryError):
        h.fetch_all("cards")


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------

def test_soft_delete_returns_the_updated_rows(monkeypatch, fake_supabase):
    # REGRESSION: soft_delete_record called `.data` on update_record's return
    # value, which is already a list -> AttributeError, swallowed, returned None.
    # Callers check `if not success`, so /delete_deck and /delete_hero reported
    # "Failed to delete" on every SUCCESSFUL archive.
    monkeypatch.setattr(h, "supabase", fake_supabase({"decks": [{"id": 7}]}))
    assert h.soft_delete_record("decks", 7), "must be truthy on success"


def test_soft_delete_sets_archived_at(monkeypatch, fake_supabase):
    fs = fake_supabase({"decks": [{"id": 7}]})
    monkeypatch.setattr(h, "supabase", fs)
    h.soft_delete_record("decks", 7)
    payload = fs.log["decks"]["update"]
    assert "archived_at" in payload and payload["archived_at"]


def test_update_record_stamps_updated_at(monkeypatch, fake_supabase):
    fs = fake_supabase({"cards": [{"id": 1}]})
    monkeypatch.setattr(h, "supabase", fs)
    h.update_record("cards", 1, {"name": "New"})
    assert "updated_at" in fs.log["cards"]["update"]


@pytest.mark.parametrize("fn,args", [
    (lambda: h.create_record("cards", {"name": "x"}), None),
    (lambda: h.update_record("cards", 1, {"name": "x"}), None),
    (lambda: h.delete_record("cards", 1), None),
])
def test_mutations_raise_on_failure(monkeypatch, fake_supabase, fn, args):
    monkeypatch.setattr(h, "supabase", fake_supabase(raises={"cards": RuntimeError("nope")}))
    with pytest.raises(h.SupabaseQueryError):
        fn()


# ---------------------------------------------------------------------------
# Deck item references
# ---------------------------------------------------------------------------
# Names collide across content types, so autocomplete round-trips an encoded
# ref rather than a bare name.

@pytest.mark.parametrize("ct,cid", [("card", 447), ("aspect", 12), ("rite", 3), ("event", 3)])
def test_item_ref_round_trips(ct, cid):
    assert h.parse_item_ref(h.encode_item_ref(ct, cid)) == (ct, cid)


@pytest.mark.parametrize("value", ["ritual:1"])
def test_retired_content_types_no_longer_parse(value):
    # Retired 2026-08-26. Must fall through to the raw-name path rather than
    # resolving to a table that no longer participates in decks.
    assert h.parse_item_ref(value) == (None, None)


@pytest.mark.parametrize("value", ["", None, "Just A Name", "card:", "card:abc", "  "])
def test_non_refs_are_rejected(value):
    assert h.parse_item_ref(value) == (None, None)


def test_label_is_disambiguated_by_type_and_id():
    assert h.make_item_label("Diversity", "card", 447) == "Diversity (Card #447)"


@pytest.mark.parametrize("ct", ["card", "aspect", "rite", "event"])
def test_name_column_is_uniform(ct):
    # `challenge_name` was the ritual-only exception; that table is retired.
    assert h.name_column_for(ct) == "name"


def test_display_name_reads_name():
    assert h.get_display_name({"name": "Salvage"}, "card") == "Salvage"


def test_deck_content_types_are_current():
    assert h.DECK_CONTENT_TYPES == ["card", "aspect", "rite"]


def test_deleting_deck_contents_is_one_request_by_row_id(monkeypatch, fake_supabase):
    """2026-12-20, `/place` and `/remove`: every copy an item leaves goes in one
    request (one transaction), named by the rows' own ids, never by item."""
    fs = fake_supabase({"deck_contents": []})
    monkeypatch.setattr(h, "supabase", fs)

    h.delete_deck_contents([5, 6])

    log = fs.log["deck_contents"]
    assert log["delete"] is True
    assert log["filters"] == [("in", "id", [5, 6])]
    assert len(log["requests"]) == 1


def test_a_between_filter_is_a_half_open_range(monkeypatch, fake_supabase):
    """2026-11-12: a filters dict has one entry per column, so a day's window
    on one timestamp is one `between` filter: low <= value < high."""
    monkeypatch.setattr(h, "SUPABASE_ROLE", "service_role")
    fs = fake_supabase({"games": [{"started_at": "2026-10-31"}, {"started_at": "2026-11-01"},
                                  {"started_at": "2026-11-02"}]})
    monkeypatch.setattr(h, "supabase", fs)
    rows = h.fetch_all("games", filters={"started_at": ("between", ("2026-11-01", "2026-11-02"))})
    assert rows == [{"started_at": "2026-11-01"}]
    assert ("gte", "started_at", "2026-11-01") in fs.log["games"]["filters"]
    assert ("lt", "started_at", "2026-11-02") in fs.log["games"]["filters"]


# ---------------------------------------------------------------------------
# Which deck a name means
# ---------------------------------------------------------------------------
# REGRESSION (2026-11-13): deck commands took `matches[0]` of a name lookup.
# Every pack deck has an archived draft twin of the same name, so `/add_to_deck
# Compost` wrote a new aspect into the archived deck, which the game never loads.

_LIVE = {"id": 48, "name": "Compost", "usage_type": "pack", "archived_at": None}
_ARCHIVED = {"id": 60, "name": "Compost", "usage_type": "draft", "archived_at": "2026-11-07T15:16:49"}


@pytest.mark.parametrize("rows", [[_ARCHIVED, _LIVE], [_LIVE, _ARCHIVED]])
def test_a_deck_name_means_the_live_deck_whatever_the_order(rows):
    assert h.pick_deck(rows, "Compost") == (_LIVE, None)
    assert h.pick_deck(rows, "Compost", allow_archived=True) == (_LIVE, None)


def test_two_live_decks_with_one_name_are_refused_not_guessed():
    other = _LIVE | {"id": 49, "usage_type": "draft"}
    deck, problem = h.pick_deck([_LIVE, other], "Compost")
    assert deck is None
    assert "2 live decks" in problem and "id 48 (pack)" in problem and "id 49 (draft)" in problem


def test_an_archived_deck_is_only_taken_when_asked_for():
    deck, problem = h.pick_deck([_ARCHIVED], "Compost")
    assert deck is None
    assert "archived" in problem and "id 60" in problem and "/update_deck" in problem
    assert h.pick_deck([_ARCHIVED], "Compost", allow_archived=True) == (_ARCHIVED, None)


def test_two_archived_decks_are_refused_even_when_archived_is_allowed():
    deck, problem = h.pick_deck([_ARCHIVED, _ARCHIVED | {"id": 61}], "Compost", allow_archived=True)
    assert deck is None and "2 archived decks" in problem


def test_no_deck_by_that_name():
    assert h.pick_deck([], "Nope") == (None, "No deck named `Nope`.")
