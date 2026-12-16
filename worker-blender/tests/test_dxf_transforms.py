from __future__ import annotations

import importlib.util
import math
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf.transforms import (  # noqa: E402
    DxfTransformDependencyError,
    TransformedArcGeometry,
    TransformedCircleGeometry,
    TransformedEllipseGeometry,
    analyze_matrix44,
    build_insert_matrix44,
    canonicalize_plane_normal,
    chain_matrices,
    identity_matrix44,
    matrix44_row_major,
    minsert_instance_matrix44,
    ocs_point_to_wcs,
    ocs_to_wcs_matrix44,
    ocs_to_world_matrix44,
    scale_matrix44,
    transform_arc_from_ocs,
    transform_bulge_segment_from_ocs,
    transform_circle_from_ocs,
    transform_direction,
    transform_ellipse_from_wcs,
    transform_point,
    transform_points,
    validate_extrusion,
    validate_matrix44,
)

EXPECTED_EZDXF_VERSION = "1.4.5"
HAS_EZDXF = importlib.util.find_spec("ezdxf") is not None
REQUIRE_LIVE_EZDXF = os.environ.get("DESIGNOO_REQUIRE_LIVE_EZDXF") == "1"
TOL = 1e-9


def _require_ezdxf_exact():
    import ezdxf  # type: ignore[import-not-found]

    detected = getattr(ezdxf, "__version__", None)
    if detected != EXPECTED_EZDXF_VERSION:
        raise AssertionError(
            f"P2.2 live transform tests require ezdxf=={EXPECTED_EZDXF_VERSION}, found {detected!r}"
        )
    return ezdxf


class TestTransformsStdlibAndDependencyGate(unittest.TestCase):
    """Stdlib checks verifying import safety, pure validation, and fail-closed missing ezdxf gate."""

    def test_pure_validators_without_ezdxf(self) -> None:
        self.assertEqual(canonicalize_plane_normal((0.0, 0.0, -5.0)), (0.0, 0.0, 1.0))
        self.assertEqual(canonicalize_plane_normal((0.0, -2.0, 0.0)), (0.0, 1.0, 0.0))
        self.assertEqual(canonicalize_plane_normal((-3.0, 0.0, 0.0)), (1.0, 0.0, 0.0))
        self.assertEqual(validate_extrusion((0.0, 0.0, 4.0)), (0.0, 0.0, 1.0))
        with self.assertRaises(ValueError):
            validate_extrusion((0.0, 0.0, 0.0))

    def test_missing_ezdxf_fails_closed_or_passes_when_installed(self) -> None:
        if HAS_EZDXF:
            ezdxf = _require_ezdxf_exact()
            self.assertEqual(ezdxf.__version__, EXPECTED_EZDXF_VERSION)
            return

        if REQUIRE_LIVE_EZDXF:
            self.fail(
                "DESIGNOO_REQUIRE_LIVE_EZDXF=1 is set, but 'ezdxf' is not installed in this environment"
            )

        with self.assertRaises(DxfTransformDependencyError):
            identity_matrix44()
        with self.assertRaises(DxfTransformDependencyError):
            ocs_to_wcs_matrix44((0.0, 0.0, 1.0))
        with self.assertRaises(DxfTransformDependencyError):
            build_insert_matrix44(insert_point=(1.0, 2.0, 3.0))


@unittest.skipUnless(HAS_EZDXF, "Requires live ezdxf==1.4.5 (not installed in container)")
class TestTransformsLiveEzdxf(unittest.TestCase):
    """Live tests against ezdxf 1.4.5 exercising designoo_dxf.transforms directly."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    def _assert_vec3_close(self, actual: tuple[float, float, float], expected: tuple[float, float, float]) -> None:
        for idx in range(3):
            self.assertAlmostEqual(actual[idx], expected[idx], delta=TOL)

    def test_ocs_to_wcs_matrix44_matches_ezdxf_ocs_without_transpose(self) -> None:
        extrusions = (
            (0.0, 0.0, 1.0),
            (0.0, 0.0, -1.0),
            (0.01, 0.01, 1.0),  # inside < 1/64 Arbitrary Axis threshold
            (0.02, 0.0, 1.0),  # outside >= 1/64 threshold
            (1.0, 1.0, 1.0),
            (0.3, -0.7, 0.6),
        )
        samples = ((0.0, 0.0, 0.0), (3.5, -2.25, 1.75), (-1.0, 4.0, -0.8))
        for ext in extrusions:
            ocs = self.ezdxf.math.OCS(ext)
            m = ocs_to_wcs_matrix44(ext)
            for pt in samples:
                via_m = transform_point(m, pt)
                via_ocs = ocs_point_to_wcs(pt, ext)
                expected = tuple(float(c) for c in ocs.to_wcs(pt))
                self._assert_vec3_close(via_m, expected)  # type: ignore[arg-type]
                self._assert_vec3_close(via_ocs, expected)  # type: ignore[arg-type]

    def test_build_insert_matrix44_matches_ezdxf_blockref_and_preserves_z(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new(name="FURN_UNIT")
        blk.add_line((0.0, 0.0, 0.5), (2.0, 1.0, 1.5))

        cases = (
            dict(insert_point=(10.0, 20.0, 3.0), xscale=1.0, yscale=1.0, zscale=1.0, rotation_deg=0.0, extrusion=(0.0, 0.0, 1.0)),
            dict(insert_point=(5.0, -4.0, 2.5), xscale=2.0, yscale=2.0, zscale=2.0, rotation_deg=45.0, extrusion=(0.0, 0.0, 1.0)),
            dict(insert_point=(1.5, 2.5, -1.0), xscale=-1.0, yscale=2.5, zscale=1.5, rotation_deg=30.0, extrusion=(0.0, 0.0, 1.0)),
            dict(insert_point=(2.0, 3.0, 4.0), xscale=1.5, yscale=0.5, zscale=2.0, rotation_deg=60.0, extrusion=(0.3, -0.4, 0.85)),
        )
        local_pts = [(0.0, 0.0, 0.5), (2.0, 1.0, 1.5), (-1.2, 0.4, -0.75)]
        msp = doc.modelspace()
        for idx, params in enumerate(cases):
            ins = msp.add_blockref(
                "FURN_UNIT",
                params["insert_point"],
                dxfattribs={
                    "xscale": params["xscale"],
                    "yscale": params["yscale"],
                    "zscale": params["zscale"],
                    "rotation": params["rotation_deg"],
                    "extrusion": params["extrusion"],
                },
            )
            m_ours = build_insert_matrix44(
                insert_point=params["insert_point"],  # type: ignore[arg-type]
                xscale=params["xscale"],  # type: ignore[arg-type]
                yscale=params["yscale"],  # type: ignore[arg-type]
                zscale=params["zscale"],  # type: ignore[arg-type]
                rotation_deg=params["rotation_deg"],  # type: ignore[arg-type]
                extrusion=params["extrusion"],  # type: ignore[arg-type]
            )
            m_ez = ins.matrix44()
            for pt in local_pts:
                got = transform_point(m_ours, pt)
                exp = tuple(float(c) for c in m_ez.transform(pt))
                self._assert_vec3_close(got, exp)  # type: ignore[arg-type]

            # Z coordinate is preserved when local z != 0
            got_pts = transform_points(m_ours, local_pts)
            self.assertEqual(len(got_pts), len(local_pts), f"case {idx}")
            self.assertTrue(any(abs(p[2]) > 1e-3 for p in got_pts))

    def test_nested_chain_minsert_and_caller_immutability(self) -> None:
        m_child = build_insert_matrix44(insert_point=(2.0, 0.0, 0.0), rotation_deg=90.0)
        m_parent = build_insert_matrix44(insert_point=(10.0, 5.0, 1.0), xscale=2.0, yscale=2.0, zscale=2.0, rotation_deg=0.0)
        row_before = matrix44_row_major(m_child)

        # child applies first, parent second
        m_nested = chain_matrices(m_child, m_parent)
        self.assertEqual(matrix44_row_major(m_child), row_before)  # never mutated

        pt_local = [1.0, 0.0, 0.5]
        expected_after_child = (2.0, 1.0, 0.5)
        expected_world = (10.0 + 2.0 * expected_after_child[0], 5.0 + 2.0 * expected_after_child[1], 1.0 + 2.0 * expected_after_child[2])
        self._assert_vec3_close(transform_point(m_nested, pt_local), expected_world)
        self.assertEqual(pt_local, [1.0, 0.0, 0.5])

        # MINSERT (row=1, col=2) grid offset before insert matrix
        m_grid = minsert_instance_matrix44(
            m_parent,
            row=1,
            col=2,
            row_spacing=3.0,
            column_spacing=4.0,
        )
        # local (0,0,0) -> grid offset (8, 3, 0) -> parent scale*2 + translate(10,5,1) -> (26, 11, 1)
        self._assert_vec3_close(transform_point(m_grid, (0.0, 0.0, 0.0)), (26.0, 11.0, 1.0))

        # ocs_to_world_matrix44 with mm->m unit scale
        m_world_mm = ocs_to_world_matrix44((0.0, 0.0, 1.0), insert_matrix=m_parent, unit_scale=0.001)
        self._assert_vec3_close(transform_point(m_world_mm, (0.0, 0.0, 0.0)), (0.010, 0.005, 0.001))

        # validate_matrix44 accepts sequence and clones Matrix44
        m_copy = validate_matrix44(m_child)
        self.assertIsNot(m_copy, m_child)
        m_from_list = validate_matrix44(list(row_before))
        self.assertEqual(matrix44_row_major(m_from_list), row_before)

    def test_analyze_matrix44_classification(self) -> None:
        a_ident = analyze_matrix44(identity_matrix44())
        self.assertTrue(a_ident.is_identity)
        self.assertFalse(a_ident.has_non_uniform_scale)
        self.assertFalse(a_ident.is_mirrored)
        self.assertTrue(a_ident.is_2d_conformal)
        self.assertFalse(a_ident.is_singular_2d)

        a_uniform = analyze_matrix44(scale_matrix44(0.001))
        self.assertFalse(a_uniform.is_identity)
        self.assertFalse(a_uniform.has_non_uniform_scale)
        self.assertTrue(a_uniform.is_2d_conformal)

        a_mirror = analyze_matrix44(build_insert_matrix44(xscale=-1.0, yscale=1.0, zscale=1.0))
        self.assertTrue(a_mirror.is_mirrored)
        self.assertTrue(a_mirror.is_2d_conformal)
        self.assertTrue(a_mirror.summary.is_mirrored)

        a_nonuniform = analyze_matrix44(build_insert_matrix44(xscale=2.0, yscale=1.0, zscale=1.0))
        self.assertTrue(a_nonuniform.has_non_uniform_scale)
        self.assertFalse(a_nonuniform.is_2d_conformal)
        self.assertFalse(a_nonuniform.is_singular_2d)

        a_sing = analyze_matrix44(build_insert_matrix44(xscale=0.0, yscale=1.0, zscale=1.0))
        self.assertTrue(a_sing.is_singular_2d)
        self.assertTrue(a_sing.is_singular_3d)
        self.assertFalse(a_sing.is_2d_conformal)

        dir_scaled = transform_direction(build_insert_matrix44(insert_point=(99.0, 88.0, 77.0), xscale=3.0), (1.0, 0.0, 0.0))
        self._assert_vec3_close(dir_scaled, (3.0, 0.0, 0.0))

    def test_transform_arc_circle_ellipse_and_bulge(self) -> None:
        # 1. Conformal rotated/mirrored ARC stays circular arc and preserves winding & sweep
        m_mirror = build_insert_matrix44(insert_point=(10.0, 0.0, 0.0), xscale=-2.0, yscale=2.0, rotation_deg=0.0)
        arc_mirrored = transform_arc_from_ocs((1.0, 0.0, 0.0), 1.0, 0.0, 90.0, insert_matrix=m_mirror)
        self.assertIsInstance(arc_mirrored, TransformedArcGeometry)
        assert isinstance(arc_mirrored, TransformedArcGeometry)
        self.assertAlmostEqual(arc_mirrored.radius, 2.0, delta=TOL)
        self.assertAlmostEqual(arc_mirrored.sweep_angle_deg, 90.0, delta=TOL)
        self.assertFalse(arc_mirrored.is_ccw)
        self._assert_vec3_close(arc_mirrored.center_xyz, (8.0, 0.0, 0.0))
        self._assert_vec3_close(arc_mirrored.start_xyz, (6.0, 0.0, 0.0))
        self._assert_vec3_close(arc_mirrored.end_xyz, (8.0, 2.0, 0.0))

        # 2. Non-uniform scale promotes ARC & CIRCLE to analytic ELLIPSE (no silent circle distortion)
        m_nonuniform = build_insert_matrix44(xscale=3.0, yscale=1.0, zscale=1.0, rotation_deg=90.0)
        arc_ell = transform_arc_from_ocs((0.0, 0.0, 0.0), 2.0, 0.0, 90.0, insert_matrix=m_nonuniform)
        self.assertIsInstance(arc_ell, TransformedEllipseGeometry)
        assert isinstance(arc_ell, TransformedEllipseGeometry)
        self.assertTrue(arc_ell.was_converted_from_circular)
        self.assertFalse(arc_ell.is_full_ellipse)
        self._assert_vec3_close(arc_ell.start_xyz, (0.0, 6.0, 0.0))
        self._assert_vec3_close(arc_ell.end_xyz, (-2.0, 0.0, 0.0))

        circ_ok = transform_circle_from_ocs((1.0, 2.0, 3.0), 100.0, unit_scale=0.001)
        self.assertIsInstance(circ_ok, TransformedCircleGeometry)
        assert isinstance(circ_ok, TransformedCircleGeometry)
        self._assert_vec3_close(circ_ok.center_xyz, (0.001, 0.002, 0.003))
        self.assertAlmostEqual(circ_ok.radius, 0.1, delta=TOL)

        circ_ell = transform_circle_from_ocs((0.0, 0.0, 0.0), 1.0, insert_matrix=m_nonuniform)
        self.assertIsInstance(circ_ell, TransformedEllipseGeometry)
        assert isinstance(circ_ell, TransformedEllipseGeometry)
        self.assertTrue(circ_ell.is_full_ellipse)
        self.assertAlmostEqual(circ_ell.ratio, 1.0 / 3.0, delta=TOL)

        # 3. Direct ELLIPSE with wrap-around parameters
        ell_partial = transform_ellipse_from_wcs(
            center_wcs=(1.0, 1.0, 0.5),
            major_axis_wcs=(2.0, 0.0, 0.0),
            ratio=0.5,
            start_param=1.5 * math.pi,
            end_param=0.5 * math.pi,
            unit_scale=0.01,
        )
        self.assertFalse(ell_partial.is_full_ellipse)
        self._assert_vec3_close(ell_partial.center_xyz, (0.01, 0.01, 0.005))
        # P(1.5*pi) = ((1,1,0.5) + (0,-1,0)) * 0.01 = (0.01, 0.0, 0.005)
        self._assert_vec3_close(ell_partial.start_xyz, (0.01, 0.0, 0.005))
        # P(0.5*pi) = ((1,1,0.5) + (0,+1,0)) * 0.01 = (0.01, 0.02, 0.005); P(0) = (0.03, 0.01, 0.005) is midpoint
        self._assert_vec3_close(ell_partial.end_xyz, (0.01, 0.02, 0.005))
        mid_pt = (
            ell_partial.center_xyz[0] + math.cos(0.0) * ell_partial.major_axis_xyz[0] + math.sin(0.0) * ell_partial.minor_axis_xyz[0],
            ell_partial.center_xyz[1] + math.cos(0.0) * ell_partial.major_axis_xyz[1] + math.sin(0.0) * ell_partial.minor_axis_xyz[1],
            ell_partial.center_xyz[2] + math.cos(0.0) * ell_partial.major_axis_xyz[2] + math.sin(0.0) * ell_partial.minor_axis_xyz[2],
        )
        self._assert_vec3_close(mid_pt, (0.03, 0.01, 0.005))

        # 4. Bulge segments: +1.0 CCW semicircle, -1.0 CW semicircle, and non-uniform promotion
        bulge_ccw = transform_bulge_segment_from_ocs((0.0, 0.0), (2.0, 0.0), 1.0, elevation=0.25)
        self.assertIsInstance(bulge_ccw, TransformedArcGeometry)
        assert isinstance(bulge_ccw, TransformedArcGeometry)
        self.assertTrue(bulge_ccw.is_ccw)
        self.assertAlmostEqual(bulge_ccw.sweep_angle_deg, 180.0, delta=TOL)
        self._assert_vec3_close(bulge_ccw.center_xyz, (1.0, 0.0, 0.25))

        bulge_cw = transform_bulge_segment_from_ocs((0.0, 0.0), (2.0, 0.0), -1.0, elevation=0.25)
        self.assertIsInstance(bulge_cw, TransformedArcGeometry)
        assert isinstance(bulge_cw, TransformedArcGeometry)
        self.assertFalse(bulge_cw.is_ccw)

        bulge_ell = transform_bulge_segment_from_ocs((0.0, 0.0), (2.0, 0.0), 1.0, insert_matrix=m_nonuniform)
        self.assertIsInstance(bulge_ell, TransformedEllipseGeometry)
        assert isinstance(bulge_ell, TransformedEllipseGeometry)
        self.assertTrue(bulge_ell.was_converted_from_circular)

        # 5. Singular transform rejection on ARC/CIRCLE/bulge
        m_sing = build_insert_matrix44(xscale=0.0, yscale=1.0)
        with self.assertRaises(ValueError):
            transform_arc_from_ocs((0.0, 0.0, 0.0), 1.0, 0.0, 90.0, insert_matrix=m_sing)
        with self.assertRaises(ValueError):
            transform_circle_from_ocs((0.0, 0.0, 0.0), 1.0, insert_matrix=m_sing)
        with self.assertRaises(ValueError):
            transform_bulge_segment_from_ocs((0.0, 0.0), (2.0, 0.0), 1.0, insert_matrix=m_sing)


if __name__ == "__main__":
    unittest.main()
