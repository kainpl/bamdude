"""What the slicer's command line refuses of each object, read from ``Print::validate``.

Both command lines run ``Print::validate`` on every slice and exit on its first
message. ``scripts/extract_slicer_process_schema.object_checks`` reads what of it
the process settings and the printer decide alone: a layer above the nozzle,
each object's line widths (no wider than the layer, or wider than the nozzle
allows), OrcaSlicer's bridge against the layer and its organic tree's tip and
branch. A check in another form, or one that needs the model, is printed and
never turned into a rule. Read here from sources shaped as Bambu Studio
02.09.02.65 and OrcaSlicer 2.5.4 write them; the regenerated data is held to
the pinned sources by the reproducibility check.
"""

from __future__ import annotations

import pytest

from scripts.extract_slicer_process_schema import (
    Enumerators,
    balanced,
    def_statements,
    enum_maps,
    function_body,
    object_checks,
    split_top,
    statements,
    strip_comments,
)

PRINT_CONFIG = """
static t_config_enum_values s_keys_map_SupportType {
    { "normal(auto)", stNormalAuto }, { "tree(auto)", stTreeAuto },
    { "normal(manual)", stNormal }, { "tree(manual)", stTree }
};
static t_config_enum_values s_keys_map_SupportMaterialStyle {
    { "default", smsDefault }, { "grid", smsGrid }, { "organic", smsTreeOrganic }
};
static t_config_enum_values s_keys_map_InfillPattern {
    { "zig-zag", ipRectilinear }, { "lockedzag", ipLockedZag }
};
"""
ENUMS = Enumerators(enum_maps(PRINT_CONFIG))

CONFIG_HEADER = """
inline bool is_tree(SupportType stype)
{
    return std::set<SupportType>{stTreeAuto, stTree}.count(stype) != 0;
};
"""

BS_HPP = """
class PrintObject {
    bool                        has_support()           const { return m_config.enable_support || m_config.enforce_support_layers > 0; }
    bool                        has_raft()              const { return m_config.raft_layers > 0; }
    bool                        has_support_material()  const { return this->has_support() || this->has_raft(); }
};
class Print {
    bool                has_support_material() const;
};
"""

ORCA_HPP = """
class PrintObject {
    static bool                 has_support(const PrintObjectConfig &config)          { return config.enable_support || config.enforce_support_layers > 0; }
    static bool                 has_raft(const PrintObjectConfig &config)             { return config.raft_layers > 0; }
    static bool                 has_support_material(const PrintObjectConfig &config) { return has_support(config) || has_raft(config); }
    bool                        has_support()           const { return has_support(m_config); }
    bool                        has_raft()              const { return has_raft(m_config); }
    bool                        has_support_material()  const { return has_support_material(m_config); }
};
"""

FLOW = """
float Flow::auto_extrusion_width(FlowRole role, float nozzle_diameter)
{
    switch (role) {
    case frSupportMaterial:
    case frSupportMaterialInterface:
    case frSupportTransition:
    case frTopSolidInfill:
        return nozzle_diameter;
    default:
    case frPerimeter:
        return 1.125f * nozzle_diameter;
    }
}
Flow Flow::new_from_config_width(FlowRole role, const ConfigOptionFloatOrPercent &width, float nozzle_diameter, float height)
{
    float w;
    if (!width.percent  && width.value <= 0.) {
        w = auto_extrusion_width(role, nozzle_diameter);
    } else {
      w = float(width.get_abs_value(nozzle_diameter));
    }
    return Flow(w, height, rounded_rectangle_extrusion_spacing(w, height), nozzle_diameter, false);
}
Flow support_material_flow(const PrintObject *object, float layer_height)
{
    return Flow::new_from_config_width(
        frSupportMaterial,
        (object->config().support_line_width.value > 0) ? object->config().support_line_width : object->config().line_width,
        float(nozzle_diameter_for_filament(object->print()->config(), object->config().support_filament, false)),
        (layer_height > 0.f) ? layer_height : float(object->config().layer_height.value));
}
Flow support_material_interface_flow(const PrintObject *object, float layer_height)
{
    return Flow::new_from_config_width(
        frSupportMaterialInterface,
        (object->config().support_line_width > 0) ? object->config().support_line_width : object->config().line_width,
        float(nozzle_diameter_for_filament(object->print()->config(), object->config().support_interface_filament, false)),
        (layer_height > 0.f) ? layer_height : float(object->config().layer_height.value));
}
"""

HEAD = (
    "StringObjectException Print::validate(std::vector<StringObjectException> *warnings, Polygons* collison_polygons, "
    "std::vector<std::pair<Polygon, float>>* height_polygons) const\n{\n"
    "    if (m_config.spiral_mode && m_objects.size() > 1)\n"
    '        return {L("Please select By object print sequence."), nullptr, "spiral_mode"};\n'
)
TAIL = "    return {};\n}\n"

BS_BLOCK = """
    {
        double min_nozzle_diameter = std::numeric_limits<double>::max();
        double max_nozzle_diameter = 0;
        for (unsigned int extruder_id : extruders) {
            double dmr = m_config.nozzle_diameter.get_at(extruder_id);
            min_nozzle_diameter = std::min(min_nozzle_diameter, dmr);
            max_nozzle_diameter = std::max(max_nozzle_diameter, dmr);
        }
        const double primary_diameter = primary_nozzle_diameter(this->full_print_config());
        const double preset_nozzle_diameter =
            (primary_diameter > EPSILON) ? primary_diameter : max_nozzle_diameter;
        auto validate_extrusion_width = [preset_nozzle_diameter](const ConfigBase &config, const char *opt_key, double layer_height, std::string &err_msg) -> bool {
            double extrusion_width_min = config.get_abs_value(opt_key);
            double extrusion_width_max = config.get_abs_value(opt_key);
            if (extrusion_width_min == 0) {
            } else if (extrusion_width_min <= layer_height) {
                err_msg = L("Too small line width");
                return false;
            } else if (extrusion_width_max > preset_nozzle_diameter * 2.5) {
                err_msg = L("Too large line width");
                return false;
            }
            return true;
        };
        for (PrintObject *object : m_objects) {
            double initial_layer_print_height = m_config.initial_layer_print_height.value;
            const double layer_height_nozzle_limit = (primary_diameter > EPSILON) ? primary_diameter : min_nozzle_diameter;
            if (initial_layer_print_height > layer_height_nozzle_limit)
                return  {L("Layer height cannot exceed nozzle diameter"), object, "initial_layer_print_height"};
            double layer_height = object->config().layer_height.value;
            if (layer_height > layer_height_nozzle_limit)
                return  {L("Layer height cannot exceed nozzle diameter"), object, "layer_height"};
            std::string err_msg;
            if (!validate_extrusion_width(object->config(), "line_width", layer_height, err_msg))
                return {err_msg, object, "line_width"};
            if (object->has_support() || object->has_raft()) {
                if (!validate_extrusion_width(object->config(), "support_line_width", layer_height, err_msg))
                    return {err_msg, object, "support_line_width"};
            }
            for (const char *opt_key : { "inner_wall_line_width", "outer_wall_line_width" })
                for (const PrintRegion &region : object->all_regions())
                    if (!validate_extrusion_width(region.config(), opt_key, layer_height, err_msg))
                        return  {err_msg, object, opt_key};
        }
    }
"""

ORCA_BLOCK = """
    {
        double min_nozzle_diameter = std::numeric_limits<double>::max();
        double max_nozzle_diameter = 0;
        for (unsigned int extruder_id : extruders) {
            double dmr = m_config.nozzle_diameter.get_at(extruder_id);
            min_nozzle_diameter = std::min(min_nozzle_diameter, dmr);
            max_nozzle_diameter = std::max(max_nozzle_diameter, dmr);
        }
        auto validate_extrusion_width = [min_nozzle_diameter, max_nozzle_diameter](const ConfigBase &config, const char *opt_key, double layer_height, std::string &err_msg) -> bool {
            double extrusion_width_min = config.get_abs_value(opt_key, min_nozzle_diameter);
            double extrusion_width_max = config.get_abs_value(opt_key, max_nozzle_diameter);
            if (extrusion_width_min == 0) {
            } else if (extrusion_width_min <= layer_height) {
                    err_msg = L("Line width too small");
                    return false;
                } else if (extrusion_width_max > max_nozzle_diameter * MAX_LINE_WIDTH_MULTIPLIER) {
                err_msg = L("Line width too large");
                return false;
            }
            return true;
        };
        for (PrintObject *object : m_objects) {
            if (object->has_support_material()) {
                if (is_tree(object->config().support_type.value)) {
                    if (object->config().support_style == smsTreeOrganic ||
                        object->config().support_style == smsDefault) {
                        float extrusion_width = std::min(
                            support_material_flow(object).width(),
                            support_material_interface_flow(object).width());
                        if (object->config().tree_support_tip_diameter < extrusion_width - EPSILON)
                            return { L("Organic support tree tip diameter must not be smaller than support material extrusion width."), object, "tree_support_tip_diameter" };
                        if (object->config().tree_support_branch_diameter_organic < 2. * extrusion_width - EPSILON)
                            return { L("Organic support branch diameter must not be smaller than 2x support material extrusion width."), object, "tree_support_branch_diameter_organic" };
                        if (object->config().tree_support_branch_diameter_organic < object->config().tree_support_tip_diameter)
                            return { L("Organic support branch diameter must not be smaller than support tree tip diameter."), object, "tree_support_branch_diameter_organic" };
                    }
                }
            }
            double initial_layer_print_height = m_config.initial_layer_print_height.value;
            double first_layer_min_nozzle_diameter;
            if (object->has_raft()) {
                size_t first_layer_extruder = object->config().raft_layers == 1
                    ? object->config().support_interface_filament-1
                    : object->config().support_filament-1;
                first_layer_min_nozzle_diameter = (first_layer_extruder == size_t(-1)) ?
                    min_nozzle_diameter :
                    m_config.nozzle_diameter.get_at(first_layer_extruder);
            } else {
                first_layer_min_nozzle_diameter = min_nozzle_diameter;
            }
            if (initial_layer_print_height > first_layer_min_nozzle_diameter)
                return {L("Layer height cannot exceed nozzle diameter."), object, "initial_layer_print_height"};
            double layer_height = object->config().layer_height.value;
            if (layer_height > min_nozzle_diameter)
                return {L("Layer height cannot exceed nozzle diameter."), object, "layer_height"};
            std::string err_msg;
            if (!validate_extrusion_width(object->config(), "line_width", layer_height, err_msg))
                return {err_msg, object, "line_width"};
            for (const char *opt_key : { "inner_wall_line_width", "outer_wall_line_width" })
                for (const PrintRegion &region : object->all_regions())
                    if (!validate_extrusion_width(region.config(), opt_key, layer_height, err_msg))
                        return  {err_msg, object, opt_key};
            for (const PrintRegion &region : object->all_regions())
                if (region.config().sparse_infill_pattern == ipLockedZag)
                    for (const char *opt_key : { "skin_infill_line_width", "skeleton_infill_line_width" })
                        if (!validate_extrusion_width(region.config(), opt_key, layer_height, err_msg))
                            return {err_msg, object, opt_key};
            const bool allow_thin_bridge_width = object->config().thick_bridges && object->config().thick_internal_bridges;
            for (const PrintRegion &region : object->all_regions()) {
                const auto &bridge_width_opt = region.config().bridge_line_width;
                for (FlowRole bridge_role : { frPerimeter, frInfill, frSolidInfill, frTopSolidInfill }) {
                    const double nozzle_diameter = nozzle_diameter_for_filament(m_config, region.extruder(bridge_role), this->is_BBL_printer());
                    const double bridge_width    = bridge_width_opt.get_abs_value(nozzle_diameter);
                    if (bridge_width <= 0.)
                        continue;
                    if (bridge_width > nozzle_diameter) {
                        err_msg = L("Bridge line width must not exceed nozzle diameter");
                        return { err_msg, object, "bridge_line_width" };
                    }
                    if (!allow_thin_bridge_width && bridge_width < layer_height) {
                        err_msg = L("Line width too small");
                        return { err_msg, object, "bridge_line_width" };
                    }
                }
            }
        }
    }
"""

KEYS = {
    "spiral_mode",
    "initial_layer_print_height",
    "layer_height",
    "line_width",
    "support_line_width",
    "inner_wall_line_width",
    "outer_wall_line_width",
    "skin_infill_line_width",
    "skeleton_infill_line_width",
    "sparse_infill_pattern",
    "bridge_line_width",
    "thick_bridges",
    "thick_internal_bridges",
    "enable_support",
    "enforce_support_layers",
    "raft_layers",
    "support_type",
    "support_style",
    "tree_support_tip_diameter",
    "tree_support_branch_diameter_organic",
}
DEFINES = {"MAX_LINE_WIDTH_MULTIPLIER": "5"}
SUPPORT = [
    {"key": "enable_support", "op": "true"},
    {"key": "enforce_support_layers", "op": ">", "value": 0},
    {"key": "raft_layers", "op": ">", "value": 0},
]
MODEL_NOTE = (
    "Print::validate names spiral_mode in checks the panel does not judge – they need the model or the filaments, "
    "only warn, or take a form not read"
)


def read(block: str, hpp: str, flow: str = FLOW) -> tuple[list[dict], list[str]]:
    return object_checks(HEAD + block + TAIL, hpp, CONFIG_HEADER, flow, KEYS, DEFINES, ENUMS)


def test_bambu_studio_holds_layers_and_widths_to_the_presets_own_nozzle():
    checks, notes = read(BS_BLOCK, BS_HPP)
    assert checks == [
        {"kind": "layer_nozzle", "keys": ["initial_layer_print_height", "layer_height"], "nozzle": "primary"},
        {
            "kind": "object_line_width",
            "keys": ["line_width", "support_line_width", "inner_wall_line_width", "outer_wall_line_width"],
            "layer": "layer_height",
            "percent_of_used_nozzle": False,
            "times_nozzle": 2.5,
            "nozzle": "primary",
            "when": {"support_line_width": [SUPPORT]},
        },
    ]
    # What needs the model is printed, never read.
    assert notes == [MODEL_NOTE]


def test_orcaslicer_holds_them_to_a_nozzle_the_print_uses_and_reads_the_bridge_and_the_organic_tree():
    checks, notes = read(ORCA_BLOCK, ORCA_HPP)
    assert notes == [MODEL_NOTE]
    assert checks == [
        {"kind": "layer_nozzle", "keys": ["initial_layer_print_height", "layer_height"], "nozzle": "used"},
        {
            "kind": "object_line_width",
            "keys": [
                "line_width",
                "inner_wall_line_width",
                "outer_wall_line_width",
                "skin_infill_line_width",
                "skeleton_infill_line_width",
            ],
            "layer": "layer_height",
            "percent_of_used_nozzle": True,
            "times_nozzle": 5,
            "nozzle": "used",
            "when": {
                "skin_infill_line_width": [[{"key": "sparse_infill_pattern", "op": "in", "values": ["lockedzag"]}]],
                "skeleton_infill_line_width": [[{"key": "sparse_infill_pattern", "op": "in", "values": ["lockedzag"]}]],
            },
        },
        {
            "kind": "bridge_layer",
            "key": "bridge_line_width",
            "layer": "layer_height",
            "when": [[{"key": "thick_bridges", "op": "false"}, {"key": "thick_internal_bridges", "op": "false"}]],
        },
        {
            "kind": "organic_tree",
            "when": [
                SUPPORT,
                [{"key": "support_type", "op": "in", "values": ["tree(auto)", "tree(manual)"]}],
                [
                    {"key": "support_style", "op": "in", "values": ["organic"]},
                    {"key": "support_style", "op": "in", "values": ["default"]},
                ],
            ],
            "tip": "tree_support_tip_diameter",
            "branch": "tree_support_branch_diameter_organic",
            "width": ["support_line_width", "line_width"],
            "branch_times": 2,
        },
    ]


def test_a_width_checked_under_a_condition_not_read_is_printed():
    odd = BS_BLOCK.replace("object->has_support() || object->has_raft()", "object->has_conveyor()")
    checks, notes = read(odd, BS_HPP)
    assert [c["kind"] for c in checks] == ["layer_nozzle"]
    assert "Print::validate checks each object's line widths in a form not read" in notes
    # The refusal it guards is printed with what it names.
    assert any("support_line_width" in note and "does not judge" in note for note in notes)


def test_a_width_checked_twice_is_printed():
    twice = BS_BLOCK.replace(
        '{ "inner_wall_line_width", "outer_wall_line_width" }', '{ "inner_wall_line_width", "line_width" }'
    )
    checks, notes = read(twice, BS_HPP)
    assert [c["kind"] for c in checks] == ["layer_nozzle"]
    assert "Print::validate checks each object's line widths in a form not read" in notes


def test_a_layer_held_to_a_bound_not_read_is_printed():
    odd = BS_BLOCK.replace(
        "const double layer_height_nozzle_limit = (primary_diameter > EPSILON) ? primary_diameter : min_nozzle_diameter;",
        "const double layer_height_nozzle_limit = 0.8 * min_nozzle_diameter;",
    )
    checks, notes = read(odd, BS_HPP)
    assert "layer_nozzle" not in [c["kind"] for c in checks]
    assert "Print::validate holds layer_height to the nozzle in a form not read" in notes
    assert "Print::validate holds initial_layer_print_height to the nozzle in a form not read" in notes


def test_the_organic_tree_with_a_support_line_not_read_is_printed():
    flow = FLOW.replace("case frSupportMaterialInterface:\n", "")
    checks, notes = read(ORCA_BLOCK, ORCA_HPP, flow)
    assert "organic_tree" not in [c["kind"] for c in checks]
    assert "Print::validate checks the organic tree in a form not read" in notes
    assert any("tree_support_tip_diameter" in note for note in notes)


def test_a_bridge_in_another_form_is_printed():
    odd = ORCA_BLOCK.replace(
        "if (!allow_thin_bridge_width && bridge_width < layer_height)", "if (bridge_width < 0.5 * layer_height)"
    )
    checks, notes = read(odd, ORCA_HPP)
    assert "bridge_layer" not in [c["kind"] for c in checks]
    assert "Print::validate checks the bridge width in a form not read" in notes


def test_a_new_refusal_of_a_process_option_is_printed():
    """A check a later release adds, that the panel could judge, is not passed over."""
    added = BS_BLOCK.replace(
        "            std::string err_msg;\n",
        "            if (object->config().wall_loops > 9)\n"
        '                return {L("Too many walls"), object, "wall_loops"};\n'
        "            std::string err_msg;\n",
    )
    _, notes = object_checks(HEAD + added + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert any("wall_loops" in note for note in notes)


def test_a_refusal_naming_an_option_under_an_outer_condition_or_another_objects_config_is_printed():
    """An option named only by a condition above the innermost one, or through any object's configuration
    (``print_object.config()``), is still named."""
    added = BS_BLOCK.replace(
        "            std::string err_msg;\n",
        "            if (object->config().wall_loops > 9) {\n"
        "                if (object->model_object()->has_custom_layering())\n"
        '                    return {L("Too many walls with layering")};\n'
        "            }\n"
        "            if (print_object.config().top_shell_layers.value > 50)\n"
        '                return {L("Too many top shells")};\n'
        "            std::string err_msg;\n",
    )
    keys = KEYS | {"wall_loops", "top_shell_layers"}
    _, notes = object_checks(HEAD + added + TAIL, BS_HPP, CONFIG_HEADER, FLOW, keys, DEFINES, ENUMS)
    note = next(note for note in notes if note.startswith("Print::validate names"))
    assert "wall_loops" in note
    assert "top_shell_layers" in note


def test_a_check_after_a_continue_of_its_loop_is_not_read():
    """A skip before the checks makes them conditional on what it tests: not read as applying always."""
    skipped = BS_BLOCK.replace(
        "        for (PrintObject *object : m_objects) {\n",
        "        for (PrintObject *object : m_objects) {\n            if (object->config().spiral_mode) continue;\n",
    )
    checks, notes = read(skipped, BS_HPP)
    assert checks == []
    assert "Print::validate holds layer_height to the nozzle in a form not read" in notes
    assert "Print::validate checks each object's line widths in a form not read" in notes


def test_a_width_checked_under_an_else_is_not_read():
    """An ``else`` runs when its ``if`` does not hold: a width checked there is conditional, not read."""
    branched = BS_BLOCK.replace(
        '            if (!validate_extrusion_width(object->config(), "line_width", layer_height, err_msg))\n',
        "            if (object->config().spiral_mode) {\n"
        '            } else if (!validate_extrusion_width(object->config(), "line_width", layer_height, err_msg))\n',
    )
    assert branched != BS_BLOCK
    checks, notes = read(branched, BS_HPP)
    assert [c["kind"] for c in checks] == ["layer_nozzle"]
    assert "Print::validate checks each object's line widths in a form not read" in notes


# The shapes a later release may write a check in (review r6's probes). `LW` is Bambu Studio's line width check;
# `LOOP` the loop over the objects that holds every check.
LW = (
    '            if (!validate_extrusion_width(object->config(), "line_width", layer_height, err_msg))\n'
    '                return {err_msg, object, "line_width"};\n'
)
LOOP = "        for (PrintObject *object : m_objects) {\n"
REGION_WIDTHS = '            for (const char *opt_key : { "inner_wall_line_width", "outer_wall_line_width" })\n'
NESTED_LW = "    " + LW.replace("\n            ", "\n                ")
WIDTHS_UNREAD = "Print::validate checks each object's line widths in a form not read"
HEIGHT_UNREAD = "Print::validate holds layer_height to the nozzle in a form not read"
BRIDGE_UNREAD = "Print::validate checks the bridge width in a form not read"
ORGANIC_UNREAD = "Print::validate checks the organic tree in a form not read"
TIP = "                        if (object->config().tree_support_tip_diameter < extrusion_width - EPSILON)\n"


def _changed(block: str, old: str, new: str) -> str:
    assert block.count(old) == 1, old
    return block.replace(old, new)


CONDITIONED = {
    "an else if block, the check after a first statement": (
        BS_BLOCK,
        LW,
        "            if (object->config().spiral_mode) {\n"
        "            } else if (object->config().raft_layers > 0) {\n"
        '                err_msg = "";\n' + NESTED_LW + "            }\n",
        [WIDTHS_UNREAD],
    ),
    "a braced else, the check after a first statement": (
        BS_BLOCK,
        LW,
        "            if (object->config().spiral_mode) {\n"
        "            } else {\n"
        '                err_msg = "";\n' + NESTED_LW + "            }\n",
        [WIDTHS_UNREAD],
    ),
    "a braceless else heading a range for": (
        BS_BLOCK,
        REGION_WIDTHS,
        '            if (object->config().spiral_mode) err_msg = "";\n            else\n' + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "a braceless else heading a counted for": (
        BS_BLOCK,
        REGION_WIDTHS,
        '            if (object->config().spiral_mode) err_msg = "";\n'
        "            else for (int pass = 0; pass < 1; ++pass)\n" + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "an organic tip under an if of its own": (
        ORCA_BLOCK,
        "                        if (object->config().tree_support_tip_diameter < extrusion_width - EPSILON)\n",
        "                        if (object->config().wall_loops > 1)\n"
        "                        if (object->config().tree_support_tip_diameter < extrusion_width - EPSILON)\n",
        ["Print::validate checks the organic tree in a form not read"],
    ),
    "a switch": (
        BS_BLOCK,
        LW,
        "            switch (object->config().wall_loops) {\n            case 1:\n"
        + NESTED_LW
        + "                break;\n            }\n",
        [WIDTHS_UNREAD],
    ),
    "a break of the loop before the checks": (
        BS_BLOCK,
        LOOP,
        LOOP + "            if (object->config().spiral_mode) break;\n",
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "an else after a message holding a semicolon": (
        BS_BLOCK,
        REGION_WIDTHS,
        '            if (object->config().spiral_mode) err_msg = "spiral; no width";\n            else\n'
        + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "an else after a character literal": (
        BS_BLOCK,
        REGION_WIDTHS,
        "            if (object->config().spiral_mode) err_msg = ';';\n            else\n" + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "an else after a lambda": (
        BS_BLOCK,
        REGION_WIDTHS,
        "            if (object->config().spiral_mode)\n"
        '                std::for_each(walls.begin(), walls.end(), [&](int v) { err_msg = ""; (void) v; });\n'
        "            else\n" + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "an else after a try": (
        BS_BLOCK,
        REGION_WIDTHS,
        '            if (object->config().spiral_mode) try { err_msg = ""; } catch (...) { err_msg = "x"; }\n'
        "            else\n" + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "a return of no refusal in the loop before the checks": (
        BS_BLOCK,
        LOOP,
        LOOP + "            if (object->config().spiral_mode) return {};\n",
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of no refusal before the loop": (
        BS_BLOCK,
        LOOP,
        "        if (m_config.spiral_mode) return {std::string()};\n" + LOOP,
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of an empty message before the checks": (
        BS_BLOCK,
        LOOP,
        LOOP + '            if (object->config().spiral_mode) return "";\n',
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of an empty exception before the checks": (
        BS_BLOCK,
        LOOP,
        LOOP + "            if (object->config().spiral_mode) return StringObjectException();\n",
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of an empty message and its object": (
        BS_BLOCK,
        LOOP,
        LOOP + '            if (object->config().spiral_mode) return {"", nullptr};\n',
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of an empty message written as braces before a further field": (
        BS_BLOCK,
        LOOP,
        LOOP + "            if (object->config().spiral_mode) return {{}, nullptr};\n",
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a return of an empty message among three fields": (
        BS_BLOCK,
        LOOP,
        LOOP + '            if (object->config().spiral_mode) return { std::string(), nullptr, "" };\n',
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "a stop when there are no objects or under an option": (
        BS_BLOCK,
        LOOP,
        "        if (m_objects.empty() || m_config.spiral_mode) return {};\n" + LOOP,
        [HEIGHT_UNREAD, WIDTHS_UNREAD],
    ),
    "an organic tip under an else": (
        ORCA_BLOCK,
        TIP,
        "                        if (object->config().wall_loops > 1) {}\n                        else\n" + TIP,
        [ORGANIC_UNREAD],
    ),
    "an organic tip after a skip": (
        ORCA_BLOCK,
        TIP,
        "                        if (object->config().wall_loops > 1) continue;\n" + TIP,
        [ORGANIC_UNREAD],
    ),
    "a constexpr if": (
        BS_BLOCK,
        REGION_WIDTHS,
        "            if constexpr (sizeof(double) > 4)\n" + REGION_WIDTHS,
        [WIDTHS_UNREAD],
    ),
    "a layer height under an if": (
        BS_BLOCK,
        "            if (layer_height > layer_height_nozzle_limit)\n"
        '                return  {L("Layer height cannot exceed nozzle diameter"), object, "layer_height"};\n',
        "            if (object->config().wall_loops > 1) {\n"
        "            if (layer_height > layer_height_nozzle_limit)\n"
        '                return  {L("Layer height cannot exceed nozzle diameter"), object, "layer_height"};\n'
        "            }\n",
        [HEIGHT_UNREAD],
    ),
}


@pytest.mark.parametrize("shape", CONDITIONED)
def test_a_check_under_a_condition_the_data_does_not_carry_is_not_read(shape):
    """A check that runs only sometimes, for a reason its data cannot say, is printed and never read as always."""
    block, old, new, unread = CONDITIONED[shape]
    _, notes = read(_changed(block, old, new), ORCA_HPP if block is ORCA_BLOCK else BS_HPP)
    for note in unread:
        assert note in notes


def test_a_braceless_if_over_a_counted_for_carries_its_condition():
    """A braceless `if` governs the whole statement it heads – a counted `for` and what it holds – not only up to the
    first semicolon of the `for`'s header."""
    block = _changed(
        BS_BLOCK,
        REGION_WIDTHS,
        "            if (object->config().spiral_mode)\n            for (int pass = 0; pass < 1; ++pass)\n"
        + REGION_WIDTHS,
    )
    checks, _ = read(block, BS_HPP)
    widths = next(c for c in checks if c["kind"] == "object_line_width")
    assert widths["when"]["inner_wall_line_width"] == [[{"key": "spiral_mode", "op": "true"}]]


def test_a_refusal_in_a_check_read_is_still_named_beside_it():
    """The width check is read by the lines it is known by; a refusal added inside it is not the check's."""
    block = _changed(
        BS_BLOCK,
        "            if (extrusion_width_min == 0) {\n",
        '            if (config.opt_bool("wall_loops")) return false;\n            if (extrusion_width_min == 0) {\n',
    )
    _, notes = object_checks(HEAD + block + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert "wall_loops" in next(note for note in notes if note.startswith("Print::validate names"))


def test_a_bridge_under_an_if_or_after_its_objects_continue_is_not_read():
    """The bridge carries no condition: under a braceless `if`, or after a `continue` of the loop over the objects
    that holds its own loops, it is not read; its own skip of a 0 width is read with it."""
    under = _changed(
        ORCA_BLOCK,
        "                    if (!allow_thin_bridge_width && bridge_width < layer_height) {\n",
        "                    if (object->config().wall_loops > 1)\n"
        "                    if (!allow_thin_bridge_width && bridge_width < layer_height) {\n",
    )
    after = _changed(
        ORCA_BLOCK,
        "            const bool allow_thin_bridge_width",
        "            if (object->config().spiral_mode) continue;\n            const bool allow_thin_bridge_width",
    )
    for block in (under, after):
        checks, notes = read(block, ORCA_HPP)
        assert "bridge_layer" not in [c["kind"] for c in checks]
        assert BRIDGE_UNREAD in notes
    assert "bridge_layer" in [c["kind"] for c in read(ORCA_BLOCK, ORCA_HPP)[0]]


@pytest.mark.parametrize(
    "skip",
    [
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        "                if (region.config().wall_loops > 0) continue;\n"
        "            }\n",
        "            auto count = [&]() { int n = 0; for (int i = 0; i < 3; ++i) { if (i == 1) continue; ++n; } "
        "return n; };\n",
        "            switch (object->config().wall_loops) { case 0: break; }\n",
        "            do {\n                if (object->config().spiral_mode) continue;\n            } while (false);\n",
        "            do if (object->config().spiral_mode) continue; while (false);\n",
        "            auto none = [&]() -> StringObjectException { if (object->config().spiral_mode) return {}; "
        'return {L("x")}; };\n',
        "            auto none = [&]() noexcept -> StringObjectException { if (object->config().spiral_mode) "
        'return {}; return {L("x")}; };\n',
    ],
    ids=[
        "a nested loop's continue",
        "a lambda's own loop",
        "a switch's break",
        "a do loop's continue",
        "a braceless do loop's continue",
        "a lambda's own return of no refusal",
        "a noexcept lambda's own return of no refusal",
    ],
)
def test_a_skip_of_another_loop_leaves_the_checks_read(skip):
    """A `continue` or `break` that leaves a loop which ended before the checks, or a `return` that ends a lambda the
    checks are not in, is not theirs."""
    checks, notes = read(_changed(BS_BLOCK, LOOP, LOOP + skip), BS_HPP)
    assert [c["kind"] for c in checks] == ["layer_nozzle", "object_line_width"]
    assert WIDTHS_UNREAD not in notes and HEIGHT_UNREAD not in notes


def test_a_return_of_a_comma_expression_is_a_refusal():
    """`return ("", err);` returns `err`, a refusal: the checks after it run whenever the slice is not refused."""
    block = _changed(BS_BLOCK, LOOP, LOOP + '            if (object->config().spiral_mode) return ("", err);\n')
    checks, notes = read(block, BS_HPP)
    assert [c["kind"] for c in checks] == ["layer_nozzle", "object_line_width"]
    assert WIDTHS_UNREAD not in notes and HEIGHT_UNREAD not in notes


def test_a_return_when_there_are_no_objects_leaves_the_checks_read():
    """The checks stop when there are no objects; a slice has objects, so that stop is no condition of theirs."""
    checks, notes = read("    if (m_objects.empty())\n        return {std::string()};\n" + BS_BLOCK, BS_HPP)
    assert checks == read(BS_BLOCK, BS_HPP)[0]
    assert WIDTHS_UNREAD not in notes and HEIGHT_UNREAD not in notes


@pytest.mark.parametrize(
    "refusal",
    [
        "            const int walls = object->config().wall_loops;\n"
        '            if (walls > 9) return {L("Too many walls")};\n',
        "            if (object->config().wall_loops > 9) {\n"
        "            } else if (object->model_object()->has_custom_layering()) {\n"
        '                return {L("Layering needs many walls")};\n'
        "            }\n",
        '            if (m_default_object_config.wall_loops > 9) return {L("Too many walls")};\n',
        "            const PrintObjectConfig &ocfg = object->config();\n"
        '            if (ocfg.wall_loops > 9) return {L("Too many walls")};\n',
        "            if (object->config().wall_loops > 9) {\n"
        "            } else if (object->has_raft()) {\n"
        "            } else {\n"
        '                return {L("Layering needs many walls")};\n'
        "            }\n",
        "            const PrintRegionConfig &rc = m_default_region_config;\n"
        '            if (rc.wall_loops > 9) return {L("Too many walls")};\n',
        "            const bool two = object->config().spiral_mode && object->config().wall_loops > 3;\n"
        '            if (two) return {L("Two")};\n',
        "            const bool belt = m_config.belt_printer.value && object->config().wall_loops > 3;\n"
        '            if (belt) return {L("Belt")};\n',
        "            const bool one = m_objects.size() == 1 && object->config().wall_loops > 3;\n"
        '            if (one) return {L("One")};\n',
        "            const int walls = object->config().wall_loops;\n"
        "            const bool many = walls > 9;\n"
        '            if (many) return {L("Many")};\n',
        "            bool many = false;\n"
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        "                if (region.config().wall_loops > 9) many = true;\n"
        "            }\n"
        '            if (many) return {L("Many")};\n',
        "            bool many = false;\n"
        "            many |= object->config().wall_loops > 9;\n"
        '            if (many) return {L("Many")};\n',
        "            StringObjectException walls_err;\n"
        '            walls_err.string = object->config().wall_loops > 9 ? L("Many") : "";\n'
        "            if (!walls_err.string.empty()) return walls_err;\n",
        '            switch (object->config().wall_loops) { case 1: return {L("One")}; default: break; }\n',
        "            for (int i = 0; i < object->config().wall_loops; ++i)\n"
        '                if (i > 9) return {L("Many")};\n',
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        "                if (region.config().wall_loops < 9) continue;\n"
        '                return {L("Many walls")};\n'
        "            }\n",
        "            if (object->config().wall_loops > 9) return {};\n"
        '            if (object->has_raft()) return {L("Raft")};\n',
        '            if (object->config().wall_loops > 9) BOOST_LOG_TRIVIAL(info) << "many; walls";\n'
        '            else return {L("Few walls")};\n',
        '            if (object->has_raft()) return {L("Too many walls; reduce them"), object, "wall_loops"};\n',
        '            const bool many{object->config().wall_loops > 9};\n            if (many) return {L("Many")};\n',
        '            const bool many(object->config().wall_loops > 9);\n            if (many) return {L("Many")};\n',
        "            int many = 0;\n"
        "            for (const PrintRegion &region : object->all_regions())\n"
        "                if (region.config().wall_loops > 9) ++many;\n"
        '            if (many > 1) return {L("Many")};\n',
        "            int many = 0;\n"
        "            for (const PrintRegion &region : object->all_regions())\n"
        "                if (region.config().wall_loops > 9) many++;\n"
        '            if (many > 1) return {L("Many")};\n',
        "            std::vector<const PrintRegion*> bad;\n"
        "            for (const PrintRegion &region : object->all_regions())\n"
        "                if (region.config().wall_loops > 9) bad.push_back(&region);\n"
        '            if (!bad.empty()) return {L("Many")};\n',
        "            std::ostringstream why;\n"
        '            if (object->config().wall_loops > 9) why << "many walls";\n'
        "            if (!why.str().empty()) return {why.str()};\n",
        "            int counts[2] = {0, 0};\n"
        "            counts[0] = object->config().wall_loops;\n"
        '            if (counts[0] > 9) return {L("Many")};\n',
        "            const PrintObjectConfig &oc(object->config());\n"
        '            if (oc.wall_loops > 9) return {L("Many")};\n',
        '            auto &oc(object->config());\n            if (oc.wall_loops > 9) return {L("Many")};\n',
        "            auto too_many = [](const PrintObjectConfig &oc) { return oc.wall_loops > 9; };\n"
        '            if (too_many(object->config())) return {L("Many")};\n',
        "            auto [lo, hi] = std::minmax(object->config().wall_loops.value, 3);\n"
        '            if (hi > 9) return {L("Many")};\n',
        "            bool many = false;\n"
        "            { if (object->has_raft()) {} else many = object->config().wall_loops > 9; }\n"
        '            if (many) return {L("Many")};\n',
        "            int i = 0;\n"
        '            do { if (i > 9) return {L("Many")}; } while (++i < object->config().wall_loops);\n',
        "            int prev = 0;\n"
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        '                if (prev > 9) return {L("Many")};\n'
        "                prev = region.config().wall_loops;\n"
        "            }\n",
        "            int n = 0;\n"
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        '                if (n > 1) return {L("Many")};\n'
        "                if (region.config().wall_loops > 9) ++n;\n"
        "            }\n",
        "            const unsigned int many(object->config().wall_loops);\n"
        '            if (many > 9) return {L("Many")};\n',
        '            long long many{object->config().wall_loops};\n            if (many > 9) return {L("Many")};\n',
        "            bool many = false;\n"
        "            {\n"
        "                for (int many = 0; many < 3; ++many) {}\n"
        "                if (object->config().wall_loops > 9) many = true;\n"
        "            }\n"
        '            if (many) return {L("Many")};\n',
        "            bool many = false;\n"
        "            {\n"
        "                auto f = [](int many = 0) { return many; };\n"
        "                (void) f;\n"
        "                if (object->config().wall_loops > 9) many = true;\n"
        "            }\n"
        '            if (many) return {L("Many")};\n',
        "            bool flag = false;\n"
        "            bool *many = &flag;\n"
        "            {\n"
        "                *many = object->config().wall_loops > 9;\n"
        "            }\n"
        '            if (*many) return {L("Many")};\n',
        "            std::ostringstream why;\n"
        '            if (object->config().wall_loops > 9) { again: why << "many"; }\n'
        "            if (!why.str().empty()) return {why.str()};\n",
    ],
    ids=[
        "a local read from a configuration",
        "an else's condition",
        "the defaults",
        "a named configuration",
        "the last else of a chain",
        "a configuration named from the defaults",
        "a local of two reads",
        "a local whose first read is the printer's",
        "a local read after a comparison",
        "a local of a local",
        "a local set under a condition",
        "a compound assignment",
        "a member of a local",
        "a switch on the option",
        "a counted loop's header",
        "a skip before it",
        "a return of no refusal before it",
        "an else after a message holding a semicolon",
        "a message holding a semicolon",
        "a brace-initialised local",
        "a parenthesis-initialised local",
        "a counter stepped before",
        "a counter stepped after",
        "a list filled",
        "a stream written",
        "an element of a local",
        "a configuration named by direct initialisation",
        "a configuration named by auto direct initialisation",
        "a configuration that is a lambda's parameter",
        "a structured binding",
        "an assignment after an else in a block",
        "a do loop's while",
        "a write a loop carries to the next pass",
        "a counter a loop carries to the next pass",
        "a local of a type of two words",
        "a brace-initialised local of a type of two words",
        "a write past a for header's local of the same name",
        "a write past a lambda's parameter of the same name",
        "a write through a pointer",
        "a stream written after a label",
    ],
)
def test_a_refusal_naming_an_option_by_any_way_is_printed(refusal):
    """However a refusal reaches the option, it is named: in its own words; in anything it runs under – an `if` or an
    `else`'s `if` around it, the header of a loop or `switch` that holds it, the `if` of a skip before it; through any
    configuration – an object's, the defaults, a name given to one or declared of its type; or through a local, by each
    write of it – an assignment (through a pointer too), `++` / `--`, a member call that changes it, `<<`, a declaration
    of a type of one name that `unsigned`, `signed`, `long` or `short` may precede – and what that write runs under. A
    write is read after it, and before it in a loop that holds both; a `for` or `if` header's local, or a lambda's
    parameter given a default, is another local, only there. A message's semicolon ends nothing."""
    block = _changed(BS_BLOCK, "            std::string err_msg;\n", refusal + "            std::string err_msg;\n")
    _, notes = object_checks(HEAD + block + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert "wall_loops" in next(note for note in notes if note.startswith("Print::validate names"))


@pytest.mark.parametrize(
    "blocks",
    [
        "            { const int walls = object->config().wall_loops; (void) walls; }\n"
        "            { const int walls = 3;\n"
        '              if (walls > 9) return {L("Too many")}; }\n',
        "            { StringObjectException err;\n"
        '              err.string = object->config().wall_loops > 9 ? "x" : ""; (void) err; }\n'
        "            { StringObjectException err;\n"
        '              if (object->has_raft()) err.string = "y";\n'
        "              if (!err.string.empty()) return err; }\n",
        "            StringObjectException err;\n"
        "            { StringObjectException err;\n"
        '              err.string = object->config().wall_loops > 9 ? "x" : ""; (void) err; }\n'
        "            if (!err.string.empty()) return err;\n",
        "            for (const PrintRegion &region : object->all_regions()) {\n"
        "                std::string why;\n"
        "                if (!why.empty()) return {why};\n"
        '                why = region.config().wall_loops > 9 ? "x" : "";\n'
        "            }\n",
        "            bool many = false;\n"
        "            for (int many = object->config().wall_loops; many > 9; --many) {}\n"
        '            if (many) return {L("Many")};\n',
        "            bool many = false;\n"
        "            auto f = [&](int many = 0) { many = object->config().wall_loops; (void) many; };\n"
        "            (void) f;\n"
        '            if (many) return {L("Many")};\n',
        "            bool many = false;\n"
        "            if (int many = object->config().wall_loops; many > 9) {}\n"
        '            if (many) return {L("Many")};\n',
    ],
    ids=[
        "a declaration",
        "a write to a block's own local",
        "a write to an inner block's own local",
        "a write to a loop's own local, read before it",
        "a for header's own local",
        "a write to a lambda's own parameter",
        "an if header's own local",
    ],
)
def test_a_local_of_the_same_name_in_another_block_names_nothing(blocks):
    """A local goes out of scope with its block, and so does a write to it: the same name in another block, or in an
    outer one, is another value; so is a loop's own local on its next pass, and a `for` or `if` header's local or a
    lambda's parameter given a default."""
    block = _changed(BS_BLOCK, "            std::string err_msg;\n", blocks + "            std::string err_msg;\n")
    _, notes = object_checks(HEAD + block + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert not any("wall_loops" in note for note in notes)


@pytest.mark.parametrize(
    "refusal",
    [
        '            if (object->model_object()->has_custom_layering()) return {L("Custom layering needs more walls")};\n',
        '            if (object->model_object()->walls_count() > 9) return {L("Too many")};\n',
    ],
    ids=["a word of a message", "a longer name"],
)
def test_a_name_that_is_not_the_local_names_nothing(refusal):
    """A local's name met inside a message, or inside a longer name, is not the local: the refusal names nothing."""
    block = _changed(
        BS_BLOCK,
        "            std::string err_msg;\n",
        "            const int walls = object->config().wall_loops;\n"
        "            (void) walls;\n" + refusal + "            std::string err_msg;\n",
    )
    _, notes = object_checks(HEAD + block + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert not any("wall_loops" in note for note in notes)


@pytest.mark.parametrize(
    "refusal",
    [
        "            int flags = 1;\n"
        "            const int mask = flags << object->config().wall_loops;\n"
        "            (void) mask;\n"
        '            if (flags > 1) return {L("Flags")};\n',
        "            std::vector<int> seen;\n"
        "            if (object->config().wall_loops > 9) (void) seen.size();\n"
        '            if (!seen.empty()) return {L("Seen")};\n',
        "            int flags = 1;\n"
        "            const int mask = (int) flags << object->config().wall_loops;\n"
        "            (void) mask;\n"
        '            if (flags > 1) return {L("Flags")};\n',
        "            {\n"
        "            again: walls(object->config().wall_loops);\n"
        '            if (walls(1)) return {L("x")};\n'
        "            }\n",
    ],
    ids=[
        "a shift inside an expression",
        "a member call that changes nothing",
        "a shift after a cast",
        "a call after a label",
    ],
)
def test_a_read_that_writes_nothing_names_nothing(refusal):
    """A local read where nothing is written to it keeps what it had: a `<<` that starts no statement (after a cast's
    `)`, say), a member call that changes nothing, a call after a label."""
    block = _changed(BS_BLOCK, "            std::string err_msg;\n", refusal + "            std::string err_msg;\n")
    _, notes = object_checks(HEAD + block + TAIL, BS_HPP, CONFIG_HEADER, FLOW, KEYS | {"wall_loops"}, DEFINES, ENUMS)
    assert not any("wall_loops" in note for note in notes)


def test_a_character_literal_is_no_bracket_and_no_end():
    """A bracket or a semicolon written as a character is neither: brackets close and statements end past it."""
    text = "f(')', ';', '\\'', '\\x29') + g;"
    assert balanced(text, 1) == text.index(" + g")
    assert [s.text for s in statements("x = ';'; y = ')';")] == ["x = ';'", "y = ')'"]


def test_a_raw_string_and_a_digit_separator_are_read_as_written():
    """A string, a raw one among them, may hold a quote, a bracket, a comma, a semicolon and a comment's mark, and
    run on past a backslash-newline; a character literal may be of several characters; a digit separator, a hex
    number's among them, opens no literal: every scan of the source – comments, brackets, lists, statements – reads
    them as the compiler does."""
    src = 'void f()\n{\n    auto s = R"x(a)"; // b)x";\n    int n = 1\'000; // it\'s\n    if (n) {}\n}\n'
    stripped = strip_comments(src)
    assert 'R"x(a)"; // b)x"' in stripped
    assert "it's" not in stripped
    assert function_body(stripped, "void f()").strip().endswith("if (n) {}")
    assert balanced('(R"x(a)"; b)x")', 0) == len('(R"x(a)"; b)x")')
    assert split_top('R"x(a)", b)x", c') == ['R"x(a)", b)x"', "c"]
    assert split_top("\"a, b\", '(', c") == ['"a, b"', "'('", "c"]
    assert def_statements('def->tooltip = L("a)"); def->min = 1;') == ['def->tooltip = L("a)")', "def->min = 1"]
    assert strip_comments("int a = '//'; int b = 1; // c\n") == "int a = '//'; int b = 1; \n"
    assert strip_comments("int h = 0x1'F'FF; // it's\n") == "int h = 0x1'F'FF; \n"
    assert [s.text for s in statements('f("a\\\nb;c"); g();')] == ['f("a\\ b;c")', "g()"]


def test_a_missing_print_validate_is_printed():
    assert object_checks("", BS_HPP, CONFIG_HEADER, FLOW, KEYS, DEFINES, ENUMS) == (
        [],
        ["no Print::validate found: its checks not read"],
    )
