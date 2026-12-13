# DESIGNOO — Part 2 / Phase P2.2: DXF Geometry Extraction & Normalization (Technical Specification)

> **Document Status:** Design & Specification Only (No P2.2 code implemented yet)  
> **Target Package:** `worker-blender/designoo_dxf/`  
> **Target Repository:** `yacoubomar88-byte/Designoo-2-` (`main`)  
> **Upstream Dependency:** P2.1 (`worker-blender/designoo_dxf/`) & `designoo_contracts` (Phases 1–5)

This specification strictly distinguishes **Verified Facts (Existing Codebase)** from **Proposed P2.2 Design Decisions**.

---

## 1. Current Architecture Findings (Verified)

### 1.1 Existing Pipeline & Package Boundaries
Verified from `docs/DXF_INGESTION_P2_1.md`, `worker-blender/pyproject.toml`, and `worker-blender/designoo_dxf/`:

- **Pipeline position:** `DXF Input -> P2.1 Input Guard & Inspection -> [P2.2 Geometry Extraction] -> Future Geometry Interpretation (P2.3+) -> DSS Construction -> DSS Validation -> Scene Manifest -> Blender Worker`.
- **Package isolation (`worker-blender/pyproject.toml`):**
  - `setuptools` discovers both `designoo_contracts*` and `designoo_dxf*`.
  - Runtime dependencies already declare `"ezdxf>=1.3.0,<2.0.0"` and `requires-python = ">=3.11"`.
  - `designoo_contracts/` is completely decoupled from `ezdxf` (`docs/DXF_INGESTION_P2_1.md`).
- **Contract schemas (`contracts/schemas/*.v1.schema.json`)** and `tests/contracts/` are frozen for P2.2 and must not be modified.

### 1.2 Verified P2.1 Public APIs, Types, and Behavior
Verified by inspecting `types.py`, `input_guard.py`, `inspector.py`, and `diagnostics.py`:

| Component | Verified Existing Symbol / Behavior | Impact on P2.2 |
| :--- | :--- | :--- |
| Input wrapper | `DxfInput(content: bytes \| bytearray \| memoryview \| BinaryIO, original_filename="uploaded.dxf")` | P2.2 must accept `DxfInput` / bytes-like / binary stream using `read_dxf_input()` and never accept raw host paths (`str`/`Path`). |
| Resource config | `DxfInspectionConfig` defaults: `max_file_size_bytes=52_428_800` (50 MiB), `max_entities=250_000`, `max_blocks=10_000`, `max_layers=5_000`. | P2.2 should compose with or embed `DxfInspectionConfig` alongside new extraction-specific caps. |
| Inspection output | `DxfInspectionReport` includes `status`, `primary_error_code`, `file_sha256`, `dxf_format`, `version: DxfVersionInfo`, `units: DxfUnitInfo`, `layers`, `blocks`, entity counts, `diagnostics`, `.to_dict()`, `.canonical_json()`. | P2.2 can attach or summarize P2.1 `DxfInspectionReport` metadata without mutating `DxfInspectionReport`. |
| Unit interpretation | `_interpret_units()` maps `$INSUNITS`: `4 -> mm (0.001)`, `5 -> cm (0.01)`, `6 -> m (1.0)` (`known_metric`, `unit_confirmation_required=False`); `1 -> inches (0.0254)`, `2 -> feet (0.3048)` (`known_imperial`, `unit_confirmation_required=True`); `0 -> unitless`; missing -> `missing`; other -> `unsupported`. | `DxfUnitInfo` already computes `scale_factor_to_meters` and `unit_confirmation_required`. P2.2 must consume this exact policy and add explicit human-confirmed unit override support. |
| Entity classification | `types.py` defines `SUPPORTED_ARCHITECTURE_ENTITY_TYPES` (18 types), `SUSPICIOUS_ENTITY_TYPES` (8 types), and `UNSUPPORTED_GEOMETRY_ENTITY_TYPES` (12 types). | Note: P2.1 counts annotations (`TEXT`, `MTEXT`, `DIMENSION`, `LEADER`, `MLEADER`, `ATTDEF`, `ATTRIB`) and `HATCH`/`SOLID`/`SPLINE` in `SUPPORTED_ARCHITECTURE_ENTITY_TYPES`; P2.2 must explicitly define which yield geometric primitives vs. deferred/unsupported-in-P2.2 diagnostics. |
| Diagnostics | `DxfDiagnostic(code, severity, message, details)` and `sort_diagnostics(items)` sort by `("error", "warning", "info")`, `code`, `message` and deduplicate by `(severity, code, message)`. | P2.2 reuses `DxfDiagnostic` and `sort_diagnostics` with **bounded diagnostic aggregation** for repetitive non-critical conditions (plus individual diagnostics for critical entity/block errors). |
| Canonical JSON | `designoo_contracts.canonical.canonicalize_jcs` and `sha256_hex` (`jcs.py`) forbid `NaN` and `Infinity` (`ValueError`). | P2.2 must reject or fail closed on non-finite (`NaN`/`Inf`) entity coordinates and normalize `-0.0 -> 0.0`. |
| **API Seam (Approved)** | `inspect_dxf()` in `inspector.py` parses `doc = _safe_read_ezdxf_doc(...)` internally and discards the live `ezdxf` `Drawing` object before returning `DxfInspectionReport`. | **Approved Decision:** Add an internal helper `_load_and_inspect_dxf(...) -> tuple[DxfInspectionReport, Any | None]` inside `inspector.py` returning both the `DxfInspectionReport` and parsed `ezdxf` `Drawing` so extraction parses the DXF **only once**. Public `inspect_dxf()` and `inspect_dxf_or_raise()` behavior and signatures remain 100% unchanged. |

---

## 2. P2.2 Goals and Non-Goals

### 2.1 Goals (Proposed)
1. **Fail-Closed Single-Parse Boundary:** Reuse `_load_and_inspect_dxf()` so P2.1 input guard, encoding preflight, and inspection execute once before extraction; reject immediately if P2.1 rejects.
2. **Typed 2D/3D Geometric Primitives:** Extract `LINE`, `LWPOLYLINE`, `POLYLINE` (2D & 3D), `ARC`, `CIRCLE`, `ELLIPSE`, `POINT`, and recursively expanded `INSERT`/`BLOCK` entities into immutable, JSON-serializable dataclasses.
3. **Exact OCS -> WCS & Block Transform Resolution:** Use `ezdxf.math.OCS` and `ezdxf.math.Matrix44` (verified with geometric reference tests) to resolve arbitrary extrusion vectors, elevations, block translations, rotations, uniform/non-uniform scaling, and mirroring.
4. **Analytic Curve Preservation + Deterministic Tessellation Policy:** Preserve circular arcs (`ARC`, `LWPOLYLINE` bulges), `CIRCLE`, and `ELLIPSE` analytically in output primitives, with optional bounded deterministic tessellation parameters when requested.
5. **Strict Unit Confirmation Policy:** Convert `mm`/`cm`/`m` automatically to `"meters"`; keep unconfirmed `inches`/`feet`, `unitless`, `missing`, and `unsupported` files in `"drawing_units"` (`units_confirmed = False`) unless an explicit confirmed unit override is supplied.
6. **Bit-Deterministic Output & Rich Provenance:** Guarantee stable primitive IDs, stable ordering, RFC 8785 JCS canonicalization, bounded diagnostic aggregation, non-zero Z detection (without flattening), and full lineage back to DXF handle, layer, and nested block insertion chain.

### 2.2 Strict Architectural Non-Goals (Out of Scope for P2.2)
P2.2 **MUST NOT**:
- Reconstruct walls (`centerline_pair` or `closed_polyline`), detect parallel wall pairs, or cluster corners.
- Detect or reconstruct room polygons, holes, or areas.
- Infer doors, windows, swing directions, or host-wall offsets.
- Generate, validate, or modify `DssDocument` (`dss.v1.schema.json`) or `SceneManifestDocument` (`scene-manifest.v1.schema.json`).
- Invoke Blender (`bpy`), AI/ML models, databases, S3, or HTTP APIs.
- Load external XREF files, execute scripts/macros, or access the host filesystem.

---

## 3. Supported Entity Matrix (Proposed)

### 3.1 Core Geometric & Structural Entities

| Entity Type | Supported Conditions | Source Coord System | Output Representation (WCS) | Analytic vs. Approximated | Unsupported / Edge Conditions | Diagnostics Emitted |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`LINE`** | Finite `start` & `end` 3D points; zero-length flagged or filtered per config (default: keep if finite or warn if `< eps`). | **WCS** (`Vec3`) | `ExtractedLinePrimitive` (`start_xyz`, `end_xyz`) | **Analytic** | Non-finite (`NaN`/`Inf`) coordinates; missing attributes. | `DXF_EXTRACTION_MALFORMED_ENTITY` (warning/skip or error per policy); `DXF_EXTRACTION_DEGENERATE_GEOMETRY` (warning if length `<= 1e-9`). |
| **`LWPOLYLINE`** | >= 2 finite vertices (`get_points("xyseb")`); open or `closed` flag; optional `elevation` + `extrusion`; optional `bulge` per vertex. | **OCS** (`(x, y, elevation)` + `extrusion`) -> WCS | `ExtractedPolylinePrimitive` (`segments[]`: `LineSegment2D/3D` and `BulgeArcSegment`; plus `elevation_wcs` / plane normal & `is_closed`). | **Analytic** (straight segments + analytic circular arc segments derived via `bulge_to_arc`; optional bounded tessellation polyline attached only if enabled). | `< 2` vertices; non-finite vertices/bulge; **non-uniformly scaled INSERT** containing non-zero bulge (cannot remain circular arc). | `DXF_EXTRACTION_DEGENERATE_GEOMETRY` (warning if `< 2` vertices); `DXF_EXTRACTION_NON_UNIFORM_ARC_APPROXIMATED` or `CONVERTED_TO_ELLIPSE` (warning) on non-uniform scale with bulge. |
| **`POLYLINE`** | `get_mode() == "AcDb2dPolyline"` (2D OCS vertices + optional bulges + elevation + `is_closed`) and `get_mode() == "AcDb3dPolyline"` (3D WCS vertices, straight segments, `is_closed`), **when neither curve-fit nor spline-fit flags are present** on the `POLYLINE` or its `VERTEX` entities. | **2D:** OCS -> WCS<br>**3D:** WCS | **2D:** `ExtractedPolylinePrimitive` (analytic straight + bulge arc segments)<br>**3D:** `ExtractedPolylinePrimitive` (`is_3d=True`, straight 3D segments) | **Analytic** | `AcDbPolygonMesh`, `AcDbPolyFaceMesh` (3D meshes); **curve-fit / spline-fit `POLYLINE`** (`POLYLINE_CURVE_FIT_VERTICES_ADDED`, `POLYLINE_SPLINE_FIT_VERTICES_ADDED`, or curve-fit/spline-generated `VERTEX` flags — **entire `POLYLINE` deferred**, never extracted as straight segments or approximated); `< 2` vertices; non-finite coordinates. | `DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE` (warning, entity skipped) for mesh modes; aggregated `DXF_EXTRACTION_DEFERRED_ENTITIES` (warning) for curve-fit / spline-fit `POLYLINE` entities. |
| **`ARC`** | Finite `center` (OCS), finite `radius > 0`, finite `start_angle`, `end_angle` (CCW in OCS degrees). | **OCS** -> WCS | `ExtractedArcPrimitive` (`center_xyz`, `radius`, `start_angle_deg`, `end_angle_deg`, `start_xyz`, `end_xyz`, `normal_xyz`, `is_ccw`, `ocs_x_axis_xyz`). | **Analytic** (under uniform scale/rotation/mirror); converted to `ExtractedEllipsePrimitive` under non-uniform scale. | `radius <= 0` or non-finite; zero-scale singular INSERT (`sx == 0` or `sy == 0`). | `DXF_EXTRACTION_DEGENERATE_GEOMETRY` (warning); `DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED` (warning) when promoted to ellipse. |
| **`CIRCLE`** | Finite `center` (OCS), finite `radius > 0`. | **OCS** -> WCS | `ExtractedCirclePrimitive` (`center_xyz`, `radius`, `normal_xyz`). | **Analytic** (under uniform scale); converted to full `ExtractedEllipsePrimitive` under non-uniform scale. | `radius <= 0` or non-finite; singular transform (`det == 0` in 2D plane). | `DXF_EXTRACTION_DEGENERATE_GEOMETRY` (warning); `DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED` (warning). |
| **`ELLIPSE`** | Finite `center`, finite non-zero `major_axis` vector, `0 < ratio <= 1`, finite `start_param`, `end_param`. | **WCS** (`center`, `major_axis`, `extrusion`) | `ExtractedEllipsePrimitive` (`center_xyz`, `major_axis_xyz`, `minor_axis_xyz`, `ratio`, `start_param`, `end_param`, `normal_xyz`, `is_full_ellipse`, plus optional bounded tessellation points). | **Analytic** (affine transforms preserve ellipses natively via `Matrix44`!) | `ratio <= 0` or `ratio > 1` (if invalid), zero-length `major_axis`, non-finite params. | `DXF_EXTRACTION_DEGENERATE_GEOMETRY` (warning). |
| **`POINT`** | Finite `location` 3D point. | **WCS** (`Vec3`) | `ExtractedPointPrimitive` (`position_xyz`). | **Analytic** | Non-finite coordinates. | `DXF_EXTRACTION_MALFORMED_ENTITY` (warning). |
| **`INSERT` & Nested `BLOCK`** | Non-XREF block definition present in `doc.blocks`; finite insertion point, scale `(xscale, yscale, zscale)`, rotation, extrusion; depth `<= max_block_depth`. | Block-local WCS -> Parent WCS via composed `Matrix44` | **Expanded into child primitives** with full block lineage in `provenance`; optional `ExtractedBlockInstanceSummary` / `attribs` metadata preserved. | **Analytic / Structural Expansion** | Missing block definition; external XREF (`is_xref`); circular/self-reference; `row_count > 1` or `column_count > 1` (`MINSERT`) exceeding instance limit; depth/entity cap exceeded. | `DXF_EXTRACTION_CIRCULAR_BLOCK_REF` (error, fail closed), `DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED` (error), `DXF_EXTRACTION_MISSING_BLOCK_DEF` (warning), `DXF_EXTRACTION_XREF_SKIPPED` (warning), `DXF_EXTRACTION_MINSERT_EXPANDED` / `MINSERT_LIMIT_EXCEEDED`. |

### 3.2 Deferred & Unsupported Entity Policy (Strict P2.2 MVP Boundary)
`SPLINE`, `HATCH`, `SOLID`, curve-fit/spline-fit `POLYLINE` entities, annotation entities, `UNSUPPORTED_GEOMETRY_ENTITY_TYPES`, and `SUSPICIOUS_ENTITY_TYPES` are **explicitly outside the P2.2 MVP** for geometric primitive extraction. P2.2 **must NOT** approximate, flatten, or reinterpret them, and **must NOT** silently drop them—all occurrences are counted, recorded with bounded provenance samples, and reported via **aggregated diagnostics**:

| Entities | P2.2 Policy | Output / Aggregated Diagnostic |
| :--- | :--- | :--- |
| `TEXT`, `MTEXT`, `ATTRIB`, `ATTDEF` | Not geometric wall/opening linework; `ATTRIB` on `INSERT` is captured as metadata on the insertion context (`attribs: dict[str, str]`), while standalone text entities are skipped without approximation. *(Future P2.3/P2.4 may extract room labels separately.)* | Recorded in `skipped_annotation_counts` + aggregated `DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED` (`info`) per entity type with total count & bounded sample handles. |
| `DIMENSION`, `LEADER`, `MLEADER` | Annotation dimensions/callouts; excluded from geometric primitive extraction. | Recorded in `skipped_annotation_counts` + aggregated `DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED` (`info`). |
| `SPLINE`, `HATCH`, `SOLID` | **Deferred outside P2.2 MVP.** Never approximated, flattened, or reinterpreted in P2.2. | Recorded in `unextracted_geometry_counts` + bounded `unsupported_entities` summary + aggregated `DXF_EXTRACTION_DEFERRED_ENTITIES` (`warning`) per entity type. |
| Curve-fit & Spline-fit `POLYLINE` (`AcDb2dPolyline` / `AcDb3dPolyline`) | **Deferred in full outside P2.2 MVP.** Inspect both polyline flags (`POLYLINE_CURVE_FIT_VERTICES_ADDED`, `POLYLINE_SPLINE_FIT_VERTICES_ADDED` via `ezdxf.const` / `dxf.flags`) and member `VERTEX` flags (curve-fit-generated and spline-generated / control-point vertex flags, e.g., `VTX_EXTRA_VERTEX_CREATED`, `VTX_CURVE_FIT_TANGENT`, `VTX_SPLINE_VERTEX_CREATED`, `VTX_SPLINE_FRAME_CONTROL_POINT`). If any curve-fit or spline-fit indicator is present: defer the **entire** `POLYLINE`, do **not** extract stored vertices as ordinary straight segments, and do **not** approximate or reconstruct the fitted curve. Ordinary 2D/3D `POLYLINE` entities without these flags remain eligible under §3.1. | Recorded in `unextracted_geometry_counts` + bounded `unsupported_entities` provenance samples (capturing `entity_handle`, `polyline_mode`, and `relevant_flags`) + aggregated `DXF_EXTRACTION_DEFERRED_ENTITIES` (`warning`). |
| `UNSUPPORTED_GEOMETRY_ENTITY_TYPES` (`3DFACE`, `3DSOLID`, `BODY`, `MESH`, `RAY`, `XLINE`, `WIPEOUT`, `TRACE`, `REGION`, `SURFACE`, `VERTEX`, `MULTILEADER`) & unknown types | Ignored for primitive extraction; never approximated or reinterpreted. (`VERTEX` inside `POLYLINE` is consumed as part of parent `POLYLINE`, never standalone.) | Recorded in `unextracted_geometry_counts` + bounded `unsupported_entities` summary + aggregated `DXF_EXTRACTION_UNSUPPORTED_ENTITIES` (`warning`) per entity type. |
| `SUSPICIOUS_ENTITY_TYPES` (`OLE2FRAME`, `ACAD_PROXY_ENTITY`, `PROXY_ENTITY`, `IMAGE`, `*UNDERLAY`) | Ignored for safety; never loaded or executed. | Recorded in `suspicious_entity_counts` + bounded `unsupported_entities` summary + aggregated `DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED` (`warning`) per entity type. |

---

## 4. Coordinate Transformation Strategy (Proposed)

### 4.1 Choosing `ezdxf` Native Transform Primitives & Verified Multiplication Order
P2.2 **delegates OCS/WCS and 3D affine transforms to `ezdxf.math`** (`OCS`, `Matrix44`, `Vec3`, `ConstructionArc`, `ConstructionEllipse`, `bulge_to_arc`) rather than reimplementing the AutoCAD Arbitrary Axis Algorithm by hand.

1. **`ezdxf.math.OCS(extrusion)`**:
   - Implements AutoCAD's Arbitrary Axis Algorithm identically to AutoCAD/DXF specs.
   - `ocs.to_wcs(Vec3(x, y, elevation))` converts 2D OCS vertices + scalar `dxf.elevation` into 3D WCS `Vec3`.
   - `ocs.matrix` provides the OCS-to-WCS `Matrix44`, and `ocs.ux`, `ocs.uy`, `ocs.uz` expose the OCS basis vectors in WCS.
2. **`ezdxf.math.Matrix44` Row-Vector Convention & Multiplication Order (CRITICAL):**
   - `ezdxf.math.Matrix44` uses **row-vectors** (`1 x 4` row vector post-multiplied by `Matrix44`: $\mathbf{v}' = \mathbf{v} \cdot \mathbf{M}$, executed via `m.transform(v)`).
   - Under row-vector post-multiplication, applying transformation $A$ first and transformation $B$ second composes left-to-right:
     $$\mathbf{M}_{\text{total}} = \mathbf{M}_A \cdot \mathbf{M}_B \quad \text{(i.e., } \texttt{Matrix44.chain(M\_A, M\_B)}\text{)}$$
   - Therefore, for a nested block hierarchy (`parent_insert` containing `child_insert` containing `leaf_entity`), bringing `leaf_entity` from child-local coordinates into parent/world coordinates applies `M_child` first and `M_parent` second:
     ```python
     # Row-vector convention: apply child_matrix FIRST, then parent_matrix:
     world_matrix = Matrix44.chain(child_insert.matrix44(), parent_matrix)  # i.e. child @ parent
     ```
   - **Pre-Implementation Verification Gate:** Because `ezdxf` is not installed in the current specification container, the exact `Matrix44.chain(...)` / `@` operator order and `OCS.matrix` composition **MUST be verified first** by running the live `ezdxf` geometric reference tests in §12.1 (with independently calculated expected WCS coordinates) before implementing block-expansion logic.
   - **Why explicit traversal + `Matrix44` instead of `insert.virtual_entities()` or `disassemble.recursive_decompose()`:**
     - `virtual_entities()` discards DXF handles (`handle is None`), drops nested `block_path` / `insert_handle_path` provenance, and raises `NonUniformScalingError` or implicitly mutates entities when scaling bulged polylines/arcs.
     - Explicit traversal preserves every handle and full `block_path`, while enforcing strict recursion depth, cycle detection, and expanded-entity caps.

### 4.2 Handling Arbitrary OCS, Mirroring, Rotation, and Non-Uniform Scaling

1. **Linear Entities (`LINE`, `POINT`, straight `POLYLINE`/`LWPOLYLINE` segments):**
   - Step 1 (OCS -> block-local WCS): For OCS entities (`LWPOLYLINE`, 2D `POLYLINE`), convert `(x, y, elevation)` via `OCS(extrusion).to_wcs(...)`; for `LINE`, `POINT`, 3D `POLYLINE`, vertices are already in block-local WCS.
   - Step 2 (Block-local WCS -> World WCS): Apply `world_matrix.transform(pt)` (exact 4x4 matrix multiplication handles arbitrary 3D translation, rotation, uniform/non-uniform scale, and negative-scale mirroring).

2. **Circular Entities (`CIRCLE`, `ARC`, and `LWPOLYLINE`/`POLYLINE` Bulge Arcs):**
   - Under row-vector convention, applying `ocs.matrix` (local OCS -> block-local WCS) first and `world_matrix` (block-local WCS -> world WCS) second gives:
     `M_total = Matrix44.chain(ocs.matrix, world_matrix)` *(to be confirmed by §12.1 & §12.2 live `ezdxf` reference tests)*.
   - Compute transformed basis vectors `ex = M_total.transform_direction((1, 0, 0))` and `ey = M_total.transform_direction((0, 1, 0))`.
   - Check in-plane orthogonality & scaling (`sx = ex.magnitude`, `sy = ey.magnitude`, `dot_xy = ex.dot(ey)`):
     - **Singular / Degenerate (`sx <= 1e-9` or `sy <= 1e-9` or `ex.cross(ey).magnitude <= 1e-9`):** Cannot form a 2D curve; emit aggregated `DXF_EXTRACTION_DEGENERATE_GEOMETRY` warning and skip cleanly without dividing by zero.
     - **Uniform & Orthogonal (`|sx - sy| / max(sx, sy) <= 1e-6` and `|dot_xy| / (sx * sy) <= 1e-6`):**
       - `CIRCLE` remains `ExtractedCirclePrimitive` with `radius_world = radius * sx`, `center_xyz = M_total.transform(center_ocs)`, `normal_xyz = ex.cross(ey).normalize()`.
       - `ARC` / bulge arc remains `ExtractedArcPrimitive`: transform `start_pt`, `mid_pt`, and `end_pt` via `M_total` so **mirrored transforms (`det < 0`)** recover exact world-space `is_ccw`, `normal_xyz`, `start_angle_deg`, and `end_angle_deg` unambiguously without angle-sign bugs.
     - **Non-Uniform Scaling or Shear (`|sx - sy| / max(sx, sy) > 1e-6` or `|dot_xy| > 1e-6`):**
       - Circular arcs/circles mathematically become **elliptical arcs / ellipses** under non-uniform scaling (`ezdxf` raises `NonUniformScalingError` on direct `.transform()`). P2.2 converts the `ARC` / `CIRCLE` / bulge segment into an analytic `ExtractedEllipsePrimitive` (or `EllipticalArcSegment`) by transforming the ellipse representation (`to_ellipse()` / affine major-minor axis eigendecomposition or `ConstructionEllipse.transform(world_matrix)`) and records `DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED` (`warning`).

### 4.3 Coordinate Precision, Normalization & Non-Zero Z Detection
- All raw coordinates are converted to IEEE-754 `float` and checked with `math.isfinite(...)` before any arithmetic.
- Negative zero (`-0.0`) is normalized to `0.0` (`0.0 if v == 0.0 else v`) on every coordinate and scalar output.
- **No aggressive coordinate snapping/rounding** is performed in P2.2 (preserving sub-millimeter tolerances required by Phase 2 corner clustering `0.010 m` and `SEM-03` `0.020 m`).
- **Non-Zero Z Preservation & Detection:**
  - P2.2 **NEVER silently flattens, discards, or zeros non-zero Z coordinates**. Full 3D WCS `(x, y, z)` is preserved on all primitives.
  - Using deterministic tolerance `NONZERO_Z_TOLERANCE = 1e-6` (evaluated in the output coordinate unit), if any extracted primitive coordinate has `abs(z) > NONZERO_Z_TOLERANCE`, P2.2 emits an aggregated informational diagnostic **`DXF_EXTRACTION_NONZERO_Z_DETECTED`** (`severity = "info"`) containing total affected count, `min_z`, `max_z`, and bounded deterministic sample handles.

---

## 5. Bulge and Curve Representation (Proposed)

### 5.1 Distinguishing Segment Types
An `LWPOLYLINE` or 2D `POLYLINE` is represented as an ordered list of typed `segments` (`tuple[PolylineSegment, ...]`), never flattened into an undifferentiated point list:

1. **Straight Segment (`kind = "line"`):**
   - When `abs(bulge) <= 1e-12` (treated as `0.0`).
   - Fields: `start_xyz`, `end_xyz`.
2. **Circular Arc Segment (`kind = "arc"`):**
   - When `abs(bulge) > 1e-12` (with `bulge = tan(theta / 4)`, where `theta` is signed central angle in `(-2pi, 2pi)`).
   - Computed in entity's local OCS using `ezdxf.math.bulge_to_arc(p1_2d, p2_2d, bulge)` -> `(center_2d, start_angle_rad, end_angle_rad, radius)` (then transformed to WCS as described in §4.2).
   - **Orientation:**
     - In local OCS (`bulge > 0`): **counter-clockwise (CCW)** from `start` to `end`.
     - In local OCS (`bulge < 0`): **clockwise (CW)** from `start` to `end`.
     - After `INSERT` reflection/mirroring, `is_ccw` in the primitive's `normal_xyz` frame is computed from transformed `(start, mid, end)` so `is_ccw` always reflects true world-space traversal from `start_xyz` to `end_xyz`.
   - Fields: `start_xyz`, `end_xyz`, `center_xyz`, `radius`, `normal_xyz`, `sweep_angle_deg`, `is_ccw: bool`, `bulge_source: float`.
3. **Elliptical Arc Segment (`kind = "elliptical_arc"`):**
   - Produced *only* when a bulged polyline undergoes non-uniform `INSERT` scaling (preserving analytic geometry instead of throwing `NonUniformScalingError`).
4. **Open vs. Closed Polylines:**
   - `is_closed: bool` comes directly from `entity.closed` (DXF group code `70` bit `1`).
   - If `is_closed == True`: the closing segment from vertex `N-1` back to vertex `0` (using vertex `N-1`'s `bulge`!) **is included** in `segments` so closing arcs are never dropped.
   - If `is_closed == False`: `len(segments) == len(vertices) - 1`; the final vertex's `bulge` has no outgoing segment (ignored; if non-zero, optional info/warning note).
   - If the source DXF polyline has `is_closed == False` but `first_xy == last_xy`, `is_closed` reports `False` accurately while `has_coincident_endpoints: bool` can record geometric closure without mutating source topology.

### 5.2 Analytic Preservation vs. Deterministic Bounded Tessellation
- **Default Policy (`tessellation_mode = "analytic_only"`):** Curves (`ARC`, `CIRCLE`, `ELLIPSE`, bulge `arc` segments) are emitted **analytically** without line-segment approximation.
- **Optional Bounded Tessellation (`tessellation_mode = "analytic_with_tessellation"`):**
  - If enabled in config for downstream preview/bounding boxes, an additional `approximated_points_xyz` array is attached *alongside* (never replacing) the analytic parameters.
  - **Deterministic Tessellation Controls:**
    - `max_chord_error_m: float = 0.005` (5 mm in meters, or `max_chord_error_drawing_units` when unscaled — must be explicitly unit-aware!).
    - `max_segments_per_curve: int = 256` (hard cap per arc/circle/ellipse).
    - `min_segments_per_circle: int = 16`.
    - For circular arcs: exact angular step `d_theta = 2 * acos(max(-1.0, 1.0 - max_chord_error / radius))`, clamped so `N = min(max_segments_per_curve, max(min_segments, ceil(abs(sweep_rad) / d_theta)))` using uniform angular spacing (100% deterministic across platforms).
    - For ellipses: `ezdxf.math.ConstructionEllipse.flattening(distance=max_chord_error, segments=...)` capped by `max_segments_per_curve` — if required segments exceed `max_segments_per_curve`, fail closed or emit `DXF_EXTRACTION_TESSELLATION_LIMIT_EXCEEDED` per strict config (`fail_on_tessellation_cap: bool = True`).

---

## 6. INSERT and BLOCK Expansion Strategy (Proposed)

### 6.1 Bounded Recursive Traversal
- Traverse `doc.modelspace()` entities in deterministic DXF document order (preserving `source_order_index`).
- When encountering `INSERT`:
  1. Look up `block_name = insert.dxf.name` in `doc.blocks`.
  2. **Missing Block:** If `block_name not in doc.blocks`: emit `DXF_EXTRACTION_MISSING_BLOCK_DEF` (`warning`), record skipped `INSERT`, continue safely.
  3. **External XREF (`block.is_xref`):** Never load or resolve external files. Emit `DXF_EXTRACTION_XREF_SKIPPED` (`warning`), record in `skipped_xref_blocks`, skip expansion.
  4. **Circular / Self-Referencing Block Detection:** Maintain `active_block_stack: tuple[str, ...]` along the current DFS recursion path. If `block_name in active_block_stack`, **fail closed immediately** with `DXF_EXTRACTION_CIRCULAR_BLOCK_REF` (`error`, `status="rejected"`). *(Note: repeated sibling instances of the same block—e.g. 20 identical `DOOR_90` inserts—are NOT cycles and expand normally!)*
  5. **Nesting Depth Cap:** If `current_depth >= config.max_block_depth` (default `16`), **fail closed immediately** with `DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED` (`error`).
  6. **MINSERT Grid Support (`row_count`, `column_count`):**
     - Standard `INSERT` has `row_count=1, column_count=1`.
     - If `row_count > 1` or `column_count > 1`: compute `grid_count = row_count * column_count`. Check `grid_count <= config.max_minsert_instances` (default `1_000`) and expand deterministically in row-major order `(r, c)` using `insert.multi_insert()` or local OCS offset `(c * column_spacing, r * row_spacing, 0)` before `insert.matrix44()`. If exceeded, fail closed with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`.
  7. **Global Expanded Entity Cap:** Increment `total_expanded_entities` for every expanded entity (including nested `INSERT`s and emitted primitives). If `total_expanded_entities > config.max_expanded_entities` (default `500_000`), **fail closed immediately** with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`.

### 6.2 Transformation Composition, Attributes, and Block Provenance
- Compose transforms cleanly using `ezdxf`'s row-vector convention (`next_matrix = Matrix44.chain(instance_matrix, current_matrix)` — verified by §12.1 reference tests).
- Preserve block `ATTRIB` values attached to `INSERT` (`{attrib.dxf.tag: attrib.dxf.text}` sorted by tag) inside the provenance metadata of expanded primitives (useful downstream for door/room tags without turning `ATTRIB` into geometry).
- Every primitive extracted from inside a block records:
  - `entity_handle`: Handle of the leaf entity inside the block definition.
  - `block_path`: `tuple[str, ...]` (e.g. `("UNIT_TYPE_A", "DOOR_90")`; `()` for direct modelspace entities).
  - `insert_handle_path`: `tuple[str, ...]` (handles of the `INSERT` chain from modelspace down to leaf, e.g. `("1A4", "2B8")`).
  - `minsert_grid_index`: `tuple[int, int] | None` (`(row, col)` if from MINSERT, else `None`).
  - `effective_layer`: Remember DXF **Layer `"0"` inheritance rule** — in DXF, an entity inside a `BLOCK` on layer `"0"` inherits the parent `INSERT`'s layer (`resolved_layer`), while both `source_entity_layer` and `resolved_layer` should be recorded in provenance! *(Documenting DXF Layer `"0"` + `BYBLOCK` semantics is essential for accurate downstream layer filtering.)*

---

## 7. Strict Unit Normalization Policy (Approved)

Integrates directly with P2.1 `DxfUnitInfo` (`types.py` / `inspector.py`) and `UNIT_SCALE_BY_LABEL` (`designoo_contracts/errors/codes.py`):

| P2.1 `unit_status` / `$INSUNITS` | Scale Factor | Behavior Without `confirmed_unit_override` | Behavior With Explicit `confirmed_unit_override` (`"mm" \| "cm" \| "m" \| "inches" \| "feet"`) |
| :--- | :--- | :--- | :--- |
| **`known_metric`** (`4=mm`, `5=cm`, `6=m`) | `0.001`, `0.01`, `1.0` | **Automatically normalized to meters.** `coordinate_unit = "meters"`, `unit_confirmation_required = False`, `units_confirmed = True`, `scale_applied = True`. | Uses override if explicitly provided, recording `confirmed_unit_override` & `override_source`; emits `DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED` (`info`). |
| **`known_imperial`** (`1=inches`, `2=feet`) | `0.0254`, `0.3048` | **MUST NOT produce confirmed or unconfirmed meter geometry silently!** Preserves **`"drawing_units"`** (`scale_applied = False`, `coordinate_unit = "drawing_units"`, `unit_confirmation_required = True`, `units_confirmed = False`) + aggregated `DXF_EXTRACTION_UNCONFIRMED_UNITS` (`warning`); or rejects with `DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED` when `require_confirmed_units=True`. | Normalized to `"meters"` (`0.0254` or `0.3048` or overridden scale) with `units_confirmed = True`, `scale_applied = True`, and explicit `override_source` recorded in metadata. |
| **`unitless`** (`$INSUNITS=0`) | `None` | **NEVER assume meters!** Preserves **`"drawing_units"`** (`scale_factor_to_meters = None`, `scale_applied = False`, `units_confirmed = False`) + `DXF_EXTRACTION_UNCONFIRMED_UNITS` (`warning`), or rejects when `require_confirmed_units=True` / `require_metric_scale=True`. | Applies confirmed override scale (`mm`/`cm`/`m`/`inches`/`feet`); outputs `"meters"` with `units_confirmed = True`, `scale_applied = True`, and `override_source` recorded. |
| **`missing`** (no `$INSUNITS`) | `None` | **NEVER assume meters!** Preserves **`"drawing_units"`** (`scale_applied = False`, `units_confirmed = False`) + `DXF_EXTRACTION_UNCONFIRMED_UNITS` (`warning`), or rejects under strict mode. | Same as above. |
| **`unsupported`** (e.g., `14=decimeters`) | `None` | **NEVER assume meters!** Preserves **`"drawing_units"`** (`scale_applied = False`, `units_confirmed = False`) + `DXF_EXTRACTION_UNCONFIRMED_UNITS` (`warning`), or rejects under strict mode. | Same as above. |

> **Key Safety Rules:**
> 1. Whenever `units_confirmed == False` (including unconfirmed `inches`/`feet`), P2.2 **must not** silently produce meter-based geometry—coordinates remain in unscaled `"drawing_units"` (`scale_applied = False`).
> 2. When `confirmed_unit_override` is supplied, P2.2 requires and records `unit_override_source` (e.g., `"human_confirmed"`, `"studio_default_override"`, `"api_caller"`) alongside `confirmed_unit_override` in `DxfExtractionUnits`.
> 3. If `coordinate_unit == "drawing_units"`, meter-based `max_chord_error_m` cannot be applied blindly to optional tessellation—reject tessellation unless `tessellation_tolerance_drawing_units` is explicitly provided.

---

## 8. Output Data Model and Examples (Proposed)

### 8.1 JSON Schema Trade-Off Analysis
**Recommendation: Do NOT create a new JSON Schema in `contracts/schemas/` for P2.2 at this stage.**
- **Rationale:**
  1. P2.2 is an **internal Python pipeline boundary** inside `worker-blender/designoo_dxf/` feeding future P2.3 (Geometry Interpretation) before any cross-service contract (`dss.v1.schema.json`) is emitted.
  2. `contracts/schemas/` currently governs cross-language (`TypeScript <-> Python`) boundary contracts (`DSS`, `SceneManifest`, `DesignAlternative`, `AssetMetadata`, `MaterialRegistry`). TypeScript has no DXF parser and does not consume P2.2 intermediate primitives.
  3. Maintaining a frozen immutable Python `@dataclass(frozen=True, slots=True)` hierarchy with `.to_dict()` and `.canonical_json()` (`canonicalize_jcs`) gives strict typing, zero schema-sync overhead while P2.2/P2.3 evolve, and deterministic serialization—matching P2.1's `DxfInspectionReport` pattern.
  4. A JSON Schema can be added cleanly later only if P2.2 output is persisted as an external API/storage artifact across services.

### 8.2 Proposed Top-Level & Primitive Data Model (Python Dataclasses)
- **`DxfGeometryExtractionConfig`** (frozen dataclass): wraps `inspection_config: DxfInspectionConfig`, plus `confirmed_unit_override`, `unit_override_source`, `require_confirmed_units=False`, `require_metric_scale=False`, `max_block_depth=16`, `max_expanded_entities=500_000`, `max_minsert_instances=1_000`, `max_polyline_vertices=50_000`, `max_segments_per_curve=256`, `max_total_tessellated_points=1_000_000`, `max_chord_error_m=0.005`, `tessellation_mode="analytic_only"`, `max_sample_handles_per_diagnostic=20`, `max_unsupported_entity_records=200`, `nonzero_z_tolerance=1e-6`, `include_paperspace=False`, `max_processing_seconds=30.0`.
- **`DxfExtractionUnits`**: `detected_unit_label`, `unit_status`, `confirmed_unit_label`, `confirmed_unit_override`, `unit_override_source: str | None`, `scale_factor_to_meters`, `scale_applied: bool`, `coordinate_unit: Literal["meters", "drawing_units"]`, `unit_confirmation_required: bool`, `units_confirmed: bool`.
- **`PrimitiveProvenance`**: `primitive_id: str` (deterministic SHA-256 prefix `prim_<16hex>`), `entity_handle: str | None`, `entity_type: str`, `source_layer: str`, `resolved_layer: str`, `root_block_name: str | None`, `block_path: tuple[str, ...]`, `insert_handle_path: tuple[str, ...]`, `minsert_grid_index: tuple[int, int] | None`, `transform_summary: TransformSummary` (`is_identity`, `has_non_uniform_scale`, `is_mirrored`, `matrix44_row_major: tuple[float, ...]`), `attribs: dict[str, str]`, `source_units: str`, `diagnostic_codes: tuple[str, ...]`.
- **Primitive Union (`ExtractedPrimitive`):**
  - `ExtractedLinePrimitive` (`kind="line"`)
  - `ExtractedPolylinePrimitive` (`kind="polyline"`, `is_3d`, `is_closed`, `has_bulges`, `segments: tuple[LineSegment | ArcSegment | EllipticalArcSegment, ...]`, `elevation_m_or_du`)
  - `ExtractedArcPrimitive` (`kind="arc"`)
  - `ExtractedCirclePrimitive` (`kind="circle"`)
  - `ExtractedEllipsePrimitive` (`kind="ellipse"`)
  - `ExtractedPointPrimitive` (`kind="point"`)
- **`UnsupportedEntityRecord`**: `entity_handle: str | None`, `entity_type: str`, `category: Literal["deferred_geometry", "unsupported_geometry", "suspicious", "unsupported_polyline_mode"]`, `resolved_layer: str`, `block_path: tuple[str, ...]`, `insert_handle_path: tuple[str, ...]`, `diagnostic_code: str`, `polyline_mode: str | None = None`, `relevant_flags: tuple[str, ...] = ()`.
- **`DxfExtractionStatistics`**: `source_modelspace_entities`, `total_expanded_entities`, `extracted_primitive_count`, `counts_by_primitive_kind`, `counts_by_source_entity_type`, `max_block_depth_reached`, `skipped_annotation_counts`, `unextracted_geometry_counts`, `suspicious_entity_counts`, `skipped_xref_blocks`.
- **`DxfGeometryExtractionResult`**: `schema_tag: "designoo.dxf_geometry.v1"`, `status: Literal["ok", "ok_with_warnings", "rejected"]`, `primary_error_code: str | None`, `inspection: DxfInspectionReport`, `units: DxfExtractionUnits`, `coordinate_convention: {"handedness": "right_handed", "up_axis": "Z", "space": "WCS", "coordinate_unit": "meters" | "drawing_units"}`, `primitives: tuple[ExtractedPrimitive, ...]`, `statistics: DxfExtractionStatistics`, `unsupported_entities: tuple[UnsupportedEntityRecord, ...]`, `diagnostics: tuple[DxfDiagnostic, ...]`, `.to_dict()`, `.canonical_json()`.

### 8.3 Representative JSON Examples

#### Example 1: A `LINE` Primitive (meters, direct in modelspace)
```json
{
  "primitive_id": "prim_9a4f1c20b7e310d8",
  "kind": "line",
  "start_xyz": [0.0, 0.0, 0.0],
  "end_xyz": [4.5, 0.0, 0.0],
  "length": 4.5,
  "provenance": {
    "entity_handle": "1F4",
    "entity_type": "LINE",
    "source_layer": "A-WALL-جدار",
    "resolved_layer": "A-WALL-جدار",
    "root_block_name": null,
    "block_path": [],
    "insert_handle_path": [],
    "minsert_grid_index": null,
    "transform_summary": {
      "is_identity": true,
      "has_non_uniform_scale": false,
      "is_mirrored": false
    },
    "attribs": {},
    "source_units": "m",
    "diagnostic_codes": []
  }
}
```

#### Example 2: A Closed `LWPOLYLINE` with Straight Segments (converted from `mm` to `meters`)
```json
{
  "primitive_id": "prim_3c82e104ab9917f2",
  "kind": "polyline",
  "is_3d": false,
  "is_closed": true,
  "has_bulges": false,
  "normal_xyz": [0.0, 0.0, 1.0],
  "segments": [
    { "kind": "line", "start_xyz": [0.0, 0.0, 0.0], "end_xyz": [3.6, 0.0, 0.0] },
    { "kind": "line", "start_xyz": [3.6, 0.0, 0.0], "end_xyz": [3.6, 2.8, 0.0] },
    { "kind": "line", "start_xyz": [3.6, 2.8, 0.0], "end_xyz": [0.0, 2.8, 0.0] },
    { "kind": "line", "start_xyz": [0.0, 2.8, 0.0], "end_xyz": [0.0, 0.0, 0.0] }
  ],
  "provenance": {
    "entity_handle": "21A",
    "entity_type": "LWPOLYLINE",
    "source_layer": "A-ROOM",
    "resolved_layer": "A-ROOM",
    "root_block_name": null,
    "block_path": [],
    "insert_handle_path": [],
    "minsert_grid_index": null,
    "transform_summary": { "is_identity": true, "has_non_uniform_scale": false, "is_mirrored": false },
    "attribs": {},
    "source_units": "mm",
    "diagnostic_codes": []
  }
}
```

#### Example 3: A Bulged `LWPOLYLINE` Containing an Analytic Arc (open, CCW arc)
```json
{
  "primitive_id": "prim_77d05f8821cc4e91",
  "kind": "polyline",
  "is_3d": false,
  "is_closed": false,
  "has_bulges": true,
  "normal_xyz": [0.0, 0.0, 1.0],
  "segments": [
    { "kind": "line", "start_xyz": [0.0, 0.0, 0.0], "end_xyz": [2.0, 0.0, 0.0] },
    {
      "kind": "arc",
      "start_xyz": [2.0, 0.0, 0.0],
      "end_xyz": [3.0, 1.0, 0.0],
      "center_xyz": [2.0, 1.0, 0.0],
      "radius": 1.0,
      "normal_xyz": [0.0, 0.0, 1.0],
      "sweep_angle_deg": 90.0,
      "is_ccw": true,
      "bulge_source": 0.41421356237309503
    }
  ],
  "provenance": {
    "entity_handle": "25B",
    "entity_type": "LWPOLYLINE",
    "source_layer": "A-WALL-CURVED",
    "resolved_layer": "A-WALL-CURVED",
    "root_block_name": null,
    "block_path": [],
    "insert_handle_path": [],
    "minsert_grid_index": null,
    "transform_summary": { "is_identity": true, "has_non_uniform_scale": false, "is_mirrored": false },
    "attribs": {},
    "source_units": "m",
    "diagnostic_codes": []
  }
}
```

#### Example 4: A Transformed `INSERT` Instance (mirrored door swing arc inside nested block)
```json
{
  "primitive_id": "prim_e1904b77a3f5082d",
  "kind": "arc",
  "center_xyz": [2.4, 0.0, 0.0],
  "radius": 0.9,
  "start_angle_deg": 90.0,
  "end_angle_deg": 180.0,
  "start_xyz": [2.4, 0.9, 0.0],
  "end_xyz": [1.5, 0.0, 0.0],
  "normal_xyz": [0.0, 0.0, 1.0],
  "is_ccw": true,
  "provenance": {
    "entity_handle": "302",
    "entity_type": "ARC",
    "source_layer": "0",
    "resolved_layer": "A-DOOR",
    "root_block_name": "UNIT_A",
    "block_path": ["UNIT_A", "DOOR_90"],
    "insert_handle_path": ["110", "2C4"],
    "minsert_grid_index": null,
    "transform_summary": {
      "is_identity": false,
      "has_non_uniform_scale": false,
      "is_mirrored": true
    },
    "attribs": { "DOOR_TAG": "D-01" },
    "source_units": "m",
    "diagnostic_codes": []
  }
}
```

#### Example 5: Aggregated Unsupported Entity Reporting with Bounded Sample Handles (`3DSOLID` in modelspace)
```json
{
  "unsupported_entities": [
    {
      "entity_handle": "418",
      "entity_type": "3DSOLID",
      "category": "unsupported_geometry",
      "resolved_layer": "A-3D-STAIR",
      "block_path": [],
      "insert_handle_path": [],
      "diagnostic_code": "DXF_EXTRACTION_UNSUPPORTED_ENTITIES"
    }
  ],
  "diagnostics": [
    {
      "code": "DXF_EXTRACTION_UNSUPPORTED_ENTITIES",
      "severity": "warning",
      "message": "Skipped 3 unsupported geometry entity/entities of type 3DSOLID (sample handles: 418, 419, 41A)",
      "details": {
        "category": "unsupported_geometry",
        "count": 3,
        "entity_type": "3DSOLID",
        "sample_handles": ["418", "419", "41A"],
        "truncated": false
      }
    }
  ]
}
```

---

## 9. Determinism and Provenance Strategy (Proposed)

1. **No Memory Addresses or Set Iteration:** Never use `id()`, `hash()` (salted across Python processes), or unordered `set` iteration in outputs or IDs.
2. **Deterministic `primitive_id`:**
   - Derived via `sha256_hex(canonicalize_jcs({...}))[:16]` prefixed with `"prim_"` over:
     - `file_sha256` (or stable local lineage tuple), `insert_handle_path`, `minsert_grid_index`, `entity_handle`, `entity_type`, `source_order_index` (in case handles are absent/duplicated in malformed/virtual contexts).
   - Identical inputs always produce identical `primitive_id`s across runs and OSes.
3. **Deterministic Primitive Ordering:**
   - Emit primitives in deterministic traversal order (modelspace order -> DFS block order -> row-major MINSERT order) and attach `extraction_index: int`, OR sort deterministically by `(resolved_layer, entity_type, insert_handle_path, entity_handle, extraction_index)`. Recommended: preserve deterministic DFS traversal order *and* verify determinism across repeated inspections; sort `unsupported_entities`, `skipped_xref_blocks`, and `diagnostics` lexicographically.
4. **Canonical Serialization:**
   - `.canonical_json()` delegates to `designoo_contracts.canonical.canonicalize_jcs(self.to_dict())` (guaranteeing UTF-16-BE key order and IEEE-754 compliant numbers).

---

## 10. Security and Resource Limits (Proposed)

Reuses P2.1's fail-closed security model (`DxfInspectionConfig` caps: `50 MiB`, `250,000` raw entities, `10,000` blocks, `5,000` layers) and adds P2.2 extraction caps:

| Limit Parameter | Default | Enforcement & Failure Mode |
| :--- | :--- | :--- |
| `max_block_depth` | `16` | Checked on every recursive `INSERT`; fails closed with `DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED` (`rejected`). |
| `max_expanded_entities` | `500_000` | Cumulative counter across modelspace + all expanded `INSERT` instances (prevents exponential block-bomb amplification like 10x10x10 nested blocks); fails closed with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`. |
| `max_minsert_instances` | `1_000` | Checked per `INSERT` before expanding `row_count * column_count`; fails closed with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`. |
| `max_polyline_vertices` | `50_000` | Checked per `LWPOLYLINE` / `POLYLINE` before building segment tuples; fails closed with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`. |
| `max_segments_per_curve` | `256` | Bounds optional curve tessellation per curve; fails closed (`DXF_EXTRACTION_TESSELLATION_LIMIT_EXCEEDED`) or clamps per strict config. |
| `max_total_tessellated_points` | `1_000_000` | Global memory cap across all optional tessellated curves; fails closed with `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`. |
| `max_processing_seconds` | `30.0` | **Operational safety limit ONLY** (checked cooperatively via `time.monotonic()` in outer/block loops). Fails closed with `DXF_EXTRACTION_TIMEOUT` (`status="rejected"`, `primitives=()`) and **never** returns partial geometry as an accepted result. Deterministic output & resource-limit decisions must depend solely on deterministic operation counts and explicit structural limits, never elapsed wall-clock time. *(Production workers still require OS `cgroups` / `STAGE_TIMEOUT` isolation around `ezdxf.read()`.)* |

**Hard Security Invariants:** No filesystem path inputs, no `os.path` / `open()` on XREFs, no `eval`/`exec`, sanitized error messages (never leaking host paths or raw tracebacks).

---

## 11. Diagnostics Catalog & Bounded Aggregation Policy

New P2.2 diagnostics use the `DXF_EXTRACTION_*` prefix so they never collide with P2.1's `DXF_*` codes in `diagnostics.py`:

### 11.1 Bounded Diagnostic Aggregation Policy (Approved)
- **Aggregated Non-Critical Warnings & Infos:** Repetitive unsupported entities, deferred entities, skipped annotations, degenerate/malformed entity skips, non-uniform scale conversions, and non-zero Z detections **MUST be aggregated** per `(severity, code, entity_type_or_category)` rather than emitting one `DxfDiagnostic` per entity.
  - Each aggregate diagnostic carries: `code`, `severity`, `message` (identifying the entity type/category and count so `sort_diagnostics` never collapses distinct groups), and `details` containing:
    - `entity_type` or `category`
    - `count` (total affected count)
    - `sample_handles` (deterministic bounded list capped at `max_sample_handles_per_diagnostic = 20`)
    - `truncated` (`bool`: `count > max_sample_handles_per_diagnostic`)
- **Individual Critical Diagnostics Preserved:** Fatal/critical failures where identifying the exact source block/entity is required emit individual diagnostics (`DXF_EXTRACTION_CIRCULAR_BLOCK_REF`, `DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED`, `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`, `DXF_EXTRACTION_TESSELLATION_LIMIT_EXCEEDED`, `DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED`, `DXF_EXTRACTION_TIMEOUT`).

### 11.2 Fatal Error Codes (`status == "rejected"`)
- `DXF_EXTRACTION_INGESTION_FAILED` (P2.1 rejected input; `primary_error_code` preserves or wraps P2.1 cause)
- `DXF_EXTRACTION_CIRCULAR_BLOCK_REF`
- `DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED`
- `DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED`
- `DXF_EXTRACTION_TESSELLATION_LIMIT_EXCEEDED`
- `DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED` (when `require_confirmed_units=True` or `require_metric_scale=True` and input is unconfirmed/unitless/missing/imperial)
- `DXF_EXTRACTION_TIMEOUT`
- `DXF_EXTRACTION_INTERNAL_ERROR`

### 11.3 Warning Codes (`status == "ok_with_warnings"`)
- `DXF_EXTRACTION_UNCONFIRMED_UNITS`
- `DXF_EXTRACTION_DEGENERATE_GEOMETRY`
- `DXF_EXTRACTION_MALFORMED_ENTITY`
- `DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED` (e.g., `ARC`/`CIRCLE`/bulge converted to ellipse under `sx != sy`)
- `DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE` (`PolygonMesh` / `PolyFaceMesh`)
- `DXF_EXTRACTION_MISSING_BLOCK_DEF`
- `DXF_EXTRACTION_XREF_SKIPPED`
- `DXF_EXTRACTION_DEFERRED_ENTITIES` (`SPLINE`, `HATCH`, `SOLID`, and curve-fit / spline-fit `AcDb2dPolyline` / `AcDb3dPolyline`)
- `DXF_EXTRACTION_UNSUPPORTED_ENTITIES`
- `DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED`
- `DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED`

### 11.4 Info Codes
- `DXF_EXTRACTION_NONZERO_Z_DETECTED` (aggregated count + `min_z`/`max_z` + bounded sample handles when `abs(z) > nonzero_z_tolerance`)
- `DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED`
- `DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED`
- `DXF_EXTRACTION_MINSERT_EXPANDED`

---

## 12. Detailed Test Matrix (Proposed)

All real-DXF tests will build DXFs via `ezdxf.new(...)` (not mocks alone) in `worker-blender/tests/test_dxf_extraction.py`.

### 12.1 Mandatory Matrix Composition Reference Tests (Verified Before Block Expansion)
Must use known input coordinates and independently calculated expected WCS points (not relative/self-consistent assertions):
1. **Pure Translation:** Point `(1.0, 2.0, 0.0)` inside block inserted at `(10.0, 20.0, 5.0)` -> exact `(11.0, 22.0, 5.0)`.
2. **Pure Rotation:** Point `(2.0, 0.0, 0.0)` rotated `+90°` CCW -> exact `(0.0, 2.0, 0.0)`.
3. **Uniform Scaling:** Point `(2.0, -3.0, 1.0)` scaled `2.5x` -> exact `(5.0, -7.5, 2.5)`.
4. **Non-Uniform Scaling:** Point `(2.0, 3.0, 1.0)` scaled `(2.0, 0.5, 3.0)` -> exact `(4.0, 1.5, 3.0)`.
5. **Nested `INSERT` Transformations (Order-Sensitive):** Outer `INSERT` at `(10.0, 0.0, 0.0)` rotated `+90°` CCW; inner `INSERT` at `(2.0, 0.0, 0.0)` scaled `2.0x`; leaf point `(1.0, 0.0, 0.0)` -> inner maps `(1, 0, 0) -> (4, 0, 0)`, outer maps `(4, 0, 0) -> (10.0, 4.0, 0.0)` (fails loudly if matrix order is reversed!).
6. **Combined Rotation, Translation & Scaling:** `scale=(2, 3, 1)`, `rotation=45°`, `insert=(5, -2, 1)` checked against independent analytic calculation.
7. **Mirrored `INSERT` Transformations:** `xscale=-1.0, yscale=1.0`, `rotation=90°`, `insert=(3, 4, 0)` checked against independent analytic calculation.

### 12.2 Mandatory Analytic Curve Transformation Reference Tests
Must evaluate **actual sample points on the resulting extracted curve** (`P_extracted(t)`) against independently transformed source points (`M.transform(P_source(t))`) at start, quarter, midpoint, three-quarter, and end parameters—not merely checking primitive type:
1. **`ARC` under Non-Uniform Scaling (`sx=2.0, sy=0.5`):** Evaluated points on resulting `ExtractedEllipsePrimitive` match transformed source circular arc points within `1e-9`; `start_param`/`end_param` orientation preserved.
2. **`CIRCLE` under Non-Uniform Scaling (`sx=3.0, sy=1.0` + `rotation=30°`):** Resulting `ExtractedEllipsePrimitive` `major_axis_xyz`, `minor_axis_xyz`, `ratio`, `is_full_ellipse=True`, and evaluated points at `t in {0, pi/4, pi/2, pi, 3pi/2}` match transformed circle points.
3. **Bulged `LWPOLYLINE` under Non-Uniform Scaling:** Resulting `EllipticalArcSegment` endpoints, midpoint, and quarter-points match transformed source circular bulge arc points.
4. **Ellipse Axis Orientation & Param Direction:** Arbitrary `major_axis`, `ratio`, `start_param > end_param` or wrap-around `start_param..end_param`, and `extrusion` verified by evaluated curve points.
5. **Extrusion & Mirrored Curve Winding:** `ARC` & bulged `LWPOLYLINE` with `extrusion=(0, 0, -1)` and `(1, 1, 1)`, plus `xscale=-1` mirrored `INSERT`, verifying `normal_xyz`, `is_ccw`, `start_xyz`, `mid_xyz`, and `end_xyz`.

### 12.3 Full Functional, Security & Integration Matrix

| Test Area | Specific Scenarios Covered |
| :--- | :--- |
| **Single-Parse & P2.1 Integration** | `_load_and_inspect_dxf()` parses DXF bytes once; `inspect_dxf()` / `inspect_dxf_or_raise()` untouched; P2.1 rejections propagate fail-closed. |
| **Bulges & Polylines** | Straight vs `bulge > 0` (CCW) vs `bulge < 0` (CW); semicircle, closed polyline with trailing bulge, open polyline ignoring trailing bulge; ordinary `AcDb2dPolyline` & `AcDb3dPolyline` (without deferred flags) extracted normally; curve-fit & spline-fit `AcDb2dPolyline` / `AcDb3dPolyline` (`POLYLINE_CURVE_FIT_VERTICES_ADDED`, `POLYLINE_SPLINE_FIT_VERTICES_ADDED`, and curve-fit/spline-generated `VERTEX` flags) produce **zero extracted primitives** (never converted to straight segments or approximated), record `entity_handle`, `polyline_mode`, and `relevant_flags` in bounded provenance samples, and emit aggregated `DXF_EXTRACTION_DEFERRED_ENTITIES`; `PolygonMesh`/`PolyFaceMesh` skipped with warning; bounded tessellation chord error & segment cap. |
| **Nested Blocks, `ATTRIB` & `MINSERT`** | 3-level nested blocks, 20x repeated sibling blocks succeeding, DXF Layer `"0"` inheritance, `ATTRIB` tag capture, `MINSERT` grid expansion. |
| **Cycles & Deterministic Caps** | Direct `A -> A` and indirect `A -> B -> C -> A` circular blocks (`DXF_EXTRACTION_CIRCULAR_BLOCK_REF`); `max_block_depth`; exponential block-bomb (`max_expanded_entities`); `max_polyline_vertices`; `max_processing_seconds` failing closed with `primitives=()`. |
| **Strict Unit Confirmation** | `mm`/`cm`/`m` auto-scaled to `"meters"` (`units_confirmed=True`); `inches`/`feet` kept in `"drawing_units"` (`scale_applied=False`, `units_confirmed=False`) until `confirmed_unit_override` is passed; `unitless`/`missing`/`unsupported` never assume meters; `unit_override_source` recorded. |
| **Non-Zero Z & Deferred Entities** | Non-zero Z preserved untouched + aggregated `DXF_EXTRACTION_NONZERO_Z_DETECTED`; `SPLINE`/`HATCH`/`SOLID`/curve-fit & spline-fit `POLYLINE`/`3DSOLID`/`OLE2FRAME` produce no primitives, aggregate with bounded `sample_handles` (`<= 20`), and are never approximated. |
| **Determinism & Arabic/Unicode** | Repeated runs yield byte-identical `canonical_json()`; real `ezdxf` R2018 UTF-8 & R2000 `ANSI_1256` DXFs with Arabic layers (`A-WALL-جدار`), Arabic block names (`باب_90`), and Arabic `ATTRIB` values (`"غرفة معيشة"`). |

---

## 13. Proposed Implementation File Structure

All P2.2 source files remain strictly inside `worker-blender/designoo_dxf/`:

```text
worker-blender/
  designoo_dxf/
    __init__.py          # (Later) re-export P2.2 public symbols
    diagnostics.py       # (Later) add DXF_EXTRACTION_* catalogs + aggregate helper
    input_guard.py       # Unchanged (reused as-is)
    inspector.py         # (Later) extract internal _load_and_inspect_dxf(); public inspect_dxf() unchanged
    types.py             # P2.1 types unchanged
    extraction_types.py  # [NEW in P2.2] Config, Units, Provenance, Primitive dataclasses, Result
    transforms.py        # [NEW in P2.2] OCS/WCS, Matrix44.chain, uniform/non-uniform curve mapping
    extractor.py         # [NEW in P2.2] extract_dxf_geometry(), extract_dxf_geometry_or_raise(), bounded DFS
  tests/
    test_dxf_ingestion.py   # Existing P2.1 tests (preserved)
    test_dxf_extraction.py  # [NEW in P2.2] Matrix/curve reference tests + real-ezdxf + boundary tests
docs/
  DXF_INGESTION_P2_1.md           # Preserved
  DXF_GEOMETRY_EXTRACTION_P2_2.md # [THIS SPEC]
```

---

## 14. Dependencies and `ezdxf` API Choices

- **Dependencies:** Zero new dependencies needed. Uses existing `ezdxf>=1.3.0,<2.0.0` in `worker-blender/pyproject.toml` and Python 3.11+ stdlib (`math`, `time`, `dataclasses`, `typing`).
- **Chosen `ezdxf` APIs:**
  - `ezdxf.math.OCS(extrusion)` (`to_wcs()`, `matrix`, `ux`, `uy`, `uz`) for exact Arbitrary Axis Algorithm OCS->WCS transforms.
  - `ezdxf.math.Matrix44` (`Matrix44.chain(...)`, `transform()`, `transform_direction()`) and `insert.matrix44()` using verified row-vector composition.
  - `ezdxf.math.bulge_to_arc(start_2d, end_2d, bulge)` for analytic `LWPOLYLINE` / 2D `POLYLINE` arc recovery.
  - `polyline.get_mode()` (`"AcDb2dPolyline"`, `"AcDb3dPolyline"`, `"AcDbPolygonMesh"`, `"AcDbPolyFaceMesh"`).
  - `lwpolyline.get_points(format="xyseb")` and `lwpolyline.closed`.
  - `ellipse.construction_tool()` / `arc.to_ellipse()` (when promoting non-uniformly scaled circular arcs/circles to ellipses) + `ConstructionEllipse.flattening()` for bounded optional tessellation.
  - **Avoided APIs:** `insert.virtual_entities()` & `disassemble.recursive_decompose()` (drop handles/block path provenance or mask `NonUniformScalingError`/caps); `ezdxf.addons` XREF loaders.

---

## 15. Risks and Remaining Open Questions

1. **Live `ezdxf` Matrix & Curve Reference Verification (Mandatory First Coding Step):**
   - Because `ezdxf` is not installed in the current AI Studio container, `Matrix44.chain(child, parent)` / `OCS.matrix` composition and non-uniform `Arc`/`Circle`/bulge-to-`Ellipse` parameter/point alignment must be verified against live `ezdxf 1.4.5` reference tests (§12.1 & §12.2) as the very first step of P2.2 implementation.
2. **Container Python Environment (`ezdxf` & `pytest` Missing):**
   - Verification of P2.2 real-`ezdxf` tests requires either installing `worker-blender` Python dependencies (`ezdxf`, `pytest`) in the dev container or running verification in your Python 3.13 + `ezdxf 1.4.5` environment.
3. **Aggregate Sample Cap Defaults:**
   - Spec proposes `max_sample_handles_per_diagnostic = 20` and `max_unsupported_entity_records = 200` to keep `DxfGeometryExtractionResult` bounded on 250k-entity files; confirm whether those exact cap sizes fit downstream studio UI needs.

---

## 16. Acceptance Criteria for P2.2 Implementation

P2.2 will be considered complete only when all of the following pass:
1. **Clean Separation & Single Parse:** `designoo_contracts/`, `contracts/schemas/`, and public `inspect_dxf()` / `inspect_dxf_or_raise()` signatures remain intact; `_load_and_inspect_dxf()` parses the DXF once; no wall/room/door/DSS/Blender logic exists in `designoo_dxf`.
2. **Verified Matrix & Curve Reference Tests:** All 7 `Matrix44` composition tests (§12.1) and all 5 analytic curve point-evaluation tests (§12.2) pass against live `ezdxf`.
3. **Full Entity & Transform Support:** `LINE`, `LWPOLYLINE`, `POLYLINE` (2D/3D), `ARC`, `CIRCLE`, `ELLIPSE`, `POINT`, and bounded recursive `INSERT`/`BLOCK` extraction pass all tests across arbitrary OCS extrusions, bulges, mirroring, uniform scaling, and non-uniform scaling.
4. **Strict Units, Non-Zero Z & Bounded Aggregation:** Unconfirmed `inches`/`feet`/`unitless`/`missing`/`unsupported` inputs remain in `"drawing_units"` without assuming meters; non-zero Z is preserved and flagged via `DXF_EXTRACTION_NONZERO_Z_DETECTED`; deferred/unsupported entities emit bounded aggregated diagnostics without approximation.
5. **Fail-Closed Security, Determinism & Timeout Safety:** Circular blocks, depth/entity/vertex limits, XREFs, non-finite coords, and operational timeout all fail closed cleanly (`primitives=()` on timeout); repeated runs produce byte-identical `canonical_json()` with Arabic/Unicode preservation.
6. **Passing Verification:** All existing Phase 1–5 TS (`49/49`), Python `designoo_contracts` (`143/143` parity), P2.1 ingestion tests, and new P2.2 real-`ezdxf` tests pass with zero failures.

