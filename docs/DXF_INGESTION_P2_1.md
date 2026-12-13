# DESIGNOO — Part 2 / Phase P2.1: DXF Ingestion & File Inspection

## 1. Purpose & Phase Boundary

**P2.1 (`worker-blender/designoo_dxf/`)** establishes the fail-closed ingestion and safe inspection boundary for untrusted uploaded DXF files before architectural geometry parsing (**P2.2**) or DSS generation.

### Strictly Included in P2.1
- Untrusted input validation (`DxfInput`, `bytes`/`bytearray`/`memoryview`, or bounded binary streams).
- Filename sanitization and rejection of arbitrary host filesystem paths.
- Configurable size, entity, layer, and block resource limits.
- Preflight framing checks (non-DXF magic signatures, binary DXF distinction, truncated `EOF` check, header `$ACADVER` / `$INSUNITS` / `$MEASUREMENT` pre-scan).
- `ezdxf`-backed document inspection (layers, block definitions, modelspace/paperspace entity counts, unsupported/suspicious entities, external XREF warning).
- Deterministic, immutable `DxfInspectionReport` and canonical JSON output (`canonicalize_jcs`).

### Explicitly Excluded (Deferred to P2.2+)
- Wall centerline or closed-polyline reconstruction.
- Room polygon / hole extraction or area calculation.
- Door/window opening detection or host-wall projection.
- Corner clustering or DSS document generation.
- Scene Manifest construction or Blender `bpy` execution.

---

## 2. Package Architecture (`worker-blender/designoo_dxf/`)

| Module | Responsibility |
| :--- | :--- |
| `diagnostics.py` | Stable P2.1 error, warning, and info code catalogs (`DXF_INGESTION_ERROR_CODES`, `DXF_INGESTION_WARNING_CODES`, `DXF_INGESTION_INFO_CODES`), `DxfDiagnostic`, and deterministic ordering/deduplication (`sort_diagnostics`). |
| `types.py` | Immutable `DxfInput`, `DxfInspectionConfig`, version/unit/layer/block/paperspace records, and `DxfInspectionReport` (`to_dict()`, `canonical_json()`). |
| `input_guard.py` | `sanitize_original_filename`, bounded stream reader (`read_dxf_input`), magic-signature & encoding checks, truncation detection, and bounded ASCII DXF header preflight (`preflight_dxf_bytes`). |
| `inspector.py` | `inspect_dxf` and `inspect_dxf_or_raise` wrapping `ezdxf` in-memory parsing (`io.StringIO`), resource-cap enforcement, unit/version interpretation, and sanitized failure handling. |

`designoo_contracts/` remains completely decoupled from `ezdxf` and all runtime worker dependencies.

---

## 3. Supported DXF Formats, Versions & Units

### Format & Versions (`$ACADVER`)
- **Supported ASCII DXF Releases (default)**:
  - `AC1015` (AutoCAD 2000), `AC1018` (AutoCAD 2004), `AC1021` (AutoCAD 2007), `AC1024` (AutoCAD 2010), `AC1027` (AutoCAD 2013), `AC1032` (AutoCAD 2018+).
- **Legacy Releases (accepted with `DXF_LEGACY_VERSION` warning)**:
  - `AC1009` (R11/R12), `AC1012` (R13), `AC1014` (R14).
- **Binary DXF**:
  - Detected explicitly via `AutoCAD Binary DXF` header and rejected in P2.1 with `DXF_UNSUPPORTED_BINARY_FORMAT` (distinct from invalid non-DXF data `DXF_INVALID_FORMAT`).
- **Missing / Unsupported / Malformed `$ACADVER`**:
  - Rejected with `DXF_UNSUPPORTED_VERSION`.

### Units (`$INSUNITS` & `$MEASUREMENT`)
Matches downstream `dss.v1.schema.json` unit semantics without guessing unknown units:
- `$INSUNITS=4` (`mm`, `0.001` m), `5` (`cm`, `0.01` m), `6` (`m`, `1.0` m) -> `unit_status="known_metric"`, `unit_confirmation_required=False`.
- `$INSUNITS=1` (`inches`, `0.0254` m), `2` (`feet`, `0.3048` m) -> `unit_status="known_imperial"`, `unit_confirmation_required=True` (downstream DSS requires human unit confirmation to metric).
- `$INSUNITS=0` -> `detected_unit_label="unitless"`, `unit_status="unitless"`, `unit_confirmation_required=True` (`DXF_UNITLESS` warning).
- Missing `$INSUNITS` -> `detected_unit_label="missing"`, `unit_status="missing"`, `unit_confirmation_required=True` (`DXF_MISSING_UNITS` warning).
- Other integer codes (e.g., `14` decimeters) -> `detected_unit_label="unsupported"`, `unit_status="unsupported"`, `unit_confirmation_required=True` (`DXF_UNSUPPORTED_UNITS` warning).
- Metric `$INSUNITS` paired with `$MEASUREMENT=0` (or imperial with `$MEASUREMENT=1`) emits `DXF_MEASUREMENT_UNITS_CONFLICT`.

---

## 4. Resource Limits & Security Posture

Default `DxfInspectionConfig` caps:
- `max_file_size_bytes = 52_428_800` (50 MiB), enforced during streaming reads before full buffering.
- `max_entities = 250_000` (cumulative across modelspace, user block definitions, and paperspace).
- `max_blocks = 10_000`.
- `max_layers = 5_000`.

### Protections Implemented
- Rejects raw host file path inputs (`str`/`Path`); accepts only bytes-like payloads or readable binary streams.
- Rejects filenames with `/`, `\`, `..`, Windows drive prefixes, leading `.`, NUL/control bytes, or length `> 255`.
- Reads ASCII DXF in memory via `io.StringIO` (`ezdxf.read`) without temporary disk files, external XREF resolution, or embedded script execution.
- Sanitizes parser/unexpected exceptions so stack traces and internal host paths are never exposed in `DxfInspectionReport`.
- Never modifies or auto-repairs source bytes.

### Residual Operational Risks
- Python-level `ezdxf.read(...)` executes in-process CPU/memory allocation up to `max_file_size_bytes`; an adversarial crafted ASCII DXF smaller than 50 MiB could still trigger high transient memory or CPU usage inside `ezdxf` before entity iteration limits trigger. **Production worker deployments MUST still run DXF parsing inside memory-limited (`cgroups`/container limit), time-bounded (`STAGE_TIMEOUT`), network-isolated non-root worker sandboxes.**

---

## 5. Error & Warning Codes

### Fatal Error Codes (`status == "rejected"`)
- `DXF_EMPTY_FILE`
- `DXF_FILE_TOO_LARGE`
- `DXF_UNSAFE_FILENAME`
- `DXF_INVALID_INPUT_TYPE`
- `DXF_INVALID_FORMAT`
- `DXF_UNSUPPORTED_BINARY_FORMAT`
- `DXF_TRUNCATED_FILE`
- `DXF_UNSUPPORTED_VERSION`
- `DXF_RESOURCE_LIMIT_EXCEEDED`
- `DXF_PARSER_UNAVAILABLE` (returned when runtime `ezdxf` dependency is not installed)
- `DXF_INSPECTION_ERROR`

### Non-Fatal Warning & Info Codes
- Warnings: `DXF_LEGACY_VERSION`, `DXF_MISSING_UNITS`, `DXF_UNITLESS`, `DXF_UNSUPPORTED_UNITS`, `DXF_MEASUREMENT_UNITS_CONFLICT`, `DXF_EMPTY_DRAWING`, `DXF_NO_ARCHITECTURAL_LAYER_HINTS`, `DXF_UNSUPPORTED_ENTITIES`, `DXF_SUSPICIOUS_ENTITIES`, `DXF_EXTERNAL_XREF_DETECTED`.
- Informational: `DXF_BLOCKS_PRESENT`, `DXF_PAPERSPACE_PRESENT`.

*(Missing architectural layer hints only emit a configurable warning—layer conventions vary across studios and are never a hard failure.)*

---

## 6. Installation & Running Tests

`ezdxf>=1.3.0,<2.0.0` is declared in `worker-blender/pyproject.toml`:

```bash
cd worker-blender && pip install -e ".[dev]"
```

Run P2.1 tests from the repository root:

```bash
PYTHONPATH=worker-blender python3 -m unittest worker-blender/tests/test_dxf_ingestion.py -v
```

In stdlib-only environments without `ezdxf` installed, `TestDxfInputBoundaryStdlib` executes input validation, preflight, security, resource-cap, and adapter contract checks, while `TestDxfInspectionWithEzdxf` skips cleanly with explicit `Requires runtime dependency 'ezdxf'` status.
