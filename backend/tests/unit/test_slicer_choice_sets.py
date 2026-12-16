"""The Slice dialog offers a field's choices as the slicer's own tab narrows them.

``scripts/extract_slicer_process_schema.choice_sets`` reads every field
``TabPrint::toggle_options`` narrows by another setting, in the two forms the
slicers write: one of two lists picked by a condition (``auto& set = cond ? a :
b``) and every choice but one, offered only by a condition (``if (… == "v" &&
!flag) continue;``). A condition is read only when it names settings and facts
the panel holds; any other condition, or any other form, is printed for review
and never turned into a rule the panel would follow. The pinned slicer sources
exercise only the readable cases, so the refusals are pinned here on blocks
shaped like OrcaSlicer 2.5.4's.
"""

from __future__ import annotations

from scripts.extract_slicer_process_schema import HELD, Enumerators, choice_sets, enum_maps

PRINT_CONFIG = """
static t_config_enum_values s_keys_map_SupportType {
    { "normal(auto)", stNormalAuto }, { "tree(auto)", stTreeAuto },
    { "normal(manual)", stNormal }, { "tree(manual)", stTree }
};
static t_config_enum_values s_keys_map_SupportMaterialStyle {
    { "default", smsDefault }, { "grid", smsGrid }, { "snug", smsSnug },
    { "tree_slim", smsTreeSlim }, { "tree_strong", smsTreeStrong },
    { "tree_hybrid", smsTreeHybrid }, { "organic", smsTreeOrganic }
};
static const t_config_enum_values s_keys_map_BrimType = {
    {"no_brim", btNoBrim}, {"outer_only", btOuterOnly}, {"leading_edge_only", btLeadingEdgeOnly}
};
static t_config_enum_values s_keys_map_WipeTowerWallType {
    { "rectangle", wtwRectangle }, { "cone", wtwCone }, { "rib", wtwRib }
};
"""

CONFIG_HEADER = """
inline bool is_tree(SupportType stype)
{
    return std::set<SupportType>{stTreeAuto, stTree}.count(stype) != 0;
};
"""

DEFS = {"brim_type": {"enum_values": ["no_brim", "outer_only", "leading_edge_only"]}}

# What the extractor holds: the bundle's facts and the Bambu Lab machine facts it checked.
HELD_HERE = {**HELD, "is_belt_printer": "false"}

SUPPORT_STYLE = """
    Field *field = m_active_page->get_field("support_style");
    auto   support_type = m_config->opt_enum<SupportType>("support_type");
    if (auto choice = dynamic_cast<Choice*>(field)) {
        std::vector<int> enum_set_normal = {smsDefault, smsGrid, smsSnug };
        std::vector<int> enum_set_tree   = { smsDefault, smsTreeSlim, smsTreeStrong, smsTreeHybrid, smsTreeOrganic };
        auto &           set             = %s ? enum_set_tree : enum_set_normal;
    }
"""

WIPE_TOWER_WALL = """
    field = m_active_page->get_field("wipe_tower_wall_type");
    if (auto choice = dynamic_cast<Choice*>(field)) {
        std::vector<int> enum_set_bbl      = {wtwRectangle, wtwRib};
        std::vector<int> enum_set_none_bbl = {wtwRectangle, wtwCone, wtwRib};
        auto &set = m_config_manipulation.get_is_BBL_Printer() ? enum_set_bbl : enum_set_none_bbl;
    }
"""

BRIM_TYPE = """
    field = m_active_page->get_field("brim_type");
    if (auto choice = dynamic_cast<Choice *>(field)) {
        bool is_belt_printer = false;
        if (m_preset_bundle) {
            const auto *belt_opt = m_preset_bundle->printers.get_edited_preset().config.option<ConfigOptionBool>(%s);
            if (belt_opt)
                is_belt_printer = belt_opt->value;
        }
        const auto  current = m_config->opt_enum<BrimType>("brim_type");
        const bool  offer_leading_edge = %s;
        for (size_t i = 0; i < def->enum_values.size(); ++ i) {
            if (def->enum_values[i] == "leading_edge_only" && ! offer_leading_edge)
                continue;
        }
    }
"""


def read(*blocks: str) -> tuple[list[dict], list[str]]:
    tab = "void TabPrint::toggle_options()\n{\n" + "".join(blocks) + "}\n"
    return choice_sets(tab, CONFIG_HEADER, Enumerators(enum_maps(PRINT_CONFIG)), DEFS, HELD_HERE)


def test_a_list_picked_by_a_setting_is_read():
    choices, notes = read(SUPPORT_STYLE % "is_tree(support_type)")
    assert notes == []
    assert choices == [
        {
            "field": "support_style",
            # As the committed rules carry it: the helper expanded, its argument read from the setting.
            "if": '(((config->opt_enum<SupportType>("support_type")) == "tree(auto)"'
            ' || (config->opt_enum<SupportType>("support_type")) == "tree(manual)"))',
            "then": ["default", "tree_slim", "tree_strong", "tree_hybrid", "organic"],
            "else": ["default", "grid", "snug"],
        }
    ]


def test_a_list_picked_by_a_held_fact_is_read():
    choices, notes = read(WIPE_TOWER_WALL)
    assert notes == []
    assert choices == [
        {
            "field": "wipe_tower_wall_type",
            "if": "is_BBL_Printer",
            "then": ["rectangle", "rib"],
            "else": ["rectangle", "cone", "rib"],
        }
    ]


def test_a_list_picked_by_what_the_panel_cannot_know_is_printed():
    for cond in ("m_extruder_count > 1", 'wxGetApp().app_config->get_bool("tree")', "is_tree(support_type) && dual"):
        choices, notes = read(SUPPORT_STYLE % cond)
        assert choices == [], cond
        assert len(notes) == 1 and "support_style" in notes[0] and "not read" in notes[0], (cond, notes)


def test_a_choice_left_out_but_for_a_held_printer_fact_is_read():
    choices, notes = read(BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly"))
    assert notes == []
    assert choices == [
        {
            "field": "brim_type",
            "if": "is_belt_printer",
            "then": ["no_brim", "outer_only", "leading_edge_only"],
            "else": ["no_brim", "outer_only"],
        }
    ]


def test_a_choice_left_out_but_for_what_the_panel_cannot_know_is_printed():
    choices, notes = read(BRIM_TYPE % ('"belt_printer"', "is_belt_printer || has_conveyor"))
    assert choices == []
    assert len(notes) == 1 and "has_conveyor" in notes[0], notes


def test_a_printer_fact_its_block_does_not_read_from_the_printer_is_printed():
    # The local is named after the fact, but the block never reads the fact's own option.
    choices, notes = read(BRIM_TYPE % ('"conveyor"', "is_belt_printer || current == btLeadingEdgeOnly"))
    assert choices == []
    assert len(notes) == 1 and "is_belt_printer" in notes[0], notes


def test_a_field_narrowed_in_another_form_is_printed():
    other = """
    field = m_active_page->get_field("wipe_tower_wall_type");
    if (auto choice = dynamic_cast<Choice*>(field)) {
        choice->set_values(is_bbl ? bbl_values : other_values);
    }
"""
    choices, notes = read(other)
    assert choices == []
    assert notes == ["toggle_options narrows wipe_tower_wall_type in a form not read"]


def test_every_narrowed_field_is_read_not_only_the_first():
    choices, notes = read(
        SUPPORT_STYLE % "is_tree(support_type)",
        BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly"),
        WIPE_TOWER_WALL,
    )
    assert notes == []
    assert [c["field"] for c in choices] == ["support_style", "brim_type", "wipe_tower_wall_type"]


def test_two_narrowings_in_one_field_are_printed_not_read_by_the_first():
    """Review r3 R2: a second skip in the block is not dropped by reading the first."""
    two = (BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")).replace(
        "continue;\n",
        'continue;\n            if (def->enum_values[i] == "outer_only" && ! offer_leading_edge)\n                continue;\n',
    )
    choices, notes = read(two)
    assert choices == []
    assert notes == ["toggle_options narrows brim_type in more than one statement: not read"]


def test_a_braced_second_skip_is_printed():
    """Review r4 F4: a skip written `{ continue; }` is a narrowing as the bare one is."""
    two = (BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")).replace(
        "continue;\n",
        'continue;\n            if (def->enum_values[i] == "outer_only" && ! offer_leading_edge) {\n'
        "                continue;\n            }\n",
    )
    choices, notes = read(two)
    assert choices == []
    assert notes == ["toggle_options narrows brim_type in more than one statement: not read"]


def test_a_pick_and_a_braced_skip_are_printed():
    both = (SUPPORT_STYLE % "is_tree(support_type)").replace(
        "    }\n",
        "        for (size_t i = 0; i < def->enum_values.size(); ++ i) {\n"
        '            if (def->enum_values[i] == "snug" && ! offer_snug) { continue; }\n'
        "        }\n    }\n",
        1,
    )
    choices, notes = read(both)
    assert choices == []
    assert notes == ["toggle_options narrows support_style in more than one statement: not read"]


def test_a_skip_by_another_test_is_counted():
    """A `continue` under any condition skips a choice: one beside a read skip is printed, not passed over."""
    other = (BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")).replace(
        "continue;\n",
        "continue;\n            if (i == 1 && has_conveyor)\n                continue;\n",
    )
    choices, notes = read(other)
    assert choices == []
    assert notes == ["toggle_options narrows brim_type in more than one statement: not read"]


def test_a_single_braced_skip_is_read_as_the_bare_one():
    braced = (BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")).replace(
        "! offer_leading_edge)\n                continue;\n",
        "! offer_leading_edge) {\n                continue;\n            }\n",
    )
    assert braced != BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")
    assert read(braced) == read(BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly"))


def test_a_flag_assigned_again_is_printed():
    """`offer = offer || …` after its declaration decides by more than the declaration says."""
    again = (BRIM_TYPE % ('"belt_printer"', "is_belt_printer || current == btLeadingEdgeOnly")).replace(
        "        for (size_t i",
        "        offer_leading_edge = offer_leading_edge || has_conveyor;\n        for (size_t i",
    )
    # The declaration is `const bool`; the assignment is what matters, not whether it compiles.
    choices, notes = read(again)
    assert choices == []
    assert notes == ["toggle_options assigns brim_type's flag `offer_leading_edge` again: not read"]


def test_a_narrowing_before_the_first_field_is_printed():
    before = """
    {
        std::vector<int> enum_set_a = {wtwRectangle};
        std::vector<int> enum_set_b = {wtwRectangle, wtwCone};
        auto &set = is_bbl ? enum_set_a : enum_set_b;
    }
"""
    choices, notes = read(before, WIPE_TOWER_WALL)
    assert [c["field"] for c in choices] == ["wipe_tower_wall_type"]
    assert notes == ["toggle_options narrows a choice before its first field: not read"]


def test_a_field_asked_with_more_arguments_is_still_a_field():
    """`get_field("x", 0)` opens a field's block as `get_field("x")` does; it is not part of the one before."""
    indexed = WIPE_TOWER_WALL.replace('get_field("wipe_tower_wall_type")', 'get_field("wipe_tower_wall_type", 0)')
    choices, notes = read(SUPPORT_STYLE % "is_tree(support_type)", indexed)
    assert notes == []
    assert [c["field"] for c in choices] == ["support_style", "wipe_tower_wall_type"]
