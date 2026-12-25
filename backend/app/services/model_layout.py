"""Geometry-only preflight for an already-placed STL or 3MF.

This deliberately validates conservative root-build-item AABBs, not exact
triangle intersections. Components within one build item contribute to that
item's single AABB; they are not compared with one another. The caller resolves
the selected printer's bed and decides whether automatic arrangement makes this
check unnecessary.
"""

from __future__ import annotations

import json
import math
import zipfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from io import BytesIO

import lxml.etree as etree
import numpy as np

from backend.app.services.model_orientation import _ThreeMFRotator, rewritten
from backend.app.services.object_placement import ModelLayoutError, ObjectOffBedError, ObjectRotationError
from backend.app.services.printer_bed import BED_KEYS, HEAD_KEYS, BedShape, Bounds, project_settings
from backend.app.utils.threemf_tools import repair_model_settings_xml

_EPSILON_MM = 1e-6
_PROJECT_SETTINGS_PATH = "Metadata/project_settings.config"
_MODEL_SETTINGS_PATH = "Metadata/model_settings.config"
_MAX_LAYOUT_INSTANCES = 2000
_MAX_NEIGHBOUR_VERTICES = 5_000_000
_PLATE_STRIDE_FACTOR = 1.2  # Bambu PartPlateList::LOGICAL_PART_PLATE_GAP = 1/5


class _NothingOnPlateError(ModelLayoutError):
    """The plate to slice is empty, or the file has no such plate."""


class _NeighbourVertexBudget:
    """CPU-work bound for one traversal of the unchanged neighbours."""

    def __init__(self) -> None:
        self.remaining = _MAX_NEIGHBOUR_VERTICES

    def charge(self, count: int) -> None:
        self.remaining -= count
        if self.remaining < 0:
            raise ObjectRotationError(
                f"Unchanged neighbour geometry exceeds the {_MAX_NEIGHBOUR_VERTICES:,}-vertex traversal budget "
                "for this layout validation. Split the model or turn on auto-arrange."
            )


@dataclass(frozen=True)
class _InstanceBounds:
    plate_id: int
    instance_index: int
    low: np.ndarray
    high: np.ndarray


def _local_name(element: etree._Element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def _plate_assignments(archive: zipfile.ZipFile, rotator: _ThreeMFRotator) -> dict[int, set[int]]:
    """Return strict plate-to-raw-build-item assignments.

    Bambu's ``instance_id`` is the zero-based occurrence of an object ID, not
    the build list's global index. Every reference must resolve: retaining the
    thumbnail parser's best-effort fallbacks could compare objects from
    different plates or miss a collision on the selected plate.
    """
    if _MODEL_SETTINGS_PATH not in rotator.names:
        # A mesh-only 3MF has no independent Bambu plate definitions.
        return {1: set(range(len(rotator.build)))}

    occurrence: dict[str, int] = {}
    by_pair: dict[tuple[str, int], int] = {}
    for index, (_reference, object_id, _transform) in enumerate(rotator.build):
        instance_id = occurrence.get(object_id, 0)
        occurrence[object_id] = instance_id + 1
        by_pair[(object_id, instance_id)] = index

    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    # #3898: repaired as the slice path repairs it (unescaped slicer output).
    raw = repair_model_settings_xml(archive.read(_MODEL_SETTINGS_PATH))
    root = etree.fromstring(raw, parser=parser)
    assignments: dict[int, set[int]] = {}
    plate_elements = [element for element in root.iter() if _local_name(element) == "plate"]
    if not plate_elements:
        raise ModelLayoutError("The 3MF model settings contain no plate assignments; the plate mapping is ambiguous")

    for plate in plate_elements:
        metadata = [child for child in plate if _local_name(child) == "metadata"]
        plate_ids: list[int] = []
        for element in metadata:
            if element.get("key") not in ("plater_id", "plate_id"):
                continue
            try:
                plate_id = int(element.get("value", ""))
            except (TypeError, ValueError) as exc:
                raise ModelLayoutError(
                    "A 3MF plate has an invalid plate number; the plate mapping is ambiguous"
                ) from exc
            if plate_id <= 0:
                raise ModelLayoutError("A 3MF plate has an invalid plate number; the plate mapping is ambiguous")
            plate_ids.append(plate_id)
        if not plate_ids or any(value != plate_ids[0] for value in plate_ids):
            raise ModelLayoutError("A 3MF plate has no unambiguous plate number; the plate mapping is ambiguous")
        plate_id = plate_ids[0]
        if plate_id in assignments:
            raise ModelLayoutError(f"Plate {plate_id} is defined more than once; the plate mapping is ambiguous")

        indexes: set[int] = set()
        for instance in (child for child in plate if _local_name(child) == "model_instance"):
            values = {
                child.get("key"): child.get("value")
                for child in instance
                if _local_name(child) == "metadata" and child.get("key") is not None
            }
            object_id = values.get("object_id")
            raw_instance_id = values.get("instance_id")
            try:
                instance_id = int(raw_instance_id) if raw_instance_id is not None else None
            except (TypeError, ValueError):
                instance_id = None
            if not object_id or instance_id is None or instance_id < 0:
                raise ModelLayoutError(
                    f"Plate {plate_id}: a model instance has no valid object_id/instance_id pair; "
                    "the plate mapping is ambiguous"
                )
            index = by_pair.get((object_id, instance_id))
            if index is None:
                raise ModelLayoutError(
                    f"Plate {plate_id}: model instance (object_id={object_id!r}, instance_id={instance_id}) "
                    "does not match any 3MF build item; the plate mapping is ambiguous"
                )
            indexes.add(index)
        assignments[plate_id] = indexes
    return assignments


def _selected_plates(assignments: dict[int, set[int]], plate: int | None) -> list[tuple[int, set[int]]]:
    if plate == 0:
        return [(plate_id, assignments[plate_id]) for plate_id in sorted(assignments)]
    plate_id = 1 if plate is None else plate
    if plate_id not in assignments:
        raise _NothingOnPlateError(f"Plate {plate_id} does not exist in the 3MF plate assignments")
    return [(plate_id, assignments[plate_id])]


def _checked_instance(plate_id: int, instance_index: int, low: np.ndarray, high: np.ndarray) -> _InstanceBounds:
    """Check shape, finiteness and non-zero extents on the millimetre bounds."""
    low = np.asarray(low, dtype=float)
    high = np.asarray(high, dtype=float)
    label = f"Plate {plate_id}: object #{instance_index + 1}"
    if low.shape != (3,) or high.shape != (3,):
        raise ModelLayoutError(f"{label} has invalid geometry bounds")
    if not np.isfinite(low).all() or not np.isfinite(high).all():
        raise ModelLayoutError(f"{label} has non-finite geometry coordinates")
    if np.any(high <= low):
        raise ModelLayoutError(f"{label} has degenerate (zero-size) geometry bounds")
    return _InstanceBounds(plate_id, instance_index, low, high)


def _plate_origin(
    plate_id: int,
    plate_count: int,
    bed_bounds: tuple[float, float, float, float],
) -> np.ndarray:
    """Return Bambu's world-space origin for a one-based ``plater_id``.

    PartPlateList lays plates out row-major with ``ceil(sqrt(count))`` columns.
    The second row advances in negative Y; source (not target) bed dimensions
    define the stride during a printer conversion.
    """
    columns = math.ceil(math.sqrt(plate_count))
    index = plate_id - 1
    min_x, min_y, max_x, max_y = bed_bounds
    return np.array(
        [
            (index % columns) * _PLATE_STRIDE_FACTOR * (max_x - min_x),
            -(index // columns) * _PLATE_STRIDE_FACTOR * (max_y - min_y),
            0.0,
        ]
    )


@dataclass(frozen=True)
class BedChange:
    """A project made for one printer's bed, cut for another's: where its plates go.

    The slicers' own rule (``translate_models``), which differs in one point, ``by_reach``: a plate goes to the
    middle of a bed that is smaller, lower or has another area to keep clear, and with the middle of the old
    bed onto a larger one. OrcaSlicer moves the plates so by itself. Bambu Studio does it only for a process
    that is not made for the new printer; for the usual slice ``lay_out_for_bed`` moves them.

    ``towers``: the prime tower of the plates that print one, on its plate; it moves with the objects.
    ``by_reach``: Bambu Studio's middle of a bed is that of the area every nozzle reaches, OrcaSlicer's
    that of the whole bed.
    """

    source: BedShape
    target: BedShape
    towers: Mapping[int, Bounds] = field(default_factory=dict)
    by_reach: bool = False

    @property
    def resizes(self) -> bool:
        return any(abs(old - new) > _EPSILON_MM for old, new in zip(self.source.size, self.target.size, strict=True))

    @property
    def centres(self) -> bool:
        """Whether each plate goes to the middle of the bed by what stands on it."""
        old, new = self.source, self.target
        if old.height is not None and new.height is not None and old.height > new.height + _EPSILON_MM:
            return True
        if any(a > b + _EPSILON_MM for a, b in zip(old.size, new.size, strict=True)):
            return True
        return not self.resizes and bool(new.exclude_area) and new.exclude_area != old.exclude_area

    @property
    def keeps_every_object(self) -> bool:
        """Whether what stood on the old bed is on the new one wherever it stood: nothing has to be measured."""
        if self.centres:
            return False
        move = self._between_middles()
        old, new = self.source.bounds, self.target.bounds
        return all(
            old[axis] + move[axis] >= new[axis] - _EPSILON_MM
            and old[axis + 2] + move[axis] <= new[axis + 2] + _EPSILON_MM
            for axis in (0, 1)
        )

    def _between_middles(self) -> np.ndarray:
        def middle(bed: BedShape, axis: int) -> float:
            if self.by_reach and bed.shared_centre is not None:
                return bed.bounds[axis] + bed.shared_centre[axis]
            return (bed.bounds[axis] + bed.bounds[axis + 2]) / 2

        if not self.resizes:
            return np.zeros(3)
        return np.array([middle(self.target, axis) - middle(self.source, axis) for axis in (0, 1)] + [0.0])

    def offset(self, plate_id: int, low: np.ndarray, high: np.ndarray) -> np.ndarray:
        """The move of a plate whose objects take ``low`` … ``high`` on the old bed."""
        if not self.centres:
            return self._between_middles()
        new = self.target
        move = np.zeros(3)
        for axis in (0, 1):
            width = new.size[axis]
            centre = width / 2
            start, end = float(low[axis]), float(high[axis])
            if tower := self.towers.get(plate_id):
                start, end = min(start, tower[axis]), max(end, tower[axis + 2])
            clear = new.exclude_size[axis]
            if new.shared_centre is not None:
                centre = new.shared_centre[axis]
            elif clear > 0 and end - start <= width - clear:
                centre = (width + clear) / 2
            move[axis] = new.bounds[axis] + centre - (start + end) / 2
        return move


def _by_plate(instances: list[_InstanceBounds]) -> dict[int, list[_InstanceBounds]]:
    plates: dict[int, list[_InstanceBounds]] = {}
    for instance in instances:
        plates.setdefault(instance.plate_id, []).append(instance)
    return plates


def _plate_moves(instances: list[_InstanceBounds], change: BedChange) -> dict[int, np.ndarray]:
    return {
        plate_id: change.offset(
            plate_id,
            np.min(np.stack([instance.low for instance in on_plate]), axis=0),
            np.max(np.stack([instance.high for instance in on_plate]), axis=0),
        )
        for plate_id, on_plate in _by_plate(instances).items()
    }


def _target_normalized_instances(instances: list[_InstanceBounds], change: BedChange) -> list[_InstanceBounds]:
    """The instances where they stand on the new bed."""
    moves = _plate_moves(instances, change)
    return [
        _InstanceBounds(
            instance.plate_id,
            instance.instance_index,
            instance.low + moves[instance.plate_id],
            instance.high + moves[instance.plate_id],
        )
        for instance in instances
    ]


def lay_out_for_bed(model_bytes: bytes, change: BedChange, *, plate: int | None, printer: dict | None) -> bytes:
    """The project laid out for the new bed. ``printer``: the new printer's resolved profile, or None where the
    slicer moves the plates itself and they are only checked.

    An object that would stand wholly beside the bed refuses the slice: both slicers leave it out of the
    G-code without a word, and still list it among the plate's objects.

    The copy says the new bed in its settings, nothing of the head (``HEAD_KEYS``), and has the grid of plates
    that goes with the bed. The slicer reads both by what the file names: with the old bed it would leave what stands past the old edge out of the
    file's list of objects, and a large bed over a small one's grid would reach the next plate's objects.

    A plate that is not sliced is set aside, outside the grid, without a look at its meshes: the slicers leave
    it out of the result, and it can neither refuse the slice nor cost its time.

    A plate that is empty or not in the file is the slicer's to refuse: the model is left as it is.

    Raises ``ObjectOffBedError``; ``ModelLayoutError`` when the geometry cannot be read.
    """
    if printer is None and change.keeps_every_object:
        return model_bytes
    instances: list[_InstanceBounds] = []
    if not change.keeps_every_object:
        try:
            instances = _three_mf_instances(
                model_bytes, plate, source_bed_bounds=change.source.bounds, whole_plates=True
            )
        except _NothingOnPlateError:
            return model_bytes
    min_x, min_y, max_x, max_y = change.target.bounds
    for instance in _target_normalized_instances(instances, change):
        if (
            instance.high[0] <= min_x
            or instance.high[1] <= min_y
            or instance.low[0] >= max_x
            or instance.low[1] >= max_y
        ):
            raise ObjectOffBedError(
                f"Plate {instance.plate_id}: object #{instance.instance_index + 1} has no room on the bed of the "
                "selected printer and would not be printed. Turn on auto-arrange or choose a larger printer."
            )
    if printer is None:
        return model_bytes
    try:
        with zipfile.ZipFile(BytesIO(model_bytes)) as archive:
            rotator = _ThreeMFRotator(archive, sliced=True)
            assignments = _plate_assignments(archive, rotator)
            moves = {plate_id: change.offset(plate_id, np.zeros(3), np.zeros(3)) for plate_id in assignments}
            if change.centres:
                moves = {plate_id: np.zeros(3) for plate_id in assignments} | _plate_moves(instances, change)
            sliced = {plate_id for plate_id, _indexes in _selected_plates(assignments, plate)}
            shifts = _grid_shifts(rotator, assignments, sliced, change, moves)
            settings = json.loads(archive.read(_PROJECT_SETTINGS_PATH))
            _move_towers(settings, change, moves)
            bed = {key: printer[key] for key in BED_KEYS if key in printer}
            return rotator.shift(shifts, {_PROJECT_SETTINGS_PATH: _settings_for(settings, bed, BED_KEYS + HEAD_KEYS)})
    except _NothingOnPlateError:
        return model_bytes
    except ModelLayoutError:
        raise
    except Exception as exc:
        raise ModelLayoutError(f"Could not move the plates of this project: {exc}") from exc


def level_the_head(model_bytes: bytes, *, as_designed: bool) -> bytes:
    """The project with its printer's head (``HEAD_KEYS``) equal to the slice's in the slicer's eyes.

    For a bed that stays. A plate printed object by object is laid out anew by the slicer when the two differ,
    and the place a person picked would be lost. With a printer preset the file has nothing to say of the head.
    A slice as designed has no other word on it: each number becomes the one a float holds exactly, as the
    slicer compares the file's float with the double it slices with.
    """
    settings = project_settings(model_bytes)
    if not settings:
        return model_bytes
    with zipfile.ZipFile(BytesIO(model_bytes)) as archive:
        said = {key: settings[key] for key in HEAD_KEYS if as_designed and key in settings}
        for key, value in said.items():
            try:
                said[key] = str(float(np.float32(value)))
            except (TypeError, ValueError):
                continue  # the slicer's to read, or to refuse
        return rewritten(archive, {_PROJECT_SETTINGS_PATH: _settings_for(settings, said, HEAD_KEYS)})


def _settings_for(settings: dict, printer: dict, keys: Collection[str]) -> bytes:
    """The project's settings with the printer's word on ``keys``; what it does not say goes."""
    for key in keys:
        if key in printer:
            settings[key] = printer[key]
        else:
            settings.pop(key, None)
    return json.dumps(settings, ensure_ascii=False).encode()


def _grid_shifts(
    rotator: _ThreeMFRotator,
    assignments: dict[int, set[int]],
    sliced: Collection[int],
    change: BedChange,
    moves: dict[int, np.ndarray],
) -> dict[int, tuple[float, float]]:
    """How far each build item goes: with its plate, onto the new bed's grid of plates.

    What stands beside the plates, or on one that is not ``sliced``, goes out of the grid: the new beds are
    elsewhere, and one of them could come to lie under it.
    """
    count = len(assignments)
    aside = (-10 * (math.ceil(math.sqrt(count)) + 1) * max(*change.source.size, *change.target.size), 0.0)
    by_plate: dict[int, tuple[float, float]] = {}
    shifts: dict[int, tuple[float, float]] = {}
    for plate_id in sliced:
        move = (
            moves[plate_id]
            + _plate_origin(plate_id, count, change.target.bounds)
            - _plate_origin(plate_id, count, change.source.bounds)
        )
        by_plate[plate_id] = (float(move[0]), float(move[1]))
        for index in assignments[plate_id]:
            if index in shifts:
                raise ModelLayoutError("An object of this project stands on more than one plate")
            shifts[index] = by_plate[plate_id]
    listed = set().union(*assignments.values())
    budget = _NeighbourVertexBudget()
    for index in set(range(len(rotator.build))) - shifts.keys():
        on = None
        if index not in listed:
            # Listed on no plate: the slicer goes by where it stands.
            bounds = _item_bounds(rotator, index, budget, bounds_only=True)
            on = _standing_on(bounds, assignments, change.source.bounds)
        shifts[index] = by_plate.get(on, aside)
    return shifts


def _standing_on(bounds: tuple[np.ndarray, np.ndarray] | None, plates: Collection[int], bed: Bounds) -> int | None:
    if bounds is None:
        return None
    for plate_id in plates:
        low, high = (corner - _plate_origin(plate_id, len(plates), bed) for corner in bounds)
        if low[0] < bed[2] and low[1] < bed[3] and high[0] > bed[0] and high[1] > bed[1]:
            return plate_id
    return None


def _move_towers(settings: dict, change: BedChange, moves: dict[int, np.ndarray]) -> None:
    """The prime towers move with their plates, and stay on the bed."""
    for axis, key in enumerate(("wipe_tower_x", "wipe_tower_y")):
        places = settings.get(key)
        if not isinstance(places, list) or not places:
            continue
        # A plate past the list has the first one's place.
        places += places[:1] * (max(moves) - len(places))
        for plate_id, offset in moves.items():
            tower = change.towers.get(plate_id)
            room = change.target.size[axis] - (tower[axis + 2] - tower[axis] if tower else 0)
            places[plate_id - 1] = f"{min(max(float(places[plate_id - 1]) + offset[axis], 0.0), max(room, 0.0)):.3f}"


def _edited_three_mf_instances(placed_bytes: bytes, source_bytes: bytes) -> set[int]:
    """Return root build items changed from the unedited source.

    The source and placed copies have the same build ordering: the editing
    service replaces only direct ``<build><item>`` transforms. Comparing those
    transforms avoids counting an untouched, deliberately packed object as an
    edit. New indices are supplied explicitly by the slicing path; this
    comparison keeps direct validation callers on the same selective policy.
    """
    try:
        with (
            zipfile.ZipFile(BytesIO(source_bytes)) as source_archive,
            zipfile.ZipFile(BytesIO(placed_bytes)) as placed_archive,
        ):
            source = _ThreeMFRotator(source_archive)
            placed = _ThreeMFRotator(placed_archive)
            if len(source.build) != len(placed.build):
                raise ModelLayoutError("The edited 3MF build items cannot be matched to the unedited source")
            changed: set[int] = set()
            for index, (before, after) in enumerate(zip(source.build, placed.build, strict=True)):
                if before[:2] != after[:2]:
                    raise ModelLayoutError("The edited 3MF build items cannot be matched to the unedited source")
                if not np.array_equal(before[2], after[2]):
                    changed.add(index)
            return changed
    except ModelLayoutError:
        raise
    except Exception as exc:
        raise ModelLayoutError(f"Could not compare 3MF build items for layout validation: {exc}") from exc


def _item_bounds(
    rotator: _ThreeMFRotator, index: int, budget: _NeighbourVertexBudget, *, bounds_only: bool
) -> tuple[np.ndarray, np.ndarray] | None:
    """A build item's printed bounds in the project's space, in millimetres; None when it prints nothing."""
    reference, object_id, transform = rotator.build[index]
    placements: list[tuple[np.ndarray, np.ndarray]] = []
    low = np.full(3, np.inf)
    high = np.full(3, -np.inf)
    # Applies the complete build/component transforms with model_orientation._apply_transform.
    rotator._collect_placements(
        rotator._child_path(rotator.main_path, reference),
        object_id,
        rotator._reference_transform(rotator.main_path, reference, transform),
        frozenset(),
        placements,
        low,
        high,
        part_types=rotator.part_types.get(object_id),
        count_expanded_vertices=not bounds_only,
        bounds_only=bounds_only,
        bounds_vertex_budget=budget.charge,
    )
    if not placements:
        return None
    return low / rotator.document_units_per_mm, high / rotator.document_units_per_mm


def _three_mf_instances(
    model_bytes: bytes,
    plate: int | None,
    *,
    source_bed_bounds: tuple[float, float, float, float] | None = None,
    change: BedChange | None = None,
    edited_instance_indices: set[int] | None = None,
    whole_plates: bool = False,
    neighbour_vertex_budget: _NeighbourVertexBudget | None = None,
) -> list[_InstanceBounds]:
    """The objects of the plates, on their own plate; ``whole_plates``: every object, only its bounds."""
    budget = neighbour_vertex_budget or _NeighbourVertexBudget()
    try:
        with zipfile.ZipFile(BytesIO(model_bytes)) as archive:
            rotator = _ThreeMFRotator(archive, sliced=whole_plates)
            assignments = _plate_assignments(archive, rotator)
            selected = _selected_plates(assignments, plate)
            if plate != 0:
                for plate_id, indexes in selected:
                    if not indexes:
                        raise _NothingOnPlateError(f"Plate {plate_id} contains no object instances to validate")
            if edited_instance_indices is not None:
                unknown = edited_instance_indices.difference(range(len(rotator.build)))
                if unknown:
                    raise ModelLayoutError(
                        f"Edited build item {min(unknown)} does not exist; the 3MF has {len(rotator.build)} build items"
                    )
                # Keep every object on a touched plate for neighbour checks and
                # for the slicer's whole-plate normalization. Unchanged plates
                # need neither geometry expansion nor collision validation.
                selected = [
                    (plate_id, indexes)
                    for plate_id, indexes in selected
                    if not indexes.isdisjoint(edited_instance_indices)
                ]
            if (
                source_bed_bounds is None
                and edited_instance_indices is not None
                and any(plate_id > 1 for plate_id, _indexes in selected)
            ):
                raise ModelLayoutError(
                    "This project has several plates and does not say what bed it was laid out on, so the "
                    "placement cannot be checked. Turn on auto-arrange."
                )
            # What the project does not print is no neighbour, and no object to lose.
            hidden = rotator.not_printed()
            checked_indexes = {index for _plate_id, indexes in selected for index in indexes}
            if len(checked_indexes) > _MAX_LAYOUT_INSTANCES:
                raise ModelLayoutError(
                    "Manual placement validation supports at most "
                    f"{_MAX_LAYOUT_INSTANCES:,} instances across the selected plates. "
                    "Split the model or turn on auto-arrange."
                )
            instances: list[_InstanceBounds] = []
            # A raw build item can be named by more than one plate. Compute its
            # world bounds once, while retaining its independent identity on
            # each plate for collision checks and diagnostics.
            cache: dict[int, tuple[np.ndarray, np.ndarray]] = {}
            for plate_id, indexes in selected:
                if not indexes:
                    # ``--slice 0`` accepts an empty configured plate. A direct
                    # request for one still has no geometry to validate.
                    if plate == 0:
                        continue
                    raise _NothingOnPlateError(f"Plate {plate_id} contains no object instances to validate")
                for index in sorted(indexes - hidden):
                    if index not in cache:
                        bounds_only = whole_plates or (
                            edited_instance_indices is not None and index not in edited_instance_indices
                        )
                        bounds = _item_bounds(rotator, index, budget, bounds_only=bounds_only)
                        if bounds is None and whole_plates:
                            continue  # made of modifiers only: nothing the slicer could lose
                        if bounds is None:
                            raise ModelLayoutError(f"Plate {plate_id}: object #{index + 1} contains no vertices")
                        cache[index] = bounds
                    low_mm, high_mm = cache[index]
                    instances.append(_checked_instance(plate_id, index, low_mm, high_mm))

        if source_bed_bounds is None:
            if change is not None:
                raise ModelLayoutError("A source bed is required when target-local normalization is requested")
            return instances
        source_bed = _validate_bed_bounds(source_bed_bounds)
        localized = [
            _checked_instance(
                instance.plate_id,
                instance.instance_index,
                instance.low - _plate_origin(instance.plate_id, len(assignments), source_bed),
                instance.high - _plate_origin(instance.plate_id, len(assignments), source_bed),
            )
            for instance in instances
        ]
        return localized if change is None else _target_normalized_instances(localized, change)
    except ModelLayoutError:
        raise
    except ObjectRotationError as exc:
        raise ModelLayoutError(f"Manual placement validation could not safely traverse this geometry: {exc}") from exc
    except Exception as exc:
        raise ModelLayoutError(f"Could not read 3MF geometry for layout validation: {exc}") from exc


def _stl_vertices(model_bytes: bytes, role: str) -> np.ndarray:
    return read_stl(model_bytes, role)[0]


def read_stl(model_bytes: bytes, role: str) -> tuple[np.ndarray, np.ndarray]:
    import trimesh

    try:
        mesh = trimesh.load(BytesIO(model_bytes), file_type="stl", force="mesh", process=False)
    except Exception as exc:
        raise ModelLayoutError(f"Could not read {role} STL geometry: {exc}") from exc
    if not isinstance(mesh, trimesh.Trimesh):
        raise ModelLayoutError(f"The {role} STL contains no triangle mesh")
    vertices = np.asarray(mesh.vertices, dtype=float)
    faces = np.asarray(mesh.faces)
    if vertices.ndim != 2 or vertices.shape[1:] != (3,) or len(vertices) == 0 or len(faces) == 0:
        raise ModelLayoutError(f"The {role} STL contains no printable geometry")
    if not np.isfinite(vertices).all():
        raise ModelLayoutError(f"The {role} STL contains non-finite geometry coordinates")
    return vertices, faces


def _stl_instance(
    placed_bytes: bytes,
    source_bytes: bytes,
    bed_bounds: tuple[float, float, float, float],
    *,
    import_normalized: bool = False,
) -> _InstanceBounds:
    """Match the actual STL import mode used by the signal-handling dispatch.

    With ``--arrange 0`` manual movement, the source-copy import normalization
    already applies source-centre -> bed-centre, leaving the user's delta to
    the edited geometry. Ordinary CLI imports instead centre the *edited* bounds,
    which is what a rotation-only call does; relative centres can otherwise
    move unexpectedly if the source is asymmetric and non-right-angle rotated.
    """
    source_vertices = _stl_vertices(source_bytes, "source")
    placed_vertices = _stl_vertices(placed_bytes, "placed")
    source_low = source_vertices.min(axis=0)
    source_high = source_vertices.max(axis=0)
    placed_low = placed_vertices.min(axis=0)
    placed_high = placed_vertices.max(axis=0)
    source_centre = (source_low + source_high) / 2
    if not np.isfinite(source_centre).all():
        raise ModelLayoutError("The source STL has non-finite geometry coordinates")

    if not import_normalized:
        placed_centre = (placed_low + placed_high) / 2
        if not np.isfinite(placed_centre).all():
            raise ModelLayoutError("The placed STL has non-finite geometry coordinates")
        source_centre = placed_centre
    min_x, min_y, max_x, max_y = bed_bounds
    offset = np.array([(min_x + max_x) / 2 - source_centre[0], (min_y + max_y) / 2 - source_centre[1], 0.0])
    return _checked_instance(1, 0, placed_low + offset, placed_high + offset)


def stl_bed_import_offset(
    source_bytes: bytes, bed_bounds: tuple[float, float, float, float]
) -> tuple[float, float, float]:
    """Original XY bounds centre -> selected bed centre, in printer millimetres.

    A plaintext/binary STL has no build-item placement. With ``--arrange 0``
    both slicers retain raw coordinates, so put an in-memory import copy on
    the bed before applying it. Validate against that same import copy rather
    than adding this normalization a second time to the edited mesh.
    """
    source = _stl_vertices(source_bytes, "source")
    centre = (source.min(axis=0) + source.max(axis=0)) / 2
    min_x, min_y, max_x, max_y = _validate_bed_bounds(bed_bounds)
    return (
        float((min_x + max_x) / 2 - centre[0]),
        float((min_y + max_y) / 2 - centre[1]),
        0.0,
    )


def _format_xy_bounds(bounds: tuple[float, float, float, float]) -> str:
    min_x, min_y, max_x, max_y = bounds
    return f"X={min_x:.3f}..{max_x:.3f} mm, Y={min_y:.3f}..{max_y:.3f} mm"


def _validate_bed_bounds(bed_bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    try:
        values = tuple(float(value) for value in bed_bounds)
    except (TypeError, ValueError) as exc:
        raise ModelLayoutError("The selected-printer bed bounds are invalid") from exc
    if len(values) != 4:
        raise ModelLayoutError("The selected-printer bed bounds are invalid")
    min_x, min_y, max_x, max_y = values
    if not all(math.isfinite(value) for value in values) or min_x >= max_x or min_y >= max_y:
        raise ModelLayoutError("The selected-printer bed bounds are invalid")
    return min_x, min_y, max_x, max_y


def _xy_overlap_extents(first: _InstanceBounds, second: _InstanceBounds) -> tuple[float, float]:
    """The X and Y extents of two footprints' intersection (negative: apart)."""
    overlap_x = min(first.high[0], second.high[0]) - max(first.low[0], second.low[0])
    overlap_y = min(first.high[1], second.high[1]) - max(first.low[1], second.low[1])
    return float(overlap_x), float(overlap_y)


def _validate_plate(
    plate_id: int,
    instances: list[_InstanceBounds],
    bed_bounds: tuple[float, float, float, float],
    edited_instance_indices: set[int] | None = None,
    source_instances: list[_InstanceBounds] | None = None,
) -> None:
    if not instances:
        raise ModelLayoutError(f"Plate {plate_id} contains no mesh geometry to validate")
    min_x, min_y, max_x, max_y = bed_bounds
    bed_width = max_x - min_x
    bed_depth = max_y - min_y
    bed_text = _format_xy_bounds(bed_bounds)

    for instance in instances:
        if edited_instance_indices is not None and instance.instance_index not in edited_instance_indices:
            continue
        dx, dy = instance.high[:2] - instance.low[:2]
        object_text = _format_xy_bounds((instance.low[0], instance.low[1], instance.high[0], instance.high[1]))
        outside = (
            instance.low[0] < min_x - _EPSILON_MM
            or instance.low[1] < min_y - _EPSILON_MM
            or instance.high[0] > max_x + _EPSILON_MM
            or instance.high[1] > max_y + _EPSILON_MM
        )
        if not outside:
            continue
        # Said as the Slice dialog numbers its objects.
        number = instance.instance_index + 1
        if dx > bed_width + _EPSILON_MM or dy > bed_depth + _EPSILON_MM:
            raise ModelLayoutError(
                f"Plate {plate_id}: object #{number} is larger than the bed of the selected printer. "
                f"Object: {object_text}; bed: {bed_text}. Turn it or choose a larger printer."
            )
        raise ModelLayoutError(
            f"Plate {plate_id}: object #{number} is outside the bed of the selected printer. "
            f"Object: {object_text}; bed: {bed_text}. Move it onto the bed or turn on auto-arrange."
        )

    # Edge and corner touching are valid. Reject only positive-area XY overlap
    # beyond numerical noise; Z does not separate or join build-plate footprints.
    source_by_index = {instance.instance_index: instance for instance in source_instances or []}
    active: list[_InstanceBounds] = []
    for current in sorted(instances, key=lambda item: (item.low[0], item.instance_index)):
        # Discard rectangles ending at or to the left of this object's left
        # edge. They cannot contribute any positive X intersection now or later.
        active = [other for other in active if other.high[0] - current.low[0] > _EPSILON_MM]
        for other in active:
            if (
                edited_instance_indices is not None
                and current.instance_index not in edited_instance_indices
                and other.instance_index not in edited_instance_indices
            ):
                continue
            overlap_y = min(other.high[1], current.high[1]) - max(other.low[1], current.low[1])
            if overlap_y > _EPSILON_MM:
                source_other = source_by_index.get(other.instance_index)
                source_current = source_by_index.get(current.instance_index)
                if source_other is not None and source_current is not None:
                    # Studio packed these outlines before us: their AABBs were
                    # already allowed to intersect in the source. The edit must
                    # not turn that conservative false positive into a refusal,
                    # but it must not grow it either: an object moved or turned
                    # deeper into its neighbour is a new collision.
                    source_x, source_y = _xy_overlap_extents(source_other, source_current)
                    overlap_x, _ = _xy_overlap_extents(other, current)
                    if (
                        source_x > _EPSILON_MM
                        and source_y > _EPSILON_MM
                        and overlap_x <= source_x + _EPSILON_MM
                        and overlap_y <= source_y + _EPSILON_MM
                    ):
                        continue
                first, second = sorted((other, current), key=lambda item: item.instance_index)
                raise ModelLayoutError(
                    f"Plate {plate_id}: objects #{first.instance_index + 1} and #{second.instance_index + 1} "
                    "may overlap: the rectangles around them on the bed intersect. "
                    "Move them apart or turn on auto-arrange."
                )
        active.append(current)


def validate_model_layout(
    placed_bytes: bytes,
    source_bytes: bytes,
    model_filename: str,
    *,
    bed_bounds: tuple[float, float, float, float],
    plate: int | None,
    change: BedChange | None = None,
    source_bed_bounds: tuple[float, float, float, float] | None = None,
    edited_instance_indices: set[int] | None = None,
    stl_import_normalized: bool = False,
) -> None:
    """Validate an already-transformed model against an absolute XY bed.

    ``source_bytes`` supplies the original STL for its import-centred reference.
    Ordinary imports centre the edited bounds; set ``stl_import_normalized`` only
    when the dispatch path already applied ``stl_bed_import_offset`` to both the
    source and edited copies of a moved STL. That keeps the user's
    delta without centering the edited mesh a second time.
    ``plate=None`` selects the config's one-based ``plater_id=1``, a positive N
    selects that exact ID (the CLI's ``--slice N`` plate), and ``plate=0`` checks
    each configured plate that contains an edited object. Only those edited
    objects are checked against bed edges, but their pairs with unchanged
    neighbours are still checked. With no explicit indices, root build-item
    transforms are compared to ``source_bytes`` to find the edited objects.

    Bambu build coordinates may be dispersed over its multi-plate grid, so they
    are localized with the source bed's 1.2x/1.2y stride before validation.
    ``source_bed_bounds`` supplies those dimensions independently of the target;
    ``change`` may supply them instead. If neither is available, only touched
    plate 1 can be validated, since its grid origin needs no bed size; a touched
    later plate reports the missing source dimensions. ``change`` is given when
    the plates move to another printer's bed: the edited geometry in
    ``placed_bytes`` is then checked where it comes to stand.

    Raises :class:`ModelLayoutError` for unreadable, non-finite or degenerate
    geometry, an ambiguous plate map, an object outside the bed, or intersecting
    printed root-object XY AABBs.
    """
    checked_bed = _validate_bed_bounds(bed_bounds)
    if plate is not None and plate < 0:
        raise ModelLayoutError("Plate number must be zero (all plates) or a positive plate number")

    lower_name = model_filename.lower()
    if lower_name.endswith(".3mf"):
        if edited_instance_indices is None:
            edited_instance_indices = _edited_three_mf_instances(placed_bytes, source_bytes)
        if not edited_instance_indices:
            return
        source_dimensions = (
            source_bed_bounds if source_bed_bounds is not None else (change.source.bounds if change else None)
        )
        source_bed = None if source_dimensions is None else _validate_bed_bounds(source_dimensions)
        # Compare against source-localized places, never target-normalized ones.
        # An already accepted packed overlap is not invented by an edit; a new
        # pair, or an edited object outside the target bed, still fails.
        source_instances = _three_mf_instances(
            source_bytes,
            plate,
            source_bed_bounds=source_bed,
            edited_instance_indices=edited_instance_indices,
            # One budget per pass: both walk the same unchanged neighbours, so
            # a shared one would refuse a plate at half the stated limit.
            neighbour_vertex_budget=_NeighbourVertexBudget(),
        )
        instances = _three_mf_instances(
            placed_bytes,
            plate,
            source_bed_bounds=source_bed,
            change=change,
            edited_instance_indices=edited_instance_indices,
            neighbour_vertex_budget=_NeighbourVertexBudget(),
        )
        for plate_id in sorted({instance.plate_id for instance in instances}):
            _validate_plate(
                plate_id,
                [instance for instance in instances if instance.plate_id == plate_id],
                checked_bed,
                edited_instance_indices,
                [instance for instance in source_instances if instance.plate_id == plate_id],
            )
        return
    if lower_name.endswith(".stl"):
        if plate not in (None, 0, 1):
            raise ModelLayoutError(f"STL has exactly one plate (plate 1), not plate {plate}")
        _validate_plate(
            1,
            [_stl_instance(placed_bytes, source_bytes, checked_bed, import_normalized=stl_import_normalized)],
            checked_bed,
        )
        return
    raise ModelLayoutError("Layout validation supports STL and 3MF models")
