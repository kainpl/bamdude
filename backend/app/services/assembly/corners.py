"""Keep the parts of a layout from standing around an area of the plate that stays free.

Bambu Studio does not slice a plate where the convex hull of a copy meets such an area
(``layered_print_cleareance_valid`` in its Print.cpp): an L may not stand around the blocked corner of a P1S,
though it touches nothing there. platenest compares outlines only, so the packing child looks after that here.

Pure module; imported by the packing child, so it must not import the application.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace

import cv2
import numpy as np
import shapely
from platenest import PackResult, Part, Placement, Rejected, Zone
from shapely import affinity

Polygon = Sequence[tuple[float, float]]

BLOCKED = "blocked_corner"  # the reason of a part that has no place but around such an area

_WALL_LENGTH = 40.0
_WALL_WIDTH = 0.1
_TOUCH = 1e-6  # mm²; less is the noise of turning a hull


def _hull(part: Part) -> shapely.Polygon:
    xy = np.asarray(part.vertices, dtype=np.float64)[:, :2]
    # single precision chooses the corners of a large mesh fast; they are then taken as given
    chosen = cv2.convexHull((xy - xy.min(axis=0)).astype(np.float32), returnPoints=False)[:, 0]
    return shapely.convex_hull(shapely.multipoints(xy[chosen]))


class Corners:
    """The parts of one job and the areas (``areas``) their hulls keep out of."""

    def __init__(self, parts: Sequence[Part], areas: Sequence[Polygon]):
        self._parts = parts
        self._areas = [area for area in areas if shapely.Polygon(area).area > 0]
        self._blocked = shapely.union_all([shapely.make_valid(shapely.Polygon(area)) for area in self._areas])
        self._hulls = [_hull(part) for part in parts]

    def around(self, placement: Placement) -> bool:
        hull = affinity.rotate(self._hulls[placement.part], placement.angle, origin=(0, 0))
        return affinity.translate(hull, placement.x, placement.y).intersection(self._blocked).area > _TOUCH

    def any_around(self, result: PackResult) -> bool:
        return any(map(self.around, result.placements))

    def clear(
        self,
        result: PackResult,
        zone: Zone,
        fill_limit: int,
        pack: Callable[[list[Part]], PackResult],
        lay_again: Callable[[Zone], PackResult | None],
    ) -> PackResult:
        """``result`` with no copy around an area; every counted copy keeps a place.

        ``pack`` lays the parts it is given on plates of their own. ``lay_again`` lays the whole job on another
        zone, or returns None when there is no time for it. A part that fits only around an area is ``rejected``.
        """
        if result.rejected or not self.any_around(result):
            return result
        found, stuck = self._without(result, pack)
        if stuck:
            return replace(result, rejected=tuple(Rejected(part, BLOCKED) for part in stuck))
        candidates = [found]
        # The search does not know the rule. Walls out of the areas make it look for other places.
        second = lay_again(self._walled(zone))
        if second is not None and not second.rejected:
            candidates.append(self._without(second, pack)[0])

        plates: list[list[Placement]] = min((c[None] for c in candidates), key=len)
        fill_counts = {}
        for part in sorted(key for key in found if key is not None):
            most = max((c[part][0] for c in candidates), key=len)
            plates = [*plates, most]
            fill_counts[part] = len(most)
        return PackResult(
            plate_count=len(plates),
            placements=tuple(replace(copy, plate=number) for number, plate in enumerate(plates) for copy in plate),
            fill_counts=fill_counts,
            fill_limited=frozenset(part for part, copies in fill_counts.items() if copies >= fill_limit),
        )

    def _without(self, result: PackResult, pack) -> tuple[dict[int | None, list[list[Placement]]], list[int]]:
        """The plates without the copies around an area, by fill part and under None for the counted ones.

        A copy that lost its place gets another one as if it had no hollow; a fill part only when it lost them all.
        Second, the parts that have no such place.
        """
        plates: dict[int | None, list[list[Placement]]] = defaultdict(list)
        lost: Counter[int] = Counter()

        def add(placements: Sequence[Placement]) -> None:
            by_plate = defaultdict(list)
            for copy in placements:
                by_plate[copy.plate].append(copy)
            for _, copies in sorted(by_plate.items()):
                part = copies[0].part
                plates[part if self._parts[part].fill else None].append(copies)

        around = [self.around(copy) for copy in result.placements]
        lost.update(copy.part for copy, bad in zip(result.placements, around, strict=True) if bad)
        add([copy for copy, bad in zip(result.placements, around, strict=True) if not bad])
        again = [part for part in sorted(lost) if not (self._parts[part].fill and part in plates)]
        if again:
            more = pack([self._solid(part, lost[part]) for part in again])
            if more.rejected:
                return plates, [again[r.part] for r in more.rejected]
            add([replace(copy, part=again[copy.part]) for copy in more.placements])
        return plates, []

    def _solid(self, part: int, copies: int) -> Part:
        outer = np.asarray(self._hulls[part].exterior.coords)[:-1]
        fan = [(0, i, i + 1) for i in range(1, len(outer) - 1)]
        vertices = np.column_stack([outer, np.zeros(len(outer))])
        return replace(self._parts[part], vertices=vertices, triangles=np.asarray(fan), quantity=copies)

    def _walled(self, zone: Zone) -> Zone:
        """The zone with a thin wall out of every corner of the areas. A part has to cross it to stand around one."""
        walls = []
        for area in self._areas:
            middle_x, middle_y = np.mean(area, axis=0)
            for x, y in area:
                if not (0 < x < zone.width and 0 < y < zone.depth):
                    continue
                length = math.hypot(x - middle_x, y - middle_y)
                dx, dy = (x - middle_x) / length, (y - middle_y) / length
                side_x, side_y = -dy * _WALL_WIDTH / 2, dx * _WALL_WIDTH / 2
                end_x, end_y = x + dx * _WALL_LENGTH, y + dy * _WALL_LENGTH
                walls.append(
                    (
                        (x - side_x, y - side_y),
                        (end_x - side_x, end_y - side_y),
                        (end_x + side_x, end_y + side_y),
                        (x + side_x, y + side_y),
                    )
                )
        return replace(zone, excluded=[*zone.excluded, *walls])
