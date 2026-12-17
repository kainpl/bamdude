# Filament mixing data (from Bambu Studio)

Data only; the code that reads it is BamDude's own (`backend/app/services/mix_colour.py`).

- **Source:** Bambu Studio @ tag **`v02.09.02.62`** (commit `546c1e5cf` for both
  source files), checked 2026-12-17.
- **Local BS checkout** (not in this repo): `D:/Development/bamdude/references/BambuStudio/`.

## `standard_color_recipes.json`

A byte-for-byte copy of Bambu Studio's
`resources/filament_mixing/standard_color_recipes.json`: Bambu Lab's measured
(and interpolated) colours of mixed filaments, keyed by the components' colours
and their ratios. Bambu Studio is licensed under the GNU Affero General Public
License v3.0, as BamDude is.

## `filament_mixer_model.json`

The coefficients of the FilamentMixer polynomial pigment-mixing model (a degree-4
polynomial over two RGB colours and a ratio, 330 features), copied as numbers
from Bambu Studio's `src/libslic3r/FilamentMixerModel.hpp`: `powers` is
`POWERS[330][7]`, `coef` is `COEF[330][3]`, `intercept` is `INTERCEPT[3]`. That
file carries this licence:

```
FilamentMixer — Header-only C++ pigment color mixer

Filament mixer implementation using a degree-4 polynomial regression
trained to approximate Mixbox behavior (Mean Delta-E ~2.07).
This library does not include Mixbox source code, binaries, or data files.

MIT License

Copyright (c) 2026 Justin Hayes

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

## Re-sync

Copy the JSON again and regenerate `filament_mixer_model.json` from the header
when a new Bambu Studio tag changes either file; record the tag and commit above.
