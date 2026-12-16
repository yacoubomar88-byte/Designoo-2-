from __future__ import annotations

import importlib.util
import io
import math
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf.diagnostics import DxfDiagnostic  # noqa: E402
from designoo_dxf.extraction_types import (  # noqa: E402
    DxfGeometryExtractionConfig,
    ExtractedLinePrimitive,
    ExtractedPolylinePrimitive,
    PolylineArcSegment,
    PolylineEllipticalArcSegment,
    PolylineLineSegment,
)
from designoo_dxf.extractor import (  # noqa: E402
    DEFERRED_ENTITY_TYPES,
    SUPPORTED_DIRECT_PRIMITIVE_TYPES,
    DxfExtractionError,
    extract_dxf_geometry_from_document,
    extract_dxf_geometry_from_document_or_raise,
)
from designoo_dxf.inspector import inspect_dxf  # noqa: E402
from designoo_dxf.transforms import build_insert_matrix44  # noqa: E402
from designoo_dxf.types import (  # noqa: E402
    DxfInput,
    DxfInspectionReport,
    DxfUnitInfo,
    DxfVersionInfo,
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
            f"P2.2 polyline extractor tests require ezdxf=={EXPECTED_EZDXF_VERSION}, found {detected!r}"
        )
    return ezdxf


def _make_inspection_report(
    *,
    status: str = "ok",
    primary_error_code: str | None = None,
    detected_unit_label: str = "m",
    unit_status: str = "known_metric",
    scale_factor_to_meters: float | None = 1.0,
    unit_confirmation_required: bool = False,
    insunits_raw: int | None = 6,
    measurement_raw: int | None = 1,
    measurement_label: str = "metric",
) -> DxfInspectionReport:
    return DxfInspectionReport(
        status=status,  # type: ignore[arg-type]
        primary_error_code=primary_error_code,
        original_filename="poly_test.dxf",
        file_size_bytes=512,
        file_sha256="d" * 64,
        dxf_format="ascii",
        version=DxfVersionInfo(acadver="AC1032", label="AutoCAD 2018+", is_supported=True, is_legacy=False),
        units=DxfUnitInfo(
            insunits_raw=insunits_raw,
            detected_unit_label=detected_unit_label,  # type: ignore[arg-type]
            unit_status=unit_status,  # type: ignore[arg-type]
            scale_factor_to_meters=scale_factor_to_meters,
            unit_confirmation_required=unit_confirmation_required,
            measurement_raw=measurement_raw,
            measurement_label=measurement_label,  # type: ignore[arg-type]
        ),
        diagnostics=(
            (
                DxfDiagnostic(
                    code=primary_error_code,
                    severity="error",
                    message="Rejected in P2.1",
                ),
            )
            if status == "rejected" and primary_error_code
            else ()
        ),
    )


class _DummyDoc:
    def __init__(self, entities: list[object] | None = None) -> None:
        self._entities = entities or []

    def modelspace(self) -> list[object]:
        return self._entities


class _DummyDxf:
    def __init__(self, **kwargs: object) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _DummyVertex:
    def __init__(self, **dxf_attrs: object) -> None:
        self.dxf = _DummyDxf(**dxf_attrs)


class _DummyEntity:
    def __init__(self, dxftype_name: str, **dxf_attrs: object) -> None:
        self._dxftype = dxftype_name
        self.dxf = _DummyDxf(**dxf_attrs)

    def dxftype(self) -> str:
        return self._dxftype


class _DummyLwPolyline(_DummyEntity):
    def __init__(self, points_xyseb: list[tuple[float, float, float, float, float]], **dxf_attrs: object) -> None:
        super().__init__("LWPOLYLINE", **dxf_attrs)
        self._points = points_xyseb

    def __len__(self) -> int:
        return len(self._points)

    def get_points(self, format: str = "xyseb") -> list[tuple[float, float, float, float, float]]:
        return list(self._points)


class _DummyPolyline(_DummyEntity):
    def __init__(
        self,
        vertices: list[_DummyVertex],
        *,
        mode: str = "AcDb2dPolyline",
        is_closed: bool = False,
        **dxf_attrs: object,
    ) -> None:
        super().__init__("POLYLINE", **dxf_attrs)
        self.vertices = vertices
        self._mode = mode
        self.is_closed = is_closed

    def get_mode(self) -> str:
        return self._mode


class TestPolylinePoliciesAndLimitsStdlib(unittest.TestCase):
    """Stdlib policy, capability-set, and missing-dependency fail-closed checks."""

    def test_supported_and_deferred_entity_sets(self) -> None:
        self.assertIn("LWPOLYLINE", SUPPORTED_DIRECT_PRIMITIVE_TYPES)
        self.assertIn("POLYLINE", SUPPORTED_DIRECT_PRIMITIVE_TYPES)
        self.assertNotIn("LWPOLYLINE", DEFERRED_ENTITY_TYPES)
        self.assertNotIn("POLYLINE", DEFERRED_ENTITY_TYPES)
        self.assertEqual(DEFERRED_ENTITY_TYPES, frozenset({"SPLINE", "HATCH", "SOLID"}))

    def test_rejected_inspection_fails_closed_for_polylines(self) -> None:
        bad_report = _make_inspection_report(
            status="rejected",
            primary_error_code="DXF_INVALID_FORMAT",
        )
        doc = _DummyDoc([_DummyLwPolyline([(0.0, 0.0, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0)], handle="A1")])
        res = extract_dxf_geometry_from_document(doc, bad_report)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())
        with self.assertRaises(DxfExtractionError) as ctx:
            extract_dxf_geometry_from_document_or_raise(doc, bad_report)
        self.assertEqual(ctx.exception.result.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")

    def test_strict_unit_confirmation_gates(self) -> None:
        doc = _DummyDoc([_DummyLwPolyline([(0.0, 0.0, 0.0, 0.0, 0.0), (10.0, 0.0, 0.0, 0.0, 0.0)], handle="A2")])
        for label, status, insunits, raw_scale in (
            ("inches", "known_imperial", 1, 0.0254),
            ("unitless", "unitless", 0, None),
        ):
            rep = _make_inspection_report(
                detected_unit_label=label,
                unit_status=status,
                scale_factor_to_meters=raw_scale,
                unit_confirmation_required=True,
                insunits_raw=insunits,
                measurement_raw=None,
                measurement_label="unknown",
            )
            res = extract_dxf_geometry_from_document(
                doc,
                rep,
                config=DxfGeometryExtractionConfig(require_confirmed_units=True),
            )
            self.assertFalse(res.ok)
            self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED")
            self.assertEqual(res.primitives, ())

    def test_missing_ezdxf_fails_closed_without_mocks(self) -> None:
        if HAS_EZDXF:
            ezdxf = _require_ezdxf_exact()
            self.assertEqual(ezdxf.__version__, EXPECTED_EZDXF_VERSION)
            return

        if REQUIRE_LIVE_EZDXF:
            self.fail(
                "DESIGNOO_REQUIRE_LIVE_EZDXF=1 is set, but 'ezdxf' is not installed in this environment"
            )

        rep = _make_inspection_report()
        doc = _DummyDoc([_DummyLwPolyline([(0.0, 0.0, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0)], handle="A3")])
        res = extract_dxf_geometry_from_document(doc, rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())


@unittest.skipUnless(HAS_EZDXF, "Requires live ezdxf==1.4.5 (not installed in container)")
class TestPolylineExtractionWithEzdxf(unittest.TestCase):
    """Real ezdxf 1.4.5 DXF tests for LWPOLYLINE, AcDb2dPolyline, AcDb3dPolyline, and deferred modes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    @staticmethod
    def _inspect_doc(doc: object, filename: str = "poly.dxf") -> DxfInspectionReport:
        buf = io.StringIO()
        doc.write(buf)  # type: ignore[attr-defined]
        raw = buf.getvalue().encode("utf-8")
        return inspect_dxf(DxfInput(raw, filename))

    def _assert_vec3_close(self, actual: tuple[float, float, float], expected: tuple[float, float, float]) -> None:
        for idx in range(3):
            self.assertAlmostEqual(actual[idx], expected[idx], delta=TOL)

    @staticmethod
    def _eval_ellipse(seg: PolylineEllipticalArcSegment, param: float) -> tuple[float, float, float]:
        c = seg.center_xyz
        maj = seg.major_axis_xyz
        min_v = seg.minor_axis_xyz
        cp = math.cos(param)
        sp = math.sin(param)
        return (
            c[0] + cp * maj[0] + sp * min_v[0],
            c[1] + cp * maj[1] + sp * min_v[1],
            c[2] + cp * maj[2] + sp * min_v[2],
        )

    def test_lwpolyline_open_closed_and_coincident_endpoints(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        msp = doc.modelspace()

        # 1. Open polyline with trailing bulge (must be ignored)
        e_open = msp.add_lwpolyline(
            [(0.0, 0.0, 0.0, 0.0, 0.0), (4.0, 0.0, 0.0, 0.0, 0.0), (4.0, 3.0, 0.0, 0.0, 1.0)],
            format="xyseb",
            dxfattribs={"layer": "A-WALL", "closed": False},
        )
        # 2. Closed rectangular polyline
        e_closed = msp.add_lwpolyline(
            [(0.0, 0.0), (2.0, 0.0), (2.0, 1.5), (0.0, 1.5)],
            close=True,
            dxfattribs={"layer": "A-WALL"},
        )
        # 3. Open polyline with coincident first and last vertices
        e_coinc = msp.add_lwpolyline(
            [(10.0, 0.0), (12.0, 0.0), (12.0, 2.0), (10.0, 0.0)],
            close=False,
            dxfattribs={"layer": "A-WALL"},
        )

        res = extract_dxf_geometry_from_document(doc, self._inspect_doc(doc, "lw_basic.dxf"))
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.primitives), 3)
        self.assertEqual(res.statistics.counts_by_primitive_kind, {"polyline": 3})
        self.assertEqual(res.statistics.counts_by_source_entity_type, {"LWPOLYLINE": 3})

        p_open, p_closed, p_coinc = res.primitives
        assert isinstance(p_open, ExtractedPolylinePrimitive)
        assert isinstance(p_closed, ExtractedPolylinePrimitive)
        assert isinstance(p_coinc, ExtractedPolylinePrimitive)

        self.assertFalse(p_open.is_3d)
        self.assertFalse(p_open.is_closed)
        self.assertFalse(p_open.has_bulges)
        self.assertFalse(p_open.has_coincident_endpoints)
        self.assertEqual(p_open.elevation, 0.0)
        self.assertEqual(p_open.normal_xyz, (0.0, 0.0, 1.0))
        self.assertEqual(len(p_open.segments), 2)
        self.assertTrue(all(isinstance(s, PolylineLineSegment) for s in p_open.segments))
        self._assert_vec3_close(p_open.segments[0].start_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(p_open.segments[1].end_xyz, (4.0, 3.0, 0.0))
        self.assertEqual(p_open.provenance.entity_handle, e_open.dxf.handle)
        self.assertEqual(p_open.provenance.entity_type, "LWPOLYLINE")

        self.assertTrue(p_closed.is_closed)
        self.assertFalse(p_closed.has_bulges)
        self.assertEqual(len(p_closed.segments), 4)
        self._assert_vec3_close(p_closed.segments[-1].start_xyz, (0.0, 1.5, 0.0))
        self._assert_vec3_close(p_closed.segments[-1].end_xyz, (0.0, 0.0, 0.0))
        self.assertEqual(p_closed.provenance.entity_handle, e_closed.dxf.handle)

        self.assertFalse(p_coinc.is_closed)
        self.assertTrue(p_coinc.has_coincident_endpoints)
        self.assertEqual(len(p_coinc.segments), 3)
        self.assertEqual(p_coinc.provenance.entity_handle, e_coinc.dxf.handle)

    def test_lwpolyline_bulges_ccw_cw_semicircle_major_and_thresholds(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-CURVE")
        msp = doc.modelspace()

        b_90_ccw = math.tan(math.radians(90.0) / 4.0)  # sqrt(2) - 1
        b_semi_cw = -1.0  # -180 deg CW
        b_major = 2.0  # > 180 deg

        # Closed stadium with straight bottom, CCW semicircle right, straight top, CW semicircle?
        # Here test mixed +bulge (90 deg CCW), straight, closing major arc, plus CW semicircle & thresholds.
        msp.add_lwpolyline(
            [
                (0.0, 0.0, 0.0, 0.0, b_90_ccw),
                (2.0, 2.0, 0.0, 0.0, 0.0),
                (2.0, 4.0, 0.0, 0.0, b_semi_cw),
            ],
            format="xyseb",
            close=True,
            dxfattribs={"layer": "A-CURVE"},
        )
        # Major arc + small threshold bulges in open polyline
        msp.add_lwpolyline(
            [
                (0.0, 0.0, 0.0, 0.0, b_major),
                (2.0, 0.0, 0.0, 0.0, 1e-6),
                (4.0, 0.0, 0.0, 0.0, 1e-13),
                (6.0, 0.0, 0.0, 0.0, 0.0),
            ],
            format="xyseb",
            close=False,
            dxfattribs={"layer": "A-CURVE"},
        )

        res = extract_dxf_geometry_from_document(doc, self._inspect_doc(doc, "bulges.dxf"))
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.primitives), 2)

        p1, p2 = res.primitives
        assert isinstance(p1, ExtractedPolylinePrimitive)
        assert isinstance(p2, ExtractedPolylinePrimitive)
        self.assertTrue(p1.has_bulges)
        self.assertEqual(len(p1.segments), 3)

        s_ccw, s_line, s_close_cw = p1.segments
        assert isinstance(s_ccw, PolylineArcSegment)
        assert isinstance(s_line, PolylineLineSegment)
        assert isinstance(s_close_cw, PolylineArcSegment)

        self.assertTrue(s_ccw.is_ccw)
        self.assertAlmostEqual(s_ccw.sweep_angle_deg, 90.0, delta=TOL)
        self.assertAlmostEqual(s_ccw.radius, 2.0, delta=TOL)
        self._assert_vec3_close(s_ccw.center_xyz, (0.0, 2.0, 0.0))
        self._assert_vec3_close(s_ccw.start_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(s_ccw.end_xyz, (2.0, 2.0, 0.0))

        self._assert_vec3_close(s_line.start_xyz, (2.0, 2.0, 0.0))
        self._assert_vec3_close(s_line.end_xyz, (2.0, 4.0, 0.0))

        # Closing segment (vertex 2 -> vertex 0) uses vertex 2's bulge (-1.0)
        self.assertFalse(s_close_cw.is_ccw)
        self.assertAlmostEqual(s_close_cw.sweep_angle_deg, 180.0, delta=TOL)
        self.assertAlmostEqual(s_close_cw.bulge_source, -1.0, delta=TOL)
        self._assert_vec3_close(s_close_cw.start_xyz, (2.0, 4.0, 0.0))
        self._assert_vec3_close(s_close_cw.end_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(s_close_cw.center_xyz, (1.0, 2.0, 0.0))
        self.assertAlmostEqual(s_close_cw.radius, math.sqrt(5.0), delta=TOL)

        # Major arc + bulge threshold behavior
        s_major, s_small_arc, s_sub_tol_line = p2.segments
        assert isinstance(s_major, PolylineArcSegment)
        assert isinstance(s_small_arc, PolylineArcSegment)
        assert isinstance(s_sub_tol_line, PolylineLineSegment)
        expected_center_2d, _a0, _a1, expected_r = self.ezdxf.math.bulge_to_arc((0.0, 0.0), (2.0, 0.0), b_major)
        self.assertTrue(s_major.is_ccw)
        self.assertGreater(s_major.sweep_angle_deg, 180.0)
        self.assertAlmostEqual(s_major.sweep_angle_deg, math.degrees(4.0 * math.atan(b_major)), delta=TOL)
        self.assertAlmostEqual(s_major.radius, expected_r, delta=TOL)
        self._assert_vec3_close(s_major.center_xyz, (expected_center_2d.x, expected_center_2d.y, 0.0))

    def test_lwpolyline_elevation_extrusion_mirroring_and_nonzero_z(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-3D")
        msp = doc.modelspace()

        # Inverted extrusion (0, 0, -1) with elevation 2.5
        ext_inv = (0.0, 0.0, -1.0)
        e_inv = msp.add_lwpolyline(
            [(1.0, 0.0, 0.0, 0.0, 1.0), (3.0, 0.0, 0.0, 0.0, 0.0)],
            format="xyseb",
            dxfattribs={"layer": "A-3D", "elevation": 2.5, "extrusion": ext_inv},
        )
        # Tilted extrusion (1, 1, 1) with elevation 1.25
        ext_tilt = (1.0, 1.0, 1.0)
        e_tilt = msp.add_lwpolyline(
            [(0.0, 0.0, 0.0, 0.0, 0.5), (2.0, 0.0, 0.0, 0.0, 0.0)],
            format="xyseb",
            dxfattribs={"layer": "A-3D", "elevation": 1.25, "extrusion": ext_tilt},
        )

        rep = self._inspect_doc(doc, "ocs_poly.dxf")
        res = extract_dxf_geometry_from_document(doc, rep)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 2)

        p_inv, p_tilt = res.primitives
        assert isinstance(p_inv, ExtractedPolylinePrimitive)
        assert isinstance(p_tilt, ExtractedPolylinePrimitive)

        ocs_inv = self.ezdxf.math.OCS(ext_inv)
        seg_inv = p_inv.segments[0]
        assert isinstance(seg_inv, PolylineArcSegment)
        self._assert_vec3_close(seg_inv.start_xyz, tuple(float(c) for c in ocs_inv.to_wcs((1.0, 0.0, 2.5))))
        self._assert_vec3_close(seg_inv.end_xyz, tuple(float(c) for c in ocs_inv.to_wcs((3.0, 0.0, 2.5))))
        self._assert_vec3_close(seg_inv.center_xyz, tuple(float(c) for c in ocs_inv.to_wcs((2.0, 0.0, 2.5))))
        # Canonical +Z plane normal: CCW in (0,0,-1) OCS traverses CW around canonical (0,0,1)
        self.assertEqual(seg_inv.normal_xyz, (0.0, 0.0, 1.0))
        self.assertFalse(seg_inv.is_ccw)
        self.assertEqual(p_inv.provenance.entity_handle, e_inv.dxf.handle)
        self.assertEqual(p_inv.provenance.extrusion_xyz, (0.0, 0.0, -1.0))
        self.assertAlmostEqual(p_inv.elevation or 0.0, 2.5, delta=TOL)

        ocs_tilt = self.ezdxf.math.OCS(ext_tilt)
        seg_tilt = p_tilt.segments[0]
        assert isinstance(seg_tilt, PolylineArcSegment)
        c_tilt_ocs, _a0, _a1, _r = self.ezdxf.math.bulge_to_arc((0.0, 0.0), (2.0, 0.0), 0.5)
        self._assert_vec3_close(seg_tilt.start_xyz, tuple(float(c) for c in ocs_tilt.to_wcs((0.0, 0.0, 1.25))))
        self._assert_vec3_close(seg_tilt.end_xyz, tuple(float(c) for c in ocs_tilt.to_wcs((2.0, 0.0, 1.25))))
        self._assert_vec3_close(
            seg_tilt.center_xyz,
            tuple(float(c) for c in ocs_tilt.to_wcs((c_tilt_ocs.x, c_tilt_ocs.y, 1.25))),
        )
        self.assertEqual(p_tilt.provenance.entity_handle, e_tilt.dxf.handle)

        # Aggregated non-zero Z info emitted
        nz_infos = [i for i in res.infos if i.code == "DXF_EXTRACTION_NONZERO_Z_DETECTED"]
        self.assertEqual(len(nz_infos), 1)
        self.assertEqual(nz_infos[0].details["count"], 2)

        # Mirrored INSERT transform flips world winding
        doc_mir = self.ezdxf.new("R2018")
        doc_mir.header["$INSUNITS"] = 6
        doc_mir.header["$MEASUREMENT"] = 1
        doc_mir.modelspace().add_lwpolyline([(0.0, 0.0, 0.0, 0.0, 1.0), (2.0, 0.0, 0.0, 0.0, 0.0)], format="xyseb")
        m_mirror = build_insert_matrix44(xscale=-1.0, yscale=1.0)
        res_mir = extract_dxf_geometry_from_document(
            doc_mir,
            self._inspect_doc(doc_mir, "mir.dxf"),
            transform_matrix=m_mirror,
        )
        p_mir = res_mir.primitives[0]
        assert isinstance(p_mir, ExtractedPolylinePrimitive)
        seg_mir = p_mir.segments[0]
        assert isinstance(seg_mir, PolylineArcSegment)
        self.assertFalse(seg_mir.is_ccw)
        self._assert_vec3_close(seg_mir.start_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(seg_mir.end_xyz, (-2.0, 0.0, 0.0))
        self._assert_vec3_close(seg_mir.center_xyz, (-1.0, 0.0, 0.0))
        self.assertTrue(p_mir.provenance.transform_summary.is_mirrored)

    def test_lwpolyline_nonuniform_scaling_promotes_plus_and_minus_bulges_accurately(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-ARCH")
        msp = doc.modelspace()

        p0 = (0.0, 0.0)
        p1 = (2.0, 0.0)
        p2 = (4.0, 2.0)
        b_pos = 0.5
        b_neg = -0.75
        msp.add_lwpolyline(
            [(*p0, 0.0, 0.0, b_pos), (*p1, 0.0, 0.0, b_neg), (*p2, 0.0, 0.0, 0.0)],
            format="xyseb",
            dxfattribs={"layer": "A-ARCH"},
        )
        rep = self._inspect_doc(doc, "nonuniform_bulge.dxf")

        for xscale, yscale, rot_deg in ((3.0, 1.0, 30.0), (-2.5, 1.0, 15.0)):
            m = build_insert_matrix44(xscale=xscale, yscale=yscale, zscale=1.0, rotation_deg=rot_deg)
            res = extract_dxf_geometry_from_document(doc, rep, transform_matrix=m)
            self.assertEqual(res.status, "ok_with_warnings")
            self.assertEqual(len(res.primitives), 1)
            poly = res.primitives[0]
            assert isinstance(poly, ExtractedPolylinePrimitive)
            self.assertTrue(poly.has_bulges)
            self.assertIn("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED", poly.provenance.diagnostic_codes)
            self.assertIn("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED", [w.code for w in res.warnings])
            self.assertEqual(len(poly.segments), 2)

            for (a_xy, b_xy, bulge), seg in zip(((p0, p1, b_pos), (p1, p2, b_neg)), poly.segments):
                assert isinstance(seg, PolylineEllipticalArcSegment)
                self.assertAlmostEqual(seg.bulge_source, bulge, delta=TOL)

                # Compare against independently transformed OCS circular arc at start, 25%, 50%, 75%, end
                c2d, _sa, _ea, r = self.ezdxf.math.bulge_to_arc(a_xy, b_xy, bulge)
                ang0 = math.atan2(a_xy[1] - c2d.y, a_xy[0] - c2d.x)
                sweep = 4.0 * math.atan(abs(bulge))
                sign = 1.0 if bulge > 0 else -1.0

                param_span = (seg.end_param - seg.start_param) % math.tau
                self.assertGreater(param_span, 1e-6)

                for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                    ang_local = ang0 + sign * frac * sweep
                    pt_local = (c2d.x + r * math.cos(ang_local), c2d.y + r * math.sin(ang_local), 0.0)
                    expected_world = tuple(float(c) for c in m.transform(pt_local))
                    actual_eval = self._eval_ellipse(seg, seg.start_param + frac * param_span)
                    self._assert_vec3_close(actual_eval, expected_world)

                self._assert_vec3_close(self._eval_ellipse(seg, seg.start_param), seg.start_xyz)
                self._assert_vec3_close(self._eval_ellipse(seg, seg.end_param), seg.end_xyz)

    def test_ordinary_2d_and_3d_polyline_extraction(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-2D")
        doc.layers.add("A-3D")
        msp = doc.modelspace()

        # 1. Ordinary AcDb2dPolyline with bulge, elevation, and tilted extrusion
        ext_2d = (0.0, 1.0, 1.0)
        p2d = msp.add_polyline2d(
            [(0.0, 0.0, 0.0, 0.0, 0.5), (2.0, 0.0, 0.0, 0.0, 0.0), (2.0, 2.0, 0.0, 0.0, 0.0)],
            format="xyseb",
            close=True,
            dxfattribs={"layer": "A-2D", "elevation": (0.0, 0.0, 1.75), "extrusion": ext_2d},
        )
        # 2. Ordinary AcDb3dPolyline preserving full 3D WCS XYZ coordinates
        pts_3d = [(1.0, 2.0, 0.5), (4.0, 2.0, 2.25), (4.0, 5.0, 6.75)]
        p3d = msp.add_polyline3d(
            pts_3d,
            close=False,
            dxfattribs={"layer": "A-3D"},
        )

        res = extract_dxf_geometry_from_document(doc, self._inspect_doc(doc, "poly_2d_3d.dxf"))
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 2)
        self.assertEqual(res.statistics.counts_by_source_entity_type, {"POLYLINE": 2})

        ext_poly2d, ext_poly3d = res.primitives
        assert isinstance(ext_poly2d, ExtractedPolylinePrimitive)
        assert isinstance(ext_poly3d, ExtractedPolylinePrimitive)

        self.assertFalse(ext_poly2d.is_3d)
        self.assertTrue(ext_poly2d.is_closed)
        self.assertTrue(ext_poly2d.has_bulges)
        self.assertAlmostEqual(ext_poly2d.elevation or 0.0, 1.75, delta=TOL)
        self.assertEqual(ext_poly2d.provenance.entity_handle, p2d.dxf.handle)
        self.assertEqual(ext_poly2d.provenance.entity_type, "POLYLINE")
        self.assertEqual(len(ext_poly2d.segments), 3)
        ocs_2d = self.ezdxf.math.OCS(ext_2d)
        self._assert_vec3_close(ext_poly2d.segments[0].start_xyz, tuple(float(c) for c in ocs_2d.to_wcs((0.0, 0.0, 1.75))))
        self._assert_vec3_close(ext_poly2d.segments[0].end_xyz, tuple(float(c) for c in ocs_2d.to_wcs((2.0, 0.0, 1.75))))

        self.assertTrue(ext_poly3d.is_3d)
        self.assertFalse(ext_poly3d.is_closed)
        self.assertFalse(ext_poly3d.has_bulges)
        self.assertIsNone(ext_poly3d.elevation)
        self.assertEqual(ext_poly3d.provenance.entity_handle, p3d.dxf.handle)
        self.assertEqual(len(ext_poly3d.segments), 2)
        self._assert_vec3_close(ext_poly3d.segments[0].start_xyz, pts_3d[0])
        self._assert_vec3_close(ext_poly3d.segments[0].end_xyz, pts_3d[1])
        self._assert_vec3_close(ext_poly3d.segments[1].start_xyz, pts_3d[1])
        self._assert_vec3_close(ext_poly3d.segments[1].end_xyz, pts_3d[2])

        # Verify 3D POLYLINE vertices in WCS ignore spurious extrusion if present on entity stub
        stub_3d = _DummyPolyline(
            [
                _DummyVertex(location=(1.0, 2.0, 3.0), flags=0, bulge=0.0),
                _DummyVertex(location=(4.0, 5.0, 6.0), flags=0, bulge=0.0),
            ],
            mode="AcDb3dPolyline",
            handle="S3D",
            layer="A-3D",
            flags=8,
            extrusion=(1.0, 0.0, 0.0),
        )
        res_stub = extract_dxf_geometry_from_document(_DummyDoc([stub_3d]), _make_inspection_report())
        self.assertTrue(res_stub.ok)
        p_stub = res_stub.primitives[0]
        assert isinstance(p_stub, ExtractedPolylinePrimitive)
        self._assert_vec3_close(p_stub.segments[0].start_xyz, (1.0, 2.0, 3.0))
        self._assert_vec3_close(p_stub.segments[0].end_xyz, (4.0, 5.0, 6.0))

    def test_mesh_and_fitted_polylines_deferred_without_approximation(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        doc.layers.add("A-DEFER")
        msp = doc.modelspace()

        # Ordinary LINE & ordinary AcDb2dPolyline MUST extract normally alongside deferred entities
        ordinary_line = msp.add_line((0.0, 0.0, 0.0), (5.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
        ordinary_p2d = msp.add_polyline2d([(0.0, 1.0), (2.0, 1.0)], dxfattribs={"layer": "A-WALL"})

        # Unsupported mesh modes
        polymesh = msp.add_polymesh((2, 2), dxfattribs={"layer": "A-DEFER"})
        polymesh.set_mesh_vertex((0, 0), (0, 0, 0))
        polymesh.set_mesh_vertex((0, 1), (1, 0, 0))
        polymesh.set_mesh_vertex((1, 0), (0, 1, 0))
        polymesh.set_mesh_vertex((1, 1), (1, 1, 0))

        polyface = msp.add_polyface(dxfattribs={"layer": "A-DEFER"})
        polyface.append_face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])

        # Curve-fit AcDb2dPolyline (POLYLINE flag=2 + VERTEX flags=1, 2)
        curve_fit_poly = msp.add_polyline2d([(0.0, 0.0), (1.0, 1.0), (2.0, 0.0)], dxfattribs={"layer": "A-DEFER"})
        curve_fit_poly.dxf.flags |= self.ezdxf.const.POLYLINE_CURVE_FIT_VERTICES_ADDED
        curve_verts = list(curve_fit_poly.vertices)
        curve_verts[0].dxf.flags |= self.ezdxf.const.VTX_CURVE_FIT_TANGENT
        curve_verts[1].dxf.flags |= self.ezdxf.const.VTX_EXTRA_VERTEX_CREATED

        # Spline-fit AcDb2dPolyline (POLYLINE flag=4 + VERTEX spline flags=8, 16)
        spline_fit_2d = msp.add_polyline2d([(0.0, 2.0), (1.0, 3.0), (2.0, 2.0)], dxfattribs={"layer": "A-DEFER"})
        spline_fit_2d.dxf.flags |= self.ezdxf.const.POLYLINE_SPLINE_FIT_VERTICES_ADDED
        sp2_verts = list(spline_fit_2d.vertices)
        sp2_verts[0].dxf.flags |= self.ezdxf.const.VTX_SPLINE_FRAME_CONTROL_POINT
        sp2_verts[1].dxf.flags |= self.ezdxf.const.VTX_SPLINE_VERTEX_CREATED

        # Vertex-only spline-fit AcDb3dPolyline (flag set only on VERTEX, not parent POLYLINE)
        spline_fit_3d = msp.add_polyline3d([(0.0, 0.0, 1.0), (1.0, 1.0, 2.0), (2.0, 0.0, 1.0)], dxfattribs={"layer": "A-DEFER"})
        list(spline_fit_3d.vertices)[1].dxf.flags |= self.ezdxf.const.VTX_SPLINE_VERTEX_CREATED

        res = extract_dxf_geometry_from_document(doc, self._inspect_doc(doc, "deferred_polys.dxf"))
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")

        # ONLY the ordinary LINE and ordinary AcDb2dPolyline extracted; NO fitted or mesh polylines!
        self.assertEqual(len(res.primitives), 2)
        self.assertIsInstance(res.primitives[0], ExtractedLinePrimitive)
        self.assertIsInstance(res.primitives[1], ExtractedPolylinePrimitive)
        self.assertEqual(res.primitives[0].provenance.entity_handle, ordinary_line.dxf.handle)
        self.assertEqual(res.primitives[1].provenance.entity_handle, ordinary_p2d.dxf.handle)

        # Unextracted counts track all 5 unsupported/deferred POLYLINE entities
        self.assertEqual(res.statistics.unextracted_geometry_counts, {"POLYLINE": 5})

        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE", warn_codes)
        self.assertIn("DXF_EXTRACTION_DEFERRED_ENTITIES", warn_codes)

        by_handle = {rec.entity_handle: rec for rec in res.unsupported_entities}
        self.assertEqual(by_handle[polymesh.dxf.handle].category, "unsupported_polyline_mode")
        self.assertEqual(by_handle[polymesh.dxf.handle].polyline_mode, "AcDbPolygonMesh")
        self.assertIn("POLYLINE_3D_POLYMESH", by_handle[polymesh.dxf.handle].relevant_flags)

        self.assertEqual(by_handle[polyface.dxf.handle].category, "unsupported_polyline_mode")
        self.assertEqual(by_handle[polyface.dxf.handle].polyline_mode, "AcDbPolyFaceMesh")
        self.assertIn("POLYLINE_POLYFACE", by_handle[polyface.dxf.handle].relevant_flags)

        rec_cf = by_handle[curve_fit_poly.dxf.handle]
        self.assertEqual(rec_cf.category, "deferred_geometry")
        self.assertEqual(rec_cf.polyline_mode, "AcDb2dPolyline")
        self.assertIn("POLYLINE_CURVE_FIT_VERTICES_ADDED", rec_cf.relevant_flags)
        self.assertIn("VERTEX_CURVE_FIT_TANGENT", rec_cf.relevant_flags)
        self.assertIn("VERTEX_EXTRA_VERTEX_CREATED", rec_cf.relevant_flags)

        rec_sp2 = by_handle[spline_fit_2d.dxf.handle]
        self.assertEqual(rec_sp2.category, "deferred_geometry")
        self.assertEqual(rec_sp2.polyline_mode, "AcDb2dPolyline")
        self.assertIn("POLYLINE_SPLINE_FIT_VERTICES_ADDED", rec_sp2.relevant_flags)
        self.assertIn("VERTEX_SPLINE_FRAME_CONTROL_POINT", rec_sp2.relevant_flags)
        self.assertIn("VERTEX_SPLINE_VERTEX_CREATED", rec_sp2.relevant_flags)

        rec_sp3 = by_handle[spline_fit_3d.dxf.handle]
        self.assertEqual(rec_sp3.category, "deferred_geometry")
        self.assertEqual(rec_sp3.polyline_mode, "AcDb3dPolyline")
        self.assertIn("VERTEX_SPLINE_VERTEX_CREATED", rec_sp3.relevant_flags)

    def test_degenerate_malformed_and_resource_limits_for_polylines(self) -> None:
        rep = _make_inspection_report()

        # 1. Malformed / degenerate polylines skipped while valid sibling extracts
        entities = [
            # Single-vertex LWPOLYLINE -> degenerate skip
            _DummyLwPolyline([(0.0, 0.0, 0.0, 0.0, 0.0)], handle="D1", layer="A-WALL"),
            # All zero-length straight segments -> degenerate skip
            _DummyLwPolyline([(1.0, 1.0, 0.0, 0.0, 0.0), (1.0, 1.0, 0.0, 0.0, 0.0)], handle="D2", layer="A-WALL"),
            # Non-zero bulge on zero chord -> degenerate skip
            _DummyLwPolyline([(1.0, 1.0, 0.0, 0.0, 1.0), (1.0, 1.0, 0.0, 0.0, 0.0)], handle="D3", layer="A-WALL"),
            # Non-finite vertex coordinate -> malformed skip
            _DummyLwPolyline([(0.0, float("nan"), 0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0)], handle="M1", layer="A-WALL"),
            # 3D polyline with non-zero bulge -> malformed skip
            _DummyPolyline(
                [
                    _DummyVertex(location=(0.0, 0.0, 0.0), flags=0, bulge=0.5),
                    _DummyVertex(location=(1.0, 0.0, 1.0), flags=0, bulge=0.0),
                ],
                mode="AcDb3dPolyline",
                handle="M2",
                layer="A-WALL",
                flags=8,
            ),
            # Valid LWPOLYLINE with one redundant duplicate vertex + one valid segment -> kept with degenerate diag
            _DummyLwPolyline(
                [(0.0, 0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0, 0.0), (3.0, 0.0, 0.0, 0.0, 0.0)],
                handle="V1",
                layer="A-WALL",
            ),
        ]
        res = extract_dxf_geometry_from_document(_DummyDoc(entities), rep)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 1)
        poly_valid = res.primitives[0]
        assert isinstance(poly_valid, ExtractedPolylinePrimitive)
        self.assertEqual(poly_valid.provenance.entity_handle, "V1")
        self.assertEqual(len(poly_valid.segments), 1)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", poly_valid.provenance.diagnostic_codes)
        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", warn_codes)
        self.assertIn("DXF_EXTRACTION_MALFORMED_ENTITY", warn_codes)

        # 2. max_polyline_vertices cap fails closed on both LWPOLYLINE and POLYLINE
        doc_cap = self.ezdxf.new("R2018")
        doc_cap.header["$INSUNITS"] = 6
        doc_cap.header["$MEASUREMENT"] = 1
        doc_cap.modelspace().add_lwpolyline([(i, 0.0) for i in range(6)])
        rep_cap = self._inspect_doc(doc_cap, "lw_cap.dxf")
        res_lw_cap = extract_dxf_geometry_from_document(
            doc_cap,
            rep_cap,
            config=DxfGeometryExtractionConfig(max_polyline_vertices=5),
        )
        self.assertFalse(res_lw_cap.ok)
        self.assertEqual(res_lw_cap.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_lw_cap.primitives, ())

        doc_p_cap = self.ezdxf.new("R2018")
        doc_p_cap.header["$INSUNITS"] = 6
        doc_p_cap.header["$MEASUREMENT"] = 1
        doc_p_cap.modelspace().add_polyline2d([(i, 0.0) for i in range(6)])
        rep_p_cap = self._inspect_doc(doc_p_cap, "p2d_cap.dxf")
        res_p_cap = extract_dxf_geometry_from_document(
            doc_p_cap,
            rep_p_cap,
            config=DxfGeometryExtractionConfig(max_polyline_vertices=5),
        )
        self.assertFalse(res_p_cap.ok)
        self.assertEqual(res_p_cap.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_p_cap.primitives, ())

        # 3. Bounded sample handles and unsupported entity records across many deferred polylines
        doc_many = self.ezdxf.new("R2018")
        doc_many.header["$INSUNITS"] = 6
        doc_many.header["$MEASUREMENT"] = 1
        for i in range(8):
            pl = doc_many.modelspace().add_polyline2d([(float(i), 0.0), (float(i) + 1.0, 1.0)])
            pl.dxf.flags |= self.ezdxf.const.POLYLINE_SPLINE_FIT_VERTICES_ADDED
        res_many = extract_dxf_geometry_from_document(
            doc_many,
            self._inspect_doc(doc_many, "many_deferred.dxf"),
            config=DxfGeometryExtractionConfig(
                max_sample_handles_per_diagnostic=3,
                max_unsupported_entity_records=4,
            ),
        )
        self.assertTrue(res_many.ok)
        self.assertEqual(res_many.primitives, ())
        self.assertEqual(len(res_many.unsupported_entities), 4)
        def_warns = [w for w in res_many.warnings if w.code == "DXF_EXTRACTION_DEFERRED_ENTITIES"]
        self.assertEqual(len(def_warns), 1)
        self.assertEqual(def_warns[0].details["count"], 8)
        self.assertEqual(len(def_warns[0].details["sample_handles"]), 3)
        self.assertTrue(def_warns[0].details["truncated"])

    def test_units_provenance_determinism_and_immutability_polylines(self) -> None:
        # 1. Metric mm scaling on LWPOLYLINE with elevation and bulge
        doc_mm = self.ezdxf.new("R2018")
        doc_mm.header["$INSUNITS"] = 4
        doc_mm.header["$MEASUREMENT"] = 1
        doc_mm.layers.add("A-WALL")
        e_lw = doc_mm.modelspace().add_lwpolyline(
            [(0.0, 0.0, 0.0, 0.0, 1.0), (2000.0, 0.0, 0.0, 0.0, 0.0), (2000.0, 1500.0, 0.0, 0.0, 0.0)],
            format="xyseb",
            dxfattribs={"layer": "A-WALL", "elevation": 3000.0},
        )
        before_pts = list(e_lw.get_points("xyseb"))
        before_elev = float(e_lw.dxf.elevation)

        rep_mm = self._inspect_doc(doc_mm, "mm_poly.dxf")
        res1 = extract_dxf_geometry_from_document(doc_mm, rep_mm)
        res2 = extract_dxf_geometry_from_document(doc_mm, rep_mm)
        self.assertEqual(res1.canonical_json(), res2.canonical_json())
        self.assertEqual(res1.status, "ok")
        self.assertEqual(res1.warnings, ())
        self.assertIn("DXF_EXTRACTION_NONZERO_Z_DETECTED", [i.code for i in res1.infos])
        self.assertTrue(res1.units.scale_applied)
        self.assertEqual(res1.units.coordinate_unit, "meters")

        poly_mm = res1.primitives[0]
        assert isinstance(poly_mm, ExtractedPolylinePrimitive)
        self.assertAlmostEqual(poly_mm.elevation or 0.0, 3.0, delta=TOL)
        arc_seg, line_seg = poly_mm.segments
        assert isinstance(arc_seg, PolylineArcSegment)
        assert isinstance(line_seg, PolylineLineSegment)
        self._assert_vec3_close(arc_seg.start_xyz, (0.0, 0.0, 3.0))
        self._assert_vec3_close(arc_seg.end_xyz, (2.0, 0.0, 3.0))
        self._assert_vec3_close(arc_seg.center_xyz, (1.0, 0.0, 3.0))
        self.assertAlmostEqual(arc_seg.radius, 1.0, delta=TOL)
        self._assert_vec3_close(line_seg.end_xyz, (2.0, 1.5, 3.0))

        # Provenance checks
        self.assertEqual(poly_mm.provenance.entity_handle, e_lw.dxf.handle)
        self.assertEqual(poly_mm.provenance.entity_type, "LWPOLYLINE")
        self.assertEqual(poly_mm.provenance.source_layer, "A-WALL")
        self.assertEqual(poly_mm.provenance.resolved_layer, "A-WALL")
        self.assertEqual(poly_mm.provenance.block_path, ())
        self.assertEqual(poly_mm.provenance.insert_handle_path, ())
        self.assertIsNone(poly_mm.provenance.minsert_grid_index)
        self.assertEqual(poly_mm.provenance.source_units, "mm")

        # Source entity unmutated
        self.assertEqual(list(e_lw.get_points("xyseb")), before_pts)
        self.assertEqual(float(e_lw.dxf.elevation), before_elev)

        # 2. Unitless / imperial unconfirmed remains in drawing_units until confirmed override supplied
        doc_unitless = self.ezdxf.new("R2018")
        doc_unitless.header["$INSUNITS"] = 0
        doc_unitless.modelspace().add_lwpolyline([(0.0, 0.0), (10.0, 0.0)])
        rep_unitless = self._inspect_doc(doc_unitless, "unitless_poly.dxf")

        res_raw = extract_dxf_geometry_from_document(doc_unitless, rep_unitless)
        self.assertEqual(res_raw.units.coordinate_unit, "drawing_units")
        p_raw = res_raw.primitives[0]
        assert isinstance(p_raw, ExtractedPolylinePrimitive)
        self._assert_vec3_close(p_raw.segments[0].end_xyz, (10.0, 0.0, 0.0))

        res_ft = extract_dxf_geometry_from_document(
            doc_unitless,
            rep_unitless,
            config=DxfGeometryExtractionConfig(
                confirmed_unit_override="feet",
                unit_override_source="user_prompt",
            ),
        )
        self.assertEqual(res_ft.units.coordinate_unit, "meters")
        self.assertEqual(res_ft.units.unit_override_source, "user_prompt")
        p_ft = res_ft.primitives[0]
        assert isinstance(p_ft, ExtractedPolylinePrimitive)
        self._assert_vec3_close(p_ft.segments[0].end_xyz, (10.0 * 0.3048, 0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
