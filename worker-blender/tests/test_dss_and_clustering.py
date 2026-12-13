from __future__ import annotations

import math
import unittest

import tests._helpers as helpers
from designoo_contracts.geometry import (
    cluster_corner_points,
    cluster_dss_wall_corners,
    cluster_wall_endpoints,
    has_self_intersection,
    is_closed_ring_valid,
    is_polygon_strictly_inside,
    point_in_polygon_2d,
    polygon_area_shoelace,
    polygon_perimeter,
    polygons_overlap_or_touch,
)
from designoo_contracts.semantic import validate_dss_opening_placement, validate_dss_semantics


class TestDssAndClustering(unittest.TestCase):
    def test_polygon_geometry_primitives(self) -> None:
        square = [[0.0, 0.0], [4.0, 0.0], [4.0, 3.0], [0.0, 3.0], [0.0, 0.0]]
        self.assertTrue(is_closed_ring_valid(square, 0.25))
        self.assertAlmostEqual(polygon_area_shoelace(square), 12.0, places=9)
        self.assertAlmostEqual(polygon_perimeter(square), 14.0, places=9)
        self.assertFalse(has_self_intersection(square))
        self.assertTrue(point_in_polygon_2d([2.0, 1.5], square))
        self.assertFalse(point_in_polygon_2d([5.0, 1.5], square))

        bowtie = [[0.0, 0.0], [4.0, 3.0], [4.0, 0.0], [0.0, 3.0], [0.0, 0.0]]
        self.assertTrue(has_self_intersection(bowtie))

        hole = [[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0], [1.0, 1.0]]
        self.assertTrue(is_polygon_strictly_inside(hole, square))
        self.assertTrue(polygons_overlap_or_touch(square, hole))

        touching_hole = [[0.0, 1.0], [1.0, 1.0], [1.0, 2.0], [0.0, 2.0], [0.0, 1.0]]
        self.assertFalse(is_polygon_strictly_inside(touching_hole, square))

        shifted_outer = [[2.0, 1.0], [6.0, 1.0], [6.0, 4.0], [2.0, 4.0], [2.0, 1.0]]
        self.assertTrue(polygons_overlap_or_touch(square, shifted_outer))

    def test_corner_clustering_boundaries_manifold_and_z_overlap(self) -> None:
        # 0.010 m passes
        c_pass = cluster_wall_endpoints(
            [
                {"wall_id": "w1", "endpoint": "end", "xy": [5.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
                {"wall_id": "w2", "endpoint": "start", "xy": [5.0, 0.01], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            ]
        )
        self.assertEqual(len(c_pass["clusters"]), 1)
        self.assertEqual(c_pass["violations"], [])

        # 0.010001 m separates
        c_split = cluster_wall_endpoints(
            [
                {"wall_id": "w1", "endpoint": "end", "xy": [5.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
                {"wall_id": "w2", "endpoint": "start", "xy": [5.0, 0.010001], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            ]
        )
        self.assertEqual(len(c_split["clusters"]), 2)

        # Chained diameter > 0.020 m -> non-manifold
        chained = cluster_wall_endpoints(
            [
                {"wall_id": "w1", "endpoint": "start", "xy": [0.0, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
                {"wall_id": "w2", "endpoint": "start", "xy": [0.009, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
                {"wall_id": "w3", "endpoint": "start", "xy": [0.018, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
                {"wall_id": "w4", "endpoint": "start", "xy": [0.025, 0.0], "floor_id": "f0", "base_elevation_m": 0, "height_m": 3},
            ]
        )
        self.assertTrue(any(v["error_code"] == "NON_MANIFOLD_WALL_BOOLEAN" for v in chained["violations"]))

        # Same-floor Z-disjoint -> non-manifold
        z_disjoint = cluster_wall_endpoints(
            [
                {"wall_id": "w1", "endpoint": "end", "xy": [1.0, 1.0], "floor_id": "f0", "base_elevation_m": 0.0, "height_m": 2.5},
                {"wall_id": "w2", "endpoint": "start", "xy": [1.0, 1.0], "floor_id": "f0", "base_elevation_m": 2.6, "height_m": 2.5},
            ]
        )
        self.assertTrue(any(v["error_code"] == "NON_MANIFOLD_WALL_BOOLEAN" for v in z_disjoint["violations"]))

        # Pure point clustering wrapper works cleanly
        pt_cl = cluster_corner_points([[0.0, 0.0], [0.005, 0.005], [4.0, 0.0]])
        self.assertEqual(len(pt_cl["clusters"]), 2)

        # Runtime NaN rejected cleanly
        nan_cl = cluster_wall_endpoints(
            [{"wall_id": "w_nan", "endpoint": "start", "xy": [float("nan"), 0.0], "floor_id": "f0"}]
        )
        self.assertTrue(any(v["error_code"] == "INVALID_MANIFEST_SCHEMA" for v in nan_cl["violations"]))

    def test_multifloor_isolation_and_opening_placement(self) -> None:
        duplex = helpers.load_valid_scenario_bundle("duplex_multifloor_negative_elev")
        cl = cluster_dss_wall_corners(duplex["dss"])
        self.assertEqual(cl["violations"], [])
        self.assertEqual(len(cl["clusters"]), 12)
        self.assertEqual(
            {c["floor_id"] for c in cl["clusters"]},
            {"floor_basement", "floor_ground", "floor_upper"},
        )

        apt = helpers.load_valid_scenario_bundle("apartment_multiroom_mm")
        chamfer_wall = next(w for w in apt["dss"]["walls"] if w["wall_id"] == "wall_chamfer")
        chamfer_win = next(w for w in apt["dss"]["windows"] if w["window_id"] == "win_chamfer_01")
        self.assertEqual(
            validate_dss_opening_placement(
                "win_chamfer_01",
                chamfer_win["center_xy"],
                chamfer_win["offset_along_wall_m"],
                chamfer_win["width_m"]["value"],
                chamfer_wall,
            ),
            [],
        )

    def test_dss_semantic_nan_and_modulo_closure(self) -> None:
        studio = helpers.load_valid_scenario_bundle("studio_simple_m")
        self.assertEqual(validate_dss_semantics(studio["dss"], "production"), [])

        # Modulo tolerance on closure passes at 5e-7 and fails at 2e-6
        mod_pass = helpers.deep_clone(studio["dss"])
        last_pt = mod_pass["rooms"][0]["boundary"]["boundary_polygon_xy"][-1]
        last_pt[0] += 5e-7
        self.assertEqual(validate_dss_semantics(mod_pass, "production"), [])

        mod_fail = helpers.deep_clone(studio["dss"])
        mod_fail["rooms"][0]["boundary"]["boundary_polygon_xy"][-1][0] += 2e-6
        self.assertTrue(
            any(
                v.rule_id == "SEM-01" and v.error_code == "INVALID_MANIFEST_SCHEMA"
                for v in validate_dss_semantics(mod_fail, "production")
            )
        )

        nan_floor = helpers.deep_clone(studio["dss"])
        nan_floor["floors"][0]["elevation_m"] = float("nan")
        self.assertTrue(
            any(
                v.rule_id == "SEM-04" and v.error_code == "INVALID_MANIFEST_SCHEMA"
                for v in validate_dss_semantics(nan_floor, "production")
            )
        )

        inf_ceil = helpers.deep_clone(studio["dss"])
        inf_ceil["rooms"][0]["ceiling_height_m"]["value"] = math.inf
        self.assertTrue(
            any(
                v.rule_id == "SEM-01" and v.error_code == "INVALID_MANIFEST_SCHEMA"
                for v in validate_dss_semantics(inf_ceil, "production")
            )
        )

    def test_audit_regression_timestamp_lowercase_z_and_tiny_cluster_id(self) -> None:
        from designoo_contracts.semantic.dss_semantics import parse_finite_timestamp

        ts_upper = parse_finite_timestamp("2026-01-01T00:00:00.123000Z")
        ts_lower = parse_finite_timestamp("2026-01-01t00:00:00.123999z")
        self.assertIsNotNone(ts_upper)
        self.assertEqual(ts_upper, ts_lower)

        studio = helpers.load_valid_scenario_bundle("studio_simple_m")
        dss_lower_z = helpers.deep_clone(studio["dss"])
        dss_lower_z["geometry_validation"]["confirmed_at"] = (
            dss_lower_z["geometry_validation"]["confirmed_at"].replace("T", "t").replace("Z", "z")
        )
        self.assertEqual(validate_dss_semantics(dss_lower_z, "production"), [])

        tiny = cluster_wall_endpoints(
            [{"wall_id": "w1", "endpoint": "start", "xy": [5e-10, 1e-8], "floor_id": "f0", "base_elevation_m": 0.0, "height_m": 3.0}]
        )
        self.assertEqual(len(tiny["clusters"]), 1)



if __name__ == "__main__":
    unittest.main()
