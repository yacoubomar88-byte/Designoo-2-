from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from designoo_contracts.canonical.jcs import (
    DESIGNOO_UUIDV5_NAMESPACE,
    canonicalize_jcs,
    derive_manifest_id,
    sha256_hex,
    uuidv5,
)
from designoo_contracts.conversion.dss_to_manifest import convert_dss_to_scene_manifest
from designoo_contracts.errors.codes import (
    ERROR_CODES,
    MVP_PLANNER_SUPPORTED_ROOM_TYPES,
    ROOM_TYPES,
)
from designoo_contracts.geometry.corner_clustering import (
    cluster_dss_wall_corners,
    cluster_wall_endpoints,
)
from designoo_contracts.geometry.polygons import compute_wall_corner_cap
from designoo_contracts.semantic.dss_semantics import validate_dss_semantics
from designoo_contracts.semantic.manifest_semantics import (
    validate_expected_job_context,
    validate_manifest_semantics,
)
from designoo_contracts.validation.schema_validator import (
    create_contract_validators,
    get_repo_root,
)

SCENARIO_NAMES = (
    "studio_simple_m",
    "apartment_multiroom_mm",
    "duplex_multifloor_negative_elev",
    "tolerance_boundaries",
)


def _apply_ops(source: Any, ops: list[dict[str, Any]]) -> Any:
    cloned = copy.deepcopy(source)
    for op in ops:
        parts = op["path"].split(".")
        curr: Any = cloned
        for key in parts[:-1]:
            curr = curr[int(key)] if isinstance(curr, list) else curr[key]
        last = parts[-1]
        if isinstance(curr, list):
            idx = int(last)
            if op.get("delete"):
                del curr[idx]
            else:
                curr[idx] = copy.deepcopy(op.get("value"))
        else:
            if op.get("delete"):
                curr.pop(last, None)
            elif "push" in op:
                curr[last].append(copy.deepcopy(op["push"]))
            elif op.get("pop"):
                curr[last].pop()
            else:
                curr[last] = copy.deepcopy(op.get("value"))
    return cloned


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_tsx_command(repo_root: Path) -> list[str]:
    tsx_bin = repo_root / "node_modules" / ".bin" / "tsx"
    if tsx_bin.exists():
        return [str(tsx_bin)]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "tsx"]
    raise RuntimeError("Neither node_modules/.bin/tsx nor npx is available to invoke TS parity evaluator")


def _invoke_ts_eval(tasks: list[dict[str, Any]], repo_root: Path) -> dict[str, Any]:
    cmd = [*_resolve_tsx_command(repo_root), str(repo_root / "tests" / "contracts" / "parity_eval.ts")]
    payload_bytes = json.dumps(tasks, ensure_ascii=False).encode("utf-8", errors="strict")
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        input=payload_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stdout_err = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
        stderr_err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        raise RuntimeError(
            f"TS parity evaluator exited with {proc.returncode}:\nSTDOUT:\n{stdout_err}\nSTDERR:\n{stderr_err}"
        )
    try:
        stdout_text = proc.stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"TS parity evaluator emitted invalid UTF-8 output: {exc}") from exc
    return json.loads(stdout_text)


def _normalize_violations(vs: list[Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for v in vs:
        if isinstance(v, dict):
            out.append((str(v["rule_id"]), str(v["error_code"])))
        else:
            out.append((str(v.rule_id), str(v.error_code)))
    return out


def _normalize_clusters(clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "cluster_id": c["cluster_id"],
            "floor_id": c["floor_id"],
            "representative_xy": c["representative_xy"],
            "wall_ids": c["wall_ids"],
            "diameter_m": c["diameter_m"],
            "unique_positions_count": c["unique_positions_count"],
            "has_z_disjoint_pair": c["has_z_disjoint_pair"],
            "is_manifold": c["is_manifold"],
            "z_overlap_interval_m": c["z_overlap_interval_m"],
        }
        for c in clusters
    ]


@dataclass
class ParityReport:
    total_checks: int = 0
    passed_checks: int = 0
    category_counts: dict[str, int] = field(default_factory=dict)
    mismatches: list[str] = field(default_factory=list)

    def record(self, category: str, check_name: str, ok: bool, detail: str = "") -> None:
        self.total_checks += 1
        self.category_counts[category] = self.category_counts.get(category, 0) + 1
        if ok:
            self.passed_checks += 1
        else:
            self.mismatches.append(f"[{category}] {check_name}: {detail}")

    @property
    def ok(self) -> bool:
        return len(self.mismatches) == 0


def run_full_parity_suite(repo_root: Path | None = None) -> ParityReport:
    root = repo_root if repo_root is not None else get_repo_root()
    validators = create_contract_validators(root / "contracts" / "schemas")
    report = ParityReport()

    catalog = _load_json(root / "tests" / "fixtures" / "valid" / "catalog_registry.valid.json")
    asset_reg = {a["asset_id"]: a for a in catalog["assets"]}
    mat_reg = {m["registry_material_id"]: m for m in catalog["materials"]}

    bundles: dict[str, dict[str, Any]] = {}
    for name in SCENARIO_NAMES:
        bdir = root / "tests" / "fixtures" / "valid" / name
        dss_bytes = (bdir / "dss.json").read_bytes()
        alt_bytes = (bdir / "alternative.json").read_bytes()
        bundles[name] = {
            "dss": json.loads(dss_bytes.decode("utf-8")),
            "dss_sha256": sha256_hex(dss_bytes),
            "alternative": json.loads(alt_bytes.decode("utf-8")),
            "alternative_sha256": sha256_hex(alt_bytes),
            "expected_job_context": _load_json(bdir / "expected_job_context.json"),
            "manifest": _load_json(bdir / "manifest.json"),
        }

    tasks: list[dict[str, Any]] = [{"id": "constants", "op": "constants", "payload": {}}]
    py_runners: list[tuple[str, str, Any]] = []

    # 1. RFC 8785 JCS + edge numbers + UUIDv5
    rfc_vectors = _load_json(root / "fixtures" / "rfc8785_vectors.json")
    extra_jcs = [
        {"name": "neg_zero_and_keys", "value": {"b": -0.0, "a": [2, 1.0, 1e-6, 1e-7]}},
        {"name": "large_ints", "value": {"x": 1e20, "y": 1e21, "u": "caf\u00e9-\u2603"}},
        {"name": "astral_utf16", "value": {"\U0001f600": 1, "\uffff": 2}},
        {
            "name": "unicode_roundtrip",
            "value": {
                "ar": "\u062c\u062f\u0627\u0631 \u063a\u0631\u0641\u0629 \u0627\u0644\u0645\u0639\u064a\u0634\u0629",
                "latin": "caf\u00e9-na\u00efve-r\u00e9sum\u00e9-\u2603",
                "astral": "\U0001f600\U0001f3e0",
            },
        },
    ]
    for idx, vec in enumerate(rfc_vectors):
        tid = f"jcs_vec_{idx}"
        tasks.append({"id": tid, "op": "jcs", "payload": {"value": vec["input"]}})
        py_runners.append(("jcs", tid, ("jcs", vec["input"])))
    for ej in extra_jcs:
        tid = f"jcs_{ej['name']}"
        tasks.append({"id": tid, "op": "jcs", "payload": {"value": ej["value"]}})
        py_runners.append(("jcs", tid, ("jcs", ej["value"])))

    tasks.append(
        {
            "id": "uuidv5_sample",
            "op": "uuidv5",
            "payload": {"namespace": DESIGNOO_UUIDV5_NAMESPACE, "name": "proj:ver:alt:dss:altsha"},
        }
    )

    # 2. Corner caps & boundary clustering
    corner_l = _load_json(root / "fixtures" / "dss" / "corner_join_l_shape.mock.json")
    tasks.append(
        {
            "id": "corner_cap_l",
            "op": "corner_cap",
            "payload": {"wall_a": corner_l["walls"][0], "wall_b": corner_l["walls"][1]},
        }
    )
    py_runners.append(("geometry", "corner_cap_l", ("corner_cap", corner_l["walls"][0], corner_l["walls"][1])))

    cluster_edge_inputs = {
        "pass_0010": [
            {"wall_id": "w1", "endpoint": "end", "xy": [5.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            {"wall_id": "w2", "endpoint": "start", "xy": [5.0, 0.01], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
        ],
        "split_0010001": [
            {"wall_id": "w1", "endpoint": "end", "xy": [5.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            {"wall_id": "w2", "endpoint": "start", "xy": [5.0, 0.010001], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
        ],
        "chain_non_manifold": [
            {"wall_id": "w1", "endpoint": "start", "xy": [0.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            {"wall_id": "w2", "endpoint": "start", "xy": [0.009, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            {"wall_id": "w3", "endpoint": "start", "xy": [0.018, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            {"wall_id": "w4", "endpoint": "start", "xy": [0.025, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
        ],
        "z_disjoint": [
            {"wall_id": "w1", "endpoint": "end", "xy": [1.0, 1.0], "floor_id": "f0", "base_elevation_m": 0.0, "height_m": 2.5},
            {"wall_id": "w2", "endpoint": "start", "xy": [1.0, 1.0], "floor_id": "f0", "base_elevation_m": 2.6, "height_m": 2.5},
        ],
        "tiny_origin_1e8": [
            {"wall_id": "w1", "endpoint": "start", "xy": [1e-8, 0.0], "floor_id": "f0", "base_elevation_m": 0.0, "height_m": 3.0},
        ],
        "half_tofixed9": [
            {"wall_id": "w1", "endpoint": "start", "xy": [5e-10, -5e-10], "floor_id": "f0", "base_elevation_m": 0.0, "height_m": 3.0},
        ],
    }
    for cname, eps in cluster_edge_inputs.items():
        tid = f"cluster_{cname}"
        tasks.append({"id": tid, "op": "corner_cluster", "payload": {"endpoints": eps}})
        py_runners.append(("clustering", tid, ("cluster", eps)))

    # 3. Valid scenario bundles & Phase 4 invalid catalogs
    for name, b in bundles.items():
        for kind, skey in (("dss", "dss"), ("alternative", "design-alternative"), ("manifest", "scene-manifest")):
            tid = f"valid_schema_{name}_{kind}"
            tasks.append({"id": tid, "op": "schema", "payload": {"schema_key": skey, "instance": b[kind]}})
            py_runners.append(("valid_schema", tid, ("schema", skey, b[kind])))

        tid_dc = f"valid_dss_cluster_{name}"
        tasks.append({"id": tid_dc, "op": "dss_cluster", "payload": {"dss": b["dss"]}})
        py_runners.append(("valid_clustering", tid_dc, ("dss_cluster", b["dss"])))

        for env in ("dev", "pilot", "production"):
            tid_dv = f"valid_dss_{name}_{env}"
            tasks.append({"id": tid_dv, "op": "dss_validate", "payload": {"dss": b["dss"], "worker_env": env}})
            py_runners.append(("valid_dss", tid_dv, ("dss_validate", b["dss"], env)))

            ctx_ts = {
                "workerEnv": env,
                "expectedJobContext": b["expected_job_context"],
                "authoritativeDss": b["dss"],
                "authoritativeDssSha256": b["dss_sha256"],
                "authoritativeAlternative": b["alternative"],
                "authoritativeAlternativeSha256": b["alternative_sha256"],
                "assetRegistry": asset_reg,
                "materialRegistry": mat_reg,
            }
            tid_mv = f"valid_man_{name}_{env}"
            tasks.append({"id": tid_mv, "op": "manifest_validate", "payload": {"manifest": b["manifest"], "ctx": ctx_ts}})
            py_runners.append(("valid_manifest", tid_mv, ("manifest_validate", b["manifest"], env, b["expected_job_context"], b["dss"], b["dss_sha256"], b["alternative"], b["alternative_sha256"], asset_reg, mat_reg)))

            tid_conv = f"valid_conv_{name}_{env}"
            conv_opts_ts = {
                "workerEnv": env,
                "organization_id": b["expected_job_context"]["organization_id"],
                "version_id": b["expected_job_context"]["version_id"],
                "dss_sha256": b["dss_sha256"],
                "alternative_sha256": b["alternative_sha256"],
                "expectedJobContext": b["expected_job_context"],
                "materials_library": b["manifest"]["materials_library"],
                "lighting": b["manifest"]["lighting"],
                "cameras": b["manifest"]["cameras"],
                "scene_settings": b["manifest"]["scene_settings"],
                "export_requirements": b["manifest"]["export_requirements"],
                "assetRegistry": asset_reg,
                "materialRegistry": mat_reg,
            }
            tasks.append(
                {
                    "id": tid_conv,
                    "op": "convert",
                    "payload": {"dss": b["dss"], "alternative": b["alternative"], "options": conv_opts_ts},
                }
            )
            py_runners.append(("conversion", tid_conv, ("convert", b["dss"], b["alternative"], env, b["expected_job_context"], b["dss_sha256"], b["alternative_sha256"], b["manifest"], asset_reg, mat_reg)))

    # Variant artifacts (INFEASIBLE, unsupported corridor, draft/minimal)
    tol_b = bundles["tolerance_boundaries"]
    infeasible_bytes = (root / "tests" / "fixtures" / "valid" / "tolerance_boundaries" / "alternative_infeasible.json").read_bytes()
    infeasible_alt = json.loads(infeasible_bytes.decode("utf-8"))
    unsupported_bytes = (root / "tests" / "fixtures" / "valid" / "tolerance_boundaries" / "alternative_unsupported_corridor.json").read_bytes()
    unsupported_alt = json.loads(unsupported_bytes.decode("utf-8"))
    for alt_label, alt_doc, alt_sha in (
        ("infeasible", infeasible_alt, sha256_hex(infeasible_bytes)),
        ("unsupported", unsupported_alt, sha256_hex(unsupported_bytes)),
    ):
        tid = f"conv_reject_{alt_label}"
        exp_ctx = {**tol_b["expected_job_context"], "alternative_id": alt_doc["alternative_id"]}
        conv_opts_ts = {
            "workerEnv": "production",
            "organization_id": exp_ctx["organization_id"],
            "version_id": exp_ctx["version_id"],
            "dss_sha256": tol_b["dss_sha256"],
            "alternative_sha256": alt_sha,
            "expectedJobContext": exp_ctx,
            "materials_library": tol_b["manifest"]["materials_library"],
            "lighting": tol_b["manifest"]["lighting"],
            "cameras": tol_b["manifest"]["cameras"],
            "scene_settings": tol_b["manifest"]["scene_settings"],
            "export_requirements": tol_b["manifest"]["export_requirements"],
            "assetRegistry": asset_reg,
            "materialRegistry": mat_reg,
        }
        tasks.append({"id": tid, "op": "convert", "payload": {"dss": tol_b["dss"], "alternative": alt_doc, "options": conv_opts_ts}})
        py_runners.append(("conversion_reject", tid, ("convert", tol_b["dss"], alt_doc, "production", exp_ctx, tol_b["dss_sha256"], alt_sha, tol_b["manifest"], asset_reg, mat_reg)))

    # Invalid catalog 1: structural_schema_cases.json
    def resolve_base(source: str) -> Any:
        if source == "valid:catalog:asset_0":
            return catalog["assets"][0]
        if source == "valid:catalog:material_0":
            return catalog["materials"][0]
        if source == "valid:tolerance_boundaries:alternative_infeasible":
            return infeasible_alt
        if source == "valid:tolerance_boundaries:alternative_unsupported_corridor":
            return unsupported_alt
        _, sc_name, doc_kind = source.split(":")
        return bundles[sc_name][doc_kind]

    for tc in _load_json(root / "tests" / "fixtures" / "invalid" / "structural_schema_cases.json")["cases"]:
        mutated = _apply_ops(resolve_base(tc["base_source"]), tc["ops"])
        tid = f"invalid_struct_{tc['case_id']}"
        tasks.append({"id": tid, "op": "schema", "payload": {"schema_key": tc["schema_key"], "instance": mutated}})
        py_runners.append(("invalid_structural", tid, ("schema", tc["schema_key"], mutated)))

    # Invalid catalog 2: dss_semantic_cases.json
    for tc in _load_json(root / "tests" / "fixtures" / "invalid" / "dss_semantic_cases.json")["cases"]:
        b = bundles[tc["base_bundle"]]
        mutated = _apply_ops(b["dss"], tc["ops"])
        tid = f"invalid_dss_{tc['case_id']}"
        tasks.append({"id": tid, "op": "dss_validate", "payload": {"dss": mutated, "worker_env": tc["worker_env"]}})
        py_runners.append(("invalid_dss", tid, ("dss_validate", mutated, tc["worker_env"])))

    # Invalid catalog 3: manifest_semantic_cases.json
    for tc in _load_json(root / "tests" / "fixtures" / "invalid" / "manifest_semantic_cases.json")["cases"]:
        b = bundles[tc["base_bundle"]]
        mutated = _apply_ops(b["manifest"], tc["ops"])
        ctx_ts = {
            "workerEnv": tc["worker_env"],
            "expectedJobContext": b["expected_job_context"],
            "authoritativeDss": b["dss"],
            "authoritativeDssSha256": b["dss_sha256"],
            "authoritativeAlternative": b["alternative"],
            "authoritativeAlternativeSha256": b["alternative_sha256"],
            "assetRegistry": asset_reg,
            "materialRegistry": mat_reg,
        }
        tid = f"invalid_man_{tc['case_id']}"
        tasks.append({"id": tid, "op": "manifest_validate", "payload": {"manifest": mutated, "ctx": ctx_ts}})
        py_runners.append(("invalid_manifest", tid, ("manifest_validate", mutated, tc["worker_env"], b["expected_job_context"], b["dss"], b["dss_sha256"], b["alternative"], b["alternative_sha256"], asset_reg, mat_reg)))

    # Invalid catalog 4: asset_and_approval_cases.json
    for tc in _load_json(root / "tests" / "fixtures" / "invalid" / "asset_and_approval_cases.json")["cases"]:
        b = bundles[tc["base_bundle"]]
        man = _apply_ops(b["manifest"], tc["manifest_ops"]) if tc.get("manifest_ops") else copy.deepcopy(b["manifest"])
        alt = _apply_ops(b["alternative"], tc["alt_ops"]) if tc.get("alt_ops") else copy.deepcopy(b["alternative"])
        a_reg = None if tc.get("omit_asset_registry") else ({} if tc.get("clear_asset_registry") else copy.deepcopy(asset_reg))
        if a_reg is not None and tc.get("registry_asset_ops"):
            for rop in tc["registry_asset_ops"]:
                a_reg[rop["asset_id"]] = _apply_ops(a_reg[rop["asset_id"]], [{"path": rop["path"], "value": rop.get("value"), "delete": rop.get("delete")}])
        m_reg = None if tc.get("omit_material_registry") else copy.deepcopy(mat_reg)
        if m_reg is not None and tc.get("registry_material_ops"):
            for mop in tc["registry_material_ops"]:
                m_reg[mop["registry_material_id"]] = _apply_ops(m_reg[mop["registry_material_id"]], [{"path": mop["path"], "value": mop.get("value"), "delete": mop.get("delete")}])

        ctx_ts: dict[str, Any] = {
            "workerEnv": tc["worker_env"],
            "expectedJobContext": b["expected_job_context"],
            "authoritativeDss": b["dss"],
            "authoritativeDssSha256": b["dss_sha256"],
            "authoritativeAlternative": alt,
            "authoritativeAlternativeSha256": b["alternative_sha256"],
        }
        if a_reg is not None:
            ctx_ts["assetRegistry"] = a_reg
        if m_reg is not None:
            ctx_ts["materialRegistry"] = m_reg
        tid = f"invalid_asset_{tc['case_id']}"
        tasks.append({"id": tid, "op": "manifest_validate", "payload": {"manifest": man, "ctx": ctx_ts}})
        py_runners.append(("invalid_asset_approval", tid, ("manifest_validate", man, tc["worker_env"], b["expected_job_context"], b["dss"], b["dss_sha256"], alt, b["alternative_sha256"], a_reg, m_reg)))

    # Invalid catalog 5: expected_job_context_cases.json
    for tc in _load_json(root / "tests" / "fixtures" / "invalid" / "expected_job_context_cases.json")["cases"]:
        b = bundles[tc["base_bundle"]]
        exp_ctx = None if tc.get("omit_expected_context") else (_apply_ops(b["expected_job_context"], tc["context_ops"]) if tc.get("context_ops") else copy.deepcopy(b["expected_job_context"]))
        dss = _apply_ops(b["dss"], tc["dss_ops"]) if tc.get("dss_ops") else copy.deepcopy(b["dss"])
        alt = _apply_ops(b["alternative"], tc["alt_ops"]) if tc.get("alt_ops") else copy.deepcopy(b["alternative"])
        a_reg = {} if tc.get("clear_asset_registry") else asset_reg

        ctx_ts = {
            "workerEnv": tc["worker_env"],
            "authoritativeDss": dss,
            "authoritativeDssSha256": b["dss_sha256"],
            "authoritativeAlternative": alt,
            "authoritativeAlternativeSha256": b["alternative_sha256"],
            "assetRegistry": a_reg,
            "materialRegistry": mat_reg,
        }
        if exp_ctx is not None:
            ctx_ts["expectedJobContext"] = exp_ctx
        tid = f"invalid_ctx_{tc['case_id']}"
        tasks.append({"id": tid, "op": "manifest_validate", "payload": {"manifest": b["manifest"], "ctx": ctx_ts}})
        py_runners.append(("invalid_expected_ctx", tid, ("manifest_validate", b["manifest"], tc["worker_env"], exp_ctx, dss, b["dss_sha256"], alt, b["alternative_sha256"], a_reg, mat_reg)))

    ts_results = _invoke_ts_eval(tasks, root)

    # Compare constants & UUIDv5
    ts_const = ts_results["constants"]
    report.record(
        "constants",
        "ERROR_CODES",
        ts_const["error_codes"] == list(ERROR_CODES),
        f"TS={ts_const['error_codes']} PY={list(ERROR_CODES)}",
    )
    report.record(
        "constants",
        "MVP_PLANNER_SUPPORTED_ROOM_TYPES",
        ts_const["mvp_planner_supported_room_types"] == list(MVP_PLANNER_SUPPORTED_ROOM_TYPES),
        f"TS={ts_const['mvp_planner_supported_room_types']} PY={list(MVP_PLANNER_SUPPORTED_ROOM_TYPES)}",
    )
    report.record(
        "constants",
        "ROOM_TYPES",
        ts_const["room_types"] == list(ROOM_TYPES),
        f"TS={ts_const['room_types']} PY={list(ROOM_TYPES)}",
    )
    report.record(
        "constants",
        "DESIGNOO_UUIDV5_NAMESPACE",
        ts_const["designoo_uuidv5_namespace"] == DESIGNOO_UUIDV5_NAMESPACE,
        f"TS={ts_const['designoo_uuidv5_namespace']} PY={DESIGNOO_UUIDV5_NAMESPACE}",
    )
    py_uuid = uuidv5(DESIGNOO_UUIDV5_NAMESPACE, "proj:ver:alt:dss:altsha")
    ts_uuid = ts_results["uuidv5_sample"]["uuid"]
    report.record("canonical", "uuidv5_sample", ts_uuid == py_uuid, f"TS={ts_uuid} PY={py_uuid}")

    # Evaluate Python side & compare with TS results
    for cat, tid, spec in py_runners:
        ts_res = ts_results[tid]
        kind = spec[0]
        if kind == "jcs":
            val = spec[1]
            try:
                canon = canonicalize_jcs(val)
                py_res = {"ok": True, "canonical": canon, "sha256": sha256_hex(canon)}
            except Exception as exc:
                py_res = {"ok": False, "error": str(exc)}
            ok = ts_res["ok"] == py_res["ok"] and (not ts_res["ok"] or (ts_res["canonical"] == py_res["canonical"] and ts_res["sha256"] == py_res["sha256"]))
            report.record(cat, tid, ok, f"TS={ts_res} PY={py_res}")

        elif kind == "corner_cap":
            py_cap = compute_wall_corner_cap(spec[1], spec[2])
            ok = py_cap == ts_res
            report.record(cat, tid, ok, f"TS={ts_res} PY={py_cap}")

        elif kind == "cluster":
            py_cl = cluster_wall_endpoints(spec[1])
            ok = (
                _normalize_clusters(py_cl["clusters"]) == _normalize_clusters(ts_res["clusters"])
                and py_cl["endpoint_to_cluster_id"] == ts_res["endpoint_to_cluster_id"]
                and _normalize_violations(py_cl["violations"]) == _normalize_violations(ts_res["violations"])
            )
            report.record(cat, tid, ok, f"TS={ts_res['clusters']} PY={py_cl['clusters']}")

        elif kind == "dss_cluster":
            py_dc = cluster_dss_wall_corners(spec[1])
            ok = (
                _normalize_clusters(py_dc["clusters"]) == _normalize_clusters(ts_res["clusters"])
                and py_dc["endpoint_to_cluster_id"] == ts_res["endpoint_to_cluster_id"]
                and _normalize_violations(py_dc["semantic_violations"]) == _normalize_violations(ts_res["semanticViolations"])
            )
            report.record(cat, tid, ok, f"TS={len(ts_res['clusters'])} PY={len(py_dc['clusters'])}")

        elif kind == "schema":
            py_valid = validators[spec[1]].is_valid(spec[2])
            ok = py_valid == ts_res["valid"]
            report.record(cat, tid, ok, f"TS={ts_res['valid']} PY={py_valid}")

        elif kind == "dss_validate":
            py_v = _normalize_violations(validate_dss_semantics(spec[1], spec[2]))
            ts_v = _normalize_violations(ts_res["violations"])
            ok = py_v == ts_v
            report.record(cat, tid, ok, f"TS={ts_v} PY={py_v}")

        elif kind == "manifest_validate":
            _, man, env, exp_ctx, dss, dss_sha, alt, alt_sha, a_reg, m_reg = spec
            py_v = _normalize_violations(
                validate_manifest_semantics(
                    man,
                    worker_env=env,
                    expected_job_context=exp_ctx,
                    authoritative_dss=dss,
                    authoritative_dss_sha256=dss_sha,
                    authoritative_alternative=alt,
                    authoritative_alternative_sha256=alt_sha,
                    asset_registry=a_reg,
                    material_registry=m_reg,
                )
            )
            ts_v = _normalize_violations(ts_res["violations"])
            ok = py_v == ts_v
            report.record(cat, tid, ok, f"TS={ts_v} PY={py_v}")

        elif kind == "convert":
            _, dss, alt, env, exp_ctx, dss_sha, alt_sha, base_man, a_reg, m_reg = spec
            try:
                man = convert_dss_to_scene_manifest(
                    dss,
                    alt,
                    worker_env=env,
                    organization_id=exp_ctx["organization_id"],
                    version_id=exp_ctx["version_id"],
                    dss_sha256=dss_sha,
                    alternative_sha256=alt_sha,
                    expected_job_context=exp_ctx,
                    materials_library=base_man["materials_library"],
                    lighting=base_man["lighting"],
                    cameras=base_man["cameras"],
                    scene_settings=base_man["scene_settings"],
                    export_requirements=base_man["export_requirements"],
                    asset_registry=a_reg,
                    material_registry=m_reg,
                )
                jcs = canonicalize_jcs(man)
                py_res = {
                    "ok": True,
                    "manifest_id": man["manifest_id"],
                    "jcs": jcs,
                    "sha256": sha256_hex(jcs),
                }
            except Exception as exc:
                msg = str(exc)
                code = msg.split(":", 1)[0] if ":" in msg and msg.split(":", 1)[0].isupper() else None
                py_res = {"ok": False, "error_code": code, "message": msg}

            if ts_res["ok"] and py_res["ok"]:
                ok = ts_res["manifest_id"] == py_res["manifest_id"] and ts_res["jcs"] == py_res["jcs"] and ts_res["sha256"] == py_res["sha256"]
            elif not ts_res["ok"] and not py_res["ok"]:
                ok = ts_res["error_code"] == py_res["error_code"]
            else:
                ok = False
            report.record(cat, tid, ok, f"TS_ok={ts_res.get('ok')}({ts_res.get('error_code')}) PY_ok={py_res.get('ok')}({py_res.get('error_code')})")

    return report
