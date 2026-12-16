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
import functools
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
            end = _literal_end(src, i) or i + 1
            out.append(src[i:end])
            i = end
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
        if c in "\"'" and (end := _literal_end(text, i)):
            i = end - 1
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


# A raw string, its prefix written before its quote (`R"(…)"`, `u8R"d(…)d"`).
_RAW_STRING_RE = re.compile(r'(?<!\w)(?:u8|[uUL])?R"([^(\s]*)\((?s:.*?)\)\1"')
# What may prefix a raw string's quote.
_RAW_PREFIX_RE = re.compile(r"(?<!\w)(?:u8|[uUL])?R")
# An ordinary string: to its next unescaped quote, a backslash-newline among its escapes.
_STRING_LITERAL_RE = re.compile(r'"(?:\\(?s:.)|[^"\\])*"')
# A character literal of one character or more (`';'`, `'\''`, `'\x41'`, `'ab'`).
_CHAR_LITERAL_RE = re.compile(r"'(?:\\(?s:.)|[^'\\\n])*'")
_QUOTE_RE = re.compile("[\"']")


def _literal_span(text: str, i: int) -> tuple[int, int, int] | None:
    """The literal whose opening quote is at ``i`` (a raw string's prefix written before it): where what it holds
    starts and ends – inside a raw string's parentheses – and just past it. ``None`` when a ``'`` opens none: a digit
    separator (``1'000``, ``0x1'F'FF``: after a word that starts with a digit) or one no quote closes on its line."""
    for k in (3, 2, 1):
        if i >= k and _RAW_PREFIX_RE.fullmatch(text, i - k, i):
            raw = _RAW_STRING_RE.match(text, i - k)
            if raw:
                return raw.end(1) + 1, raw.end() - len(raw.group(1)) - 2, raw.end()
    if text[i] == "'":
        word = i
        while word > 0 and (text[word - 1].isalnum() or text[word - 1] in "_'"):
            word -= 1
        if word < i and text[word].isdigit():
            return None
        char = _CHAR_LITERAL_RE.match(text, i)
        return (i + 1, char.end() - 1, char.end()) if char else None
    string = _STRING_LITERAL_RE.match(text, i)
    return (i + 1, string.end() - 1, string.end()) if string else (i + 1, len(text), len(text))


def _literal_end(text: str, i: int) -> int | None:
    """Just past the literal whose opening quote is at ``i`` (``_literal_span``), or ``None`` when it opens none. Every
    scan of the source skips a literal through this or ``_literal_span`` – ``_code`` too – so a quote, a bracket or a
    comment's mark inside one is not taken for code."""
    span = _literal_span(text, i)
    return span[2] if span else None


@functools.lru_cache(maxsize=32)
def _code(text: str) -> str:
    """``text`` with the inside of every string and character literal blanked (``_literal_span``), its length and line
    breaks kept: what a scan of the code reads, so a ``;``, a bracket, a keyword or a name in a message is not taken
    for code."""
    parts, at = [], 0
    while quote := _QUOTE_RE.search(text, at):
        span = _literal_span(text, quote.start())
        if span is None:
            parts.append(text[at : quote.end()])
            at = quote.end()
            continue
        inner, close, end = span
        parts += [text[at:inner], re.sub(r"[^\n]", " ", text[inner:close]), text[close:end]]
        at = end
    parts.append(text[at:])
    return "".join(parts)


def _plain_end(code: str, at: int) -> int:
    """Just past the first ``;`` from ``at`` that no bracket opened since ``at`` holds, in a text whose literals are
    blanked (``_code``): the end of a statement no keyword heads. At a bracket that closes one opened before ``at``
    (an initializer in a capture or a parameter list), there."""
    depth = 0
    for i in range(at, len(code)):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return i
            depth -= 1
        elif c == ";" and depth == 0:
            return i + 1
    return len(code)


def balanced(text: str, start: int) -> int:
    """The index just past the bracket closing the one at ``start``."""
    opener = text[start]
    closer = {"(": ")", "{": "}", "[": "]"}[opener]
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "\"'" and (end := _literal_end(text, i)):
            i = end - 1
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
            if c in "\"'" and (end := _literal_end(text, k)):
                k = end - 1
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
            if c in "\"'" and (end := _literal_end(block, i)):
                i = end - 1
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
_SKIP_RE = r'if\s*\(\s*def->enum_values\[\s*\w+\s*\]\s*==\s*"(\w+)"\s*&&\s*!\s*(\w+)\s*\)\s*(?:\{\s*)?continue\s*;'


def _narrowings(text: str) -> int:
    """How many statements narrow a field's choices: a list picked by a condition, or a choice skipped by one.

    Every ``continue`` counts as a skip, whatever its ``if`` looks like and whether it is braced: in
    ``toggle_options`` a loop continues only past a choice it does not offer, and a ``continue`` counted that is
    something else is printed for review, never read."""
    picks = len(re.findall(r"auto\s*&\s*set\s*=", text))
    skips = len(re.findall(r"\bcontinue\s*;", text))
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


@functools.lru_cache(maxsize=16)
def _if_statements(body: str) -> tuple[dict, ...]:
    """Every ``if (…)`` of a function body: its condition and where it is written, and the span of the statement it
    governs (an ``else`` after it is not in it: ``_else_spans``)."""
    code = _code(body)
    out = []
    for match in re.finditer(r"\bif(?:\s+constexpr)?\s*\(", code):
        close = balanced(code, match.end() - 1)
        end = _statement_end(body, close)
        cond = " ".join(body[match.end() : close - 1].split())
        out.append({"start": match.start(), "cond": cond, "cond_span": (match.end(), close - 1), "end": end})
    return tuple(out)


def _scope_end(body: str, pos: int) -> int:
    """Where a name declared at ``pos`` goes out of scope: the end of the block that holds it, else of the body."""
    try:
        return _enclosing_block(body, pos)[1]
    except ValueError:
        return len(body)


def _enclosing_block(body: str, pos: int) -> tuple[int, int]:
    """The ``{…}`` that holds ``pos``."""
    code = _code(body)
    depth = 0
    for i in range(pos, -1, -1):
        if code[i] == "}":
            depth += 1
        elif code[i] == "{":
            if depth == 0:
                return i, balanced(code, i)
            depth -= 1
    raise ValueError("no block holds the position")


# A member read (`cfg.wall_loops`, `c.wall_loops`, `opt->min`): the name `validate` may read an option by.
_MEMBER_RE = r"(?:\.|->)\s*(\w+)"
# What a check of `PrintConfig::validate` refuses with: a message written under one option's key.
_EMPLACE_RE = re.compile(r'\s*error_message\.emplace\(\s*"(\w+)"\s*,')


def _governed(body: str, statement: dict) -> tuple[int, int]:
    """What an ``if`` governs – inside its braces when braced."""
    code = _code(body)
    at = statement["cond_span"][1] + 1
    at += len(code[at:]) - len(code[at:].lstrip())
    return (at + 1, statement["end"] - 1) if code[at] == "{" else (at, statement["end"])


def _governs_only(body: str, statement: dict, key: str) -> bool:
    """Whether what an ``if`` governs is nothing but its refusal of ``key``: ``error_message.emplace("<key>", …);``,
    braced or not."""
    start, end = _governed(body, statement)
    call = _EMPLACE_RE.match(body, start)
    if not call or call.group(1) != key:
        return False
    close = balanced(_code(body), body.index("(", start))
    return re.fullmatch(r"\s*;\s*", _code(body)[close:end]) is not None


def _ends_plainly(body: str, statement: dict, by_start: dict[int, dict]) -> bool:
    """Whether an ``if`` and every ``else if`` after it end with no plain ``else``: a plain ``else`` refuses whenever
    the links before it do not – under their conditions, which a check read on its own does not carry."""
    code = _code(body)
    while True:
        link = re.match(r"\s*else\b\s*", code[statement["end"] :])
        if not link:
            return True
        statement = by_start.get(statement["end"] + link.end())
        if statement is None:
            return False


@functools.lru_cache(maxsize=16)
def _lambda_bodies(body: str) -> tuple[tuple[int, int], ...]:
    """The span of every lambda's body in a function body."""
    code = _code(body)
    return tuple((m.end() - 1, balanced(code, m.end() - 1)) for m in _LAMBDA_RE.finditer(code))


def _refuses_only(body: str, statement: dict) -> bool:
    """Whether what an ``if`` governs is nothing but refusals – ``error_message.emplace(…);``, one or more, under any
    key: whenever its condition holds, the slice is refused."""
    code = _code(body)
    at, end = _governed(body, statement)
    seen = False
    while True:
        at += len(code[at:end]) - len(code[at:end].lstrip())
        if at >= end:
            return seen
        call = re.match(r"error_message\s*\.\s*emplace\s*\(", code[at:end])
        if not call:
            return False
        close = balanced(code, at + call.end() - 1)
        step = re.match(r"\s*;", code[close:end])
        if not step:
            return False
        at, seen = close + step.end(), True


@functools.lru_cache(maxsize=16)
def _top_level(body: str) -> tuple[int, ...]:
    """Where the statements of a function body itself start, and those of a plain block in it (a ``{ … }`` that
    nothing heads): what runs whenever the function does, up to its first exit. Each statement ends by its kind
    (``_statement_end``)."""
    code = _code(body)
    starts, at = [], 0
    while True:
        at += len(code[at:]) - len(code[at:].lstrip())
        if at >= len(code):
            return tuple(starts)
        if code[at] in ";}":  # An empty statement; the end of a plain block.
            at += 1
            continue
        starts.append(at)
        at = at + 1 if code[at] == "{" else _statement_end(body, at)


# An exit: a `return`, a `throw`, a `goto`, or a call of a function whose name says it does not return.
_EXIT_RE = re.compile(r"\b(?:return|throw|goto)\b|\b\w*(?i:throw|exit|abort|terminate)\w*\s*\(")


@functools.lru_cache(maxsize=16)
def _first_exit(body: str) -> int:
    """Where the first exit of a function body is, a lambda's among them: a ``return``, a ``throw``, a ``goto``, or a
    call of a function whose name holds ``throw``, ``exit``, ``abort`` or ``terminate`` (``throw_error(…)``,
    ``std::exit(…)``) – what follows it may not run. The end of the body when there is none."""
    found = _EXIT_RE.search(_code(body))
    return found.start() if found else len(body)


# What `validate` may do with its messages beside adding one: read them, return them, declare them.
_MESSAGES_READ_RE = re.compile(
    r"error_message\s*(?:\.\s*(?:emplace|find|count|contains|begin|end|cbegin|cend|empty|size)\s*\(|;)"
)


@functools.lru_cache(maxsize=16)
def _messages_only_added(body: str) -> bool:
    """Whether ``validate`` does nothing to its messages but add one (``error_message.emplace(…)``), read them
    (``find``, ``end``, …), return them and declare them – so that a message once added is the slice's refusal. Any
    other use – ``erase``, ``clear``, an assignment, a subscript, a reference or a call given the map – may take one
    back."""
    code = _code(body)
    for use in re.finditer(r"\berror_message\b", code):
        read = _MESSAGES_READ_RE.match(code, use.start())
        if not read:
            return False
        if read.group(0).endswith(";") and not re.search(r"[\w>]\s*\Z", code[: use.start()]):
            return False  # `= error_message;`: a name given to the map.
    return True


@functools.lru_cache(maxsize=16)
def _runs_alone(body: str) -> frozenset[int]:
    """Where the ``if``s start that refuse by their own condition alone – the only ones ``validate_checks`` reads: an
    ``if`` that starts a statement of the body or of a plain block in it (``_top_level``), so that no ``if``, ``else``,
    loop, ``switch``, ``try`` or lambda holds it, or an ``else if`` of one whose earlier links refuse whenever they hold
    (``_refuses_only``); before the body's first exit (``_first_exit``); in a chain that ends in no plain ``else``
    (``_ends_plainly``). The rule names what is read: an ``if`` of any shape it does not name is printed.
    ``validate_checks`` asks it only while ``validate`` does nothing to its messages but add one, read them and return
    them (``_messages_only_added``)."""
    code = _code(body)
    by_start = {s["start"]: s for s in _if_statements(body)}
    alone = set()
    for start in _top_level(body):
        link = by_start.get(start)
        if link is None or not _ends_plainly(body, link, by_start):
            continue
        while link is not None and link["start"] < _first_exit(body):
            alone.add(link["start"])
            step = re.match(r"\s*else\b\s*", code[link["end"] :])
            if not step or not _refuses_only(body, link):
                break
            link = by_start.get(link["end"] + step.end())
    return frozenset(alone)


def _requirements(body: str, statement: dict, statements: tuple[dict, ...], keys: set[str]) -> list[dict] | None:
    """What an option's ``if`` refuses when it governs nothing else: each statement an ``if`` of one option's refused
    value (``_requirement``) over nothing but that option's refusal – an ``else`` is no such statement. ``None``
    when it governs anything more."""
    code = _code(body)
    by_start = {s["start"]: s for s in statements}
    refuses: list[dict] = []
    at, end = _governed(body, statement)
    while True:
        at += len(code[at:end]) - len(code[at:end].lstrip())
        if at >= end:
            return refuses or None
        inner = by_start.get(at)
        requirement = inner and _requirement(inner["cond"], keys)
        if not inner or not requirement or not _governs_only(body, inner, requirement["key"]):
            return None
        refuses.append(requirement)
        at = inner["end"]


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

    A value's own enum check is the panel's form check; the range loop is the range the definitions carry; a check that
    can never hold (``fmod`` by a factor below its threshold) refuses nothing. Nothing is read unless ``validate`` does
    nothing to its messages but add one, read them and return them (``_messages_only_added``): a message an ``erase``, a
    ``clear``, an assignment or a subscript may take back is no refusal. A check is read only when it refuses by its own
    condition alone (``_runs_alone``): its ``if`` starts a statement of the body or of a plain block in it, or is an
    ``else if`` after links that do nothing but refuse; no exit comes before it (``_first_exit``: a ``return``,
    ``throw`` or ``goto``, or a call whose name holds ``throw``, ``exit``, ``abort`` or ``terminate``); its chain ends
    in no plain ``else``; and what it governs is nothing but its own refusal (``error_message.emplace`` under its
    option's key) – for an option that refuses others, nothing but such checks. A check in any other shape – in a loop,
    a ``switch``, a ``try``, a lambda, another check or a plain ``else``, or one that reads the configuration by another
    name – is not read. The line widths are read only as a block of the body itself before its first exit, and only
    while they name no process option but their own; the range loop only while it names none. Every process option
    ``validate`` names anywhere else, outside the messages it adds – a member of ``cfg`` or of any other name, or quoted
    – is printed, never passed over.
    """
    if _VALIDATE_SIGNATURE not in print_config:
        return {}, [], ["no validate(const FullPrintConfig&) found: its checks not read"]
    body = function_body(print_config, _VALIDATE_SIGNATURE)
    single: dict[str, dict] = {}
    combined: list[dict] = []
    notes: list[str] = []
    read_spans: list[tuple[int, int]] = []

    def named(start: int, end: int) -> set[str]:
        """The process options a stretch of the body names: a member read of ``cfg`` or of any other name, or quoted."""
        reads = re.findall(_MEMBER_RE, _code(body)[start:end])
        return (set(reads) | set(re.findall(r'"(\w+)"', body[start:end]))) & keys

    added_only = _messages_only_added(body)
    if not added_only:
        notes.append("validate changes its messages other than by adding one: none of its checks read")
    loop = _RANGE_LOOP_RE.search(body)
    if loop and added_only:
        end = balanced(body, loop.end() - 1)
        if not named(loop.start(), end):  # The range the definitions carry, of every option alike.
            read_spans.append((loop.start(), end))
    widths_at = re.search(r"const\s+char\s*\*\s*widths\s*\[", body)
    if widths_at:
        try:
            start, end = _enclosing_block(body, widths_at.start())
        except ValueError:  # Written at the body's own level: no block of its own.
            start, end = 0, len(body)
        check = _line_widths(body[start:end], defines, keys)
        alone = added_only and start in _top_level(body) and start < _first_exit(body)
        if check and alone and named(start, end) <= set(check["keys"]):
            combined.append(check)
            read_spans.append((start, end))
        else:
            notes.append("validate checks the line widths in a form not read")

    def read(span: tuple[int, int]) -> bool:
        return any(a <= span[0] and span[1] <= b for a, b in read_spans)

    statements = _if_statements(body)
    runs_alone = _runs_alone(body) if added_only else frozenset()
    for statement in statements:
        span = (statement["start"], statement["end"])
        if read(span) or statement["start"] not in runs_alone:
            continue
        cond = statement["cond"]
        compare = _COMPARE_RE.fullmatch(cond)
        if compare and compare.group("op") in ("<", "<="):
            key = compare.group("abs") or compare.group("key")
            if key in keys and _governs_only(body, statement, key):
                single[key] = {"value": _number_of(compare.group("num")), "exclusive": compare.group("op") == "<="}
                read_spans.append(span)
            continue
        enum_self = _ENUM_SELF_RE.fullmatch(cond)
        if enum_self and enum_self.group(1) == enum_self.group(2):
            if _governs_only(body, statement, enum_self.group(1)):
                read_spans.append(span)
            continue
        never = _NEVER_RE.fullmatch(cond)
        if never and never.group(2) in defines:
            never_holds = float(defines[never.group(2)].rstrip("fF")) <= float(never.group(3))
            if never_holds and _governs_only(body, statement, never.group(1)):
                read_spans.append(span)
            continue
        requires = _REQUIRES_RE.fullmatch(cond)
        if requires and requires.group(1) in keys:
            refuses = _requirements(body, statement, statements, keys)
            if refuses:
                combined.append({"kind": "requires", "when": requires.group(1), "refuses": refuses})
                read_spans.append(span)
            continue
        full = _FULL_DENSITY_RE.fullmatch(cond)
        density = full and {full.group(1), full.group(3), full.group(4)} <= keys
        if density and _governs_only(body, statement, full.group(4)):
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
    code = _code(text)
    for call in reversed(list(re.finditer(r"error_message\.emplace\(", code))):
        end = balanced(code, call.end() - 1)
        text = text[: call.start()] + " " * (end - call.start()) + text[end:]
    leftover = sorted((set(re.findall(_MEMBER_RE, _code(text))) | set(re.findall(r'"(\w+)"', text))) & keys)
    if leftover:
        notes.append(f"validate checks {', '.join(leftover)} in a form not read")
    for check in combined:
        if check["kind"] == "line_width" and not check["percent_of_largest_nozzle"]:
            percent = [k for k in check["keys"] if schema.get(k, {}).get("type") in ("coPercent", "coFloatOrPercent")]
            if percent:
                notes.append(f"validate reads the line widths {', '.join(percent)} as amounts, which may be percents")
    return single, combined, notes


# --- What the command line refuses of each object: ``Print::validate`` ---------------------------------------------

_OBJECT_VALIDATE = "StringObjectException Print::validate("
_SOURCE = r"(?:object->config\(\)|region\.config\(\)|m_config|config|this)\s*(?:\.|->)\s*"
# Any configuration a refusal not read may name an option through: `_SOURCE`'s, any object's or region's
# (`print_object.config()`, `m_objects[i]->config()`) or the defaults (`m_default_object_config`).
_ANY_SOURCE = (
    r"(?:[\w\])]\s*(?:\.|->)\s*config\(\)|\bm_default_(?:object|region)_config|\bm_config|\bconfig|\bthis)"
    r"\s*(?:\.|->)\s*"
)
# A name given to a configuration: one assigned (`const auto &ocfg = object->config();`, `auto &oc(m_config);`), or
# one declared of a configuration's type (`const PrintObjectConfig &oc`, a lambda's parameter among them).
_CONFIG = r"(?:[^;=]*?(?:\.|->)\s*config\(\)|m_config|m_default_(?:object|region)_config)"
_CONFIG_NAME_RE = (
    rf"(\w+)\s*=\s*{_CONFIG}\s*;|\bauto\s*[&*]*\s*(\w+)\s*[({{]\s*{_CONFIG}\s*[)}}]\s*;"
    r"|\b\w*Config(?:Base)?\s*[&*]+\s*(\w+)\b"
)
# OrcaSlicer's bridge loop skips a width of 0, which the slicer does not check: read with the bridge.
_BRIDGE_SKIP_RE = r"if\s*\(\s*bridge_width\s*<=\s*0\.?\s*\)\s*continue\s*;"
_FOR_KEYS_RE = re.compile(r"for\s*\(\s*const\s+char\s*\*\s*opt_key\s*:\s*\{([^}]*)\}\s*\)")
_WIDTH_CALL_RE = re.compile(
    r'validate_extrusion_width\(\s*(?:object->config\(\)|region\.config\(\))\s*,\s*(?:"(\w+)"|(opt_key))\s*,'
    r"\s*layer_height\s*,\s*err_msg\s*\)"
)


def _predicates(print_hpp: str) -> dict[str, str]:
    """``PrintObject``'s ``has_support``, ``has_raft`` and ``has_support_material``: the expression each returns.

    A predicate that only calls its static twin (OrcaSlicer's ``has_support(m_config)``) reads as the twin; one
    defined twice in different words is not read."""
    found: dict[str, set[str]] = {}
    for name, body in re.findall(
        r"bool\s+(has_support|has_raft|has_support_material)\s*\([^)]*\)[^{;]*\{([^}]*)\}", print_hpp
    ):
        returned = re.fullmatch(r"\s*return\s+([^;]+);\s*", body)
        if not returned:
            continue
        expr = " ".join(returned.group(1).split())
        if not re.fullmatch(rf"{name}\s*\(\s*m_config\s*\)", expr):
            found.setdefault(name, set()).add(expr)
    return {name: exprs.pop() for name, exprs in found.items() if len(exprs) == 1}


def _tree_types(config_header: str, enums: Enumerators) -> list[str] | None:
    """The support types ``is_tree`` takes for a tree (``std::set<SupportType>{stTreeAuto, stTree}``)."""
    found = re.search(
        r"bool\s+is_tree\s*\(\s*SupportType\s+\w+\s*\)\s*\{\s*return\s+std::set<SupportType>\s*\{([^}]*)\}\s*"
        r"\.count\(\s*\w+\s*\)\s*!=\s*0\s*;",
        config_header,
    )
    if not found:
        return None
    texts = [enums.text(symbol.strip()) for symbol in found.group(1).split(",") if symbol.strip()]
    return None if not texts or None in texts else texts


def _option_tests(
    expr: str, keys: set[str], enums: Enumerators, predicates: dict[str, str], trees: list[str] | None
) -> list[dict] | None:
    """A condition of ``||``-joined tests of one option each – on, above a number, one choice, a tree support – read
    as data; None where a term is not read."""
    tests: list[dict] = []
    for raw in expr.split("||"):
        term = raw.strip()
        while term.startswith("(") and balanced(term, 0) == len(term):
            term = term[1:-1].strip()
        call = re.fullmatch(
            r"(?:object\s*->\s*|this\s*->\s*)?(has_support|has_raft|has_support_material)\s*\(\s*(?:m_config|config)?\s*\)",
            term,
        )
        if call:
            inner = predicates.get(call.group(1))
            read = inner and _option_tests(inner, keys, enums, predicates, trees)
            if not read:
                return None
            tests += read
            continue
        tree = re.fullmatch(rf"is_tree\s*\(\s*{_SOURCE}(\w+)(?:\s*\.\s*value)?\s*\)", term)
        if tree:
            if trees is None or tree.group(1) not in keys:
                return None
            tests.append({"key": tree.group(1), "op": "in", "values": trees})
            continue
        test = re.fullmatch(rf"{_SOURCE}(\w+)(?:\s*\.\s*value)?\s*(?:(>|==)\s*([\w.:]+))?", term)
        if not test or test.group(1) not in keys:
            return None
        key, op, operand = test.groups()
        if op is None:
            tests.append({"key": key, "op": "true"})
        elif op == ">":
            try:
                tests.append({"key": key, "op": ">", "value": _number_of(operand)})
            except ValueError:
                return None
        else:
            choice = enums.text(operand.split("::")[-1])
            if choice is None:
                return None
            tests.append({"key": key, "op": "in", "values": [choice]})
    return tests


def _nozzle_bound(body: str, name: str) -> str | None:
    """Which nozzle a bound names: the printer's primary one (``primary_nozzle_diameter``, Bambu Studio's process
    preset nozzle), or one the print uses (``min_nozzle_diameter``, ``max_nozzle_diameter`` or one extruder's)."""
    if name in ("min_nozzle_diameter", "max_nozzle_diameter"):
        return "used"
    assigned = [" ".join(rhs.split()) for rhs in re.findall(rf"(?<![\w.>]){name}\s*=(?!=)\s*([^;]+);", body)]
    if not assigned:
        return None
    primary = re.search(r"(\w+)\s*=\s*primary_nozzle_diameter\(\s*this->full_print_config\(\)\s*\)\s*;", body)
    if primary and all(
        re.fullmatch(
            rf"\(\s*{primary.group(1)}\s*>\s*EPSILON\s*\)\s*\?\s*{primary.group(1)}\s*:\s*(?:min|max)_nozzle_diameter",
            rhs,
        )
        for rhs in assigned
    ):
        return "primary"
    used = r"(?:min_nozzle_diameter|max_nozzle_diameter|m_config\.nozzle_diameter\.get_at\(\s*\w+\s*\))"
    if all(re.fullmatch(rf"(?:\([^?]*\)\s*\?\s*)?{used}(?:\s*:\s*{used})?", rhs) for rhs in assigned):
        return "used"
    return None


def _statement_end(body: str, at: int) -> int:
    """The end of the statement that starts at ``at`` (after any space): a block; a statement headed by ``if``
    (its ``else`` with it), ``for``, ``while`` or ``switch``, to the end of the statement it heads; ``do`` to its
    ``while (…);``; ``try`` to its last ``catch``; any other to its first ``;`` that no bracket holds, outside
    string and character literals."""
    code = _code(body)
    at += len(code[at:]) - len(code[at:].lstrip())
    if code[at : at + 1] == "{":
        return balanced(code, at)
    head = re.match(r"(if(?:\s+constexpr)?|for|while|switch)\s*\(", code[at:])
    if head:
        end = _statement_end(body, balanced(code, at + head.end() - 1))
        if head.group(1).startswith("if"):
            after = end + len(code[end:]) - len(code[end:].lstrip())
            if re.match(r"else\b", code[after:]):
                end = _statement_end(body, after + len("else"))
        return end
    if re.match(r"do\b", code[at:]):
        end = _statement_end(body, at + len("do"))
        tail = re.match(r"\s*while\s*\(", code[end:])
        return _plain_end(code, balanced(code, end + tail.end() - 1)) if tail else end
    if re.match(r"try\s*\{", code[at:]):
        end = balanced(code, code.index("{", at))
        while catch := re.match(r"\s*catch\s*\(", code[end:]):
            end = balanced(code, code.index("{", balanced(code, end + catch.end() - 1)))
        return end
    return _plain_end(code, at)


def _statement_span(body: str, start: int, header_open: int) -> int:
    """The end of a statement whose head (``if (…)``, ``for (…)``) opens its parenthesis at ``header_open``."""
    return _statement_end(body, balanced(_code(body), header_open))


@functools.lru_cache(maxsize=16)
def _else_spans(body: str) -> tuple[tuple[int, int, str], ...]:
    """Every ``else`` branch – its span (from the ``else``) and its ``if``'s condition: what it governs runs only when
    that condition does not hold. An ``else if`` reaches to the end of its own chain."""
    code = _code(body)
    spans = []
    for s in _if_statements(body):
        after = s["end"] + len(code[s["end"] :]) - len(code[s["end"] :].lstrip())
        if re.match(r"else\b", code[after:]):
            spans.append((after, _statement_end(body, after + len("else")), s["cond"]))
    return tuple(spans)


@functools.lru_cache(maxsize=16)
def _scopes(body: str) -> tuple[tuple[int, int, str, tuple[int, int]], ...]:
    """Every loop (``for``, ``while``, ``do``) and ``switch`` of a function body: its span, its kind and the span of
    what controls it (a ``do``'s ``while (…)`` after its body)."""
    code = _code(body)
    scopes = []
    for match in re.finditer(r"\b(for|while|switch)\s*\(", code):
        close = balanced(code, match.end() - 1)
        scopes.append((match.start(), _statement_end(body, close), match.group(1), (match.end(), close - 1)))
    for match in re.finditer(r"\bdo\b", code):
        inner = _statement_end(body, match.end())
        tail = re.match(r"\s*while\s*\(", code[inner:])
        if tail:
            close = balanced(code, inner + tail.end() - 1)
            scopes.append((match.start(), _plain_end(code, close), "do", (inner + tail.end(), close - 1)))
        else:
            scopes.append((match.start(), inner, "do", (inner, inner)))
    return tuple(scopes)


# A lambda: its captures, its parameters, its specifiers, its return type, the `{` of its body.
_LAMBDA_RE = re.compile(
    r"\[[^\[\]]*\]\s*(?:\((?:[^()]|\([^()]*\))*\)\s*)?"
    r"(?:(?:mutable|constexpr|consteval|static|noexcept(?:\s*\([^()]*\))?)\s*)*(?:->\s*[\w:<>,\s*&]+?\s*)?\{"
)
# An empty message, which refuses nothing: `std::string()`, `std::string{}`, `""`, `{}`.
_EMPTY_MESSAGE = r'(?:std::string\s*(?:\(\s*\)|\{\s*\})|""|\{\s*\})'
# A `return` of no refusal: nothing, or an empty message, alone or before further fields – braced, or in the
# parentheses of `StringObjectException(…)` (a bare `("", x)` is a comma expression: it returns `x`).
_NO_REFUSAL_RE = re.compile(
    rf"\breturn\s*(?:(?:StringObjectException\s*)?\{{\s*(?:{_EMPTY_MESSAGE}(?:\s*,[^;]*?)?)?\s*\}}"
    rf"|StringObjectException\s*\(\s*(?:{_EMPTY_MESSAGE}(?:\s*,[^;]*?)?)?\s*\)|{_EMPTY_MESSAGE})\s*;"
)
# The one stop a slice never meets: there are no objects.
_NOTHING_TO_SLICE_RE = re.compile(r"m_objects\s*\.\s*empty\s*\(\s*\)")


def _skips_before(body: str, pos: int, known: list[tuple[int, int]]) -> list[int]:
    """Where the checks may stop before reaching ``pos``: a ``continue`` or a ``break`` of a loop that holds it (a
    ``break`` in a ``switch`` inside that loop is the switch's), and a ``return`` of no refusal before it – but one
    of a lambda that does not hold ``pos``, and one taken only when there are no objects (under an ``if
    (m_objects.empty())``: a slice has objects). Skips in the spans ``known`` (read with a check) are left out."""
    code = _code(body)
    scopes = _scopes(body)
    loops = [s for s in scopes if s[2] != "switch"]
    found = []
    for start, end, *_ in loops:
        if not start < pos < end:
            continue
        for leave in re.finditer(r"\b(continue|break)\s*;", code[start:pos]):
            at = start + leave.start()
            # A statement of this loop: the innermost loop (for a `break`, loop or switch) that holds it.
            holders = [s for s in (loops if leave.group(1) == "continue" else scopes) if s[0] < at < s[1]]
            if min(holders, key=lambda s: s[1] - s[0])[:2] == (start, end):
                found.append(at)
    lambdas = _lambda_bodies(body)
    ifs = _if_statements(body)
    for ret in _NO_REFUSAL_RE.finditer(body, 0, pos):
        at = ret.start()
        if not code.startswith("return", at):
            continue  # Inside a literal.
        held = [lam for lam in lambdas if lam[0] < at < lam[1]]
        own = held and min(held, key=lambda lam: lam[1] - lam[0])
        if own and not own[0] < pos < own[1]:
            continue  # It ends a lambda the check is not in.
        if any(_NOTHING_TO_SLICE_RE.fullmatch(s["cond"]) for s in ifs if s["start"] < at < s["end"]):
            continue
        found.append(at)
    return [at for at in found if not any(a <= at < b for a, b in known)]


def _conditions_over(body: str, pos: int, known: list[tuple[int, int]]) -> list[str]:
    """Everything ``pos`` runs under: the conditions of the ``if``s and the ``else``s' ``if``s that hold it, the headers
    of the loops and ``switch``es that hold it, and the conditions over each skip before it (``_skips_before``)."""

    def around(at: int) -> list[str]:
        ifs = [s["cond"] for s in _if_statements(body) if s["start"] < at < s["end"]]
        return ifs + [cond for a, b, cond in _else_spans(body) if a < at < b]

    conds = around(pos) + [body[a:b] for start, end, _, (a, b) in _scopes(body) if start < pos < end]
    for skip in _skips_before(body, pos, known):
        conds += around(skip)
    return conds


# A member call that changes what it is called on.
_MODIFIERS = (
    r"push_back|emplace_back|push_front|emplace_front|pop_back|pop_front|insert|insert_or_assign|emplace|emplace_hint"
    r"|try_emplace|append|assign|resize|clear|erase|swap|merge|splice|reset|fill"
)
# A local and the members or elements of it written (`x`, `x.string`, `x[i]`).
_TARGET = r"(?<![\w.])(?<!->)(?P<name>\w+)(?:\s*(?:\.|->)\s*\w+|\s*\[[^\[\];]*\])*"
# A word that is no declaration's type.
_NOT_A_TYPE = (
    r"(?!(?:return|throw|delete|new|else|do|if|for|while|switch|case|catch|try|goto|co_return|co_yield|co_await"
    r"|using|typedef|namespace|struct|class|union|enum|template|operator|sizeof|alignof|decltype)\b)"
)
# A declaration's type, written before its name: its specifiers, its words (`unsigned int`, `long long`,
# `std::vector<int>`, `Type::Inner`) and any `&` or `*`.
_TYPE = (
    r"(?<![\w:])(?:(?:const|static|constexpr|volatile|thread_local)\s+)*(?:(?:unsigned|signed|long|short)\s+)*"
    + _NOT_A_TYPE
    + r"(?:::\s*)?\w+(?:\s*<[^;{}]*?>)?(?:\s*::\s*\w+(?:\s*<[^;{}]*?>)?)*(?:\s*[&*]+\s*|\s+)"
)
# A declaration's start: its type, the name.
_DECLARED = _TYPE + r"(?P<name>\w+)"
# A type written right before a position.
_TYPE_BEFORE_RE = re.compile(_TYPE + r"\Z")
# Every way a local is written: (pattern, whether it declares the local, whether only at a statement's start).
_WRITES = (
    (re.compile(_TARGET + r"\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)"), None, False),  # `x = …`, `x += …`, `x.y = …`
    (re.compile(r"(?:\+\+|--)\s*" + _TARGET), False, False),  # `++x`
    (re.compile(_TARGET + r"\s*(?:\+\+|--)"), False, False),  # `x++`
    (re.compile(_TARGET + rf"\s*(?:\.|->)\s*(?:{_MODIFIERS})\s*\("), False, False),  # `x.push_back(…)`
    (re.compile(_TARGET + r"\s*<<(?!=)"), False, True),  # `ss << …`
    (re.compile(_DECLARED + r"\s*[({]"), True, True),  # `T x(…)`, `T x{…}`
    (re.compile(r"\bauto\s*[&*]*\s*\[(?P<names>[^\]]*)\]\s*[=({]"), True, False),  # `auto [a, b] = …`
)
# A declaration with nothing written: where its name is seen.
_DECLARED_ONLY_RE = re.compile(_DECLARED + r"\s*;")
_ELSE_DO_RE = re.compile(r"(?<!\w)(?:else|do)\Z")
_CONTROL_BEFORE_RE = re.compile(r"\b(?:if(?:\s+constexpr)?|for|while|switch)\s*\Z")


@functools.lru_cache(maxsize=16)
def _header_closes(body: str) -> frozenset[int]:
    """Where the ``)`` of every ``if``, ``for``, ``while`` and ``switch`` header is: a statement may start after it."""
    closes = [s["cond_span"][1] for s in _if_statements(body)]
    return frozenset(closes + [header[1] for _, _, kind, header in _scopes(body) if kind != "do"])


def _starts_statement(body: str, at: int) -> bool:
    """Whether a statement starts at ``at``: after nothing, a ``;``, a brace, a label's ``:``, the ``)`` of a control
    header, an ``else`` or a ``do`` – never after a cast's or a call's ``)``."""
    code = _code(body)
    i = at
    while i > 0 and code[i - 1].isspace():
        i -= 1
    if i == 0 or code[i - 1] in ";{}" or (code[i - 1] == ":" and code[max(0, i - 2) : i] != "::"):
        return True
    if code[i - 1] == ")":
        return i - 1 in _header_closes(body)
    return _ELSE_DO_RE.search(code, max(0, i - 4), i) is not None


@functools.lru_cache(maxsize=16)
def _lambda_parameters(body: str) -> dict[int, int]:
    """Where each lambda's parameter list opens, and where the lambda's body ends: how far a parameter is seen."""
    code = _code(body)
    found = {}
    for match in _LAMBDA_RE.finditer(code):
        params = re.match(r"\[[^\[\]]*\]\s*\(", code[match.start() : match.end()])
        if params:
            found[match.start() + params.end() - 1] = balanced(code, match.end() - 1)
    return found


def _declaration_end(body: str, type_start: int, at: int) -> int | None:
    """How far a name declared at ``at`` is seen, its type written from ``type_start``: a declaration that starts a
    statement, to the end of its block; one in the header of an ``if``, a ``for``, a ``while`` or a ``switch``, to the
    end of that statement; a lambda's parameter given a default, to the end of the lambda's body. ``None`` anywhere
    else: nothing is declared there."""
    if _starts_statement(body, type_start):
        return _scope_end(body, at)
    code = _code(body)
    depth, i = 0, type_start - 1
    while i >= 0:  # The parenthesis the type is written in.
        if code[i] == ")":
            depth += 1
        elif code[i] == "(":
            if not depth:
                break
            depth -= 1
        elif code[i] in ";{}" and not depth:
            return None
        i -= 1
    if i < 0:
        return None
    between = code[i + 1 : type_start].strip()
    control = _CONTROL_BEFORE_RE.search(code, max(0, i - 40), i)
    if control and not between:
        return _statement_end(body, control.start())
    if i in _lambda_parameters(body) and (not between or between.endswith(",")):
        return _lambda_parameters(body)[i]
    return None


@dataclass
class _Local:
    """A write of a local of a function body: its name, where it is written, how far that is seen, what the write
    reads and what it runs under (literals blanked), and the process options those name."""

    name: str
    start: int
    end: int
    value: str
    keys: set[str]
    declared: int = -1


def _sees(body: str, local: _Local, at: int) -> bool:
    """Whether what a write of a local leaves is read at ``at``: after the write, as far as it is seen; or before it
    in a loop that holds both, when the declaration it writes is outside the loop's body – the next pass reads it."""
    if local.start < at < local.end:
        return True
    for start, end, kind, header in _scopes(body):
        body_start = start if kind == "do" else header[1]
        if kind != "switch" and start < at < local.start < end and local.declared < body_start:
            return True
    return False


def _locals(body: str, source: str, keys: set[str], known: list[tuple[int, int]]) -> list[_Local]:
    """Every write of a local of a function body (``_WRITES``: ``x = …`` and a compound assignment, to it, a member or
    an element of it, through a pointer too; ``++`` / ``--``; a call of a member that changes it; ``<<`` at a
    statement's start; a declaration, ``T x = …``, ``T x(…)``, ``T x{…}``, ``auto [a, b] = …``, ``T`` one name that
    ``unsigned``, ``signed``, ``long`` or ``short`` may precede) and the process options it depends on: what the write
    reads and what it runs under (``_conditions_over``) – through a configuration (``source``), by a quoted name, or
    through another local it reads (``_sees``). A local written in another way – passed by reference to a function, say
    – is not followed. A write is seen as far as the declaration it writes reaches (``_declaration_end``: one that
    starts a statement, to the end of its block; one in a ``for`` or an ``if`` header, to the end of that statement; a
    lambda's parameter given a default, to the end of the lambda), to the end of the body when the body does not declare
    it, and before it in a loop that holds both when that declaration is outside the loop's body."""
    code = _code(body)
    found: list[_Local] = []
    declarations: list[tuple[str, int, int]] = []
    for pattern, declares, at_start in _WRITES:
        for match in pattern.finditer(code):
            first = "names" if "names" in pattern.groupindex else "name"
            at = match.start(first)
            if at_start and not _starts_statement(body, match.start()):
                continue
            if declares:
                reach = _declaration_end(body, match.start(), at)
            elif declares is None:  # An assignment declares what a type is written right before.
                typed = _TYPE_BEFORE_RE.search(code, max(0, at - 200), at)
                reach = typed and _declaration_end(body, typed.start(), at)
            else:
                reach = None
            end = _plain_end(code, match.end())
            raw = body[match.end(first) : end] + " " + " ".join(_conditions_over(body, at, known))
            value = _code(raw)
            reads = (set(re.findall(rf"{source}(\w+)", value)) | set(re.findall(r'"(\w+)"', raw))) & keys
            for name in re.findall(r"\w+", match.group(first)):
                found.append(_Local(name, at, reach or len(body), value, reads))
                if reach:
                    declarations.append((name, at, reach))
    for match in _DECLARED_ONLY_RE.finditer(code):
        if _starts_statement(body, match.start()):
            at = match.start("name")
            declarations.append((match.group("name"), at, _scope_end(body, at)))
    for local in found:  # A write is seen as far as the declaration it writes, the innermost that holds it.
        holding = [d for d in declarations if d[0] == local.name and d[1] <= local.start < d[2]]
        if holding:
            _, local.declared, local.end = max(holding, key=lambda d: d[1])
    changed = True
    while changed:  # A local read from another names what that one names.
        changed = False
        for local in found:
            for other in found:
                if (
                    other is not local
                    and _sees(body, other, local.start)
                    and other.keys - local.keys
                    and re.search(rf"\b{other.name}\b", local.value)
                ):
                    local.keys |= other.keys
                    changed = True
    return found


def _organic_width(flow_cpp: str) -> list[str] | None:
    """The support line width the organic tree's checks compare: ``support_material_flow`` and its interface twin
    take ``support_line_width`` when above 0, else ``line_width``; a width of 0 (not a percent) is the automatic
    one, which for support is the nozzle (``Flow::auto_extrusion_width``)."""
    widths = set()
    for role, name in (
        ("frSupportMaterial", "support_material_flow"),
        ("frSupportMaterialInterface", "support_material_interface_flow"),
    ):
        found = re.search(
            rf"Flow\s+{name}\s*\([^)]*\)\s*\{{\s*return\s+Flow::new_from_config_width\(\s*{role}\s*,\s*"
            r"\(\s*object->config\(\)\.(\w+)(?:\.value)?\s*>\s*0\s*\)\s*\?\s*object->config\(\)\.(\w+)\s*:\s*"
            r"object->config\(\)\.(\w+)\s*,",
            flow_cpp,
        )
        if not found or found.group(1) != found.group(2):
            return None
        widths.add((found.group(1), found.group(3)))
    auto = re.search(
        r"float\s+Flow::auto_extrusion_width\s*\(\s*FlowRole\s+role\s*,\s*float\s+nozzle_diameter\s*\)\s*\{", flow_cpp
    )
    if len(widths) != 1 or not auto:
        return None
    switch = flow_cpp[auto.end() : balanced(flow_cpp, auto.end() - 1)]
    first = re.match(r"\s*switch\s*\(\s*role\s*\)\s*\{((?:\s*case\s+\w+\s*:)+)\s*return\s+nozzle_diameter\s*;", switch)
    config_width = re.search(
        r"if\s*\(\s*!\s*width\.percent\s*&&\s*width\.value\s*<=\s*0\.?\s*\)\s*\{\s*\w+\s*=\s*"
        r"auto_extrusion_width\(\s*role\s*,\s*nozzle_diameter\s*\)\s*;",
        flow_cpp,
    )
    if (
        not first
        or not config_width
        or not {"frSupportMaterial", "frSupportMaterialInterface"} <= set(re.findall(r"case\s+(\w+)", first.group(1)))
    ):
        return None
    return list(widths.pop())


def object_checks(
    print_cpp: str,
    print_hpp: str,
    config_header: str,
    flow_cpp: str,
    keys: set[str],
    defines: dict[str, str],
    enums: Enumerators,
) -> tuple[list[dict], list[str]]:
    """What ``Print::validate`` refuses of each object that the process settings and the printer decide alone. Both
    command lines run it on every slice and exit on its first message.

    Read into data:

    * a layer height above the nozzle (``layer_nozzle``): Bambu Studio's process preset nozzle (``primary``), or
      one the print uses (``used``, OrcaSlicer's smallest – which nozzles depends on the model's filaments);
    * each object's line widths (``object_line_width``): one no wider than the layer is refused (0 is the automatic
      width, always taken), so is one wider than a number of times the nozzle; a width checked only under a
      condition (the support's with support or a raft) carries it;
    * OrcaSlicer's bridge narrower than the layer while thick bridges are not both on (``bridge_layer``);
    * OrcaSlicer's organic tree: its tip no narrower than the support line, its branch no narrower than twice that
      and than its tip (``organic_tree``).

    A check under an ``else`` or a ``switch``; after a ``continue`` or a ``break`` of a loop that holds it, or after a
    ``return`` of no refusal – nothing, or an empty message (``std::string()``, ``""``, ``{}``) alone or before further
    fields, braced or in ``StringObjectException(…)`` (but the one taken when there are no objects); or – for the layer
    heights and the bridge, which carry no condition – under any ``if``, runs under a condition not read: it is not
    read. What needs the model – several objects in spiral vase mode, materials, the prime tower, the build volume – is
    the slicer's to judge. Every other refusal that names a process option is printed, never passed over: named in its
    own words or in anything it runs under – an ``if`` or an ``else``'s ``if`` around it, the header of a loop or a
    ``switch`` that holds it, the ``if`` of a skip before it – through any configuration (an object's, a region's, the
    defaults, a name given to one or declared of a configuration's type) or through a local, by each write of it that
    reaches the refusal and what that write runs under (``_locals``: an assignment, through a pointer too, ``++`` /
    ``--``, a member call that changes it, ``<<`` at a statement's start, a declaration of a type of one name that
    ``unsigned``, ``signed``, ``long`` or ``short`` may precede – another local's options among them; read after the
    write, and before it in a loop that holds both when the local is declared outside the loop's body). A local written
    in another way – passed by reference to a function, say – is not followed. A statement ends by its kind; one no
    keyword heads, at its first ``;`` that no bracket holds, outside string and character literals.
    """
    if _OBJECT_VALIDATE not in print_cpp:
        return [], ["no Print::validate found: its checks not read"]
    body = function_body(print_cpp, _OBJECT_VALIDATE)
    predicates = _predicates(print_hpp)
    trees = _tree_types(config_header, enums)
    checks: list[dict] = []
    notes: list[str] = []
    read_spans: list[tuple[int, int]] = []
    code = _code(body)
    ifs = _if_statements(body)
    elses = _else_spans(body)
    scopes = _scopes(body)
    switches = [(a, b) for a, b, kind, _ in scopes if kind == "switch"]
    known_skips = [(m.start(), m.end()) for m in re.finditer(_BRIDGE_SKIP_RE, body)]  # Skips a check is read with.

    def conditions_at(pos: int) -> list[str]:
        return [s["cond"] for s in ifs if s["start"] < pos < s["end"] and "validate_extrusion_width" not in s["cond"]]

    def unconditioned(pos: int) -> bool:
        """Whether a check at ``pos`` runs under its ``if``s alone: no ``else`` or ``switch`` holds it, no skip
        (``_skips_before``) comes before it."""
        return (
            not any(a < pos < b for a, b, _ in elses)
            and not any(a < pos < b for a, b in switches)
            and not _skips_before(body, pos, known_skips)
        )

    def bare(pos: int) -> bool:
        """Whether a check that carries no condition runs under none."""
        return unconditioned(pos) and not conditions_at(pos)

    def tests_of(conds: list[str]) -> list[list[dict]] | None:
        groups = [_option_tests(cond, keys, enums, predicates, trees) for cond in conds]
        return None if None in groups else groups  # type: ignore[return-value]

    # The layer heights against the nozzle.
    heights = {
        "initial_layer_print_height": r"m_config\.initial_layer_print_height\.value",
        "layer_height": r"object->config\(\)\.layer_height\.value",
    }
    by_nozzle: dict[str, list[str]] = {}
    for key, source in heights.items():
        declared = re.search(rf"double\s+{key}\s*=\s*{source}\s*;", body)
        compared = re.search(rf"if\s*\(\s*{key}\s*>\s*(\w+)\s*\)\s*return\b", body)
        nozzle = compared and _nozzle_bound(body, compared.group(1))
        if not declared or not compared or nozzle is None or key not in keys or not bare(compared.start()):
            notes.append(f"Print::validate holds {key} to the nozzle in a form not read")
            continue
        by_nozzle.setdefault(nozzle, []).append(key)
        read_spans.append((compared.start(), _statement_end(body, compared.start())))
    checks += [{"kind": "layer_nozzle", "keys": names, "nozzle": nozzle} for nozzle, names in by_nozzle.items()]

    # Each object's line widths, through the one lambda that checks them.
    lam = re.search(r"auto\s+validate_extrusion_width\s*=\s*\[[^\]]*\]\s*\([^)]*\)\s*->\s*bool\s*\{", body)
    calls = list(_WIDTH_CALL_RE.finditer(body))
    if lam or calls:
        lam_body = body[lam.end() : balanced(body, lam.end() - 1)] if lam else ""
        least = re.search(
            r"extrusion_width_min\s*=\s*config\.get_abs_value\(\s*opt_key\s*(?:,\s*(\w+)\s*)?\)", lam_body
        )
        most = re.search(r"extrusion_width_max\s*=\s*config\.get_abs_value\(\s*opt_key\s*(?:,\s*(\w+)\s*)?\)", lam_body)
        over = re.search(r"extrusion_width_max\s*>\s*(\w+)\s*\*\s*([\w.]+)", lam_body)
        factor = over and defines.get(over.group(2), over.group(2)).rstrip("fF")
        nozzle = over and _nozzle_bound(body, over.group(1))
        percents = {least and least.group(1), most and most.group(1)} if least and most else {"?"}
        try:
            times = _number_of(factor) if factor else None
        except ValueError:
            times = None
        shaped = (
            re.search(r"extrusion_width_min\s*==\s*0\s*\)", lam_body)
            and re.search(r"extrusion_width_min\s*<=\s*layer_height", lam_body)
            and percents in ({None}, {"min_nozzle_diameter", "max_nozzle_diameter"})
        )
        widths: list[str] = []
        when: dict[str, list[list[dict]]] = {}
        unread = not (lam and shaped and times is not None and nozzle)
        for call in calls:
            if call.group(1):
                names = [call.group(1)]
            else:
                lists = list(_FOR_KEYS_RE.finditer(body, 0, call.start()))
                header = lists[-1] if lists else None
                if not header or _statement_span(body, header.start(), body.index("(", header.start())) < call.end():
                    unread = True
                    continue
                names = re.findall(r'"(\w+)"', header.group(1))
            groups = tests_of(conditions_at(call.start()))
            if groups is None or not set(names) <= keys or not unconditioned(call.start()):
                unread = True
                continue
            for name in names:
                if name in widths:
                    unread = True  # A width checked twice may be checked under two conditions: not read.
                    continue
                widths.append(name)
                if groups:
                    when[name] = groups
        if unread:
            notes.append("Print::validate checks each object's line widths in a form not read")
        else:
            check: dict = {
                "kind": "object_line_width",
                "keys": widths,
                "layer": "layer_height",
                "percent_of_used_nozzle": percents == {"min_nozzle_diameter", "max_nozzle_diameter"},
                "times_nozzle": times,
                "nozzle": nozzle,
            }
            if when:
                check["when"] = when
            checks.append(check)
            for call in calls:
                read_spans.append((call.start(), code.index(";", call.end()) + 1))

    # OrcaSlicer's bridge against the layer.
    if "bridge_width" in body:
        thick = re.search(
            r"const\s+bool\s+(\w+)\s*=\s*object->config\(\)\.(\w+)\s*&&\s*object->config\(\)\.(\w+)\s*;", body
        )
        option = re.search(r"const\s+auto\s*&\s*bridge_width_opt\s*=\s*region\.config\(\)\.(\w+)\s*;", body)
        taken = re.search(r"bridge_width\s*=\s*bridge_width_opt\.get_abs_value\(\s*nozzle_diameter\s*\)\s*;", body)
        skipped = re.search(_BRIDGE_SKIP_RE, body)
        thin = thick and re.search(rf"if\s*\(\s*!\s*{thick.group(1)}\s*&&\s*bridge_width\s*<\s*layer_height\s*\)", body)
        if (
            thick
            and option
            and taken
            and skipped
            and thin
            and {thick.group(2), thick.group(3), option.group(1)} <= keys
            and bare(thin.start())
        ):
            checks.append(
                {
                    "kind": "bridge_layer",
                    "key": option.group(1),
                    "layer": "layer_height",
                    "when": [[{"key": thick.group(2), "op": "false"}, {"key": thick.group(3), "op": "false"}]],
                }
            )
            read_spans.append((thin.start(), _statement_span(body, thin.start(), body.index("(", thin.start()))))
            over = re.search(r"if\s*\(\s*bridge_width\s*>\s*nozzle_diameter\s*\)", body)
            if over:  # The bridge above its own nozzle: `validate`'s bridge at the smallest nozzle holds it.
                read_spans.append((over.start(), _statement_span(body, over.start(), body.index("(", over.start()))))
        else:
            notes.append("Print::validate checks the bridge width in a form not read")

    # OrcaSlicer's organic tree supports.
    width_at = re.search(
        r"float\s+extrusion_width\s*=\s*std::min\(\s*support_material_flow\(\s*object\s*\)\.width\(\)\s*,\s*"
        r"support_material_interface_flow\(\s*object\s*\)\.width\(\)\s*\)\s*;",
        body,
    )
    tip_branch = list(
        re.finditer(
            r"if\s*\(\s*object->config\(\)\.(\w+)\s*<\s*(?:(\d+(?:\.\d*)?)\s*\*\s*)?"
            r"(extrusion_width|object->config\(\)\.\w+)(\s*-\s*EPSILON)?\s*\)\s*return",
            body[width_at.end() :] if width_at else body,
        )
    )
    offset = width_at.end() if width_at else 0
    if width_at or tip_branch:
        width = _organic_width(flow_cpp)
        groups = width_at and tests_of(conditions_at(width_at.start()))
        tip = next((t for t in tip_branch if t[3] == "extrusion_width" and not t[2] and t[4]), None)
        branch = next((t for t in tip_branch if t[3] == "extrusion_width" and t[2] and t[4]), None)
        pair = next((t for t in tip_branch if t[3].startswith("object->config()")), None)
        if (
            groups
            and width
            and tip
            and branch
            and pair
            and len(tip_branch) == 3
            and pair[1] == branch[1]
            and pair[3].endswith(f".{tip[1]}")
            and all(
                unconditioned(offset + found.start())
                and conditions_at(offset + found.start()) == conditions_at(width_at.start())
                for found in tip_branch
            )
        ):
            checks.append(
                {
                    "kind": "organic_tree",
                    "when": groups,
                    "tip": tip[1],
                    "branch": branch[1],
                    "width": width,
                    "branch_times": _number_of(branch[2]),
                }
            )
            for found in tip_branch:
                at = offset + found.start()
                read_spans.append((at, _statement_span(body, at, body.index("(", at))))
        else:
            notes.append("Print::validate checks the organic tree in a form not read")

    # Every other refusal that names a process option: printed.
    def read(pos: int) -> bool:
        return any(a <= pos < b for a, b in read_spans)

    # A configuration given a name names its options; so does a local, by everything assigned to it.
    names = sorted({name for found in re.findall(_CONFIG_NAME_RE, code) for name in found if name})
    source = rf"(?:{_ANY_SOURCE}|\b(?:{'|'.join(names)})\s*(?:\.|->)\s*)" if names else _ANY_SOURCE
    locals_read = [local for local in _locals(body, source, keys, known_skips) if local.keys]
    named: set[str] = set()
    for ret in re.finditer(r"\breturn\b", code):
        at = ret.start()
        if read(at):
            continue
        raw = body[at : _plain_end(code, at)] + " " + " ".join(_conditions_over(body, at, known_skips))
        text = _code(raw)
        named |= set(re.findall(r'"(\w+)"', raw)) & keys
        named |= set(re.findall(rf"{source}(\w+)", text)) & keys
        named |= {
            key
            for local in locals_read
            if _sees(body, local, at) and re.search(rf"\b{local.name}\b", text)
            for key in local.keys
        }
    named |= set(re.findall(r'\.opt_key\s*=\s*"(\w+)"', body)) & keys
    if named:
        notes.append(
            f"Print::validate names {', '.join(sorted(named))} in checks the panel does not judge – they need the "
            "model or the filaments, only warn, or take a form not read"
        )
    return checks, notes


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
    # OrcaSlicer's scaling factor is a variable (`double SCALING_FACTOR = SCALING_FACTOR_INTERNAL;`); nothing in the
    # pinned sources assigns it again, so the command line slices with the value it starts with.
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
    objects, object_notes = object_checks(
        read("src/libslic3r/Print.cpp"),
        read("src/libslic3r/Print.hpp"),
        config_header,
        read("src/libslic3r/Flow.cpp"),
        set(schema),
        validate_defines,
        enums,
    )
    rules["validate"] = combined + objects
    return schema, tree, rules, notes + rule_notes + choice_notes + check_notes + object_notes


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
