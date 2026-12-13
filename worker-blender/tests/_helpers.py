from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from typing import Any

WORKER_BLENDER_DIR = Path(__file__).resolve().parents[1]
if str(WORKER_BLENDER_DIR) not in sys.path:
    sys.path.insert(0, str(WORKER_BLENDER_DIR))

from designoo_contracts.canonical import sha256_hex  # noqa: E402
from designoo_contracts.validation import get_repo_root  # noqa: E402

REPO_ROOT = get_repo_root()
LEGACY_FIXTURES_DIR = REPO_ROOT / "fixtures"
PHASE4_VALID_DIR = REPO_ROOT / "tests" / "fixtures" / "valid"
PHASE4_INVALID_DIR = REPO_ROOT / "tests" / "fixtures" / "invalid"

SCENARIO_NAMES = (
    "studio_simple_m",
    "apartment_multiroom_mm",
    "duplex_multifloor_negative_elev",
    "tolerance_boundaries",
)


def deep_clone(value: Any) -> Any:
    return copy.deepcopy(value)


def read_fixture_bytes(rel_path: str) -> bytes:
    return (REPO_ROOT / rel_path).read_bytes()


def read_fixture_json(rel_path: str) -> Any:
    return json.loads((REPO_ROOT / rel_path).read_text(encoding="utf-8"))


def load_valid_catalog_registries() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    catalog = read_fixture_json("tests/fixtures/valid/catalog_registry.valid.json")
    asset_registry = {a["asset_id"]: a for a in catalog["assets"]}
    material_registry = {m["registry_material_id"]: m for m in catalog["materials"]}
    return catalog, asset_registry, material_registry


def load_valid_scenario_bundle(scenario_name: str) -> dict[str, Any]:
    base = f"tests/fixtures/valid/{scenario_name}"
    dss_bytes = read_fixture_bytes(f"{base}/dss.json")
    alt_bytes = read_fixture_bytes(f"{base}/alternative.json")
    dss = json.loads(dss_bytes.decode("utf-8"))
    alternative = json.loads(alt_bytes.decode("utf-8"))
    expected_job_context = read_fixture_json(f"{base}/expected_job_context.json")
    manifest = read_fixture_json(f"{base}/manifest.json")
    _, asset_registry, material_registry = load_valid_catalog_registries()
    return {
        "name": scenario_name,
        "dss": dss,
        "dss_sha256": sha256_hex(dss_bytes),
        "alternative": alternative,
        "alternative_sha256": sha256_hex(alt_bytes),
        "expected_job_context": expected_job_context,
        "manifest": manifest,
        "asset_registry": asset_registry,
        "material_registry": material_registry,
    }


def apply_mutation_ops(source: Any, ops: list[dict[str, Any]]) -> Any:
    cloned = copy.deepcopy(source)
    for op in ops:
        parts = op["path"].split(".")
        curr: Any = cloned
        for key in parts[:-1]:
            if isinstance(curr, list):
                curr = curr[int(key)]
            elif isinstance(curr, dict):
                curr = curr[key]
            else:
                raise ValueError(f"Cannot traverse '{key}' in path '{op['path']}'")
        last = parts[-1]
        if isinstance(curr, list):
            idx = int(last)
            if op.get("delete"):
                del curr[idx]
            elif op.get("pop") or "push" in op:
                raise ValueError(f"Use parent array path for push/pop in '{op['path']}'")
            else:
                curr[idx] = copy.deepcopy(op.get("value"))
        elif isinstance(curr, dict):
            if op.get("delete"):
                curr.pop(last, None)
            elif "push" in op:
                arr = curr[last]
                if not isinstance(arr, list):
                    raise ValueError(f"Target '{op['path']}' is not a list")
                arr.append(copy.deepcopy(op["push"]))
            elif op.get("pop"):
                arr = curr[last]
                if not isinstance(arr, list):
                    raise ValueError(f"Target '{op['path']}' is not a list")
                arr.pop()
            else:
                curr[last] = copy.deepcopy(op.get("value"))
        else:
            raise ValueError(f"Target parent is not dict/list for '{op['path']}'")
    return cloned


def apply_legacy_mutation(doc: Any, spec: dict[str, Any]) -> Any:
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
