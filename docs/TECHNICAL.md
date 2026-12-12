# Technical reference

How the pipeline works today and why: scripts, retained methods, reference figures, pitfalls met, photo protocol.
Units, frames and identifiers: [`CONVENTIONS.md`](CONVENTIONS.md). Workshop design: [`ATELIER.md`](ATELIER.md).

## 1. Runtime

- Everything runs in containers (`Dockerfile`, `scripts/pipeline.sh`); nothing is installed on the host.
- Pipeline image (target `pipeline`): Debian 12 + `python3-numpy 1.24 python3-scipy 1.10 python3-opencv 4.6
  python3-skimage 0.19 python3-pil librsvg2-bin libjpeg-turbo-progs` (`jpegtran -copy all -perfect`: lossless rotation
  of a new photo). Outputs are byte-identical to the former bare-metal setup (only the simulation duration differs).
- Durations (12 cores): `measure_sheets` ≈ 70 s (6 processes); `fusion` ≈ 15 s; `board_model` ≈ 35 s; `solve` ≈ 10 s;
  `reliability` ≈ 60 s; `evaluation` ≈ 60 s; `checks` ≈ 60 s; `simulation` ≈ 20 min; `model` ≈ 4 min (score cache of
  the workshop).
- Not versioned: `*.npz`, `*.npy`, `board/board_rectified.jpg`, `data/model/`. After a clone: `sh scripts/pipeline.sh all`.

## 2. Scripts (`src/`)

| Script | Role |
|---|---|
| `common.py` | paths, manifest, `load_photo` (EXIF orientation applied), `load_raw`, JSON, `cell_rc` |
| `segmentation.py` | two contour methods (§3.1): `mid_level` and `top_surface`; splitting of touching pieces |
| `geometry.py` | corners (`find_corners`, `refine_corners`), profiles (`side_descriptor`), canonical frame (`canonical`), `kmeans1d` |
| `measure_sheets.py` | **stage 1**: each photo of the manifest → views numbered by position → `data/measurements/` |
| `fusion.py` | **stage 2**: views → reference catalog `data/pieces.json` + check sheets `reports/measurements/`; `main(out_dir, photo_filter, photo_exclude)` to evaluate a subset |
| `export_svg.py`, `build_html.py` | SVG catalog (pieces in the orientation of their sheet) and self-contained HTML |
| `board_model.py [photo]` | **stage 3**: board (frame, homography, grid, occupancy, sockets, board.svg) |
| `match.py` | `procrustes_rms`, `curve_dist`, `offset` (shadow bias), `load_model(json, npz)` |
| `solve.py [d_board]` | **stage 4**: elimination + score + % + Sinkhorn → `proposals.json` (run with 0.25) |
| `reliability.py` | stability of the first choice over 9 conditions (catalog all / 18th / 19th × d_board 0 / 0.25 / 0.5) → field `stability` in `proposals.json` |
| `fit_view.py`, `wave.py N` | virtual fitting; wave `reports/wave_N.md` + trace `reports/wave_N.json` (reliability rule: see the docstring) |
| `simulation.py` | full virtual reconstruction: placements + backtracking, forced placements, relaxation (swaps) → `data/simulation/simulation.json`; never writes to `placements.json` ([`SIMULATION.md`](SIMULATION.md)) |
| `demo_export.py` | public demo: direct path from the final state of the simulation, clean background → `demo/demo_data.js`, `demo/board_clean.jpg` |
| `demo_fit.py` | drawing of the demo: one global least-squares adjustment of every piece (sides on the real sockets ×2, neighbouring pieces on each other, tilt ≤ 8°, robust loss); fit of each piece = median rms of its sides → colour button |
| `model_export.py` | model of the workshop: catalogs per photo date (reliability conditions) + content version + frozen side scores of the board sockets (`score_cache.npz`, start-up in seconds) → `data/model/` |
| `live.py` | live engine of the workshop: incremental, 9 conditions, same results as solve + reliability (`solve.propose` is shared); calibration per bucket, choice of the next proposal |
| `journal.py` | journal of the workshop (append only, replay, undo, derived placements); `journal.py <journal> <placements.json>` |
| `recalibrate.py` | recalibration photo of the workshop, processed by the server: frame, orientation, sharpness, empty cells vs the journal, sockets, new model directory + score cache; status in `status.json` (launched by `server/workshop.py`, own process) |
| `evaluation.py` | σ piece ↔ board socket for each photo series alone and for the fusion → `data/evaluation.json` |
| `board_audit.py` | audit of the board sockets: holes touching a pale moon piece, sockets that no piece fits (best match / σ), chord length; contact sheets reference ↔ quarter photo → `reports/board_audit.*` (re-run after any new board photo) |
| `checks.py` | report C1–C9 → `reports/checks_report.md` |
| `accuracy.py` | real accuracy and error budget (impostors, held-out side, piece ↔ piece, budget) → `reports/accuracy.md` |
| `montage.py`, `socket_view.py` | ad hoc check sheets: piece thumbnails, sockets |
| `illustrations.py` | README images; an argument redoes one image (`illustrations.py board`) |
| `pipeline.py` | `all` / `catalog` / `board` / `wave N` (solve → reliability → wave) / `checks` (evaluation, checks, board_audit, accuracy) / `demo` (simulation + export) / `model` / `test` |

## 3. Retained methods (and why)

### 3.1 Measurement (`segmentation.py`, `measure_sheets.py`)
- **`mid_level`** (whole-sheet photos of the 18th, dark pieces ≈ 17 on paper 240): lighting normalisation (closing
  151 px), Otsu; sub-pixel contour `find_contours` at the median level, search in a ±3 px band; **thick glare filled**
  (thick grey areas), shadow ring ignored.
- **`top_surface`** (half sheets of the 19th, lighter pieces ≈ 30 on 185, grey-blue cardboard edge visible, 40–120,
  mostly towards the borders): background estimated at 1/4 resolution; **no filling** (it swallowed the edge: 2–3 u
  deviation); level `vin + 0.6·(vout − vin)` (sweep 0.12 → 0.7: minimum deviation to the `mid_level` views at 0.6);
  touching pieces split by erosion + watershed (flag `touching_neighbour`); elongated objects (ruler edge) rejected.
- **Corners**: convex candidates with angle < 150°, best combination of 4 (rectangularity, equal opposite sides,
  expected size in the 2nd pass, flat side ends); refinement by line intersection. Manual corners: `data/corrections.json`.
- **Scale**: field `log L = a + b·x + c·y` per photo; **constant** below 30 pieces. **Provisional** scale, computed on
  the pieces of the sheet only; recalibrated by the fusion.
- **Numbering by position**: k-means on x (columns of the manifest), rank in y within each column (k-means in y if a
  column does not have the right count). `number_grid` for a former layout. Out of `zone_x` / `zone_y`: view
  `out_of_zone`, ignored.

### 3.2 Fusion (`fusion.py`)
- Duplicate identifiers on a photo: keep the view closest to the other photos.
- **Scale calibration** (`calibrate_scales`): log s(x, y) = a + bx·(x − ½) + by·(y − ½) per photo, fitted (robust
  iterated least squares) on the size deviation √(w × h) of each piece to the median of its other views; slope in a
  direction only with ≥ 5 shared pieces spanning ≥ 25 % of the image in that direction; global median = 1.
- **What the shared pieces do not determine** (`fix_gauge`, at each iteration): (1) the overall level of the sheet and
  (2) a size trend by row / column are not observable. Assumptions, identical for every sheet: no size trend with the
  place on the sheet (if ≥ 3 rows / columns); level = that of `measure_sheets` averaged over the photos of the sheet.
  Median sizes: A 95.8 · B 95.2 · C 94.6 · D 95.1 · E 94.5 u. For E (12 pieces), this level is uncertain by about ±2 %;
  a reliable gauge would be a few pieces of another sheet laid ON the sheet of E for a photo.
- Rotation between views: argmin over 4 rotations of the RMS of the 4 profiles; side k (view) ↔ side (k + r) % 4
  (reference). Corners of a view brought to the reference frame by `rot90(corners[order], +r)` (**sign +r**).
- **Weight** = (px/u)² / (1 + (d/0.7)⁴) × alerts × core plausibility (angle > 10° from the right angle, or size > 10 %
  from the median 90 × 100 → weight strongly reduced).
- Side by side: weighted "median" view, mean of the views within ≤ 3 u of it. Core: weighted mean after rigid alignment
  (≤ 3 u). Contour rebuilt from the 4 sides.
- **Result**: median deviation view ↔ fused piece 0.75 u (p90 1.5 u). σ piece ↔ board socket: 18th alone 1.61 u, 19th
  alone 1.62 u, **fusion 1.57 u** (control with constant scale per photo: 1.61 u).

### 3.3 Board (`board_model.py`)
Frame (`puzzle_outline` + `frame_corners`): largest dark component of a ~1000 px copy (Otsu, opening) not touching the
photo border, then robust lines on its full-resolution outline — works with a tight margin, a pen line or the table in
view → homography 28 × 90.2 u by 36 × 100.4 u at 2 px/u; **lighting normalised** (`normalize_illumination`: paper
level 220, background from smooth, unsaturated paper plates — pale moons excluded); empty paper = bright, unsaturated,
smooth, cut along the cutting lines, thin dark gaps bridged (pen strokes, paper seams: `bridge_thin_gaps`); a component
is a hole iff it covers the centre of an **expected empty cell** (`params.json` `empty_cells` minus the placed cells;
any disagreement with the photo is printed and stored in `board_geom.json`; a paper-like area at the centre of a cell
recorded filled is a disagreement if smooth, or whatever its texture in a black cell filled since the recount, where
no piece looks like paper: the paper grain of the workshop photos gives a hole alone among placed pieces the texture of
a pale moon); local offset field (pieces not aligned on a
rigid grid; local estimate shrunk towards a smooth quadratic trend of the board where evidence is weak); small empty
areas handled apart; **cells checked as filled** (`params.json` `verified_filled_cells`): their pale piece is removed
from the empty paper (`clear_filled_cells`: dimmer than the neighbouring paper, ≈ 199 vs 225), while the grid offsets
and the contour levels still use the raw mask (the outline of a pale piece follows real cut lines); sockets = sub-pixel
contour of the empty areas, corners snapped to sharp points — except where the outline goes straight through the
corner (run of empty cells along placed pieces, e.g. the frame): there the corner is put on the **seam line** between
the two placed pieces (`seam_offset`: dark line across the wall, 3–13 u inside the pieces, contrast ≥ 15 grey levels,
same position at 3 depths ± 2 u; the resulting side within 12 u of the pitch), failing that a sharp point on a flat
stretch (seam notch), otherwise the nearest outline point. Check: N/S sockets 90.0 u, E/W 100.0 u; audit `board_audit.py`.

### 3.4 Engine (`solve.py`, `reliability.py`, `wave.py`)
Frontier = empty cells with ≥ 1 known side; elimination by types; **side score = curve distance** (`match.curve_dist`:
rigid ICP, symmetric mean nearest distance, u) for the 40 best sides by paired rms, the others scaled above them
(`solve.side_scores`, cached); catalog outlines narrowed by `match.D_PIECE` = 0.85 u, board sockets widened by d_board,
sockets made from a placed piece by `solve.placed_socket`; score −Σs²/(2σ²), σ = median of the best score of the cells
with 1 side (≈ 0.81 u); penalty 2 for a lying piece (unless width/height > 0.95); % per cell (softmax) and global
(Sinkhorn with an "elsewhere" column); absolute quality good ≤ 1.5σ, fair ≤ 2.2σ, poor beyond (excluded from waves);
doubtful cells in `params.json`.

The engine % are **too optimistic** (simulation: placements ≥ 80 % stable only 7 % of the time). Waves therefore use
**reliability**: first choice stable in ≥ 8 of the 9 conditions of `reliability.py`, ≥ 50 % in the cell, ≥ 20 % global,
quality not poor, unique piece. C9 crosses each `wave_N.json` with `placements.json`: tune these thresholds on real data.

## 4. Reference figures (before the workshop started)

- 412 pieces; views per piece: 2 (404), 3 (8: E001–E008) (B004 and B058: a single view kept); sides averaged over ≥ 2
  views: 1538 / 1648. Calibration: factors at the centre 0.994–1.006; variations from one border to the other up to
  ±4 % (half sheets of A–D) and 5.4 % (`E_col01-05`).
- Twins: minimal distance 1.98 u (B002/C027), median nearest neighbour 3.2 u.
- Board (photo of 2026-11-18): 412 empty cells (= `params.json` `empty_cells`, photo disagrees on 0); known sides
  {0: 245, 1: 116, 2: 42, 3: 8, 4: 1}; 111 T sockets, 117 B; 118 corners on a seam line. Best match of a socket among
  the pieces (curve distance): p50 0.77 u, p90 0.97 u (`reports/board_audit.md`).
- Engine: σ = 0.81 u (fusion; 18th alone 0.83, 19th alone 0.84). Wave 1: **18 proposals, all 9/9**; D051 first
  (L18-C23).
- `accuracy.py` (internal evidence): 8 consistent cells of 9, no contradiction; held-out side 0.70 u (p90 0.80), 100 %
  within 1.5 σ; one board side leaves ≈ 0.06 wrong side per socket within the true error (1.8 within 1.25×). Piece ↔
  piece: best partner ≤ 0.8 u for 73 % of the tabs with real blanks vs 38 % with impossible partners.
- Simulation ([`SIMULATION.md`](SIMULATION.md)): with the curve metric it leaves the board-measured sockets quickly —
  210 forced placements, median confidence 0.18, ≈ 20 min. Demo drawing: 11 / 32 / 369 (good / approximate / not): the
  reconstruction beyond the frontier is not credible; only the frontier (board sockets) is.
- Workshop engine: start-up 2.6 s + first proposals 22 s with `data/model/score_cache.npz` (223 s without); update
  after one answer (9 conditions) ≈ 2.9 s on a 12-core machine.
- Recalibration photo on the server: accepted in 141 s in the dev container, peak 1.39 GiB (server + processing).

## 5. Pitfalls met (do not fall into them again)

### Photos and measurement
1. A 25 × 40 grid assumed from "1000 pieces" on the box: wrong (28 × 36 = 1008). Always measure the pitch.
2. Morphological closing to fill glare also fills the entrance of blanks. An "anything but paper" threshold includes
   the shadow halo.
3. **EXIF orientation**: `cv2.imread` applies it, PIL does not → always `common.load_photo`. Photos are stored the
   right way up.
4. **Glare filling on close-up photos** swallows the cardboard edge → `top_surface` method.
5. Ruler edge taken for a piece → filter of elongated objects.
6. Piece touching the photo border → crop padded with white. Morphology on the whole image per piece is too slow → crops.
7. `cv2.polylines(..., shift=3)`: coordinates × 8.
8. **Grouping in columns** (`kmeans1d`) stuck in a bad optimum when columns are unevenly filled: two starts, keep the best.
9. **Photo taken at an angle**: apparent size +3 to +5 % from one border to the other, invisible to the eye. Corrected
   automatically by `calibrate_scales` if the photo shares ≥ 5 well spread pieces with other photos. Never freeze a
   scale by hand.
10. **Scale slope set to zero after fitting** (sheet E) → fit a constant model directly.
11. **Unobservable corrections of the scale calibration** drift freely unless fixed (`fix_gauge`). After any change to
    `calibrate_scales`, check the median size per sheet (≈ 95 u) and the trend per row / column (≈ 0).
12. **Sign of the rotation between views** (fusion): +r.
13. Only two views that disagree: weight is not enough → core plausibility.
14. **Photos deleted before a commit are lost.** Commit before any photo cleanup.
15. **More pixels is not a sharper board**: a 64 Mpx board photo (≈ 2.5 px/u) was shaken — edge width across the
    board's x axis 2.0 u vs 1.5 u along y (reference: 1.5 / 1.6 u) — and gave worse sockets (best match p90 3.8 vs
    2.2 u, 63 sockets > 2.5 u vs 12). Even its sharp direction was no sharper than the 2026-11-18 reference: at this
    distance the optics, not the pixel count, limit the board. Before adopting a board photo, measure the edge width per
    direction and run `board_audit.py` / best match on both.
16. **Side light biases the outlines asymmetrically**: 64 Mpx sheet photos lit from one side (bright cardboard rim on
    one side of each piece, cast shadow on the other) agreed with the other photos at 0.9–1.2 u vs 0.65–0.72 u between
    the 18th and 19th, and brought no gain on σ, on cells with ≥ 2 sides or on piece ↔ piece pairs, whatever their
    weight. Not kept. A new sheet photo is judged on these measures, not on its px/u.

### Board
17. The board photos do not all give the same count: the reference is declared in the manifest.
18. A new board photo taken in another orientation than the reference must be rotated BEFORE `board_model`, otherwise
    the whole L/C numbering is reversed.
19. Pale moons ≈ paper: cut along the piece edges. Rigid grid for occupancy: wrong cells → offset field + small areas.
20. **Pale moon piece merged with the paper of a neighbouring hole** (L21-C4): forcing the cell to "filled" was not
    enough — the hole outline still went around part of the moon piece. Fix in `clear_filled_cells`. Check
    `board_empty_mask.png` next to pale moons after any new board photo.
21. **Grid offset falling back to 0 inside a large empty area**: `offset_field` set the offset of a cell to 0 when its
    kernel held too little evidence, while the true offset there is ≈ +28 u (top-left area): cells shifted by a quarter
    of a piece, sockets cut from knob to knob. Now the local estimate is shrunk towards a smooth quadratic trend of the
    board. Widening the kernel instead extrapolates the interior offsets to the frame and degrades the bottom row (L35).
22. **Corner snapped to the neck of a knob on a straight run**: along a run of empty cells bordering placed pieces
    (typically the frame), the seam between two pieces is only a faint notch; the nearest sharp point is then the neck
    of a tab / blank. Only sharp points on a flat stretch are accepted there (`contour_flatness` < 3 u; 5 u: worse).
    With pitfall 21 fixed: sockets with a best match > 4 u 22 → 4, > 2.5 u 33 → 14. Run `board_audit.py` after any
    change to the board model.
23. **Absolute paper threshold on the board**: a shaded area or the grain of the paper turned holes into "filled"
    (370 / 412 empty), and pale moons used as paper samples skewed the lighting estimate. Fixed by the lighting
    normalisation (smooth plates only), gap bridging and the list of expected empty cells (`params.json`
    `empty_cells`: disagreements are reported, never silently accepted).
24. **Corners on straight walls: the grid is only the mean pitch.** Moving the frame corners by 0.4 px changes the
    socket profiles by ≈ 0.3 u (median): the noise floor of the extraction. Along a straight wall of placed pieces (no
    seam notch, pitfall 22) the corners used to come from the grid offset field — but the pieces vary by ± 5 u
    (catalog: width 83–99 u, height 92–108 u, p5–p95), so those sides were all ≈ the pitch. Now the corner is put on the
    seam line visible inside the wall (`seam_offset`). **The best match of a socket cannot judge such a change** (≈ 7
    wrong sides per socket within 2 u: the minimum is mostly a wrong piece): judge on `accuracy.py` B. A dark line
    75–86 u from the other corner is not a seam (guard |L − pitch| ≤ 12 u). Still misread: L33-C27 E (8.0 u), L6-C20 S
    (6.8 u), L8-C27 E (4.6 u); the engine rates them "poor".
25. **A hole closed in by placed pieces looks half filled.** The cell check of a recalibration photo compared the paper
    share at each cell centre with 0.5: a hole surrounded by three placed pieces whose tabs reach into it measured 0.47
    and a good photo was rejected. Now only a clear contradiction counts (`board_model.DISAGREE_SURE` = 0.2 / 0.8; in
    between the journal wins, logged as "too close to call"). Still open: a photo with the puzzle touching the image
    border (or a dark object touching the puzzle) finds no frame — rejected as "frame", but through an `IndexError`.

### Engine
26. The percentage alone is relative → absolute quality check.
27. **Engine probabilities taken for certainties**: they ignore measurement noise; only stability across conditions
    (and calibration on real trials) says what is reliable.
28. **Paired rms counted slips along the outline; the catalog outlines were too wide.**
    - `procrustes_rms` pairs the 128 points by arc length: two outlines smoothed differently (board at 2 px/u, sheets
      at 2.2–3.1 px/u) slip along each other, and the slip counts as error. On the true matches, the error ACROSS the
      outline is ≈ 1.0 u while the paired rms is ≈ 1.7 u. `match.curve_dist` ignores the slip.
    - The catalog outlines are ≈ 0.85 u too wide on each edge: every tab has its blank in the catalog, yet tab necks /
      heads measure 3.5 / 3.3 u wider than blank necks / heads (= 4 × 0.85; standard error 0.14 u). `D_PIECE`
      0.25 → 0.85, chosen on this evidence, not on matches.
    Together, on the consistent cells: wrong pieces scoring as well as the true one 4.7 → 0.1 per socket. This is also
    why the 64 Mpx photos brought nothing (pitfalls 15–16): the photo was not the limit. Piece ↔ piece, judged against
    IMPOSSIBLE partners (other tabs turned inside out), has a real but much weaker signal (`accuracy.py` C): the lever
    beyond the board-measured sockets is the recalibration photo, which turns the placed pieces into board sockets.

### Server and tools
29. **In the server image `/app` is read only and has no `reports/` directory.** `board_model.main` created `REPORTS`
    instead of its output directory: every recalibration photo was rejected as "frame" (PermissionError) in the
    container, while the tests passed in the repository. `tests/test_recalibrate.py` now makes `REPORTS` and
    `BOARD_DIR` unwritable during the processing.
30. **Headless Chrome / Edge has a minimal window width (≈ 500 px)**: a 412 px screenshot is cropped, it is not a phone
    layout.

## 6. Photo protocol

- Normal resolution (12 or 50 Mpx): ultra-HD modes bring nothing (pitfall 15) and may fail to upload.
- Sheets in **landscape**, board in **portrait** (or landscape, then say so), filling the frame with **≥ 1 piece of
  margin all round** and nothing dark touching the puzzle (a tight margin breaks the frame detection of the board).
- Diffuse light **from above**, no flash nor direct lamp, **no sunlight**, **no light from one side** (pitfall 16). A
  soft gradient is fine.
- **Phone perfectly still** for the board (2-s timer, elbows or phone resting on something): pitfall 15. Take 2–3
  shots; the sharpest is chosen by measurement.
- Phone parallel to the table, above the centre of the photographed area (a photo taken at an angle enlarges the pieces
  on one side: up to 5 %). Pieces at the border of the frame show their edge: centre the important pieces.
- Pieces at least half a piece apart, not touching each other nor the border of the photo.
- Declare any new sheet photo in `photos/manifest.json` (sheet, columns, rows, `top_surface` method for a close-up),
  store it the right way up, then `sh scripts/pipeline.sh catalog`. Board photos during the workshop go through the
  workshop itself (menu → "Send a photo of the puzzle").
