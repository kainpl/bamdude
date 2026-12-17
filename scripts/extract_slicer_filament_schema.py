"""Extract a slicer's Filament tab from its own C++ sources.

Development only. Reads a Bambu Studio or OrcaSlicer checkout and writes what the Slice
dialog's Filament tab renders for that slicer, beside the process data
``scripts/extract_slicer_process_schema.py`` writes (whose C++ reading this reuses):

- ``filament-schema.json`` – every option a filament preset holds (``s_Preset_filament_options``
  in ``src/libslic3r/Preset.cpp``) or the tab names, from ``PrintConfigDef``: the fields of the
  process schema, ``nullable`` for an option the tab offers with an «override» check box (the
  third state, «not overridden – the printer's value holds»), ``read_only`` for one the tab shows
  and the server never takes (``filament_overrides.READ_ONLY_KEYS``). An override option
  ``PrintConfigDef`` declares in a loop over a list of keys (``filament_extruder_override_keys``)
  is the printer option its key names without ``filament_``, copied as the loop copies it.
- ``filament-ui-tree.json`` – the tab's pages, groups and options in order (``TabFilament::build``,
  ``build_filament_page``, ``add_filament_overrides_page``, a group a lambda builds included); a
  line of several options, or one with a label of its own, is a ``lines`` entry of its group:
  its label and tooltip and the label or unit a line gives one of its options.
- ``filament-toggle-rules.json`` – when the tab greys out an option or hides it
  (``TabFilament::toggle_options`` and the override page's ``update_filament_overrides_page``),
  read as the process rules are (``frontend/src/lib/slicerToggle.ts`` evaluates both). A fact of
  the printer or the project the tab reads is a key of its own, ``printer.<key>`` or
  ``project.<key>`` (``facts`` names each and where it comes from; ``printer.<key>.size`` is the
  number of a vector's entries, ``printer.<key>.max`` its largest entry): the panel reads them
  from the printer profile the sidecar flattened and the project, and leaves a field available
  while one is unknown. An override check box the tab switches off greys its option out
  (``Enable``); a field following its own check box is the third state the panel draws itself.
  ``titles`` names a group by the printer (Bambu Studio's auxiliary fans by their side): the
  first entry whose ``if`` holds gives the title, an unknown condition keeps the built one.

BamDude slices for Bambu Lab printers only: ``is_BBL_printer`` is true. An option the tab adds only
for some printers (``if (!m_single_hotend_change) line.append_option(…)``) gets a rule that hides it
on the others. What the tab cannot be told – the window's state, the flush-mode switch – is left in
place for the evaluator to treat as unknown, which leaves the field available.

Read the release the slicer-api sidecar runs, byte for byte, then extract it. From the repository root::

    git -C <BambuStudio clone> -c core.autocrlf=false -c core.eol=lf archive v02.09.02.65 \\
        src/libslic3r src/slic3r/GUI/Tab.cpp | tar -x -C <dir>
    python scripts/extract_slicer_filament_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

(OrcaSlicer: tag ``v2.5.4``, ``--out frontend/src/data/slicer/orcaslicer``.) Then regenerate the
translations with ``scripts/sync_slicer_translations.py --kind filament``.

Prints what it could not read for review; never writes anything but ``--out``.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

if __package__:
    from .extract_slicer_process_schema import (
        _ASSIGN_RE,
        _COMPOUND_RE,
        _DECL_RE,
        _LONE_EQUALS_RE,
        _MODES,
        KEEP,
        Block,
        Enumerators,
        For,
        If,
        Stmt,
        _literal_end,
        _number,
        balanced,
        constants,
        enum_maps,
        expand_helpers,
        function_body,
        helpers,
        option_defs,
        plugin_keys,
        server_refused_keys,
        split_top,
        statements,
        string_expr,
        strip_comments,
    )
else:  # Run as a script, under ``python -I`` too: the process extractor sits beside it.
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from extract_slicer_process_schema import (  # type: ignore[no-redef]
        _ASSIGN_RE,
        _COMPOUND_RE,
        _DECL_RE,
        _LONE_EQUALS_RE,
        _MODES,
        KEEP,
        Block,
        Enumerators,
        For,
        If,
        Stmt,
        _literal_end,
        _number,
        balanced,
        constants,
        enum_maps,
        expand_helpers,
        function_body,
        helpers,
        option_defs,
        plugin_keys,
        server_refused_keys,
        split_top,
        statements,
        string_expr,
        strip_comments,
    )

ROOT = Path(__file__).resolve().parents[1]

# Keys the Filament tab shows that the panel leaves out, and why. Printed on every extraction.
LEFT_OUT = {
    "filament_start_gcode": "G-code of many lines; the panel's field holds one line",
    "filament_end_gcode": "G-code of many lines; the panel's field holds one line",
    "filament_change_extrusion_role_gcode": "G-code of many lines; the panel's field holds one line",
    "filament_notes": "a note of many lines that changes nothing the slice prints",
    "filament_plugin_config_overrides": "configures plugins; the server refuses it, and the sidecar has no plugins",
    "adaptive_pressure_advance_model": "a table of many lines; the panel's field holds one line",
    "filament_ramming_parameters": "a table the tab edits in a dialog of its own; the panel's field holds one line",
}
# The profile's dependencies (the Dependencies page): read only, never a setting a slice is sent.
LEFT_OUT_PREFIXES = {"compatible_": "a dependency of the profile, which the tab does not change"}

# BamDude slices for Bambu Lab printers only.
HELD = {"is_BBL_printer": "true"}

_ACCESSORS = r"(opt_bool|opt_int|opt_float|opt_string|opt_enum|option|has|opt_bool_nullable|opt_float_nullable)"
_TEMPLATE = r"(\s*<[^;()]*?>)?"
_FACT_RE = re.compile(r'"((printer|project)\.(\w+?)(?:\.(size|max))?)"')


# --- Server sets ------------------------------------------------------------------------------------------------------


def _server_set(name: str) -> frozenset[str]:
    """A frozenset of literals of ``backend/app/services/filament_overrides.py``, read from its source."""
    path = ROOT / "backend" / "app" / "services" / "filament_overrides.py"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            call = node.value
            if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Set):
                return frozenset(ast.literal_eval(call.args[0]))
    raise SystemExit(f"{path}: {name} is no frozenset of literals")


# --- Definitions ------------------------------------------------------------------------------------------------------


def filament_preset_keys(preset_src: str) -> set[str]:
    match = re.search(r"s_Preset_filament_options\s*(?:=\s*)?\{", preset_src)
    body = preset_src[match.end() - 1 : balanced(preset_src, match.end() - 1)]
    return set(re.findall(r'"(\w+)"', body))


def named_list(src: str, name: str) -> list[str] | None:
    """The keys of ``std::vector<std::string> name = { … }`` (or a set of them) in ``src``."""
    match = re.search(rf"(?:static\s+)?(?:const\s+)?std::(?:vector|set)\s*<\s*std::string\s*>\s+{name}\s*=?\s*\{{", src)
    if not match:
        return None
    body = src[match.end() - 1 : balanced(src, match.end() - 1)]
    return re.findall(r'"(\w+)"', body)


def _fold_strings(expr: str) -> str:
    """``"a" == "a"`` is ``true``, ``"a" != "a"`` ``false``: a loop's key compared with a literal."""

    def fold(match: re.Match) -> str:
        equal = match.group(1) == match.group(3)
        return "true" if equal == (match.group(2) == "==") else "false"

    return re.sub(r'"((?:[^"\\]|\\.)*)"\s*(==|!=)\s*"((?:[^"\\]|\\.)*)"', fold, expr)


def _truth(expr: str) -> bool | None:
    """A condition that folds to ``true`` or ``false`` (``simplify``); ``None`` for anything else."""
    return {"true": True, "false": False}.get(simplify(expr))


def _split_ops(expr: str, op: str) -> list[str]:
    """``expr`` split at ``op`` (``&&`` or ``||``) outside brackets and literals."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(expr):
        c = expr[i]
        if c in "\"'" and (end := _literal_end(expr, i)):
            i = end
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and expr.startswith(op, i):
            parts.append(expr[start:i])
            start = i + len(op)
            i += len(op)
            continue
        i += 1
    parts.append(expr[start:])
    return [p.strip() for p in parts]


def _wrapped(expr: str) -> bool:
    return expr.startswith("(") and balanced(expr, 0) == len(expr)


def _bool_node(expr: str) -> tuple:
    expr = expr.strip()
    for op, kind in (("||", "or"), ("&&", "and")):
        parts = _split_ops(expr, op)
        if len(parts) > 1:
            return (kind, [_bool_node(p) for p in parts])
    if expr.startswith("!") and not expr.startswith("!="):
        inner = expr[1:].strip()
        if _wrapped(inner) or re.fullmatch(r"[A-Za-z_]\w*", inner):
            return ("not", _bool_node(inner))
    if _wrapped(expr):
        return _bool_node(expr[1:-1])
    if expr in ("true", "false"):
        return ("const", expr == "true")
    return ("atom", expr)


def _reduce(node: tuple) -> tuple:
    kind = node[0]
    if kind in ("and", "or"):
        absorbing = kind == "or"  # true absorbs an or, false an and
        children = []
        for child in (_reduce(c) for c in node[1]):
            if child[0] == "const":
                if child[1] == absorbing:
                    return child
                continue
            children.extend(child[1] if child[0] == kind else [child])
        if not children:
            return ("const", not absorbing)
        return children[0] if len(children) == 1 else (kind, children)
    if kind == "not":
        child = _reduce(node[1])
        if child[0] == "const":
            return ("const", not child[1])
        return child[1] if child[0] == "not" else ("not", child)
    return node


def _render(node: tuple, inside: bool = False) -> str:
    kind = node[0]
    if kind == "const":
        return "true" if node[1] else "false"
    if kind == "atom":
        text = node[1]
        return f"({text})" if inside and not re.fullmatch(r'[\w.]+|"(?:[^"\\]|\\.)*"', text) else text
    if kind == "not":
        child = node[1]
        if child[0] == "atom" and re.fullmatch(r"\w+", child[1]):
            return f"!{child[1]}"
        return f"!({_render(child)})"
    joined = (" && " if kind == "and" else " || ").join(_render(c, True) for c in node[1])
    return f"({joined})" if inside else joined


def simplify(expr: str) -> str:
    """``expr`` with its constant parts folded (``true && x`` is ``x``, ``false && x`` is ``false``), as the
    evaluator would decide them: a known value of one side decides whatever the other is."""
    return _render(_reduce(_bool_node(_fold_strings(" ".join(expr.split())))))


def _without_switch(body: str) -> tuple[str, list[str]]:
    """``body`` with each ``switch`` written as one statement naming what its cases do."""
    cases = []
    while match := re.search(r"\bswitch\s*\(", body):
        brace = body.index("{", balanced(body, match.end() - 1))
        end = balanced(body, brace)
        cases.append(body[brace + 1 : end - 1])
        body = body[: match.start()] + f"__switch__({len(cases) - 1});" + body[end:]
    return body, cases


def override_defs(print_config: str, defs: dict[str, dict], notes: list[str]) -> None:
    """Options ``PrintConfigDef`` declares in a loop over a list of keys, each a copy of the printer option its
    key names without a prefix (``filament_extruder_override_keys``, ``filament_overhang_override_keys``)."""
    for loop in re.finditer(r"for\s*\(\s*(?:const\s+)?auto\s*&?\s*(\w+)\s*:\s*(\w+)\s*\)\s*\{", print_config):
        var, list_name = loop.groups()
        brace = loop.end() - 1
        body = print_config[brace + 1 : balanced(print_config, brace) - 1]
        if not re.search(rf"this->add(?:_nullable)?\(\s*{var}\s*,", body):
            continue
        keys = named_list(print_config, list_name)
        prefix = re.search(r'const\s+std::string\s+(\w+)\s*=\s*"(\w+)"\s*;', body)
        iterator = re.search(r"auto\s+(\w+)\s*=\s*options\.find\(", body)
        if keys is None or not prefix or not iterator:
            notes.append(f"PrintConfigDef declares options over {list_name} in a form not read")
            continue
        text, cases = _without_switch(body)
        nodes = statements(text)
        for key in keys:
            if not key.startswith(prefix.group(2)):
                notes.append(f"{key}: in {list_name} without the prefix {prefix.group(2)}: not read")
                continue
            base = defs.get(key[len(prefix.group(2)) :])
            if base is None:
                notes.append(f"{key}: the option {key[len(prefix.group(2)) :]} it copies has no definition")
                continue
            option = {"type": base["type"], "mode": "simple"}
            _copy_option(nodes, var, key, iterator.group(1), base, option, cases, notes)
            defs.setdefault(key, option)


def _copy_option(
    nodes: list, var: str, key: str, iterator: str, base: dict, option: dict, cases: list[str], notes: list[str]
) -> None:
    for node in nodes:
        if isinstance(node, Block):
            _copy_option(node.body, var, key, iterator, base, option, cases, notes)
        elif isinstance(node, If):
            holds = _truth(re.sub(rf"\b{var}\b", f'"{key}"', node.cond))
            if holds is None:
                notes.append(f"{key}: a condition of its declaration not read: {node.cond}")
                continue
            _copy_option(node.then if holds else node.other, var, key, iterator, base, option, cases, notes)
        elif isinstance(node, Stmt):
            text = node.text
            copied = re.fullmatch(rf"def->(\w+)\s*=\s*{iterator}->second\.(\w+)", text)
            assigned = re.fullmatch(r"def->(\w+)\s*=\s*(.+)", text, re.S)
            switch = re.fullmatch(r"__switch__\((\d+)\)", text)
            if copied and copied.group(1) == copied.group(2):
                if copied.group(1) in base and copied.group(1) in KEEP:
                    option[copied.group(1)] = base[copied.group(1)]
            elif switch:
                arms = re.findall(r"set_default_value\(([^;]*)\)\s*;", cases[int(switch.group(1))])
                if arms and all(f"{iterator}->second.default_value" in arm for arm in arms) and "default" in base:
                    option["default"] = base["default"]
                else:
                    notes.append(f"{key}: the default its declaration copies not read")
            elif text.startswith("def->set_default_value("):
                if "nil_value()" in text:
                    option["default"] = "nil"
                else:
                    notes.append(f"{key}: default {text}")
            elif assigned:
                name, value = assigned.group(1), assigned.group(2).strip()
                if name == "mode":
                    option["mode"] = _MODES.get(value, value)
                elif name in ("label", "tooltip", "sidetext"):
                    text_value = string_expr(value)
                    if text_value is not None:
                        option[name] = text_value
                elif name in ("min", "max"):
                    option[name] = _number(value)
                elif name not in ("full_label", "enum_keys_map", "category", "nullable"):
                    notes.append(f"{key}: field {name} of its declaration not read")
            elif not re.match(
                rf"(?:const\s+)?(?:std::string|auto)\s+\w+\s*=|assert\(|def\s*=\s*this->add(?:_nullable)?\(\s*{var}\b",
                text,
            ):
                notes.append(f"{key}: a statement of its declaration not read: {text[:100]}")


def plain_enums(headers: list[str]) -> dict[str, dict[str, int]]:
    """``enum Name { A = 0, B, C };`` of the slicer's headers that the config does not serialise: name -> values."""
    out: dict[str, dict[str, int]] = {}
    for match in re.finditer(r"\benum\s+(?:class\s+)?(\w+)\s*(?::\s*\w+\s*)?\{([^}]*)\}", "\n".join(headers)):
        values, current = {}, -1
        for item in split_top(match.group(2)):
            if not item:
                continue
            named = re.fullmatch(r"(\w+)\s*(?:=\s*(-?\d+))?", item)
            if not named:
                break
            current = int(named.group(2)) if named.group(2) is not None else current + 1
            values[named.group(1)] = current
        else:
            out.setdefault(match.group(1), values)
    return out


# --- Source normalisation ---------------------------------------------------------------------------------------------


def _aux_fan_rewrite(print_config: str, notes: list[str]) -> tuple[str, str] | None:
    """What ``slots.size() > 1`` and ``slots.back().independent`` of ``collect_aux_fan_slots`` read of the printer.

    The helper's whole body is checked against the shape read: no auxiliary fan, no slot; the standard slot
    always; the optional slot when the machine has an independent or a synced optional fan, independent
    only when it has an independent one.
    """
    try:
        body = function_body(print_config, "std::vector<AuxFanSlot> collect_aux_fan_slots(")
    except ValueError:
        return None
    reads = dict(
        re.findall(r"const\s+ConfigOptionBool\s*\*\s*(\w+)\s*=\s*config\.option<ConfigOptionBool>\(\s*\"(\w+)\"", body)
    )
    flags = dict(re.findall(r"const\s+bool\s+(\w+)\s*=\s*(\w+)\s*!=\s*nullptr\s*&&\s*\2->value\s*;", body))
    push = re.search(
        r"if\s*\(\s*(\w+)\s*\|\|\s*(\w+)\s*\)\s*slots\.push_back\(\s*AuxFanSlot\{\s*true\s*,\s*\w+\s*,\s*(\w+)\s*\}",
        body,
    )
    gate = re.search(r"if\s*\(\s*(\w+)\s*==\s*nullptr\s*\|\|\s*!\s*\1->value\s*\)\s*return\s*\{\s*\}\s*;", body)
    standard = re.search(r"slots\{\s*AuxFanSlot\{\s*false\s*,", body)
    if not (push and gate and standard and gate.group(1) in reads):
        notes.append("collect_aux_fan_slots reads the printer in a form not read")
        return None
    first, second, independent = push.groups()
    keys = {flag: reads.get(source) for flag, source in flags.items()}
    if None in (keys.get(first), keys.get(second), keys.get(independent)):
        notes.append("collect_aux_fan_slots reads the printer in a form not read")
        return None
    fan = f'config->opt_bool("printer.{reads[gate.group(1)]}")'
    optional = f'(config->opt_bool("printer.{keys[first]}") || config->opt_bool("printer.{keys[second]}"))'
    return f"({fan} && {optional})", f'(config->opt_bool("printer.{keys[independent]}"))'


def normalise(text: str, print_config: str, notes: list[str]) -> str:
    """The tab's source written in the evaluator's terms: its configuration ``config->``, the printer's and the
    project's keys ``printer.<key>`` / ``project.<key>``, what only shows the window held as it stands."""
    text = re.sub(r'\b_?L\(\s*("(?:[^"\\]|\\.)*")\s*\)', r"\1", text)
    sources = {
        "printer": r"(?:this->)?m_preset_bundle->printers\.get_edited_preset\(\)\.config",
        "project": r"(?:this->)?m_preset_bundle->project_config",
    }
    for kind, source in sources.items():
        names = re.findall(
            rf"(?:const\s+)?(?:auto|DynamicPrintConfig|DynamicConfig)\s*&?\s*(\w+)\s*=\s*{source}\s*;", text
        )
        text = re.sub(
            rf"(?:const\s+)?(?:auto|DynamicPrintConfig|DynamicConfig)\s*&?\s*\w+\s*=\s*{source}\s*;", "", text
        )
        text = re.sub(rf"{source}\s*\.", f"__{kind}__.", text)
        for name in sorted(set(names)):
            text = re.sub(rf"(?<![\w.>]){name}\s*(?:\.|->)", f"__{kind}__.", text)
        text = re.sub(rf'__{kind}__\.{_ACCESSORS}{_TEMPLATE}\s*\(\s*"(\w+)"', rf'config->\1\2("{kind}.\3"', text)
    text = re.sub(r"\bm_config\s*->", "config->", text)
    nil = r'dynamic_cast<\s*(?:const\s+)?ConfigOptionVectorBase\s*\*\s*>\s*\(\s*config->option\(\s*("[^"]*"|\w+)\s*\)\s*\)'
    text = re.sub(rf"{nil}\s*->\s*is_nil\([^()]*\)", r'(config->opt_string(\1) == "nil")', text)
    text = re.sub(
        r'config->option<[^;()]*?>\s*\(\s*("[^"]*"|\w+)\s*\)\s*->\s*values\s*\[[^\]]*\]', r"config->option(\1)", text
    )
    text = re.sub(
        r'config->option<[^;()]*?>\s*\(\s*"(printer\.\w+)"\s*\)\s*->\s*size\(\)', r'config->opt_int("\1.size")', text
    )
    text = re.sub(r"\btoggle_option\s*\(", "toggle_field(", text)
    text = re.sub(r'"(\w+)#\d+"', r'"\1"', text)
    text = re.sub(r'\bm_active_page\s*->\s*title\(\)\s*==\s*"[^"]*"', "true", text)
    text = re.sub(r'\bm_active_page\s*->\s*title\(\)\s*!=\s*"[^"]*"', "false", text)
    text = re.sub(r"!\s*m_active_page\b(?!\s*->)", "false", text)
    text = re.sub(r"\bm_active_page\b(?!\s*->)", "true", text)
    text = re.sub(r"\b\w+\s*!=\s*nullptr\b", "true", text)
    text = re.sub(r"\b\w+\s*==\s*nullptr\b", "false", text)
    text = re.sub(r"\b(m_\w+)\s*&&\s*\1\s*->\s*stb\b", "true", text)
    # A widget the tab creates (`m_x = new ...`) tested bare in a condition exists once its page is built; what it
    # shows (`m_x->GetSelection()`) is a view of its own the panel has not, and stays unread (the rule fails open).
    for widget in sorted(set(re.findall(r"\b(m_\w+)\s*=\s*new\b", text))):
        text = re.sub(rf"(?<![\w.>]){widget}\b(?!\s*(?:->|\.|\[|\(|=[^=]))", "true", text)
    text = re.sub(r"\bm_overrides_options\s*\[\s*([^\]]+?)\s*\]\s*->\s*Enable\s*\(", r"toggle_field(\1, ", text)
    text = re.sub(r"\(\s*(?:unsigned\s+int|int|size_t)\s*\)\s*(?=[\w(])", "", text)
    slots = re.search(r"(?:const\s+)?std::vector<AuxFanSlot>\s+(\w+)\s*=\s*collect_aux_fan_slots\([^;]*\)\s*;", text)
    if slots:
        rewrite = _aux_fan_rewrite(print_config, notes)
        if rewrite:
            name = slots.group(1)
            text = text.replace(slots.group(0), "")
            text = re.sub(rf"\b{name}\.size\(\)\s*>\s*1\b", rewrite[0], text)
            text = re.sub(rf"\b{name}\.back\(\)\.independent\b", rewrite[1], text)
    return text


def expand_named_loops(text: str, notes: list[str]) -> str:
    """``for (const std::string& k : keys)`` over a list the same body declares, written over its keys."""

    def swap(match: re.Match) -> str:
        keys = named_list(text, match.group(2))
        if keys is None:
            notes.append(f"a loop over {match.group(2)}, which the body does not list: not read")
            return match.group(0)
        listed = ", ".join(f'"{key}"' for key in keys)
        return f"for (auto {match.group(1)} : {{{listed}}})"

    return re.sub(r"for\s*\(\s*(?:const\s+)?(?:auto|std::string)\s*&?\s*(\w+)\s*:\s*(\w+)\s*\)", swap, text)


def bind(body: str, params: list[str], args: list[str]) -> str:
    """``body`` with each parameter written as the argument it was called with, outside string literals."""
    out, i = [], 0
    while i < len(body):
        if body[i] in "\"'" and (end := _literal_end(body, i)):
            out.append(body[i:end])
            i = end
            continue
        word = re.match(r"[A-Za-z_]\w*", body[i:])
        if word and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] in "_.>")):
            name = word.group(0)
            out.append(args[params.index(name)] if name in params else name)
            i += len(name)
            continue
        if word:
            out.append(word.group(0))
            i += len(word.group(0))
            continue
        out.append(body[i])
        i += 1
    return "".join(out)


def _params(text: str) -> list[str]:
    return [re.sub(r"=.*$", "", p).split()[-1].strip("&*") for p in split_top(text) if p]


# --- The tab --------------------------------------------------------------------------------------------------------


_LAMBDA_RE = re.compile(
    r"^(?:const\s+)?auto\s+(\w+)\s*=\s*\[[^\]]*\]\s*\(([^)]*)\)\s*(?:->\s*[\w:<>]+\s*)?\{(.*)\}$", re.S
)
_PAGE_RE = re.compile(r'add_options_page\(\s*"((?:[^"\\]|\\.)*)"\s*,\s*"([^"]*)"')
_GROUP_RE = re.compile(r'new_optgroup\(\s*"((?:[^"\\]|\\.)*)"')
_LINE_RE = re.compile(r"^(?:Line\s+)?(\w+)\s*=?\s*\{(.*)\}$", re.S)
_SINGLE_LINE_RE = re.compile(r'^(\w+)\s*=\s*\w+->create_single_option_line\(\s*\w+->get_option\(\s*"(\w+)"')
_OPTION_VAR_RE = re.compile(r'^(?:Option\s+|auto\s+)?(\w+)\s*=\s*\w+(?:->|\.)get_option\(\s*"(\w+)"')
_OPTION_FIELD_RE = re.compile(r"^(\w+)\.opt\.(label|sidetext)\s*=\s*(.+)$", re.S)
_APPEND_RE = re.compile(r"^(\w+)\.append_option\((.*)\)$", re.S)
_APPEND_LINE_RE = re.compile(r"\w+->append_line\(\s*(\w+)\s*\)")
_SINGLE_RE = re.compile(r'\w+->append_single_option_line\(\s*(?:"(\w+)"|(\w+)\s*[,)])')
_WIDGET_RE = re.compile(r'create_line_with_widget\(\s*[^,]+,\s*"(\w+)"')
_MEMBER_SET_RE = re.compile(r"^(m_\w+)\s*=\s*(.+)$", re.S)
_CALL_RE = re.compile(r"^(?:(\w+)\s*=\s*)?(\w+)\s*\((.*)\)$", re.S)


class TabReader:
    """``TabFilament::build`` walked as the tab builds itself."""

    def __init__(self, tab_src: str, print_config: str, notes: list[str]):
        self.src = tab_src
        self.print_config = print_config
        self.notes = notes
        self.pages: list[dict] = []
        self.lambdas: dict[str, tuple[list[str], str]] = {}
        self.option_vars: dict[str, dict] = {}
        self.lines: dict[str, dict] = {}
        self.members: dict[str, str] = {}  # a member holding a group -> the group's title
        self.member_facts: dict[str, str] = {}  # a member holding a printer fact -> the fact
        self.nullable: set[str] = set()
        self.conditional: dict[str, list[str]] = {}

    def read(self) -> list[dict]:
        self.walk_function("build", [])
        return self.pages

    def walk_function(self, name: str, conds: list[str]) -> None:
        body = function_body(self.src, f"void TabFilament::{name}(")
        text = expand_named_loops(normalise(body, self.print_config, self.notes), self.notes)
        self.walk(statements(text), conds)

    # Where options go.
    def group(self) -> dict | None:
        return self.pages[-1]["groups"][-1] if self.pages and self.pages[-1]["groups"] else None

    def add(self, key: str, conds: list[str]) -> None:
        group = self.group()
        if group is None:
            self.notes.append(f"{key} added before any group: not read")
            return
        if key not in group["options"]:
            group["options"].append(key)
        if conds:
            self.conditional.setdefault(key, []).append(" && ".join(f"({c})" for c in conds))

    def walk(self, nodes: list, conds: list[str]) -> None:
        for node in nodes:
            if isinstance(node, Block):
                self.walk(node.body, conds)
            elif isinstance(node, If):
                self.walk(node.then, [*conds, node.cond])
                self.walk(node.other, [*conds, f"!({node.cond})"])
            elif isinstance(node, For):
                loop = re.fullmatch(
                    r"(?:const\s+)?(?:auto|std::string|char\s*\*)\s*&{0,2}\s*(\w+)\s*:\s*\{(.*)\}", node.header, re.S
                )
                if not loop:
                    continue
                for key in re.findall(r'"(\w+)"', loop.group(2)):
                    self.walk(_bound_nodes(node.body, loop.group(1), f'"{key}"'), conds)
            elif isinstance(node, Stmt):
                self.statement(node.text, conds)

    def statement(self, text: str, conds: list[str]) -> None:
        lam = _LAMBDA_RE.match(text)
        if lam:
            self.lambdas[lam.group(1)] = (_params(lam.group(2)), lam.group(3))
            return
        near = re.match(r"^(\w+)\.near_label_widget\s*=", text)
        if near:
            if re.search(r"\bnew\s+(?:::)?(?:wx)?CheckBox\b", text) and near.group(1) in self.lines:
                self.lines[near.group(1)]["checkbox"] = True
            return
        page = _PAGE_RE.search(text)
        if page:
            self.pages.append({"page": page.group(1), "icon": page.group(2), "groups": []})
        call = _CALL_RE.match(text)
        if call and call.group(2) in self.lambdas:
            params, body = self.lambdas[call.group(2)]
            args = split_top(call.group(3))
            if len(args) != len(params):
                self.notes.append(f"a call of {call.group(2)} with {len(args)} arguments: not read")
                return
            before = id(self.group())
            self.walk(statements(bind(body, params, args)), conds)
            if call.group(1) and self.group() is not None and id(self.group()) != before:
                self.members[call.group(1)] = self.group()["group"]
            return
        for name in re.findall(r"\b(\w+)\s*\(", text):
            if name not in ("add_options_page",) and f"void TabFilament::{name}(" in self.src:
                body = function_body(self.src, f"void TabFilament::{name}(")
                if "optgroup" in body:
                    self.walk_function(name, conds)
                    return
        if page:
            return
        if re.search(r"=\s*\[", text):
            return  # A lambda's own body (a change handler) names no option of the tab.
        group = _GROUP_RE.search(text)
        if group and self.pages:
            self.pages[-1]["groups"].append({"group": group.group(1), "options": []})
            member = re.match(r"^(m_\w+)\s*=", text)
            if member:
                self.members[member.group(1)] = group.group(1)
            return
        member = _MEMBER_SET_RE.match(text)
        if member and "config->" in member.group(2):
            self.member_facts[member.group(1)] = member.group(2)
            return
        single_line = _SINGLE_LINE_RE.match(text)
        if single_line:
            self.lines[single_line.group(1)] = {"label": "", "tooltip": "", "options": [single_line.group(2)]}
            return
        line = _LINE_RE.match(text)
        if line and not re.match(r"^\w+\s*=\s*\w+\s*\(", text):
            parts = split_top(line.group(2))
            label = string_expr(parts[0]) if parts and parts[0] else ""
            tooltip = string_expr(parts[1]) if len(parts) > 1 and parts[1] else ""
            self.lines[line.group(1)] = {"label": label or "", "tooltip": tooltip or "", "options": []}
            return
        option_var = _OPTION_VAR_RE.match(text)
        if option_var:
            self.option_vars[option_var.group(1)] = {"key": option_var.group(2)}
            return
        option_field = _OPTION_FIELD_RE.match(text)
        if option_field and option_field.group(1) in self.option_vars:
            value = string_expr(option_field.group(3))
            if value is not None:
                self.option_vars[option_field.group(1)][option_field.group(2)] = value
            return
        append = _APPEND_RE.match(text)
        if append and append.group(1) in self.lines:
            target = self.lines[append.group(1)]
            arg = append.group(2).strip()
            direct = re.match(r'\w+->get_option\(\s*"(\w+)"', arg)
            held = self.option_vars.get(arg)
            entry = {"key": direct.group(1)} if direct else held
            if entry is None:
                self.notes.append(f"an option appended to a line as {arg}: not read")
                return
            target["options"].append(entry["key"])
            for field_name in ("label", "sidetext"):
                if field_name in entry:
                    target.setdefault(f"{field_name}s", {})[entry["key"]] = entry[field_name]
            if conds:
                target.setdefault("conds", {})[entry["key"]] = list(conds)
            return
        appended = _APPEND_LINE_RE.search(text)
        if appended and appended.group(1) in self.lines:
            self.commit(self.lines[appended.group(1)], conds)
            return
        single = _SINGLE_RE.search(text)
        if single:
            if single.group(1):
                self.add(single.group(1), conds)
            elif single.group(2) in self.option_vars:
                self.add(self.option_vars[single.group(2)]["key"], conds)
            else:
                self.notes.append(f"a line of the option held as {single.group(2)}: not read")
            return
        widget = _WIDGET_RE.search(text)
        if widget:
            self.add(widget.group(1), conds)

    def commit(self, line: dict, conds: list[str]) -> None:
        for key in line["options"]:
            self.add(key, [*conds, *line.get("conds", {}).get(key, [])])
            if line.get("checkbox"):
                self.nullable.add(key)
        group = self.group()
        if group is None or not line["options"]:
            return
        if len(line["options"]) > 1 or line["label"] or line.get("labels") or line.get("sidetexts"):
            entry = {"label": line["label"], "options": list(line["options"])}
            if line["tooltip"]:
                entry["tooltip"] = line["tooltip"]
            for name in ("labels", "sidetexts"):
                if line.get(name):
                    entry[name] = dict(line[name])
            group.setdefault("lines", []).append(entry)


def _bound_nodes(nodes: list, var: str, value: str) -> list:
    """Nodes with a loop's variable written as one round's value."""
    out = []
    for node in nodes:
        if isinstance(node, Stmt):
            out.append(Stmt(bind(node.text, [var], [value])))
        elif isinstance(node, If):
            out.append(
                If(
                    bind(node.cond, [var], [value]),
                    _bound_nodes(node.then, var, value),
                    _bound_nodes(node.other, var, value),
                )
            )
        elif isinstance(node, For):
            out.append(For(bind(node.header, [var], [value]), _bound_nodes(node.body, var, value)))
        elif isinstance(node, Block):
            out.append(Block(_bound_nodes(node.body, var, value)))
    return out


# --- Toggle rules -----------------------------------------------------------------------------------------------------


def _ternary(expr: str) -> tuple[str, str, str] | None:
    """``cond ? a : b`` at the top level of ``expr``."""
    depth, question = 0, None
    i = 0
    while i < len(expr):
        c = expr[i]
        if c in "\"'" and (end := _literal_end(expr, i)):
            i = end
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and c == "?" and question is None:
            question = i
        elif depth == 0 and c == ":" and question is not None and expr[i - 1] != ":" and expr[i + 1 : i + 2] != ":":
            nested = expr[question + 1 : i].count("?") - expr[question + 1 : i].count(":")
            if nested <= 0:
                return expr[:question].strip(), expr[question + 1 : i].strip(), expr[i + 1 :].strip()
        i += 1
    return None


def _first_arguments(expr: str) -> str:
    """``config->opt_bool("k", variant_index)`` as ``config->opt_bool("k")``: the evaluator reads the panel's one
    value of a key, so an index the slicer picks a variant by is no part of a rule."""
    out, i = [], 0
    for call in re.finditer(r'config->\w+(?:<[^()]*?>)?\(\s*"', expr):
        if call.start() < i:
            continue
        open_ = expr.index("(", call.start() + len("config->"))
        end = balanced(expr, open_)
        args = split_top(expr[open_ + 1 : end - 1], ",")
        out.append(expr[i:open_] + f"({args[0].strip()})")
        i = end
    return "".join(out) + expr[i:]


class RuleReader:
    """``TabFilament::toggle_options`` read as ``extract_slicer_process_schema.toggle_rules`` reads its rules."""

    def __init__(
        self, enums: Enumerators, plain: dict[str, dict[str, int]], known_helpers: dict, members: dict, groups: set[str]
    ):
        self.enums = enums
        self.groups = groups  # the titles of the groups the tab builds
        self.plain = plain
        self.known_helpers = known_helpers
        self.members = members
        self.locals: dict[str, str | dict[str, str]] = {}
        self.strings: dict[str, list[tuple[str, str]]] = {}
        self.pointers: dict[str, str] = {}
        self.scopes: list[dict[str, str]] = [{}]
        self.declared: list[set[str]] = [set()]
        self.state: dict[str, str] = {}
        self.titles: dict[str, list[tuple[str, str]]] = {}
        self.never: set[str] = set()  # fields the source greys out with a literal `false`, whatever holds
        self.notes: list[str] = []

    def names(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for scope in self.scopes:
            out.update(scope)
        return out

    def clean(self, expr: str) -> str:
        expr = " ".join(expr.split())
        for old, new in self.names().items():
            expr = re.sub(rf"(?<![\w\"]){old}(?![\w\"])", new, expr)
        for name, read in self.pointers.items():
            expr = re.sub(rf"\b{name}\s*->\s*values\s*\[[^\]]*\]", read, expr)
            expr = re.sub(rf"!\s*{name}\s*->\s*values\s*\.\s*empty\(\)", "true", expr)
            expr = re.sub(rf"\b{name}\s*->\s*values\s*\.\s*empty\(\)", "false", expr)
            fact = re.search(r'"(printer\.\w+)"', read)
            any_above = re.compile(
                rf"std::any_of\(\s*{name}\s*->\s*values\.begin\(\)\s*,\s*{name}\s*->\s*values\.end\(\)\s*,\s*"
                r"\[\]\s*\(\s*int\s+(\w+)\s*\)\s*\{\s*return\s+\1\s*>\s*(\d+)\s*&&\s*\1\s*!=\s*[\w:]+::nil_value\(\)\s*;\s*\}\s*\)"
            )
            if fact:
                expr = any_above.sub(lambda m, f=fact.group(1): f'(config->opt_int("{f}.max") > {m.group(2)})', expr)
            expr = re.sub(rf"\b{name}\s*->\s*value\b", f"{read}->value", expr)
            expr = re.sub(rf"(?<![\w.>\"]){name}(?![\w\"])(?!\s*->)", "true", expr)
        for _ in range(8):
            split = _ternary(expr)
            if not split:
                break
            cond, then, other = split
            expr = f"((({cond}) && ({then})) || (!({cond}) && ({other})))"
        for name, value in {**self.locals, **HELD}.items():
            if value in ("true", "false"):
                expr = re.sub(rf"(?<![\w\"]){name}(?![\w\"])", value, expr)
            found = (
                re.fullmatch(r'std::find_if\(.*og->title == "([^"]+)".*\)', value) if isinstance(value, str) else None
            )
            if found:  # a group looked up by its title: found when the tab builds it
                held = "true" if found.group(1) in self.groups else "false"
                expr = re.sub(rf"\b{name}\s*!=\s*[\w>\-]+\s*->\s*m_optgroups\.end\(\)", held, expr)
        expr = _first_arguments(expr)
        expr = self.enums.resolve(expand_helpers(_fold_strings(expr), self.known_helpers))
        for name, values in self.plain.items():
            expr = re.sub(rf"\b{name}::(\w+)\b", lambda m, v=values: str(v.get(m.group(1), m.group(0))), expr)
        return simplify(expr)

    def pairs(self, expr: str) -> list[tuple[str, str]] | None:
        """A text's value as ``(condition, text)`` pairs, the first that holds giving it."""
        expr = " ".join(expr.split())
        while expr.startswith("(") and balanced(expr, 0) == len(expr):
            expr = expr[1:-1].strip()
        text = string_expr(expr)
        if text is not None:
            return [("true", text)]
        name = self.names().get(expr, expr)
        if name in self.strings:
            return list(self.strings[name])
        split = _ternary(expr)
        if split:
            cond = self.clean(split[0])
            then, other = self.pairs(split[1]), self.pairs(split[2])
            if then is None or other is None:
                return None
            return [
                *((simplify(f"({cond}) && ({c})"), v) for c, v in then),
                *((simplify(f"!({cond}) && ({c})"), v) for c, v in other),
            ]
        return None

    def fresh(self, name: str) -> str:
        suffix = 2
        while f"{name}__{suffix}" in self.locals or f"{name}__{suffix}" in self.strings:
            suffix += 1
        return f"{name}__{suffix}"

    def declare(self, name: str, expr: str) -> None:
        self.declared[-1].add(name)
        pointer = re.fullmatch(r"\s*(config->option<[^;]*?>\s*\(\s*\"[\w.]+\"\s*\))\s*", expr)
        if pointer:
            self.pointers[name] = pointer.group(1)
            return
        texts = self.pairs(expr)
        if texts is not None:
            self.strings[name] = texts
            return
        value = HELD.get(name, self.clean(expr))
        if value in self.locals and value != name:  # another local's name: the same value, read where it is
            self.scopes[-1][name] = value
            return
        target = name
        if name in self.locals and self.locals[name] != value:
            target = self.fresh(name)
            self.scopes[-1][name] = target
        self.locals[target] = value

    def reassign(self, name: str, expr: str, context: list[str]) -> None:
        if name in HELD:
            self.notes.append(
                f"{name} is held; the source's assignment `{name} = {' '.join(expr.split())}` is not read"
            )
            return
        current = self.names().get(name, name)
        guard = simplify(" && ".join(f"({c})" for c in context)) if context else "true"
        if current in self.strings:
            texts = self.pairs(expr)
            if texts is None:
                self.notes.append(f"text {name} assigned in a form not read")
                return
            target = self.fresh(name)
            self.strings[target] = [*((simplify(f"({guard}) && ({c})"), v) for c, v in texts), *self.strings[current]]
        elif current in self.locals:
            value = self.clean(expr)
            target = self.fresh(name)
            self.locals[target] = {"if": guard, "then": value, "else": current} if context else value
            self.notes.append(f"{name} reassigned" + (f" under {guard}" if context else ""))
        else:
            self.notes.append(f"assignment to {name}, which is no local: not read")
            return
        depth = max((i for i, names in enumerate(self.declared) if name in names), default=0)
        self.scopes[depth][name] = target

    def condition(self, raw: str) -> str:
        parts = split_top(raw, ";")
        head, cond = (parts[0], parts[1]) if len(parts) == 2 else (raw, None)
        decl = _DECL_RE.match(head.strip()) if _LONE_EQUALS_RE.search(head) else None
        if decl:
            self.declare(decl.group(1), decl.group(2))
            return self.clean(cond if cond is not None else decl.group(1))
        return self.clean(raw)

    def toggle(self, kind: str, key: str, cond: str, context: list[str]) -> None:
        slot = f"{kind}:{key}"
        expr = f"({cond})"
        if context:
            guard = " && ".join(f"({c})" for c in context)
            expr = f"(({guard}) && {expr}) || (!({guard}) && ({self.state.get(slot, 'true')}))"
        self.state[slot] = f"({simplify(expr)})"

    def walk(self, nodes: list, context: list[str]) -> None:
        for node in nodes:
            if isinstance(node, Block):
                self.scopes.append({})
                self.declared.append(set())
                self.walk(node.body, context)
                self.declared.pop()
                self.scopes.pop()
            elif isinstance(node, If):
                cond = self.condition(node.cond)
                holds = _truth(cond)
                if holds is not False:
                    self.walk(node.then, context if holds else [*context, cond])
                if holds is not True:
                    self.walk(node.other, context if holds is False else [*context, f"!({cond})"])
            elif isinstance(node, For):
                loop = re.fullmatch(
                    r"(?:const\s+)?(?:auto|std::string|char\s*\*)\s*&{0,2}\s*(\w+)\s*:\s*\{(.*)\}", node.header, re.S
                )
                if not loop:
                    if any(isinstance(n, Stmt) and "toggle_" in n.text for n in node.body):
                        self.notes.append(f"a loop `for ({node.header})` that toggles: not read")
                    continue
                for key in re.findall(r'"(\w+)"', loop.group(2)):
                    self.walk(_bound_nodes(node.body, loop.group(1), f'"{key}"'), context)
            elif isinstance(node, Stmt):
                self.statement(node.text, context)

    def statement(self, text: str, context: list[str]) -> None:
        call = re.match(r"^(toggle_field|toggle_line)\s*\((.*)\)$", text, re.S)
        if call:
            args = split_top(call.group(2))
            key = re.fullmatch(r'"(\w+)"', args[0])
            if key and len(args) >= 2:
                if call.group(1) == "toggle_field" and args[1].strip() == "false" and not context:
                    self.never.add(key.group(1))
                self.toggle(call.group(1), key.group(1), self.clean(args[1]), context)
            else:
                self.notes.append(f"a toggle of {args[0]}: not read")
            return
        title = re.match(r"^(\w+)\s*->\s*set_name\((.*)\)$", text, re.S)
        if title:
            group = self.members.get(title.group(1))
            texts = self.pairs(title.group(2))
            if group is None or texts is None:
                self.notes.append(f"a group named by `{text[:100]}`: not read")
                return
            guard = " && ".join(f"({c})" for c in context) if context else "true"
            entries = [(simplify(f"({guard}) && ({c})"), v) for c, v in texts]
            self.titles[group] = [*(e for e in entries if e[0] != "false"), *self.titles.get(group, [])]
            return
        decl = _DECL_RE.match(text)
        if decl and not text.startswith("return"):
            self.declare(decl.group(1), decl.group(2))
            return
        assign = _ASSIGN_RE.match(text)
        if assign:
            self.reassign(assign.group(1), assign.group(2), context)
            return
        compound = _COMPOUND_RE.match(text)
        if compound and self.names().get(compound.group(1), compound.group(1)) in self.locals:
            note = f"compound assignment of {compound.group(1)} (`{text}`): not read"
            if not any(n.startswith(f"compound assignment of {compound.group(1)} ") for n in self.notes):
                self.notes.append(note)


def filament_rules(
    tab_src: str, print_config: str, enums: Enumerators, plain: dict, known_helpers: dict, members: dict, groups: set
) -> tuple[dict, list[str], list[str]]:
    """The rules, the fields the tab greys out by a literal ``false`` (never editable), and what was not read."""
    notes: list[str] = []
    body = function_body(tab_src, "void TabFilament::toggle_options()")
    overrides = re.search(r"update_filament_overrides_page\(([^;]*)\)\s*;", body)
    if overrides:
        signature = re.search(r"void TabFilament::update_filament_overrides_page\(([^)]*)\)", tab_src)
        inner = function_body(tab_src, "void TabFilament::update_filament_overrides_page(")
        params = _params(signature.group(1)) if signature else []
        args = [re.sub(r"^&\s*", "", a) for a in split_top(overrides.group(1)) if a]
        if len(params) == len(args):
            inner = bind(inner, params, args)
        else:
            notes.append("update_filament_overrides_page called with other arguments than it takes: not read")
        body = body[: overrides.start()] + "{" + inner + "}" + body[overrides.end() :]
    text = expand_named_loops(normalise(body, print_config, notes), notes)
    reader = RuleReader(enums, plain, known_helpers, members, groups)
    reader.walk(statements(text), [])
    locals_ = {**reader.locals, **HELD}
    by_condition: dict[tuple[str, str], list[str]] = {}
    for slot, expr in reader.state.items():
        kind, key = slot.split(":", 1)
        if expr != "(true)":
            fields = by_condition.setdefault((kind, expr), [])
            if key not in fields:
                fields.append(key)
    rules = [
        {"fields": fields, "enable_if": expr, **({"hide": True} if kind == "toggle_line" else {})}
        for (kind, expr), fields in by_condition.items()
    ]
    titles = {group: [{"if": c, "title": v} for c, v in pairs] for group, pairs in reader.titles.items()}
    data = {"locals": _used_locals(locals_, rules, titles), "rules": rules, "titles": titles}
    return data, sorted(reader.never), notes + reader.notes


def _names_in(text: str) -> set[str]:
    return set(re.findall(r"(?<![\w\".>])[A-Za-z_]\w*(?![\w\"])", re.sub(r'"(?:[^"\\]|\\.)*"', '""', text)))


def _used_locals(locals_: dict, rules: list[dict], titles: dict) -> dict:
    """The locals a rule or a title reads, directly or through another local."""
    wanted: set[str] = set()
    pending = [rule["enable_if"] for rule in rules] + [e["if"] for entries in titles.values() for e in entries]
    while pending:
        for name in _names_in(pending.pop()):
            if name in locals_ and name not in wanted:
                wanted.add(name)
                value = locals_[name]
                pending.extend([value] if isinstance(value, str) else value.values())
    return {name: value for name, value in locals_.items() if name in wanted}


def facts_of(rules: dict) -> dict[str, dict]:
    texts = [
        *(
            part
            for value in rules["locals"].values()
            for part in ([value] if isinstance(value, str) else value.values())
        ),
        *(rule["enable_if"] for rule in rules["rules"]),
        *(entry["if"] for entries in rules["titles"].values() for entry in entries),
    ]
    facts: dict[str, dict] = {}
    for text in texts:
        for name, source, key, reduce in _FACT_RE.findall(text):
            facts[name] = {"source": source, "key": key, **({reduce: True} if reduce else {})}
    return dict(sorted(facts.items()))


# --- Output -----------------------------------------------------------------------------------------------------------


def extract(source: Path) -> tuple[dict, list, dict, list[str]]:
    read = lambda path: strip_comments((source / path).read_text(encoding="utf-8", errors="replace"))  # noqa: E731
    print_config = read("src/libslic3r/PrintConfig.cpp")
    enums = Enumerators(enum_maps(print_config))
    headers = [
        strip_comments(p.read_text(encoding="utf-8", errors="replace"))
        for p in sorted((source / "src/libslic3r").glob("*.hpp"))
    ]
    defs, notes = option_defs(print_config, enums, constants([print_config, *headers]))
    override_defs(print_config, defs, notes)
    preset_keys = filament_preset_keys(read("src/libslic3r/Preset.cpp"))
    refused = server_refused_keys()
    unrefused = sorted((plugin_keys(print_config) & preset_keys) - refused)
    if unrefused:
        raise SystemExit(
            f"plugin keys a filament profile holds that a slice may still set: {', '.join(unrefused)} – add them to "
            "backend/app/services/process_overrides.py REFUSED_KEYS"
        )
    tab_src = read("src/slic3r/GUI/Tab.cpp")
    config_header = read("src/libslic3r/PrintConfig.hpp")
    reader = TabReader(tab_src, print_config, notes)
    pages = reader.read()
    plain = {name: values for name, values in plain_enums(headers).items() if name not in enums.maps}
    rules, never, rule_notes = filament_rules(
        tab_src,
        print_config,
        enums,
        plain,
        helpers(config_header),
        reader.members,
        {group["group"] for page in reader.pages for group in page["groups"]},
    )
    read_only, nullable_keys = _server_set("READ_ONLY_KEYS"), _server_set("NULLABLE_KEYS")

    tree = []
    for page in pages:
        groups = []
        for group in page["groups"]:
            options = []
            for key in group["options"]:
                prefix = next((p for p in LEFT_OUT_PREFIXES if key.startswith(p)), None)
                if key in LEFT_OUT:
                    notes.append(f"left out {key}: {LEFT_OUT[key]}")
                elif prefix:
                    notes.append(f"left out {key}: {LEFT_OUT_PREFIXES[prefix]}")
                elif key not in defs:
                    notes.append(f"tree names {key}, which no definition has")
                elif key not in preset_keys:
                    notes.append(f"tree names {key}, which a filament preset does not hold")
                elif defs[key]["mode"] != "develop":
                    options.append(key)
            if not options:
                continue
            entry = {"group": group["group"], "options": options}
            lines = [
                {**line, "options": [k for k in line["options"] if k in options]}
                for line in group.get("lines", [])
                if any(k in options for k in line["options"])
            ]
            if lines:
                entry["lines"] = lines
            groups.append(entry)
        if groups:
            tree.append({"page": page["page"], "icon": page["icon"], "groups": groups})
    shown = {key for page in tree for group in page["groups"] for key in group["options"]}

    # An option the tab adds only under a printer fact (`if (!m_single_hotend_change) line.append_option(…)`).
    for key, conds in reader.conditional.items():
        if key not in shown:
            continue
        written = []
        for cond in conds:
            for member, fact in reader.member_facts.items():
                cond = re.sub(rf"\b{member}\b", f"({fact})", cond)
            written.append(cond)
        if any(re.search(r"\bm_\w+", cond) for cond in written):
            notes.append(f"{key} is added under a condition not read: {' || '.join(written)}")
            continue
        rules["rules"].append(
            {"fields": [key], "enable_if": f"({simplify(' || '.join(f'({c})' for c in written))})", "hide": True}
        )

    unchecked = sorted(reader.nullable & shown - nullable_keys)
    if unchecked:
        raise SystemExit(
            f"the tab offers {', '.join(unchecked)} as «not overridden», which the server does not take as nil – add "
            "them to backend/app/services/filament_overrides.py NULLABLE_KEYS"
        )
    greyed = [key for key in never if key in shown and key not in read_only]
    if greyed:
        raise SystemExit(
            f"the tab never lets {', '.join(greyed)} change, which the server takes – add them to "
            "backend/app/services/filament_overrides.py READ_ONLY_KEYS"
        )

    referenced = set(shown)
    texts = [
        *(
            part
            for value in rules["locals"].values()
            for part in ([value] if isinstance(value, str) else value.values())
        ),
        *(rule["enable_if"] for rule in rules["rules"]),
    ]
    for text in texts:
        referenced.update(k for k in re.findall(r'"(\w+)"', text) if k in defs)
    keys = referenced | (preset_keys & defs.keys())
    keys = {k for k in keys if k not in LEFT_OUT and not any(k.startswith(p) for p in LEFT_OUT_PREFIXES)}
    schema = {}
    for key in sorted(keys):
        option = {f: defs[key][f] for f in KEEP if f in defs[key]}
        if key in reader.nullable:
            option["nullable"] = True
        if key in read_only:
            option["read_only"] = True
        schema[key] = option
    notes = [note for note in notes if not re.match(r"\w+: ", note) or note.split(":")[0] in schema]
    notes += [f"{key}: no label" for key in sorted(shown) if "label" not in schema[key]]
    notes += [f"{key}: no default" for key in sorted(shown) if "default" not in schema[key]]
    rules["rules"] = [
        {**rule, "fields": [f for f in rule["fields"] if f in schema]}
        for rule in rules["rules"]
        if any(f in schema for f in rule["fields"])
    ]
    shown_groups = {group["group"] for page in tree for group in page["groups"]}
    rules["titles"] = {group: entries for group, entries in rules["titles"].items() if group in shown_groups}
    rules["facts"] = facts_of(rules)
    return schema, tree, rules, notes + rule_notes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="the slicer's sources at its release")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    schema, tree, rules, notes = extract(args.source)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (
        ("filament-schema.json", schema),
        ("filament-ui-tree.json", tree),
        ("filament-toggle-rules.json", rules),
    ):
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        (args.out / name).write_text(text + "\n", encoding="utf-8", newline="\n")
    print(
        f"options: {len(schema)}, pages: {len(tree)}, rules: {len(rules['rules'])}, locals: {len(rules['locals'])}, "
        f"facts: {len(rules['facts'])}"
    )
    for note in notes:
        print(f"  {note}")


if __name__ == "__main__":
    main()
