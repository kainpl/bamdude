"""An AutoQueue copy carries every choice of its job and none of its history (G02 N11).

The printer queue's ``TestACloneCarriesEveryPrintOption`` for the AutoQueue: a hand-written copy list
rots, so every column is set to a value unlike its default, copied, and compared. A column added
tomorrow fails here until ``copy_fields`` copies it or ``NOT_CARRIED`` says why it does not.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Boolean, DateTime, Integer

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.services import auto_queue_clone


def _distinctive(column):
    if isinstance(column.type, Boolean):
        return not bool(column.default.arg) if column.default is not None else True
    if isinstance(column.type, DateTime):
        return dt.datetime(2026, 12, 14, 12, 0)
    if isinstance(column.type, Integer):
        return 4242
    return "sentinel"


def _source() -> AutoQueueItem:
    src = AutoQueueItem()
    for column in AutoQueueItem.__table__.columns:
        setattr(src, column.key, _distinctive(column))
    return src


def test_every_choice_of_the_job_travels_with_its_copy():
    src = _source()
    copy = auto_queue_clone.copy_fields(src, 7)
    dropped = [
        column.key
        for column in AutoQueueItem.__table__.columns
        if column.key not in auto_queue_clone.NOT_CARRIED and getattr(copy, column.key) != getattr(src, column.key)
    ]
    assert dropped == [], "copy these in auto_queue_clone.copy_fields, or name them in NOT_CARRIED with the reason"


def test_none_of_its_history_does():
    copy = auto_queue_clone.copy_fields(_source(), 7)
    assert (copy.status, copy.position) == ("pending", 7)
    for name in (
        "assigned_to_item_id",
        "assigned_at",
        "cancelled_at",
        "waiting_reason",
        "failed_return_proof",
        "unsent_return_proof",
        "rebalanced_at",
        "rebalanced_from_model",
        # The removal the job's author asked for (N07): the cloner asked for none.
        "cleanup_library_identity",
    ):
        assert getattr(copy, name) is None, name
    assert copy.failed_return_count in (0, None) and copy.unsent_return_count in (0, None)
    assert copy.been_jumped in (False, None)


def test_the_captured_bytes_travel_and_every_named_column_exists():
    src = AutoQueueItem(queue_source_id=77, source_snapshot={"version": 1, "format": "3mf"})
    copy = auto_queue_clone.copy_fields(src, 1)
    assert copy.queue_source_id == 77
    assert copy.source_snapshot == {"version": 1, "format": "3mf"}
    assert copy.source_snapshot is not src.source_snapshot
    assert "queue_source_id" not in auto_queue_clone.NOT_CARRIED
    assert set(auto_queue_clone.NOT_CARRIED) <= {column.key for column in AutoQueueItem.__table__.columns}
