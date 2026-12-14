"""Mirror Bambu Studio's filament device parameters into ``backend/app/data/filament_dev_params.json``.

Bambu Studio takes a spool's drying temperatures, its softening and its
vitrification temperature from the **filament preset** the tray names
(``DevUtilBackend::GetFilamentDryingPreset``, ``check_chamber_soft_temp``). The
backend has no Studio presets, so the values are mirrored here, as the printer
configs are (``data/printers/``): protocol data, never Studio code.

For every system filament id the values come from the preset that carries the
id (the ``@base`` one where there is one), resolved through ``inherits``:

* ``filament_type``, ``temperature_vitrification``;
* ``filament_dev_ams_drying_temperature`` / ``_time`` — ``[N3F idle, N3S idle,
  N3F print, N3S print, ZMULTI_A idle, ZMULTI_A print, ZMULTI_B idle, ZMULTI_B
  print]`` (``DevUtilBackend.cpp:66-78``);
* ``filament_dev_drying_softening_temperature`` /
  ``filament_dev_ams_drying_heat_distortion_temperature`` — ``[N3F, N3S,
  ZMULTI_A, ZMULTI_B]``;
* ``filament_dev_ams_drying_ams_limitations`` — the AMS types it dries completely in.

Plus ``high_temp_filament`` / ``low_temp_filament`` from ``resources/info/filament_info.json``.

Usage::

    python scripts/sync_bs_filament_dev_params.py [--bs D:/Development/bamdude/references/BambuStudio] [--ref v02.09.02.62]

``--ref`` reads a git ref of the Studio checkout (default: the working tree).
The output is deterministic: sorted keys, two-space indent, LF.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "app" / "data" / "filament_dev_params.json"
FILAMENT_DIR = "resources/profiles/BBL/filament"
INFO_FILE = "resources/info/filament_info.json"
FIELDS = (
    "filament_type",
    "temperature_vitrification",
    "filament_dev_ams_drying_temperature",
    "filament_dev_ams_drying_time",
    "filament_dev_drying_softening_temperature",
    "filament_dev_ams_drying_heat_distortion_temperature",
    "filament_dev_ams_drying_ams_limitations",
)


class Source:
    """The Studio files, from the working tree or a git ref."""

    def __init__(self, bs: Path, ref: str | None) -> None:
        self.bs, self.ref = bs, ref

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.bs), *args], check=True, capture_output=True, text=True, encoding="utf-8"
        ).stdout

    def commit(self) -> str:
        return self._git("rev-parse", self.ref or "HEAD").strip()

    def filament_files(self) -> dict[str, str]:
        """``{preset name: json text}`` of every filament preset, the vendor folders' (Polymaker, SUNLU ...) too.

        Studio loads the presets of the whole ``BBL/filament`` tree as system
        presets, so a Polymaker or SUNLU filament id has its drying values as a
        Bambu one has. A preset is named by its file name, without the folder.
        """
        out: dict[str, str] = {}
        if self.ref is None:
            for path in sorted((self.bs / FILAMENT_DIR).rglob("*.json")):
                _add(out, path.stem, path.read_text(encoding="utf-8"))
            return out
        listing = self._git("ls-tree", "-r", "--name-only", f"{self.ref}:{FILAMENT_DIR}").splitlines()
        names = sorted(n for n in listing if n.endswith(".json"))
        # One ``cat-file --batch`` for every blob — a ``git show`` per preset takes minutes.
        request = "".join(f"{self.ref}:{FILAMENT_DIR}/{name}\n" for name in names).encode("utf-8")
        raw = subprocess.run(
            ["git", "-C", str(self.bs), "cat-file", "--batch"], input=request, check=True, capture_output=True
        ).stdout
        pos = 0
        for name in names:
            header_end = raw.index(b"\n", pos)
            size = int(raw[pos:header_end].split()[2])
            body = raw[header_end + 1 : header_end + 1 + size]
            pos = header_end + 1 + size + 1
            _add(out, name.rsplit("/", 1)[-1][: -len(".json")], body.decode("utf-8"))
        return out

    def read(self, rel: str) -> str:
        if self.ref is None:
            return (self.bs / rel).read_text(encoding="utf-8")
        return self._git("show", f"{self.ref}:{rel}")


def _add(out: dict[str, str], name: str, text: str) -> None:
    """One preset by its name; two files of one name would make ``inherits`` ambiguous."""
    if name in out:
        raise SystemExit(f"two filament presets are named {name!r}")
    out[name] = text


def _numbers(values: object) -> list:
    out: list = []
    for value in values if isinstance(values, list) else [values]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            out.append(value)
            continue
        out.append(int(number) if number.is_integer() else number)
    return out


def build(source: Source) -> dict:
    presets = {name: json.loads(text) for name, text in source.filament_files().items()}

    def resolve(name: str, depth: int = 0) -> dict:
        preset = presets.get(name)
        if preset is None or depth > 32:
            return {}
        parent = preset.get("inherits")
        base = resolve(parent, depth + 1) if isinstance(parent, str) and parent else {}
        return {**base, **preset}

    by_id: dict[str, tuple[tuple[int, int], str]] = {}
    for name, preset in presets.items():
        filament_id = preset.get("filament_id")
        if not isinstance(filament_id, str) or not filament_id:
            continue
        # The preset that names the id first: the ``@base`` one, else the shortest name.
        rank = (0 if name.endswith("@base") else 1, len(name))
        if filament_id not in by_id or rank < by_id[filament_id][0]:
            by_id[filament_id] = (rank, name)

    filaments: dict[str, dict] = {}
    for filament_id, (_, name) in sorted(by_id.items()):
        resolved = resolve(name)
        entry = {field: _numbers(resolved[field]) for field in FIELDS if field in resolved}
        if "filament_type" in entry:
            entry["filament_type"] = str(entry["filament_type"][0])
        if "temperature_vitrification" in entry:
            entry["temperature_vitrification"] = entry["temperature_vitrification"][0]
        if "filament_dev_ams_drying_ams_limitations" in entry:
            entry["filament_dev_ams_drying_ams_limitations"] = [
                str(v) for v in entry["filament_dev_ams_drying_ams_limitations"]
            ]
        entry["preset"] = name
        filaments[filament_id] = entry

    info = json.loads(source.read(INFO_FILE))
    return {
        "source": {"repository": "BambuStudio", "ref": source.ref or "working tree", "commit": source.commit()},
        "high_temp_filament": list(info.get("high_temp_filament", [])),
        "low_temp_filament": list(info.get("low_temp_filament", [])),
        "filaments": filaments,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bs", type=Path, default=ROOT.parent / "references" / "BambuStudio")
    parser.add_argument("--ref", default=None, help="git ref of the Studio checkout (default: its working tree)")
    parser.add_argument("--check", action="store_true", help="fail when the file differs instead of writing it")
    args = parser.parse_args(argv)
    data = build(Source(args.bs, args.ref))
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.check:
        # A Windows checkout may hold the file with CRLF; the content is what is compared.
        current = OUT.read_bytes().decode("utf-8").replace("\r\n", "\n") if OUT.exists() else ""
        if current != text:
            print(f"{OUT} differs from Bambu Studio {data['source']['ref']}", file=sys.stderr)
            return 1
        return 0
    OUT.write_bytes(text.encode("utf-8"))
    print(
        f"wrote {OUT} ({len(data['filaments'])} filaments) from {data['source']['ref']} {data['source']['commit'][:9]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
