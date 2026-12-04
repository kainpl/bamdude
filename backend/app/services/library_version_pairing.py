"""Pair a new version's plates and parts with the previous version's (spec library-file-new-version r3, §2).

Pure functions over object names and counts — ``name_key`` (the canonical name, lower-cased) and how many
instances of it a plate holds. Shape, outline and geometry are not compared: what changed inside a part is the
operator's call (owner, r3).

Plates pair in three steps:
1. the operator's word (``forced``) first — a pair, or ``None`` for "no pair";
2. one plate on each side always pairs;
3. equal object sets pair when the match is unique both ways; then the best similarity
   ``Σ min(count) / max(Σ old, Σ new)`` pairs when it is at least :data:`PAIR_THRESHOLD` and unique both ways.
   Equal best candidates are *ambiguous* — a question for the operator, never a guess.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from backend.app.services.product_composition import plate_key_counts
from backend.app.services.product_sync import wanted_plate_indices

#: The least similarity at which two plates are taken for one another without the operator's word.
PAIR_THRESHOLD = 0.5


def plate_sets(meta: dict | None) -> dict[int, Counter[str]]:
    """``plate index → name_key → instances`` for the plates a product would hold (``0`` = a single-plate file)."""
    return {index: plate_key_counts(meta, index)[0] for index in sorted(wanted_plate_indices(meta))}


@dataclass
class PlatePairing:
    pairs: dict[int, int] = field(default_factory=dict)  # old → new
    ambiguous: dict[int, list[int]] = field(default_factory=dict)  # old → equally good new plates
    vanished: list[int] = field(default_factory=list)  # old plates with no pair and no candidate
    added: list[int] = field(default_factory=list)  # new plates nobody pairs with or might


def similarity(old: Counter[str], new: Counter[str]) -> float:
    total = max(sum(old.values()), sum(new.values()))
    if total == 0:
        return 1.0
    return sum(min(n, new.get(key, 0)) for key, n in old.items()) / total


def pair_plates(
    old: dict[int, Counter[str]],
    new: dict[int, Counter[str]],
    forced: dict[int, int | None] | None = None,
) -> PlatePairing:
    forced = dict(forced or {})
    chosen = [n for n in forced.values() if n is not None]
    if len(chosen) != len(set(chosen)) or any(n not in new for n in chosen) or any(o not in old for o in forced):
        raise ValueError("a forced pair names a plate twice or a plate that does not exist")
    result = PlatePairing(pairs={o: n for o, n in forced.items() if n is not None})
    old_left = [o for o in sorted(old) if o not in forced]
    new_left = [n for n in sorted(new) if n not in result.pairs.values()]

    if not forced and len(old) == 1 and len(new) == 1:
        result.pairs = {old_left[0]: new_left[0]}
        return result

    # Equal object sets, unique both ways.
    for o in list(old_left):
        matches = [n for n in new_left if new[n] == old[o]]
        if len(matches) == 1 and sum(1 for other in old_left if old[other] == new[matches[0]]) == 1:
            result.pairs[o] = matches[0]
            old_left.remove(o)
            new_left.remove(matches[0])

    # The best similarity, unique both ways; repeated until nothing more pairs.
    changed = True
    while changed:
        changed = False
        for o in list(old_left):
            best, candidates = _best(old[o], {n: new[n] for n in new_left})
            if best < PAIR_THRESHOLD or len(candidates) != 1:
                continue
            n = candidates[0]
            back_best, back = _best(new[n], {other: old[other] for other in old_left}, reverse=True)
            if back == [o] and back_best >= PAIR_THRESHOLD:
                result.pairs[o] = n
                old_left.remove(o)
                new_left.remove(n)
                changed = True

    for o in old_left:
        best, candidates = _best(old[o], {n: new[n] for n in new_left})
        if best >= PAIR_THRESHOLD and candidates:
            result.ambiguous[o] = candidates
    considered = {n for candidates in result.ambiguous.values() for n in candidates}
    result.vanished = sorted(o for o in old if o not in result.pairs and o not in result.ambiguous)
    result.added = sorted(n for n in new if n not in result.pairs.values() and n not in considered)
    return result


def _best(plate: Counter[str], others: dict[int, Counter[str]], *, reverse: bool = False) -> tuple[float, list[int]]:
    scores = {i: (similarity(other, plate) if reverse else similarity(plate, other)) for i, other in others.items()}
    if not scores:
        return 0.0, []
    best = max(scores.values())
    return best, sorted(i for i, score in scores.items() if score == best)


@dataclass
class PartDiff:
    same: dict[str, int] = field(default_factory=dict)
    count_changed: dict[str, tuple[int, int]] = field(default_factory=dict)
    added: dict[str, int] = field(default_factory=dict)
    vanished: dict[str, int] = field(default_factory=dict)
    #: ``(vanished name_key, added name_key)`` with the same count, unique both ways — "the same part?"
    renames: list[tuple[str, str]] = field(default_factory=list)


def part_diff(old: Counter[str], new: Counter[str]) -> PartDiff:
    diff = PartDiff()
    for key in sorted(set(old) | set(new)):
        before, after = old.get(key, 0), new.get(key, 0)
        if before and after:
            if before == after:
                diff.same[key] = after
            else:
                diff.count_changed[key] = (before, after)
        elif before:
            diff.vanished[key] = before
        else:
            diff.added[key] = after
    for gone, count in diff.vanished.items():
        candidates = [key for key, n in diff.added.items() if n == count]
        if len(candidates) == 1 and sum(1 for n in diff.vanished.values() if n == count) == 1:
            diff.renames.append((gone, candidates[0]))
    return diff
