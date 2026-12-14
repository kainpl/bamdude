"""Color comparison utilities for RFID/firmware color matching."""

import math

# Alpha byte that means "fully opaque". Bambu firmware reports every opaque
# spool as RRGGBBFF, so this is the overwhelmingly common value.
_OPAQUE_ALPHA = "FF"


def spoolman_color_hex(rgba: str | None) -> str | None:
    """Normalise an RRGGBB(AA) value to what Spoolman's ``color_hex`` should hold
    (upstream 73912d4f, #2912).

    Eight characters only when the spool is genuinely translucent. Truncating to
    six unconditionally turned a clear spool's ``00000000`` into opaque black;
    passing everything through would rewrite the ``color_hex`` of every opaque
    spool on its next touch. Keeping the opaque case at six leaves existing data
    byte-identical.

    ``None`` for a missing value. Shorter than six passes through unchanged, so
    a malformed colour is not reshaped into something that looks valid.
    """
    if not rgba:
        return None
    clean = rgba.strip().removeprefix("#").upper()
    if len(clean) < 6:
        return clean or None
    if len(clean) >= 8 and clean[6:8] != _OPAQUE_ALPHA:
        return clean[:8]
    return clean[:6]


def color_match_key(color_hex: str | None) -> str:
    """The key two colours are compared on: **the shape they would be stored as**.

    The same rule as :func:`spoolman_color_hex`, so two colours match exactly when
    storing them would give the same value. ``000000FF`` still matches the
    six-character ``000000`` every existing filament holds (without that, the next
    AMS sync mints a duplicate filament for every spool), while a clear
    ``00000000`` gets its own filament and never matches the black one, in either
    direction. ``""`` rather than ``None`` so callers compare without guarding.
    """
    return spoolman_color_hex(color_hex) or ""


def colors_similar(hex_a: str, hex_b: str, threshold: int = 50) -> bool:
    """Compare two RRGGBB(AA) hex colors with tolerance for RFID/firmware variations.

    Uses Euclidean RGB distance. Alpha channel (bytes 7-8) is ignored.
    Default threshold of 50 accommodates typical RFID read variations
    (e.g. 7CC4D5 vs 56B7E6 = distance ~43.6) while rejecting clearly
    different colors (e.g. red vs blue = distance ~360).
    """
    a = hex_a.strip().upper()
    b = hex_b.strip().upper()
    if a == b:
        return True
    if len(a) < 6 or len(b) < 6:
        return False
    try:
        ra, ga, ba = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        rb, gb, bb = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
    except ValueError:
        return False
    dist = ((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5
    return dist <= threshold


# --- Perceptual colour difference (CIEDE2000) --------------------------------------------
#
# The routing's colour preference among trays without an exact match (upstream #3917). The
# same algorithm as the frontend's ``utils/amsHelpers.colorDistance`` – sRGB under D65 to
# L*a*b*, CIEDE2000 with kL = kC = kH = 1 – so the print dialog's provisional mapping and the
# server's plan agree (``test_perceptual_color_distance.py`` holds the two to the same figures).

_D65_WHITE = (0.95047, 1.0, 1.08883)
_LAB_DELTA = 6 / 29


def _hex_to_lab(hex_color: str | None) -> tuple[float, float, float] | None:
    cleaned = (hex_color or "").replace("#", "").strip().lower()
    if len(cleaned) < 6:
        return None
    try:
        channels = [int(cleaned[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    except ValueError:
        return None
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
    y = 0.2126729 * r + 0.7151522 * g + 0.072175 * b
    z = 0.0193339 * r + 0.119192 * g + 0.9503041 * b

    def f(t: float) -> float:
        return t ** (1 / 3) if t > _LAB_DELTA**3 else t / (3 * _LAB_DELTA * _LAB_DELTA) + 4 / 29

    fx, fy, fz = (f(v / _D65_WHITE[i]) for i, v in enumerate((x, y, z)))
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _ciede2000(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    l1, a1, b1 = lab1
    l2, a2, b2 = lab2
    c1 = math.hypot(a1, b1)
    c2 = math.hypot(a2, b2)
    c_bar7 = ((c1 + c2) / 2) ** 7
    g_factor = 0.5 * (1 - math.sqrt(c_bar7 / (c_bar7 + 25**7)))
    a1p = (1 + g_factor) * a1
    a2p = (1 + g_factor) * a2
    c1p = math.hypot(a1p, b1)
    c2p = math.hypot(a2p, b2)

    def hue(ap: float, bp: float) -> float:
        if ap == 0 and bp == 0:
            return 0.0
        deg = math.degrees(math.atan2(bp, ap))
        return deg + 360 if deg < 0 else deg

    h1p = hue(a1p, b1)
    h2p = hue(a2p, b2)
    dlp = l2 - l1
    dcp = c2p - c1p
    chroma_product = c1p * c2p
    dhp = 0.0
    if chroma_product != 0:
        dhp = h2p - h1p
        if dhp > 180:
            dhp -= 360
        elif dhp < -180:
            dhp += 360
    dhp_big = 2 * math.sqrt(chroma_product) * math.sin(math.radians(dhp) / 2)
    l_bar = (l1 + l2) / 2
    c_bar = (c1p + c2p) / 2
    if chroma_product == 0:
        h_bar = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        h_bar = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        h_bar = (h1p + h2p + 360) / 2
    else:
        h_bar = (h1p + h2p - 360) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(h_bar - 30))
        + 0.24 * math.cos(math.radians(2 * h_bar))
        + 0.32 * math.cos(math.radians(3 * h_bar + 6))
        - 0.2 * math.cos(math.radians(4 * h_bar - 63))
    )
    c_bar_p7 = c_bar**7
    rc = 2 * math.sqrt(c_bar_p7 / (c_bar_p7 + 25**7))
    sl = 1 + (0.015 * (l_bar - 50) ** 2) / math.sqrt(20 + (l_bar - 50) ** 2)
    sc = 1 + 0.045 * c_bar
    sh = 1 + 0.015 * c_bar * t
    rt = -math.sin(math.radians(2 * (30 * math.exp(-(((h_bar - 275) / 25) ** 2))))) * rc
    dl_term = dlp / sl
    dc_term = dcp / sc
    dh_term = dhp_big / sh
    return math.sqrt(dl_term**2 + dc_term**2 + dh_term**2 + rt * dc_term * dh_term)


def perceptual_color_distance(hex_a: str | None, hex_b: str | None) -> float | None:
    """CIEDE2000 ΔE between two ``RRGGBB(AA)`` colours (alpha ignored), or None when either is unusable."""
    lab_a = _hex_to_lab(hex_a)
    lab_b = _hex_to_lab(hex_b)
    if lab_a is None or lab_b is None:
        return None
    return _ciede2000(lab_a, lab_b)


#: Below a just-noticeable difference (CIEDE2000 1.0): no eye tells the two colours apart (upstream #3763).
FORCED_COLOR_MAX_DELTA_E = 1.0


def _six_hex(value: str | None) -> str | None:
    value = (value or "").strip().lstrip("#").upper()
    if len(value) not in (6, 8) or any(c not in "0123456789ABCDEF" for c in value):
        return None
    return value[:6]


def forced_colors_match(color1: str | None, color2: str | None) -> bool:
    """Whether two colours are the same colour for a forced colour match (upstream #3763).

    The same six hex digits (alpha ignored), or a perceptual difference below a
    just-noticeable one: a catalogue colour and a slicer preset's often differ by
    a shade of rounding (``55B688`` against ``55B687``). Anything that is not a
    colour matches nothing. The one rule for every forced-colour check – the
    routing's strict refusal and its pin, the offline list, the inventory's stock
    – while the routing still ranks the very same hex first. The twin of the
    frontend's ``forcedColorsMatch`` (``utils/amsHelpers.ts``); not the looser
    :func:`colors_similar`.
    """
    key1, key2 = _six_hex(color1), _six_hex(color2)
    if key1 is None or key2 is None:
        return False
    if key1 == key2:
        return True
    distance = perceptual_color_distance(key1, key2)
    return distance is not None and distance < FORCED_COLOR_MAX_DELTA_E
