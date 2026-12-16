"""What the slicer's command line refuses besides each option's range, read from its sources.

Both command lines run ``PrintConfig::validate`` on every slice (``under_cli``
true) and exit on any message, so the Slice dialog judges what it refuses as it
judges a range: a number at or below which an option is refused (``validate_min``),
an option that refuses others' values when on (``requires``), a 100 % density's
patterns and the line widths against the nozzle. A check in any other form is
printed, never passed over. Read here from sources shaped as the slicers write
them; the regenerated data is held to the pinned sources by the reproducibility
check.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.services.process_overrides import REFUSED_KEYS
from scripts import extract_slicer_process_schema as extractor
from scripts.extract_slicer_process_schema import (
    Enumerators,
    enum_maps,
    full_density_fix,
    plugin_keys,
    server_refused_keys,
    validate_checks,
)

KEYS = {
    "layer_height",
    "wall_loops",
    "periodic_modifier_apply_layers",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "top_surface_pattern",
    "spiral_mode",
    "enable_support",
    "top_shell_layers",
    "outer_wall_line_width",
    "line_width",
    "bridge_line_width",
    "bridge_flow",
}
SCHEMA = {
    "outer_wall_line_width": {"type": "coFloatOrPercent"},
    "line_width": {"type": "coFloatOrPercent"},
    "bridge_line_width": {"type": "coFloatOrPercent"},
}

HEAD = "std::map<std::string, std::string> validate(const FullPrintConfig &cfg, bool under_cli)\n{\n"
TAIL = """
    for (const std::string &opt_key : cfg.keys()) {
        const ConfigOption *opt = cfg.optptr(opt_key);
        const ConfigOptionDef *optdef = print_config_def.get(opt_key);
        if (opt->is_vector()) { error_message.emplace(opt_key, "range"); }
    }
    return error_message;
}
"""

LAYER_HEIGHT = """
    if (cfg.get_abs_value("layer_height") <= 0) {
        error_message.emplace("layer_height", L("invalid value ") + std::to_string(cfg.layer_height));
    }
    else if (fabs(fmod(cfg.get_abs_value("layer_height"), SCALING_FACTOR)) > 1e-4) {
        error_message.emplace("layer_height", L("invalid value ") + std::to_string(cfg.layer_height));
    }
"""

SINGLE = """
    if (cfg.wall_loops < 0) {
        error_message.emplace("wall_loops", L("invalid value ") + std::to_string(cfg.wall_loops));
    }
    if (cfg.periodic_modifier_apply_layers < 1)
        error_message.emplace("periodic_modifier_apply_layers", L("invalid value"));
    if (cfg.bridge_flow <= 0)
        error_message.emplace("bridge_flow", L("invalid value"));
"""

ENUM_SELF = """
    if (!print_config_def.get("sparse_infill_pattern")->has_enum_value(cfg.sparse_infill_pattern.serialize())) {
        error_message.emplace("sparse_infill_pattern", L("invalid value"));
    }
"""

FULL_DENSITY = """
    if (fabs(cfg.sparse_infill_density.value - 100.) < EPSILON &&
        ! print_config_def.get("top_surface_pattern")->has_enum_value(cfg.sparse_infill_pattern.serialize())) {
        error_message.emplace("sparse_infill_pattern", cfg.sparse_infill_pattern.serialize());
    }
"""

SPIRAL = """
    if (cfg.spiral_mode && under_cli) {
        if (cfg.wall_loops != 1) {
            error_message.emplace("wall_loops", L("invalid value"));
        }
        if (cfg.sparse_infill_density > 0) {
            error_message.emplace("sparse_infill_density", L("invalid value"));
        }
        if (cfg.top_shell_layers > 0)
            error_message.emplace("top_shell_layers", L("invalid value"));
        if (cfg.enable_support) {
            error_message.emplace("enable_support", L("invalid value"));
        }
    }
"""

WIDTHS_BS = """
    {
        double max_nozzle_diameter = 0.;
        for (double dmr : cfg.nozzle_diameter.values)
            max_nozzle_diameter = std::max(max_nozzle_diameter, dmr);
        const char *widths[] = { "outer_wall_line_width", "line_width" };
        for (size_t i = 0; i < sizeof(widths) / sizeof(widths[i]); ++ i) {
            std::string key(widths[i]);
            if (cfg.get_abs_value(key) > 2.5 * max_nozzle_diameter) {
                error_message.emplace(key, L("too large line width ") + std::to_string(cfg.get_abs_value(key)));
            }
        }
    }
"""

WIDTHS_ORCA = """
    {
        double max_nozzle_diameter = 0.;
        double min_nozzle_diameter = 1000.;
        for (double dmr : cfg.nozzle_diameter.values) {
            max_nozzle_diameter = std::max(max_nozzle_diameter, dmr);
            min_nozzle_diameter = std::min(min_nozzle_diameter, dmr);
        }
        const char *widths[] = { "outer_wall_line_width", "line_width", "bridge_line_width" };
        for (size_t i = 0; i < sizeof(widths) / sizeof(widths[i]); ++ i) {
            std::string key(widths[i]);
            double allowed_max = (key == "bridge_line_width") ? min_nozzle_diameter : MAX_LINE_WIDTH_MULTIPLIER * max_nozzle_diameter;
            if (cfg.get_abs_value(key, max_nozzle_diameter) > allowed_max) {
                error_message.emplace(key, L("too large line width "));
            }
        }
    }
"""

BS_DEFINES = {"SCALING_FACTOR": "0.00001"}
ORCA_DEFINES = {"SCALING_FACTOR": "0.000001", "MAX_LINE_WIDTH_MULTIPLIER": "5"}


def checks(*blocks: str, defines: dict[str, str] | None = None):
    return validate_checks(HEAD + "".join(blocks) + TAIL, KEYS, defines or BS_DEFINES, SCHEMA)


def test_a_number_an_option_may_not_reach_is_read_with_its_edge():
    single, combined, notes = checks(LAYER_HEIGHT, SINGLE)
    assert notes == []
    assert combined == []
    assert single == {
        "layer_height": {"value": 0, "exclusive": True},
        "wall_loops": {"value": 0, "exclusive": False},
        "periodic_modifier_apply_layers": {"value": 1, "exclusive": False},
        "bridge_flow": {"value": 0, "exclusive": True},
    }


def test_a_check_that_can_never_hold_refuses_nothing():
    """`fmod` by a factor below its threshold is never above it: Bambu Studio's 1e-5, OrcaSlicer's 1e-6."""
    for defines in (BS_DEFINES, ORCA_DEFINES):
        _, _, notes = checks(LAYER_HEIGHT, defines=defines)
        assert notes == [], defines


def test_a_check_that_could_hold_is_printed():
    _, _, notes = checks(LAYER_HEIGHT, defines={"SCALING_FACTOR": "0.001"})
    assert notes == ["validate checks layer_height in a form not read"]


def test_an_options_own_enum_check_is_the_panels_form_check():
    single, combined, notes = checks(ENUM_SELF)
    assert (single, combined, notes) == ({}, [], [])


def test_an_option_that_refuses_others_when_on_is_read():
    _, combined, notes = checks(SPIRAL)
    assert notes == []
    assert combined == [
        {
            "kind": "requires",
            "when": "spiral_mode",
            "refuses": [
                {"key": "wall_loops", "op": "!=", "value": 1},
                {"key": "sparse_infill_density", "op": ">", "value": 0},
                {"key": "top_shell_layers", "op": ">", "value": 0},
                {"key": "enable_support", "op": "true"},
            ],
        }
    ]


def test_a_requirement_in_another_form_is_printed():
    odd = SPIRAL.replace("if (cfg.wall_loops != 1)", "if (cfg.wall_loops != cfg.top_shell_layers)")
    _, combined, notes = checks(odd)
    assert combined == []
    assert len(notes) == 1 and "spiral_mode" in notes[0] and "wall_loops" in notes[0], notes


def test_a_full_density_and_its_patterns_are_read():
    _, combined, notes = checks(FULL_DENSITY)
    assert notes == []
    assert combined == [
        {
            "kind": "full_density_pattern",
            "density": "sparse_infill_density",
            "at": 100,
            "patterns_of": "top_surface_pattern",
            "pattern": "sparse_infill_pattern",
        }
    ]


def test_bambu_studios_line_widths_are_amounts_against_the_largest_nozzle():
    _, combined, notes = checks(WIDTHS_BS)
    assert combined == [
        {
            "kind": "line_width",
            "keys": ["outer_wall_line_width", "line_width"],
            "times_largest_nozzle": 2.5,
            "percent_of_largest_nozzle": False,
        }
    ]
    # A percent width is read by Bambu Studio's `get_abs_value(key)` as its number: said, not guessed.
    assert notes == [
        "validate reads the line widths outer_wall_line_width, line_width as amounts, which may be percents"
    ]


def test_orcaslicers_line_widths_hold_the_bridge_to_the_smallest_nozzle():
    _, combined, notes = checks(WIDTHS_ORCA, defines=ORCA_DEFINES)
    assert notes == []
    assert combined == [
        {
            "kind": "line_width",
            "keys": ["outer_wall_line_width", "line_width", "bridge_line_width"],
            "times_largest_nozzle": 5,
            "smallest_nozzle": ["bridge_line_width"],
            "percent_of_largest_nozzle": True,
        }
    ]


def test_widths_against_a_factor_not_named_are_printed():
    _, combined, notes = checks(WIDTHS_ORCA, defines=BS_DEFINES)
    assert combined == []
    assert "validate checks the line widths in a form not read" in notes


def test_a_process_option_checked_in_another_form_is_printed():
    odd = """
    if (cfg.wall_loops > 3 && cfg.enable_support)
        error_message.emplace("wall_loops", L("too many"));
"""
    _, _, notes = checks(odd)
    assert notes == ["validate checks enable_support, wall_loops in a form not read"]


CHECK_TOP = (
    "        if (cfg.top_shell_layers < 2)\n"
    '            error_message.emplace("top_shell_layers", L("invalid value"));\n'
)


def _in_lambda(head: str) -> str:
    return f"\n    auto check = {head} {{\n" + CHECK_TOP + "    };\n    if (cfg.wall_loops > 5) check();\n"


GOVERNS_MORE = {
    "a check after a throw": (
        "    if (cfg.wall_loops > 5)\n        throw 1;\n" + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a check after a goto": (
        "    if (cfg.wall_loops > 5)\n        goto done;\n" + CHECK_TOP + "done:\n",
        "top_shell_layers, wall_loops",
    ),
    "a check after a call that throws": (
        '    if (cfg.wall_loops > 5)\n        throw_error("x");\n' + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a check after a call that exits": (
        "    if (cfg.wall_loops > 5)\n        std::exit(1);\n" + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a check after a call that aborts": (
        "    if (cfg.wall_loops > 5)\n        std::abort();\n" + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a bound over another check": (
        """
    if (cfg.wall_loops < 0) {
        error_message.emplace("wall_loops", L("invalid value"));
        if (cfg.top_shell_layers < 2)
            error_message.emplace("top_shell_layers", L("invalid value"));
    }
""",
        "top_shell_layers, wall_loops",
    ),
    "a braceless bound over a loop": (
        """
    if (cfg.wall_loops < 0)
        for (int i = 0; i < 1; ++i)
            if (cfg.top_shell_layers < 2)
                error_message.emplace("top_shell_layers", L("invalid value"));
""",
        "top_shell_layers, wall_loops",
    ),
    "a chain that ends in a plain else": (
        """
    if (cfg.wall_loops < 0)
        error_message.emplace("wall_loops", L("invalid value"));
    else if (cfg.top_shell_layers < 2)
        error_message.emplace("top_shell_layers", L("invalid value"));
    else
        error_message.emplace("bridge_flow", L("invalid value"));
""",
        "top_shell_layers, wall_loops",
    ),
    "an enum check over another check": (
        ENUM_SELF.replace(
            '        error_message.emplace("sparse_infill_pattern", L("invalid value"));\n',
            '        error_message.emplace("sparse_infill_pattern", L("invalid value"));\n'
            '        if (cfg.wall_loops < 0) error_message.emplace("wall_loops", L("invalid value"));\n',
        ),
        "sparse_infill_pattern, wall_loops",
    ),
    "a requirement over another check": (
        SPIRAL.replace(
            '            error_message.emplace("wall_loops", L("invalid value"));\n',
            '            error_message.emplace("wall_loops", L("invalid value"));\n'
            "            if (cfg.top_shell_layers < 2)\n"
            '                error_message.emplace("top_shell_layers", L("invalid value"));\n',
        ),
        "enable_support, sparse_infill_density, spiral_mode, top_shell_layers, wall_loops",
    ),
    "a full density over another check": (
        FULL_DENSITY.replace(
            '        error_message.emplace("sparse_infill_pattern", cfg.sparse_infill_pattern.serialize());\n',
            '        error_message.emplace("sparse_infill_pattern", cfg.sparse_infill_pattern.serialize());\n'
            '        if (cfg.wall_loops < 0) error_message.emplace("wall_loops", L("invalid value"));\n',
        ),
        "sparse_infill_density, sparse_infill_pattern, top_surface_pattern, wall_loops",
    ),
    "an else if after a link that does not refuse": (
        """
    if (cfg.wall_loops > 5)
        BOOST_LOG_TRIVIAL(warning) << "many walls";
    else if (cfg.top_shell_layers < 2)
        error_message.emplace("top_shell_layers", L("invalid value"));
""",
        "top_shell_layers, wall_loops",
    ),
    "an else if after an empty link": (
        """
    if (cfg.wall_loops > 5) {
    } else if (cfg.top_shell_layers < 2) {
        error_message.emplace("top_shell_layers", L("invalid value"));
    }
""",
        "top_shell_layers, wall_loops",
    ),
    "a check after an early return": (
        "\n    if (cfg.wall_loops > 5)\n        return error_message;\n" + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a check in a lambda": (_in_lambda("[&]()"), "top_shell_layers, wall_loops"),
    "a check in a noexcept lambda": (_in_lambda("[&]() noexcept"), "top_shell_layers, wall_loops"),
    "a check in a lambda whose parameter has a default": (
        _in_lambda("[&](int n = int(1))"),
        "top_shell_layers, wall_loops",
    ),
    "a check in a loop": (
        "\n    for (int i = 0; i < cfg.wall_loops; ++i)\n" + CHECK_TOP,
        "top_shell_layers, wall_loops",
    ),
    "a check in a plain else": (
        "\n    if (cfg.wall_loops > 5) {\n    } else {\n" + CHECK_TOP + "    }\n",
        "top_shell_layers, wall_loops",
    ),
    "a check in a switch": (
        "\n    switch (cfg.wall_loops.value) {\n    case 1:\n"
        + CHECK_TOP
        + "        break;\n    default: break;\n    }\n",
        "top_shell_layers, wall_loops",
    ),
    "a check in a do loop": (
        "\n    do {\n" + CHECK_TOP + "    } while (cfg.wall_loops > 5);\n",
        "top_shell_layers, wall_loops",
    ),
    "a check in a try": ("\n    try {\n" + CHECK_TOP + "    } catch (...) {}\n", "top_shell_layers"),
    "a check whose refusal is under another key": (
        """
    if (cfg.top_shell_layers < 2)
        error_message.emplace("wall_loops", L("invalid value"));
""",
        "top_shell_layers",
    ),
    "a requirement whose check has an else": (
        """
    if (cfg.spiral_mode && under_cli) {
        if (cfg.wall_loops != 1)
            error_message.emplace("wall_loops", L("invalid value"));
        else
            error_message.emplace("top_shell_layers", L("invalid value"));
    }
""",
        "spiral_mode, wall_loops",
    ),
}


@pytest.mark.parametrize("shape", GOVERNS_MORE)
def test_a_check_that_governs_more_or_runs_under_another_is_printed(shape):
    """A check is read only when it refuses by its own condition alone and its `if` governs nothing but its refusal:
    one inside another check, a loop, a `switch`, a `try`, a lambda or a plain `else`; after an exit (a `return`, a
    `throw`, a `goto`, a call that does not return) or after a link that may not refuse; in a chain that ends in a
    plain `else`; or over another check, is printed – never read as applying always."""
    block, names = GOVERNS_MORE[shape]
    assert block not in (ENUM_SELF, SPIRAL, FULL_DENSITY)
    single, combined, notes = checks(block)
    assert (single, combined) == ({}, [])
    assert notes == [f"validate checks {names} in a form not read"]


def test_an_else_if_chain_of_refusals_is_read_link_by_link():
    """An `else if` refuses when the checks before it do not, and those refuse anyway: each link is read as its own."""
    single, _, notes = checks(
        """
    if (cfg.wall_loops < 0)
        error_message.emplace("wall_loops", L("invalid value"));
    else if (cfg.top_shell_layers < 2)
        error_message.emplace("top_shell_layers", L("invalid value"));
"""
    )
    assert notes == []
    assert single == {
        "wall_loops": {"value": 0, "exclusive": False},
        "top_shell_layers": {"value": 2, "exclusive": False},
    }


def test_a_check_in_a_plain_block_is_read_as_one_of_the_body():
    """A plain block (`{ … }` that nothing heads) runs whenever the function does: its checks read as the body's."""
    assert checks("    {\n" + SINGLE + "    }\n") == checks(SINGLE)


TAKEN_BACK = "validate changes its messages other than by adding one: none of its checks read"


@pytest.mark.parametrize(
    "change",
    [
        '    if (cfg.wall_loops > 5)\n        error_message.erase("top_shell_layers");\n',
        "    if (cfg.wall_loops > 5)\n        error_message.clear();\n",
        "    if (cfg.wall_loops > 5)\n        error_message = {};\n",
        '    if (cfg.wall_loops > 5)\n        error_message["top_shell_layers"] = "";\n',
        "    auto &messages = error_message;\n    if (cfg.wall_loops > 5)\n        messages.clear();\n",
    ],
    ids=["an erase", "a clear", "an assignment", "a subscript", "a name given to the messages"],
)
def test_messages_that_may_be_taken_back_leave_no_check_read(change):
    """A message may be taken back by a later statement: then no check refuses by its own condition alone, and none
    is read – each is printed."""
    single, combined, notes = checks(CHECK_TOP + change)
    assert (single, combined) == ({}, [])
    assert notes == [TAKEN_BACK, "validate checks top_shell_layers, wall_loops in a form not read"]


def test_a_check_through_another_name_of_the_configuration_is_printed():
    """A check that reads the configuration by another name is not read, and its option is printed."""
    alias = (
        "    const auto &c = cfg;\n"
        "    if (c.top_shell_layers < 2)\n"
        '        error_message.emplace("top_shell_layers", L("x"));\n'
    )
    assert checks(alias) == ({}, [], ["validate checks top_shell_layers in a form not read"])


def test_a_name_inside_a_message_is_not_printed():
    """What is left is read in the code: an option named inside a message is no check of it."""
    assert checks('    BOOST_LOG_TRIVIAL(warning) << "see cfg.wall_loops";\n')[2] == []


@pytest.mark.parametrize(
    "before",
    ["    if (cfg.wall_loops > 9)\n", "    if (cfg.wall_loops > 9) return error_message;\n"],
    ids=["under a condition", "after an exit"],
)
def test_line_widths_under_a_condition_or_after_an_exit_are_printed(before):
    """The line widths are read only as a block of the body itself, before its first exit."""
    _, combined, notes = checks(before + WIDTHS_BS)
    assert combined == []
    assert "validate checks the line widths in a form not read" in notes
    assert "validate checks line_width, outer_wall_line_width, wall_loops in a form not read" in notes


def test_line_widths_at_the_bodys_own_level_are_printed():
    """Line widths written at the body's own level, in no block of their own, are printed – never a failure."""
    flat = WIDTHS_BS.replace("\n    {\n", "\n", 1).rsplit("    }\n", 1)[0]
    assert flat != WIDTHS_BS
    _, combined, notes = checks(flat)
    assert combined == []
    assert "validate checks the line widths in a form not read" in notes


def test_a_range_loop_or_line_widths_that_name_another_option_are_printed():
    """The range loop is read only while it names no process option, the line widths only while their block names
    none but the widths."""
    tail = TAIL.replace("if (opt->is_vector())", "if (opt->is_vector() || cfg.wall_loops > 9)")
    assert tail != TAIL
    _, _, notes = validate_checks(HEAD + tail, KEYS, BS_DEFINES, SCHEMA)
    assert notes == ["validate checks wall_loops in a form not read"]
    quoted = TAIL.replace("if (opt->is_vector())", 'if (opt->is_vector() || opt_key == "wall_loops")')
    assert quoted != TAIL
    _, _, notes = validate_checks(HEAD + quoted, KEYS, BS_DEFINES, SCHEMA)
    assert notes == ["validate checks wall_loops in a form not read"]
    widths = WIDTHS_BS.replace(
        "        const char *widths[]", "        if (cfg.wall_loops > 9) return;\n        const char *widths[]"
    )
    assert widths != WIDTHS_BS
    _, combined, notes = checks(widths)
    assert combined == []
    assert "validate checks the line widths in a form not read" in notes
    assert "validate checks line_width, outer_wall_line_width, wall_loops in a form not read" in notes


def test_a_missing_validate_is_printed():
    assert validate_checks("void other() {}", KEYS, BS_DEFINES, SCHEMA) == (
        {},
        [],
        ["no validate(const FullPrintConfig&) found: its checks not read"],
    )


MANIPULATION = """
void ConfigManipulation::update_print_fff_config(DynamicPrintConfig* config, const bool is_global_config)
{
    if (config->option<ConfigOptionPercent>("sparse_infill_density")->value == 100) {
        std::string sparse_infill_pattern = config->option<ConfigOptionEnum<InfillPattern>>("sparse_infill_pattern")->serialize();
        if (!correct_100p_fill) {
            DynamicPrintConfig new_conf = *config;
            if (is_object_config || answer == wxID_YES) {
                new_conf.set_key_value("sparse_infill_pattern", new ConfigOptionEnum<InfillPattern>(ipRectilinear));
            }
        }
    }
}
"""
INFILL = """
static t_config_enum_values s_keys_map_InfillPattern {
    { "concentric", ipConcentric }, { "zig-zag", ipRectilinear }, { "grid", ipGrid }
};
"""
FULL = {
    "kind": "full_density_pattern",
    "density": "sparse_infill_density",
    "at": 100,
    "patterns_of": "top_surface_pattern",
    "pattern": "sparse_infill_pattern",
}


def test_the_pattern_bambu_studios_tab_switches_to_is_read():
    assert full_density_fix(MANIPULATION, Enumerators(enum_maps(INFILL)), FULL) == "zig-zag"


def test_a_tab_that_switches_to_nothing_offers_no_fix():
    plain = MANIPULATION.replace(
        'new_conf.set_key_value("sparse_infill_pattern", new ConfigOptionEnum<InfillPattern>(ipRectilinear));', ""
    )
    assert full_density_fix(plain, Enumerators(enum_maps(INFILL)), FULL) is None


PLUGINS = """
    def = this->add("slicing_pipeline_plugin", coString);
    def->label = L("Slicing pipeline plugin");
    def->gui_type = ConfigOptionDef::GUIType::plugin_slicing_pipeline;

    for (const char *opt_key : { "print_plugin_config_overrides", "printer_plugin_config_overrides" }) {
        def = this->add(opt_key, coString);
        def->plugin_type = "config";
    }

    def = this->add("wall_loops", coInt);
    def->label = L("Wall loops");

    def = this->add("plugins", coStrings);
    def->label = L("Plugins");
"""


def test_every_option_that_names_a_plugin_is_found():
    assert plugin_keys(PLUGINS) == {
        "slicing_pipeline_plugin",
        "print_plugin_config_overrides",
        "printer_plugin_config_overrides",
        "plugins",
    }


def test_a_plugin_option_defined_by_a_name_not_read_stops_the_extractor():
    odd = 'def = this->add(name_of(i), coString);\n    def->plugin_type = "config";\n'
    with pytest.raises(SystemExit, match="a plugin option is defined by a name not read"):
        plugin_keys(odd)


def test_the_extractor_reads_the_servers_own_refused_keys():
    assert server_refused_keys() == REFUSED_KEYS


def test_a_plugin_key_the_server_does_not_refuse_stops_the_extractor(tmp_path: Path, monkeypatch):
    """A regeneration that finds a new plugin option fails until the server refuses it too."""
    (tmp_path / "src/libslic3r").mkdir(parents=True)
    (tmp_path / "src/libslic3r/PrintConfig.cpp").write_text(
        "void PrintConfigDef::init_fff_params()\n{\n    ConfigOptionDef* def;\n"
        '    def = this->add("new_plugin_hook", coString);\n'
        "    def->gui_type = ConfigOptionDef::GUIType::plugin_hook;\n}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(extractor, "server_refused_keys", lambda: frozenset())
    with pytest.raises(SystemExit, match="new_plugin_hook"):
        extractor.extract(tmp_path)
