"""Reproducer tests for known defects in src/mfgr/api/store.py.

Each test asserts the *correct* (post-fix) behaviour so it fails on the
current buggy code and passes once the fix lands.

Covers:
  REM-OT-0162  Reader connections leak / grow unbounded
  REM-OT-0165  save_draft never updates the part_number column
  REM-OT-0166  list_drafts indexes d['part']['revision'] unguarded
  REM-OT-0164  audit_rows() with empty actions emits invalid SQL
  REM-OT-0167  actors() selects bare auth in GROUP BY (arbitrary row)
"""

import json
import sqlite3
import threading

import pytest

from mfgr.api.store import Store
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    Vec3,
)


# ---------------------------------------------------------------------------
# Helpers – build a minimal but valid Draft for store operations
# ---------------------------------------------------------------------------

def _make_draft(
    draft_id: str = "d-001",
    part_number: str = "PN-001",
    revision: str = "A",
    status: DraftStatus = DraftStatus.drafted,
) -> Draft:
    """Return a minimal Draft that satisfies the Pydantic model."""
    return Draft(
        id=draft_id,
        part=PartInput(part_number=part_number, revision=revision),
        geometry=PartGeometry(
            source_file="test.step",
            bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=10)),
            volume_mm3=1000.0,
            surface_area_mm2=600.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock="bar_rect",
            stock_size_mm=(20.0, 20.0, 20.0),
            removed_volume_mm3=0.0,
            features=[],
        ),
        routing=Routing(
            part_number=part_number,
            revision=revision,
            operations=[
                Operation(
                    seq=10,
                    work_center_id="WC-1",
                    process_id="P-1",
                    description="mill",
                    setup_min=5.0,
                    run_min_per_part=10.0,
                    machine_min_per_part=10.0,
                    confidence=Confidence(score=0.9, ready=True),
                )
            ],
        ),
        inspection=InspectionPlan(
            part_number=part_number,
            revision=revision,
            characteristics=[],
        ),
        drawing=Drawing(
            part_number=part_number,
            revision=revision,
            views=["front"],
            dimensions=[],
            svg_path="",
            pdf_path="",
            dxf_path="",
        ),
        status=status,
    )


@pytest.fixture()
def store():
    """In-memory Store, closed after the test."""
    s = Store(":memory:")
    yield s
    s.close()


# ===================================================================
# REM-OT-0162: Reader connections are never closed; _readers grows
# ===================================================================

class TestReaderConnectionLifecycle:
    """Reader connections must be bounded and cleaned up on close()."""

    def test_readers_list_pruned_on_close(self, store):
        """After close(), the _readers list must be empty."""
        # Force a reader connection to be created
        store.get_draft.__func__  # just touch; we need a real read
        # Insert a draft so we can read it
        d = _make_draft()
        store.insert_draft(d)
        store.get_draft(d.id)  # triggers _reader() on a non-lock thread

        # Simulate a reader being created on the current thread
        conn = store._reader()
        assert conn is not None

        store.close()
        # After close the internal reader list must be empty
        assert len(store._readers) == 0, (
            "_readers must be pruned on close() so connections are not leaked"
        )

    def test_repeat_close_is_noop(self, store):
        """Calling close() more than once must not raise."""
        store.close()
        # Second close should be a harmless no-op
        store.close()  # should not raise

    def test_reader_count_bounded(self, store):
        """Spawning many threads that each read should not grow _readers
        without bound (the fix should evict or reuse idle readers)."""
        d = _make_draft()
        store.insert_draft(d)

        initial_count = len(store._readers)

        def _read():
            store.get_draft(d.id)

        threads = [threading.Thread(target=_read) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # After 20 reader threads, the list should not have grown by 20
        # (a proper fix uses LRU eviction or thread-local cleanup)
        growth = len(store._readers) - initial_count
        assert growth < 20, (
            f"_readers grew by {growth} after 20 reader threads; "
            "idle readers must be evicted or bounded"
        )


# ===================================================================
# REM-OT-0165: save_draft never updates the part_number column
# ===================================================================

class TestSaveDraftPartNumberSync:
    """save_draft must keep the indexed part_number column in sync."""

    def test_save_draft_updates_part_number_column(self, store):
        """If a draft's part_number changes before save_draft, the
        indexed column must reflect the new value."""
        d = _make_draft(part_number="OLD-PN")
        store.insert_draft(d)

        # Mutate the part number in the draft object
        d.part.part_number = "NEW-PN"
        store.save_draft(d)

        # The indexed column should now say NEW-PN
        row = store._db.execute(
            "SELECT part_number FROM drafts WHERE id=?", (d.id,)
        ).fetchone()
        assert row["part_number"] == "NEW-PN", (
            "save_draft must update the part_number column to match "
            "the draft's current part_number"
        )

    def test_released_part_numbers_reflects_updated_part_number(self, store):
        """released_part_numbers must find a draft whose part_number was
        changed via save_draft (the indexed column must be current)."""
        d = _make_draft(part_number="BEFORE-CHANGE", status=DraftStatus.released)
        store.insert_draft(d)

        # Change the part number and save
        d.part.part_number = "AFTER-CHANGE"
        store.save_draft(d, allow_frozen=True)

        result = store.released_part_numbers(["AFTER-CHANGE"])
        assert "AFTER-CHANGE" in result, (
            "released_part_numbers must see the updated part_number "
            "after save_draft"
        )


# ===================================================================
# REM-OT-0166: list_drafts indexes d['part']['revision'] unguarded
# ===================================================================

class TestListDraftsDefensive:
    """list_drafts must not crash on rows with missing or malformed
    part data."""

    def test_list_drafts_handles_missing_revision(self, store):
        """A draft row whose JSON payload lacks part.revision must not
        cause a KeyError."""
        d = _make_draft()
        store.insert_draft(d)

        # Corrupt the stored JSON to remove 'revision' from part
        raw = store._db.execute(
            "SELECT data FROM drafts WHERE id=?", (d.id,)
        ).fetchone()["data"]
        payload = json.loads(raw)
        del payload["part"]["revision"]
        corrupted = json.dumps(payload)
        store._db.execute(
            "UPDATE drafts SET data=? WHERE id=?", (corrupted, d.id)
        )

        # list_drafts should not raise; it should handle the missing key
        try:
            results = store.list_drafts()
        except KeyError as exc:
            pytest.fail(
                f"list_drafts raised KeyError on missing part.revision: {exc}"
            )
        # Verify the row is still present (with a fallback value)
        assert len(results) >= 1

    def test_list_drafts_handles_missing_part_key(self, store):
        """A draft row whose JSON payload lacks the 'part' key entirely
        must not cause a KeyError."""
        d = _make_draft()
        store.insert_draft(d)

        raw = store._db.execute(
            "SELECT data FROM drafts WHERE id=?", (d.id,)
        ).fetchone()["data"]
        payload = json.loads(raw)
        del payload["part"]
        corrupted = json.dumps(payload)
        store._db.execute(
            "UPDATE drafts SET data=? WHERE id=?", (corrupted, d.id)
        )

        try:
            results = store.list_drafts()
        except KeyError as exc:
            pytest.fail(
                f"list_drafts raised KeyError on missing 'part' key: {exc}"
            )
        assert len(results) >= 1


# ===================================================================
# REM-OT-0164: audit_rows() with empty actions emits invalid SQL
# ===================================================================

class TestAuditRowsEmptyActions:
    """audit_rows must handle an empty actions tuple gracefully."""

    def test_audit_rows_empty_actions_returns_empty(self, store):
        """Passing an empty tuple must return [] without raising."""
        try:
            result = store.audit_rows(())
        except sqlite3.OperationalError as exc:
            pytest.fail(
                f"audit_rows(()) raised OperationalError: {exc}"
            )
        except Exception as exc:
            pytest.fail(
                f"audit_rows(()) raised unexpected exception: {exc}"
            )
        assert result == [], "audit_rows(()) should return an empty list"

    def test_audit_rows_empty_actions_with_data(self, store):
        """Even with audit data present, empty actions must return []."""
        d = _make_draft()
        store.insert_draft(d)
        store.audit(d.id, "tester", "test_action")

        try:
            result = store.audit_rows(())
        except sqlite3.OperationalError as exc:
            pytest.fail(
                f"audit_rows(()) raised OperationalError with data present: {exc}"
            )
        assert result == []


# ===================================================================
# REM-OT-0167: actors() selects bare auth in GROUP BY
# ===================================================================

class TestActorsAuthConsistency:
    """actors() must return the auth stamp from the row with MAX(at),
    not an arbitrary row."""

    def test_actors_returns_latest_auth_stamp(self, store):
        """When an actor has multiple audit entries with different auth
        stamps, actors() must return the auth from the most recent entry."""
        d = _make_draft()
        store.insert_draft(d)

        # First action with auth stamp A (older)
        store.audit(
            d.id, "alice", "approve",
            auth={"method": "sso", "ts": "2024-01-01T00:00:00Z"},
            at="2024-01-01T00:00:00.000Z",
        )
        # Second action with auth stamp B (newer)
        store.audit(
            d.id, "alice", "release",
            auth={"method": "mfa", "ts": "2024-06-15T12:00:00Z"},
            at="2024-06-15T12:00:00.000Z",
        )

        result = store.actors()
        alice_entry = next(
            (a for a in result if a["user"] == "alice"), None
        )
        assert alice_entry is not None, "alice should appear in actors()"
        assert alice_entry["auth"] is not None, "alice should have an auth stamp"
        assert alice_entry["auth"]["method"] == "mfa", (
            f"actors() must return the auth from the row with MAX(at); "
            f"got {alice_entry['auth']} instead of method='mfa'"
        )

    def test_actors_auth_matches_max_at_row(self, store):
        """The auth stamp returned must correspond to the row with the
        latest timestamp for that actor."""
        d = _make_draft()
        store.insert_draft(d)

        # Three actions, auth stamps in non-chronological order
        store.audit(
            d.id, "bob", "edit",
            auth={"method": "password", "seq": 1},
            at="2024-03-01T00:00:00.000Z",
        )
        store.audit(
            d.id, "bob", "approve",
            auth={"method": "sso", "seq": 3},
            at="2024-05-01T00:00:00.000Z",
        )
        store.audit(
            d.id, "bob", "release",
            auth={"method": "mfa", "seq": 2},
            at="2024-04-01T00:00:00.000Z",
        )

        result = store.actors()
        bob_entry = next(
            (a for a in result if a["user"] == "bob"), None
        )
        assert bob_entry is not None
        # The latest 'at' is 2024-05-01 which has method='sso', seq=3
        assert bob_entry["auth"]["seq"] == 3, (
            f"actors() must return auth from the MAX(at) row; "
            f"got seq={bob_entry['auth'].get('seq')} instead of 3"
        )
