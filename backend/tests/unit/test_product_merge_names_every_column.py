"""Every column that names a product, a part, a group, an option, a SKU, a plate or a position is somebody's to
move when two products become one – or is nobody's, with the reason (spec workshop-product-merge).

A new column fails this test until it is said here what a merge does with it.
"""

from __future__ import annotations

import inspect
from importlib import import_module

import pytest
from sqlalchemy import JSON, Column, ForeignKey, Integer, MetaData, Table

from backend.app.core.database import Base, import_all_models
from backend.app.services import product_merge

import_all_models()

#: The rows a merge moves, joins or removes.
OURS = {
    "products",
    "product_parts",
    "product_plates",
    "product_skus",
    "product_variant_groups",
    "product_variant_options",
    "stock_items",
}
#: A column that names one of them without a foreign key.
NAMES = ("_part_id", "_product_id", "_option_id", "_group_id", "_plate_id")
KEYS = ("config_key", "variant_key")
#: Models whose JSON may name one of them.
WORKSHOP = {
    "archive_part",
    "customer",
    "drukarmy",
    "finished_stock",
    "library_file_version",
    "line_config",
    "order_working_plan",
    "part_stock",
    "product",
    "product_category",
    "product_variant",
    "project",
    "project_line",
    "stock_issue",
    "stock_write_off",
}

#: ``table.column`` → who moves it. The name is of ``services/``, and ``product_merge`` calls it.
HANDLED = {
    "products.attachments": "product_files.carry_attachments",
    "product_files.product_id": "product_sync.absorb",
    "product_folders.product_id": "product_sync.absorb",
    "product_plates.product_id": "product_sync.absorb",
    "product_facets.product_id": "product_sync.absorb",
    "product_parts.product_id": "product_merge._merge_parts",
    "product_parts.aliases": "product_composition.merge_parts",
    "product_parts.print_params": "product_merge._merge_parts",
    "product_part_options.part_id": "product_variants.write_bindings",
    "product_part_options.option_id": "product_variants.write_bindings",
    "product_part_options.group_id": "product_variants.write_bindings",
    "product_variant_groups.product_id": "product_variants.absorb",
    "product_variant_groups.default_option_id": "product_variants.absorb",
    "product_variant_options.group_id": "product_variants.absorb",
    "product_skus.product_id": "product_skus.absorb",
    "product_sku_options.sku_id": "product_skus.absorb",
    "product_sku_options.option_id": "product_skus.absorb",
    "product_sku_options.group_id": "product_skus.absorb",
    "project_lines.product_id": "line_config.absorb",
    "project_lines.config_key": "line_config.absorb",
    "project_lines.composition_revisions": "line_config.absorb",
    "project_lines.extra_percentages": "line_config.absorb",
    "project_lines.part_count_adjustments": "order_recount.repoint_parts",
    "print_archive_parts.taken_for": "print_pieces.repoint_product",
    "project_line_choices.group_id": "line_config.absorb",
    "project_line_choices.option_id": "line_config.absorb",
    "project_line_part_counts.part_id": "line_config.absorb",
    "project_line_part_stock.part_id": "part_stock.repoint",
    "project_procurement.product_part_id": "order_procurement.repoint",
    "product_part_stock_movements.product_part_id": "part_stock.repoint",
    "stock_items.product_id": "finished_stock.absorb",
    "stock_items.config_key": "line_config.absorb",
    "stock_items.variant_key": "line_config.absorb",
    "stock_items.composition_parts": "line_config.absorb",
    "stock_item_choices.group_id": "line_config.absorb",
    "stock_item_choices.option_id": "line_config.absorb",
    "stock_item_part_counts.part_id": "line_config.absorb",
    "stock_issue_lines.product_id": "stock_issues.move_product",
    "stock_write_off_lines.product_id": "stock_write_offs.move_product",
    "order_working_plans.entries": "order_working_plan.repoint_plates",
    "order_working_plans.saved_entries": "order_working_plan.repoint_plates",
    "drukarmy_products.product_id": "drukarmy_catalog.absorb",
    "drukarmy_products.group_id": "drukarmy_catalog.absorb",
    "drukarmy_products.sku_options": "drukarmy_catalog.absorb",
    "drukarmy_variants.option_id": "drukarmy_catalog.absorb",
    "drukarmy_files.part_id": "drukarmy_catalog.absorb",
    "drukarmy_file_parts.part_id": "drukarmy_catalog.absorb",
}

_KEEPS = "a position keeps its number: two shelves of one kit stay two"
_WORDS = "a document's words: they say what was, and nobody follows a number in them"
_INDEX = "a plate's place in its file, not a row's number"
_HISTORY = "what was sent and what came of it, kept as it was"
_THEIRS = "PrintArmy's own numbers and names"
NOT_OURS = {
    "stock_item_choices.item_id": _KEEPS,
    "stock_item_part_counts.item_id": _KEEPS,
    "stock_item_movements.item_id": _KEEPS,
    "product_part_stock_movements.stock_item_id": _KEEPS,
    "stock_issue_lines.configuration": _WORDS,
    "stock_write_off_lines.configuration": _WORDS,
    "project_events.payload": _WORDS,
    "stock_issues.packing": "box dimensions, weights and counts name no product",
    "np_bookings.request_data": "the carrier request and its quote, no product references",
    "stock_issues.supplier": "who issued it",
    "stock_write_offs.supplier": "who wrote it off",
    "print_queue.plate_id": _INDEX,
    "auto_queue_items.plate_id": _INDEX,
    "library_file_versions.plate_pairs": _INDEX,
    "library_file_versions.file_metadata": "names of objects, as the file has them",
    "products.version_notice": "names a file; the first keeps its own, else takes the second's",
    "order_working_plans.facts": "how the plan looked when it was last read: compared, never followed",
    "order_working_plans.saved_facts": "the same of its saved copy",
    "order_plan_submissions.request": _HISTORY,
    "order_plan_receipts.outcome": _HISTORY,
    "print_archive_parts.identify_ids": "the slicer's own numbers of objects",
    "projects.attachments": "files of the order",
    "projects.printer_resources": "printers",
    "projects.auto_eject_settings": "settings of a print",
    "projects.order_print_options": "settings of a print",
    "drukarmy_files.da_product_id": "a code's row, which stays",
    "drukarmy_variants.da_product_id": "a code's row, which stays",
    "drukarmy_folders.da_product_id": "a code's row, which stays",
    "drukarmy_takes.da_product_id": "a code's row, which stays",
    "drukarmy_files.counts": _THEIRS,
    "drukarmy_files.params": _THEIRS,
    "drukarmy_files.contents": _THEIRS,
    "drukarmy_file_parts.counts": _THEIRS,
    "drukarmy_variants.options": _THEIRS,
    "drukarmy_takes.known_ids": _THEIRS,
    "drukarmy_takes.reports": _THEIRS,
    "drukarmy_takes.told": _THEIRS,
    "drukarmy_takes.counted": _THEIRS,
    "drukarmy_reports.known": _THEIRS,
    "drukarmy_reports.told": _THEIRS,
    "drukarmy_samples.known": _THEIRS,
    "drukarmy_samples.told": _THEIRS,
    "drukarmy_samples.reasons": _THEIRS,
    "drukarmy_products.lists": "rows of files, which stay",
    "drukarmy_takes.files": "rows of files, which stay",
    "drukarmy_takes.contents": "rows of files, which stay",
    "drukarmy_takes.file_changes": _THEIRS,
    "drukarmy_takes.quality": _THEIRS,
    "drukarmy_takes.notes": "names of files",
}
#: Groups of something else.
OTHER_GROUPS = {
    "group_locations",
    "group_printers",
    "oidc_providers",
    "spare_part_characteristics",
    "spare_part_items",
    "telegram_chats",
    "user_groups",
}


def workshop_tables() -> set[str]:
    return {
        mapper.local_table.name
        for mapper in Base.registry.mappers
        if mapper.class_.__module__.rpartition(".")[2] in WORKSHOP
    }


def naming(metadata: MetaData, workshop: set[str]) -> set[str]:
    found = set()
    for table in metadata.tables.values():
        for column in table.columns:
            to = {key.target_fullname.partition(".")[0] for key in column.foreign_keys}
            named = f"_{column.name}".endswith(NAMES) and table.name not in OTHER_GROUPS
            told = table.name in workshop and (isinstance(column.type, JSON) or column.name in KEYS)
            if to & OURS or named or told:
                found.add(f"{table.name}.{column.name}")
    return found


def test_every_column_has_its_place():
    found = naming(Base.metadata, workshop_tables())
    known = HANDLED.keys() | NOT_OURS.keys()
    assert found - known == set(), "say here what a merge of two products does with these"
    assert not HANDLED.keys() & NOT_OURS.keys()
    assert known - found == set(), "gone from the models"


@pytest.mark.parametrize("who", sorted(set(HANDLED.values())))
def test_the_merge_calls_who_moves_it(who):
    module, _, name = who.rpartition(".")
    writer = getattr(import_module(f"backend.app.services.{module}"), name)
    assert callable(writer)
    merge = inspect.getsource(product_merge)
    assert f"{module}.{name}(" in merge or f" {name}(" in merge.replace(f"def {name}(", "")


@pytest.mark.parametrize(
    "column",
    [
        Column("made_of", Integer, ForeignKey("product_variant_options.id")),
        Column("spare_part_id", Integer),
        Column("remembered", JSON),
    ],
    ids=lambda column: column.name,
)
def test_a_new_column_is_seen(column):
    invented = MetaData()
    Table("shelf_notes", invented, Column("id", Integer, primary_key=True), column.copy())
    assert naming(invented, {"shelf_notes"}) == {f"shelf_notes.{column.name}"}
