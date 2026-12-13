from __future__ import annotations

import math
import unittest

import tests._helpers as helpers  # noqa: F401
from designoo_contracts.canonical import (
    DESIGNOO_UUIDV5_NAMESPACE,
    canonicalize_jcs,
    derive_manifest_id,
    safe_canonical_jcs,
    sha256_hex,
    uuidv5,
)
from designoo_contracts.errors import (
    ERROR_CODES,
    MVP_PLANNER_SUPPORTED_ROOM_TYPES,
    ROOM_TYPES,
    assert_valid_worker_env,
    is_valid_error_code,
)
from designoo_contracts.geometry import apply_transform, compute_wall_corner_cap, invert_transform
from designoo_contracts.validation import create_contract_validators


class TestStructuralAndCanonical(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validators = create_contract_validators()

    def test_error_codes_and_domain_constants(self) -> None:
        self.assertEqual(len(ERROR_CODES), 35)
        self.assertIn("ASSET_INACTIVE", ERROR_CODES)
        self.assertIn("ALTERNATIVE_NOT_APPROVED", ERROR_CODES)
        self.assertIn("NON_MANIFOLD_WALL_BOOLEAN", ERROR_CODES)
        self.assertIn("FORBIDDEN_TENANT_ACCESS", ERROR_CODES)
        self.assertTrue(is_valid_error_code("ASSET_INACTIVE"))
        self.assertFalse(is_valid_error_code("NOT_A_CODE"))

        self.assertEqual(
            MVP_PLANNER_SUPPORTED_ROOM_TYPES,
            ("living", "dining", "living_dining", "bedroom", "master_bedroom", "office"),
        )
        self.assertIn("corridor", ROOM_TYPES)
        self.assertIsNone(assert_valid_worker_env("production"))
        with self.assertRaisesRegex(ValueError, "Invalid workerEnv"):
            assert_valid_worker_env("staging")

    def test_positive_legacy_fixtures_pass_schemas(self) -> None:
        valid_dss = helpers.read_fixture_json("fixtures/dss/valid_confirmed_apt_nasr_city.mock.json")
        unconfirmed_dss = helpers.read_fixture_json(
            "fixtures/dss/valid_unconfirmed_unsupported_insunits.mock.json"
        )
        valid_alt = helpers.read_fixture_json(
            "fixtures/alternatives/valid_alternative_apt_nasr_city.mock.json"
        )
        valid_manifest = helpers.read_fixture_json(
            "fixtures/manifests/valid_manifest_apt_nasr_city.mock.json"
        )
        catalog = helpers.read_fixture_json("fixtures/catalog/valid_assets_and_materials.mock.json")

        self.validators["dss"].validate(valid_dss)
        self.validators["dss"].validate(unconfirmed_dss)
        self.validators["design-alternative"].validate(valid_alt)
        self.validators["scene-manifest"].validate(valid_manifest)
        for mat in catalog["materials"]:
            self.validators["material-registry"].validate(mat)
        for asset in catalog["assets"]:
            self.validators["asset-metadata"].validate(asset)

    def test_negative_legacy_schema_cases_rejected(self) -> None:
        neg_data = helpers.read_fixture_json("fixtures/negative/negative_cases.json")
        valid_dss = helpers.read_fixture_json("fixtures/dss/valid_confirmed_apt_nasr_city.mock.json")
        valid_manifest = helpers.read_fixture_json(
            "fixtures/manifests/valid_manifest_apt_nasr_city.mock.json"
        )

        for tc in neg_data["schema_negative_cases"]:
            base = valid_dss if tc["target_schema"] == "dss" else valid_manifest
            mutated = helpers.apply_legacy_mutation(base, tc["mutation"])
            v = self.validators["dss"] if tc["target_schema"] == "dss" else self.validators["scene-manifest"]
            self.assertFalse(
                v.is_valid(mutated),
                f"Expected schema error for {tc['case_id']}: {tc['description']}",
            )

    def test_design_alternative_not_supported_in_mvp_conditional(self) -> None:
        alt = helpers.read_fixture_json("fixtures/alternatives/valid_alternative_apt_nasr_city.mock.json")
        corridor = helpers.deep_clone(alt)
        corridor["room_id"] = "room_corridor_01"
        corridor["room_type"] = "corridor"
        corridor["planner_room_status"] = "NOT_SUPPORTED_IN_MVP"
        corridor["placements"] = []
        self.validators["design-alternative"].validate(corridor)

        corridor["placements"] = helpers.deep_clone(alt["placements"])
        self.assertFalse(self.validators["design-alternative"].is_valid(corridor))

    def test_rfc8785_vectors_edge_cases_and_uuidv5(self) -> None:
        vectors = helpers.read_fixture_json("fixtures/rfc8785_vectors.json")
        for vec in vectors:
            canonical = canonicalize_jcs(vec["input"])
            self.assertEqual(canonical, vec["expected_canonical"])
            self.assertEqual(sha256_hex(canonical), vec["expected_sha256"])

        self.assertEqual(canonicalize_jcs({"b": -0.0, "a": [2, 1]}), '{"a":[2,1],"b":0}')
        self.assertEqual(
            canonicalize_jcs({"z": 1, "a": 2, "\U0001f600": 3, "\uffff": 4}),
            '{"a":2,"z":1,"\U0001f600":3,"\uffff":4}',
        )
        with self.assertRaisesRegex(ValueError, "non-finite"):
            canonicalize_jcs({"x": float("nan")})
        with self.assertRaisesRegex(ValueError, "non-finite"):
            canonicalize_jcs([float("inf")])

        self.assertEqual(safe_canonical_jcs({"x": 1.0, "y": "ok"}), '{"x":1,"y":"ok"}')

        dss_sha = sha256_hex(helpers.read_fixture_bytes("fixtures/dss/valid_confirmed_apt_nasr_city.mock.json"))
        alt_sha = sha256_hex(
            helpers.read_fixture_bytes("fixtures/alternatives/valid_alternative_apt_nasr_city.mock.json")
        )
        manifest = helpers.read_fixture_json("fixtures/manifests/valid_manifest_apt_nasr_city.mock.json")
        self.assertEqual(dss_sha, manifest["provenance_trace"]["dss_sha256"])
        self.assertEqual(alt_sha, manifest["provenance_trace"]["alternative_sha256"])

        expected_id = derive_manifest_id(
            manifest["job_context"]["project_id"],
            manifest["job_context"]["version_id"],
            manifest["job_context"]["alternative_id"],
            dss_sha,
            alt_sha,
        )
        self.assertEqual(manifest["manifest_id"], expected_id)
        self.assertEqual(
            uuidv5(DESIGNOO_UUIDV5_NAMESPACE, "proj:ver:alt:dss:altsha"),
            uuidv5(DESIGNOO_UUIDV5_NAMESPACE, "proj:ver:alt:dss:altsha"),
        )

    def test_coordinate_transforms_and_corner_caps(self) -> None:
        src = (423.75, -189.25)
        fwd = apply_transform(src, 0.01, 37.5, (-1.5, -2.0))
        rev = invert_transform(fwd, 0.01, 37.5, (-1.5, -2.0))
        self.assertLessEqual(abs(rev[0] - src[0]), 1e-9)
        self.assertLessEqual(abs(rev[1] - src[1]), 1e-9)
        self.assertTrue(math.isfinite(fwd[0]) and math.isfinite(fwd[1]))

        corner_fixture = helpers.read_fixture_json("fixtures/dss/corner_join_l_shape.mock.json")
        cap = compute_wall_corner_cap(corner_fixture["walls"][0], corner_fixture["walls"][1])
        self.assertEqual(cap["centerline_bbox"], corner_fixture["expected_centerline_bbox"])
        self.assertEqual(cap["corner_cap_polygon_xy"], corner_fixture["expected_corner_cap_polygon_xy"])

        acute = compute_wall_corner_cap(
            {"start_xy": [0, 0], "end_xy": [4, 0], "thickness_m": 0.2},
            {"start_xy": [0, 0], "end_xy": [3, 1], "thickness_m": 0.2},
        )
        self.assertEqual(len(acute["corner_cap_polygon_xy"]), 5)


if __name__ == "__main__":
    unittest.main()
