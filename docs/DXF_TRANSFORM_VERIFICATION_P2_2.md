# DESIGNOO — P2.2 Step 1: `ezdxf` Transformation Verification Gate

> **Document Status:** Partial Live Verification (`ezdxf 1.4.5` / Python `3.13.14`: Direct OCS Diagnostic Verified; `test_08` & `test_13` Updated — Pending Full Suite Re-Run)  
> **Target Package Scope:** Verification Only (`worker-blender/tests/test_dxf_transform_reference.py`)  
> **Production Implementation Status:** Not Started (`extraction_types.py`, `transforms.py`, `extractor.py` do NOT exist)

---

## 1. Objective & Verification Scope

This verification gate isolates and validates `ezdxf 1.4.5` coordinate transformation semantics—specifically `ezdxf.math.Matrix44` composition order, nested `INSERT` block matrices, AutoCAD Arbitrary Axis `OCS -> WCS` transforms, non-uniform scaling curve promotion (`ARC`, `CIRCLE`, bulged `LWPOLYLINE`), `ELLIPSE` wrap-around parameterization, and extrusion + mirrored winding—before implementing any production geometry extractor in `worker-blender/designoo_dxf/`.

### Strict Isolation Confirmed
- **Authored test module:** `worker-blender/tests/test_dxf_transform_reference.py`
- **Authored verification doc:** `docs/DXF_TRANSFORM_VERIFICATION_P2_2.md`
- **Zero production changes:** `types.py`, `input_guard.py`, `inspector.py`, `diagnostics.py`, `designoo_contracts/`, `contracts/schemas/`, `pyproject.toml`, and `package.json` were NOT modified.
- **No mocks substituted:** Expected values in `test_dxf_transform_reference.py` are computed from independent pure-Python scalar trigonometry and AutoCAD's Arbitrary Axis Algorithm (`_expected_ocs_to_wcs`, `_expected_insert_transform`, `_expected_ellipse_point`), never by calling the `ezdxf` `Matrix44.chain` or `INSERT` transform APIs under test.

---

## 2. Environment Status & `ezdxf 1.4.5` Version Gate

### Live Local Diagnostics & Runs Observed (User Environment: Windows)
- **Python detected locally:** `Python 3.13.14`
- **`ezdxf` detected locally:** `1.4.5` (`TestEzdxfVersionGate` passed)
- **Initial live run result:** `13 passed, 1 failed` (`AttributeError: 'OCS' object has no attribute 'matrix'` in `worker-blender/tests/test_dxf_transform_reference.py`)
- **Direct local OCS diagnostic (`Python 3.13.14` + `ezdxf 1.4.5`):**
  - Confirmed `Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz).transform(point)` directly matches `ocs.to_wcs(point)`.
  - Confirmed that calling `.transpose()` produces an incorrect transformation (disproving the earlier `.transpose()` assumption).

### Current AI Studio Container Probe
- **Python detected in container:** `Python 3.11.2`
- **`ezdxf` detected in container:** **UNAVAILABLE** (`No module named 'ezdxf'`)
- **`pytest` detected in container:** **UNAVAILABLE** (`No module named 'pytest'`)

Because `ezdxf` is absent in this container:
1. The corrected OCS reference tests (`test_08` and `test_13`) **have NOT been re-executed live yet** in this container and the OCS gate **is NOT marked as passed** until re-run on `ezdxf 1.4.5`.
2. `worker-blender/tests/test_dxf_transform_reference.py` remains import-safe without mocks (skips cleanly by default; fails explicitly when `DESIGNOO_REQUIRE_LIVE_EZDXF=1`).

---

## 3. Verified vs. Pending Transformation Semantics

### 3.1 `Matrix44` Row-Vector Convention & Multiplication Order
In `ezdxf.math.Matrix44`:
- Vectors are treated as **row vectors** ($\mathbf{v}' = \mathbf{v} \cdot \mathbf{M}$).
- Applying transform $M_{\text{child}}$ first and transform $M_{\text{parent}}$ second composes **left-to-right**:
  ```python
  world_matrix = Matrix44.chain(child_insert.matrix44(), parent_insert.matrix44())
  # Equivalent to: child_insert.matrix44() @ parent_insert.matrix44()
  ```
- For OCS entities inside an `INSERT`:
  ```python
  # ezdxf.math.OCS exposes ux, uy, uz, to_wcs(), and from_wcs() — NOT .matrix
  # Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz) directly constructs OCS-to-WCS (do NOT transpose!)
  ocs_to_wcs = Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz)
  ocs_to_world = Matrix44.chain(ocs_to_wcs, insert.matrix44())
  ```
- **Observed `OCS` & `Matrix44.ucs()` Behavior on `ezdxf 1.4.5`:**
  - Unlike `ezdxf.math.UCS` (which exposes `.matrix`), `ezdxf.math.OCS` stores orthonormal basis vectors (`ocs.ux`, `ocs.uy`, `ocs.uz`) and converts points via `ocs.to_wcs()` / `ocs.from_wcs()`, with no `.matrix` attribute (`AttributeError` observed on `ezdxf 1.4.5`).
  - Direct local diagnostic execution on `Python 3.13.14` + `ezdxf 1.4.5` (Windows) proved that `Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz)` **already constructs the OCS/UCS-to-WCS transformation matrix**, directly matching `ocs.to_wcs(point)`.
  - **Disproven Assumption:** The earlier assumption that `Matrix44.ucs()` returned WCS-to-UCS and required `.transpose()` was disproven by the live diagnostic—transposing that matrix yields the inverse (WCS-to-OCS) and produces an incorrect transformation.
- **Live Verification Status (`TestMatrix44AndInsertReference`, `ezdxf 1.4.5`):**
  - `test_01_translation` — **Passed** (live `ezdxf 1.4.5`)
  - `test_02_rotation` (`90°` and `37°`) — **Passed** (live `ezdxf 1.4.5`)
  - `test_03_uniform_scaling` (`2.5x`) — **Passed** (live `ezdxf 1.4.5`)
  - `test_04_non_uniform_scaling` (`(2.0, 0.5, 3.0)`) — **Passed** (live `ezdxf 1.4.5`)
  - `test_05_nested_insert_composition_order_and_multilevel` — **Passed** (live `ezdxf 1.4.5`, confirming `Matrix44.chain(child, parent)` / `child @ parent` order)
  - `test_06_combined_translation_rotation_and_scaling` — **Passed** (live `ezdxf 1.4.5`)
  - `test_07_mirrored_insert_transformations` — **Passed** (live `ezdxf 1.4.5`)

### 3.2 OCS & Analytic Curve Point-Evaluation Semantics
- **Test Status (`TestOcsAndCurveReference`, `ezdxf 1.4.5`):**
  - `test_08_ocs_to_wcs_conversion_and_chained_insert`: **CORRECTED — PENDING LOCAL RE-RUN (DO NOT MARK PASSED YET).** Updated `_ocs_to_wcs_matrix44()` to return `Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz)` directly without `.transpose()`, while retaining all extrusion vectors (including near-`1/64` Arbitrary Axis threshold `(0.005, -0.005, 1.0)`), independent Arbitrary Axis calculation, `ocs.to_wcs()` comparison, `ocs.from_wcs()` round-trip, and chained `Matrix44.chain(ocs_to_wcs_tilt, insert_m)` checks.
  - `test_09_arc_under_non_uniform_scaling_evaluates_matching_points` — **Passed** (live `ezdxf 1.4.5`)
  - `test_10_circle_under_non_uniform_scaling_and_rotation_evaluates_matching_points` — **Passed** (live `ezdxf 1.4.5`)
  - `test_11_lwpolyline_bulge_arc_under_non_uniform_scaling` — **Passed** (live `ezdxf 1.4.5`)
  - `test_12_ellipse_orientation_and_parameter_behavior` — **Passed** (live `ezdxf 1.4.5`)
  - `test_13_extrusion_combined_with_mirrored_winding`: **CORRECTED — PENDING LOCAL RE-RUN (DO NOT MARK PASSED YET).** Uses `_ocs_to_wcs_matrix44(ocs_tilt, Matrix44)` (`Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz)` without `.transpose()`) while retaining mirrored winding, tilted extrusion, and chained `Matrix44.chain(ocs_to_wcs_tilt, m_ins)` checks.

### 3.3 Known Edge Cases & Potential API Limitations to Observe During Live Run
1. **Mirrored `ConstructionEllipse.transform()` Normal / Endpoint Ordering:** When a reflection matrix (`det < 0`) transforms an elliptical arc (`test_13`), `ezdxf`'s `ConstructionEllipse` may flip `extrusion` sign and/or reparameterize `start_param`/`end_param` to maintain CCW parameterization around the new `extrusion`. `test_13` records and checks endpoint correspondence without assuming parameter preservation; production `transforms.py` (Step 2) must derive `is_ccw` from transformed `(start_xyz, mid_xyz, end_xyz)` rather than raw `start_param`/`end_param`.
2. **Negative `bulge_to_arc()` Angle Normalization:** `ezdxf.math.bulge_to_arc()` always returns a CCW arc (swapping start/end for negative bulges). Production P2.2 bulge extraction must preserve original vertex-to-vertex direction (`start_xyz -> end_xyz`, `is_ccw = False` in local OCS for `bulge < 0`) when transforming to WCS.
3. **Full Circle Parameter Phase Shift:** Under rotated/sheared non-uniform scaling (`test_10`), `major_axis` rotates to the principal semi-major axis, so `t = 0` on the output `ConstructionEllipse` no longer corresponds to `theta = 0` on the input circle; point-set / ellipse-equation validation handles this accurately.

---

## 4. Exact Commands to Execute Locally (Python 3.13 + `ezdxf 1.4.5`)

Run from the repository root (or inside `worker-blender/`):

### Using `unittest` (with strict live-`ezdxf` enforcement)
```bash
DESIGNOO_REQUIRE_LIVE_EZDXF=1 PYTHONPATH=worker-blender python3 -m unittest worker-blender/tests/test_dxf_transform_reference.py -v
```

### Using `pytest` (configured via `worker-blender/pyproject.toml`)
```bash
cd worker-blender && DESIGNOO_REQUIRE_LIVE_EZDXF=1 pytest tests/test_dxf_transform_reference.py -v
```

### Combined Regression Check (after live verification passes)
```bash
cd worker-blender && DESIGNOO_REQUIRE_LIVE_EZDXF=1 pytest tests/test_dxf_transform_reference.py tests/test_dxf_ingestion.py -v
```
