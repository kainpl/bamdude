"""A slicer is reached through one reader: ``slicer_routing.resolve_slicer`` and the target it returns.

Whoever reads an address or builds a client beside it talks to the sidecar when the person chose the slicer
installed on the computer, and forgets the token an installed one asks for.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
ADDRESSES = {"orcaslicer_api_url", "bambu_studio_api_url", "slicer_api_url"}
#: Who may name an address: the reader itself, and those who store, back up or report the setting.
MAY_NAME_ADDRESS = {
    "services/slicer_routing.py",
    "core/config.py",
    "schemas/settings.py",
    "api/routes/settings.py",
    "services/git_restore.py",
    "api/routes/support.py",
}
MAY_BUILD_CLIENT = {"services/slicer_routing.py"}


def _sources():
    for path in APP.rglob("*.py"):
        name = path.relative_to(APP).as_posix()
        yield name, ast.parse(path.read_text(encoding="utf-8"))


def test_nobody_else_names_a_slicers_address_or_builds_its_client():
    found = []
    for name, tree in _sources():
        for node in ast.walk(tree):
            named = (
                node.value
                if isinstance(node, ast.Constant)
                else node.attr
                if isinstance(node, ast.Attribute)
                else node.id
                if isinstance(node, ast.Name)
                else None
            )
            if named in ADDRESSES and name not in MAY_NAME_ADDRESS:
                found.append(f"{name}:{node.lineno} names {named}")
            if isinstance(node, ast.Call) and name not in MAY_BUILD_CLIENT:
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
                if called == "SlicerApiService":
                    found.append(f"{name}:{node.lineno} builds a SlicerApiService")
    assert found == []


def test_the_two_lists_name_files_that_need_it():
    text = {name: (APP / name).read_text(encoding="utf-8") for name in MAY_NAME_ADDRESS | MAY_BUILD_CLIENT}
    assert [name for name in MAY_NAME_ADDRESS if not any(address in text[name] for address in ADDRESSES)] == []
    assert [name for name in MAY_BUILD_CLIENT if "SlicerApiService(" not in text[name]] == []
