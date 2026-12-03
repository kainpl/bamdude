# Licences of what BamDude ships

The Windows installer and the Docker image carry BamDude's `LICENSE` and a
`THIRD_PARTY_NOTICES.txt` written at build time by
`scripts/third_party_notices.py` (standard library only):

- `installers/windows/build.py` runs it with the embedded Python, over its own
  site-packages, after everything else is staged; `bamdude.iss` installs both
  files at the install root (`LICENSE` as `LICENSE.txt`).
- The Dockerfile runs it as one of its last steps, with the generator and this
  folder mounted (no layer); both files end up in `/app`.
- Settings › General › Updates › Licences shows them (`GET /api/v1/about/licenses/{kind}`).

What goes into the file:

| Part | From |
|---|---|
| Python packages | every `*.dist-info` of the installed tree, with **all** of its licence files. A package without one stops the build; give it a text under `package_texts` in `components.json` (today `certifi`, whose `LICENSE` only points at MPL-2.0, and `zigpy-ziggurat`). |
| The web interface | `static/third-party-licenses.md`, which Vite writes beside the bundle (`build.license` in `frontend/vite.config.ts`). |
| Everything else | `components.json`: Python, Node.js, FFmpeg, NSSM, the Microsoft runtime, Inno Setup, Tailscale, fonts, Bambu Studio / OrcaSlicer resources, the HMS texts from Bambu's service, the STEP component (its own notices), the AI client packages. Texts are in `texts/` or are read from the payload (`payload_texts`). |
| Debian packages (Docker) | `dpkg-query` in the image: package, version, source package and version; the licence of each stays in `/usr/share/doc/<package>/copyright`. |

`texts/source-offer.txt` is the written offer for the GPL and LGPL parts
distributed as binaries; each such part names where its source is.

## Updating the Windows ffmpeg

The installer takes one named BtbN build (`win64-gpl` of an FFmpeg release)
from BamDude's own release `ffmpeg-win64-n<version>`, because BtbN deletes its
dated builds:

1. Pick the `ffmpeg-n<version>-win64-gpl-<branch>.zip` of a dated BtbN
   `autobuild-*` release; note the release's commit
   (`gh api repos/BtbN/FFmpeg-Builds/git/ref/tags/<autobuild-tag>`).
2. Create the release `ffmpeg-win64-n<version>` in kainpl/bamdude (not a
   pre-release, `--latest=false`) and upload that zip unchanged.
3. Change `FFMPEG_VERSION`, `FFMPEG_ARCHIVE` and `FFMPEG_SHA256` in
   `installers/windows/build.py`, and the FFmpeg entry of `components.json`
   (version, BtbN tag and commit). `test_windows_ffmpeg_pin.py` holds the two
   together.
