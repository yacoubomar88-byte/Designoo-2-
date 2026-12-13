from __future__ import annotations

import json
import unittest

import tests._helpers as helpers
from designoo_contracts.canonical import canonicalize_jcs, derive_manifest_id, sha256_hex
from designoo_contracts.conversion import convert_dss_to_scene_manifest
from designoo_contracts.semantic import (
    validate_expected_job_context,
    validate_manifest_semantics,
)


class TestManifestAndConversion(unittest.TestCase):
    def test_expected_job_context_and_sem14_early_halt(self) -> None:
        studio = helpers.load_valid_scenario_bundle("studio_simple_m")
        self.assertEqual(
            validate_expected_job_context(studio["expected_job_context"], require_present=True),
            [],
        )
        missing = validate_expected_job_context(None, require_present=True)
        self.assertTrue(any(v.rule_id == "SEM-14" and v.error_code == "FORBIDDEN_TENANT_ACCESS" for v in missing))

        # SEM-14 halts early before asset registry lookup when tenant mismatch occurs
        bad_ctx = helpers.deep_clone(studio["expected_job_context"])
        bad_ctx["organization_id"] = "99999999-9999-4999-8999-999999999999"
        violations = validate_manifest_semantics(
            studio["manifest"],
            worker_env="production",
            expected_job_context=bad_ctx,
            authoritative_dss=studio["dss"],
            authoritative_dss_sha256=studio["dss_sha256"],
            authoritative_alternative=studio["alternative"],
            authoritative_alternative_sha256=studio["alternative_sha256"],
            asset_registry={},
            material_registry=studio["material_registry"],
        )
        self.assertGreaterEqual(len(violations), 1)
        self.assertTrue(all(v.rule_id == "SEM-14" and v.error_code == "FORBIDDEN_TENANT_ACCESS" for v in violations))
        self.assertFalse(any(v.error_code == "ASSET_NOT_FOUND" for v in violations))

    def test_sem10_registry_precedence_order(self) -> None:
        studio = helpers.load_valid_scenario_bundle("studio_simple_m")
        asset_id = studio["manifest"]["assets_manifest"][0]["asset_id"]

        # 1. Registry omitted -> ASSET_REGISTRY_UNREACHABLE
        v_unreach = validate_manifest_semantics(
            studio["manifest"],
            worker_env="production",
            expected_job_context=studio["expected_job_context"],
            authoritative_dss=studio["dss"],
            authoritative_dss_sha256=studio["dss_sha256"],
            authoritative_alternative=studio["alternative"],
            authoritative_alternative_sha256=studio["alternative_sha256"],
            asset_registry=None,
            material_registry=studio["material_registry"],
        )
        self.assertTrue(any(v.error_code == "ASSET_REGISTRY_UNREACHABLE" for v in v_unreach))

        # 2. Missing asset -> ASSET_NOT_FOUND
        reg_missing = {k: v for k, v in studio["asset_registry"].items() if k != asset_id}
        v_not_found = validate_manifest_semantics(
            studio["manifest"],
            worker_env="production",
            expected_job_context=studio["expected_job_context"],
            authoritative_dss=studio["dss"],
            authoritative_dss_sha256=studio["dss_sha256"],
            authoritative_alternative=studio["alternative"],
            authoritative_alternative_sha256=studio["alternative_sha256"],
            asset_registry=reg_missing,
            material_registry=studio["material_registry"],
        )
        self.assertTrue(any(v.error_code == "ASSET_NOT_FOUND" for v in v_not_found))

        # 3. Inactive & unapproved asset -> ASSET_INACTIVE takes precedence over ASSET_NOT_COMMERCIAL_APPROVED
        reg_inactive = helpers.deep_clone(studio["asset_registry"])
        reg_inactive[asset_id]["is_active"] = False
        reg_inactive[asset_id]["commercial_approved"] = False
        v_inact = validate_manifest_semantics(
            studio["manifest"],
            worker_env="production",
            expected_job_context=studio["expected_job_context"],
            authoritative_dss=studio["dss"],
            authoritative_dss_sha256=studio["dss_sha256"],
            authoritative_alternative=studio["alternative"],
            authoritative_alternative_sha256=studio["alternative_sha256"],
            asset_registry=reg_inactive,
            material_registry=studio["material_registry"],
        )
        codes = {v.error_code for v in v_inact}
        self.assertIn("ASSET_INACTIVE", codes)
        self.assertNotIn("ASSET_NOT_COMMERCIAL_APPROVED", codes)

    def test_conversion_determinism_immutability_and_mep_stripping(self) -> None:
        duplex = helpers.load_valid_scenario_bundle("duplex_multifloor_negative_elev")
        dss_with_mep = helpers.deep_clone(duplex["dss"])
        dss_with_mep["rooms"][0]["mep_zones"] = [
            {
                "zone_id": "mep_1",
                "mep_type": "plumbing",
                "position_xy": [1.0, 1.0],
                "note": "Test plumbing point",
            }
        ]
        mep_dss_sha = sha256_hex(json.dumps(dss_with_mep).encode("utf-8"))
        mep_alt = helpers.deep_clone(duplex["alternative"])
        mep_alt["dss_sha256"] = mep_dss_sha
        mep_alt_sha = sha256_hex(json.dumps(mep_alt).encode("utf-8"))

        dss_snap = json.dumps(duplex["dss"])
        alt_snap = json.dumps(duplex["alternative"])

        converted = convert_dss_to_scene_manifest(
            dss_with_mep,
            mep_alt,
            worker_env="production",
            organization_id=duplex["expected_job_context"]["organization_id"],
            version_id=duplex["expected_job_context"]["version_id"],
            dss_sha256=mep_dss_sha,
            alternative_sha256=mep_alt_sha,
            expected_job_context=duplex["expected_job_context"],
            materials_library=duplex["manifest"]["materials_library"],
            lighting=duplex["manifest"]["lighting"],
            cameras=duplex["manifest"]["cameras"],
            scene_settings=duplex["manifest"]["scene_settings"],
            export_requirements=duplex["manifest"]["export_requirements"],
            asset_registry=duplex["asset_registry"],
            material_registry=duplex["material_registry"],
        )

        # mep_zones excluded from SceneManifest architecture rooms
        self.assertNotIn("mep_zones", converted["architecture"]["rooms"][0])
        self.assertEqual(
            converted["manifest_id"],
            derive_manifest_id(
                duplex["expected_job_context"]["project_id"],
                duplex["expected_job_context"]["version_id"],
                duplex["expected_job_context"]["alternative_id"],
                mep_dss_sha,
                mep_alt_sha,
            ),
        )

        # Mutate converted output deeply; source DSS/alt remain untouched
        converted["architecture"]["walls"][0]["start_xy"][0] = 999.0
        converted["architecture"]["rooms"][0]["boundary"]["boundary_polygon_xy"][0][0] = 999.0
        converted["assets_manifest"][0]["transform"]["position_xyz"][0] = 999.0
        self.assertEqual(json.dumps(duplex["dss"]), dss_snap)
        self.assertEqual(json.dumps(duplex["alternative"]), alt_snap)

    def test_empty_assets_manifest_and_nan_camera_z(self) -> None:
        studio = helpers.load_valid_scenario_bundle("studio_simple_m")
        empty_alt = helpers.deep_clone(studio["alternative"])
        empty_alt["placements"] = []
        empty_alt_sha = sha256_hex(json.dumps(empty_alt).encode("utf-8"))

        empty_man = helpers.deep_clone(studio["manifest"])
        empty_man["assets_manifest"] = []
        empty_man["provenance_trace"]["alternative_sha256"] = empty_alt_sha
        empty_man["manifest_id"] = derive_manifest_id(
            empty_man["job_context"]["project_id"],
            empty_man["job_context"]["version_id"],
            empty_man["job_context"]["alternative_id"],
            studio["dss_sha256"],
            empty_alt_sha,
        )
        self.assertEqual(
            validate_manifest_semantics(
                empty_man,
                worker_env="production",
                expected_job_context=studio["expected_job_context"],
                authoritative_dss=studio["dss"],
                authoritative_dss_sha256=studio["dss_sha256"],
                authoritative_alternative=empty_alt,
                authoritative_alternative_sha256=empty_alt_sha,
                asset_registry=studio["asset_registry"],
                material_registry=studio["material_registry"],
            ),
            [],
        )

        nan_cam = helpers.deep_clone(studio["manifest"])
        nan_cam["cameras"][0]["position_xyz"][2] = float("nan")
        v_cam = validate_manifest_semantics(
            nan_cam,
            worker_env="production",
            expected_job_context=studio["expected_job_context"],
            authoritative_dss=studio["dss"],
            authoritative_dss_sha256=studio["dss_sha256"],
            authoritative_alternative=studio["alternative"],
            authoritative_alternative_sha256=studio["alternative_sha256"],
            asset_registry=studio["asset_registry"],
            material_registry=studio["material_registry"],
        )
        self.assertTrue(any(v.rule_id == "SEM-09" and v.error_code == "CAMERA_OUTSIDE_ROOM" for v in v_cam))


if __name__ == "__main__":
    unittest.main()
