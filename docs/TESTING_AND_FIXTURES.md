# DESIGNOO — Testing & Fixtures Guide (Phases 1–5)

## 1. Overview & Purpose

This document describes the reusable fixture libraries, verification suites, coverage mapping, cross-language parity harness, and Phase 1–5 scope boundaries for the DESIGNOO contract and semantic validation codebase across **Phases 1 through 5**.

---

## 2. Repository Test & Fixture Layout

### 2.1 Contract Modules & Test Suites (`tests/contracts/`)

| File | Scope | Phase |
| :--- | :--- | :--- |
| `tests/contracts/validator.ts` | Core contract types, 35 canonical `ErrorCode` constants, AJV 2020 validators, RFC 8785 JCS, UUIDv5 `deriveManifestId`, `computeWallCornerCap`, public validator/converter re-exports | Phase 1 (+ Phase 2/3 re-exports) |
| `tests/contracts/dss-semantics.ts` | DSS polygon geometry/hole containment, `SEM-01`..`SEM-07`, `SEM-03B`, `SEM-10`..`SEM-13`, `validateDssSemantics`, `validateDssOpeningPlacement` | Phase 2 |
| `tests/contracts/corner-clustering.ts` | Floor-partitioned deterministic spatial-grid + Union-Find wall corner clustering (`0.010 m` proximity, `0.020 m` max diameter, same-floor Z-overlap check) | Phase 2 |
| `tests/contracts/manifest-semantics.ts` | `validateExpectedJobContext`, `validateManifestSemanticsImpl` (`SEM-01`..`SEM-15`), registry/approval precedence, `convertDssToSceneManifestImpl` | Phase 3 |
| `tests/contracts/contracts.test.ts` | Phase 1 schema, decision (`D-1`..`D-8`), RFC 8785, UUIDv5, and corner-cap tests | Phase 1 |
| `tests/contracts/phase2-dss-corner.test.ts` | Phase 2 DSS semantic & corner clustering tests | Phase 2 |
| `tests/contracts/phase3-manifest-conversion.test.ts` | Phase 3 manifest semantics, `ExpectedJobContext`, precedence & hardened conversion tests | Phase 3 |
| `tests/contracts/phase4-fixture-helpers.ts` | Strictly typed bundle loaders (`loadValidScenarioBundle`, `loadValidCatalogRegistries`) and deterministic mutation engine (`applyMutationOps`) | Phase 4 |
| `tests/contracts/phase4-fixtures.test.ts` | Phase 4 bundle integrity, invalid catalog runners, cross-phase regressions, determinism/permutation invariance, immutability, and boundary/`NaN` edge tests | Phase 4 |
| `tests/contracts/parity_eval.ts` | Batch stdin/stdout TypeScript contract evaluator invoked by the Phase 5 Python ↔ TypeScript parity harness | Phase 5 |
| `worker-blender/designoo_contracts/` | Modular Python package mirroring TypeScript contracts (`errors`, `canonical`, `validation`, `geometry`, `semantic`, `conversion`, `parity`) | Phase 5 |
| `worker-blender/tests/test_*.py` | Phase 5 `unittest`-compatible Python test suites (structural/canonical, DSS/clustering, Manifest/conversion, Phase 4 71-case shared fixtures, TS↔Python parity) plus Phase 1 `test_contracts.py` (`pytest` + `jsonschema`) | Phases 1 & 5 |

### 2.2 Fixture Libraries

1. **Legacy Phase 1–3 Baseline Fixtures (`fixtures/`):**
   - `fixtures/dss/`, `fixtures/alternatives/`, `fixtures/manifests/`, `fixtures/catalog/`, `fixtures/negative/`, and `fixtures/rfc8785_vectors.json`.
   - Retained intact for backwards compatibility with Phase 1–3 tests.
2. **Phase 4 Valid Scenario Library (`tests/fixtures/valid/`):**
   - `catalog_registry.valid.json`: 5 approved catalog materials + 3 active 6-gate commercial assets (`SOFA_MOD_001`, `TABLE_DIN_002`, `DESK_EXEC_003`).
   - `studio_simple_m/`: Non-mock (`ezdxf`, `m` units / `insunits: 6`) simple studio with sliding door (`hinge_side: "none"`), fixed window, empty `columns: []`, empty `interior_lights: []`, 1 asset placement, 3 cameras.
   - `apartment_multiroom_mm/`: Multi-room (`ezdxf`, `mm` units / `insunits: 4`) apartment with T-junctions, 3-4-5 chamfer wall hosting `win_chamfer_01`, `double` entry door (`hinge_side: "both"`), structural shaft hole (`hole_polygons_xy`), `mep_zones`, rectangular & circular columns, and mixed `.blend`/`.glb` placements.
   - `duplex_multifloor_negative_elev/`: 3-floor stacked duplex (`ezdxf`, `cm` units / `insunits: 5`) with `floor_basement` (`-3.2 m`), `floor_ground` (`0.0 m`), and `floor_upper` (`3.15 m`) sharing coincident `[0, 0]`–`[5, 4]` footprints, negative basement wall elevation (`-2.95 m`), floor-relative cameras across all 3 levels, and basement furniture placement.
   - `tolerance_boundaries/`: Exact `0.010 m` corner clustering proximity, exact `SEM-03` (`d_perp = 0.020 m`, `|s_rep - s_proj| = 0.020 m`, flush start `s = 0`), exact `SEM-01` area/perimeter bounds (`max(0.05, 0.01 * computed)`), empty placements, schema-valid D-3 (`alternative_infeasible.json`) and D-6 (`alternative_unsupported_corridor.json`) rejection artifacts, plus `dev` draft variant (`alternative_draft.json` + `manifest_dev_minimal.json` with 1 camera at exact lower Z `0.300`).
   - Every valid `alternative.json` and `manifest.json` carries exact raw disk-byte SHA-256 digests (`dss_sha256`, `alternative_sha256`) and derived UUIDv5 `manifest_id` matching disk artifacts without runtime patching.
3. **Phase 4 Invalid Fixture Catalogs (`tests/fixtures/invalid/`):**
   - `structural_schema_cases.json` (**16 cases**): Missing properties, extra fields (`additionalProperties: false`), type mismatches, malformed UUIDs, unsupported schema versions, invalid enums, and D-2/D-3/D-4/D-5/D-6 schema conditionals.
   - `dss_semantic_cases.json` (**19 cases**): Violations for `SEM-01`, `SEM-02`, `SEM-03`, `SEM-03B`, `SEM-04`, `SEM-06`, `SEM-07`, `SEM-10`, `SEM-12`, and `SEM-13`.
   - `manifest_semantic_cases.json` (**15 cases**): Violations for `SEM-06`, `SEM-08`, `SEM-09`, `SEM-10`, `SEM-14`, and `SEM-15`.
   - `asset_and_approval_cases.json` (**13 cases**): Missing registries (`ASSET_REGISTRY_UNREACHABLE`), missing asset (`ASSET_NOT_FOUND`), `ASSET_INACTIVE` precedence over unapproved, revoked assets/materials (`ASSET_NOT_COMMERCIAL_APPROVED`), SKU/storage-key registry drift, and alternative approval/feasibility/MVP room-status rejections (`ALTERNATIVE_NOT_APPROVED`, `LAYOUT_RULE_VALIDATION_FAILED`, `LAYOUT_INTEGRITY_MISMATCH`).
   - `expected_job_context_cases.json` (**8 cases**): Missing context in `pilot`, extra fields, malformed UUID, bad `dss_schema_version`, mismatch in `dev`, authoritative DSS/Alternative tenant mismatches, and fail-closed early halt before downstream asset checks (`FORBIDDEN_TENANT_ACCESS`).

---

## 3. Running Verification Commands

Execute from the repository root:

```bash
# Run full TypeScript contract & fixture verification suite (Phases 1–4)
npm test

# Run strict TypeScript typecheck across all source, parity_eval.ts, and tests
npm run lint

# Verify Vite production build
npm run build

# Verify Python byte-compilation, Phase 5 unittest suites, and 140-check TS <-> Python parity
python3 -m compileall -q worker-blender/designoo_contracts worker-blender/tests
PYTHONPATH=worker-blender python3 -m unittest \
  worker-blender/tests/test_structural_and_canonical.py \
  worker-blender/tests/test_dss_and_clustering.py \
  worker-blender/tests/test_manifest_and_conversion.py \
  worker-blender/tests/test_phase4_shared_fixtures.py \
  worker-blender/tests/test_cross_language_parity.py -v
PYTHONPATH=worker-blender python3 -m designoo_contracts.parity.run_parity
```

> **Optional Dev-Dependencies Note:** `worker-blender/tests/test_contracts.py` (Phase 1) uses third-party `pytest`, `jsonschema`, `referencing`, and `rfc3339-validator` declared in `worker-blender/pyproject.toml`. In stdlib-only Python environments without those packages installed, `test_contracts.py` is skipped while the five `unittest` suites above execute 100% of Phase 1–5 coverage using `designoo_contracts.validation.Draft202012SchemaValidator` (which has zero runtime external dependencies). Once `pip install -e ".[dev]"` is installed inside `worker-blender/`, `pytest` executes all suites including `test_contracts.py`.

---

## 4. Semantic & Contract Coverage Matrix

| Rule / Decision | Covered Scenarios / Cases | Verification Suites |
| :--- | :--- | :--- |
| **`D-1`..`D-8` Schema Conditionals** | `STRUCT-07`, `STRUCT-08`, `STRUCT-13`, `STRUCT-14`, `STRUCT-15`, `ALT-10`, `ASSET-04`, `duplex_multifloor_negative_elev` | `contracts.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-01` (Rooms/Holes/Net Area)** | `DSS-SEM01-*` (5 cases), `tolerance_boundaries`, `apartment_multiroom_mm` | `phase2-dss-corner.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-02` (Walls & Clustering)** | `DSS-SEM02-*` (3 cases), `duplex_multifloor_negative_elev` floor isolation, `0.010 m` vs `0.010001 m` gap, `NaN` guards | `phase2-dss-corner.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-03` & `SEM-03B` (Openings)** | `DSS-SEM03-*` (3 cases), `DSS-SEM03B-closed-polyline-host`, `apartment_multiroom_mm` 3-4-5 chamfer wall, `tolerance_boundaries` (`0.020 m`, `s=0`) | `phase2-dss-corner.test.ts`, `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-04` (Vertical Bounds & Elevations)** | `DSS-SEM04-wall-below-negative-basement-floor`, `duplex_multifloor_negative_elev`, runtime `NaN` floor elevation | `phase2-dss-corner.test.ts`, `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-05` (Columns Exclusivity)** | `apartment_multiroom_mm` (`col_rect_01`, `col_circ_01`), explicit DSS & Manifest semantic `SEM-05` fallback test | `contracts.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-06` (Referential Integrity)** | `DSS-SEM06-*` (2 cases), `MAN-SEM06-*` (2 cases), `ASSET-03-asset-not-found` | `phase2-dss-corner.test.ts`, `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-07` (Confirmation & Units Parity)** | `DSS-SEM07-unconfirmed-units-in-pilot`, `mm`/`cm`/`m` scale parity across valid bundles | `phase2-dss-corner.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-08` (DSS-to-Manifest Parity)** | `MAN-SEM08-*` (3 cases), exact canonical conversion parity across all 4 valid bundles | `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-09` (Cameras & Floor-Relative Z)** | `MAN-SEM09-*` (6 cases), `manifest_dev_minimal.json`, exact `[-2.9, -0.5]` basement Z & `[0.3, 2.9]` ground Z | `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-10` (Env Safety & Asset Trust)** | `DSS-SEM10-mock-element-in-production`, `MAN-SEM10-path-traversal-model-storage-key`, `ASSET-01`..`ASSET-09` | `phase2-dss-corner.test.ts`, `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-11` (Confirmation Precedence)** | Cross-doc `original_confirmation_status` parity & per-value confirmed audit integrity | `phase2-dss-corner.test.ts`, `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-12` (Metrics & Monotonic Timestamps)** | `DSS-SEM12-non-monotonic-confirmation-timestamp` | `phase2-dss-corner.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-13` (Wall BBox `[0, 0]` Origin)** | `DSS-SEM13-wall-bbox-not-anchored-at-origin` | `phase2-dss-corner.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-14` (`ExpectedJobContext` & Authoritative DSS)** | `CTX-01`..`CTX-08`, `MAN-SEM14-dss-hash-mismatch` | `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |
| **`SEM-15` (Alternative Trust & Placements Parity)** | `ALT-10`..`ALT-13`, `MAN-SEM15-alt-hash-mismatch` | `phase3-manifest-conversion.test.ts`, `phase4-fixtures.test.ts` |

---

## 5. Phase 5 Completion & Part 2 Deferred Scope

- **Phase 1–5 Completed:** JSON Schemas, TypeScript contracts/validators/clustering/conversion, shared valid/invalid fixture catalogs (`tests/fixtures/`), Python contract/validation/clustering/conversion package (`worker-blender/designoo_contracts/`), Python test suites, and automated cross-language TypeScript ↔ Python parity (`140/140` checks).
- **Deferred to Part 2 (Runtime & Platform Infrastructure):**
  - Live DXF binary/ASCII parsing & geometry extraction (`ezdxf`).
  - PostgreSQL persistence, job leasing, transactional outbox, or worker heartbeat locks.
  - S3 / MinIO object storage downloads, uploads, or presigned URL delivery.
  - mTLS worker authentication and live Asset / Material Registry microservices.
  - Blender headless runtime boolean wall/opening cuts, UV/material binding, lighting setup, and Cycles/Eevee image rendering or FBX/GLB export.
