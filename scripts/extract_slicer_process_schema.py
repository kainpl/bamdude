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
and the slicer's own helpers (``is_tree``, ``is_auto``) are expanded. A local
the source assigns again is a new value from there on – under an ``if``, a
choice between the new value and the old one by the condition, which the
evaluator decides or, when it cannot, leaves unknown. What the panel cannot
know – a printer preset's own value, the project, the application – is left in
place for the evaluator to treat as unknown, which leaves the field available.

BamDude slices for Bambu Lab printers only, and the panel edits the process
preset, never an object's settings: ``is_BBL_Printer`` and ``is_global_config``
are true, and a printer fact every Bambu Lab machine profile of the release
shares is held at that value (``MACHINE_FACTS``: the G-code flavour is
``marlin``, no printer is a belt printer), checked against the profiles in
``resources/profiles/BBL/machine`` – a release where one differs stops the
extraction. A rule from ``toggle_line`` carries ``"hide": true`` – the slicer
hides that line where a ``toggle_field`` only greys the field out.

The process tab adds a line by the option's key or through an ``Option``
object (``option = optgroup->get_option("x"); … append_single_option_line(option)``);
both are read. A key the panel does not offer is left out by name
(``LEFT_OUT``, with the reason) and printed. Where the tab narrows a field's
choices by another setting (``TabPrint::toggle_options``: Support style by the
support type; in OrcaSlicer also the wipe tower wall by the printer's vendor and
Brim type's «Leading edge only» by a belt printer), the narrowing is written
beside the rules as ``choices``; a field narrowed in a form not read is printed.

Read the release the slicer-api sidecar runs (its ``BAMBU_VERSION`` /
``ORCA_VERSION``), byte for byte, then extract it. From the repository root::

    git -C <BambuStudio clone> -c core.autocrlf=false -c core.eol=lf archive v02.09.02.65 \\
        src/libslic3r src/slic3r/GUI/Tab.cpp src/slic3r/GUI/ConfigManipulation.cpp \\
        resources/profiles/BBL/machine | tar -x -C <dir>
    python scripts/extract_slicer_process_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

(OrcaSlicer: tag ``v2.5.4``, ``--out frontend/src/data/slicer/orcaslicer``.) Then
regenerate the translations with ``scripts/sync_slicer_translations.py``.

Prints what it could not read (a default, a bound, a key the tree names but the
definitions lack) for review; never writes anything but ``--out``.
"""

from __future__ import annotations

import argparse
import ast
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


# Keys the process tab shows that the panel leaves out, and why. Printed on every extraction.
LEFT_OUT = {
    "post_process": "names programs to run on the exported G-code; the server refuses it (process_overrides)",
    "slicing_pipeline_plugin": "names a plugin to run; the server refuses it, and the sidecar has no plugins",
    "print_plugin_config_overrides": "configures plugins; the server refuses it, and the sidecar has no plugins",
    "filename_format": "names the exported file; BamDude names the slice's file",
    "process_change_extrusion_role_gcode": "G-code text of many lines; the panel's field holds one line",
    "small_area_infill_flow_compensation_model": "a table of many lines; the panel's field holds one line",
    "process_notes": "a note of many lines that changes nothing the slice prints",
    "notes": "a note of many lines that changes nothing the slice prints",
}

_OPTION_OBJECT_RE = re.compile(r'^(?:Option\s+)?option\s*=\s*optgroup->get_option\(\s*"(\w+)"\s*\)$')
_APPEND_OPTION_OBJECT_RE = re.compile(r"append_single_option_line\(\s*option\s*[,)]")


def process_tab(tab_src: str) -> list[dict]:
    """``TabPrint::build``'s pages, groups and option keys in order, as the process preset's tab shows them."""
    body = function_body(tab_src, "void TabPrint::build()")
    pages: list[dict] = []
    held_option: list[str] = []  # the key of the last `option = optgroup->get_option("x")`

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
                elif _OPTION_OBJECT_RE.match(text):
                    held_option[:] = [_OPTION_OBJECT_RE.match(text).group(1)]
                elif _APPEND_OPTION_OBJECT_RE.search(text) and held_option and pages and pages[-1]["groups"]:
                    options = pages[-1]["groups"][-1]["options"]
                    if held_option[0] not in options:
                        options.append(held_option[0])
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
_ASSIGN_RE = re.compile(r"^([A-Za-z_]\w*)\s*=(?!=)\s*(.+)$", re.S)
_COMPOUND_RE = re.compile(r"^([A-Za-z_]\w*)\s*([-+*/|&^])=\s*(.+)$", re.S)
_LONE_EQUALS_RE = re.compile(r"(?<![=!<>])=(?!=)")

# BamDude slices for Bambu Lab printers only, and the panel edits the process preset, never an object's or a
# plate's settings.
HELD = {"is_BBL_Printer": "true", "is_global_config": "true"}

# A local reading a printer fact that every Bambu Lab machine profile of the release shares: the local, the
# machine option, the value the profiles write and the value the local holds as an expression.
MACHINE_FACTS = {
    "gcflavor": ("gcode_flavor", "marlin", '"marlin"'),
    "is_belt_printer": ("belt_printer", "0", "false"),
}


def bbl_machine_facts(source: Path, defs: dict[str, dict]) -> dict[str, str]:
    """``MACHINE_FACTS`` checked against the release's Bambu Lab machine profiles: local -> held expression.

    A fact holds when every profile that writes the option writes that value, and the option's default is that
    value when no profile writes it. A release where one does not hold stops the extraction: the panel would hide
    or show a field for a printer it does not describe.
    """
    folder = source / "resources" / "profiles" / "BBL" / "machine"
    profiles = sorted(folder.glob("*.json"))
    if not profiles:
        raise SystemExit(f"no Bambu Lab machine profiles under {folder}: extract resources/profiles/BBL/machine too")
    written: dict[str, set[str]] = {}
    for path in profiles:
        profile = json.loads(path.read_text(encoding="utf-8"))
        for _, (option, _, _) in MACHINE_FACTS.items():
            if option in profile:
                value = profile[option]
                written.setdefault(option, set()).add(value[0] if isinstance(value, list) and value else str(value))
    held = {}
    for local, (option, value, expression) in MACHINE_FACTS.items():
        seen = written.get(option)
        if seen is None:
            default = defs.get(option, {}).get("default")
            seen = (
                {"1" if default is True else "0" if default is False else str(default)} if option in defs else {value}
            )
        if seen != {value}:
            raise SystemExit(f"Bambu Lab machine profiles write {option} = {sorted(seen)}, not only {value!r}")
        held[local] = expression
    return held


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


def toggle_rules(
    manip_src: str, config_header: str, enums: Enumerators, held_facts: dict[str, str]
) -> tuple[dict, list[str]]:
    body = function_body(manip_src, "void ConfigManipulation::toggle_print_fff_options(")
    known_helpers = helpers(config_header)
    held = {**HELD, **held_facts}
    locals_: dict[str, str | dict[str, str]] = {}
    renamed_scopes: list[dict[str, str]] = [{}]
    declared: list[set[str]] = [set()]  # the names each open block declares
    state: dict[str, str] = {}  # key -> the expression the last toggle of each kind left it enabled by
    notes: list[str] = []

    def names() -> dict[str, str]:
        """What each local is called from here: an inner block's name for it wins over an outer one's."""
        out: dict[str, str] = {}
        for scope in renamed_scopes:
            out.update(scope)
        return out

    def clean(expr: str) -> str:
        expr = " ".join(expr.split())
        for old, new in names().items():
            expr = re.sub(rf"(?<![\w\"]){old}(?![\w\"])", new, expr)
        return enums.resolve(expand_helpers(expr, known_helpers))

    def fresh(name: str) -> str:
        suffix = 2
        while f"{name}__{suffix}" in locals_:
            suffix += 1
        return f"{name}__{suffix}"

    def declare(name: str, expr: str) -> None:
        # A lambda (`auto f = [](InfillPattern p) { return …; };`) is a helper,
        # expanded where it is called, as the header's inline helpers are.
        lam = re.fullmatch(r"\[\]\s*\(([^)]*)\)\s*\{\s*return\s+(.*?);\s*\}", " ".join(expr.split()), re.S)
        if lam:
            params = [p.split()[-1].strip("&*") for p in split_top(lam.group(1)) if p]
            known_helpers[name] = (params, f"({clean(lam.group(2))})")
            return
        declared[-1].add(name)
        value = held.get(name, clean(expr))
        target = name
        if name in locals_ and locals_[name] != value:
            target = fresh(name)
            renamed_scopes[-1][name] = target
        locals_[target] = value

    def reassign(name: str, expr: str, context: list[str]) -> None:
        """``name = expr;`` of a local: a new value from here on, chosen by the conditions it stands under."""
        if name in held:
            notes.append(f"{name} is held; the source's assignment `{name} = {' '.join(expr.split())}` is not read")
            return
        current = names().get(name, name)
        if current not in locals_:
            notes.append(f"assignment to {name}, which is no local: not read")
            return
        value = clean(expr)
        target = fresh(name)
        if context:
            guard = " && ".join(f"({c})" for c in context)
            locals_[target] = {"if": guard, "then": value, "else": current}
            notes.append(f"{name} reassigned under {guard}")
        else:
            locals_[target] = value
            notes.append(f"{name} reassigned")
        depth = max((i for i, names in enumerate(declared) if name in names), default=0)
        renamed_scopes[depth][name] = target

    def condition(raw: str) -> str:
        """An ``if``'s condition; an initialiser in it (``if (T x = e; cond)``, ``if (T *x = e)``) declares ``x``."""
        parts = split_top(raw, ";")
        head, cond = (parts[0], parts[1]) if len(parts) == 2 else (raw, None)
        decl = _DECL_RE.match(head.strip()) if _LONE_EQUALS_RE.search(head) else None
        if decl:
            declare(decl.group(1), decl.group(2))
            return clean(cond if cond is not None else decl.group(1))
        return clean(raw)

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
                declared.append(set())
                walk(node.body, context)
                declared.pop()
                renamed_scopes.pop()
            elif isinstance(node, If):
                cond = condition(node.cond)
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
                    continue
                assign = _ASSIGN_RE.match(node.text)
                if assign:
                    reassign(assign.group(1), assign.group(2), context)
                    continue
                compound = _COMPOUND_RE.match(node.text)
                if compound and names().get(compound.group(1), compound.group(1)) in locals_:
                    notes.append(f"compound assignment `{node.text}` of a local: not read")

    walk(statements(body), [])

    # Parameters and members the function reads, not locals it declares.
    locals_.update(HELD)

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
    return {"locals": locals_, "rules": rules}, notes


_PICK_RE = r"auto\s*&\s*set\s*=\s*(.+?)\?\s*(\w+)\s*:\s*(\w+)\s*;"
_SKIP_RE = r'if\s*\(\s*def->enum_values\[\s*\w+\s*\]\s*==\s*"(\w+)"\s*&&\s*!\s*(\w+)\s*\)\s*continue\s*;'


def _narrowings(text: str) -> int:
    """How many statements narrow a field's choices: a list picked by a condition, or a choice skipped by one."""
    picks = len(re.findall(r"auto\s*&\s*set\s*=", text))
    skips = len(re.findall(r"def->enum_values\[[^\]]*\][^;{}]*continue\s*;", text))
    return picks + skips


def _condition_read(cond: str, held: dict[str, str]) -> bool:
    """Whether a choice condition names only settings (``config->opt…("key")``) and held facts."""
    rest = re.sub(r'config->\w+(?:<[^>]*>)?\(\s*"\w+"\s*\)', " ", cond)
    rest = re.sub(r'"[^"]*"', " ", rest)
    for name in held:
        rest = re.sub(rf"(?<![\w\"]){name}(?![\w\"])", " ", rest)
    return not re.search(r"[A-Za-z_]", re.sub(r"\b(true|false)\b", " ", rest))


def _picked_set(
    key: str, block: str, config_header: str, enums: Enumerators, held: dict[str, str]
) -> dict | str | None:
    """One of two lists of enumerators, picked by a condition (``auto& set = cond ? a : b``)."""
    pick = re.search(_PICK_RE, block)
    if not pick:
        return None
    sets = {
        name: [enums.text(symbol.strip()) for symbol in members.split(",") if symbol.strip()]
        for name, members in re.findall(r"std::vector<int>\s+(\w+)\s*=\s*\{([^}]*)\}", block)
    }
    if pick.group(2) not in sets or pick.group(3) not in sets:
        return f"toggle_options narrows {key} by lists it does not name in the block: not read"
    if any(value is None for name in (pick.group(2), pick.group(3)) for value in sets[name]):
        return f"toggle_options names a {key} enumerator with no text: not read"
    local_reads = {
        name: expr.replace("m_config->", "config->")
        for name, expr in re.findall(r"auto\s+(\w+)\s*=\s*(m_config->[^;]+);", block)
    }
    cond = " ".join(pick.group(1).split())
    # A fact the tab asks its config manipulation for is the one the toggle rules hold.
    cond = re.sub(r"m_config_manipulation\.get_(\w+)\(\)", r"\1", cond)
    for name, expr in local_reads.items():
        cond = re.sub(rf"(?<![\w\"]){name}(?![\w\"])", expr, cond)
    cond = enums.resolve(expand_helpers(cond, helpers(config_header)))
    if not _condition_read(cond, held):
        return f"toggle_options narrows {key} by `{cond}`, which names what the panel cannot know: not read"
    return {"field": key, "if": cond, "then": sets[pick.group(2)], "else": sets[pick.group(3)]}


def _left_out_choice(
    key: str, block: str, enums: Enumerators, defs: dict[str, dict], held: dict[str, str]
) -> dict | str | None:
    """Every choice but one, which is offered only by a condition (``if (… == "x" && !offer) continue;``).

    The condition's ``current == <that choice>`` keeps a value already set, as the panel always does; what is
    left must be a held fact the block reads from the printer preset by the fact's own option.
    """
    skip = re.search(_SKIP_RE, block)
    if not skip:
        return None
    value, flag = skip.groups()
    offer = re.search(rf"\bbool\s+{flag}\s*=\s*([^;]+);", block)
    # The declaration is the flag's only assignment: one assigned again (`flag = flag || …`) is decided by more
    # than the declaration says.
    if len(re.findall(rf"(?<![\w.>]){flag}\s*(?:\|\||&&|[|&])?=(?!=)", block)) > 1:
        return f"toggle_options assigns {key}'s flag `{flag}` again: not read"
    choices = defs.get(key, {}).get("enum_values")
    if not offer or not choices or value not in choices:
        return f"toggle_options leaves {key} {value!r} out by a condition not read"
    current = re.search(rf'auto\s+(\w+)\s*=\s*m_config->opt_enum<\w+>\(\s*"{key}"\s*\)\s*;', block)
    terms = []
    for term in (t.strip() for t in offer.group(1).split("||")):
        kept = re.fullmatch(r"(\w+)\s*==\s*(\w+)", term)
        if current and kept and kept.group(1) == current.group(1) and enums.text(kept.group(2)) == value:
            continue  # The value already set stays offered: the panel keeps it.
        fact = MACHINE_FACTS.get(term)
        if term in HELD or (term in held and fact and f'"{fact[0]}"' in block):
            terms.append(term)
        else:
            return f"toggle_options offers {key} {value!r} by `{term}`, which the panel cannot know: not read"
    return {
        "field": key,
        "if": " || ".join(terms) or "false",
        "then": list(choices),
        "else": [choice for choice in choices if choice != value],
    }


def choice_sets(
    tab_src: str, config_header: str, enums: Enumerators, defs: dict[str, dict], held: dict[str, str]
) -> tuple[list[dict], list[str]]:
    """``TabPrint::toggle_options``: every field whose choices the tab narrows by another setting.

    Two forms are read. One of two lists picked by a condition: both slicers offer Support style's grid and snug
    styles for normal supports and the tree styles for tree supports (``is_tree(support_type)``), and OrcaSlicer
    no Cone wipe tower wall on a Bambu Lab printer (``get_is_BBL_Printer()``, held). Every choice but one, offered
    only by a condition: OrcaSlicer's Brim type «Leading edge only» on a belt printer (held false) or when it is
    already set. Written as the condition and the values offered when it holds and when it does not.

    Every narrowing statement (a list picked, a choice skipped) must be read whole or printed: a field's block is
    read only when it holds exactly one, a flag assigned again is not read, a narrowing before the first field
    is printed, and a field is found by ``get_field("x"`` whatever follows it.
    """
    body = function_body(tab_src, "void TabPrint::toggle_options()")
    fields = list(re.finditer(r'get_field\(\s*"(\w+)"', body))
    if not fields:
        return [], ["toggle_options narrows no field's choices"]
    choices: list[dict] = []
    notes: list[str] = []
    if _narrowings(body[: fields[0].start()]):
        notes.append("toggle_options narrows a choice before its first field: not read")
    for i, found in enumerate(fields):
        key = found.group(1)
        block = body[found.end() : fields[i + 1].start() if i + 1 < len(fields) else len(body)]
        if _narrowings(block) > 1:
            notes.append(f"toggle_options narrows {key} in more than one statement: not read")
            continue
        read = _picked_set(key, block, config_header, enums, held) or _left_out_choice(key, block, enums, defs, held)
        if read is None:
            notes.append(f"toggle_options narrows {key} in a form not read")
        elif isinstance(read, str):
            notes.append(read)
        else:
            choices.append(read)
    return choices, notes


# --- What the command line refuses besides the range ---------------------------------------------------------------

_VALIDATE_SIGNATURE = "std::map<std::string, std::string> validate(const FullPrintConfig &cfg, bool under_cli)"
_NUM = r"-?\d+(?:\.\d+)?\.?"
_OPERAND = r'cfg\s*\.\s*(?:get_abs_value\(\s*"(?P<abs>\w+)"\s*\)|(?P<key>\w+)(?:\s*\.\s*value)?)'
_COMPARE_RE = re.compile(rf"{_OPERAND}\s*(?P<op><=|<|>=|>|!=|==)\s*(?P<num>{_NUM})")
_TRUTHY_RE = re.compile(rf"{_OPERAND}")
_ENUM_SELF_RE = re.compile(
    r'!\s*print_config_def\.get\(\s*"(\w+)"\s*\)->has_enum_value\(\s*cfg\.(\w+)\.serialize\(\)\s*\)'
)
_NEVER_RE = re.compile(
    r'fabs\(\s*fmod\(\s*cfg\.get_abs_value\(\s*"(\w+)"\s*\)\s*,\s*(\w+)\s*\)\s*\)\s*>\s*([\d.]+(?:e-?\d+)?)'
)
_REQUIRES_RE = re.compile(r"cfg\s*\.\s*(\w+)(?:\s*\.\s*value)?\s*&&\s*under_cli")
_FULL_DENSITY_RE = re.compile(
    r"fabs\(\s*cfg\.(\w+)\.value\s*-\s*(\d+)\.?\s*\)\s*<\s*EPSILON\s*&&\s*"
    r'!\s*print_config_def\.get\(\s*"(\w+)"\s*\)->has_enum_value\(\s*cfg\.(\w+)\.serialize\(\)\s*\)'
)
_RANGE_LOOP_RE = re.compile(r"for\s*\(\s*const\s+std::string\s*&\s*opt_key\s*:\s*cfg\.keys\(\)\s*\)\s*\{")


def _number_of(text: str) -> int | float:
    value = _number(text.rstrip("."))
    if isinstance(value, str):
        raise ValueError(text)
    return value


def _if_statements(body: str) -> list[dict]:
    """Every ``if (…)`` of a function body: its condition, and the span of the statement or block it governs."""
    out = []
    for match in re.finditer(r"\bif\s*\(", body):
        close = balanced(body, match.end() - 1)
        after = close + len(body[close:]) - len(body[close:].lstrip())
        end = balanced(body, after) if body[after : after + 1] == "{" else body.index(";", after) + 1
        out.append({"start": match.start(), "cond": " ".join(body[match.end() : close - 1].split()), "end": end})
    return out


def _enclosing_block(body: str, pos: int) -> tuple[int, int]:
    """The ``{…}`` that holds ``pos``."""
    depth = 0
    for i in range(pos, -1, -1):
        if body[i] == "}":
            depth += 1
        elif body[i] == "{":
            if depth == 0:
                return i, balanced(body, i)
            depth -= 1
    raise ValueError("no block holds the position")


def _requirement(cond: str, keys: set[str]) -> dict | None:
    """One option's refused value read from a check (``cfg.wall_loops != 1``, ``cfg.enable_support``)."""
    compare = _COMPARE_RE.fullmatch(cond)
    if compare:
        key = compare.group("abs") or compare.group("key")
        return (
            {"key": key, "op": compare.group("op"), "value": _number_of(compare.group("num"))} if key in keys else None
        )
    truthy = _TRUTHY_RE.fullmatch(cond)
    key = truthy and (truthy.group("abs") or truthy.group("key"))
    return {"key": key, "op": "true"} if key in keys else None


def _line_widths(scope: str, defines: dict[str, str], keys: set[str]) -> dict | None:
    """The line-width check: the widths it reads, how many times the largest nozzle each may be, and the one held
    to the smallest nozzle (OrcaSlicer's bridge)."""
    listed = re.search(r"const\s+char\s*\*\s*widths\s*\[\s*\]\s*=\s*\{([^}]*)\}", scope)
    times = re.search(r"(\w+|\d+(?:\.\d+)?)\s*\*\s*max_nozzle_diameter", scope)
    if not listed or not times:
        return None
    factor = defines.get(times.group(1), times.group(1)).rstrip("fF")
    try:
        factor_value = _number_of(factor)
    except ValueError:
        return None
    widths = re.findall(r'"(\w+)"', listed.group(1))
    if not widths or not set(widths) <= keys:
        return None
    check: dict = {"kind": "line_width", "keys": widths, "times_largest_nozzle": factor_value}
    bridge = re.search(r'\(\s*key\s*==\s*"(\w+)"\s*\)\s*\?\s*min_nozzle_diameter\s*:', scope)
    if bridge:
        check["smallest_nozzle"] = [bridge.group(1)]
    # A percent is of the largest nozzle where the check asks for it so; a width of another reading is not read.
    check["percent_of_largest_nozzle"] = bool(re.search(r"get_abs_value\(\s*key\s*,\s*max_nozzle_diameter\s*\)", scope))
    if not check["percent_of_largest_nozzle"] and not re.search(r"get_abs_value\(\s*key\s*\)", scope):
        return None
    return check


def validate_checks(
    print_config: str, keys: set[str], defines: dict[str, str], schema: dict[str, dict]
) -> tuple[dict[str, dict], list[dict], list[str]]:
    """What ``validate`` refuses besides each option's range. Both command lines run it on every slice (``under_cli``
    true) and exit on any message, so the panel judges these as it judges a range.

    Read into data:

    * a check of one process option against a number below which (``<``) or at or below which (``<=``) the slice is
      refused – written on the option as ``validate_min``;
    * an option that, when on, refuses others' values (``if (cfg.spiral_mode && under_cli) { if (cfg.wall_loops !=
      1) … }``) – a ``requires`` check;
    * a density that at 100 % takes only the patterns of another option (``full_density_pattern``);
    * the line widths, each at most a number of times the largest nozzle (``line_width``).

    A value's own enum check is the panel's form check; the range loop is the range the definitions carry; a check
    that can never hold (``fmod`` by a factor below its threshold) refuses nothing. Every process option ``validate``
    names anywhere else is printed, never passed over.
    """
    if _VALIDATE_SIGNATURE not in print_config:
        return {}, [], ["no validate(const FullPrintConfig&) found: its checks not read"]
    body = function_body(print_config, _VALIDATE_SIGNATURE)
    single: dict[str, dict] = {}
    combined: list[dict] = []
    notes: list[str] = []
    read_spans: list[tuple[int, int]] = []

    loop = _RANGE_LOOP_RE.search(body)
    if loop:
        read_spans.append((loop.start(), balanced(body, loop.end() - 1)))
    widths_at = re.search(r"const\s+char\s*\*\s*widths\s*\[", body)
    if widths_at:
        start, end = _enclosing_block(body, widths_at.start())
        check = _line_widths(body[start:end], defines, keys)
        if check:
            combined.append(check)
            read_spans.append((start, end))
        else:
            notes.append("validate checks the line widths in a form not read")

    def read(span: tuple[int, int]) -> bool:
        return any(a <= span[0] and span[1] <= b for a, b in read_spans)

    statements = _if_statements(body)
    for statement in statements:
        span = (statement["start"], statement["end"])
        if read(span):
            continue
        cond = statement["cond"]
        compare = _COMPARE_RE.fullmatch(cond)
        if compare and compare.group("op") in ("<", "<="):
            key = compare.group("abs") or compare.group("key")
            if key in keys:
                single[key] = {"value": _number_of(compare.group("num")), "exclusive": compare.group("op") == "<="}
                read_spans.append(span)
            continue
        enum_self = _ENUM_SELF_RE.fullmatch(cond)
        if enum_self and enum_self.group(1) == enum_self.group(2):
            read_spans.append(span)
            continue
        never = _NEVER_RE.fullmatch(cond)
        if never and never.group(2) in defines:
            if float(defines[never.group(2)].rstrip("fF")) <= float(never.group(3)):
                read_spans.append(span)
            continue
        requires = _REQUIRES_RE.fullmatch(cond)
        if requires and requires.group(1) in keys:
            inner = [s for s in statements if statement["start"] < s["start"] and s["end"] <= statement["end"]]
            refuses = [_requirement(s["cond"], keys) for s in inner]
            if inner and None not in refuses:
                combined.append({"kind": "requires", "when": requires.group(1), "refuses": refuses})
                read_spans.append(span)
            continue
        full = _FULL_DENSITY_RE.fullmatch(cond)
        if full and {full.group(1), full.group(3), full.group(4)} <= keys:
            combined.append(
                {
                    "kind": "full_density_pattern",
                    "density": full.group(1),
                    "at": _number_of(full.group(2)),
                    "patterns_of": full.group(3),
                    "pattern": full.group(4),
                }
            )
            read_spans.append(span)

    # What is left: every process option named outside what was read, but for the key a message is written under.
    rest = list(body)
    for start, end in read_spans:
        rest[start:end] = " " * (end - start)
    text = "".join(rest)
    for call in reversed(list(re.finditer(r"error_message\.emplace\(", text))):
        end = balanced(text, call.end() - 1)
        text = text[: call.start()] + " " * (end - call.start()) + text[end:]
    leftover = sorted((set(re.findall(r"cfg\s*\.\s*(\w+)", text)) | set(re.findall(r'"(\w+)"', text))) & keys)
    if leftover:
        notes.append(f"validate checks {', '.join(leftover)} in a form not read")
    for check in combined:
        if check["kind"] == "line_width" and not check["percent_of_largest_nozzle"]:
            percent = [k for k in check["keys"] if schema.get(k, {}).get("type") in ("coPercent", "coFloatOrPercent")]
            if percent:
                notes.append(f"validate reads the line widths {', '.join(percent)} as amounts, which may be percents")
    return single, combined, notes


def full_density_fix(manipulation_src: str, enums: Enumerators, check: dict) -> str | None:
    """The pattern Bambu Studio's tab switches to when a density at 100 % refuses the one set
    (``ConfigManipulation::update_print_fff_config``: "Switch to rectilinear pattern?")."""
    at = re.search(rf'option<\w+>\(\s*"{check["density"]}"\s*\)->value\s*==\s*{check["at"]}\b', manipulation_src)
    if not at:
        return None
    block_start = manipulation_src.index("{", at.end())
    block = manipulation_src[block_start : balanced(manipulation_src, block_start)]
    switch = re.search(
        rf'set_key_value\(\s*"{check["pattern"]}"\s*,\s*new\s+ConfigOptionEnum<\w+>\(\s*(\w+)\s*\)\s*\)', block
    )
    return enums.text(switch.group(1)) if switch else None


def plugin_keys(print_config: str) -> set[str]:
    """Every option that names a plugin or configures one (``plugin_type``, ``GUIType::plugin_*``), and the
    ``plugins`` manifest of them – keys a slice request may not set."""
    keys: set[str] = set()
    starts = list(re.finditer(r"(?<![\w>.])def\s*=(?!=)", print_config))
    for index, start in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(print_config)
        stretch = print_config[start.start() : end]
        if not re.search(r"def->plugin_type\s*=|GUIType::plugin_\w+", stretch):
            continue
        literal = re.match(r'def\s*=\s*this->add(?:_nullable)?\(\s*"(\w+)"', stretch)
        if literal:
            keys.add(literal.group(1))
            continue
        variable = re.match(r"def\s*=\s*this->add(?:_nullable)?\(\s*(\w+)\s*,", stretch)
        loop = variable and list(
            re.finditer(
                rf"for\s*\(\s*(?:const\s+)?(?:char\s*\*|auto|std::string)\s*&?\s*(?:const\s+)?{variable.group(1)}\s*:\s*\{{([^}}]*)\}}",
                print_config[: start.start()],
            )
        )
        if not loop:
            raise SystemExit(f"a plugin option is defined by a name not read: {stretch[:120]!r}")
        keys.update(re.findall(r'"(\w+)"', loop[-1].group(1)))
    if re.search(r'this->add\(\s*"plugins"\s*,', print_config):
        keys.add("plugins")
    return keys


def server_refused_keys() -> frozenset[str]:
    """``process_overrides.REFUSED_KEYS``, read from its source (the extractor imports nothing of the backend)."""
    path = Path(__file__).resolve().parents[1] / "backend" / "app" / "services" / "process_overrides.py"
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "REFUSED_KEYS" for t in node.targets):
            call = node.value
            if isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Set):
                return frozenset(ast.literal_eval(call.args[0]))
    raise SystemExit(f"{path}: REFUSED_KEYS is no frozenset of literals")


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
    unrefused = sorted(plugin_keys(print_config) - server_refused_keys())
    if unrefused:
        raise SystemExit(
            f"plugin keys a slice request may still set: {', '.join(unrefused)} – add them to "
            "backend/app/services/process_overrides.py REFUSED_KEYS"
        )
    preset_keys = print_preset_keys(read("src/libslic3r/Preset.cpp"))
    tab_src = read("src/slic3r/GUI/Tab.cpp")
    config_header = read("src/libslic3r/PrintConfig.hpp")
    manipulation = read("src/slic3r/GUI/ConfigManipulation.cpp")
    pages = process_tab(tab_src)
    held_facts = bbl_machine_facts(source, defs)
    rules, rule_notes = toggle_rules(manipulation, config_header, enums, held_facts)
    choices, choice_notes = choice_sets(tab_src, config_header, enums, defs, {**HELD, **held_facts})

    tree = []
    for page in pages:
        groups = []
        for group in page["groups"]:
            options = []
            for key in group["options"]:
                if key in LEFT_OUT:
                    notes.append(f"left out {key}: {LEFT_OUT[key]}")
                elif key not in defs:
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
    texts = [
        *(
            part
            for value in rules["locals"].values()
            for part in ([value] if isinstance(value, str) else value.values())
        ),
        *(rule["enable_if"] for rule in rules["rules"]),
        *(choice["if"] for choice in choices),
    ]
    for text in texts:
        referenced.update(k for k in re.findall(r'"(\w+)"', text) if k in defs and k in preset_keys)
    # Every option a process preset holds, not only the ones the tab shows: a file's own settings (#2622) may name
    # one this slicer's tab hides, and the panel judges each by this slicer's definition before it is sent.
    schema = {
        key: {f: defs[key][f] for f in KEEP if f in defs[key]}
        for key in sorted(referenced | (preset_keys & defs.keys()))
    }
    notes = [note for note in notes if not re.match(r"\w+: ", note) or note.split(":")[0] in schema]
    notes += [f"{key}: no label" for key in sorted(referenced) if "label" not in schema[key]]
    notes += [f"{key}: no default" for key in sorted(referenced) if "default" not in schema[key]]
    rules["rules"] = [
        {**rule, "fields": [f for f in rule["fields"] if f in schema]}
        for rule in rules["rules"]
        if any(f in schema for f in rule["fields"])
    ]
    rules["choices"] = [choice for choice in choices if choice["field"] in schema]
    libslic3r_h = strip_comments((source / "src/libslic3r/libslic3r.h").read_text(encoding="utf-8", errors="replace"))
    validate_defines = constants([print_config, *headers, libslic3r_h])
    # OrcaSlicer's scaling factor is a variable (`double SCALING_FACTOR = SCALING_FACTOR_INTERNAL;`), which only its
    # GUI changes; the command line keeps the value it starts with.
    libslic3r_cpp = source / "src/libslic3r/libslic3r.cpp"
    if libslic3r_cpp.exists():
        for name, value in re.findall(
            r"^\s*double\s+(\w+)\s*=\s*(\w+)\s*;",
            strip_comments(libslic3r_cpp.read_text(encoding="utf-8", errors="replace")),
            re.M,
        ):
            if value in validate_defines:
                validate_defines.setdefault(name, validate_defines[value])
    single, combined, check_notes = validate_checks(print_config, set(schema), validate_defines, schema)
    for key, check in single.items():
        schema[key]["validate_min"] = check
    for check in combined:
        if check["kind"] == "full_density_pattern":
            fix = full_density_fix(manipulation, enums, check)
            if fix is None:
                check_notes.append(
                    f"the tab's switch of {check['pattern']} at {check['density']} {check['at']} not read"
                )
            elif fix in schema[check["patterns_of"]].get("enum_values", []):
                check["fix"] = fix
            else:
                check_notes.append(
                    f"the tab switches {check['pattern']} to {fix}, which {check['patterns_of']} has not"
                )
    rules["validate"] = combined
    return schema, tree, rules, notes + rule_notes + choice_notes + check_notes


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
