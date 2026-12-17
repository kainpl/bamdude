"""The colour of a mixed filament, as Bambu Studio shows it (G01·Н spec §11).

Studio's data, our code. ``mix_colour`` behaves as Studio's ``blend_color_multi``
(``src/libslic3r/FilamentMixer.cpp``): a measured recipe of the same component
colours first (``lookup_measured_blend_color`` in ``ColorDecomposeRecipe.cpp`` –
an exact ratio, else a Lab interpolation between the recipes), and only where no
recipe of the components exists the FilamentMixer polynomial model
(``FilamentMixerModel.hpp``), folded pairwise. The recipes and the model's
coefficients are Studio's files under ``data/filament_mixing`` (see its
``NOTICE.md``); the arithmetic follows Studio's step by step – the float32 mix
ratio, C ``lround``, the truncation of the model's output – so a colour here is
the colour Studio's dialog shows.
"""

from __future__ import annotations

import json
import math
import re
import struct
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path

from backend.app.utils.mixed_filaments import Mix

_DATA = Path(__file__).resolve().parents[1] / "data" / "filament_mixing"
_HEX = re.compile(r"#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})")
#: Studio's colour for a mix it cannot paint (``FilamentBitmapUtils.cpp`` ``kFallback``).
FALLBACK = "#808080"

RGB = tuple[int, int, int]
Lab = tuple[float, float, float]


def _lround(x: float) -> int:
    """C ``std::lround``: half away from zero (Python's ``round`` is half to even)."""
    whole = math.floor(abs(x))
    if abs(x) - whole >= 0.5:
        whole += 1
    return int(whole) if x >= 0 else -int(whole)


def _float32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _parse(colour: str) -> RGB | None:
    """``sscanf("#%02x%02x%02x")``: a ``#`` and the first six hex digits (an alpha after them is ignored)."""
    match = _HEX.match(colour.strip()) if isinstance(colour, str) else None
    if match is None:
        return None
    return int(match.group(1), 16), int(match.group(2), 16), int(match.group(3), 16)


def _hex(rgb: RGB) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


# --- the FilamentMixer model -------------------------------------------------------


@cache
def _model() -> tuple[
    tuple[tuple[tuple[int, int], ...], ...], tuple[tuple[float, float, float], ...], tuple[float, ...]
]:
    data = json.loads((_DATA / "filament_mixer_model.json").read_text(encoding="utf-8"))
    # Each feature as its (input, power) factors in input order: the product is taken in the header's order.
    terms = tuple(tuple((j, p) for j, p in enumerate(powers) if p) for powers in data["powers"])
    return terms, tuple(tuple(row) for row in data["coef"]), tuple(data["intercept"])


def _lerp(a: RGB, b: RGB, t: float) -> RGB:
    """``filament_mixer::lerp``: ``t`` (a float32) 0 = all ``a``, 1 = all ``b``."""
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    terms, coef, intercept = _model()
    x = (*map(float, a), *map(float, b), float(t))
    features = []
    for factors in terms:
        value = 1.0
        for j, power in factors:
            p = 1.0
            for _ in range(power):
                p *= x[j]
            value *= p
        features.append(value)
    out = []
    for c in range(3):
        total = intercept[c]
        for i, feature in enumerate(features):
            total += feature * coef[i][c]
        out.append(min(255, max(0, int(total))))  # truncation, as numpy's astype(int)
    return out[0], out[1], out[2]


# --- Studio's measured recipes ----------------------------------------------------------


def _srgb_to_linear(v: float) -> float:
    v /= 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _lab_component(v: float) -> float:
    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0
    return math.cbrt(v) if v > eps else (kappa * v + 16.0) / 116.0


def _rgb_to_lab(rgb: RGB) -> Lab:
    r, g, b = (_srgb_to_linear(v) for v in rgb)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    fx, fy, fz = _lab_component(x), _lab_component(y), _lab_component(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def _lab_to_hex(lab: Lab) -> str:
    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def f_inv(t: float) -> float:
        t3 = t * t * t
        return t3 if t3 > eps else (t * 116.0 - 16.0) / kappa

    fy = (lab[0] + 16.0) / 116.0
    fx = lab[1] / 500.0 + fy
    fz = fy - lab[2] / 200.0
    x, y, z = 0.95047 * f_inv(fx), 1.0 * f_inv(fy), 1.08883 * f_inv(fz)
    r = 3.2406 * x - 1.5372 * y - 0.4986 * z
    g = -0.9689 * x + 1.8758 * y + 0.0415 * z
    b = 0.0557 * x - 0.2040 * y + 1.0570 * z

    def u8(c: float) -> int:
        c = max(0.0, min(1.0, c))
        c = 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055
        return max(0, min(255, _lround(c * 255.0)))

    return _hex((u8(r), u8(g), u8(b)))


def _canonical(colours: Sequence[str], ratios: Sequence[int]) -> tuple[str, list[int]] | None:
    """The components sorted by (colour, ratio), so the order a caller names them in does not matter."""
    if not colours or len(colours) != len(ratios):
        return None
    pairs = []
    for colour, ratio in zip(colours, ratios, strict=True):
        rgb = _parse(colour)
        if rgb is None:
            return None
        pairs.append((_hex(rgb), ratio))
    pairs.sort()
    return "".join(hex_ for hex_, _ in pairs), [ratio for _, ratio in pairs]


@cache
def _recipes() -> dict[str, tuple[tuple[tuple[int, ...], Lab, str], ...]]:
    """Measured and interpolated recipes grouped by their canonical component colours."""
    data = json.loads((_DATA / "standard_color_recipes.json").read_text(encoding="utf-8"))
    grouped: dict[str, list[tuple[tuple[int, ...], Lab, str]]] = {}
    for item in data.get("entries", []):
        if not isinstance(item, dict) or item.get("source") not in ("measured", "interpolated"):
            continue
        colours = [c.get("rgb", "") for c in item.get("components", []) if isinstance(c, dict)]
        ratios = [r for r in item.get("ratios", []) if isinstance(r, int) and not isinstance(r, bool)]
        measured = item.get("measured_rgb", "")
        if len(colours) < 2 or len(colours) != len(ratios) or not measured:
            continue
        lab_values = item.get("measured_lab")
        if isinstance(lab_values, list) and len(lab_values) >= 3:
            lab: Lab = (float(lab_values[0]), float(lab_values[1]), float(lab_values[2]))
        else:
            rgb = _parse(measured)
            if rgb is None:
                continue
            lab = _rgb_to_lab(rgb)
        canonical = _canonical(colours, ratios)
        if canonical is None:
            continue
        key, anchor_ratios = canonical
        grouped.setdefault(key, []).append((tuple(anchor_ratios), lab, measured))
    return {key: tuple(anchors) for key, anchors in grouped.items()}


def _partial_sort(items: list, k: int, less) -> None:
    """libstdc++'s ``std::partial_sort`` (a heap select, then a heap sort of the first ``k``), in place.

    Recipes at exactly the same distance are then picked as Studio picks them; a
    stable sort keeps a different one of a tie (two recipes at sqrt(205) from a
    1/3 split of three colours).
    """

    def adjust(hole: int, length: int, value) -> None:
        top = hole
        child = hole
        while child < (length - 1) // 2:
            child = 2 * (child + 1)
            if less(items[child], items[child - 1]):
                child -= 1
            items[hole] = items[child]
            hole = child
        if length % 2 == 0 and child == (length - 2) // 2:
            child = 2 * (child + 1)
            items[hole] = items[child - 1]
            hole = child - 1
        while hole > top:
            parent = (hole - 1) // 2
            if not less(items[parent], value):
                break
            items[hole] = items[parent]
            hole = parent
        items[hole] = value

    def pop(last: int, result: int) -> None:
        value = items[result]
        items[result] = items[0]
        adjust(0, last, value)

    if k >= 2:
        for parent in range((k - 2) // 2, -1, -1):
            adjust(parent, k, items[parent])
    for i in range(k, len(items)):
        if less(items[i], items[0]):
            pop(k, i)
    for last in range(k, 1, -1):
        pop(last - 1, last - 1)


def _measured(colours: Sequence[str], weights: Sequence[int]) -> str | None:
    """``lookup_measured_blend_color``: a recipe's colour, or the Lab interpolation of the recipes nearby."""
    if len(colours) < 2 or len(colours) != len(weights):
        return None
    canonical = _canonical(colours, weights)
    if canonical is None:
        return None
    key, ratios = canonical
    total = sum(ratios)
    if total > 0 and total != 100:
        ratios = [_lround(r * 100.0 / total) for r in ratios]
        drift = 100 - sum(ratios)
        if drift:
            ratios[ratios.index(max(ratios))] += drift
    anchors = _recipes().get(key)
    if not anchors:
        return None
    for anchor_ratios, _lab, colour in anchors:
        if list(anchor_ratios) == ratios:
            return colour
    if len(anchors) < 2:
        return None
    if len(colours) == 2:
        # Linear along the first ratio; t may leave [0, 1] past the measured ends (Studio: no jump at the edge).
        by_ratio = sorted(anchors, key=lambda anchor: anchor[0][0])
        x = float(ratios[0])
        lo = 0
        while lo + 2 < len(by_ratio) and float(by_ratio[lo + 1][0][0]) <= x:
            lo += 1
        (r0, lab0, _), (r1, lab1, _) = by_ratio[lo], by_ratio[lo + 1]
        span = float(r1[0] - r0[0])
        t = (x - float(r0[0])) / span if span > 0.0 else 0.0
        return _lab_to_hex(tuple(lab0[i] + t * (lab1[i] - lab0[i]) for i in range(3)))
    # Three and more: inverse-distance weights (p = 2) of the three nearest recipes in the first two ratios.
    ra, rb = float(ratios[0]), float(ratios[1])
    distances = []
    for anchor_ratios, lab, colour in anchors:
        d = math.sqrt((ra - float(anchor_ratios[0])) ** 2.0 + (rb - float(anchor_ratios[1])) ** 2.0)
        if d == 0.0:
            return colour
        distances.append((d, lab))
    k = min(3, len(distances))
    _partial_sort(distances, k, lambda a, b: a[0] < b[0])
    num_l = num_a = num_b = den = 0.0
    for d, lab in distances[:k]:
        w = 1.0 / (d * d)
        num_l += w * lab[0]
        num_a += w * lab[1]
        num_b += w * lab[2]
        den += w
    return _lab_to_hex((num_l / den, num_a / den, num_b / den))


def _blend(colours: Sequence[str], weights: Sequence[int]) -> str:
    """``blend_color_multi`` over integer weights."""
    if len(colours) >= 2 and len(colours) == len(weights):
        measured = _measured(colours, weights)
        if measured:
            return measured.upper()
    if not colours:
        return "#000000"
    if len(colours) == 1:
        return _hex(_parse(colours[0]) or (128, 128, 128))
    rgb: RGB = (128, 128, 128)
    accumulated = 0
    for colour, weight in zip(colours, weights, strict=False):
        if weight <= 0:
            continue
        component = _parse(colour) or (128, 128, 128)
        if accumulated == 0:
            rgb, accumulated = component, weight
        else:
            new_total = accumulated + weight
            rgb = _lerp(rgb, component, _float32(_float32(weight) / _float32(new_total)))
            accumulated = new_total
    return _hex(rgb) if accumulated else "#000000"


def mix_colour(colours: Sequence[str], weights: Sequence[float]) -> str:
    """The colour of ``colours`` mixed by ``weights`` (shares), ``#RRGGBB`` – Studio's dialog scales them by 10000."""
    return _blend(list(colours), [_lround(float(w) * 10000) for w in weights])


def colour_of(mix: Mix, slot_colours: Mapping[int, str]) -> str:
    """A mix's colour from its components' colours (``slot_colours`` by 1-based slot).

    A gradient is shown as an even split of its two ends; otherwise the mix's
    ratios as shares (an even split when it has none). A component without a
    colour gives Studio's grey.
    """
    components = list(mix.components)
    if not components:
        return FALLBACK
    if mix.gradient is not None and len(components) >= 2:
        components = [components[0], components[-1]]
        shares = [0.5, 0.5]
    elif mix.ratios and len(mix.ratios) == len(components):
        total = sum(mix.ratios)
        shares = [r / total for r in mix.ratios] if abs(total - 1.0) > 1e-6 else list(mix.ratios)
    else:
        shares = [1.0 / len(components)] * len(components)
    colours = [slot_colours.get(slot) for slot in components]
    if any(not isinstance(colour, str) or _parse(colour) is None for colour in colours):
        return FALLBACK
    return mix_colour(colours, shares)


def _rgba(colour: str) -> tuple[int, int, int, int] | None:
    text = colour.strip().lstrip("#") if isinstance(colour, str) else ""
    if len(text) not in (6, 8) or any(c not in "0123456789abcdefABCDEF" for c in text):
        return None
    alpha = int(text[6:8], 16) if len(text) == 8 else 255
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), alpha


def same_colour(a: str, b: str) -> bool:
    """Whether two colours are one: ``#ff0000`` = ``#FF0000FF``; unreadable colours are compared as written."""
    left, right = _rgba(a), _rgba(b)
    if left is None or right is None:
        return a == b
    return left == right
