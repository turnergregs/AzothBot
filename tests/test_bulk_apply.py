"""`azoth_logic/bulk_apply.py` — the client half of the transactional bulk write.

The database half is exercised separately, against a throwaway Postgres:
`db/tests/bulk_apply_test.sql` in the game repo. Nothing here can prove the
rollback works; what it covers is that this module hands the payload over
unmangled, and turns a rejection into a sentence someone can act on.

The incident being guarded: before 2026-08-27 the bulk commands looped in Python
and issued one request per record, so a failure at record 40 of 60 left 39 rows
written -- and once the `/delete_*` commands were retired there was no way to
remove them from Discord.

Since 2026-12-02 one `/bulk_apply` file carries `insert`, `update` and
`add_to_decks` sections, and an update finds its row by `id` only.
"""
import pytest

from azoth_logic import bulk_apply
from azoth_logic.bulk_apply import BulkApplyError


class FakeRPC:
    """Stands in for `supabase.rpc(fn, params).execute()`."""

    def __init__(self, data=None, raises=None):
        self.data = data if data is not None else []
        self.raises = raises
        self.calls = []

    def rpc(self, fn, params):
        self.calls.append((fn, params))
        return self

    def execute(self):
        if self.raises:
            raise self.raises
        return type("Response", (), {"data": self.data})()


# A well-formed payload, for the tests about what comes back.
PAYLOAD = {"insert": {"cards": [{"name": "A"}]}}


@pytest.fixture
def rpc(monkeypatch):
    def install(data=None, raises=None):
        fake = FakeRPC(data, raises)
        monkeypatch.setattr(bulk_apply, "supabase", fake)
        return fake
    return install


# ---------------------------------------------------------------------------
# The payload reaches the function untouched
# ---------------------------------------------------------------------------

def test_payload_is_passed_through_verbatim(rpc):
    """No reshaping here, and no `mode`: since 2026-12-02 the function takes the
    payload alone and the sections say what each record is.

    The function does the id matching, the deck entry lookup and the
    updated_at stamps. Any of that happening twice -- once here and once in
    SQL -- is how the two halves drift.
    """
    payload = {
        "insert": {"cards": [{"name": "Ashwake", "actions": [{"name": "Draw", "amount": 2}]}]},
        "update": {"cards": [{"id": 89, "name": "Emberwake II"}]},
        "add_to_decks": [{"id": 3, "contents": [{"content_type": "card", "name": "Ashwake"}]}],
    }
    fake = rpc([{"section": "update", "table": "cards", "index": 0, "id": 89,
                 "name": "Emberwake II", "before": {"name": "Emberwake"},
                 "after": {"name": "Emberwake II"}}])

    bulk_apply.apply(payload)

    fn, params = fake.calls[0]
    assert fn == "bulk_apply"
    assert params == {"payload": payload}


def test_results_are_returned_as_given(rpc):
    rows = [{"section": "insert", "table": "cards", "index": 0, "id": 1, "name": "A",
             "before": None, "after": {"id": 1}},
            {"section": "update", "table": "aspects", "index": 0, "id": 2, "name": "B",
             "before": {"id": 2}, "after": {"id": 2}}]
    fake = rpc(rows)
    assert bulk_apply.apply({"insert": {"cards": [{"name": "A"}]}}) == rows
    assert fake.calls


# ---------------------------------------------------------------------------
# Local rejections never reach the database
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("payload, fragment", [
    ([], "must be an object"),
    ("cards", "must be an object"),
    ({}, "empty"),
    ({"insert": []}, "keyed by table name"),
    ({"insert": {"cards": "nope"}}, "must be a list"),
    ({"insert": {"cards": []}}, "empty record list"),
    ({"update": {"cards": ["nope"]}}, "must be an object"),
    ({"insert": {"cards": [{}]}}, "is empty"),
    ({"insert": {}}, "no records"),
    ({"add_to_decks": {"id": 3}}, "must be a list"),
    ({"add_to_decks": []}, "no records"),
    ({"add_to_decks": ["nope"]}, "must be an object"),
    ({"add_to_decks": [{"contents": [{"content_id": 1}]}]}, "needs the deck's `id`"),
    ({"add_to_decks": [{"id": "3", "contents": [{"content_id": 1}]}]}, "must be a number"),
    ({"add_to_decks": [{"id": 3}]}, "non-empty `contents`"),
    ({"add_to_decks": [{"id": 3, "contents": []}]}, "non-empty `contents`"),
    ({"add_to_decks": [{"id": 3, "contents": [{"content_type": "card"}]}]}, "needs a `content_id`"),
    ({"add_to_decks": [{"id": 3, "deck_id": 3, "contents": [{"content_id": 1}]}]}, "unknown key"),
])
def test_malformed_payloads_are_refused_without_a_round_trip(rpc, payload, fragment):
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(payload)
    assert fragment in str(excinfo.value)
    assert fake.calls == [], "a malformed payload should never be sent"


def test_the_old_shape_says_where_its_records_go(rpc):
    """Before 2026-12-02 a payload was keyed by table at the top level, with the
    command choosing insert or update. Such a file must be refused, and the
    message must say what to do -- not just "unknown key"."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"cards": [{"name": "A"}]})
    message = str(excinfo.value)
    assert "`cards`" in message and "`insert`" in message and "`update`" in message
    assert fake.calls == []


def test_an_insert_never_carries_an_id(rpc):
    """An id on an insert is almost always an update filed in the wrong
    section; the database assigns new ids."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"insert": {"cards": [{"id": 89, "name": "A"}]}})
    assert "`update`" in str(excinfo.value)
    assert fake.calls == []


def test_an_update_needs_an_id(rpc):
    """Updates match by id only (2026-12-02). A name is not unique -- a pack deck
    has an archived twin of the same name -- so a record with only a name must
    not be sent hoping it matches the right row."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"update": {"cards": [{"name": "Ashwake", "text": "x"}]}})
    assert "no `id`" in str(excinfo.value)
    assert fake.calls == []


@pytest.mark.parametrize("bad_id", ["89", None, True, [89]])
def test_an_update_id_must_be_a_number(rpc, bad_id):
    """`True` is an int in Python but a boolean in JSON, which the function
    rejects; it must not slip through here as id 1."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"update": {"cards": [{"id": bad_id, "text": "x"}]}})
    assert "must be a number" in str(excinfo.value)
    assert fake.calls == []


def test_new_name_is_refused(rpc):
    """The row is found by id, so `name` renames; `new_name` would otherwise
    reach the database as an unknown column, or be mistaken for a rename that
    did not happen."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"update": {"cards": [{"id": 89, "new_name": "Ashwake"}]}})
    assert "set `name` to rename" in str(excinfo.value)
    assert fake.calls == []


@pytest.mark.parametrize("record", [{"id": 89}, {"id": 89, "updated_at": "now()"}])
def test_an_update_that_changes_nothing_is_refused(rpc, record):
    """`updated_at` is stamped by the function, so on its own it is no change."""
    fake = rpc()
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply({"update": {"cards": [record]}})
    assert "changes nothing" in str(excinfo.value)
    assert fake.calls == []


def test_an_update_may_rename_through_name(rpc):
    fake = rpc([{"section": "update", "table": "cards", "index": 0, "id": 89,
                 "name": "Ashwake", "before": {}, "after": {}}])
    bulk_apply.apply({"update": {"cards": [{"id": 89, "name": "Ashwake"}]}})
    assert fake.calls


def test_insert_does_not_require_a_name(rpc):
    """`deck_contents` rows have no name column at all, so requiring one would
    make them unwritable."""
    fake = rpc([{"section": "insert", "table": "deck_contents", "index": 0, "id": 9,
                 "name": None, "before": None, "after": {"id": 9}}])
    bulk_apply.apply({"insert": {"deck_contents": [
        {"deck_id": 3, "content_type": "card", "content_id": 447}]}})
    assert fake.calls


def test_a_deck_this_file_inserts_may_be_named(rpc):
    """`add_to_decks` takes `name` for a deck the same file inserts. Whether it
    really does is the database's call -- it alone knows what was inserted."""
    fake = rpc([{"section": "add_to_decks", "table": "add_to_decks", "index": 0, "id": 40,
                 "name": "New Deck", "before": None,
                 "after": {"id": 40, "name": "New Deck", "added": []}}])
    bulk_apply.apply({"add_to_decks": [{"name": "New Deck", "contents": [{"name": "A"}]}]})
    assert fake.calls


def test_the_table_allowlist_is_not_duplicated_here():
    """It lives in the SQL function only.

    Two copies drift, and the database's is the one that actually enforces
    anything -- this module cannot stop a direct PostgREST call. A rejected
    table must come back as a database error, not a local one.
    """
    source = (bulk_apply.__doc__ or "") + (bulk_apply.check.__doc__ or "")
    assert "allowlist" in source.lower()
    assert not hasattr(bulk_apply, "ALLOWED_TABLES")


# ---------------------------------------------------------------------------
# Database errors become readable
# ---------------------------------------------------------------------------

def test_the_plpgsql_message_survives(rpc):
    """What the function raises is the only description of what went wrong.
    Losing it leaves "failed to bulk apply" and nothing else."""
    class APIError(Exception):
        message = "bulk_apply: insert.cards[3] has no such column(s) on `cards`: `elemnt`"

    rpc(raises=APIError())
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(PAYLOAD)
    text = str(excinfo.value)
    assert "insert.cards[3]" in text and "`elemnt`" in text


def test_the_bulk_apply_prefix_is_stripped(rpc):
    """The prefix identifies the function in Postgres logs; in Discord it is
    noise repeated on every error."""
    class APIError(Exception):
        message = "bulk_apply: update.cards[0] (id 9999) matches no row: `cards` has no id 9999"

    rpc(raises=APIError())
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(PAYLOAD)
    assert str(excinfo.value) == "update.cards[0] (id 9999) matches no row: `cards` has no id 9999"


def test_a_dict_style_error_is_also_read(rpc):
    """supabase-py has carried the message as a mapping in `args[0]` as well as
    an attribute, depending on version."""
    rpc(raises=Exception({"message": "bulk_apply: payload contained no records"}))
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(PAYLOAD)
    assert str(excinfo.value) == "payload contained no records"


def test_an_error_with_no_message_still_says_something(rpc):
    rpc(raises=RuntimeError("connection reset"))
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(PAYLOAD)
    assert "connection reset" in str(excinfo.value)


def test_an_empty_response_is_treated_as_a_failure(rpc):
    """The function raises rather than returning empty, so an empty body means
    the call never reached it -- an unapplied migration, or a key without
    EXECUTE. Reporting "0 records applied" would read as success."""
    rpc([])
    with pytest.raises(BulkApplyError) as excinfo:
        bulk_apply.apply(PAYLOAD)
    message = str(excinfo.value)
    assert "migration" in message and "service-role" in message
