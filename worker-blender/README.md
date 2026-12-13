# `worker-blender` — DESIGNOO Python Contract, Validation & Parity Package (Phase 5)

This directory contains the Phase 5 Python contracts package (`designoo_contracts`) implementing 1:1 behavioral parity with the authoritative TypeScript implementation in `tests/contracts/`.

## Package Structure

- `designoo_contracts/errors/`: All 35 canonical `ERROR_CODES`, domain literals (`WorkerEnv`, `RoomType`, `MVP_PLANNER_SUPPORTED_ROOM_TYPES`, `SEMANTIC_RULE_IDS`, `UNIT_SCALE_BY_LABEL`), and `SemanticViolation`.
- `designoo_contracts/canonical/`: RFC 8785 JSON Canonicalization Scheme (`canonicalize_jcs`, `safe_canonical_jcs`), `sha256_hex`, RFC 4122 `uuidv5`, and `derive_manifest_id`.
- `designoo_contracts/validation/`: Zero-dependency Draft 2020-12 JSON Schema evaluator (`Draft202012SchemaValidator`, `create_contract_validators`, `format_schema_errors`) resolving `$id`, `$defs`, local/cross-file `$ref`, `if`/`then`/`else`, `allOf`/`anyOf`/`oneOf`/`not`, `prefixItems`/`items`/`uniqueItems`, and `format` (`uuid`, `date-time`).
- `designoo_contracts/geometry/`: 2D polygon/hole/shoelace/modulo-closure primitives, coordinate transforms, `compute_wall_corner_cap`, and deterministic spatial-grid + Union-Find wall endpoint corner clustering (`cluster_wall_endpoints`, `cluster_dss_wall_corners`).
- `designoo_contracts/semantic/`:
  - `validate_dss_semantics` & `validate_dss_opening_placement` (`SEM-01`..`SEM-07`, `SEM-03B`, `SEM-10`..`SEM-13`)
  - `validate_expected_job_context` & `validate_manifest_semantics` (`SEM-01`..`SEM-15`)
- `designoo_contracts/conversion/`: `convert_dss_to_scene_manifest` with fail-closed validation, `mep_zones` stripping, deep non-aliasing, and output schema/semantic re-validation.
- `designoo_contracts/parity/`: Cross-language TS <-> Python parity harness invoking `tests/contracts/parity_eval.ts` (`run_full_parity_suite`, `python3 -m designoo_contracts.parity.run_parity`).

## Installation & Testing

All Phase 5 modules and `test_*.py` suites run with **Python 3.11+ stdlib only** (no third-party packages required), and also work under `pytest` once `[dev]` dependencies are installed:

```bash
# Editable install with optional runtime/dev tooling (requires network/wheelhouse)
cd worker-blender && pip install -e ".[dev]"
```

From the repository root:

```bash
# Run Phase 5 Python unittest suites (stdlib-only compatible)
PYTHONPATH=worker-blender python3 -m unittest \
  worker-blender/tests/test_structural_and_canonical.py \
  worker-blender/tests/test_dss_and_clustering.py \
  worker-blender/tests/test_manifest_and_conversion.py \
  worker-blender/tests/test_phase4_shared_fixtures.py \
  worker-blender/tests/test_cross_language_parity.py -v

# Run standalone cross-language TS <-> Python parity runner
PYTHONPATH=worker-blender python3 -m designoo_contracts.parity.run_parity
```

Note: `worker-blender/tests/test_contracts.py` (Phase 1) requires third-party `pytest`, `jsonschema`, and `referencing`; run `pytest` after installing `worker-blender[dev]`.

## Part 2 / P2.1 — DXF Ingestion & File Inspection (`designoo_dxf`)

- `designoo_dxf/` (`types.py`, `diagnostics.py`, `input_guard.py`, `inspector.py`) implements untrusted DXF ingestion, bounded size/entity/layer/block checks, version & `$INSUNITS`/`$MEASUREMENT` inspection, and deterministic `DxfInspectionReport` generation using `ezdxf>=1.3.0,<2.0.0` (while keeping `designoo_contracts/` free of `ezdxf`).
- See `docs/DXF_INGESTION_P2_1.md` for full error/warning codes, unit rules, and security limitations.

```bash
# Run P2.1 DXF ingestion tests (real ezdxf integration tests skip cleanly when ezdxf is not installed)
PYTHONPATH=worker-blender python3 -m unittest worker-blender/tests/test_dxf_ingestion.py -v
```

## Scope Boundary

Geometry parsing (`P2.2`), wall/room/opening reconstruction, DSS generation, headless Blender `bpy` execution, PostgreSQL job leases/locking, S3/MinIO storage, and mTLS Asset/Material Registry clients remain deferred out of P2.1.
