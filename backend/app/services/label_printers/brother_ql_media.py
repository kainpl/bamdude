"""Models and media of the supported Brother QL printers (upstream #3612, #3833, #3937).

Pure data, so the fit rule and the settings can size a label without importing the
driver. Values are from Brother's "Raster Command Reference QL-800/810W/820NWB" and
agree with brother_ql's tables. All dots are at 300 dpi. The print head has 720
pins; a tape narrower than the head sits ``left_margin_pins`` pins into the raster
line.
"""

from __future__ import annotations

from dataclasses import dataclass

HEAD_PINS = 720
BYTES_PER_LINE = HEAD_PINS // 8  # 90
DPI = 300
#: The resolution a Brother QL label is drawn at (300 dpi).
DOTS_PER_MM = DPI / 25.4
#: Rendering at 300 dpi may land a pixel or two off the exact dot width.
FIT_TOLERANCE_DOTS = 2

# ESC i z media type byte.
MEDIA_TYPE_CONTINUOUS = 0x0A
MEDIA_TYPE_DIE_CUT = 0x0B
# Feed margin ("ESC i d") in dots for continuous tape: 3 mm before and after.
FEED_MARGIN_DOTS = 35

#: Same 720-pin head and raster protocol, 300 dpi. The QL-600 and QL-800 are USB
#: only and need a bridge that serves the printer on TCP 9100.
MODELS: tuple[str, ...] = ("QL-600", "QL-800", "QL-810W", "QL-820NWB")
#: The QL-800 takes no TIFF (PackBits) compression (brother_ql models table).
MODELS_WITHOUT_COMPRESSION = frozenset({"QL-800"})


@dataclass(frozen=True)
class TapeSpec:
    tape_mm: int
    printable_dots: int
    left_margin_pins: int
    media_type: int = MEDIA_TYPE_CONTINUOUS
    media_length_mm: int = 0
    printable_length_dots: int | None = None
    feed_margin_dots: int = FEED_MARGIN_DOTS

    @property
    def die_cut(self) -> bool:
        return self.printable_length_dots is not None

    @property
    def printable_length_mm(self) -> float | None:
        if self.printable_length_dots is None:
            return None
        return self.printable_length_dots / DOTS_PER_MM

    @property
    def media_width_byte(self) -> int:
        """Media width byte of ``ESC i z``: the tape width in mm."""
        return self.tape_mm

    @property
    def printable_width_mm(self) -> float:
        return self.printable_dots / DOTS_PER_MM


TAPES: dict[str, TapeSpec] = {
    "12": TapeSpec(12, 106, 29),
    "29": TapeSpec(29, 306, 6),
    "38": TapeSpec(38, 413, 12),
    "50": TapeSpec(50, 554, 12),
    "54": TapeSpec(54, 590, 0),
    "62": TapeSpec(62, 696, 12),
    # DK-11201: 306 x 991 printable dots.
    "29x90": TapeSpec(29, 306, 6, MEDIA_TYPE_DIE_CUT, 90, 991, 0),
    # DK-11209: 696 x 271 printable dots, left margin 12 pins (Raster Command Reference
    # label table; brother_ql label "62x29").
    "62x29": TapeSpec(62, 696, 12, MEDIA_TYPE_DIE_CUT, 29, 271, 0),
}

#: The longest strip one request may feed (upstream: 4 m of tape at a time).
MAX_JOB_LENGTH_MM = 4000.0
#: The most labels one request may print (upstream: 100).
MAX_JOB_LABELS = 100


def tape_spec(tape: str) -> TapeSpec:
    try:
        return TAPES[tape]
    except KeyError:
        raise ValueError(f"Unknown tape: {tape!r}") from None


def catalogue() -> list[dict[str, object]]:
    """The media a person may pick, with what each prints, for the settings form."""
    return [
        {
            "id": key,
            "die_cut": spec.die_cut,
            "tape_mm": spec.tape_mm,
            "length_mm": spec.media_length_mm or None,
            "printable_width_mm": round(spec.printable_width_mm, 1),
            "printable_length_mm": round(spec.printable_length_mm, 1) if spec.printable_length_mm else None,
        }
        for key, spec in TAPES.items()
    ]


__all__ = [
    "BYTES_PER_LINE",
    "DOTS_PER_MM",
    "DPI",
    "FIT_TOLERANCE_DOTS",
    "HEAD_PINS",
    "MAX_JOB_LABELS",
    "MAX_JOB_LENGTH_MM",
    "MODELS",
    "MODELS_WITHOUT_COMPRESSION",
    "TAPES",
    "TapeSpec",
    "catalogue",
    "tape_spec",
]
