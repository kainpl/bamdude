"""Geometry-only layout preflight for STL and 3MF inputs."""

from __future__ import annotations

import zipfile
from io import BytesIO

import numpy as np
import pytest
import trimesh

import backend.app.services.model_layout as model_layout
from backend.app.schemas.slicer import ObjectRotation
from backend.app.services.model_layout import (
    BedChange,
    ModelLayoutError,
    _InstanceBounds,
    _three_mf_instances,
    _validate_plate,
    lay_out_for_bed,
    stl_bed_import_offset,
    validate_model_layout,
)
from backend.app.services.model_orientation import apply_object_rotations
from backend.app.services.object_placement import ObjectOffBedError
from backend.app.services.printer_bed import BedShape
from backend.tests.unit.services.test_model_orientation import (
    _CUBE,
    _assembly_with_nonprinted_parts,
    _build_items,
    _matrix,
    _object_mesh,
    _three_mf,
)

_BED = (0.0, 0.0, 256.0, 256.0)


def _translation(x: float = 0, y: float = 0, z: float = 0) -> str:
    return f"1 0 0 0 1 0 0 0 1 {x} {y} {z}"


def _one_object(*, points: np.ndarray = _CUBE, transform: str | None = None, unit: str = "millimeter") -> bytes:
    transform_attribute = f' transform="{transform}"' if transform is not None else ""
    return _three_mf(
        f"<resources>{_object_mesh('1', points=points)}</resources>"
        f'<build><item objectid="1"{transform_attribute}/></build>',
        unit=unit,
    )


def _two_shared_items(second_transform: str) -> bytes:
    return _three_mf(
        f"<resources>{_object_mesh('1')}</resources>"
        f'<build><item objectid="1"/><item objectid="1" transform="{second_transform}"/></build>'
    )


def _plate_settings(plates: list[tuple[int, list[tuple[str, int]]]]) -> bytes:
    blocks = []
    for plate_id, instances in plates:
        model_instances = "".join(
            "<model_instance>"
            f'<metadata key="object_id" value="{object_id}"/>'
            f'<metadata key="instance_id" value="{instance_id}"/>'
            "</model_instance>"
            for object_id, instance_id in instances
        )
        blocks.append(f'<plate><metadata key="plater_id" value="{plate_id}"/>{model_instances}</plate>')
    return f"<config>{''.join(blocks)}</config>".encode()


def _validate(
    model: bytes,
    *,
    source: bytes | None = None,
    plate: int | None = None,
    bed=_BED,
    old_bed: tuple[float, float, float, float] | None = None,
) -> None:
    items = _build_items(model)
    if not items:
        # Exercise the underlying all-instance reader for this legacy empty
        # fixture; the selective public validator correctly has no edits to do.
        _three_mf_instances(model, plate)
        return
    validate_model_layout(
        model,
        model if source is None else source,
        "objects.3mf",
        bed_bounds=bed,
        plate=plate,
        change=BedChange(BedShape(old_bed), BedShape(bed)) if old_bed is not None else None,
        source_bed_bounds=old_bed if old_bed is not None else bed,
        edited_instance_indices=set(range(len(items))),
    )


def test_simple_object_within_bed_including_exact_bed_edges():
    _validate(_one_object())
    # The cube is 2 x 4 mm. Exact contact with every bed edge is inside.
    _validate(_one_object(transform=_translation(0, 0)), bed=(0.0, 0.0, 2.0, 4.0))


def test_negative_outside_bounds_report_object_and_bed_dimensions():
    with pytest.raises(ModelLayoutError) as caught:
        _validate(_one_object(transform=_translation(-1, 3)))

    message = str(caught.value)
    assert "Plate 1: object #1" in message
    assert "X=-1.000..1.000 mm" in message
    assert "Y=3.000..7.000 mm" in message
    assert "bed: X=0.000..256.000 mm" in message
    assert "Move it onto the bed or turn on auto-arrange" in message


def test_too_large_object_does_not_suggest_arrange_as_a_fix():
    points = _CUBE * np.array([200.0, 100.0, 1.0])
    with pytest.raises(ModelLayoutError) as caught:
        _validate(_one_object(points=points))

    message = str(caught.value)
    assert "X=0.000..400.000 mm" in message
    assert "Y=0.000..400.000 mm" in message
    assert "is larger than the bed" in message
    assert "auto-arrange" not in message
    assert "larger printer" in message


def test_two_objects_separated_intersecting_and_touching():
    _validate(_two_shared_items(_translation(10, 20)))

    source = _two_shared_items(_translation(10, 20))
    edited = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=1, translate_x_mm=-9, translate_y_mm=-20)],
    )
    with pytest.raises(ModelLayoutError, match="rectangles around them on the bed intersect") as caught:
        _validate(edited, source=source)
    message = str(caught.value)
    assert "Plate 1: objects #1 and #2" in message
    assert "Move them apart or turn on auto-arrange" in message

    # One shared edge, then only one shared corner: neither has positive-area
    # XY overlap and both are deliberately valid.
    _validate(_two_shared_items(_translation(2, 0)))
    _validate(_two_shared_items(_translation(2, 4)))


def test_duplicates_sharing_one_mesh_keep_distinct_instance_identity():
    separated = _two_shared_items(_translation(10, 0))
    _validate(separated)

    # Both raw build items reference object 1. Moving occurrence 1 back onto
    # occurrence 0 must still be diagnosed as objects #1 and #2, not deduped.
    model = apply_object_rotations(
        separated,
        "objects.3mf",
        [ObjectRotation(instance_index=1, translate_x_mm=-10)],
    )
    with pytest.raises(ModelLayoutError) as caught:
        _validate(model, source=separated)
    assert "objects #1 and #2" in str(caught.value)


def test_conservative_error_names_bounds_not_triangle_exact_mesh_collision():
    # These two triangles only share their diagonal x+y=10; their interiors
    # do not overlap. Their root AABBs do overlap, which is the intentionally
    # conservative condition this service rejects. The unused fourth vertex on
    # each gives the test object a non-degenerate Z bound.
    first = _object_mesh(
        "1",
        points=np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 1]], dtype=float),
    )
    second = _object_mesh(
        "2",
        points=np.array([[10, 0, 0], [10, 10, 0], [0, 10, 0], [10, 10, 1]], dtype=float),
    )
    source = _three_mf(
        f"<resources>{first}{second}</resources>"
        f'<build><item objectid="1"/><item objectid="2" transform="{_translation(100, 0)}"/></build>'
    )
    model = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=1, translate_x_mm=-100)],
    )

    with pytest.raises(ModelLayoutError) as caught:
        _validate(model, source=source)
    message = str(caught.value)
    assert "rectangles around them on the bed intersect" in message
    assert "triangle-exact mesh collision" not in message
    assert "meshes intersect" not in message


def test_empty_and_degenerate_geometry_are_rejected():
    with pytest.raises(ModelLayoutError, match="no object instances"):
        _validate(_three_mf("<resources/><build/>"))

    with pytest.raises(ModelLayoutError, match="contains no vertices"):
        _validate(_one_object(points=np.empty((0, 3))))

    with pytest.raises(ModelLayoutError, match="degenerate"):
        _validate(_one_object(points=np.ones((8, 3))))


def test_nonfinite_geometry_is_rejected():
    points = _CUBE.copy()
    points[3, 0] = np.nan
    with pytest.raises(ModelLayoutError, match="non-finite"):
        _validate(_one_object(points=points))


def test_model_settings_reject_an_unresolved_or_missing_instance_mapping():
    source = _three_mf(
        f'<resources>{_object_mesh("1")}</resources><build><item objectid="1"/></build>',
        entries={"Metadata/model_settings.config": _plate_settings([(1, [("1", 1)])])},
    )
    with pytest.raises(ModelLayoutError, match="does not match any 3MF build item"):
        _validate(source)

    malformed = _three_mf(
        f'<resources>{_object_mesh("1")}</resources><build><item objectid="1"/></build>',
        entries={
            "Metadata/model_settings.config": (
                b'<config><plate><metadata key="plater_id" value="1"/>'
                b'<model_instance><metadata key="object_id" value="1"/></model_instance>'
                b"</plate></config>"
            )
        },
    )
    with pytest.raises(ModelLayoutError, match="no valid object_id/instance_id pair"):
        _validate(malformed)


def test_twin_plates_use_real_grid_offsets_and_remain_independent():
    # Two plates use two grid columns. Their world transforms differ by the
    # 1.2 * 256 mm plate stride, although their plate-local geometry is equal.
    stride = 1.2 * _BED[2]
    model = _three_mf(
        f'<resources>{_object_mesh("1")}</resources><build><item objectid="1"/>'
        f'<item objectid="1" transform="{_translation(stride, 10)}"/></build>',
        entries={
            "Metadata/model_settings.config": _plate_settings(
                [
                    (1, [("1", 0)]),
                    (2, [("1", 1)]),
                ]
            )
        },
    )
    _validate(model, plate=0)
    _validate(model, plate=1)
    _validate(model, plate=2)
    bounds = _three_mf_instances(model, 0, source_bed_bounds=_BED)
    np.testing.assert_allclose([bounds[0].low, bounds[1].low], [[0, 0, 0], [0, 10, 0]], atol=1e-9)


def test_selected_plate_does_not_compare_instances_on_another_plate():
    second_origin = 1.2 * _BED[2]
    model = _three_mf(
        f"<resources>{_object_mesh('1')}</resources>"
        f'<build><item objectid="1"/><item objectid="1" transform="20 0 0 0 1 0 0 0 1 {second_origin} 0 0"/>'
        f'<item objectid="1" transform="{_translation(20, 0)}"/></build>',
        entries={
            "Metadata/model_settings.config": _plate_settings(
                [
                    (1, [("1", 0), ("1", 2)]),
                    (2, [("1", 1)]),
                ]
            )
        },
    )
    _validate(model, plate=1)
    _validate(model, plate=2)
    # Object #2's local 40 mm AABB overlaps both plate-1 local AABBs, but it is
    # alone on plate 2: slice-all must retain that per-plate independence.
    _validate(model, plate=0)


def test_five_plate_grid_shared_mesh_and_empty_plate_are_checked_independently():
    bed = (0.0, 0.0, 400.0, 400.0)
    stride = 1.2 * bed[2]
    world_positions: list[tuple[float, float]] = [(5.0, 5.0), (509.0, 10.0), (1160.0, 250.0), (510.0, -440.0)]
    settings = _plate_settings(
        [
            (1, [("1", 0)]),
            (2, [("1", 1)]),
            (3, [("1", 2)]),
            (4, []),  # An arbitrary empty plate still occupies a grid position.
            (5, [("1", 3)]),
        ]
    )

    def make_model(positions: list[tuple[float, float]]) -> bytes:
        items = "".join(f'<item objectid="1" transform="{_translation(x, y)}"/>' for x, y in positions)
        return _three_mf(
            f"<resources>{_object_mesh('1')}</resources><build>{items}</build>",
            entries={"Metadata/model_settings.config": settings},
        )

    model = make_model(world_positions)
    _validate(model, plate=0, bed=bed)
    for nonempty_plate in (1, 2, 3, 5):
        _validate(model, plate=nonempty_plate, bed=bed)
    with pytest.raises(ModelLayoutError, match="Plate 4 contains no object instances"):
        _validate(model, plate=4, bed=bed)

    # Five plates use three columns. Plate 2 starts at X=480 and this shared
    # cube's real X=509..511 is plate-local 29..31, not an automatic rejection.
    raw_plate_two = _three_mf_instances(model, 2)[0]
    np.testing.assert_allclose([raw_plate_two.low[:2], raw_plate_two.high[:2]], [[509, 10], [511, 14]])
    localized = _three_mf_instances(model, 0, source_bed_bounds=bed)
    expected_lows = {
        1: [5, 5, 0],
        2: [29, 10, 0],
        3: [200, 250, 0],
        5: [30, 40, 0],
    }
    assert stride == 480
    for instance in localized:
        np.testing.assert_allclose(instance.low, expected_lows[instance.plate_id], atol=1e-9)

    # The empty plate must not stop slice-all before the nonempty fifth plate.
    outside_fifth = world_positions.copy()
    outside_fifth[-1] = (stride + 401, -440)
    with pytest.raises(ModelLayoutError, match="Plate 5"):
        _validate(make_model(outside_fifth), plate=0, bed=bed)


def test_centimeter_document_bounds_are_converted_to_millimetres():
    _validate(_one_object(unit="centimeter"), bed=(0.0, 0.0, 20.0, 40.0))

    with pytest.raises(ModelLayoutError) as caught:
        _validate(_one_object(transform=_translation(2, 0), unit="centimeter"), bed=(0.0, 0.0, 30.0, 40.0))
    assert "X=20.000..40.000 mm" in str(caught.value)


@pytest.mark.parametrize("external_build_item", [False, True])
def test_external_part_units_scale_into_the_millimetre_root(external_build_item: bool):
    packed_part = _three_mf(_object_mesh("7"), unit="centimeter")
    with zipfile.ZipFile(BytesIO(packed_part)) as archive:
        part = archive.read("3D/3dmodel.model")
    if external_build_item:
        resources = "<resources/>"
        build = '<item objectid="7" p:path="/3D/Objects/part.model" transform="1 0 0 0 1 0 0 0 1 100 0 0"/>'
        expected = [[100.0, 0.0, 0.0], [120.0, 40.0, 20.0]]
    else:
        resources = (
            '<resources><object id="1" type="model"><components>'
            '<component objectid="7" p:path="/3D/Objects/part.model" transform="1 0 0 0 1 0 0 0 1 30 0 0"/>'
            "</components></object></resources>"
        )
        build = '<item objectid="1" transform="1 0 0 0 1 0 0 0 1 100 0 0"/>'
        expected = [[130.0, 0.0, 0.0], [150.0, 40.0, 20.0]]
    model = _three_mf(
        f"{resources}<build>{build}</build>",
        entries={"3D/Objects/part.model": part},
    )
    # The centimetre part is 20 x 40 mm. Its parent-space translations stay 100
    # (and 30) mm, rather than also being multiplied by ten.
    bounds = _three_mf_instances(model, None)
    np.testing.assert_allclose([bounds[0].low, bounds[0].high], expected, atol=1e-9)
    _validate(model, bed=(0.0, 0.0, 200.0, 40.0))
    with pytest.raises(ModelLayoutError) as caught:
        _validate(model, bed=(0.0, 0.0, 10.0, 10.0))
    assert "larger than the bed" in str(caught.value)


def test_layout_bounds_use_only_printed_root_components():
    model = _assembly_with_nonprinted_parts()
    bounds = _three_mf_instances(model, None)
    # The duplicate normal placement is retained. Auxiliary meshes at negative
    # X/Y/Z cannot enlarge the root AABB or pull its minimum Z below the bed.
    np.testing.assert_allclose(bounds[0].low, [0, 0, 10], atol=1e-9)
    np.testing.assert_allclose(bounds[0].high, [12, 4, 12], atol=1e-9)
    _validate(model)


def test_repeated_moves_never_embed_external_unit_conversion_in_root_transform():
    packed_part = _three_mf(_object_mesh("7"), unit="centimeter")
    with zipfile.ZipFile(BytesIO(packed_part)) as archive:
        part = archive.read("3D/3dmodel.model")
    model = _three_mf(
        '<resources/><build><item objectid="7" p:path="/3D/Objects/part.model" '
        'transform="1 0 0 0 1 0 0 0 1 100 0 0"/></build>',
        entries={"3D/Objects/part.model": part},
    )
    for offset in (101.0, 102.0):
        model = apply_object_rotations(model, "external.3mf", [ObjectRotation(instance_index=0, translate_x_mm=1)])
        matrix = _matrix(_build_items(model)[0])
        np.testing.assert_allclose(matrix[:3, :3], np.eye(3), atol=1e-9)  # no embedded 10x / 100x scale
        bounds = _three_mf_instances(model, None)[0]
        np.testing.assert_allclose([bounds.low, bounds.high], [[offset, 0, 0], [offset + 20, 40, 20]], atol=1e-9)


def test_many_separated_instances_use_a_sweep_instead_of_all_pairs():
    instances = [
        _InstanceBounds(
            plate_id=1,
            instance_index=index,
            low=np.array([index * 5.0, 0.0, 0.0]),
            high=np.array([index * 5.0 + 2.0, 2.0, 2.0]),
        )
        for index in range(20_000)
    ]
    _validate_plate(1, instances, (0.0, 0.0, 100_000.0, 2.0))


def test_selected_instance_budget_fails_before_expanding_a_huge_project(monkeypatch):
    monkeypatch.setattr(model_layout, "_MAX_LAYOUT_INSTANCES", 3)
    model = _three_mf(f"<resources>{_object_mesh('1')}</resources><build>" + '<item objectid="1"/>' * 4 + "</build>")
    with pytest.raises(ModelLayoutError, match="at most 3 instances"):
        _validate(model)


def test_slice_all_ignores_overlapping_objects_on_an_unedited_plate():
    # The two instances on plate 2 deliberately have identical, overlapping
    # transforms. They are already laid out by Studio; rotating the unrelated
    # instance on plate 1 must not revalidate their pre-existing layout.
    source = _three_mf(
        f"<resources>{_object_mesh('1')}</resources><build>"
        f'<item objectid="1" transform="{_translation(100, 100)}"/>'
        f'<item objectid="1" transform="{_translation(307.2, 10)}"/>'
        f'<item objectid="1" transform="{_translation(307.2, 10)}"/></build>',
        entries={"Metadata/model_settings.config": _plate_settings([(1, [("1", 0)]), (2, [("1", 1), ("1", 2)])])},
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=90)])

    for model in (source, edited):
        validate_model_layout(model, source, "objects.3mf", bed_bounds=_BED, plate=0)


def test_validation_still_checks_edited_objects_against_their_neighbours_and_bed_edges():
    source = _two_shared_items(_translation(10, 20))
    overlapping = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=1, translate_x_mm=-10, translate_y_mm=-20)],
    )
    with pytest.raises(ModelLayoutError, match="objects #1 and #2"):
        validate_model_layout(overlapping, source, "objects.3mf", bed_bounds=_BED, plate=None)

    outside = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=0, translate_x_mm=-1)],
    )
    with pytest.raises(ModelLayoutError, match="object #1 is outside"):
        validate_model_layout(outside, source, "objects.3mf", bed_bounds=_BED, plate=None)


def test_edited_plate_preserves_an_overlap_that_already_existed_in_the_source():
    # Studio's outline packing permits these neighbouring AABBs to overlap in
    # the source. A mathematically no-op edit must not introduce a new refusal.
    source = _two_shared_items(_translation(0, 0))
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=360)])
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


def test_untouched_overlapping_pair_is_ignored_when_another_object_on_that_plate_was_edited():
    source = _three_mf(
        f"<resources>{_object_mesh('1')}</resources><build>"
        f'<item objectid="1" transform="{_translation(100, 100)}"/>'
        '<item objectid="1"/><item objectid="1"/></build>'
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=360)])
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


def test_edited_plate_does_not_reject_an_unchanged_neighbour_already_outside_the_bed():
    source = _three_mf(
        f"<resources>{_object_mesh('1')}</resources><build>"
        f'<item objectid="1" transform="{_translation(100, 100)}"/>'
        f'<item objectid="1" transform="{_translation(-10, 5)}"/></build>'
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=360)])
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


def test_a_new_overlap_after_editing_is_still_rejected():
    source = _two_shared_items(_translation(10, 0))
    edited = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=1, translate_x_mm=-10)],
    )
    with pytest.raises(ModelLayoutError, match="objects #1 and #2"):
        validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


@pytest.mark.parametrize(
    ("second", "move"),
    [
        # 0.5 mm of X overlap in the source, moved fully on top of #1
        ((1.5, 0), {"translate_x_mm": -1.5}),
        # 0.5 x 2 mm in the source, the Y overlap grows to the full 4 mm
        ((1.5, 2), {"translate_y_mm": -2}),
    ],
)
def test_an_overlap_from_the_source_that_grows_is_rejected(second, move):
    # The source exemption covers the overlap Studio packed, not a deeper one
    # (#3978 round 4): moving the object onto its neighbour is a collision.
    source = _two_shared_items(_translation(*second))
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=1, **move)])
    with pytest.raises(ModelLayoutError, match="objects #1 and #2"):
        validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


def test_an_overlap_from_the_source_that_shrinks_is_accepted():
    source = _two_shared_items(_translation(1.5, 0))
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=1, translate_x_mm=0.3)])
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


def test_unchanged_geometry_has_a_traversal_budget_per_pass(monkeypatch):
    source = _three_mf(
        f"<resources>{_object_mesh('1')}{_object_mesh('2', points=np.tile(_CUBE, (2, 1)))}</resources>"
        f'<build><item objectid="1" transform="{_translation(100, 100)}"/>'
        f'<item objectid="2" transform="{_translation(110, 100)}"/></build>'
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=360)])

    # The neighbour has 16 vertices and the source and edited passes each walk
    # it once: a limit of 16 fits, as the message promises (#3978 round 4).
    monkeypatch.setattr(model_layout, "_MAX_NEIGHBOUR_VERTICES", 16)
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)

    monkeypatch.setattr(model_layout, "_MAX_NEIGHBOUR_VERTICES", 15)
    with pytest.raises(ModelLayoutError) as caught:
        validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)
    assert "15-vertex" in str(caught.value)
    assert "neighbour" in str(caught.value)
    assert "Could not read 3MF geometry" not in str(caught.value)


def test_vertex_budget_does_not_charge_unchanged_neighbours_and_reports_a_safety_limit(monkeypatch):
    import backend.app.services.model_orientation as model_orientation

    # Eight printed vertices on the edited object fit the budget exactly. Its
    # larger, unchanged neighbour still contributes its bounds to the overlap
    # check, but does not consume the edited geometry's processing budget.
    monkeypatch.setattr(model_orientation, "_MAX_EXPANDED_VERTICES", 8)
    monkeypatch.setattr(model_orientation, "_BOUNDS_CHUNK_VERTICES", 8)
    transformed_sizes = []
    original_transform = model_orientation._apply_transform

    def record_transform(vertices, matrix):
        transformed_sizes.append(len(vertices))
        return original_transform(vertices, matrix)

    monkeypatch.setattr(model_orientation, "_apply_transform", record_transform)
    source = _three_mf(
        f"<resources>{_object_mesh('1')}{_object_mesh('2', points=np.tile(_CUBE, (2, 1)))}</resources>"
        f'<build><item objectid="1" transform="{_translation(100, 100)}"/>'
        f'<item objectid="2" transform="{_translation(110, 100)}"/></build>',
        entries={"Metadata/model_settings.config": _plate_settings([(1, [("1", 0), ("2", 0)])])},
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, z=90)])
    transformed_sizes.clear()
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=0)
    assert transformed_sizes
    assert max(transformed_sizes) == 8, "the unchanged 16-vertex neighbour is streamed in bounded chunks"

    monkeypatch.setattr(model_orientation, "_MAX_EXPANDED_VERTICES", 7)
    with pytest.raises(ModelLayoutError) as caught:
        validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)
    assert "vertex safety limit" in str(caught.value)
    assert "Could not read 3MF geometry" not in str(caught.value)


def test_streamed_neighbour_bounds_are_exact_for_an_asymmetric_affine_transform(monkeypatch):
    import backend.app.services.model_orientation as model_orientation

    monkeypatch.setattr(model_orientation, "_BOUNDS_CHUNK_VERTICES", 8)
    asymmetric = np.array(
        [
            [0, 0, 0],
            [7, 0, 0],
            [2, 9, 1],
            [1, 3, 2],
            [11, 4, 5],
            [-4, 8, 6],
            [5, -7, 3],
            [-8, -3, 1],
            [4, 2, 12],
            [1, 14, -6],
        ],
        dtype=float,
    )
    source = _three_mf(
        f"<resources>{_object_mesh('1')}{_object_mesh('2', points=asymmetric)}</resources>"
        f'<build><item objectid="1" transform="{_translation(100, 100)}"/>'
        '<item objectid="2" transform="0 1 0.2 1 0.25 0 0.5 0 1 15 -20 0"/></build>',
        entries={"Metadata/model_settings.config": _plate_settings([(1, [("1", 0), ("2", 0)])])},
    )
    for change in (None, BedChange(BedShape(_BED), BedShape((0.0, 0.0, 100.0, 100.0)))):
        expected = _three_mf_instances(source, None, source_bed_bounds=_BED, change=change)
        actual = _three_mf_instances(
            source,
            None,
            source_bed_bounds=_BED,
            change=change,
            edited_instance_indices={0},
        )
        for before, after in zip(expected, actual, strict=True):
            np.testing.assert_allclose(after.low, before.low, atol=1e-12)
            np.testing.assert_allclose(after.high, before.high, atol=1e-12)


def test_cross_class_layout_uses_source_grid_without_target_normalization():
    source_bed = (0.0, 0.0, 256.0, 256.0)
    target_bed = (0.0, 0.0, 350.0, 320.0)
    source = _three_mf(
        f'<resources>{_object_mesh("1")}</resources><build><item objectid="1"/>'
        f'<item objectid="1" transform="{_translation(317.2, 10)}"/></build>',
        entries={"Metadata/model_settings.config": _plate_settings([(1, [("1", 0)]), (2, [("1", 1)])])},
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=1, z=180)])

    # A failed forced arrange is retried on the original source grid. The H2D
    # target must not move the grid origin to 420mm or normalize the edit.
    validate_model_layout(
        edited,
        source,
        "objects.3mf",
        bed_bounds=target_bed,
        plate=2,
        source_bed_bounds=source_bed,
    )


def test_same_class_smaller_target_normalizes_the_edited_geometry_not_stale_source():
    source_bed = (0.0, 0.0, 300.0, 300.0)
    target_bed = (0.0, 0.0, 200.0, 200.0)
    source = _one_object(transform=_translation(280, 100))
    edited = apply_object_rotations(
        source,
        "objects.3mf",
        [ObjectRotation(instance_index=0, z=90, translate_x_mm=100)],
    )
    placed = _three_mf_instances(edited, None)[0]
    np.testing.assert_allclose([placed.low[:2], placed.high[:2]], [[379, 101], [383, 103]], atol=1e-9)

    # Ordinary direct validation remains strict: explicit retargeting is what
    # opts into the slicer's larger-to-smaller translate_models normalization.
    with pytest.raises(ModelLayoutError, match="outside the bed of the selected printer"):
        _validate(edited, source=source, bed=target_bed)
    _validate(edited, source=source, bed=target_bed, old_bed=source_bed)

    # The result centres the EDITED (381,102) full-plate AABB on (100,100).
    # Normalizing stale source geometry instead would put the edit at X198..202.
    normalized = _three_mf_instances(
        edited,
        None,
        source_bed_bounds=source_bed,
        change=BedChange(BedShape(source_bed), BedShape(target_bed)),
    )[0]
    np.testing.assert_allclose([normalized.low, normalized.high], [[98, 99, 0], [102, 101, 2]], atol=1e-9)

    # Supplying source information is not permission to centre arbitrary models
    # when the source and target beds are the same size.
    with pytest.raises(ModelLayoutError, match="outside the bed of the selected printer"):
        _validate(source, bed=target_bed, old_bed=target_bed)


def test_origin_centred_stl_is_normalized_onto_the_target_bed():
    source = trimesh.creation.box(extents=[20, 20, 20]).export(file_type="stl")
    assert isinstance(source, bytes)
    # Raw bounds are -10..10 on X/Y and would fail a naive absolute-coordinate
    # check. Plain-STL centre-on-bed import places them at 40..60 instead.
    validate_model_layout(source, source, "centred.stl", bed_bounds=(0, 0, 100, 100), plate=None)


def test_stl_bed_import_offset_preserves_exact_requested_move_delta():
    source = trimesh.creation.box(extents=[80, 40, 10]).export(file_type="stl")
    assert isinstance(source, bytes)
    offset = stl_bed_import_offset(source, _BED)
    assert offset == (128.0, 128.0, 0.0)
    normalized = apply_object_rotations(
        source, "box.stl", [ObjectRotation(instance_index=0, translate_x_mm=25, translate_y_mm=-15)]
    )
    normalized = apply_object_rotations(
        normalized, "box.stl", [ObjectRotation(instance_index=0, translate_x_mm=128, translate_y_mm=128)]
    )
    mesh = trimesh.load(BytesIO(normalized), file_type="stl", force="mesh", process=False)
    assert isinstance(mesh, trimesh.Trimesh)
    np.testing.assert_allclose((mesh.bounds[0] + mesh.bounds[1]) / 2, [153, 113, 0], atol=1e-9)


def test_rotation_only_stl_validation_uses_its_actual_edited_centre():
    source = trimesh.Trimesh(
        vertices=np.array([[0, 0, 0], [2, 0, 0], [0, 4, 0], [0, 0, 2]], dtype=float),
        faces=np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]),
        process=False,
    ).export(file_type="stl")
    assert isinstance(source, bytes)
    edited = apply_object_rotations(source, "asymmetric.stl", [ObjectRotation(instance_index=0, z=45)])
    mesh = trimesh.load(BytesIO(edited), file_type="stl", force="mesh", process=False)
    assert isinstance(mesh, trimesh.Trimesh)
    span_x, span_y = (mesh.bounds[1] - mesh.bounds[0])[:2]
    assert span_x == pytest.approx(4.242640687, abs=1e-6)
    assert span_y == pytest.approx(2.828427125, abs=1e-6)
    validate_model_layout(edited, source, "asymmetric.stl", bed_bounds=(0.0, 0.0, span_x, span_y), plate=None)
    # The ordinary CLI centres the rotated triangle's edited bounds, so it fits
    # this exact bed. Baking in the source centre too would incorrectly reject it.
    with pytest.raises(ModelLayoutError, match="outside the bed of the selected printer"):
        validate_model_layout(
            edited,
            source,
            "asymmetric.stl",
            bed_bounds=(0.0, 0.0, span_x, span_y),
            plate=None,
            stl_import_normalized=True,
        )


def test_stl_manual_translation_survives_import_centering_and_can_fail():
    source = trimesh.creation.box(extents=[20, 20, 20]).export(file_type="stl")
    assert isinstance(source, bytes)
    placed = apply_object_rotations(
        source,
        "centred.stl",
        [ObjectRotation(instance_index=0, translate_x_mm=60)],
    )

    with pytest.raises(ModelLayoutError) as caught:
        validate_model_layout(
            placed, source, "centred.stl", bed_bounds=(0, 0, 100, 100), plate=None, stl_import_normalized=True
        )
    message = str(caught.value)
    assert "Plate 1: object #1" in message
    assert "X=100.000..120.000 mm" in message
    assert "turn on auto-arrange" in message


# Bambu Studio's CLI output before #3898: a list value with its quotes unescaped.
_UNESCAPED_MODEL_SETTINGS = b"""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="1">
    <metadata key="name" value="a.stl"/>
    <metadata key="compatible_printers" value=""Bambu Lab H3C 0.4 nozzle""/>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <model_instance>
      <metadata key="object_id" value="1"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
</config>
"""


def test_a_file_sliced_before_3898_can_be_edited_and_checked():
    # The slice path repairs this config before the CLI sees it; the editor
    # reads it before that, so it repairs it too (#3978 round 4).
    source = _three_mf(
        f"<resources>{_object_mesh('1')}</resources>"
        f'<build><item objectid="1" transform="{_translation(100, 100)}"/></build>',
        entries={"Metadata/model_settings.config": _UNESCAPED_MODEL_SETTINGS},
    )
    edited = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=0, translate_x_mm=5)])
    validate_model_layout(edited, source, "objects.3mf", bed_bounds=_BED, plate=1)


# --- A project made for another printer's bed ------------------------------------------------------


def _shape(width: float, depth: float | None = None, **fields) -> BedShape:
    return BedShape((0.0, 0.0, float(width), float(depth or width)), **fields)


@pytest.mark.parametrize(
    "old, new, expected",
    [
        # Objects at X 100..120, Y 30..40.
        (_shape(256), _shape(180), (90 - 110, 90 - 35)),
        (_shape(256), _shape(350, 320), (175 - 128, 160 - 128)),
        (_shape(256), _shape(350, 200), (175 - 110, 100 - 35)),
        (_shape(256), _shape(256), (0, 0)),
        (_shape(256, height=256), _shape(256, height=200), (128 - 110, 128 - 35)),
        (_shape(256, height=200), _shape(256, height=256), (0, 0)),
        (_shape(256), _shape(256, exclude_area=("0x0", "18x0", "18x28", "0x28")), (137 - 110, 142 - 35)),
        (_shape(256), _shape(200, shared_centre=(110.0, 95.0)), (0, 60)),
    ],
    ids=["smaller", "larger", "one side smaller", "the same", "lower", "higher", "an area kept clear", "two extruders"],
)
def test_a_plate_goes_where_the_slicers_put_it_on_another_bed(old, new, expected):
    move = BedChange(old, new).offset(1, np.array([100.0, 30.0, 0.0]), np.array([120.0, 40.0, 5.0]))
    np.testing.assert_allclose(move, [*expected, 0])


def test_the_prime_tower_is_centred_with_the_objects():
    change = BedChange(_shape(256), _shape(180), {1: (100.0, 100.0, 135.0, 135.0)})
    low, high = np.array([100.0, 30.0, 0.0]), np.array([120.0, 40.0, 5.0])
    np.testing.assert_allclose(change.offset(1, low, high), [90 - 117.5, 90 - 82.5, 0])
    np.testing.assert_allclose(change.offset(2, low, high), [90 - 110, 90 - 35, 0])


def _area(side: int) -> list[str]:
    return ["0x0", f"{side}x0", f"{side}x{side}", f"0x{side}"]


def _printer(side: int, **fields) -> dict:
    return {"printable_area": _area(side), **fields}


def _project(transforms: list[str], settings: dict, attributes: str = "") -> bytes:
    import json

    items = "".join(f'<item objectid="1" transform="{t}"{attributes}/>' for t in transforms[:1]) + "".join(
        f'<item objectid="1" transform="{t}"/>' for t in transforms[1:]
    )
    made = _three_mf(f"<resources>{_object_mesh('1')}</resources><build>{items}</build>")
    out = BytesIO(made)
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("Metadata/project_settings.config", json.dumps(settings))
    return out.getvalue()


def _tower(model: bytes) -> tuple[list[str], list[str]]:
    import json

    with zipfile.ZipFile(BytesIO(model)) as archive:
        settings = json.loads(archive.read("Metadata/project_settings.config"))
    return settings["wipe_tower_x"], settings["wipe_tower_y"]


def test_the_tower_moves_with_its_plate_and_stays_on_the_bed():
    model = _project([_translation(100, 100)], {"wipe_tower_x": ["150"], "wipe_tower_y": ["200"]})
    before = _three_mf_instances(model, None)[0]
    tower = (150.0, 200.0, 185.0, 235.0)
    change = BedChange(_shape(256), _shape(180), {1: tower})

    result = lay_out_for_bed(model, change, plate=None, printer=_printer(180))

    after = _three_mf_instances(result, None)[0]
    moved = after.low - before.low
    np.testing.assert_allclose(moved, change.offset(1, before.low, before.high), atol=1e-6)
    (x,), (y,) = _tower(result)
    np.testing.assert_allclose([float(x), float(y)], [150 + moved[0], 200 + moved[1]], atol=1e-3)

    # A tower that is not in the plate's middle – no colour change is known of – is kept on the bed.
    (x,), (y,) = _tower(lay_out_for_bed(model, BedChange(_shape(256), _shape(180)), plate=None, printer=_printer(180)))
    assert float(x) <= 180 and float(y) <= 180


def test_a_plate_the_slicer_moves_itself_is_only_checked():
    model = _project([_translation(200, 200)], {})
    assert lay_out_for_bed(model, BedChange(_shape(256), _shape(180)), plate=None, printer=None) is model


@pytest.mark.parametrize("moved_by_us", [True, False])
def test_an_object_beside_the_new_bed_is_refused(moved_by_us):
    model = _project([_translation(5, 5), _translation(245, 5)], {})
    with pytest.raises(ObjectOffBedError, match="Plate 1: object #1 has no room on the bed"):
        lay_out_for_bed(
            model, BedChange(_shape(256), _shape(180)), plate=None, printer=_printer(180) if moved_by_us else None
        )


def test_what_is_not_printed_is_no_object_to_lose_and_no_neighbour():
    spread = _project([_translation(5, 5), _translation(245, 5)], {}, ' printable="0"')
    lay_out_for_bed(spread, BedChange(_shape(256), _shape(180)), plate=None, printer=None)

    source = _project([_translation(50, 50), _translation(100, 50)], {}, ' printable="0"')
    onto = apply_object_rotations(source, "objects.3mf", [ObjectRotation(instance_index=1, translate_x_mm=-50)])
    validate_model_layout(onto, source, "objects.3mf", bed_bounds=_BED, plate=None, edited_instance_indices={1})


def test_a_file_sliced_before_3898_tells_the_plate_of_an_edited_object():
    from backend.app.services.object_placement import edited_plates

    model = _three_mf(
        f"<resources>{_object_mesh('1')}</resources>"
        f'<build><item objectid="1" transform="{_translation(100, 100)}"/></build>',
        entries={"Metadata/model_settings.config": _UNESCAPED_MODEL_SETTINGS},
    )
    assert edited_plates(model, [ObjectRotation(instance_index=0, z=90)]) == {1}


# --- The copy Bambu Studio gets says the new printer's bed, and stands on its grid of plates --------


def _plates(places: list[list[tuple[float, float]]], *, bed: int, settings: dict | None = None) -> bytes:
    """2 mm cubes at the places of each plate, on the grid of a ``bed``-sided bed."""
    import json

    transforms, plates = [], []
    for number, on_plate in enumerate(places, start=1):
        origin = model_layout._plate_origin(number, len(places), (0, 0, bed, bed))
        plates.append((number, [("1", len(transforms) + i) for i in range(len(on_plate))]))
        transforms += [_translation(origin[0] + x, origin[1] + y) for x, y in on_plate]
    items = "".join(f'<item objectid="1" transform="{t}"/>' for t in transforms)
    return _three_mf(
        f"<resources>{_object_mesh('1')}</resources><build>{items}</build>",
        entries={
            "Metadata/model_settings.config": _plate_settings(plates),
            "Metadata/project_settings.config": json.dumps(
                {"printable_area": _area(bed), "printer_model": "Old", **(settings or {})}
            ).encode(),
        },
    )


def _on_plates(model: bytes, bed: int, plate: int = 0) -> list[list[float]]:
    """The middle of each object on its plate, read by the grid of a ``bed``-sided bed."""
    found = _three_mf_instances(model, plate, source_bed_bounds=(0, 0, bed, bed), whole_plates=True)
    return [[round(float(v), 3) for v in ((one.low + one.high) / 2)[:2]] for one in found]


def _settings(model: bytes) -> dict:
    import json

    with zipfile.ZipFile(BytesIO(model)) as archive:
        return json.loads(archive.read("Metadata/project_settings.config"))


@pytest.mark.parametrize("old, new", [(256, 180), (180, 350)])
@pytest.mark.parametrize("plate", [0, 1, 4])
def test_a_sliced_plate_lands_on_the_new_beds_grid(old, new, plate):
    """The slicer counts the plates by the bed the file names."""
    model = _plates([[(90, 90)]] * 5, bed=old)
    before = _on_plates(model, old)

    result = lay_out_for_bed(model, BedChange(_shape(old), _shape(new)), plate=plate, printer=_printer(new))

    # A larger bed keeps the place against the middle; on a smaller one a lone object is the middle.
    expected = [[x + (new - old) / 2, y + (new - old) / 2] if new > old else [new / 2, new / 2] for x, y in before]
    sliced = slice(None) if plate == 0 else slice(plate - 1, plate)
    np.testing.assert_allclose(_on_plates(result, new)[sliced], expected[sliced], atol=1e-3)


def test_the_copy_names_the_new_bed_and_nothing_else_of_the_printer():
    old = {"bed_exclude_area": ["0x0", "18x0", "18x28", "0x28"], "printable_height": "256", "layer_height": "0.2"}
    model = _plates([[(90, 90)]], bed=256, settings=old)

    result = lay_out_for_bed(
        model,
        BedChange(_shape(256), _shape(350)),
        plate=1,
        printer=_printer(350, printable_height="325", extruder_printable_area=["a", "b"], printer_model="New"),
    )

    assert _settings(result) == {
        "printable_area": _area(350),
        "printable_height": "325",
        "extruder_printable_area": ["a", "b"],
        "printer_model": "Old",
        "layer_height": "0.2",
    }


def test_a_sliced_file_changes_beds_and_still_takes_no_edits():
    """Slicing an archive's file again for another printer is ordinary work; turning its objects is not."""
    from backend.app.services.model_orientation import ObjectRotationError

    out = BytesIO(_plates([[(90, 90)]], bed=256))
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("Metadata/plate_1.gcode", "G0\n")

    moved = lay_out_for_bed(out.getvalue(), BedChange(_shape(256), _shape(350)), plate=1, printer=_printer(350))

    assert _settings(moved)["printable_area"] == _area(350)
    with pytest.raises(ObjectRotationError, match="already sliced"):
        apply_object_rotations(out.getvalue(), "m.3mf", [ObjectRotation(instance_index=0, z=90)])


@pytest.mark.parametrize("by_reach, expected", [(True, (0, 0)), (False, (10, 0))])
def test_two_nozzles_middle_is_what_both_reach_only_for_bambu_studio(by_reach, expected):
    """H2C and H2D: beds of 330 and 350 mm, and both nozzles reach 25 … 325 on either."""
    old = _shape(330, 320, shared_centre=(175.0, 160.0))
    new = _shape(350, 320, shared_centre=(175.0, 160.0))
    move = BedChange(old, new, by_reach=by_reach).offset(1, np.zeros(3), np.ones(3))
    np.testing.assert_allclose(move, [*expected, 0])


@pytest.mark.parametrize("new", [180, 350])
def test_a_plate_that_is_not_sliced_is_set_aside_unmeasured(new, monkeypatch):
    """No slicer keeps it in the result: it neither stops the slice nor costs the time its mesh takes."""
    model = _plates([[(90, 90)], [(1, 90), (255, 90)], [(90, 90)]], bed=256)
    real, read = model_layout._item_bounds, []
    monkeypatch.setattr(model_layout, "_item_bounds", lambda r, i, *a, **k: read.append(i) or real(r, i, *a, **k))

    result = lay_out_for_bed(model, BedChange(_shape(256), _shape(new)), plate=1, printer=_printer(new))

    assert set(read) <= {0}
    monkeypatch.setattr(model_layout, "_item_bounds", real)
    places = _on_plates(result, new)
    assert places[0] == ([90, 90] if new == 180 else [138, 139])
    assert all(x < -1000 for x, _y in places[1:])


def test_an_object_that_prints_nothing_is_no_reason_to_refuse():
    """Made of modifiers only: the slicer passes it over too."""
    parts = _assembly_with_nonprinted_parts()
    assert model_layout._three_mf_instances(parts, None, whole_plates=True)
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(parts)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "Metadata/model_settings.config":
                data = data.replace(b'subtype="normal_part"', b'subtype="modifier_part"')
            target.writestr(info, data)
    assert model_layout._three_mf_instances(out.getvalue(), None, whole_plates=True) == []


def test_the_copy_says_nothing_of_the_head():
    """A plate printed object by object is laid out anew by the slicer when the file names another head.

    Naming the new one does not help: the slicers compare the file's number as a float with the preset's
    double, and the 47.4 mm of an H2D is never itself.
    """
    old = {"extruder_clearance_height_to_rod": "34", "extruder_clearance_radius": "57"}
    new = {"extruder_clearance_height_to_rod": "47.4", "extruder_clearance_max_radius": "96"}
    model = _plates([[(90, 90)]], bed=256, settings=old)

    result = lay_out_for_bed(model, BedChange(_shape(256), _shape(180)), plate=1, printer=_printer(180, **new))

    assert not [key for key in _settings(result) if "clearance" in key]


@pytest.mark.parametrize("new", [180, 350])
@pytest.mark.parametrize("plate", [2, 9])
def test_a_plate_with_nothing_on_it_is_the_slicers_to_refuse(new, plate):
    """It says what is wrong: an empty plate, or a number the file does not have."""
    model = _plates([[(90, 90)], []], bed=256)

    result = lay_out_for_bed(model, BedChange(_shape(256), _shape(new)), plate=plate, printer=_printer(new))

    assert _on_plates(result, new) is not None


def test_an_object_no_plate_lists_goes_with_the_plate_it_stands_on():
    import json

    items = "".join(f'<item objectid="1" transform="{_translation(x, 90)}"/>' for x in (90, 120, 900))
    model = _three_mf(
        f"<resources>{_object_mesh('1')}</resources><build>{items}</build>",
        entries={
            "Metadata/model_settings.config": _plate_settings([(1, [("1", 0)])]),
            "Metadata/project_settings.config": json.dumps({"printable_area": _area(256)}).encode(),
        },
    )

    result = lay_out_for_bed(model, BedChange(_shape(256), _shape(350)), plate=1, printer=_printer(350))

    places = [float(item.get("transform").split()[9]) for item in _build_items(result)]
    assert places[:2] == [137, 167]
    assert places[2] < -1000


def test_a_larger_bed_needs_no_geometry(monkeypatch):
    """Reading a large mesh takes tens of seconds, and here nothing depends on it."""
    model = _plates([[(90, 90)]], bed=256)
    monkeypatch.setattr(model_layout, "_item_bounds", lambda *_a, **_k: pytest.fail("the mesh was read"))

    change = BedChange(_shape(256), _shape(350))
    assert lay_out_for_bed(model, change, plate=1, printer=None) is model
    assert lay_out_for_bed(model, change, plate=1, printer=_printer(350)) != model
