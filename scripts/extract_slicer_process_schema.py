"""Extract a slicer's process-settings panel data from its own C++ sources.

Development only. Reads a Bambu Studio or OrcaSlicer checkout and writes what
the Slice dialog's settings panel renders for that slicer:

- ``process-schema.json`` – every option the panel shows or a rule reads, from
  ``PrintConfigDef`` (``src/libslic3r/PrintConfig.cpp``): type, mode, label,
  tooltip, side text, bounds, enum values and labels, default;
- ``process-ui-tree.json`` – pages, groups and their options in the order of
  the slicer's own process tab (``TabPrint::build`` in ``src/slic3r/GUI/Tab.cpp``),
  limited to the keys a process preset holds (``s_Preset_print_options`` in
  ``src/libslic3r/Preset.cpp``) and leaving out what only the slicer's developer
  mode shows;
- ``process-toggle-rules.json`` – when the slicer greys out or hides an option
  (``ConfigManipulation::toggle_print_fff_options``), as C++ expressions the
  panel's evaluator reads (``frontend/src/lib/slicerToggle.ts``).

The toggle rules are read as the slicer runs them: a later ``toggle_field`` of
a key replaces an earlier one, a ``toggle_line`` (hiding) and a ``toggle_field``
(greying) both leave a field unavailable, and a toggle inside an ``if`` counts
only while the condition holds. An enumerator is written as the value the
slicer serialises it as (``ipRectilinear`` is Bambu Studio's ``"zig-zag"``),
and the slicer's own helpers (``is_tree``, ``is_auto``) are expanded. What the
panel cannot know – the printer preset, the application, a value an ``if``
reassigns – is left in place for the evaluator to treat as unknown, which
leaves the field available. BamDude slices for Bambu Lab printers only, and the
panel edits the process preset, never an object's settings: ``is_BBL_Printer``
and ``is_global_config`` are true. A rule from ``toggle_line`` carries
``"hide": true`` – the slicer hides that line where a ``toggle_field`` only
greys the field out.

Read the release the slicer-api sidecar runs (its ``BAMBU_VERSION`` /
``ORCA_VERSION``), byte for byte, then extract it. From the repository root::

    git -C <BambuStudio clone> -c core.autocrlf=false -c core.eol=lf archive v02.09.02.65 \\
        src/libslic3r src/slic3r/GUI/Tab.cpp src/slic3r/GUI/ConfigManipulation.cpp | tar -x -C <dir>
    python scripts/extract_slicer_process_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

(OrcaSlicer: tag ``v2.5.4``, ``--out frontend/src/data/slicer/orcaslicer``.) Then
regenerate the translations with ``scripts/sync_slicer_translations.py``.

Prints what it could not read (a default, a bound, a key the tree names but the
definitions lack) for review; never writes anything but ``--out``.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# --- C++ source handling ------------------------------------------------------------------------------------------


def strip_comments(src: str) -> str:
    """The source without comments and without what the preprocessor leaves out (see ``preprocess``)."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c == '"' or c == "'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append(src[i : j + 1])
            i = j + 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return preprocess("".join(out))


def _directive_holds(directive: str, argument: str) -> bool:
    """Whether a conditional's branch is built: ``#if 1`` is, ``#if 0`` and every macro test are not.

    No macro these files test is defined in a release build of the slicer's settings
    (``HAS_PRESSURE_EQUALIZER``, platform and GUI-toolkit macros, ``HIDE_FIRST_SPLIT_LINE``),
    so ``#ifdef X`` is out and ``#ifndef X`` in.
    """
    if directive == "ifndef":
        return True
    if directive == "if":
        return argument.strip() == "1"
    return False


def preprocess(src: str) -> str:
    """``src`` with the branches of ``#if`` / ``#ifdef`` / ``#ifndef`` / ``#else`` the build leaves out removed."""
    kept, stack = [], []  # stack: (this branch is built, a branch of this conditional was already built)
    for line in src.split("\n"):
        directive = re.match(r"\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)", line)
        if not directive:
            if all(built for built, _ in stack):
                kept.append(line)
            continue
        name, argument = directive.group(1), directive.group(2)
        if name in ("if", "ifdef", "ifndef"):
            holds = _directive_holds(name, argument)
            stack.append((holds, holds))
        elif name == "elif" and stack:
            _, taken = stack.pop()
            holds = not taken and _directive_holds("if", argument)
            stack.append((holds, taken or holds))
        elif name == "else" and stack:
            _, taken = stack.pop()
            stack.append((not taken, True))
        elif name == "endif" and stack:
            stack.pop()
        kept.append("")  # Keep line numbers stable for a reader comparing with the source.
    return "\n".join(kept)


def constants(sources: list[str]) -> dict[str, str]:
    """Named literals a default or a bound may be written with.

    ``#define NAME literal`` of the slicer's headers and ``const int name = literal;``
    of ``PrintConfig.cpp`` (``def->min = -max_temp``).
    """
    out = {}
    for src in sources:
        for match in re.finditer(r"^\s*#\s*define\s+([A-Z_][A-Z0-9_]*)\s+(-?[\d.]+[fF]?|true|false)\s*$", src, re.M):
            out.setdefault(match.group(1), match.group(2))
        for match in re.finditer(
            r"\b(?:static\s+)?const(?:expr)?\s+(?:int|double|float|bool)\s+(\w+)\s*=\s*(-?[\d.]+[fF]?|true|false)\s*;",
            src,
        ):
            out.setdefault(match.group(1), match.group(2))
    return out


_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\", "r": "\r", "0": "\0"}


def c_string(literal_body: str) -> str:
    """A C string literal's body decoded: escapes, and ``\\uXXXX`` / ``\\xHH``."""
    out, i = [], 0
    while i < len(literal_body):
        c = literal_body[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        nxt = literal_body[i + 1 : i + 2]
        if nxt == "u":
            out.append(chr(int(literal_body[i + 2 : i + 6], 16)))
            i += 6
        elif nxt == "x":
            hex_digits = re.match(r"[0-9a-fA-F]+", literal_body[i + 2 :]).group(0)
            out.append(chr(int(hex_digits, 16)))
            i += 2 + len(hex_digits)
        else:
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
    return "".join(out)


_STRING_RE = re.compile(r'(?:u8)?"((?:[^"\\]|\\.)*)"')


def string_expr(expr: str) -> str | None:
    """The text of ``L("a" "b")``, ``_L(...)``, ``L_CONTEXT("s", "second")``, ``("a")``, ``u8"…"``.

    ``None`` for anything computed.
    """
    expr = expr.strip()
    while expr.startswith("(") and balanced(expr, 0) == len(expr):
        expr = expr[1:-1].strip()
    match = re.fullmatch(r"(_?(?:L|u8L|L_CONTEXT|_CTX))\s*\((.*)\)", expr, re.S)
    if match:
        expr = match.group(2).strip()
        if match.group(1) in ("L_CONTEXT", "_CTX"):
            expr = split_top(expr)[0]
    pieces = _STRING_RE.findall(expr)
    if not pieces or _STRING_RE.sub("", expr).strip():
        return None
    return "".join(c_string(p) for p in pieces)


def split_top(text: str, sep: str = ",") -> list[str]:
    """``text`` split at ``sep`` outside parentheses, braces, brackets and strings."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return [p.strip() for p in parts]


def balanced(text: str, start: int) -> int:
    """The index just past the bracket closing the one at ``start``."""
    opener = text[start]
    closer = {"(": ")", "{": "}", "[": "]"}[opener]
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ValueError(f"unbalanced {opener} at {start}")


def function_body(src: str, signature: str) -> str:
    """The body of the function whose definition starts with ``signature``."""
    at = src.index(signature)
    brace = src.index("{", at)
    return src[brace + 1 : balanced(src, brace) - 1]


# --- Statements ---------------------------------------------------------------------------------------------------


@dataclass
class Stmt:
    text: str


@dataclass
class If:
    cond: str
    then: list
    other: list = field(default_factory=list)


@dataclass
class For:
    header: str
    body: list


@dataclass
class Block:
    body: list


def statements(text: str) -> list:
    """C++ statements of a function body, with ``if`` / ``for`` / blocks kept as structure."""
    out, i, n = [], 0, len(text)

    def skip_ws(j: int) -> int:
        while j < n and text[j].isspace():
            j += 1
        return j

    def one(j: int) -> tuple[list, int]:
        j = skip_ws(j)
        if text.startswith("{", j):
            end = balanced(text, j)
            return [Block(statements(text[j + 1 : end - 1]))], end
        nodes, end = parse_at(j)
        return nodes, end

    def parse_at(j: int) -> tuple[list, int]:
        keyword = re.match(r"(if|for|while|else)\b", text[j:])
        if keyword and keyword.group(1) in ("if", "for", "while"):
            paren = skip_ws(j + len(keyword.group(1)))
            close = balanced(text, paren)
            head = text[paren + 1 : close - 1].strip()
            body, end = one(close)
            if keyword.group(1) == "if":
                node = If(head, body)
                after = skip_ws(end)
                if re.match(r"else\b", text[after:]):
                    node.other, end = one(after + 4)
                return [node], end
            if keyword.group(1) == "for":
                return [For(head, body)], end
            return [], end  # A while loop decides nothing the panel reads.
        if text.startswith("{", j):
            end = balanced(text, j)
            return [Block(statements(text[j + 1 : end - 1]))], end
        k, depth = j, 0
        while k < n:
            c = text[k]
            if c == '"':
                k += 1
                while k < n and text[k] != '"':
                    k += 2 if text[k] == "\\" else 1
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == ";" and depth == 0:
                break
            k += 1
        return [Stmt(" ".join(text[j:k].split()))], k + 1

    while True:
        i = skip_ws(i)
        if i >= n:
            break
        if text[i] == ";":
            i += 1
            continue
        nodes, i = parse_at(i)
        out.extend(nodes)
    return out


# --- Enumerations and helpers -------------------------------------------------------------------------------------


def enum_maps(src: str) -> dict[str, dict[str, str]]:
    """``s_keys_map_<Enum>``: each enum's enumerators and the text the slicer writes for them."""
    maps: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"static\s+(?:const\s+)?t_config_enum_values\s+s_keys_map_(\w+)\s*(?:=\s*)?\{", src):
        body_start = match.end() - 1
        body = src[body_start + 1 : balanced(src, body_start) - 1]
        entries = {}
        for entry in re.finditer(r'\{\s*"((?:[^"\\]|\\.)*)"\s*,\s*([^}]+?)\s*\}', body):
            enumerator = re.sub(r"^int\s*\((.*)\)$", r"\1", entry.group(2).strip())
            entries.setdefault(enumerator.split("::")[-1], c_string(entry.group(1)))
        maps[match.group(1)] = entries
    return maps


class Enumerators:
    """Writes a C++ enumerator in an expression as the value the slicer serialises it as."""

    def __init__(self, maps: dict[str, dict[str, str]]):
        self.maps = maps
        self.bare: dict[str, set[str]] = {}
        for entries in maps.values():
            for name, text in entries.items():
                self.bare.setdefault(name, set()).add(text)

    def text(self, symbol: str) -> str | None:
        parts = symbol.split("::")
        if len(parts) >= 2 and parts[-2] in self.maps:
            return self.maps[parts[-2]].get(parts[-1])
        texts = self.bare.get(parts[-1], set())
        return next(iter(texts)) if len(texts) == 1 else None

    def resolve(self, expr: str) -> str:
        def swap(match: re.Match) -> str:
            text = self.text(match.group(0))
            return json.dumps(text) if text is not None else match.group(0)

        pieces = re.split(r'("(?:[^"\\]|\\.)*")', expr)
        # Not a member (`->value`), a call (`opt_int(`) or a template argument's type.
        symbol = r"(?<![\w>.])[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*(?![\w(<])(?!\s*\()"
        return "".join(piece if piece.startswith('"') else re.sub(symbol, swap, piece) for piece in pieces)


def helpers(header: str) -> dict[str, tuple[list[str], str]]:
    """``inline bool name(Type a, …) { return …; }`` of the slicer's config header, as expressions."""
    out = {}
    for match in re.finditer(r"inline\s+bool\s+(\w+)\s*\(([^)]*)\)\s*\{\s*return\s+(.*?);\s*\}", header, re.S):
        params = [p.split()[-1].strip("&*") for p in split_top(match.group(2)) if p]
        body = " ".join(match.group(3).split())
        as_set = re.fullmatch(r"std::set<\w+>\s*\{([^}]*)\}\.count\((\w+)\)\s*!=\s*0", body)
        if as_set:
            members, subject = [m.strip() for m in as_set.group(1).split(",")], as_set.group(2)
            body = "(" + " || ".join(f"{subject} == {m}" for m in members) + ")"
        out[match.group(1)] = (params, f"({body})")
    return out


def expand_helpers(expr: str, known: dict[str, tuple[list[str], str]]) -> str:
    for _ in range(5):  # Helpers call helpers (is_tree_slim → is_tree): a few rounds settle them.
        changed = False
        for name, (params, body) in known.items():
            for match in list(re.finditer(rf"\b{name}\s*\(", expr))[::-1]:
                close = balanced(expr, match.end() - 1)
                args = split_top(expr[match.end() : close - 1])
                if len(args) != len(params):
                    continue
                text = body
                for param, arg in zip(params, args, strict=True):
                    text = re.sub(rf"\b{param}\b", f"({arg})" if not re.fullmatch(r"\w+", arg) else arg, text)
                expr = expr[: match.start()] + text + expr[close:]
                changed = True
        if not changed:
            break
    return expr


# --- PrintConfigDef -----------------------------------------------------------------------------------------------

_MODES = {"comSimple": "simple", "comAdvanced": "advanced", "comExpert": "expert", "comDevelop": "develop"}


def _number(text: str) -> int | float | str:
    text = text.strip()
    cleaned = re.sub(r"(?<=[\d.])[fF]$", "", text)
    cleaned = re.sub(r"\.$", "", cleaned)
    try:
        value = float(cleaned)
    except ValueError:
        return text
    return int(value) if value.is_integer() and "." not in text.rstrip("fF.") and "e" not in cleaned else value


def _float_or_percent(args: list[str]) -> str | None:
    if len(args) != 2:
        return None
    value = _number(args[0])
    if isinstance(value, str):
        return None
    shown = f"{value:g}" if isinstance(value, float) else str(value)
    return shown + "%" if args[1].strip() == "true" else shown


_VECTOR_BASE = {
    "Floats": "Float",
    "Ints": "Int",
    "Bools": "Bool",
    "Percents": "Percent",
    "Strings": "String",
    "FloatsOrPercents": "FloatOrPercent",
    "EnumsGeneric": "EnumGeneric",
}


def default_value(expr: str, enums: Enumerators, defines: dict[str, str] | None = None) -> tuple[bool, object]:
    """What ``set_default_value(new ConfigOption…(…))`` sets, as the schema writes it."""
    for name, value in (defines or {}).items():
        expr = re.sub(rf"\b{name}\b", value, expr)
    match = re.fullmatch(r"new\s+ConfigOption(\w+?)(?:Nullable)?\s*(<[^>]*>)?\s*([({])(.*)[)}]", expr.strip(), re.S)
    if not match:
        return False, None
    kind, args = match.group(1), match.group(4).strip()
    vector = kind in _VECTOR_BASE
    if args.startswith("{") and args.endswith("}"):
        args = args[1:-1]
    if args.startswith("std::vector") or args.startswith("std::initializer_list"):
        inner = args[args.index("{") + 1 : args.rindex("}")] if "{" in args else ""
        args = inner
    items = split_top(args) if args else []
    base = _VECTOR_BASE.get(kind, kind)

    def one(item: str):
        if base in ("Int", "Float", "Percent"):
            value = _number(item)
            return (True, value) if not isinstance(value, str) else (False, None)
        if base == "Bool":
            return (True, item in ("true", "1")) if item in ("true", "false", "1", "0") else (False, None)
        if base == "String":
            text = string_expr(item) if item else ""
            return (True, text) if text is not None else (False, None)
        if base in ("Enum", "EnumsGeneric", "EnumGeneric"):
            text = enums.text(item.strip())
            return (True, text) if text is not None else (False, None)
        if base == "FloatOrPercent":
            inner = re.fullmatch(r"FloatOrPercent\s*[({](.*)[)}]", item.strip())
            parts = split_top(inner.group(1)) if inner else None
            text = _float_or_percent(parts) if parts else None
            return (True, text) if text is not None else (False, None)
        return False, None

    if vector:
        values = []
        for item in items:
            ok, value = one(item)
            if not ok:
                return False, None
            values.append(value)
        return True, values
    if base == "FloatOrPercent":
        text = _float_or_percent(items)
        return (True, text) if text is not None else (False, None)
    if not items:
        return (True, "") if base == "String" else (False, None)
    return one(items[0])


def def_statements(block: str) -> list[str]:
    """The ``def->…;`` statements of one definition's stretch of source, whatever surrounds them."""
    out = []
    for start in re.finditer(r"(?<![\w>.])def->", block):
        i, depth = start.start(), 0
        while i < len(block):
            c = block[i]
            if c == '"':
                i += 1
                while i < len(block) and block[i] != '"':
                    i += 2 if block[i] == "\\" else 1
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == ";" and depth == 0:
                break
            i += 1
        out.append(" ".join(block[start.start() : i].split()))
    return out


def option_defs(src: str, enums: Enumerators, defines: dict[str, str]) -> tuple[dict[str, dict], list[str]]:
    """Every ``def = this->add(…)`` of ``PrintConfigDef`` with the fields the panel reads.

    A definition may take a field of an earlier one it named (``auto def_top_fill_pattern = def = …``,
    later ``def->enum_values = def_top_fill_pattern->enum_values``).
    """
    defs: dict[str, dict] = {}
    aliases: dict[str, str] = {}
    unread: list[str] = []
    # Every assignment of `def` ends the stretch of the one before: a definition made in a loop
    # (`this->add(opt_key, …)`) is no literal key's, and its statements are nobody's here.
    starts = list(re.finditer(r"(?<![\w>.])def\s*=(?!=)", src))
    for index, start in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(src)
        head = re.match(r'def\s*=\s*this->add(?:_nullable)?\(\s*"(\w+)"\s*,\s*(co\w+)\s*\)\s*;', src[start.start() :])
        if not head:
            continue
        block = src[start.start() + head.end() : end]
        key, kind = head.group(1), head.group(2)
        alias = re.search(r"auto\s+(\w+)\s*=\s*$", src[max(0, start.start() - 120) : start.start()])
        if alias:
            aliases[alias.group(1)] = key
        option: dict = {"type": kind, "mode": "simple"}
        enum_values, enum_labels = [], []
        for statement in def_statements(block):
            text = statement[len("def->") :]
            assign = re.fullmatch(r"(\w+)\s*=\s*(.*)", text, re.S)
            push = re.fullmatch(r"(enum_values|enum_labels)\.(?:push_back|emplace_back)\((.*)\)", text, re.S)
            borrowed = re.fullmatch(r"(\w+)\s*=\s*(\w+)->(\w+)", text)
            dflt = re.fullmatch(r"set_default_value\((.*)\)", text, re.S)
            if borrowed and borrowed.group(2) in aliases and borrowed.group(1) == borrowed.group(3):
                source = defs.get(aliases[borrowed.group(2)], {})
                field_name = borrowed.group(1)
                if field_name == "enum_values" and "enum_values" in source:
                    enum_values = list(source["enum_values"])
                elif field_name == "enum_labels" and "enum_labels" in source:
                    enum_labels = list(source["enum_labels"])
                elif field_name in source:
                    option[field_name] = source[field_name]
                elif field_name in KEEP:
                    unread.append(f"{key}: {text}")
            elif push:
                value = string_expr(push.group(2))
                (enum_values if push.group(1) == "enum_values" else enum_labels).append(value)
            elif dflt:
                ok, value = default_value(dflt.group(1), enums, defines)
                if ok:
                    option["default"] = value
                else:
                    unread.append(f"{key}: default {dflt.group(1)}")
            elif assign:
                name, value = assign.group(1), assign.group(2).strip()
                if name in ("label", "tooltip", "sidetext", "full_label", "category"):
                    text_value = string_expr(value)
                    if text_value is not None:
                        option[name] = text_value
                elif name in ("min", "max"):
                    named = re.fullmatch(r"(-?)\s*([A-Za-z_]\w*)", value)
                    if named and named.group(2) in defines:
                        value = named.group(1) + defines[named.group(2)]
                    option[name] = _number(value.replace("--", ""))
                    if isinstance(option[name], str):
                        unread.append(f"{key}: {name} {value}")
                elif name == "mode":
                    option["mode"] = _MODES.get(value, value)
        if enum_values and None not in enum_values:
            option["enum_values"] = enum_values
        if enum_labels and None not in enum_labels:
            option["enum_labels"] = enum_labels
        defs.setdefault(key, option)
    return defs, unread


# --- Preset keys and the process tab ------------------------------------------------------------------------------


def print_preset_keys(preset_src: str) -> set[str]:
    match = re.search(r"s_Preset_print_options\s*(?:=\s*)?\{", preset_src)
    body = preset_src[match.end() - 1 : balanced(preset_src, match.end() - 1)]
    return set(re.findall(r'"(\w+)"', body))


_TAB_OPTION_RE = re.compile(
    r"(?:append_single_option_line|create_single_option_line|get_option|create_line_with_widget"
    r'|append_nozzle_scaled_option|append_multi_nozzle_auto_line)\s*\((?:[^"()]*,\s*)?"(\w+)"'
)


def process_tab(tab_src: str) -> list[dict]:
    """``TabPrint::build``'s pages, groups and option keys in order, as the process preset's tab shows them."""
    body = function_body(tab_src, "void TabPrint::build()")
    pages: list[dict] = []

    def walk(nodes: list) -> None:
        for node in nodes:
            if isinstance(node, Block):
                walk(node.body)
            elif isinstance(node, If):
                cond = node.cond.replace(" ", "")
                if "m_type!=Preset::TYPE_PRINT" in cond:
                    walk(node.other)
                elif "m_type==Preset::TYPE_PRINT" in cond:
                    walk(node.then)
                else:
                    walk(node.then)
                    walk(node.other)
            elif isinstance(node, For):
                walk(node.body)
            elif isinstance(node, Stmt):
                text = node.text
                page = re.search(r'add_options_page\(\s*_?L\("((?:[^"\\]|\\.)*)"\)\s*,\s*"([^"]*)"', text)
                group = re.search(r'new_optgroup\(\s*_?L\("((?:[^"\\]|\\.)*)"\)', text)
                if page:
                    pages.append({"page": c_string(page.group(1)), "icon": page.group(2), "groups": []})
                elif group and pages:
                    pages[-1]["groups"].append({"group": c_string(group.group(1)), "options": []})
                elif re.search(r"=\s*\[", text):
                    continue  # A lambda's own body names no option of the tab.
                elif pages and pages[-1]["groups"]:
                    options = pages[-1]["groups"][-1]["options"]
                    for match in _TAB_OPTION_RE.finditer(text):
                        # `get_option` adds a key only into a line; elsewhere it adjusts one already shown.
                        if match.group(0).startswith("get_option") and "append_option" not in text:
                            continue
                        if match.group(1) not in options:
                            options.append(match.group(1))

    walk(statements(body))
    return pages


# --- Toggle rules -------------------------------------------------------------------------------------------------

_DECL_RE = re.compile(
    r"^(?:const\s+)?(?:[A-Za-z_][\w:]*(?:\s*<.*>)?)(?:\s+|\s*[&*]+\s*)([A-Za-z_]\w*)\s*=\s*(.+)$", re.S
)
_CALL_RE = re.compile(r"^(toggle_field|toggle_line)\s*\((.*)\)$", re.S)


def substitute(nodes: list, var: str, key: str) -> list:
    """A loop body with its variable written as the key of one round (``for (auto el : {"a", "b"})``)."""
    quoted = f'"{key}"'

    def text(value: str) -> str:
        return re.sub(rf"(?<![\w\"]){var}(?![\w\"])", quoted, value)

    out = []
    for node in nodes:
        if isinstance(node, Stmt):
            out.append(Stmt(text(node.text)))
        elif isinstance(node, If):
            out.append(If(text(node.cond), substitute(node.then, var, key), substitute(node.other, var, key)))
        elif isinstance(node, For):
            out.append(For(text(node.header), substitute(node.body, var, key)))
        elif isinstance(node, Block):
            out.append(Block(substitute(node.body, var, key)))
    return out


def toggle_rules(manip_src: str, config_header: str, enums: Enumerators) -> dict:
    body = function_body(manip_src, "void ConfigManipulation::toggle_print_fff_options(")
    known_helpers = helpers(config_header)
    locals_: dict[str, str] = {}
    renamed_scopes: list[dict[str, str]] = [{}]
    state: dict[str, str] = {}  # key -> the expression the last toggle of each kind left it enabled by

    def clean(expr: str) -> str:
        expr = " ".join(expr.split())
        for scope in renamed_scopes:
            for old, new in scope.items():
                expr = re.sub(rf"(?<![\w\"]){old}(?![\w\"])", new, expr)
        return enums.resolve(expand_helpers(expr, known_helpers))

    def declare(name: str, expr: str) -> None:
        # A lambda (`auto f = [](InfillPattern p) { return …; };`) is a helper,
        # expanded where it is called, as the header's inline helpers are.
        lam = re.fullmatch(r"\[\]\s*\(([^)]*)\)\s*\{\s*return\s+(.*?);\s*\}", " ".join(expr.split()), re.S)
        if lam:
            params = [p.split()[-1].strip("&*") for p in split_top(lam.group(1)) if p]
            known_helpers[name] = (params, f"({clean(lam.group(2))})")
            return
        target = name
        if name in locals_ and locals_[name] != clean(expr):
            suffix = 2
            while f"{name}__{suffix}" in locals_:
                suffix += 1
            target = f"{name}__{suffix}"
            renamed_scopes[-1][name] = target
        locals_[target] = clean(expr)

    def toggle(kind: str, key: str, cond: str, context: list[str]) -> None:
        slot = f"{kind}:{key}"
        expr = f"({cond})"
        if context:
            guard = " && ".join(f"({c})" for c in context)
            previous = state.get(slot, "true")
            expr = f"(({guard}) && {expr}) || (!({guard}) && ({previous}))"
        state[slot] = expr

    def walk(nodes: list, context: list[str]) -> None:
        for node in nodes:
            if isinstance(node, Block):
                renamed_scopes.append({})
                walk(node.body, context)
                renamed_scopes.pop()
            elif isinstance(node, If):
                cond = clean(node.cond)
                walk(node.then, [*context, cond])
                walk(node.other, [*context, f"!({cond})"])
            elif isinstance(node, For):
                loop = re.fullmatch(r"(?:const\s+)?auto\s*&{0,2}\s*(\w+)\s*:\s*\{(.*)\}", node.header, re.S)
                if not loop:
                    continue
                var, keys = loop.group(1), re.findall(r'"(\w+)"', loop.group(2))
                for key in keys:
                    walk(substitute(node.body, var, key), context)
            elif isinstance(node, Stmt):
                call = _CALL_RE.match(node.text)
                if call:
                    args = split_top(call.group(2))
                    key = re.fullmatch(r'"(\w+)"', args[0])
                    if key and len(args) >= 2:
                        toggle(call.group(1), key.group(1), clean(args[1]), context)
                    continue
                decl = _DECL_RE.match(node.text)
                if decl and not node.text.startswith("return"):
                    declare(decl.group(1), decl.group(2))

    walk(statements(body), [])

    # BamDude slices for Bambu Lab printers only, and the panel edits the process preset,
    # never an object's or a plate's settings.
    locals_["is_BBL_Printer"] = "true"
    locals_["is_global_config"] = "true"

    by_condition: dict[tuple[str, str], list[str]] = {}
    for slot, expr in state.items():
        kind, key = slot.split(":", 1)
        if expr != "(true)":
            fields = by_condition.setdefault((kind, expr), [])
            if key not in fields:
                fields.append(key)
    # A line the slicer switches off is hidden (`toggle_line`), a field only greyed out (`toggle_field`).
    rules = [
        {"fields": fields, "enable_if": expr, **({"hide": True} if kind == "toggle_line" else {})}
        for (kind, expr), fields in by_condition.items()
    ]
    return {"locals": locals_, "rules": rules}


# --- Output -------------------------------------------------------------------------------------------------------

KEEP = ("type", "mode", "label", "tooltip", "sidetext", "min", "max", "enum_values", "enum_labels", "default")


def extract(source: Path) -> tuple[dict, list, dict, list[str]]:
    read = lambda path: strip_comments((source / path).read_text(encoding="utf-8", errors="replace"))  # noqa: E731
    print_config = read("src/libslic3r/PrintConfig.cpp")
    enums = Enumerators(enum_maps(print_config))
    headers = [
        strip_comments(p.read_text(encoding="utf-8", errors="replace"))
        for p in (source / "src/libslic3r").glob("*.hpp")
    ]
    defs, notes = option_defs(print_config, enums, constants([print_config, *headers]))
    preset_keys = print_preset_keys(read("src/libslic3r/Preset.cpp"))
    pages = process_tab(read("src/slic3r/GUI/Tab.cpp"))
    rules = toggle_rules(read("src/slic3r/GUI/ConfigManipulation.cpp"), read("src/libslic3r/PrintConfig.hpp"), enums)

    tree = []
    for page in pages:
        groups = []
        for group in page["groups"]:
            options = []
            for key in group["options"]:
                if key not in defs:
                    notes.append(f"tree names {key}, which no definition has")
                elif key not in preset_keys:
                    notes.append(f"tree names {key}, which a process preset does not hold")
                elif defs[key]["mode"] != "develop":  # The slicer's developer mode is no tier of the panel.
                    options.append(key)
            if options:
                groups.append({"group": group["group"], "options": options})
        if groups:
            tree.append({"page": page["page"], "icon": page["icon"], "groups": groups})

    referenced = {key for page in tree for group in page["groups"] for key in group["options"]}
    texts = [*rules["locals"].values(), *(rule["enable_if"] for rule in rules["rules"])]
    for text in texts:
        referenced.update(k for k in re.findall(r'"(\w+)"', text) if k in defs and k in preset_keys)
    schema = {key: {f: defs[key][f] for f in KEEP if f in defs[key]} for key in sorted(referenced)}
    notes = [note for note in notes if not re.match(r"\w+: ", note) or note.split(":")[0] in schema]
    notes += [f"{key}: no label" for key, option in schema.items() if "label" not in option]
    notes += [f"{key}: no default" for key, option in schema.items() if "default" not in option]
    rules["rules"] = [
        {**rule, "fields": [f for f in rule["fields"] if f in schema]}
        for rule in rules["rules"]
        if any(f in schema for f in rule["fields"])
    ]
    return schema, tree, rules, notes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="the slicer's sources at its release")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    schema, tree, rules, notes = extract(args.source)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (
        ("process-schema.json", schema),
        ("process-ui-tree.json", tree),
        ("process-toggle-rules.json", rules),
    ):
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        (args.out / name).write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"options: {len(schema)}, pages: {len(tree)}, rules: {len(rules['rules'])}, locals: {len(rules['locals'])}")
    for note in notes:
        print(f"  {note}")


if __name__ == "__main__":
    main()
