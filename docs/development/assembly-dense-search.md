# Optional dense assembly search

`layout.long_search` defaults to false. Fresh UI forms and API requests omitting
the step both use 90 degrees. Finer steps and `-1` (arbitrary Z angles during
long search) remain explicit choices; stored project values are preserved.
With `layout.straighten` (true in a request that omits it, never with the steps 0 and 180) every part is
also tried turned into its smallest rectangle (`Options.compact`), so the angle it was drawn at does not
decide how many fit. A record without the flag was laid out without it and reads as false.
Old version-1 assembly records without the new flag remain readable.

The existing assembly child owns the search, under the existing process,
memory, cancellation, publication and 15-minute hard timeout guards. Its
five-minute soft search budget is shared across printer rows. PlateNest's
optional optimizer keeps the bitmap incumbent, tries reordered bitmap angles,
then bounded attempts of the Sparrow solver. Original projected triangles are checked
with Shapely for quantities, bed/exclusion boundaries, overlap and spacing.
Only translation and proper in-plane rotation are generated. Explicit existing
input orientation choices are applied before packing, as before.

`POST /api/v1/slice-jobs/{id}/finish-search` uses the existing job visibility and
`library:upload` guards. It requests the best validated candidate at the next
cooperative boundary; it does not cancel or bypass source/publication checks.
The native attempt is bounded at approximately 15 seconds plus setup/cleanup.
Cancellation still discards the job; finish publishes normally.

## Ready-made alternatives

- **PlateNest bitmap + Sparrow (selected):** wheels for every system we ship;
  complementary fast incumbent and irregular search.
  The adapter validates every replacement and retains incumbents for holes or
  excluded regions Sparrow's strip model cannot represent.
- **SVGnest genetic search / libnest2d:** tested SVGnest-style genetic/NFP
  exploration improved synthetic cases but did not beat Sparrow on the real
  fixture, and preparation cost was high. libnest2d's advertised hole/concavity
  limitations do not fit the existing hole-aware baseline.
- **ironnest:** current Python requirements did not match the application's
  Python 3.12 runtime. No parallel packing framework was introduced.

BamDude installs the optimizer from the official `platenest[optimize]` release that
`requirements.txt` pins. Since 0.3.0 it carries Sparrow as a WebAssembly module of its
own and runs it through a pinned `wasmtime`; before, `spyrrow` was used. A crash of the
module keeps the layout found so far. This heuristic does not prove an
optimum, guarantee a speedup, or promise identical layouts across CPU platforms.

## Checks and measured scope

Library tests cover quantities, mixed fills, multi-plate demand, holes, excluded
zones, spacing, free/restricted rotations, finish and cancel. Backend tests cover
old records, child output, the real worker finish signal and endpoint ownership.
UI tests cover the visible opt-in and finish-versus-cancel behavior.

In the local oriented Prop holder fixture on a 180 mm bed, default packing gave
5 copies, finer angles 7 and the optional portfolio 8. Some synthetic concave
fixtures improved; rectangles and hole nesting did not. These are fixture
observations, not a general density guarantee. No production orders are changed
by these tests.

This repository note is the maintainer handoff because the private maintainer
knowledge vault is unavailable in the contributor environment.
