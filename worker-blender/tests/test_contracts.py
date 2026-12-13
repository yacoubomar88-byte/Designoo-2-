from __future__ import annotations

import copy
from decimal import Decimal
import hashlib
import json
import math
import uuid
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS_DIR = REPO_ROOT / "contracts" / "schemas"
FIXTURES_DIR = REPO_ROOT / "fixtures"
DESIGNOO_UUIDV5_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
EPSILON = 1e-6


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def build_local_validators() -> dict[str, Draft202012Validator]:
    schema_files = {
        "common": SCHEMAS_DIR / "common.v1.schema.json",
        "dss": SCHEMAS_DIR / "dss.v1.schema.json",
        "scene-manifest": SCHEMAS_DIR / "scene-manifest.v1.schema.json",
        "design-alternative": SCHEMAS_DIR / "design-alternative.v1.schema.json",
        "asset-metadata": SCHEMAS_DIR / "asset-metadata.v1.schema.json",
        "material-registry": SCHEMAS_DIR / "material-registry.v1.schema.json",
    }
    registry = Registry()
    loaded: dict[str, dict[str, Any]] = {}
    for key, file_path in schema_files.items():
        schema = load_json(file_path)
        loaded[key] = schema
        resource = Resource.from_contents(schema)
        registry = registry.with_resource(schema["$id"], resource)

    format_checker = FormatChecker()
    return {
        key: Draft202012Validator(schema, registry=registry, format_checker=format_checker)
        for key, schema in loaded.items()
    }


def _format_jcs_float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError(f"Non-finite number forbidden in JCS: {value}")
    if value == 0.0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    if 1e-6 <= abs(value) < 1e21:
        dec_str = format(Decimal(repr(value)).normalize(), "f")
        return dec_str.rstrip("0").rstrip(".") if "." in dec_str else dec_str
    return repr(value).replace("e-0", "e-").replace("e+0", "e+")


def canonicalize_jcs(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_jcs_float(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(canonicalize_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        items = sorted(
            value.items(),
            key=lambda kv: kv[0].encode("utf-16-be"),
        )
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{canonicalize_jcs(v)}" for k, v in items) + "}"
    raise TypeError(f"Unsupported type for JCS: {type(value)}")


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def derive_manifest_id(
    project_id: str,
    version_id: str,
    alternative_id: str,
    dss_sha256: str,
    alternative_sha256: str,
) -> str:
    payload = f"{project_id}:{version_id}:{alternative_id}:{dss_sha256}:{alternative_sha256}"
    return str(uuid.uuid5(DESIGNOO_UUIDV5_NAMESPACE, payload))


def apply_transform(
    point_source: list[float],
    scale: float,
    rotation_deg: float,
    translation_m: list[float],
) -> tuple[float, float]:
    rad = math.radians(rotation_deg)
    c, s = math.cos(rad), math.sin(rad)
    sx, sy = scale * point_source[0], scale * point_source[1]
    return (sx * c - sy * s + translation_m[0], sx * s + sy * c + translation_m[1])


def invert_transform(
    point_internal: list[float] | tuple[float, float],
    scale: float,
    rotation_deg: float,
    translation_m: list[float],
) -> tuple[float, float]:
    dx = point_internal[0] - translation_m[0]
    dy = point_internal[1] - translation_m[1]
    rad = math.radians(-rotation_deg)
    c, s = math.cos(rad), math.sin(rad)
    inv_scale = 1.0 / scale
    return (inv_scale * (dx * c - dy * s), inv_scale * (dx * s + dy * c))


def compute_wall_corner_cap(wall_a: dict[str, Any], wall_b: dict[str, Any]) -> dict[str, Any]:
    pts = [wall_a["start_xy"], wall_a["end_xy"], wall_b["start_xy"], wall_b["end_xy"]]
    min_x = min(p[0] for p in pts)
    min_y = min(p[1] for p in pts)
    max_x = max(p[0] for p in pts)
    max_y = max(p[1] for p in pts)

    shared = None
    for a in (wall_a["start_xy"], wall_a["end_xy"]):
        for b in (wall_b["start_xy"], wall_b["end_xy"]):
            if math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.01:
                shared = a
                break
        if shared is not None:
            break
    assert shared is not None

    is_horiz = lambda w: abs(w["end_xy"][1] - w["start_xy"][1]) <= abs(w["end_xy"][0] - w["start_xy"][0])
    h_wall = wall_a if is_horiz(wall_a) else wall_b
    v_wall = wall_b if is_horiz(wall_a) else wall_a
    hx = v_wall["thickness_m"] / 2.0
    hy = h_wall["thickness_m"] / 2.0
    cx, cy = shared
    cap = [
        [cx - hx, cy - hy],
        [cx + hx, cy - hy],
        [cx + hx, cy + hy],
        [cx - hx, cy + hy],
        [cx - hx, cy - hy],
    ]
    return {
        "centerline_bbox": {"min_x": min_x, "min_y": min_y, "max_x": max_x, "max_y": max_y},
        "corner_cap_polygon_xy": cap,
    }


def apply_mutation(doc: Any, spec: dict[str, Any]) -> Any:
    clone = copy.deepcopy(doc)
    parts = spec["path"].split(".")
    curr: Any = clone
    for key in parts[:-1]:
        curr = curr[int(key)] if isinstance(curr, list) else curr[key]
    last = parts[-1]
    idx_or_key: int | str = int(last) if isinstance(curr, list) else last

    if spec.get("delete"):
        del curr[idx_or_key]
        return clone
    if spec.get("pop"):
        curr[idx_or_key].pop()
        return clone
    if spec.get("duplicate_first"):
        curr[idx_or_key].append(copy.deepcopy(curr[idx_or_key][0]))
        return clone
    if "slice_to" in spec:
        curr[idx_or_key] = curr[idx_or_key][: spec["slice_to"]]
        return clone
    if "append_copies_to_length" in spec:
        arr = curr[idx_or_key]
        while len(arr) < spec["append_copies_to_length"]:
            extra = copy.deepcopy(arr[0])
            extra["camera_id"] = f"cam_extra_{len(arr) + 1}"
            extra["name"] = f"Cam_Extra_{len(arr) + 1}"
            arr.append(extra)
        return clone

    curr[idx_or_key] = spec["value"]
    return clone


def test_positive_fixtures_pass_draft202012_schemas() -> None:
    validators = build_local_validators()
    valid_dss = load_json(FIXTURES_DIR / "dss" / "valid_confirmed_apt_nasr_city.mock.json")
    unconfirmed_dss = load_json(FIXTURES_DIR / "dss" / "valid_unconfirmed_unsupported_insunits.mock.json")
    valid_alt = load_json(FIXTURES_DIR / "alternatives" / "valid_alternative_apt_nasr_city.mock.json")
    valid_manifest = load_json(FIXTURES_DIR / "manifests" / "valid_manifest_apt_nasr_city.mock.json")
    catalog = load_json(FIXTURES_DIR / "catalog" / "valid_assets_and_materials.mock.json")

    validators["dss"].validate(valid_dss)
    validators["dss"].validate(unconfirmed_dss)
    validators["design-alternative"].validate(valid_alt)
    validators["scene-manifest"].validate(valid_manifest)
    for mat in catalog["materials"]:
        validators["material-registry"].validate(mat)
    for asset in catalog["assets"]:
        validators["asset-metadata"].validate(asset)


def test_rfc8785_vectors_and_manifest_id_uuidv5() -> None:
    vectors = load_json(FIXTURES_DIR / "rfc8785_vectors.json")
    for vec in vectors:
        canonical = canonicalize_jcs(vec["input"])
        assert canonical == vec["expected_canonical"]
        assert sha256_hex(canonical) == vec["expected_sha256"]

    dss_sha = sha256_hex((FIXTURES_DIR / "dss" / "valid_confirmed_apt_nasr_city.mock.json").read_bytes())
    alt_sha = sha256_hex((FIXTURES_DIR / "alternatives" / "valid_alternative_apt_nasr_city.mock.json").read_bytes())
    manifest = load_json(FIXTURES_DIR / "manifests" / "valid_manifest_apt_nasr_city.mock.json")

    assert dss_sha == manifest["provenance_trace"]["dss_sha256"]
    assert alt_sha == manifest["provenance_trace"]["alternative_sha256"]
    expected_id = derive_manifest_id(
        manifest["job_context"]["project_id"],
        manifest["job_context"]["version_id"],
        manifest["job_context"]["alternative_id"],
        dss_sha,
        alt_sha,
    )
    assert manifest["manifest_id"] == expected_id


def test_coordinate_transforms_and_corner_join() -> None:
    src = [423.75, -189.25]
    fwd = apply_transform(src, 0.01, 37.5, [-1.5, -2.0])
    rev = invert_transform(fwd, 0.01, 37.5, [-1.5, -2.0])
    assert abs(rev[0] - src[0]) <= 1e-9
    assert abs(rev[1] - src[1]) <= 1e-9

    corner_fixture = load_json(FIXTURES_DIR / "dss" / "corner_join_l_shape.mock.json")
    cap = compute_wall_corner_cap(corner_fixture["walls"][0], corner_fixture["walls"][1])
    assert cap["centerline_bbox"] == corner_fixture["expected_centerline_bbox"]
    assert cap["corner_cap_polygon_xy"] == corner_fixture["expected_corner_cap_polygon_xy"]


def test_design_alternative_not_supported_in_mvp_rule() -> None:
    validators = build_local_validators()
    alt = load_json(FIXTURES_DIR / "alternatives" / "valid_alternative_apt_nasr_city.mock.json")
    corridor = copy.deepcopy(alt)
    corridor["room_id"] = "room_corridor_01"
    corridor["room_type"] = "corridor"
    corridor["planner_room_status"] = "NOT_SUPPORTED_IN_MVP"
    corridor["placements"] = []
    validators["design-alternative"].validate(corridor)

    corridor["placements"] = copy.deepcopy(alt["placements"])
    assert list(validators["design-alternative"].iter_errors(corridor))


def test_schema_negative_cases_rejected() -> None:
    validators = build_local_validators()
    neg_data = load_json(FIXTURES_DIR / "negative" / "negative_cases.json")
    valid_dss = load_json(FIXTURES_DIR / "dss" / "valid_confirmed_apt_nasr_city.mock.json")
    valid_manifest = load_json(FIXTURES_DIR / "manifests" / "valid_manifest_apt_nasr_city.mock.json")

    for tc in neg_data["schema_negative_cases"]:
        base = valid_dss if tc["target_schema"] == "dss" else valid_manifest
        mutated = apply_mutation(base, tc["mutation"])
        validator = validators["dss"] if tc["target_schema"] == "dss" else validators["scene-manifest"]
        errors = list(validator.iter_errors(mutated))
        assert errors, f"Expected schema error for {tc['case_id']}: {tc['description']}"
