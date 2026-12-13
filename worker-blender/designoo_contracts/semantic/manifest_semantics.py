from __future__ import annotations

import re
from typing import Any, Callable, Sequence

from designoo_contracts.canonical.jcs import derive_manifest_id, safe_canonical_jcs
from designoo_contracts.errors.codes import (
    MVP_PLANNER_SUPPORTED_ROOM_TYPES,
    UNIT_SCALE_BY_LABEL,
    SemanticViolation,
    assert_valid_worker_env,
)
from designoo_contracts.geometry.corner_clustering import cluster_wall_endpoints
from designoo_contracts.geometry.polygons import (
    EPSILON,
    GEOM_EPS,
    MIN_HOLE_AREA_SQM,
    MIN_POLYLINE_WALL_AREA_SQM,
    MIN_ROOM_AREA_SQM,
    MIN_WALL_LENGTH_M,
    dist_2d,
    is_closed_ring_valid,
    is_finite_number,
    is_finite_point_2d,
    is_finite_point_3d,
    is_polygon_strictly_inside,
    point_in_polygon_2d,
    point_on_polygon_boundary,
    polygon_area_shoelace,
    polygon_perimeter,
    polygons_overlap_or_touch,
)
from designoo_contracts.semantic.dss_semantics import (
    is_confirmed_boundary_valid,
    is_confirmed_swing_valid,
    is_confirmed_value_valid,
    is_non_empty_string,
    validate_dss_opening_placement,
    validate_dss_semantics,
)

UUID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.IGNORECASE)
SHA256_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")
MODEL_STORAGE_KEY_RE = re.compile(r"\Aassets/[a-zA-Z0-9_\-]+(?:/[a-zA-Z0-9_\-]+)*\.(blend|glb)\Z")
TEXTURE_STORAGE_KEY_RE = re.compile(r"\Atextures/[a-zA-Z0-9_\-]+(?:/[a-zA-Z0-9_\-]+)*\.(png|jpg|jpeg|webp)\Z")

EXPECTED_JOB_CONTEXT_KEYS = (
    "organization_id",
    "project_id",
    "version_id",
    "alternative_id",
    "dss_id",
    "dss_schema_version",
)
_UNSET = object()


def _is_uuid(val: Any) -> bool:
    return isinstance(val, str) and bool(UUID_RE.match(val))


def _has_path_traversal_or_external_scheme(key: str) -> bool:
    return ".." in key or "://" in key or "\\" in key or key.startswith("/")


def _is_valid_model_storage_key(key: Any) -> bool:
    return isinstance(key, str) and not _has_path_traversal_or_external_scheme(key) and bool(MODEL_STORAGE_KEY_RE.match(key))


def _is_valid_texture_storage_key(key: Any) -> bool:
    return isinstance(key, str) and not _has_path_traversal_or_external_scheme(key) and bool(TEXTURE_STORAGE_KEY_RE.match(key))


def _project_fields_with_optional(src: dict[str, Any], required_keys: Sequence[str], optional_keys: Sequence[str] = ()) -> dict[str, Any]:
    out = {k: src.get(k) for k in required_keys}
    for k in optional_keys:
        if k in src:
            out[k] = src[k]
    return out


def validate_expected_job_context(
    expected: Any,
    *,
    require_present: bool = False,
    label: str = "expectedJobContext",
) -> list[SemanticViolation]:
    if expected is None:
        if not require_present:
            return []
        return [
            SemanticViolation(
                rule_id="SEM-14",
                error_code="FORBIDDEN_TENANT_ACCESS",
                message=f"{label} is required",
            )
        ]

    if not isinstance(expected, dict):
        return [
            SemanticViolation(
                rule_id="SEM-14",
                error_code="FORBIDDEN_TENANT_ACCESS",
                message=f"{label} must be a JSON object",
            )
        ]

    violations: list[SemanticViolation] = []
    allowed_keys = set(EXPECTED_JOB_CONTEXT_KEYS)
    for k in expected.keys():
        if k not in allowed_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-14",
                    error_code="FORBIDDEN_TENANT_ACCESS",
                    message=f"{label} contains unexpected property '{k}'",
                )
            )

    for field in ("organization_id", "project_id", "version_id", "alternative_id", "dss_id"):
        val = expected.get(field)
        if not _is_uuid(val):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-14",
                    error_code="FORBIDDEN_TENANT_ACCESS",
                    message=f"{label}.{field} must be a valid UUID (got {val})",
                )
            )

    if expected.get("dss_schema_version") != "1.0.0":
        violations.append(
            SemanticViolation(
                rule_id="SEM-14",
                error_code="FORBIDDEN_TENANT_ACCESS",
                message=f"{label}.dss_schema_version must equal '1.0.0' (got {expected.get('dss_schema_version')})",
            )
        )

    return violations


def _validate_unique_ids_and_index(
    items: Sequence[dict[str, Any]],
    get_id: Callable[[dict[str, Any]], Any],
    entity_label: str,
    violations: list[SemanticViolation],
    rule_id: str = "SEM-06",
) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        item_id = get_id(item)
        if not is_non_empty_string(item_id):
            violations.append(
                SemanticViolation(
                    rule_id=rule_id,
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Manifest {entity_label} has empty or missing identifier",
                )
            )
            continue
        if item_id in by_id:
            violations.append(
                SemanticViolation(
                    rule_id=rule_id,
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Duplicate manifest {entity_label} ID: {item_id}",
                )
            )
        else:
            by_id[item_id] = item
    return by_id


def _validate_expected_job_context_bindings(
    manifest: dict[str, Any],
    *,
    worker_env: str,
    expected_job_context: dict[str, Any] | None,
    authoritative_dss: dict[str, Any] | None,
    authoritative_alternative: dict[str, Any] | None,
) -> list[SemanticViolation]:
    violations: list[SemanticViolation] = []
    job = manifest.get("job_context")
    violations.extend(
        validate_expected_job_context(
            job,
            require_present=True,
            label="manifest.job_context",
        )
    )

    exp_violations = validate_expected_job_context(
        expected_job_context,
        require_present=worker_env != "dev",
        label=f"expectedJobContext (worker_env={worker_env})",
    )
    violations.extend(exp_violations)

    if expected_job_context is not None and len(exp_violations) == 0 and isinstance(job, dict):
        for field in EXPECTED_JOB_CONTEXT_KEYS:
            expected_val = expected_job_context.get(field)
            actual_val = job.get(field)
            if expected_val != actual_val:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=f"manifest.job_context.{field} ({actual_val}) mismatches expectedJobContext.{field} ({expected_val})",
                    )
                )

        if authoritative_dss is not None:
            if authoritative_dss["project_id"] != expected_job_context["project_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeDss.project_id ({authoritative_dss['project_id']}) mismatches "
                            f"expectedJobContext.project_id ({expected_job_context['project_id']})"
                        ),
                    )
                )
            if authoritative_dss["dss_id"] != expected_job_context["dss_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeDss.dss_id ({authoritative_dss['dss_id']}) mismatches "
                            f"expectedJobContext.dss_id ({expected_job_context['dss_id']})"
                        ),
                    )
                )
            if authoritative_dss["schema_version"] != expected_job_context["dss_schema_version"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeDss.schema_version ({authoritative_dss['schema_version']}) mismatches "
                            f"expectedJobContext.dss_schema_version ({expected_job_context['dss_schema_version']})"
                        ),
                    )
                )

        if authoritative_alternative is not None:
            alt = authoritative_alternative
            if alt["organization_id"] != expected_job_context["organization_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeAlternative.organization_id ({alt['organization_id']}) mismatches "
                            f"expectedJobContext.organization_id ({expected_job_context['organization_id']})"
                        ),
                    )
                )
            if alt["project_id"] != expected_job_context["project_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeAlternative.project_id ({alt['project_id']}) mismatches "
                            f"expectedJobContext.project_id ({expected_job_context['project_id']})"
                        ),
                    )
                )
            if alt["alternative_id"] != expected_job_context["alternative_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeAlternative.alternative_id ({alt['alternative_id']}) mismatches "
                            f"expectedJobContext.alternative_id ({expected_job_context['alternative_id']})"
                        ),
                    )
                )
            if alt["dss_id"] != expected_job_context["dss_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-14",
                        error_code="FORBIDDEN_TENANT_ACCESS",
                        message=(
                            f"authoritativeAlternative.dss_id ({alt['dss_id']}) mismatches "
                            f"expectedJobContext.dss_id ({expected_job_context['dss_id']})"
                        ),
                    )
                )

    return violations


def _collect_manifest_element_confirmed_fields_valid(el_type: str, el: dict[str, Any]) -> bool:
    if el_type == "floor":
        return is_confirmed_value_valid(el["default_ceiling_height_m"]) and is_confirmed_value_valid(
            el["slab_thickness_m"]
        )
    if el_type == "room":
        return is_confirmed_boundary_valid(el["boundary"]) and is_confirmed_value_valid(el["ceiling_height_m"])
    if el_type == "wall":
        return is_confirmed_value_valid(el["thickness_m"]) and is_confirmed_value_valid(el["height_m"])
    if el_type == "opening":
        if not is_confirmed_value_valid(el["width_m"]):
            return False
        if el.get("opening_type") == "door":
            return bool(
                el.get("height_m")
                and is_confirmed_value_valid(el["height_m"])
                and el.get("swing")
                and is_confirmed_swing_valid(el["swing"])
            )
        return bool(
            el.get("sill_height_m")
            and is_confirmed_value_valid(el["sill_height_m"])
            and el.get("head_height_m")
            and is_confirmed_value_valid(el["head_height_m"])
        )
    if not is_confirmed_value_valid(el["height_m"]):
        return False
    dims = el.get("dimensions", {})
    if el.get("shape") == "rectangular":
        return bool(
            dims.get("width_m")
            and is_confirmed_value_valid(dims["width_m"])
            and dims.get("depth_m")
            and is_confirmed_value_valid(dims["depth_m"])
        )
    return bool(dims.get("diameter_m") and is_confirmed_value_valid(dims["diameter_m"]))


def _extract_manifest_wall_endpoints(walls: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = []
    for wall in walls:
        if wall.get("geometry_type") != "centerline_pair":
            continue
        base_fields = {
            "wall_id": wall["wall_id"],
            "floor_id": wall.get("floor_id"),
            "base_elevation_m": wall.get("base_elevation_m"),
            "height_m": wall["height_m"]["value"],
            "thickness_m": wall["thickness_m"]["value"],
        }
        if wall.get("start_xy") is not None:
            endpoints.append({**base_fields, "endpoint": "start", "xy": wall["start_xy"]})
        if wall.get("end_xy") is not None:
            endpoints.append({**base_fields, "endpoint": "end", "xy": wall["end_xy"]})
    return endpoints


def _validate_dss_to_manifest_parity(
    manifest: dict[str, Any],
    dss: dict[str, Any],
    violations: list[SemanticViolation],
) -> None:
    def mismatch(detail: str) -> None:
        violations.append(
            SemanticViolation(
                rule_id="SEM-08",
                error_code="MANIFEST_DSS_MISMATCH",
                message=detail,
            )
        )

    job = manifest["job_context"]
    if dss["project_id"] != job["project_id"]:
        violations.append(
            SemanticViolation(
                rule_id="SEM-14",
                error_code="FORBIDDEN_TENANT_ACCESS",
                message=f"authoritativeDss.project_id ({dss['project_id']}) mismatches manifest.job_context.project_id ({job['project_id']})",
            )
        )
    if dss["dss_id"] != job["dss_id"] or dss["schema_version"] != job["dss_schema_version"]:
        mismatch("authoritativeDss.dss_id or schema_version mismatches manifest.job_context")

    pt = manifest["provenance_trace"]
    if pt["source_file_id"] != dss["source_metadata"]["source_file_id"]:
        mismatch(
            f"provenance_trace.source_file_id ({pt['source_file_id']}) mismatches "
            f"dss.source_metadata.source_file_id ({dss['source_metadata']['source_file_id']})"
        )
    if pt["source_parser_engine"] != dss["source_metadata"]["parser_engine"]:
        mismatch(
            f"provenance_trace.source_parser_engine ({pt['source_parser_engine']}) mismatches "
            f"dss.source_metadata.parser_engine ({dss['source_metadata']['parser_engine']})"
        )
    units_snap = pt["units_snapshot"]
    if (
        dss["units"]["confirmed_unit_label"] is None
        or dss["units"]["scale_factor_to_meters"] is None
        or units_snap["confirmed_unit_label"] != dss["units"]["confirmed_unit_label"]
        or abs(units_snap["scale_factor_to_meters"] - dss["units"]["scale_factor_to_meters"]) > GEOM_EPS
    ):
        mismatch("provenance_trace.units_snapshot does not match authoritative DSS units")

    dss_tx_canon = safe_canonical_jcs(dss["coordinate_system"]["transformation"])
    man_tx_canon = safe_canonical_jcs(pt["coordinate_transformation"])
    if dss_tx_canon is None or man_tx_canon is None or dss_tx_canon != man_tx_canon:
        mismatch("provenance_trace.coordinate_transformation mismatches authoritative DSS transformation")

    arch = manifest["architecture"]
    man_doors = [o for o in arch["openings"] if o.get("opening_type") == "door"]
    man_windows = [o for o in arch["openings"] if o.get("opening_type") == "window"]

    counts = pt["source_element_counts"]
    if (
        counts["floors"] != len(dss["floors"])
        or counts["rooms"] != len(dss["rooms"])
        or counts["walls"] != len(dss["walls"])
        or counts["doors"] != len(dss["doors"])
        or counts["windows"] != len(dss["windows"])
        or counts["columns"] != len(dss["columns"])
    ):
        mismatch("provenance_trace.source_element_counts does not match authoritative DSS element counts")

    if (
        len(dss["floors"]) != len(arch["floors"])
        or len(dss["rooms"]) != len(arch["rooms"])
        or len(dss["walls"]) != len(arch["walls"])
        or len(dss["doors"]) != len(man_doors)
        or len(dss["windows"]) != len(man_windows)
        or len(dss["columns"]) != len(arch["columns"])
    ):
        mismatch("Manifest element counts do not match authoritative DSS 1:1")
        return

    man_floor_by_id = {f["floor_id"]: f for f in arch["floors"]}
    for df in dss["floors"]:
        mf = man_floor_by_id.get(df["floor_id"])
        if mf is None:
            mismatch(f"DSS floor {df['floor_id']} missing in Manifest")
            continue
        if mf["source_dss_element_id"] != df["floor_id"] or mf["source_dss_element_type"] != "floor":
            mismatch(f"Manifest floor {mf['floor_id']} has invalid source_dss_element mapping")
        if mf["original_confirmation_status"] != df["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Floor {df['floor_id']} original_confirmation_status {mf['original_confirmation_status']} "
                        f"!== {df['provenance']['confirmation_status']}"
                    ),
                )
            )
        f_keys = (
            "floor_id",
            "level_index",
            "elevation_m",
            "default_ceiling_height_m",
            "slab_thickness_m",
            "provenance",
        )
        dss_canon = safe_canonical_jcs(_project_fields_with_optional(df, f_keys))
        man_canon = safe_canonical_jcs(_project_fields_with_optional(mf, f_keys))
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Floor {df['floor_id']} geometry/metadata in Manifest drifted from authoritative DSS")

    man_room_by_id = {r["room_id"]: r for r in arch["rooms"]}
    for dr in dss["rooms"]:
        mr = man_room_by_id.get(dr["room_id"])
        if mr is None:
            mismatch(f"DSS room {dr['room_id']} missing in Manifest")
            continue
        if mr["source_dss_element_id"] != dr["room_id"] or mr["source_dss_element_type"] != "room":
            mismatch(f"Manifest room {mr['room_id']} has invalid source_dss_element mapping")
        if mr["original_confirmation_status"] != dr["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Room {dr['room_id']} original_confirmation_status {mr['original_confirmation_status']} "
                        f"!== {dr['provenance']['confirmation_status']}"
                    ),
                )
            )
        r_keys = (
            "room_id",
            "floor_id",
            "name",
            "room_type",
            "boundary",
            "ceiling_height_m",
            "wall_ids",
            "door_ids",
            "window_ids",
            "provenance",
        )
        dss_canon = safe_canonical_jcs(_project_fields_with_optional(dr, r_keys))
        man_canon = safe_canonical_jcs(_project_fields_with_optional(mr, r_keys))
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Room {dr['room_id']} geometry/metadata in Manifest drifted from authoritative DSS")

    man_wall_by_id = {w["wall_id"]: w for w in arch["walls"]}
    for dw in dss["walls"]:
        mw = man_wall_by_id.get(dw["wall_id"])
        if mw is None:
            mismatch(f"DSS wall {dw['wall_id']} missing in Manifest")
            continue
        if mw["source_dss_element_id"] != dw["wall_id"] or mw["source_dss_element_type"] != "wall":
            mismatch(f"Manifest wall {mw['wall_id']} has invalid source_dss_element mapping")
        if mw["original_confirmation_status"] != dw["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Wall {dw['wall_id']} original_confirmation_status {mw['original_confirmation_status']} "
                        f"!== {dw['provenance']['confirmation_status']}"
                    ),
                )
            )
        w_req = (
            "wall_id",
            "floor_id",
            "geometry_type",
            "thickness_m",
            "height_m",
            "base_elevation_m",
            "layer_name",
            "provenance",
        )
        w_opt = ("start_xy", "end_xy", "polygon_xy", "is_exterior")
        dss_canon = safe_canonical_jcs(_project_fields_with_optional(dw, w_req, w_opt))
        man_canon = safe_canonical_jcs(_project_fields_with_optional(mw, w_req, w_opt))
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Wall {dw['wall_id']} geometry/elevation/metadata in Manifest drifted from authoritative DSS")

    man_door_by_id = {d["opening_id"]: d for d in man_doors}
    for dd in dss["doors"]:
        md = man_door_by_id.get(dd["door_id"])
        if md is None:
            mismatch(f"DSS door {dd['door_id']} missing in Manifest")
            continue
        if md["source_dss_element_id"] != dd["door_id"] or md["source_dss_element_type"] != "door":
            mismatch(f"Manifest door {md['opening_id']} has invalid source_dss_element mapping")
        if md["original_confirmation_status"] != dd["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Door {dd['door_id']} original_confirmation_status {md['original_confirmation_status']} "
                        f"!== {dd['provenance']['confirmation_status']}"
                    ),
                )
            )
        dss_proj: dict[str, Any] = {
            "id": dd["door_id"],
            "floor_id": dd["floor_id"],
            "host_wall_id": dd["host_wall_id"],
            "center_xy": dd["center_xy"],
            "offset_along_wall_m": dd["offset_along_wall_m"],
            "width_m": dd["width_m"],
            "height_m": dd["height_m"],
            "swing": dd["swing"],
            "provenance": dd["provenance"],
        }
        if "block_name" in dd:
            dss_proj["block_name"] = dd["block_name"]
        man_proj: dict[str, Any] = {
            "id": md["opening_id"],
            "floor_id": md["floor_id"],
            "host_wall_id": md["host_wall_id"],
            "center_xy": md["center_xy"],
            "offset_along_wall_m": md["offset_along_wall_m"],
            "width_m": md["width_m"],
            "height_m": md["height_m"],
            "swing": md["swing"],
            "provenance": md["provenance"],
        }
        if "block_name" in md:
            man_proj["block_name"] = md["block_name"]
        dss_canon = safe_canonical_jcs(dss_proj)
        man_canon = safe_canonical_jcs(man_proj)
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Door {dd['door_id']} geometry/metadata in Manifest drifted from authoritative DSS")

    man_win_by_id = {w["opening_id"]: w for w in man_windows}
    for dwin in dss["windows"]:
        mwin = man_win_by_id.get(dwin["window_id"])
        if mwin is None:
            mismatch(f"DSS window {dwin['window_id']} missing in Manifest")
            continue
        if mwin["source_dss_element_id"] != dwin["window_id"] or mwin["source_dss_element_type"] != "window":
            mismatch(f"Manifest window {mwin['opening_id']} has invalid source_dss_element mapping")
        if mwin["original_confirmation_status"] != dwin["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Window {dwin['window_id']} original_confirmation_status {mwin['original_confirmation_status']} "
                        f"!== {dwin['provenance']['confirmation_status']}"
                    ),
                )
            )
        dss_proj = {
            "id": dwin["window_id"],
            "floor_id": dwin["floor_id"],
            "host_wall_id": dwin["host_wall_id"],
            "center_xy": dwin["center_xy"],
            "offset_along_wall_m": dwin["offset_along_wall_m"],
            "width_m": dwin["width_m"],
            "sill_height_m": dwin["sill_height_m"],
            "head_height_m": dwin["head_height_m"],
            "window_type": dwin["window_type"],
            "provenance": dwin["provenance"],
        }
        if "block_name" in dwin:
            dss_proj["block_name"] = dwin["block_name"]
        man_proj = {
            "id": mwin["opening_id"],
            "floor_id": mwin["floor_id"],
            "host_wall_id": mwin["host_wall_id"],
            "center_xy": mwin["center_xy"],
            "offset_along_wall_m": mwin["offset_along_wall_m"],
            "width_m": mwin["width_m"],
            "sill_height_m": mwin["sill_height_m"],
            "head_height_m": mwin["head_height_m"],
            "window_type": mwin["window_type"],
            "provenance": mwin["provenance"],
        }
        if "block_name" in mwin:
            man_proj["block_name"] = mwin["block_name"]
        dss_canon = safe_canonical_jcs(dss_proj)
        man_canon = safe_canonical_jcs(man_proj)
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Window {dwin['window_id']} geometry/metadata in Manifest drifted from authoritative DSS")

    man_col_by_id = {c["column_id"]: c for c in arch["columns"]}
    for dc in dss["columns"]:
        mc = man_col_by_id.get(dc["column_id"])
        if mc is None:
            mismatch(f"DSS column {dc['column_id']} missing in Manifest")
            continue
        if mc["source_dss_element_id"] != dc["column_id"] or mc["source_dss_element_type"] != "column":
            mismatch(f"Manifest column {mc['column_id']} has invalid source_dss_element mapping")
        if mc["original_confirmation_status"] != dc["provenance"]["confirmation_status"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="MANIFEST_DSS_MISMATCH",
                    message=(
                        f"Column {dc['column_id']} original_confirmation_status {mc['original_confirmation_status']} "
                        f"!== {dc['provenance']['confirmation_status']}"
                    ),
                )
            )
        c_keys = ("column_id", "floor_id", "shape", "center_xy", "rotation_deg", "dimensions", "height_m", "provenance")
        dss_canon = safe_canonical_jcs(_project_fields_with_optional(dc, c_keys))
        man_canon = safe_canonical_jcs(_project_fields_with_optional(mc, c_keys))
        if dss_canon is None or man_canon is None or dss_canon != man_canon:
            mismatch(f"Column {dc['column_id']} geometry/metadata in Manifest drifted from authoritative DSS")


def validate_manifest_semantics(
    manifest: dict[str, Any],
    *,
    worker_env: str,
    expected_job_context: dict[str, Any] | None = None,
    authoritative_dss: dict[str, Any] | None = None,
    authoritative_dss_sha256: str | None = None,
    authoritative_alternative: dict[str, Any] | None = None,
    authoritative_alternative_sha256: str | None = None,
    asset_registry: dict[str, dict[str, Any]] | None = None,
    material_registry: dict[str, dict[str, Any]] | None = None,
    skip_asset_registry_presence_gate: bool = False,
    skip_material_registry_presence_gate: bool = False,
) -> list[SemanticViolation]:
    assert_valid_worker_env(worker_env)

    # SEM-14: ExpectedJobContext validation & tenant binding must fail closed before trusting manifest content
    context_binding_violations = _validate_expected_job_context_bindings(
        manifest,
        worker_env=worker_env,
        expected_job_context=expected_job_context,
        authoritative_dss=authoritative_dss,
        authoritative_alternative=authoritative_alternative,
    )
    if context_binding_violations:
        return context_binding_violations

    violations: list[SemanticViolation] = []
    arch = manifest["architecture"]

    floor_by_id = _validate_unique_ids_and_index(arch["floors"], lambda f: f.get("floor_id"), "floor", violations)
    room_by_id = _validate_unique_ids_and_index(arch["rooms"], lambda r: r.get("room_id"), "room", violations)
    wall_by_id = _validate_unique_ids_and_index(arch["walls"], lambda w: w.get("wall_id"), "wall", violations)
    opening_by_id = _validate_unique_ids_and_index(arch["openings"], lambda o: o.get("opening_id"), "opening", violations)
    _validate_unique_ids_and_index(arch["columns"], lambda c: c.get("column_id"), "column", violations)
    _validate_unique_ids_and_index(
        manifest["lighting"]["interior_lights"], lambda l: l.get("light_id"), "interior_light", violations
    )
    _validate_unique_ids_and_index(
        manifest["assets_manifest"], lambda p: p.get("placement_id"), "asset placement", violations
    )
    _validate_unique_ids_and_index(manifest["cameras"], lambda c: c.get("camera_id"), "camera", violations, rule_id="SEM-09")

    door_ids = {o["opening_id"] for o in arch["openings"] if o.get("opening_type") == "door"}
    window_ids = {o["opening_id"] for o in arch["openings"] if o.get("opening_type") == "window"}
    mat_keys = set(manifest["materials_library"].keys())

    # SEM-04: Floors
    for floor in arch["floors"]:
        if (
            not is_finite_number(floor.get("elevation_m"))
            or not is_finite_number(floor["default_ceiling_height_m"].get("value"))
            or floor["default_ceiling_height_m"]["value"] <= 0
            or not is_finite_number(floor["slab_thickness_m"].get("value"))
            or floor["slab_thickness_m"]["value"] <= 0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest floor {floor['floor_id']} has non-finite or invalid elevation/height/slab dimensions",
                )
            )

    # SEM-01 & SEM-06: Rooms
    for room in arch["rooms"]:
        rid = room["room_id"]
        bd = room["boundary"]
        outer_ring = bd["boundary_polygon_xy"]
        outer_check = is_closed_ring_valid(outer_ring, MIN_ROOM_AREA_SQM)
        if not outer_check["valid"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest room {rid}: {outer_check['reason']}",
                )
            )

        valid_holes: list[list[list[float]]] = []
        hole_polys = bd["hole_polygons_xy"]
        for idx, hole in enumerate(hole_polys):
            hole_check = is_closed_ring_valid(hole, MIN_HOLE_AREA_SQM)
            if not hole_check["valid"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Manifest room {rid} hole[{idx}]: {hole_check['reason']}",
                    )
                )
                continue
            if outer_check["valid"] and not is_polygon_strictly_inside(hole, outer_ring):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Manifest room {rid} hole[{idx}] is not strictly inside outer boundary_polygon_xy",
                    )
                )
            valid_holes.append(hole)

        for i in range(len(valid_holes)):
            for j in range(i + 1, len(valid_holes)):
                if polygons_overlap_or_touch(valid_holes[i], valid_holes[j]):
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Manifest room {rid} holes are not pairwise disjoint",
                        )
                    )

        area_sqm = bd.get("area_sqm")
        perimeter_m = bd.get("perimeter_m")
        ceil_val = room["ceiling_height_m"].get("value")
        if not is_finite_number(area_sqm) or area_sqm <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest room {rid} has non-finite or non-positive area_sqm",
                )
            )
        if not is_finite_number(perimeter_m) or perimeter_m <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest room {rid} has non-finite or non-positive perimeter_m",
                )
            )
        if not is_finite_number(ceil_val) or ceil_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest room {rid} has non-finite or non-positive ceiling_height_m",
                )
            )

        if outer_check["valid"] and len(valid_holes) == len(hole_polys):
            outer_area = polygon_area_shoelace(outer_ring)
            holes_area = sum(polygon_area_shoelace(h) for h in valid_holes)
            net_area = outer_area - holes_area
            if net_area <= MIN_ROOM_AREA_SQM:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Manifest room {rid} net area {net_area:.4f} <= {MIN_ROOM_AREA_SQM} sqm",
                    )
                )
            if is_finite_number(area_sqm):
                area_tol = max(0.05, 0.01 * net_area)
                if abs(area_sqm - net_area) > area_tol + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Manifest room {rid} area_sqm ({area_sqm}) differs from computed net area ({net_area:.4f})",
                        )
                    )
            computed_perim = polygon_perimeter(outer_ring) + sum(polygon_perimeter(h) for h in valid_holes)
            if is_finite_number(perimeter_m):
                perim_tol = max(0.05, 0.01 * computed_perim)
                if abs(perimeter_m - computed_perim) > perim_tol + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Manifest room {rid} perimeter_m ({perimeter_m}) differs from computed perimeter ({computed_perim:.4f})",
                        )
                    )

        if room["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Manifest room {rid} unknown floor {room['floor_id']}",
                )
            )
        if room["floor_material_id"] not in mat_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="MATERIAL_NOT_FOUND",
                    message=f"Missing floor_material_id {room['floor_material_id']}",
                )
            )
        if room["ceiling_material_id"] not in mat_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="MATERIAL_NOT_FOUND",
                    message=f"Missing ceiling_material_id {room['ceiling_material_id']}",
                )
            )

        seen_walls: set[str] = set()
        for wid in room["wall_ids"]:
            if wid in seen_walls:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Manifest room {rid} has duplicate wall_id {wid}",
                    )
                )
            seen_walls.add(wid)
            wall = wall_by_id.get(wid)
            if wall is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown wall {wid}",
                    )
                )
            elif wall["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references wall {wid} on floor {wall['floor_id']}",
                    )
                )

        seen_doors: set[str] = set()
        for did in room["door_ids"]:
            if did in seen_doors:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Manifest room {rid} has duplicate door_id {did}",
                    )
                )
            seen_doors.add(did)
            door = opening_by_id.get(did)
            if door is None or did not in door_ids:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown door {did}",
                    )
                )
            elif door["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references door {did} on floor {door['floor_id']}",
                    )
                )

        seen_wins: set[str] = set()
        for win_id in room["window_ids"]:
            if win_id in seen_wins:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Manifest room {rid} has duplicate window_id {win_id}",
                    )
                )
            seen_wins.add(win_id)
            win = opening_by_id.get(win_id)
            if win is None or win_id not in window_ids:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown window {win_id}",
                    )
                )
            elif win["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references window {win_id} on floor {win['floor_id']}",
                    )
                )

    # SEM-02, SEM-04, SEM-06, SEM-13 on walls & corner clustering
    min_x = float("inf")
    min_y = float("inf")
    has_finite_wall_vertex = False
    all_walls_have_finite_coords = True

    for wall in arch["walls"]:
        wid = wall["wall_id"]
        host_floor = floor_by_id.get(wall["floor_id"])
        if host_floor is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Wall {wid} unknown floor {wall['floor_id']}",
                )
            )
        if wall["material_id"] not in mat_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="MATERIAL_NOT_FOUND",
                    message=f"Wall {wid} missing material_id {wall['material_id']}",
                )
            )
        t_val = wall["thickness_m"].get("value")
        h_val = wall["height_m"].get("value")
        base_elev = wall.get("base_elevation_m")
        if not is_finite_number(t_val) or t_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has invalid thickness_m",
                )
            )
        if not is_finite_number(h_val) or h_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has invalid height_m",
                )
            )
        if not is_finite_number(base_elev):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has non-finite base_elevation_m",
                )
            )
        elif (
            host_floor is not None
            and is_finite_number(host_floor.get("elevation_m"))
            and base_elev < host_floor["elevation_m"] - GEOM_EPS
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=(
                        f"Manifest wall {wid} base_elevation_m ({base_elev}) is below host floor "
                        f"{host_floor['floor_id']} elevation_m ({host_floor['elevation_m']})"
                    ),
                )
            )

        gtype = wall.get("geometry_type")
        if gtype == "centerline_pair":
            if "polygon_xy" in wall and wall["polygon_xy"] is not None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has geometry_type='centerline_pair' with polygon_xy",
                    )
                )
            s_xy = wall.get("start_xy")
            e_xy = wall.get("end_xy")
            if not is_finite_point_2d(s_xy) or not is_finite_point_2d(e_xy):
                all_walls_have_finite_coords = False
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has missing or non-finite start_xy/end_xy",
                    )
                )
            else:
                if dist_2d(s_xy, e_xy) < MIN_WALL_LENGTH_M:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-02",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Wall {wid} length < {MIN_WALL_LENGTH_M} m",
                        )
                    )
                has_finite_wall_vertex = True
                min_x = min(min_x, s_xy[0], e_xy[0])
                min_y = min(min_y, s_xy[1], e_xy[1])
        elif gtype == "closed_polyline":
            if ("start_xy" in wall and wall["start_xy"] is not None) or (
                "end_xy" in wall and wall["end_xy"] is not None
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has geometry_type='closed_polyline' with start_xy/end_xy",
                    )
                )
            poly = wall.get("polygon_xy")
            chk = (
                is_closed_ring_valid(poly, MIN_POLYLINE_WALL_AREA_SQM)
                if poly is not None
                else {"valid": False, "reason": "missing polygon_xy"}
            )
            if not chk["valid"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid}: {chk['reason']}",
                    )
                )
            for pt in poly or []:
                if not is_finite_point_2d(pt):
                    all_walls_have_finite_coords = False
                else:
                    has_finite_wall_vertex = True
                    min_x = min(min_x, pt[0])
                    min_y = min(min_y, pt[1])
        else:
            all_walls_have_finite_coords = False
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has unsupported geometry_type '{gtype}'",
                )
            )

    if (
        len(arch["walls"]) > 0
        and all_walls_have_finite_coords
        and has_finite_wall_vertex
        and (abs(min_x) > EPSILON or abs(min_y) > EPSILON)
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-13",
                error_code="INVALID_MANIFEST_SCHEMA",
                message=f"Manifest wall bbox min ({min_x}, {min_y}) != [0, 0]",
            )
        )

    corner_clustering = cluster_wall_endpoints(_extract_manifest_wall_endpoints(arch["walls"]))
    for cv in corner_clustering["violations"]:
        if cv["error_code"] == "NON_MANIFOLD_WALL_BOOLEAN":
            violations.append(
                SemanticViolation(
                    rule_id=cv["rule_id"],
                    error_code=cv["error_code"],
                    message=cv["message"],
                )
            )

    # Openings: SEM-03, SEM-03B, SEM-04, SEM-06
    for op in arch["openings"]:
        oid = op["opening_id"]
        if op["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Opening {oid} unknown floor {op['floor_id']}",
                )
            )
        if op["frame_material_id"] not in mat_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="MATERIAL_NOT_FOUND",
                    message=f"Opening {oid} missing frame_material_id {op['frame_material_id']}",
                )
            )
        ow_val = op["width_m"].get("value")
        if not is_finite_number(ow_val) or ow_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Opening {oid} has non-finite or non-positive width_m",
                )
            )

        if op["opening_type"] == "door":
            if (
                op.get("sill_height_m") is not None
                or op.get("head_height_m") is not None
                or op.get("window_type") is not None
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Door opening {oid} contains window-only properties",
                    )
                )
            oh = op.get("height_m")
            if not oh or not is_finite_number(oh.get("value")) or oh["value"] <= 0:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Door opening {oid} missing valid height_m",
                    )
                )
            sw = op.get("swing")
            if (
                not sw
                or not is_finite_number(sw.get("swing_angle_deg"))
                or sw["swing_angle_deg"] < 0
                or sw["swing_angle_deg"] > 180
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-03",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Door opening {oid} has invalid swing configuration",
                    )
                )
        else:
            if op.get("height_m") is not None or op.get("swing") is not None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Window opening {oid} contains door-only properties",
                    )
                )
            sh = op.get("sill_height_m")
            hh = op.get("head_height_m")
            if not sh or not hh or not is_finite_number(sh.get("value")) or not is_finite_number(hh.get("value")):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Window opening {oid} missing valid sill_height_m/head_height_m",
                    )
                )
            elif hh["value"] <= sh["value"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Window {oid} head <= sill",
                    )
                )

        host = wall_by_id.get(op["host_wall_id"])
        if host is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Opening {oid} unknown host wall {op['host_wall_id']}",
                )
            )
        else:
            if op["floor_id"] != host["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Opening {oid} floor {op['floor_id']} mismatches host wall {host['wall_id']} floor {host['floor_id']}",
                    )
                )
            violations.extend(
                validate_dss_opening_placement(
                    f"Opening {oid}",
                    op["center_xy"],
                    op["offset_along_wall_m"],
                    ow_val,
                    host,
                )
            )
            host_h = host["height_m"].get("value")
            if (
                op["opening_type"] == "door"
                and op.get("height_m")
                and is_finite_number(op["height_m"].get("value"))
                and is_finite_number(host_h)
                and op["height_m"]["value"] > host_h + GEOM_EPS
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Door {oid} height exceeds host wall",
                    )
                )
            if (
                op["opening_type"] == "window"
                and op.get("head_height_m")
                and is_finite_number(op["head_height_m"].get("value"))
                and is_finite_number(host_h)
                and op["head_height_m"]["value"] > host_h + GEOM_EPS
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-04",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Window {oid} head exceeds host wall",
                    )
                )

    # Columns: SEM-05 & SEM-06
    for col in arch["columns"]:
        cid = col["column_id"]
        if col["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Column {cid} unknown floor {col['floor_id']}",
                )
            )
        if col["material_id"] not in mat_keys:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="MATERIAL_NOT_FOUND",
                    message=f"Column {cid} missing material {col['material_id']}",
                )
            )
        ch = col["height_m"].get("value")
        if (
            not is_finite_point_2d(col.get("center_xy"))
            or not is_finite_number(col.get("rotation_deg"))
            or not is_finite_number(ch)
            or ch <= 0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-05",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Column {cid} has non-finite position/rotation or invalid height_m",
                )
            )
        dims = col.get("dimensions", {})
        if col.get("shape") == "rectangular":
            wm = dims.get("width_m")
            dm = dims.get("depth_m")
            if (
                not wm
                or not dm
                or dims.get("diameter_m") is not None
                or not is_finite_number(wm.get("value"))
                or wm["value"] <= 0
                or not is_finite_number(dm.get("value"))
                or dm["value"] <= 0
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-05",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Column {cid} invalid rectangular dims",
                    )
                )
        else:
            diam = dims.get("diameter_m")
            if (
                not diam
                or dims.get("width_m") is not None
                or dims.get("depth_m") is not None
                or not is_finite_number(diam.get("value"))
                or diam["value"] <= 0
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-05",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Column {cid} invalid circular dims",
                    )
                )

    # Materials library: SEM-06 & SEM-10
    for mat_key, mat_entry in manifest["materials_library"].items():
        r_val = mat_entry.get("roughness")
        m_val = mat_entry.get("metallic")
        uv_val = mat_entry.get("uv_scale")
        if (
            not is_finite_number(r_val)
            or r_val < 0
            or r_val > 1
            or not is_finite_number(m_val)
            or m_val < 0
            or m_val > 1
            or not is_finite_number(uv_val)
            or uv_val <= 0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Material {mat_key} has non-finite or out-of-range PBR parameters",
                )
            )
        alb_key = mat_entry.get("albedo_texture_key")
        if alb_key is not None and not _is_valid_texture_storage_key(alb_key):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="INVALID_STORAGE_KEY",
                    message=f"Material {mat_key} has invalid albedo_texture_key '{alb_key}'",
                )
            )
        nrm_key = mat_entry.get("normal_texture_key")
        if nrm_key is not None and not _is_valid_texture_storage_key(nrm_key):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="INVALID_STORAGE_KEY",
                    message=f"Material {mat_key} has invalid normal_texture_key '{nrm_key}'",
                )
            )

    # Lighting & Assets placements
    for light in manifest["lighting"]["interior_lights"]:
        lid = light["light_id"]
        if light["room_id"] not in room_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Light {lid} unknown room {light['room_id']}",
                )
            )
        if (
            not is_finite_point_3d(light.get("position_xyz"))
            or (light.get("target_xyz") is not None and not is_finite_point_3d(light.get("target_xyz")))
            or not is_finite_number(light.get("power_watts"))
            or light["power_watts"] < 0
            or not is_finite_number(light.get("color_temp_k"))
            or (light.get("size_m") is not None and (not is_finite_number(light.get("size_m")) or light["size_m"] <= 0))
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Light {lid} has non-finite or invalid geometry/photometrics",
                )
            )

    for item in manifest["assets_manifest"]:
        pid = item["placement_id"]
        if item["room_id"] not in room_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Asset placement {pid} unknown room {item['room_id']}",
                )
            )
        tr = item.get("transform", {})
        scale_xyz = tr.get("scale_xyz")
        if (
            not is_finite_point_3d(tr.get("position_xyz"))
            or not is_finite_point_3d(tr.get("rotation_euler_deg"))
            or not isinstance(scale_xyz, list)
            or len(scale_xyz) != 3
            or any(isinstance(s, bool) or s != 1 for s in scale_xyz)
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Asset placement {pid} has invalid transform",
                )
            )
        if not _is_valid_model_storage_key(item.get("asset_storage_key")):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="INVALID_STORAGE_KEY",
                    message=f"Asset placement {pid} has invalid asset_storage_key '{item.get('asset_storage_key')}'",
                )
            )
        for mat_id in item.get("material_slot_overrides", {}).values():
            if mat_id not in mat_keys:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="MATERIAL_NOT_FOUND",
                        message=f"Placement {pid} missing override material {mat_id}",
                    )
                )

    # Registry trust gates (SEM-10 / SEM-06) with exact deterministic precedence
    require_asset_registry = worker_env != "dev" and not skip_asset_registry_presence_gate
    if require_asset_registry and asset_registry is None:
        violations.append(
            SemanticViolation(
                rule_id="SEM-10",
                error_code="ASSET_REGISTRY_UNREACHABLE",
                message=f"Authoritative assetRegistry is unavailable for worker_env={worker_env}",
            )
        )
    require_material_registry = worker_env != "dev" and not skip_material_registry_presence_gate
    if require_material_registry and material_registry is None:
        violations.append(
            SemanticViolation(
                rule_id="SEM-10",
                error_code="ASSET_REGISTRY_UNREACHABLE",
                message=f"Authoritative materialRegistry is unavailable for worker_env={worker_env}",
            )
        )

    if asset_registry is not None:
        for item in manifest["assets_manifest"]:
            reg_asset = asset_registry.get(item["asset_id"])
            if reg_asset is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="ASSET_NOT_FOUND",
                        message=f"Asset {item['asset_id']} not in authoritative registry",
                    )
                )
                continue
            if worker_env != "dev" and reg_asset.get("is_active") is not True:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-10",
                        error_code="ASSET_INACTIVE",
                        message=f"Asset {item['sku']} ({item['asset_id']}) is inactive (is_active=false)",
                    )
                )
                continue
            if worker_env != "dev" and (
                reg_asset.get("commercial_approved") is not True
                or reg_asset.get("validation_status") != "approved"
                or reg_asset.get("revocation") is not None
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-10",
                        error_code="ASSET_NOT_COMMERCIAL_APPROVED",
                        message=f"Asset {item['sku']} is not commercial_approved",
                    )
                )
            if reg_asset.get("sku") != item["sku"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-10",
                        error_code="LAYOUT_INTEGRITY_MISMATCH",
                        message=f"Placement {item['placement_id']} sku ({item['sku']}) mismatches registry sku ({reg_asset.get('sku')})",
                    )
                )
            reg_file = reg_asset.get("files", {}).get(item["asset_format"])
            if not reg_file or reg_file.get("storage_key") != item["asset_storage_key"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-10",
                        error_code="INVALID_STORAGE_KEY",
                        message=(
                            f"Placement {item['placement_id']} asset_storage_key ({item['asset_storage_key']}) "
                            "mismatches authoritative registry"
                        ),
                    )
                )

    if material_registry is not None:
        for mat_key, mat_entry in manifest["materials_library"].items():
            reg_mat = material_registry.get(mat_entry["registry_material_id"])
            if reg_mat is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="MATERIAL_NOT_FOUND",
                        message=f"Material {mat_key} ({mat_entry['registry_material_id']}) missing in Material Registry",
                    )
                )
                continue
            if worker_env != "dev" and (
                reg_mat.get("commercial_approved") is not True or reg_mat.get("validation_status") != "approved"
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-10",
                        error_code="ASSET_NOT_COMMERCIAL_APPROVED",
                        message=f"Material {mat_key} is not commercial_approved",
                    )
                )

    # SEM-09: Cameras
    min_cams = 1 if worker_env == "dev" else 3
    cams = manifest["cameras"]
    if len(cams) < min_cams or len(cams) > 5:
        violations.append(
            SemanticViolation(
                rule_id="SEM-09",
                error_code="CAMERA_LIMIT_EXCEEDED",
                message=f"Camera count {len(cams)} outside [{min_cams}, 5] for worker_env={worker_env}",
            )
        )
    for cam in cams:
        cid = cam["camera_id"]
        focal = cam.get("focal_length_mm")
        if (
            not is_finite_point_3d(cam.get("position_xyz"))
            or not is_finite_point_3d(cam.get("target_xyz"))
            or not is_finite_number(focal)
            or focal < 16
            or focal > 85
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-09",
                    error_code="CAMERA_OUTSIDE_ROOM",
                    message=f"Camera {cid} has non-finite coordinates or out-of-range focal_length_mm",
                )
            )
            continue

        room = room_by_id.get(cam["room_id"])
        if room is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-09",
                    error_code="CAMERA_OUTSIDE_ROOM",
                    message=f"Camera {cid} unknown room {cam['room_id']}",
                )
            )
            continue

        host_floor = floor_by_id.get(room["floor_id"])
        ceil_val = room["ceiling_height_m"].get("value")
        if (
            host_floor is None
            or not is_finite_number(host_floor.get("elevation_m"))
            or not is_finite_number(ceil_val)
            or ceil_val < 2.0
            or ceil_val > 10.0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-09",
                    error_code="CAMERA_OUTSIDE_ROOM",
                    message=f"Camera {cid} host floor ({room['floor_id']}) missing or invalid elevation_m / ceiling_height_m",
                )
            )
            continue

        cam_xy = [cam["position_xyz"][0], cam["position_xyz"][1]]
        cam_z = cam["position_xyz"][2]
        outer_ring = room["boundary"]["boundary_polygon_xy"]
        inside_outer = point_in_polygon_2d(cam_xy, outer_ring) and not point_on_polygon_boundary(cam_xy, outer_ring)
        in_any_hole = any(
            point_in_polygon_2d(cam_xy, hole) or point_on_polygon_boundary(cam_xy, hole)
            for hole in room["boundary"]["hole_polygons_xy"]
        )
        min_z = host_floor["elevation_m"] + 0.3
        max_z = host_floor["elevation_m"] + ceil_val - 0.1
        if not inside_outer or in_any_hole or cam_z < min_z - GEOM_EPS or cam_z > max_z + GEOM_EPS:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-09",
                    error_code="CAMERA_OUTSIDE_ROOM",
                    message=(
                        f"Camera {cid} outside room {cam['room_id']} XY boundary/holes or "
                        f"Z [{min_z:.3f}, {max_z:.3f}] (z={cam_z})"
                    ),
                )
            )

    # SEM-10: Production mock blocking on Manifest
    if worker_env == "production":
        if manifest["provenance_trace"]["source_parser_engine"] == "mock_fixture":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="MOCK_INPUT_FORBIDDEN_IN_PROD",
                    message="mock_fixture manifest forbidden in production",
                )
            )
        manifest_typed: list[tuple[str, str, dict[str, Any]]] = [
            *[("floor", f["floor_id"], f["provenance"]) for f in arch["floors"]],
            *[("room", r["room_id"], r["provenance"]) for r in arch["rooms"]],
            *[("wall", w["wall_id"], w["provenance"]) for w in arch["walls"]],
            *[("opening", o["opening_id"], o["provenance"]) for o in arch["openings"]],
            *[("column", c["column_id"], c["provenance"]) for c in arch["columns"]],
        ]
        mock_el = next((el for el in manifest_typed if el[2].get("source") == "mock_fixture"), None)
        if mock_el is not None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="MOCK_INPUT_FORBIDDEN_IN_PROD",
                    message=f"Manifest {mock_el[0]} {mock_el[1]} provenance.source='mock_fixture' forbidden in production",
                )
            )

    # SEM-11: Confidence & internal confirmation consistency
    manifest_elements: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = [
        *[("floor", f["floor_id"], f["provenance"], f) for f in arch["floors"]],
        *[("room", r["room_id"], r["provenance"], r) for r in arch["rooms"]],
        *[("wall", w["wall_id"], w["provenance"], w) for w in arch["walls"]],
        *[("opening", o["opening_id"], o["provenance"], o) for o in arch["openings"]],
        *[("column", c["column_id"], c["provenance"], c) for c in arch["columns"]],
    ]
    for el_type, el_id, prov, item in manifest_elements:
        cs = prov.get("confidence_score")
        if not is_finite_number(cs) or cs < 0 or cs > 1:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Manifest {el_type} {el_id} provenance.confidence_score must be finite in [0, 1]",
                )
            )
        if prov.get("confirmation_status") == "confirmed" and not _collect_manifest_element_confirmed_fields_valid(
            el_type, item
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message=f"Manifest {el_type} {el_id} has confirmation_status='confirmed' with unconfirmed/invalid per-value fields",
                )
            )

    # SEM-08: Structural & unit/transform self-consistency
    ua = manifest["units_and_axes"]
    if (
        ua.get("units") != "meters"
        or ua.get("handedness") != "right_handed"
        or ua.get("up_axis") != "Z"
        or ua.get("forward_axis") != "+Y"
        or isinstance(ua.get("unit_scale"), bool)
        or ua.get("unit_scale") != 1.0
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-08",
                error_code="MANIFEST_DSS_MISMATCH",
                message="Manifest units_and_axes violates normalized meters/right_handed/Z/+Y/1.0 contract",
            )
        )

    pt = manifest["provenance_trace"]
    snap_label = pt["units_snapshot"]["confirmed_unit_label"]
    expected_snap_scale = UNIT_SCALE_BY_LABEL.get(snap_label)
    tx = pt["coordinate_transformation"]
    snap_scale = pt["units_snapshot"]["scale_factor_to_meters"]
    tx_scale = tx.get("scale_factor")
    if (
        expected_snap_scale is None
        or not is_finite_number(snap_scale)
        or abs(snap_scale - expected_snap_scale) > GEOM_EPS
        or tx.get("source_units") != snap_label
        or tx_scale is None
        or not is_finite_number(tx_scale)
        or abs(tx_scale - snap_scale) > GEOM_EPS
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-08",
                error_code="MANIFEST_DSS_MISMATCH",
                message="Manifest provenance_trace.units_snapshot and coordinate_transformation units/scale are inconsistent",
            )
        )

    m_door_count = sum(1 for o in arch["openings"] if o.get("opening_type") == "door")
    m_win_count = sum(1 for o in arch["openings"] if o.get("opening_type") == "window")
    src_counts = pt["source_element_counts"]
    if (
        src_counts["floors"] != len(arch["floors"])
        or src_counts["rooms"] != len(arch["rooms"])
        or src_counts["walls"] != len(arch["walls"])
        or src_counts["doors"] != m_door_count
        or src_counts["windows"] != m_win_count
        or src_counts["columns"] != len(arch["columns"])
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-08",
                error_code="MANIFEST_DSS_MISMATCH",
                message="Manifest provenance_trace.source_element_counts does not match architecture arrays",
            )
        )

    job = manifest["job_context"]
    expected_manifest_id = derive_manifest_id(
        job["project_id"],
        job["version_id"],
        job["alternative_id"],
        pt["dss_sha256"],
        pt["alternative_sha256"],
    )
    if manifest["manifest_id"] != expected_manifest_id:
        violations.append(
            SemanticViolation(
                rule_id="SEM-08",
                error_code="MANIFEST_DSS_MISMATCH",
                message=f"manifest_id ({manifest['manifest_id']}) does not match derived UUIDv5 ({expected_manifest_id})",
            )
        )

    # SEM-14: DSS trust & parity
    expected_dss_key = f"dss/{job['project_id']}/{job['dss_id']}.json"
    if pt["dss_storage_key"] != expected_dss_key or _has_path_traversal_or_external_scheme(pt["dss_storage_key"]):
        violations.append(
            SemanticViolation(
                rule_id="SEM-14",
                error_code="INVALID_STORAGE_KEY",
                message=f"dss_storage_key {pt['dss_storage_key']} !== {expected_dss_key}",
            )
        )
    if not SHA256_RE.match(pt["dss_sha256"]):
        violations.append(
            SemanticViolation(
                rule_id="SEM-14",
                error_code="DSS_HASH_MISMATCH",
                message="provenance_trace.dss_sha256 is not a valid 64-hex SHA-256 digest",
            )
        )
    elif authoritative_dss_sha256 is not None and pt["dss_sha256"] != authoritative_dss_sha256:
        violations.append(
            SemanticViolation(
                rule_id="SEM-14",
                error_code="DSS_HASH_MISMATCH",
                message="provenance_trace.dss_sha256 does not match authoritative DSS digest",
            )
        )
    if authoritative_dss is not None:
        if worker_env != "dev" and not authoritative_dss["geometry_validation"]["human_confirmed"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-14",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="Authoritative DSS is not human_confirmed",
                )
            )
        violations.extend(validate_dss_semantics(authoritative_dss, worker_env))
        _validate_dss_to_manifest_parity(manifest, authoritative_dss, violations)

    # SEM-15: Alternative trust & placements parity
    expected_alt_key = f"alternatives/{job['project_id']}/{job['alternative_id']}.json"
    if pt["alternative_storage_key"] != expected_alt_key or _has_path_traversal_or_external_scheme(
        pt["alternative_storage_key"]
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-15",
                error_code="INVALID_STORAGE_KEY",
                message=f"alternative_storage_key {pt['alternative_storage_key']} !== {expected_alt_key}",
            )
        )
    if not SHA256_RE.match(pt["alternative_sha256"]):
        violations.append(
            SemanticViolation(
                rule_id="SEM-15",
                error_code="ALTERNATIVE_HASH_MISMATCH",
                message="provenance_trace.alternative_sha256 is not a valid 64-hex SHA-256 digest",
            )
        )
    elif authoritative_alternative_sha256 is not None and pt["alternative_sha256"] != authoritative_alternative_sha256:
        violations.append(
            SemanticViolation(
                rule_id="SEM-15",
                error_code="ALTERNATIVE_HASH_MISMATCH",
                message="provenance_trace.alternative_sha256 does not match authoritative DesignAlternative digest",
            )
        )

    if authoritative_alternative is not None:
        alt = authoritative_alternative
        if alt["organization_id"] != job["organization_id"] or alt["project_id"] != job["project_id"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="FORBIDDEN_TENANT_ACCESS",
                    message="Authoritative DesignAlternative organization_id/project_id mismatches manifest.job_context",
                )
            )
        if (
            alt["alternative_id"] != job["alternative_id"]
            or alt["dss_id"] != job["dss_id"]
            or alt["dss_sha256"] != pt["dss_sha256"]
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message="DesignAlternative alternative_id, dss_id, or dss_sha256 mismatch with manifest",
                )
            )

        if alt["approval_status"] == "rejected":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="ALTERNATIVE_NOT_APPROVED",
                    message=f"DesignAlternative {alt['alternative_id']} is rejected (forbidden in all environments)",
                )
            )
        elif worker_env != "dev" and alt["approval_status"] != "approved":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="ALTERNATIVE_NOT_APPROVED",
                    message=(
                        f"DesignAlternative {alt['alternative_id']} has approval_status='{alt['approval_status']}' "
                        f"(requires 'approved' in worker_env={worker_env})"
                    ),
                )
            )

        if alt["rule_validation_passed"] is not True:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_RULE_VALIDATION_FAILED",
                    message="Authoritative DesignAlternative rule_validation_passed is false",
                )
            )

        if alt["planner_room_status"] == "INFEASIBLE":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_RULE_VALIDATION_FAILED",
                    message=f"DesignAlternative {alt['alternative_id']} has planner_room_status='INFEASIBLE'",
                )
            )
        elif alt["planner_room_status"] != "PLANNED":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message=f"DesignAlternative {alt['alternative_id']} has non-renderable planner_room_status='{alt['planner_room_status']}'",
                )
            )

        if alt["room_type"] not in MVP_PLANNER_SUPPORTED_ROOM_TYPES:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message=f"DesignAlternative {alt['alternative_id']} room_type '{alt['room_type']}' is not supported in MVP planner",
                )
            )

        alt_room = room_by_id.get(alt["room_id"])
        if alt_room is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message=f"DesignAlternative room_id '{alt['room_id']}' does not exist in manifest rooms",
                )
            )
        elif alt_room["room_type"] != alt["room_type"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message=(
                        f"DesignAlternative room_type '{alt['room_type']}' mismatches manifest room "
                        f"{alt['room_id']} room_type '{alt_room['room_type']}'"
                    ),
                )
            )

        for p in alt["placements"]:
            if p["room_id"] != alt["room_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-15",
                        error_code="LAYOUT_INTEGRITY_MISMATCH",
                        message=(
                            f"DesignAlternative placement {p['placement_id']} room_id '{p['room_id']}' "
                            f"mismatches alt.room_id '{alt['room_id']}'"
                        ),
                    )
                )

        if worker_env == "production" and (alt.get("is_mock_fixture") or alt.get("strategy") == "mock_fixture"):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="MOCK_INPUT_FORBIDDEN_IN_PROD",
                    message="Mock DesignAlternative forbidden in production",
                )
            )

        normalized_alt_placements = [
            {
                "placement_id": p["placement_id"],
                "asset_id": p["asset_id"],
                "sku": p["sku"],
                "instance_name": p["instance_name"],
                "room_id": p["room_id"],
                "asset_storage_key": p["asset_storage_key"],
                "asset_format": p["asset_format"],
                "transform": p["transform"],
                "material_slot_overrides": p["material_slot_overrides"],
            }
            for p in alt["placements"]
        ]
        alt_canon = safe_canonical_jcs(normalized_alt_placements)
        man_assets_canon = safe_canonical_jcs(manifest["assets_manifest"])
        if alt_canon is None or man_assets_canon is None or alt_canon != man_assets_canon:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-15",
                    error_code="LAYOUT_INTEGRITY_MISMATCH",
                    message="Manifest assets_manifest does not match authoritative alternative placements 1:1",
                )
            )

    return violations
