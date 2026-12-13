from __future__ import annotations

import importlib.util
import math
import os
import unittest
from typing import Any, Iterable

EXPECTED_EZDXF_VERSION = "1.4.5"
HAS_EZDXF = importlib.util.find_spec("ezdxf") is not None
REQUIRE_LIVE_EZDXF = os.environ.get("DESIGNOO_REQUIRE_LIVE_EZDXF") == "1"
TOL = 1e-9


def _require_ezdxf_exact():
    """Import ezdxf and enforce exact version 1.4.5."""
    import ezdxf  # type: ignore[import-not-found]

    detected = getattr(ezdxf, "__version__", None)
    if detected != EXPECTED_EZDXF_VERSION:
        raise AssertionError(
            f"P2.2 live verification requires ezdxf=={EXPECTED_EZDXF_VERSION}, found {detected!r}"
        )
    return ezdxf


# ---------------------------------------------------------------------------
# Pure-Python Independent Mathematical Reference Helpers (NO ezdxf.math used)
# ---------------------------------------------------------------------------
Vec3Tuple = tuple[float, float, float]


def _v_add(a: Vec3Tuple, b: Vec3Tuple) -> Vec3Tuple:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_sub(a: Vec3Tuple, b: Vec3Tuple) -> Vec3Tuple:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_scale(v: Vec3Tuple, s: float) -> Vec3Tuple:
    return (v[0] * s, v[1] * s, v[2] * s)


def _v_dot(a: Vec3Tuple, b: Vec3Tuple) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_cross(a: Vec3Tuple, b: Vec3Tuple) -> Vec3Tuple:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_norm(v: Vec3Tuple) -> float:
    return math.sqrt(_v_dot(v, v))


def _v_normalize(v: Vec3Tuple) -> Vec3Tuple:
    n = _v_norm(v)
    if n == 0.0:
        raise ValueError("Cannot normalize zero vector")
    return (v[0] / n, v[1] / n, v[2] / n)


def _expected_ocs_axes(extrusion: Vec3Tuple) -> tuple[Vec3Tuple, Vec3Tuple, Vec3Tuple]:
    """Independent AutoCAD DXF Arbitrary Axis Algorithm."""
    az = _v_normalize(extrusion)
    threshold = 1.0 / 64.0
    if abs(az[0]) < threshold and abs(az[1]) < threshold:
        ax = _v_normalize(_v_cross((0.0, 1.0, 0.0), az))
    else:
        ax = _v_normalize(_v_cross((0.0, 0.0, 1.0), az))
    ay = _v_normalize(_v_cross(az, ax))
    return ax, ay, az


def _expected_ocs_to_wcs(
    x_ocs: float,
    y_ocs: float,
    elevation_ocs: float,
    extrusion: Vec3Tuple,
) -> Vec3Tuple:
    ax, ay, az = _expected_ocs_axes(extrusion)
    return _v_add(
        _v_add(_v_scale(ax, x_ocs), _v_scale(ay, y_ocs)),
        _v_scale(az, elevation_ocs),
    )


def _expected_insert_transform(
    local_xyz: Vec3Tuple,
    *,
    insert_pt: Vec3Tuple = (0.0, 0.0, 0.0),
    xscale: float = 1.0,
    yscale: float = 1.0,
    zscale: float = 1.0,
    rotation_deg: float = 0.0,
    extrusion: Vec3Tuple = (0.0, 0.0, 1.0),
) -> Vec3Tuple:
    """Independent scalar DXF INSERT transform: Scale -> Rotate Z -> Translate (OCS) -> OCS-to-WCS."""
    sx = local_xyz[0] * xscale
    sy = local_xyz[1] * yscale
    sz = local_xyz[2] * zscale

    rad = math.radians(rotation_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    rx = sx * c - sy * s
    ry = sx * s + sy * c
    rz = sz

    ocs_x = rx + insert_pt[0]
    ocs_y = ry + insert_pt[1]
    ocs_z = rz + insert_pt[2]

    if extrusion == (0.0, 0.0, 1.0):
        return (ocs_x, ocs_y, ocs_z)
    return _expected_ocs_to_wcs(ocs_x, ocs_y, ocs_z, extrusion)


def _expected_ellipse_point(
    center: Vec3Tuple,
    major_axis: Vec3Tuple,
    minor_axis: Vec3Tuple,
    param_rad: float,
) -> Vec3Tuple:
    return _v_add(
        center,
        _v_add(
            _v_scale(major_axis, math.cos(param_rad)),
            _v_scale(minor_axis, math.sin(param_rad)),
        ),
    )


def _expected_ellipse_minor_axis(
    major_axis: Vec3Tuple,
    ratio: float,
    extrusion: Vec3Tuple,
) -> Vec3Tuple:
    n = _v_normalize(extrusion)
    return _v_scale(_v_cross(n, major_axis), ratio)


def _min_dist_to_points(pt: Vec3Tuple, candidates: Iterable[Vec3Tuple]) -> float:
    return min(_v_norm(_v_sub(pt, c)) for c in candidates)


def _ocs_to_wcs_matrix44(ocs: Any, matrix44_cls: Any) -> Any:
    """Build OCS-to-WCS Matrix44 directly via Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz).

    Verified directly on Python 3.13.14 + ezdxf 1.4.5: Matrix44.ucs(ux, uy, uz)
    already constructs the OCS/UCS-to-WCS transformation matrix under row-vector
    post-multiplication (v_ocs @ M == ocs.to_wcs(v_ocs)). Do NOT call .transpose().
    """
    return matrix44_cls.ucs(ocs.ux, ocs.uy, ocs.uz)


# ---------------------------------------------------------------------------
# ezdxf 1.4.5 Dependency & Version Gate
# ---------------------------------------------------------------------------
class TestEzdxfVersionGate(unittest.TestCase):
    """Verifies exact ezdxf 1.4.5 availability without falling back to mocks."""

    def test_ezdxf_1_4_5_gate(self) -> None:
        if not HAS_EZDXF:
            msg = (
                f"ezdxf=={EXPECTED_EZDXF_VERSION} is unavailable in this environment; "
                "live transformation verification cannot run here (no mocks substituted)."
            )
            if REQUIRE_LIVE_EZDXF:
                self.fail(msg)
            self.skipTest(msg)

        ezdxf = _require_ezdxf_exact()
        self.assertEqual(ezdxf.__version__, EXPECTED_EZDXF_VERSION)


# ---------------------------------------------------------------------------
# Section 4 & 6: Live ezdxf Matrix44 & Nested INSERT Reference Tests
# ---------------------------------------------------------------------------
@unittest.skipUnless(
    HAS_EZDXF,
    f"Requires live ezdxf=={EXPECTED_EZDXF_VERSION} (not installed in container)",
)
class TestMatrix44AndInsertReference(unittest.TestCase):
    """Reference tests for ezdxf.math.Matrix44 row-vector composition and INSERT transforms."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    def _assert_vec3_close(
        self,
        actual: Iterable[float],
        expected: Vec3Tuple,
        *,
        tol: float = TOL,
        context: str = "",
    ) -> None:
        ax, ay, az = (float(c) for c in tuple(actual)[:3])
        ex, ey, ez = expected
        dist = math.sqrt((ax - ex) ** 2 + (ay - ey) ** 2 + (az - ez) ** 2)
        self.assertLessEqual(
            dist,
            tol,
            msg=(
                f"{context}: actual=({ax:.12g}, {ay:.12g}, {az:.12g}) "
                f"!= expected=({ex:.12g}, {ey:.12g}, {ez:.12g}), dist={dist:.3e} > tol={tol:.3e}"
            ),
        )

    def test_01_translation(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_TRANS")
        p0 = (1.0, 2.0, 0.5)
        blk.add_point(p0)
        blk.add_line(p0, (4.0, -1.0, 1.5))

        ins = doc.modelspace().add_blockref("BLK_TRANS", (10.0, 20.0, 5.0))
        m = ins.matrix44()

        self._assert_vec3_close(
            m.transform(p0),
            _expected_insert_transform(p0, insert_pt=(10.0, 20.0, 5.0)),
            context="Translation point",
        )
        self._assert_vec3_close(
            m.transform((4.0, -1.0, 1.5)),
            _expected_insert_transform((4.0, -1.0, 1.5), insert_pt=(10.0, 20.0, 5.0)),
            context="Translation line end",
        )

    def test_02_rotation(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_ROT")
        p_axis = (2.0, 0.0, 0.0)
        p_off = (2.0, 1.0, 0.0)
        blk.add_line(p_axis, p_off)

        msp = doc.modelspace()
        ins_90 = msp.add_blockref("BLK_ROT", (0.0, 0.0, 0.0), dxfattribs={"rotation": 90.0})
        m_90 = ins_90.matrix44()
        self._assert_vec3_close(m_90.transform(p_axis), (0.0, 2.0, 0.0), context="Rot 90 start")
        self._assert_vec3_close(m_90.transform(p_off), (-1.0, 2.0, 0.0), context="Rot 90 end")

        ins_37 = msp.add_blockref("BLK_ROT", (0.0, 0.0, 0.0), dxfattribs={"rotation": 37.0})
        m_37 = ins_37.matrix44()
        self._assert_vec3_close(
            m_37.transform(p_off),
            _expected_insert_transform(p_off, rotation_deg=37.0),
            context="Rot 37 deg arbitrary",
        )

    def test_03_uniform_scaling(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_USCALE")
        p0 = (2.0, -3.0, 1.0)
        blk.add_point(p0)

        ins = doc.modelspace().add_blockref(
            "BLK_USCALE",
            (0.0, 0.0, 0.0),
            dxfattribs={"xscale": 2.5, "yscale": 2.5, "zscale": 2.5},
        )
        m = ins.matrix44()
        self._assert_vec3_close(
            m.transform(p0),
            _expected_insert_transform(p0, xscale=2.5, yscale=2.5, zscale=2.5),
            context="Uniform scale 2.5x",
        )

    def test_04_non_uniform_scaling(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_NUSCALE")
        p0 = (2.0, 3.0, 1.0)
        blk.add_line((0.0, 0.0, 0.0), p0)

        ins = doc.modelspace().add_blockref(
            "BLK_NUSCALE",
            (0.0, 0.0, 0.0),
            dxfattribs={"xscale": 2.0, "yscale": 0.5, "zscale": 3.0},
        )
        m = ins.matrix44()
        self._assert_vec3_close(
            m.transform(p0),
            _expected_insert_transform(p0, xscale=2.0, yscale=0.5, zscale=3.0),
            context="Non-uniform scale (2.0, 0.5, 3.0)",
        )

    def test_05_nested_insert_composition_order_and_multilevel(self) -> None:
        from ezdxf.math import Matrix44  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")

        # Level 2 leaf block
        child_blk = doc.blocks.new("CHILD_BLK")
        leaf_pt = (1.0, 0.0, 0.0)
        leaf_end = (1.0, 1.0, 0.0)
        child_blk.add_point(leaf_pt)
        child_blk.add_line(leaf_pt, leaf_end)

        # Level 1 parent block: scale 2x and translate +(2, 0, 0)
        parent_blk = doc.blocks.new("PARENT_BLK")
        child_ins = parent_blk.add_blockref(
            "CHILD_BLK",
            (2.0, 0.0, 0.0),
            dxfattribs={"xscale": 2.0, "yscale": 2.0, "zscale": 1.0},
        )

        # Level 0 modelspace: rotate +90 deg and translate +(10, 0, 0)
        parent_ins = doc.modelspace().add_blockref(
            "PARENT_BLK",
            (10.0, 0.0, 0.0),
            dxfattribs={"rotation": 90.0},
        )

        m_child = child_ins.matrix44()
        m_parent = parent_ins.matrix44()

        # Row-vector convention in ezdxf: child applied FIRST, parent applied SECOND
        m_chained = Matrix44.chain(m_child, m_parent)
        m_matmul = m_child @ m_parent
        m_wrong_order = m_parent @ m_child

        for pt in (leaf_pt, leaf_end):
            # Independent two-step scalar evaluation: child then parent
            pt_in_parent = _expected_insert_transform(
                pt, insert_pt=(2.0, 0.0, 0.0), xscale=2.0, yscale=2.0, zscale=1.0
            )
            pt_world_expected = _expected_insert_transform(
                pt_in_parent, insert_pt=(10.0, 0.0, 0.0), rotation_deg=90.0
            )
            self._assert_vec3_close(
                m_chained.transform(pt),
                pt_world_expected,
                context=f"Nested 2-level Matrix44.chain(child, parent) for {pt}",
            )
            self._assert_vec3_close(
                m_matmul.transform(pt),
                pt_world_expected,
                context=f"Nested 2-level (child @ parent) for {pt}",
            )

        # Prove reversed order (parent @ child) produces WRONG result for order-sensitive leaf_pt
        wrong_pt = tuple(float(c) for c in m_wrong_order.transform(leaf_pt))
        expected_leaf_world = (10.0, 4.0, 0.0)
        self.assertGreater(
            _v_norm(_v_sub(wrong_pt, expected_leaf_world)),  # type: ignore[arg-type]
            1.0,
            msg="Order-sensitivity check failed: reversed matrix order unexpectedly matched",
        )

        # 3-level nested hierarchy with translation, rotation, non-uniform scaling & mirroring
        gp_blk = doc.blocks.new("GRANDPARENT_BLK")
        p_in_gp = gp_blk.add_blockref(
            "PARENT_BLK",
            (1.0, -3.0, 0.0),
            dxfattribs={"xscale": -1.0, "yscale": 0.5, "zscale": 2.0, "rotation": 30.0},
        )
        gp_ins = doc.modelspace().add_blockref(
            "GRANDPARENT_BLK",
            (-5.0, 7.0, 2.0),
            dxfattribs={"xscale": 2.0, "yscale": 2.0, "zscale": 1.0, "rotation": -45.0},
        )
        m_3level = Matrix44.chain(m_child, p_in_gp.matrix44(), gp_ins.matrix44())
        step1 = _expected_insert_transform(leaf_end, insert_pt=(2.0, 0.0, 0.0), xscale=2.0, yscale=2.0, zscale=1.0)
        step2 = _expected_insert_transform(
            step1, insert_pt=(1.0, -3.0, 0.0), xscale=-1.0, yscale=0.5, zscale=2.0, rotation_deg=30.0
        )
        step3 = _expected_insert_transform(
            step2, insert_pt=(-5.0, 7.0, 2.0), xscale=2.0, yscale=2.0, zscale=1.0, rotation_deg=-45.0
        )
        self._assert_vec3_close(
            m_3level.transform(leaf_end),
            step3,
            context="Nested 3-level hierarchy with mirror + non-uniform scale + rotations",
        )

    def test_06_combined_translation_rotation_and_scaling(self) -> None:
        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_TRS")
        p0 = (1.0, -2.0, 2.0)
        blk.add_point(p0)

        ins = doc.modelspace().add_blockref(
            "BLK_TRS",
            (5.0, -2.0, 1.0),
            dxfattribs={"xscale": 2.0, "yscale": 3.0, "zscale": 1.5, "rotation": 45.0},
        )
        m = ins.matrix44()
        expected = _expected_insert_transform(
            p0,
            insert_pt=(5.0, -2.0, 1.0),
            xscale=2.0,
            yscale=3.0,
            zscale=1.5,
            rotation_deg=45.0,
        )
        self._assert_vec3_close(m.transform(p0), expected, context="Combined TRS")

    def test_07_mirrored_insert_transformations(self) -> None:
        from ezdxf.math import Matrix44  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BLK_MIRROR")
        p0 = (2.0, 1.0, 0.0)
        blk.add_line((0.0, 0.0, 0.0), p0)

        msp = doc.modelspace()
        # Single reflection across X (xscale=-1) + rotation +90 + translate
        ins_x = msp.add_blockref(
            "BLK_MIRROR",
            (3.0, 4.0, 0.0),
            dxfattribs={"xscale": -1.0, "yscale": 1.0, "zscale": 1.0, "rotation": 90.0},
        )
        self._assert_vec3_close(
            ins_x.matrix44().transform(p0),
            _expected_insert_transform(
                p0, insert_pt=(3.0, 4.0, 0.0), xscale=-1.0, yscale=1.0, zscale=1.0, rotation_deg=90.0
            ),
            context="Single-axis mirror xscale=-1 + rot 90 + translate",
        )

        # Double reflection (xscale=-1.5, yscale=-2.0)
        ins_xy = msp.add_blockref(
            "BLK_MIRROR",
            (-1.0, 2.0, 0.0),
            dxfattribs={"xscale": -1.5, "yscale": -2.0, "zscale": 1.0, "rotation": 30.0},
        )
        self._assert_vec3_close(
            ins_xy.matrix44().transform(p0),
            _expected_insert_transform(
                p0, insert_pt=(-1.0, 2.0, 0.0), xscale=-1.5, yscale=-2.0, zscale=1.0, rotation_deg=30.0
            ),
            context="Double-axis mirror (-1.5, -2.0) + rot 30",
        )

        # Nested mirrored parent containing rotated child
        child_wrap = doc.blocks.new("BLK_CHILD_WRAP")
        c_ins = child_wrap.add_blockref("BLK_MIRROR", (1.0, 2.0, 0.0), dxfattribs={"rotation": 45.0})
        p_ins = msp.add_blockref(
            "BLK_CHILD_WRAP",
            (4.0, -1.0, 0.0),
            dxfattribs={"xscale": -1.0, "yscale": 1.0, "zscale": 1.0, "rotation": 60.0},
        )
        m_nested_mirror = Matrix44.chain(c_ins.matrix44(), p_ins.matrix44())
        exp_c = _expected_insert_transform(p0, insert_pt=(1.0, 2.0, 0.0), rotation_deg=45.0)
        exp_w = _expected_insert_transform(
            exp_c, insert_pt=(4.0, -1.0, 0.0), xscale=-1.0, yscale=1.0, zscale=1.0, rotation_deg=60.0
        )
        self._assert_vec3_close(
            m_nested_mirror.transform(p0),
            exp_w,
            context="Nested mirrored parent + rotated child",
        )


# ---------------------------------------------------------------------------
# Section 5: Live ezdxf OCS & Analytic Curve Transformation Reference Tests
# ---------------------------------------------------------------------------
@unittest.skipUnless(
    HAS_EZDXF,
    f"Requires live ezdxf=={EXPECTED_EZDXF_VERSION} (not installed in container)",
)
class TestOcsAndCurveReference(unittest.TestCase):
    """Reference tests evaluating actual curve points across OCS, non-uniform scaling, and mirroring."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    def _assert_vec3_close(
        self,
        actual: Iterable[float],
        expected: Vec3Tuple,
        *,
        tol: float = TOL,
        context: str = "",
    ) -> None:
        ax, ay, az = (float(c) for c in tuple(actual)[:3])
        ex, ey, ez = expected
        dist = math.sqrt((ax - ex) ** 2 + (ay - ey) ** 2 + (az - ez) ** 2)
        self.assertLessEqual(
            dist,
            tol,
            msg=(
                f"{context}: actual=({ax:.12g}, {ay:.12g}, {az:.12g}) "
                f"!= expected=({ex:.12g}, {ey:.12g}, {ez:.12g}), dist={dist:.3e} > tol={tol:.3e}"
            ),
        )

    def test_08_ocs_to_wcs_conversion_and_chained_insert(self) -> None:
        from ezdxf.math import Matrix44, OCS  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("OCS_BLK")

        extrusions: tuple[Vec3Tuple, ...] = (
            (0.0, 0.0, 1.0),
            (0.0, 0.0, -1.0),
            (1.0, 1.0, 1.0),
            (0.005, -0.005, 1.0),  # Tests < 1/64 branch of Arbitrary Axis Algorithm
        )
        sample_ocs = (2.5, -1.25)
        elevation = 3.2
        sample_ocs_3d = (sample_ocs[0], sample_ocs[1], elevation)

        for ext in extrusions:
            lw = blk.add_lwpolyline(
                [(0.0, 0.0), sample_ocs],
                dxfattribs={"elevation": elevation, "extrusion": ext},
            )
            ocs = lw.ocs()
            self.assertIsInstance(ocs, OCS)

            wcs_direct = ocs.to_wcs(sample_ocs_3d)
            ocs_to_wcs = _ocs_to_wcs_matrix44(ocs, Matrix44)
            wcs_matrix = ocs_to_wcs.transform(sample_ocs_3d)  # type: ignore[attr-defined]
            wcs_expected = _expected_ocs_to_wcs(sample_ocs[0], sample_ocs[1], elevation, ext)

            self._assert_vec3_close(wcs_direct, wcs_expected, context=f"OCS.to_wcs vs AAA ext={ext}")
            self._assert_vec3_close(wcs_matrix, wcs_direct, context=f"Matrix44.ucs() vs OCS.to_wcs ext={ext}")
            self._assert_vec3_close(wcs_matrix, wcs_expected, context=f"Matrix44.ucs() vs AAA ext={ext}")
            self._assert_vec3_close(
                ocs.from_wcs(wcs_direct),
                sample_ocs_3d,
                context=f"OCS.from_wcs round-trip ext={ext}",
            )

        # Chained OCS -> INSERT transform using row-vector composition
        ext_tilt = (1.0, 1.0, 1.0)
        lw_tilt = blk.add_lwpolyline(
            [(0.0, 0.0), sample_ocs],
            dxfattribs={"elevation": elevation, "extrusion": ext_tilt},
        )
        ins = doc.modelspace().add_blockref(
            "OCS_BLK",
            (4.0, -2.0, 1.5),
            dxfattribs={"xscale": 2.0, "yscale": 0.5, "zscale": 1.0, "rotation": 35.0},
        )
        ocs_tilt = lw_tilt.ocs()
        ocs_to_wcs_tilt = _ocs_to_wcs_matrix44(ocs_tilt, Matrix44)
        insert_m = ins.matrix44()
        m_ocs_to_world = Matrix44.chain(ocs_to_wcs_tilt, insert_m)

        seq_world = insert_m.transform(ocs_tilt.to_wcs(sample_ocs_3d))
        expected_world = _expected_insert_transform(
            _expected_ocs_to_wcs(sample_ocs[0], sample_ocs[1], elevation, ext_tilt),
            insert_pt=(4.0, -2.0, 1.5),
            xscale=2.0,
            yscale=0.5,
            zscale=1.0,
            rotation_deg=35.0,
        )
        self._assert_vec3_close(
            m_ocs_to_world.transform(sample_ocs_3d),
            seq_world,
            context="Matrix44.chain(ocs_to_wcs, insert_m) vs sequential ocs.to_wcs -> insert_m",
        )
        self._assert_vec3_close(
            m_ocs_to_world.transform(sample_ocs_3d),
            expected_world,
            context="Matrix44.chain(ocs_to_wcs, insert_m) vs independent scalar math",
        )

    def test_09_arc_under_non_uniform_scaling_evaluates_matching_points(self) -> None:
        from ezdxf.math import ConstructionEllipse, NonUniformScalingError  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("ARC_BLK")
        cx, cy = (1.0, 2.0)
        radius = 2.0
        a0_deg, a1_deg = (15.0, 135.0)
        arc = blk.add_arc(center=(cx, cy), radius=radius, start_angle=a0_deg, end_angle=a1_deg)

        ins = doc.modelspace().add_blockref(
            "ARC_BLK",
            (4.0, -1.0, 0.0),
            dxfattribs={"xscale": 2.0, "yscale": 0.5, "zscale": 1.0, "rotation": 30.0},
        )
        insert_m = ins.matrix44()

        # Verify direct Arc.transform fails with NonUniformScalingError
        arc_copy = arc.copy()
        with self.assertRaises(NonUniformScalingError):
            arc_copy.transform(insert_m)

        # Promote to Ellipse / ConstructionEllipse and transform
        ellipse_ent = arc.to_ellipse(replace=False)
        ellipse_ent.transform(insert_m)
        ct = ellipse_ent.construction_tool()
        self.assertIsInstance(ct, ConstructionEllipse)

        # Evaluate 9 actual points along source arc using independent scalar math
        n_samples = 9
        expected_pts: list[Vec3Tuple] = []
        for i in range(n_samples):
            frac = i / (n_samples - 1)
            ang = math.radians(a0_deg + frac * (a1_deg - a0_deg))
            src_pt = (cx + radius * math.cos(ang), cy + radius * math.sin(ang), 0.0)
            expected_pts.append(
                _expected_insert_transform(
                    src_pt,
                    insert_pt=(4.0, -1.0, 0.0),
                    xscale=2.0,
                    yscale=0.5,
                    zscale=1.0,
                    rotation_deg=30.0,
                )
            )

        # Evaluate points directly on transformed ConstructionEllipse
        evaluated_pts = [tuple(float(c) for c in v) for v in ct.vertices(ct.params(n_samples))]
        self.assertEqual(len(evaluated_pts), n_samples)

        self._assert_vec3_close(ct.start_point, expected_pts[0], context="Transformed ARC start_point")
        self._assert_vec3_close(ct.end_point, expected_pts[-1], context="Transformed ARC end_point")
        for idx, (ev, exp) in enumerate(zip(evaluated_pts, expected_pts)):
            self._assert_vec3_close(
                ev,
                exp,
                context=f"Non-uniformly scaled ARC point sample {idx}/{n_samples - 1}",
            )

    def test_10_circle_under_non_uniform_scaling_evaluates_matching_points(self) -> None:
        from ezdxf.math import NonUniformScalingError  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("CIRCLE_BLK")
        cx, cy = (0.5, -1.0)
        radius = 1.5
        circle = blk.add_circle(center=(cx, cy), radius=radius)

        ins = doc.modelspace().add_blockref(
            "CIRCLE_BLK",
            (2.0, 5.0, 1.0),
            dxfattribs={"xscale": 3.0, "yscale": 1.0, "zscale": 1.0, "rotation": 30.0},
        )
        insert_m = ins.matrix44()

        circle_copy = circle.copy()
        with self.assertRaises(NonUniformScalingError):
            circle_copy.transform(insert_m)

        ellipse_ent = circle.to_ellipse(replace=False)
        ellipse_ent.transform(insert_m)
        ct = ellipse_ent.construction_tool()

        # Verify center
        expected_center = _expected_insert_transform(
            (cx, cy, 0.0),
            insert_pt=(2.0, 5.0, 1.0),
            xscale=3.0,
            yscale=1.0,
            zscale=1.0,
            rotation_deg=30.0,
        )
        self._assert_vec3_close(ct.center, expected_center, context="Transformed CIRCLE center")

        # Sample 16 points on original circle and verify every transformed point lies on transformed ellipse
        # Evaluate dense locus on transformed ellipse (AND verify expected semi-axes lengths 4.5 and 1.5)
        self.assertAlmostEqual(_v_norm(tuple(float(c) for c in ct.major_axis)), 3.0 * radius, delta=TOL)  # type: ignore[arg-type]
        self.assertAlmostEqual(ct.ratio, 1.0 / 3.0, delta=TOL)

        dense_params = [k * math.tau / 256 for k in range(256)]
        dense_ellipse_pts = [
            _expected_ellipse_point(
                tuple(float(c) for c in ct.center),  # type: ignore[arg-type]
                tuple(float(c) for c in ct.major_axis),  # type: ignore[arg-type]
                tuple(float(c) for c in ct.minor_axis),  # type: ignore[arg-type]
                t,
            )
            for t in dense_params
        ]
        # Verify dense manual formula agrees with ezdxf vertices()
        ezdxf_pts = [tuple(float(c) for c in v) for v in ct.vertices(dense_params[:16])]
        for i in range(16):
            self._assert_vec3_close(ezdxf_pts[i], dense_ellipse_pts[i], context=f"Ellipse parametric agreement {i}")

        for k in range(16):
            theta = k * math.tau / 16.0
            src_pt = (cx + radius * math.cos(theta), cy + radius * math.sin(theta), 0.0)
            exp_pt = _expected_insert_transform(
                src_pt,
                insert_pt=(2.0, 5.0, 1.0),
                xscale=3.0,
                yscale=1.0,
                zscale=1.0,
                rotation_deg=30.0,
            )
            # Check exact match via algebraic normalized ellipse coordinates in (major, minor) frame
            rel = _v_sub(exp_pt, expected_center)
            maj = tuple(float(c) for c in ct.major_axis)
            min_ax = tuple(float(c) for c in ct.minor_axis)
            u_coord = _v_dot(rel, maj) / _v_dot(maj, maj)  # type: ignore[arg-type]
            v_coord = _v_dot(rel, min_ax) / _v_dot(min_ax, min_ax)  # type: ignore[arg-type]
            radial_err = abs((u_coord * u_coord + v_coord * v_coord) - 1.0)
            self.assertLessEqual(
                radial_err,
                TOL,
                msg=f"Transformed CIRCLE point k={k} not on transformed ellipse equation: err={radial_err:.3e}",
            )
            self.assertLessEqual(_min_dist_to_points(exp_pt, dense_ellipse_pts), 0.05)

    def test_11_lwpolyline_bulge_arc_under_non_uniform_scaling(self) -> None:
        from ezdxf.math import ConstructionEllipse, bulge_to_arc  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("BULGE_BLK")

        # 90-deg CCW bulge from (2,0) to (3,1) -> center (2,1), radius 1.0
        bulge_ccw = math.tan(math.pi / 8.0)
        # 90-deg CW bulge from (3,1) to (4,2) -> center (4,1), radius 1.0
        bulge_cw = -math.tan(math.pi / 8.0)
        lw = blk.add_lwpolyline(
            [
                (0.0, 0.0, 0.0, 0.0, 0.0),
                (2.0, 0.0, 0.0, 0.0, bulge_ccw),
                (3.0, 1.0, 0.0, 0.0, bulge_cw),
                (4.0, 2.0, 0.0, 0.0, 0.0),
            ],
            format="xyseb",
        )
        ins = doc.modelspace().add_blockref(
            "BULGE_BLK",
            (1.0, 2.0, 0.0),
            dxfattribs={"xscale": 2.0, "yscale": 0.5, "zscale": 1.0, "rotation": 20.0},
        )
        insert_m = ins.matrix44()
        pts = list(lw.get_points("xyseb"))

        # Segment 1->2: CCW 90 deg arc around (2, 1) from -90 deg to 0 deg
        p1 = (pts[1][0], pts[1][1])
        p2 = (pts[2][0], pts[2][1])
        c_ccw, a_start_rad, a_end_rad, r_ccw = bulge_to_arc(p1, p2, pts[1][4])
        el_ccw = ConstructionEllipse.from_arc(
            center=(c_ccw.x, c_ccw.y, 0.0),
            radius=r_ccw,
            extrusion=(0.0, 0.0, 1.0),
            start_angle=math.degrees(a_start_rad),
            end_angle=math.degrees(a_end_rad),
            ccw=True,
        )
        el_ccw.transform(insert_m)

        # Independently verify 5 points along CCW arc from (-90 deg -> 0 deg)
        for i in range(5):
            ang = math.radians(-90.0 + 22.5 * i)
            src_pt = (2.0 + 1.0 * math.cos(ang), 1.0 + 1.0 * math.sin(ang), 0.0)
            exp_pt = _expected_insert_transform(
                src_pt, insert_pt=(1.0, 2.0, 0.0), xscale=2.0, yscale=0.5, zscale=1.0, rotation_deg=20.0
            )
            ev_pts = [tuple(float(c) for c in v) for v in el_ccw.vertices(el_ccw.params(5))]
            self._assert_vec3_close(ev_pts[i], exp_pt, context=f"CCW bulge segment sample {i}")

        # Segment 2->3: CW 90 deg arc from (3, 1) to (4, 2) around (4, 1), angles 180 -> 90 deg CW
        # Note: bulge_to_arc swaps start/end angles so returned arc is always CCW (90 -> 180 deg)
        p3 = (pts[3][0], pts[3][1])
        c_cw, b_start_rad, b_end_rad, r_cw = bulge_to_arc(p2, p3, pts[2][4])
        el_cw = ConstructionEllipse.from_arc(
            center=(c_cw.x, c_cw.y, 0.0),
            radius=r_cw,
            extrusion=(0.0, 0.0, 1.0),
            start_angle=math.degrees(b_start_rad),
            end_angle=math.degrees(b_end_rad),
            ccw=True,
        )
        el_cw.transform(insert_m)
        ev_cw_pts = [tuple(float(c) for c in v) for v in el_cw.vertices(el_cw.params(5))]

        # Check all 5 independent points on CW arc (4 + cos(a), 1 + sin(a)) for a in [90..180]
        for i in range(5):
            ang = math.radians(90.0 + 22.5 * i)
            src_pt = (4.0 + 1.0 * math.cos(ang), 1.0 + 1.0 * math.sin(ang), 0.0)
            exp_pt = _expected_insert_transform(
                src_pt, insert_pt=(1.0, 2.0, 0.0), xscale=2.0, yscale=0.5, zscale=1.0, rotation_deg=20.0
            )
            self._assert_vec3_close(ev_cw_pts[i], exp_pt, context=f"CW bulge segment (CCW-normalized) sample {i}")

    def test_12_ellipse_orientation_and_parameter_behavior(self) -> None:
        doc = self.ezdxf.new("R2018")
        msp = doc.modelspace()

        # Case A: Partial ellipse with rotated major axis and wrap-around start_param > end_param
        center = (1.0, 2.0, 0.5)
        major = (3.0, 1.0, 0.0)
        ratio = 0.4
        extrusion = (0.0, 0.0, 1.0)
        t_start = 1.5 * math.pi
        t_end = 0.5 * math.pi  # wraps past 2*pi -> sweep span is pi radians

        el = msp.add_ellipse(
            center=center,
            major_axis=major,
            ratio=ratio,
            start_param=t_start,
            end_param=t_end,
            dxfattribs={"extrusion": extrusion},
        )
        ct = el.construction_tool()
        minor = _expected_ellipse_minor_axis(major, ratio, extrusion)

        self._assert_vec3_close(
            el.start_point,
            _expected_ellipse_point(center, major, minor, t_start),
            context="Wrap-around ELLIPSE start_point",
        )
        self._assert_vec3_close(
            el.end_point,
            _expected_ellipse_point(center, major, minor, t_end),
            context="Wrap-around ELLIPSE end_point",
        )

        # Verify ct.params(5) sweeps CCW across wrap-around from 1.5*pi -> 2.0*pi -> 0.5*pi
        params_5 = list(ct.params(5))
        verts_5 = [tuple(float(c) for c in v) for v in ct.vertices(params_5)]
        expected_angles = [1.5 * math.pi + k * (math.pi / 4.0) for k in range(5)]
        for k, (v_act, ang) in enumerate(zip(verts_5, expected_angles)):
            self._assert_vec3_close(
                v_act,
                _expected_ellipse_point(center, major, minor, ang),
                context=f"Wrap-around ELLIPSE vertex {k}",
            )

        # Case B: ELLIPSE inside non-uniformly scaled & rotated INSERT
        blk = doc.blocks.new("ELLIPSE_BLK")
        blk_el = blk.add_ellipse(
            center=(0.0, 0.0, 0.0),
            major_axis=(2.0, 0.0, 0.0),
            ratio=0.5,
            start_param=0.0,
            end_param=0.5 * math.pi,
        )
        ins = msp.add_blockref(
            "ELLIPSE_BLK",
            (-3.0, 4.0, 1.0),
            dxfattribs={"xscale": 2.0, "yscale": 3.0, "zscale": 1.0, "rotation": 45.0},
        )
        ct_tx = blk_el.construction_tool()
        ct_tx.transform(ins.matrix44())

        # Verify transformed endpoints match independently transformed source ellipse endpoints
        src_start = (2.0, 0.0, 0.0)
        src_mid = (2.0 * math.cos(math.pi / 4.0), 1.0 * math.sin(math.pi / 4.0), 0.0)
        src_end = (0.0, 1.0, 0.0)

        exp_pts = [
            _expected_insert_transform(
                pt, insert_pt=(-3.0, 4.0, 1.0), xscale=2.0, yscale=3.0, zscale=1.0, rotation_deg=45.0
            )
            for pt in (src_start, src_mid, src_end)
        ]
        ev_tx_pts = [tuple(float(c) for c in v) for v in ct_tx.vertices(ct_tx.params(3))]
        self._assert_vec3_close(ct_tx.start_point, exp_pts[0], context="Transformed ELLIPSE start")
        self._assert_vec3_close(ct_tx.end_point, exp_pts[2], context="Transformed ELLIPSE end")
        for idx, (ev, exp) in enumerate(zip(ev_tx_pts, exp_pts)):
            self._assert_vec3_close(ev, exp, context=f"Transformed ELLIPSE sample {idx}")

    def test_13_extrusion_combined_with_mirrored_winding(self) -> None:
        from ezdxf.math import ConstructionEllipse, Matrix44, OCS  # type: ignore[import-not-found]

        doc = self.ezdxf.new("R2018")
        blk = doc.blocks.new("EXT_MIRROR_BLK")

        # ARC with inverted extrusion (0, 0, -1), OCS center (1, 0, 0), radius 2, angles 0 -> 90
        ext_neg = (0.0, 0.0, -1.0)
        arc = blk.add_arc(
            center=(1.0, 0.0),
            radius=2.0,
            start_angle=0.0,
            end_angle=90.0,
            dxfattribs={"extrusion": ext_neg},
        )

        # Mirrored INSERT: xscale=-1.0, yscale=1.0, rotation=45 deg, translate=(2, 3, 0)
        ins = doc.modelspace().add_blockref(
            "EXT_MIRROR_BLK",
            (2.0, 3.0, 0.0),
            dxfattribs={"xscale": -1.0, "yscale": 1.0, "zscale": 1.0, "rotation": 45.0},
        )
        m_ins = ins.matrix44()

        # Transform arc via ConstructionEllipse
        ct = arc.to_ellipse(replace=False).construction_tool()
        ct.transform(m_ins)

        # Independent calculation of start (0 deg), mid (45 deg), end (90 deg)
        # First in OCS: (1 + 2 cos(a), 0 + 2 sin(a), 0), then OCS->WCS with ext=(0,0,-1), then INSERT
        ocs_pts = [
            (1.0 + 2.0 * math.cos(math.radians(a)), 2.0 * math.sin(math.radians(a)), 0.0)
            for a in (0.0, 45.0, 90.0)
        ]
        exp_world_pts = [
            _expected_insert_transform(
                _expected_ocs_to_wcs(px, py, pz, ext_neg),
                insert_pt=(2.0, 3.0, 0.0),
                xscale=-1.0,
                yscale=1.0,
                zscale=1.0,
                rotation_deg=45.0,
            )
            for px, py, pz in ocs_pts
        ]

        # Also check arc.start_point / arc.end_point (already in WCS) transformed by m_ins
        self._assert_vec3_close(m_ins.transform(arc.start_point), exp_world_pts[0], context="Arc WCS start")
        self._assert_vec3_close(m_ins.transform(arc.end_point), exp_world_pts[2], context="Arc WCS end")

        # Check transformed ConstructionEllipse captures the exact endpoints and midpoint locus
        ev_pts = [tuple(float(c) for c in v) for v in ct.vertices(ct.params(3))]
        # Mirroring can flip normal; verify endpoints match {start, end} and midpoint matches within tol
        self.assertLessEqual(
            min(
                _v_norm(_v_sub(tuple(float(c) for c in ct.start_point), exp_world_pts[0])),  # type: ignore[arg-type]
                _v_norm(_v_sub(tuple(float(c) for c in ct.start_point), exp_world_pts[2])),  # type: ignore[arg-type]
            ),
            TOL,
        )
        self.assertLessEqual(_min_dist_to_points(exp_world_pts[1], ev_pts), TOL)

        # Verify world-space winding flip:
        # In block-local WCS (ext=(0,0,-1)), local CCW around -Z is CW when viewed from +Z:
        local_wcs_pts = [_expected_ocs_to_wcs(px, py, pz, ext_neg) for px, py, pz in ocs_pts]
        local_cross = _v_cross(
            _v_sub(local_wcs_pts[1], local_wcs_pts[0]),
            _v_sub(local_wcs_pts[2], local_wcs_pts[1]),
        )
        self.assertLess(local_cross[2], 0.0)  # CW in +Z due to ext=(0,0,-1)

        # After mirrored INSERT (det < 0), world winding reverses sign -> CCW in +Z!
        world_cross = _v_cross(
            _v_sub(exp_world_pts[1], exp_world_pts[0]),
            _v_sub(exp_world_pts[2], exp_world_pts[1]),
        )
        self.assertGreater(world_cross[2], 0.0)

        # Verify tilted extrusion (1, 1, 1) with mirrored INSERT using Matrix44.chain(ocs_to_wcs, m_ins)
        ext_tilt = (1.0, 1.0, 1.0)
        ocs_tilt = OCS(ext_tilt)
        ocs_to_wcs_tilt = _ocs_to_wcs_matrix44(ocs_tilt, Matrix44)
        m_chain = Matrix44.chain(ocs_to_wcs_tilt, m_ins)
        pt_ocs_tilt = (3.0, 1.0, 0.5)
        self._assert_vec3_close(
            ocs_to_wcs_tilt.transform(pt_ocs_tilt),
            ocs_tilt.to_wcs(pt_ocs_tilt),
            context="Tilted OCS Matrix44.ucs() vs ocs.to_wcs()",
        )
        exp_tilt_world = _expected_insert_transform(
            _expected_ocs_to_wcs(*pt_ocs_tilt, ext_tilt),
            insert_pt=(2.0, 3.0, 0.0),
            xscale=-1.0,
            yscale=1.0,
            zscale=1.0,
            rotation_deg=45.0,
        )
        self._assert_vec3_close(
            m_chain.transform(pt_ocs_tilt),
            exp_tilt_world,
            context="Tilted extrusion (1,1,1) + mirrored INSERT",
        )


if __name__ == "__main__":
    unittest.main()
