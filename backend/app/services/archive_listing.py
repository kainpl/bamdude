"""Which archive rows are archive entries — the one place that asks.

A calibration print BamDude sends (the Filament Calibration wizard: PA Line, PA
Pattern, the towers, Flow Rate, Auto PA's newer method) is, for a person, what a
calibration started from Bambu Studio is: it is not in the archive and it does not
talk to anybody. Its row still exists — it is the run's identity for the print
machinery (the run binding, start decisions, completion acceptance, the restart
reconciliation and the queue row all address a run by ``archive_id``) — but no
reader that shows or counts the archive to a person sees it, and the run emits
nothing aimed at a person. Its filament is still charged.

Readers ask here, never ``PrintArchive.is_calibration`` themselves (only the
writer that creates the row and ``calibration_service`` read the column):

- :func:`listed_archive_clause` — the SQL predicate for a query;
- :func:`is_listed` — for a row already loaded;
- :func:`run_is_listed` — for a bound run, without the database: the hot
  layer / state handlers run on every MQTT push, so the fact travels on the
  binding (``PrintRunBinding.listed``, derived from the row at every bind);
- :func:`unlisted_column` — the column expression for a join or a projection
  that reports the fact (a spool usage entry, the printer status flag).

Spec: vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4).
Invariant: ``docs/development/invariants/archive.md`` › "A calibration row is the
run's identity, not an archive entry".
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.app.models.archive import PrintArchive

if TYPE_CHECKING:
    from backend.app.services.print_run_binding import PrintRunBinding


def listed_archive_clause():
    """The SQL predicate of an archive entry: a row that is not a calibration print's."""
    return PrintArchive.is_calibration.is_(False)


def unlisted_column():
    """The column that says a row is NOT an archive entry, for a join or a projection."""
    return PrintArchive.is_calibration


def is_listed(archive: PrintArchive | None) -> bool:
    """Whether a loaded row is an archive entry. ``None`` (no row) is not one."""
    return archive is not None and not archive.is_calibration


def run_is_listed(run: PrintRunBinding | None) -> bool | None:
    """Whether a bound run is an archive entry; ``None`` when there is no binding.

    Bindings live in the process only: after a restart a push can arrive before the
    run is bound again. A caller that talks to a person and gets ``None`` asks
    :func:`is_listed` on the active archive row when it has one at hand, and
    otherwise behaves as it always has.
    """
    return None if run is None else run.listed
