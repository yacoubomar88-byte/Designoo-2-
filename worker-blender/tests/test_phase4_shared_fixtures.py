from __future__ import annotations

import json
import unittest

import tests._helpers as helpers
from designoo_contracts.canonical import canonicalize_jcs, derive_manifest_id, sha256_hex
from designoo_contracts.conversion import convert_dss_to_scene_manifest
from designoo_contracts.geometry import cluster_dss_wall_corners
from designoo_contracts.semantic import (
    validate_dss_semantics,
    validate_expected_job_context,
    validate_manifest_semantics,
)
from designoo_contracts.validation import create_contract_validators


class TestPhase4SharedFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validators = create_contract_validators()

    def test_valid_catalog_and_all_four_bundles(self) -> None:
        catalog, _, _ = helpers.load_valid_catalog_registries()
        self.assertEqual(len(catalog["materials"]), 5)
        self.assertEqual(len(catalog["assets"]), 3)
        for mat in catalog["materials"]:
            self.assertTrue(self.validators["material-registry"].is_valid(mat))
        for asset in catalog["assets"]:
            self.assertTrue(self.validators["asset-metadata"].is_valid(asset))

        for name in helpers.SCENARIO_NAMES:
            b = helpers.load_valid_scenario_bundle(name)
            self.assertTrue(self.validators["dss"].is_valid(b["dss"]), f"{name}/dss.json invalid")
            self.assertTrue(
                self.validators["design-alternative"].is_valid(b["alternative"]),
                f"{name}/alternative.json invalid",
            )
            self.assertTrue(
                self.validators["scene-manifest"].is_valid(b["manifest"]),
                f"{name}/manifest.json invalid",
            )
            self.assertEqual(b["manifest"]["manifest_id"], derive_manifest_id(
                b["expected_job_context"]["project_id"],
                b["expected_job_context"]["version_id"],
                b["expected_job_context"]["alternative_id"],
                b["dss_sha256"],
                b["alternative_sha256"],
            ))
            self.assertEqual(validate_expected_job_context(b["expected_job_context"], require_present=True), [])

            cl = cluster_dss_wall_corners(b["dss"])
            self.assertEqual(cl["violations"], [], f"{name} clustering violations")
            self.assertTrue(all(c["is_manifold"] for c in cl["clusters"]))

            for env in ("dev", "pilot", "production"):
                self.assertEqual(validate_dss_semantics(b["dss"], env), [])
                self.assertEqual(
                    validate_manifest_semantics(
                        b["manifest"],
                        worker_env=env,
                        expected_job_context=b["expected_job_context"],
                        authoritative_dss=b["dss"],
                        authoritative_dss_sha256=b["dss_sha256"],
                        authoritative_alternative=b["alternative"],
                        authoritative_alternative_sha256=b["alternative_sha256"],
                        asset_registry=b["asset_registry"],
                        material_registry=b["material_registry"],
                    ),
                    [],
                )
                converted = convert_dss_to_scene_manifest(
                    b["dss"],
                    b["alternative"],
                    worker_env=env,
                    organization_id=b["expected_job_context"]["organization_id"],
                    version_id=b["expected_job_context"]["version_id"],
                    dss_sha256=b["dss_sha256"],
                    alternative_sha256=b["alternative_sha256"],
                    expected_job_context=b["expected_job_context"],
                    materials_library=b["manifest"]["materials_library"],
                    lighting=b["manifest"]["lighting"],
                    cameras=b["manifest"]["cameras"],
                    scene_settings=b["manifest"]["scene_settings"],
                    export_requirements=b["manifest"]["export_requirements"],
                    asset_registry=b["asset_registry"],
                    material_registry=b["material_registry"],
                )
                self.assertEqual(canonicalize_jcs(converted), canonicalize_jcs(b["manifest"]))

    def test_tolerance_boundary_variants(self) -> None:
        b = helpers.load_valid_scenario_bundle("tolerance_boundaries")

        inf_alt = helpers.read_fixture_json(
            "tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json"
        )
        inf_sha = sha256_hex(
            helpers.read_fixture_bytes("tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json")
        )
        self.assertTrue(self.validators["design-alternative"].is_valid(inf_alt))
        with self.assertRaisesRegex(ValueError, "LAYOUT_RULE_VALIDATION_FAILED"):
            convert_dss_to_scene_manifest(
                b["dss"],
                inf_alt,
                worker_env="production",
                organization_id=b["expected_job_context"]["organization_id"],
                version_id=b["expected_job_context"]["version_id"],
                dss_sha256=b["dss_sha256"],
                alternative_sha256=inf_sha,
                expected_job_context={**b["expected_job_context"], "alternative_id": inf_alt["alternative_id"]},
                materials_library=b["manifest"]["materials_library"],
                lighting=b["manifest"]["lighting"],
                cameras=b["manifest"]["cameras"],
                scene_settings=b["manifest"]["scene_settings"],
                export_requirements=b["manifest"]["export_requirements"],
                asset_registry=b["asset_registry"],
                material_registry=b["material_registry"],
            )

        unsup_alt = helpers.read_fixture_json(
            "tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json"
        )
        unsup_sha = sha256_hex(
            helpers.read_fixture_bytes(
                "tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json"
            )
        )
        self.assertTrue(self.validators["design-alternative"].is_valid(unsup_alt))
        with self.assertRaisesRegex(ValueError, "LAYOUT_INTEGRITY_MISMATCH"):
            convert_dss_to_scene_manifest(
                b["dss"],
                unsup_alt,
                worker_env="production",
                organization_id=b["expected_job_context"]["organization_id"],
                version_id=b["expected_job_context"]["version_id"],
                dss_sha256=b["dss_sha256"],
                alternative_sha256=unsup_sha,
                expected_job_context={**b["expected_job_context"], "alternative_id": unsup_alt["alternative_id"]},
                materials_library=b["manifest"]["materials_library"],
                lighting=b["manifest"]["lighting"],
                cameras=b["manifest"]["cameras"],
                scene_settings=b["manifest"]["scene_settings"],
                export_requirements=b["manifest"]["export_requirements"],
                asset_registry=b["asset_registry"],
                material_registry=b["material_registry"],
            )

        draft_bytes = helpers.read_fixture_bytes(
            "tests/fixtures/valid/tolerance_boundaries/alternative_draft.json"
        )
        draft_alt = json.loads(draft_bytes.decode("utf-8"))
        draft_sha = sha256_hex(draft_bytes)
        dev_min = helpers.read_fixture_json(
            "tests/fixtures/valid/tolerance_boundaries/manifest_dev_minimal.json"
        )
        self.assertTrue(self.validators["design-alternative"].is_valid(draft_alt))
        self.assertTrue(self.validators["scene-manifest"].is_valid(dev_min))

        self.assertEqual(
            validate_manifest_semantics(
                dev_min,
                worker_env="dev",
                expected_job_context=dev_min["job_context"],
                authoritative_dss=b["dss"],
                authoritative_dss_sha256=b["dss_sha256"],
                authoritative_alternative=draft_alt,
                authoritative_alternative_sha256=draft_sha,
                asset_registry=b["asset_registry"],
                material_registry=b["material_registry"],
            ),
            [],
        )
        pilot_v = validate_manifest_semantics(
            dev_min,
            worker_env="pilot",
            expected_job_context=dev_min["job_context"],
            authoritative_dss=b["dss"],
            authoritative_dss_sha256=b["dss_sha256"],
            authoritative_alternative=draft_alt,
            authoritative_alternative_sha256=draft_sha,
            asset_registry=b["asset_registry"],
            material_registry=b["material_registry"],
        )
        self.assertTrue(any(v.error_code == "ALTERNATIVE_NOT_APPROVED" for v in pilot_v))
        self.assertTrue(any(v.error_code == "CAMERA_LIMIT_EXCEEDED" for v in pilot_v))

    def test_all_71_phase4_invalid_cases(self) -> None:
        catalog, asset_reg, mat_reg = helpers.load_valid_catalog_registries()

        # 1. Structural (16)
        struct_doc = helpers.read_fixture_json("tests/fixtures/invalid/structural_schema_cases.json")
        self.assertEqual(len(struct_doc["cases"]), 16)

        def resolve_base(source: str):
            if source == "valid:catalog:asset_0":
                return catalog["assets"][0]
            if source == "valid:catalog:material_0":
                return catalog["materials"][0]
            if source == "valid:tolerance_boundaries:alternative_infeasible":
                return helpers.read_fixture_json(
                    "tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json"
                )
            if source == "valid:tolerance_boundaries:alternative_unsupported_corridor":
                return helpers.read_fixture_json(
                    "tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json"
                )
            _, sc_name, doc_kind = source.split(":")
            return helpers.load_valid_scenario_bundle(sc_name)[doc_kind]

        for tc in struct_doc["cases"]:
            mutated = helpers.apply_mutation_ops(resolve_base(tc["base_source"]), tc["ops"])
            self.assertEqual(
                self.validators[tc["schema_key"]].is_valid(mutated),
                tc["expected_valid"],
                f"{tc['case_id']} failed schema expectation",
            )

        # 2. DSS Semantic (19)
        dss_doc = helpers.read_fixture_json("tests/fixtures/invalid/dss_semantic_cases.json")
        self.assertEqual(len(dss_doc["cases"]), 19)
        for tc in dss_doc["cases"]:
            b = helpers.load_valid_scenario_bundle(tc["base_bundle"])
            mutated = helpers.apply_mutation_ops(b["dss"], tc["ops"])
            vs = validate_dss_semantics(mutated, tc["worker_env"])
            self.assertTrue(
                any(v.rule_id == tc["expected"]["rule_id"] and v.error_code == tc["expected"]["error_code"] for v in vs),
                f"{tc['case_id']} expected {tc['expected']}, got {[v.to_dict() for v in vs]}",
            )

        # 3. Manifest Semantic (15)
        man_doc = helpers.read_fixture_json("tests/fixtures/invalid/manifest_semantic_cases.json")
        self.assertEqual(len(man_doc["cases"]), 15)
        for tc in man_doc["cases"]:
            b = helpers.load_valid_scenario_bundle(tc["base_bundle"])
            mutated = helpers.apply_mutation_ops(b["manifest"], tc["ops"])
            vs = validate_manifest_semantics(
                mutated,
                worker_env=tc["worker_env"],
                expected_job_context=b["expected_job_context"],
                authoritative_dss=b["dss"],
                authoritative_dss_sha256=b["dss_sha256"],
                authoritative_alternative=b["alternative"],
                authoritative_alternative_sha256=b["alternative_sha256"],
                asset_registry=asset_reg,
                material_registry=mat_reg,
            )
            self.assertTrue(
                any(v.rule_id == tc["expected"]["rule_id"] and v.error_code == tc["expected"]["error_code"] for v in vs),
                f"{tc['case_id']} expected {tc['expected']}, got {[v.to_dict() for v in vs]}",
            )

        # 4. Asset & Approval (13)
        asset_doc = helpers.read_fixture_json("tests/fixtures/invalid/asset_and_approval_cases.json")
        self.assertEqual(len(asset_doc["cases"]), 13)
        for tc in asset_doc["cases"]:
            b = helpers.load_valid_scenario_bundle(tc["base_bundle"])
            man = (
                helpers.apply_mutation_ops(b["manifest"], tc["manifest_ops"])
                if tc.get("manifest_ops")
                else helpers.deep_clone(b["manifest"])
            )
            alt = (
                helpers.apply_mutation_ops(b["alternative"], tc["alt_ops"])
                if tc.get("alt_ops")
                else helpers.deep_clone(b["alternative"])
            )
            a_reg = (
                None
                if tc.get("omit_asset_registry")
                else ({} if tc.get("clear_asset_registry") else helpers.deep_clone(asset_reg))
            )
            if a_reg is not None and tc.get("registry_asset_ops"):
                for rop in tc["registry_asset_ops"]:
                    a_reg[rop["asset_id"]] = helpers.apply_mutation_ops(
                        a_reg[rop["asset_id"]],
                        [{"path": rop["path"], "value": rop.get("value"), "delete": rop.get("delete")}],
                    )
            m_reg = None if tc.get("omit_material_registry") else helpers.deep_clone(mat_reg)
            if m_reg is not None and tc.get("registry_material_ops"):
                for mop in tc["registry_material_ops"]:
                    m_reg[mop["registry_material_id"]] = helpers.apply_mutation_ops(
                        m_reg[mop["registry_material_id"]],
                        [{"path": mop["path"], "value": mop.get("value"), "delete": mop.get("delete")}],
                    )

            vs = validate_manifest_semantics(
                man,
                worker_env=tc["worker_env"],
                expected_job_context=b["expected_job_context"],
                authoritative_dss=b["dss"],
                authoritative_dss_sha256=b["dss_sha256"],
                authoritative_alternative=alt,
                authoritative_alternative_sha256=b["alternative_sha256"],
                asset_registry=a_reg,
                material_registry=m_reg,
            )
            self.assertTrue(
                any(v.rule_id == tc["expected"]["rule_id"] and v.error_code == tc["expected"]["error_code"] for v in vs),
                f"{tc['case_id']} expected {tc['expected']}, got {[v.to_dict() for v in vs]}",
            )
            for forbidden in tc.get("forbidden_error_codes", []):
                self.assertFalse(
                    any(v.error_code == forbidden for v in vs),
                    f"{tc['case_id']} emitted forbidden code {forbidden}",
                )

        # 5. Expected Job Context (8)
        ctx_doc = helpers.read_fixture_json("tests/fixtures/invalid/expected_job_context_cases.json")
        self.assertEqual(len(ctx_doc["cases"]), 8)
        for tc in ctx_doc["cases"]:
            b = helpers.load_valid_scenario_bundle(tc["base_bundle"])
            exp_ctx = (
                None
                if tc.get("omit_expected_context")
                else (
                    helpers.apply_mutation_ops(b["expected_job_context"], tc["context_ops"])
                    if tc.get("context_ops")
                    else helpers.deep_clone(b["expected_job_context"])
                )
            )
            dss = helpers.apply_mutation_ops(b["dss"], tc["dss_ops"]) if tc.get("dss_ops") else helpers.deep_clone(b["dss"])
            alt = helpers.apply_mutation_ops(b["alternative"], tc["alt_ops"]) if tc.get("alt_ops") else helpers.deep_clone(b["alternative"])
            a_reg = {} if tc.get("clear_asset_registry") else asset_reg

            vs = validate_manifest_semantics(
                b["manifest"],
                worker_env=tc["worker_env"],
                expected_job_context=exp_ctx,
                authoritative_dss=dss,
                authoritative_dss_sha256=b["dss_sha256"],
                authoritative_alternative=alt,
                authoritative_alternative_sha256=b["alternative_sha256"],
                asset_registry=a_reg,
                material_registry=mat_reg,
            )
            self.assertTrue(
                any(v.rule_id == tc["expected"]["rule_id"] and v.error_code == tc["expected"]["error_code"] for v in vs),
                f"{tc['case_id']} expected {tc['expected']}, got {[v.to_dict() for v in vs]}",
            )
            for forbidden in tc.get("forbidden_error_codes", []):
                self.assertFalse(
                    any(v.error_code == forbidden for v in vs),
                    f"{tc['case_id']} emitted forbidden code {forbidden}",
                )


if __name__ == "__main__":
    unittest.main()
