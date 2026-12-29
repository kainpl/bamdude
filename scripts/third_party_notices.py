#!/usr/bin/env python3
"""Write THIRD_PARTY_NOTICES.txt for one BamDude distribution.

The file names the third-party software the Windows installer or the Docker image carries, with each licence's
text and, for GPL and LGPL parts, where their source code is. It is assembled from:

- every installed Python package (``*.dist-info`` under ``--site-packages``), with ALL of its licence files;
- the web interface's licences, which Vite writes beside the bundle (``build.license`` in vite.config.ts);
- ``licensing/components.json``: what no package database describes (Python, Node.js, FFmpeg, NSSM, fonts, ...);
- in the Docker image, the installed Debian packages (``--dpkg``), whose licences stay in /usr/share/doc.

A Python package with no licence text of its own and none under ``package_texts`` stops the build: the file
would otherwise ship a package whose licence it cannot show.

Standard library only: build.py runs it with the embedded Python of the installer, the Dockerfile with the
image's own interpreter. Output is deterministic for the same inputs.
"""

from __future__ import annotations

import argparse
import email.parser
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("windows", "docker")
LICENCE_FILE = re.compile(r"^(licen[cs]e|copying|notice|authors|copyright)", re.IGNORECASE)
# A ``License:`` field this long and over several lines is the licence text itself (aioftp, a few others).
LICENCE_FIELD_AS_TEXT = 300
RULE = "=" * 78


class NoticesError(Exception):
    """The notices cannot be written as they must be; the message names what is missing."""


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip("\n")


def read_version(config_py: Path) -> str:
    for line in config_py.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("APP_VERSION"):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise NoticesError(f"no APP_VERSION in {config_py}")


# ---------------------------------------------------------------- Python packages


def _licence_label(meta) -> str:
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return expression
    field = (meta.get("License") or "").strip()
    if field and "\n" not in field and len(field) < 120:
        return field
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return "; ".join(classifiers)
    return "see the text below"


def _package_licence_files(dist: Path, meta) -> list[Path]:
    found: set[Path] = set()
    licences = dist / "licenses"
    if licences.is_dir():
        found.update(p for p in licences.rglob("*") if p.is_file())
    found.update(p for p in dist.iterdir() if p.is_file() and LICENCE_FILE.match(p.name))
    for name in meta.get_all("License-File") or []:
        for candidate in (licences / name, dist / name):
            if candidate.is_file():
                found.add(candidate)
    return sorted(found, key=lambda p: p.relative_to(dist).as_posix().lower())


def python_packages(site_packages: list[Path], licensing: Path, package_texts: dict) -> list[dict]:
    packages: dict[str, dict] = {}
    missing: list[str] = []
    for root in site_packages:
        if not root.is_dir():
            raise NoticesError(f"no site-packages at {root}")
        for dist in sorted(root.glob("*.dist-info")):
            metadata = dist / "METADATA"
            if not metadata.is_file():
                continue
            meta = email.parser.HeaderParser().parsestr(metadata.read_text(encoding="utf-8", errors="replace"))
            name, version = meta.get("Name", dist.name), meta.get("Version", "?")
            key = _normalise(name)
            texts = [(f.relative_to(dist).as_posix(), _read(f)) for f in _package_licence_files(dist, meta)]
            field = (meta.get("License") or "").strip()
            if not texts and len(field) >= LICENCE_FIELD_AS_TEXT and "\n" in field:
                texts.append(("METADATA License field", field))
            for extra in package_texts.get(key, []):
                texts.append((Path(extra).name, _read(licensing / extra)))
            if not texts:
                missing.append(f"{name} {version}")
                continue
            packages[key] = {"name": name, "version": version, "license": _licence_label(meta), "texts": texts}
    if missing:
        raise NoticesError(
            "Python packages without any licence text (add one under package_texts in licensing/components.json): "
            + ", ".join(sorted(missing))
        )
    return [packages[k] for k in sorted(packages)]


# ---------------------------------------------------------------- explicit components


def _node_platform() -> str:
    if sys.platform == "win32":
        return "win-x64"
    machine = platform.machine().lower()
    return {"x86_64": "linux-x64", "amd64": "linux-x64", "aarch64": "linux-arm64", "arm64": "linux-arm64"}.get(
        machine, f"linux-{machine}"
    )


def _ffmpeg_version(payload_root: Path) -> str:
    """The version the staged ffmpeg.exe reports: the installer takes BtbN's newest build, so only it knows."""
    binary = payload_root / "bin" / "ffmpeg.exe"
    if not binary.is_file():
        raise NoticesError(f"FFmpeg: no {binary}")
    banner = subprocess.run([str(binary), "-version"], check=True, capture_output=True, text=True).stdout
    match = re.match(r"ffmpeg version (\S+)", banner)
    if not match:
        raise NoticesError(f"FFmpeg: no version in the output of {binary} -version")
    return match.group(1)


def _component_version(component: dict, node_manifest: Path, payload_root: Path) -> str:
    source = component.get("version_from")
    if source is None:
        return component["version"]
    if source == "python":
        return platform.python_version()
    if source == "ffmpeg":
        return _ffmpeg_version(payload_root)
    if source == "node":
        manifest = json.loads(node_manifest.read_text(encoding="utf-8"))
        url = manifest["platforms"][_node_platform()]["url"]
        match = re.search(r"/dist/(v[0-9.]+)/", url)
        if not match:
            raise NoticesError(f"no Node.js version in {url}")
        return match.group(1)
    if source == "slicer_wrapper":
        manifest = json.loads((node_manifest.parent / "slicer_wrapper" / "manifest.json").read_text(encoding="utf-8"))
        return f"{manifest['sidecar_version']} (commit {manifest['commit']})"
    raise NoticesError(f"{component['name']}: unknown version_from {source!r}")


def _per_platform(value, target: str):
    return value.get(target) if isinstance(value, dict) else value


def components(spec: dict, target: str, payload_root: Path, licensing: Path, node_manifest: Path) -> list[dict]:
    out = []
    for component in spec["components"]:
        if target not in component["platforms"]:
            continue
        texts = [(Path(t).name, _read(licensing / t)) for t in component.get("texts", [])]
        for pattern in _per_platform(component.get("payload_texts", []), target) or []:
            matches = sorted(p for p in payload_root.glob(pattern) if p.is_file())
            if not matches:
                raise NoticesError(f"{component['name']}: no {pattern} under {payload_root}")
            texts.extend((m.relative_to(payload_root).as_posix(), _read(m)) for m in matches)
        out.append(
            {
                "name": component["name"],
                "version": _component_version(component, node_manifest, payload_root),
                "license": component["license"],
                "where": _per_platform(component.get("where", ""), target) or "",
                "source": component.get("source", ""),
                "note": component.get("note", ""),
                "texts": texts,
            }
        )
    return out


# ---------------------------------------------------------------- Debian packages


def debian_packages(not_from_debian: list[str]) -> list[dict]:
    fmt = "${binary:Package}\\t${Version}\\t${source:Package}\\t${source:Version}\\n"
    listing = subprocess.run(["dpkg-query", "-W", f"-f={fmt}"], check=True, capture_output=True, text=True).stdout
    rows = []
    for line in sorted(listing.splitlines()):
        binary, version, source, source_version = line.split("\t")
        rows.append(
            {
                "package": binary,
                "version": version,
                "source": source,
                "source_version": source_version,
                "debian": binary.split(":")[0] not in not_from_debian,
            }
        )
    return rows


# ---------------------------------------------------------------- rendering


def _texts(lines: list[str], texts: list[tuple[str, str]]) -> None:
    for label, text in texts:
        lines += ["", f"--- {label} ---", "", text]


def render(
    *,
    version: str,
    target: str,
    offer: str,
    explicit: list[dict],
    packages: list[dict],
    frontend: str,
    debian: list[dict] | None,
) -> str:
    title = {"windows": "Windows installer", "docker": "Docker image"}[target]
    lines = [
        f"BamDude {version} - third-party notices ({title})",
        RULE,
        "",
        "BamDude is free software under the GNU Affero General Public License, version 3",
        "(the LICENSE file beside this one). Its source code:",
        f"https://github.com/kainpl/bamdude/tree/v{version}",
        "",
        "This file lists the third-party software this distribution carries, with the",
        "text of each licence.",
        "",
        offer,
        "",
        RULE,
        "1. Components",
        RULE,
    ]
    for c in explicit:
        lines += ["", f"== {c['name']} ==", f"Version: {c['version']}", f"Licence: {c['license']}"]
        if c["where"]:
            lines.append(f"Where: {c['where']}")
        if c["source"]:
            lines.append(f"Source: {c['source']}")
        if c["note"]:
            lines.append(c["note"])
        _texts(lines, c["texts"])
    lines += ["", RULE, f"2. Python packages ({len(packages)})", RULE]
    for p in packages:
        lines += ["", f"== {p['name']} {p['version']} ==", f"Licence: {p['license']}"]
        _texts(lines, p["texts"])
    lines += ["", RULE, "3. Web interface (JavaScript packages in the frontend bundle)", RULE, "", frontend]
    if debian is not None:
        lines += [
            "",
            RULE,
            f"4. Debian packages ({len(debian)})",
            RULE,
            "",
            "The image is built on Debian. The licence and copyright notice of every",
            "package below is in /usr/share/doc/<package>/copyright inside the image, and",
            "the full licence texts they refer to are in /usr/share/common-licenses.",
            "The complete source of each Debian package is its source package of the",
            "version shown, at https://sources.debian.org/src/<source>/<version>/ and",
            "https://snapshot.debian.org/package/<source>/<version>/ - and see the source",
            "code offer at the top of this file.",
            "",
            "package | version | source package | source version",
        ]
        for row in debian:
            mark = "" if row["debian"] else "  (not from Debian: see Components)"
            lines.append(f"{row['package']} | {row['version']} | {row['source']} | {row['source_version']}{mark}")
    return "\n".join(lines) + "\n"


def build(args: argparse.Namespace) -> str:
    licensing = Path(args.licensing)
    spec = json.loads((licensing / "components.json").read_text(encoding="utf-8"))
    package_texts = {_normalise(k): v for k, v in spec.get("package_texts", {}).items() if not k.startswith("_")}
    frontend_file = Path(args.frontend_licences)
    if not frontend_file.is_file():
        raise NoticesError(f"no frontend licence file at {frontend_file} (vite.config.ts build.license)")
    version = args.bamdude_version or read_version(Path(args.config_py))
    return render(
        version=version,
        target=args.platform,
        offer=_read(licensing / "texts" / "source-offer.txt"),
        explicit=components(spec, args.platform, Path(args.payload_root), licensing, Path(args.node_manifest)),
        packages=python_packages([Path(p) for p in args.site_packages], licensing, package_texts),
        frontend=_read(frontend_file),
        debian=debian_packages(spec.get("debian_not_from_debian", [])) if args.dpkg else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--payload-root", required=True, help="the Windows staging tree, or / in the image")
    parser.add_argument("--site-packages", action="append", required=True)
    parser.add_argument("--frontend-licences", required=True, help="the licence file Vite wrote beside the bundle")
    parser.add_argument("--licensing", default=str(REPO_ROOT / "licensing"))
    parser.add_argument("--node-manifest", default=str(REPO_ROOT / "backend" / "app" / "data" / "render_runtime.json"))
    parser.add_argument("--config-py", default=str(REPO_ROOT / "backend" / "app" / "core" / "config.py"))
    parser.add_argument("--bamdude-version", help="instead of APP_VERSION from --config-py")
    parser.add_argument("--dpkg", action="store_true", help="list the installed Debian packages (Docker image)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        text = build(args)
    except NoticesError as exc:
        print(f"third_party_notices: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(text.encode("utf-8"))
    print(f"third_party_notices: wrote {out} ({len(text.encode('utf-8')) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
