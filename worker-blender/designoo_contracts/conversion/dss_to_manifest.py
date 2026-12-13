from __future__ import annotations

import copy
import re
from typing import Any

from designoo_contracts.canonical.jcs import derive_manifest_id
from designoo_contracts.errors.codes import assert_valid_worker_env
from designoo_contracts.semantic.dss_semantics import validate_dss_semantics
from designoo_contracts.semantic.manifest_semantics import (
    validate_expected_job_context,
    validate_manifest_semantics,
)
from designoo_contracts.validation.schema_validator import (
    ContractValidatorSet,
    create_contract_validators,
    format_schema_errors,
)

_UUID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.IGNORECASE)
_SHA256_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")

_CACHED_VALIDATORS: ContractValidatorSet | None = None


def _get_validators() -> ContractValidatorSet:
    global _CACHED_VALIDATORS
    if _CACHED_VALIDATORS is None:
        _CACHED_VALIDATORS = create_contract_validators()
    return _CACHED_VALIDATORS


def convert_dss_to_scene_manifest(
    dss: dict[str, Any],
    alternative: dict[str, Any],
    *,
    worker_env: str,
    organization_id: str,
    version_id: str,
    dss_sha256: str,
    alternative_sha256: str,
    materials_library: dict[str, Any],
    lighting: dict[str, Any],
    cameras: list[dict[str, Any]],
    scene_settings: dict[str, Any],
    export_requirements: dict[str, Any],
    expected_job_context: dict[str, Any] | None = None,
    default_materials: dict[str, str] | None = None,
    asset_registry: dict[str, dict[str, Any]] | None = None,
    material_registry: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    assert_valid_worker_env(worker_env)

    if not isinstance(organization_id, str) or not _UUID_RE.match(organization_id) or not isinstance(version_id, str) or not _UUID_RE.match(version_id):
        raise ValueError("FORBIDDEN_TENANT_ACCESS: ConvertOptions organization_id and version_id must be valid UUIDs")
    if not isinstance(dss_sha256, str) or not _SHA256_RE.match(dss_sha256) or not isinstance(alternative_sha256, str) or not _SHA256_RE.match(alternative_sha256):
        raise ValueError("DSS_HASH_MISMATCH: ConvertOptions dss_sha256 and alternative_sha256 must be valid 64-hex SHA-256 digests")

    validators = _get_validators()
    dss_errs = validators["dss"].iter_errors(dss)
    if dss_errs:
        raise ValueError(f"INVALID_MANIFEST_SCHEMA: DSS failed schema validation: {format_schema_errors(dss_errs)}")
    alt_errs = validators["design-alternative"].iter_errors(alternative)
    if alt_errs:
        raise ValueError(
            f"INVALID_MANIFEST_SCHEMA: DesignAlternative failed schema validation: {format_schema_errors(alt_errs)}"
        )

    if expected_job_context is not None:
        exp_violations = validate_expected_job_context(
            expected_job_context,
            require_present=True,
            label="options.expectedJobContext",
        )
        if exp_violations:
            msgs = "; ".join(v.message for v in exp_violations)
            raise ValueError(f"{exp_violations[0].error_code}: {msgs}")
        if (
            expected_job_context["organization_id"] != organization_id
            or expected_job_context["version_id"] != version_id
            or expected_job_context["project_id"] != dss["project_id"]
            or expected_job_context["dss_id"] != dss["dss_id"]
            or expected_job_context["dss_schema_version"] != dss["schema_version"]
            or expected_job_context["organization_id"] != alternative["organization_id"]
            or expected_job_context["project_id"] != alternative["project_id"]
            or expected_job_context["alternative_id"] != alternative["alternative_id"]
            or expected_job_context["dss_id"] != alternative["dss_id"]
        ):
            raise ValueError("FORBIDDEN_TENANT_ACCESS: options.expectedJobContext mismatches conversion inputs")

    gv = dss["geometry_validation"]
    units = dss["units"]
    if (
        gv["status"] != "confirmed"
        or not gv["human_confirmed"]
        or not units["unit_confirmed_by_human"]
        or not units["confirmed_unit_label"]
        or not units["scale_factor_to_meters"]
    ):
        raise ValueError("UNCONFIRMED_PRODUCTION_GEOMETRY: Cannot convert unconfirmed DSS to SceneManifest")

    dss_violations = validate_dss_semantics(dss, worker_env)
    if dss_violations:
        detail = "; ".join(f"{v.rule_id}({v.error_code}): {v.message}" for v in dss_violations)
        raise ValueError(f"DSS failed semantic validation: {detail}")

    if alternative["organization_id"] != organization_id or alternative["project_id"] != dss["project_id"]:
        raise ValueError("FORBIDDEN_TENANT_ACCESS: DesignAlternative tenant/project mismatches DSS or ConvertOptions")
    if alternative["dss_id"] != dss["dss_id"] or alternative["dss_sha256"] != dss_sha256:
        raise ValueError("LAYOUT_INTEGRITY_MISMATCH: DesignAlternative dss_id or dss_sha256 mismatches DSS")
    if worker_env == "production" and (alternative["is_mock_fixture"] or alternative["strategy"] == "mock_fixture"):
        raise ValueError("MOCK_INPUT_FORBIDDEN_IN_PROD: Mock DesignAlternative cannot be converted in production")
    if alternative["approval_status"] == "rejected":
        raise ValueError("ALTERNATIVE_NOT_APPROVED: Rejected DesignAlternative cannot be converted")
    if worker_env != "dev" and alternative["approval_status"] != "approved":
        raise ValueError(
            f"ALTERNATIVE_NOT_APPROVED: DesignAlternative approval_status='{alternative['approval_status']}' "
            f"requires 'approved' in {worker_env}"
        )
    if alternative["rule_validation_passed"] is not True or alternative["planner_room_status"] == "INFEASIBLE":
        raise ValueError("LAYOUT_RULE_VALIDATION_FAILED: DesignAlternative failed layout validation or is INFEASIBLE")
    if alternative["planner_room_status"] != "PLANNED":
        raise ValueError(
            f"LAYOUT_INTEGRITY_MISMATCH: DesignAlternative planner_room_status='{alternative['planner_room_status']}' is not PLANNED"
        )

    target_room = next((r for r in dss["rooms"] if r["room_id"] == alternative["room_id"]), None)
    if target_room is None or target_room["room_type"] != alternative["room_type"]:
        raise ValueError(
            f"LAYOUT_INTEGRITY_MISMATCH: DesignAlternative room ({alternative['room_id']}/{alternative['room_type']}) "
            "mismatches authoritative DSS"
        )
    if any(p["room_id"] != alternative["room_id"] for p in alternative["placements"]):
        raise ValueError("LAYOUT_INTEGRITY_MISMATCH: DesignAlternative placement references unexpected room_id")

    mats = default_materials or {
        "wall": "mat_plaster_warm_white",
        "floor": "mat_wood_oak_floor",
        "ceiling": "mat_plaster_warm_white",
        "frame": "mat_walnut_frame",
        "column": "mat_plaster_warm_white",
    }
    for role, mat_id in mats.items():
        if mat_id not in materials_library:
            raise ValueError(f"MATERIAL_NOT_FOUND: default_materials.{role} ({mat_id}) missing from options.materials_library")

    manifest_id = derive_manifest_id(
        dss["project_id"],
        version_id,
        alternative["alternative_id"],
        dss_sha256,
        alternative_sha256,
    )

    def map_wall(w: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "wall_id": w["wall_id"],
            "source_dss_element_id": w["wall_id"],
            "source_dss_element_type": "wall",
            "floor_id": w["floor_id"],
            "geometry_type": w["geometry_type"],
        }
        if "start_xy" in w and w["start_xy"] is not None:
            out["start_xy"] = [w["start_xy"][0], w["start_xy"][1]]
        if "end_xy" in w and w["end_xy"] is not None:
            out["end_xy"] = [w["end_xy"][0], w["end_xy"][1]]
        if "polygon_xy" in w and w["polygon_xy"] is not None:
            out["polygon_xy"] = copy.deepcopy(w["polygon_xy"])
        out["thickness_m"] = copy.deepcopy(w["thickness_m"])
        out["height_m"] = copy.deepcopy(w["height_m"])
        out["base_elevation_m"] = w["base_elevation_m"]
        if "is_exterior" in w:
            out["is_exterior"] = w["is_exterior"]
        out["layer_name"] = w["layer_name"]
        out["material_id"] = mats["wall"]
        out["original_confirmation_status"] = w["provenance"]["confirmation_status"]
        out["provenance"] = copy.deepcopy(w["provenance"])
        return out

    def map_door(d: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "opening_id": d["door_id"],
            "source_dss_element_id": d["door_id"],
            "source_dss_element_type": "door",
            "opening_type": "door",
            "floor_id": d["floor_id"],
            "host_wall_id": d["host_wall_id"],
            "center_xy": [d["center_xy"][0], d["center_xy"][1]],
            "offset_along_wall_m": d["offset_along_wall_m"],
            "width_m": copy.deepcopy(d["width_m"]),
            "height_m": copy.deepcopy(d["height_m"]),
            "swing": copy.deepcopy(d["swing"]),
        }
        if "block_name" in d:
            out["block_name"] = d["block_name"]
        out["frame_material_id"] = mats["frame"]
        out["original_confirmation_status"] = d["provenance"]["confirmation_status"]
        out["provenance"] = copy.deepcopy(d["provenance"])
        return out

    def map_window(w: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "opening_id": w["window_id"],
            "source_dss_element_id": w["window_id"],
            "source_dss_element_type": "window",
            "opening_type": "window",
            "floor_id": w["floor_id"],
            "host_wall_id": w["host_wall_id"],
            "center_xy": [w["center_xy"][0], w["center_xy"][1]],
            "offset_along_wall_m": w["offset_along_wall_m"],
            "width_m": copy.deepcopy(w["width_m"]),
            "sill_height_m": copy.deepcopy(w["sill_height_m"]),
            "head_height_m": copy.deepcopy(w["head_height_m"]),
            "window_type": w["window_type"],
        }
        if "block_name" in w:
            out["block_name"] = w["block_name"]
        out["frame_material_id"] = mats["frame"]
        out["original_confirmation_status"] = w["provenance"]["confirmation_status"]
        out["provenance"] = copy.deepcopy(w["provenance"])
        return out

    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "manifest_id": manifest_id,
        "job_context": {
            "organization_id": organization_id,
            "project_id": dss["project_id"],
            "version_id": version_id,
            "alternative_id": alternative["alternative_id"],
            "dss_id": dss["dss_id"],
            "dss_schema_version": dss["schema_version"],
        },
        "provenance_trace": {
            "dss_storage_key": f"dss/{dss['project_id']}/{dss['dss_id']}.json",
            "dss_sha256": dss_sha256,
            "alternative_storage_key": f"alternatives/{dss['project_id']}/{alternative['alternative_id']}.json",
            "alternative_sha256": alternative_sha256,
            "source_file_id": dss["source_metadata"]["source_file_id"],
            "source_parser_engine": dss["source_metadata"]["parser_engine"],
            "units_snapshot": {
                "confirmed_unit_label": units["confirmed_unit_label"],
                "scale_factor_to_meters": units["scale_factor_to_meters"],
            },
            "coordinate_transformation": copy.deepcopy(dss["coordinate_system"]["transformation"]),
            "source_element_counts": {
                "floors": len(dss["floors"]),
                "rooms": len(dss["rooms"]),
                "walls": len(dss["walls"]),
                "doors": len(dss["doors"]),
                "windows": len(dss["windows"]),
                "columns": len(dss["columns"]),
            },
        },
        "units_and_axes": {
            "units": "meters",
            "handedness": "right_handed",
            "up_axis": "Z",
            "forward_axis": "+Y",
            "unit_scale": 1.0,
        },
        "architecture": {
            "floors": [
                {
                    "floor_id": f["floor_id"],
                    "source_dss_element_id": f["floor_id"],
                    "source_dss_element_type": "floor",
                    "level_index": f["level_index"],
                    "elevation_m": f["elevation_m"],
                    "default_ceiling_height_m": copy.deepcopy(f["default_ceiling_height_m"]),
                    "slab_thickness_m": copy.deepcopy(f["slab_thickness_m"]),
                    "original_confirmation_status": f["provenance"]["confirmation_status"],
                    "provenance": copy.deepcopy(f["provenance"]),
                }
                for f in dss["floors"]
            ],
            "rooms": [
                {
                    "room_id": r["room_id"],
                    "source_dss_element_id": r["room_id"],
                    "source_dss_element_type": "room",
                    "floor_id": r["floor_id"],
                    "name": r["name"],
                    "room_type": r["room_type"],
                    "boundary": copy.deepcopy(r["boundary"]),
                    "ceiling_height_m": copy.deepcopy(r["ceiling_height_m"]),
                    "wall_ids": list(r["wall_ids"]),
                    "door_ids": list(r["door_ids"]),
                    "window_ids": list(r["window_ids"]),
                    "floor_material_id": mats["floor"],
                    "ceiling_material_id": mats["ceiling"],
                    "original_confirmation_status": r["provenance"]["confirmation_status"],
                    "provenance": copy.deepcopy(r["provenance"]),
                }
                for r in dss["rooms"]
            ],
            "walls": [map_wall(w) for w in dss["walls"]],
            "openings": [*[map_door(d) for d in dss["doors"]], *[map_window(w) for w in dss["windows"]]],
            "columns": [
                {
                    "column_id": c["column_id"],
                    "source_dss_element_id": c["column_id"],
                    "source_dss_element_type": "column",
                    "floor_id": c["floor_id"],
                    "shape": c["shape"],
                    "center_xy": [c["center_xy"][0], c["center_xy"][1]],
                    "rotation_deg": c["rotation_deg"],
                    "dimensions": copy.deepcopy(c["dimensions"]),
                    "height_m": copy.deepcopy(c["height_m"]),
                    "material_id": mats["column"],
                    "original_confirmation_status": c["provenance"]["confirmation_status"],
                    "provenance": copy.deepcopy(c["provenance"]),
                }
                for c in dss["columns"]
            ],
        },
        "materials_library": copy.deepcopy(materials_library),
        "assets_manifest": [
            {
                "placement_id": p["placement_id"],
                "asset_id": p["asset_id"],
                "sku": p["sku"],
                "instance_name": p["instance_name"],
                "room_id": p["room_id"],
                "asset_storage_key": p["asset_storage_key"],
                "asset_format": p["asset_format"],
                "transform": copy.deepcopy(p["transform"]),
                "material_slot_overrides": copy.deepcopy(p["material_slot_overrides"]),
            }
            for p in alternative["placements"]
        ],
        "lighting": copy.deepcopy(lighting),
        "cameras": copy.deepcopy(cameras),
        "scene_settings": copy.deepcopy(scene_settings),
        "export_requirements": copy.deepcopy(export_requirements),
    }

    man_errs = validators["scene-manifest"].iter_errors(manifest)
    if man_errs:
        raise ValueError(
            f"INVALID_MANIFEST_SCHEMA: Converted SceneManifest failed schema validation: {format_schema_errors(man_errs)}"
        )

    job_ctx = expected_job_context if expected_job_context is not None else copy.deepcopy(manifest["job_context"])
    manifest_violations = validate_manifest_semantics(
        manifest,
        worker_env=worker_env,
        expected_job_context=job_ctx,
        authoritative_dss=dss,
        authoritative_dss_sha256=dss_sha256,
        authoritative_alternative=alternative,
        authoritative_alternative_sha256=alternative_sha256,
        asset_registry=asset_registry,
        material_registry=material_registry,
        skip_asset_registry_presence_gate=asset_registry is None,
        skip_material_registry_presence_gate=material_registry is None,
    )
    if manifest_violations:
        detail = "; ".join(f"{v.rule_id}({v.error_code}): {v.message}" for v in manifest_violations)
        raise ValueError(f"Converted SceneManifest failed semantic validation: {detail}")

    return manifest
