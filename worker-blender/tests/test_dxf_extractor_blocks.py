from __future__ import annotations

import io
import math
import os
import sys
from pathlib import Path
import types
import unittest
from unittest.mock import patch

WORKER_ROOT = Path(__file__).resolve().parents[1]
if str(WORKER_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKER_ROOT))

from designoo_dxf import (  # noqa: E402
    DxfInput,
    DxfInspectionConfig,
    DxfInspectionReport,
    inspect_dxf,
    inspect_dxf_or_raise,
)
from designoo_dxf.extraction_types import (  # noqa: E402
    DxfGeometryExtractionConfig,
    ExtractedArcPrimitive,
    ExtractedCirclePrimitive,
    ExtractedEllipsePrimitive,
    ExtractedLinePrimitive,
    ExtractedPointPrimitive,
    ExtractedPolylinePrimitive,
    PolylineEllipticalArcSegment,
)
from designoo_dxf.extractor import (  # noqa: E402
    DEFERRED_ENTITY_TYPES,
    DxfExtractionError,
    extract_dxf_geometry,
    extract_dxf_geometry_from_document,
    extract_dxf_geometry_from_document_or_raise,
    extract_dxf_geometry_or_raise,
)
from designoo_dxf.inspector import _load_and_inspect_dxf  # noqa: E402

EXPECTED_EZDXF_VERSION = "1.4.5"
REQUIRE_LIVE_EZDXF = os.environ.get("DESIGNOO_REQUIRE_LIVE_EZDXF", "").strip() == "1"

try:
    import ezdxf as _LIVE_EZDXF  # type: ignore

    HAS_EZDXF = True
except ImportError:
    _LIVE_EZDXF = None
    HAS_EZDXF = False


def _require_ezdxf_exact():
    if not HAS_EZDXF or _LIVE_EZDXF is None:
        raise unittest.SkipTest("ezdxf is not installed in this environment")
    if getattr(_LIVE_EZDXF, "__version__", None) != EXPECTED_EZDXF_VERSION:
        raise AssertionError(
            f"Expected ezdxf=={EXPECTED_EZDXF_VERSION}, found {_LIVE_EZDXF.__version__!r}"
        )
    return _LIVE_EZDXF


def _doc_to_bytes(doc) -> bytes:
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _minimal_ascii_dxf_bytes() -> bytes:
    return (
        "  0\nSECTION\n"
        "  2\nHEADER\n"
        "  9\n$ACADVER\n  1\nAC1032\n"
        "  9\n$INSUNITS\n 70\n6\n"
        "  9\n$MEASUREMENT\n 70\n1\n"
        "  0\nENDSEC\n"
        "  0\nSECTION\n"
        "  2\nENTITIES\n"
        "  0\nENDSEC\n"
        "  0\nEOF\n"
    ).encode("ascii")


def _make_stub_ezdxf_module(read_counter: list[int] | None = None, *, raise_on_read: Exception | None = None):
    class _StubHeaders(dict):
        pass

    class _StubModelspace(list):
        name = "Model"
        is_modelspace = True

    class _StubDoc:
        def __init__(self) -> None:
            self.dxfversion = "AC1032"
            self.acad_release = "R2018"
            self.encoding = "utf-8"
            self.header = _StubHeaders({"$ACADVER": "AC1032", "$INSUNITS": 6, "$MEASUREMENT": 1})
            self.layers = ()
            self.blocks = ()
            self._msp = _StubModelspace()
            self.layouts = (self._msp,)

        def modelspace(self):
            return self._msp

    def _stub_read(stream):
        if read_counter is not None:
            read_counter.append(1)
        if raise_on_read is not None:
            raise raise_on_read
        _ = stream.read()
        return _StubDoc()

    mod = types.ModuleType("ezdxf_stub")
    mod.__version__ = EXPECTED_EZDXF_VERSION
    mod.DXFError = type("DXFError", (Exception,), {})
    mod.DXFStructureError = type("DXFStructureError", (mod.DXFError,), {})
    mod.DXFVersionError = type("DXFVersionError", (mod.DXFError,), {})
    mod.DXFValueError = type("DXFValueError", (mod.DXFError,), {})
    mod.read = _stub_read
    return mod


def _eval_ellipse(prim: ExtractedEllipsePrimitive, theta: float) -> tuple[float, float, float]:
    cx, cy, cz = prim.center_xyz
    ax, ay, az = prim.major_axis_xyz
    bx, by, bz = prim.minor_axis_xyz
    c = math.cos(theta)
    s = math.sin(theta)
    return (cx + ax * c + bx * s, cy + ay * c + by * s, cz + az * c + bz * s)


def _eval_poly_ellipse_seg(seg: PolylineEllipticalArcSegment, theta: float) -> tuple[float, float, float]:
    cx, cy, cz = seg.center_xyz
    ax, ay, az = seg.major_axis_xyz
    bx, by, bz = seg.minor_axis_xyz
    c = math.cos(theta)
    s = math.sin(theta)
    return (cx + ax * c + bx * s, cy + ay * c + by * s, cz + az * c + bz * s)


class TestBlockAndSingleParseStdlib(unittest.TestCase):
    """Stdlib tests (run without ezdxf): deferred sets, single-parse wiring, and fail-closed gates."""

    def test_insert_removed_from_deferred_entity_types(self) -> None:
        self.assertNotIn("INSERT", DEFERRED_ENTITY_TYPES)
        self.assertEqual(DEFERRED_ENTITY_TYPES, frozenset({"SPLINE", "HATCH", "SOLID"}))

    def test_load_and_inspect_dxf_rejected_inputs_return_no_drawing(self) -> None:
        for bad_source in (b"", DxfInput(content=b"INVALID DXF", original_filename="../escape.dxf")):
            report, doc = _load_and_inspect_dxf(bad_source)
            self.assertFalse(report.ok)
            self.assertEqual(report.status, "rejected")
            self.assertIsNone(doc)

        read_calls: list[int] = []
        err_cls = type("DXFStructureError", (Exception,), {})
        bad_mod = _make_stub_ezdxf_module(read_calls, raise_on_read=err_cls("corrupt"))
        bad_mod.DXFStructureError = err_cls
        report2, doc2 = _load_and_inspect_dxf(_minimal_ascii_dxf_bytes(), ezdxf_module=bad_mod)
        self.assertFalse(report2.ok)
        self.assertEqual(report2.primary_error_code, "DXF_INVALID_FORMAT")
        self.assertIsNone(doc2)
        self.assertEqual(len(read_calls), 1)

    def test_load_and_inspect_dxf_parses_once_and_matches_inspect_dxf(self) -> None:
        read_calls: list[int] = []
        stub_mod = _make_stub_ezdxf_module(read_calls)
        payload = _minimal_ascii_dxf_bytes()

        report, doc = _load_and_inspect_dxf(payload, ezdxf_module=stub_mod)
        self.assertTrue(report.ok)
        self.assertIsNotNone(doc)
        self.assertEqual(len(read_calls), 1)

        pub_report = inspect_dxf(payload, ezdxf_module=stub_mod)
        self.assertEqual(report.canonical_json(), pub_report.canonical_json())
        self.assertEqual(len(read_calls), 2)

    def test_extract_dxf_geometry_missing_ezdxf_fails_closed(self) -> None:
        if HAS_EZDXF:
            ezdxf = _require_ezdxf_exact()
            self.assertEqual(ezdxf.__version__, EXPECTED_EZDXF_VERSION)
            return

        if REQUIRE_LIVE_EZDXF:
            self.fail(
                "DESIGNOO_REQUIRE_LIVE_EZDXF=1 is set, but 'ezdxf' is not installed in this environment"
            )

        res = extract_dxf_geometry(_minimal_ascii_dxf_bytes())
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())
        with self.assertRaises(DxfExtractionError) as ctx:
            extract_dxf_geometry_or_raise(_minimal_ascii_dxf_bytes())
        self.assertEqual(ctx.exception.result.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")

    def test_extract_dxf_geometry_short_circuits_when_inspection_rejects(self) -> None:
        with patch("designoo_dxf.extractor.extract_dxf_geometry_from_document") as mock_from_doc:
            res = extract_dxf_geometry(b"")
        mock_from_doc.assert_not_called()
        self.assertFalse(res.ok)
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())

    def test_public_package_exports_and_no_private_helper_leaks(self) -> None:
        import designoo_dxf

        required_public = (
            "extract_dxf_geometry",
            "extract_dxf_geometry_or_raise",
            "extract_dxf_geometry_from_document",
            "extract_dxf_geometry_from_document_or_raise",
            "inspect_dxf",
            "inspect_dxf_or_raise",
            "DxfExtractionError",
            "DxfIngestionError",
            "DxfGeometryExtractionConfig",
            "DxfGeometryExtractionResult",
            "DxfExtractionUnits",
            "DxfExtractionStatistics",
            "ExtractedLinePrimitive",
            "ExtractedPolylinePrimitive",
            "ExtractedArcPrimitive",
            "ExtractedCirclePrimitive",
            "ExtractedEllipsePrimitive",
            "ExtractedPointPrimitive",
            "PolylineLineSegment",
            "PolylineArcSegment",
            "PolylineEllipticalArcSegment",
            "PrimitiveProvenance",
            "TransformSummary",
            "UnsupportedEntityRecord",
            "DXF_GEOMETRY_SCHEMA_TAG",
            "DXF_EXTRACTION_ERROR_CODES",
            "DXF_EXTRACTION_WARNING_CODES",
            "DXF_EXTRACTION_INFO_CODES",
            "DEFAULT_MAX_BLOCK_DEPTH",
        )
        for name in required_public:
            self.assertIn(name, designoo_dxf.__all__)
            self.assertTrue(hasattr(designoo_dxf, name), msg=f"Missing export: {name}")

        # Verify no private/internal helpers leak into package __all__
        for exported in designoo_dxf.__all__:
            self.assertFalse(exported.startswith("_"), msg=f"Private symbol leaked in __all__: {exported}")
        for private_name in (
            "_load_and_inspect_dxf",
            "_safe_read_ezdxf_doc",
            "_build_minsert_cell_matrix44",
            "_extract_line_primitive",
        ):
            self.assertNotIn(private_name, designoo_dxf.__all__)

        self.assertIs(designoo_dxf.extract_dxf_geometry, extract_dxf_geometry)
        self.assertIs(designoo_dxf.extract_dxf_geometry_or_raise, extract_dxf_geometry_or_raise)
        self.assertIs(designoo_dxf.DxfExtractionError, DxfExtractionError)
        self.assertIs(designoo_dxf.DxfGeometryExtractionConfig, DxfGeometryExtractionConfig)

    def test_extraction_config_resource_limit_consistency(self) -> None:
        cfg = DxfGeometryExtractionConfig()
        self.assertEqual(cfg.max_block_depth, 16)
        self.assertFalse(hasattr(cfg, "max_block_nesting_depth"))

        # All 7 core P2.2 resource limits must reject non-positive values fail-closed
        for field_name in (
            "max_block_depth",
            "max_minsert_instances",
            "max_expanded_entities",
            "max_polyline_vertices",
            "max_unsupported_entity_records",
            "max_sample_handles_per_diagnostic",
            "max_processing_seconds",
        ):
            for bad_val in (0, -1):
                with self.assertRaises(ValueError, msg=f"{field_name}={bad_val} should raise ValueError"):
                    DxfGeometryExtractionConfig(**{field_name: bad_val})


@unittest.skipUnless(HAS_EZDXF, "Requires live ezdxf==1.4.5 (not installed in container)")
class TestInsertBlockMinsertWithEzdxf(unittest.TestCase):
    """Live ezdxf 1.4.5 tests for INSERT, BLOCK nesting, MINSERT arrays, safety caps, and single-parse."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    def _new_metric_doc(self, version: str = "R2018"):
        doc = self.ezdxf.new(version)
        doc.header["$INSUNITS"] = 6  # meters
        doc.header["$MEASUREMENT"] = 1
        return doc

    def _inspect_doc(self, doc, filename: str = "blocks_test.dxf") -> DxfInspectionReport:
        return inspect_dxf_or_raise(_doc_to_bytes(doc), config=DxfInspectionConfig(), ezdxf_module=self.ezdxf)

    def _assert_pt_almost(self, actual: tuple[float, float, float], expected: tuple[float, float, float], places: int = 6) -> None:
        self.assertAlmostEqual(actual[0], expected[0], places=places)
        self.assertAlmostEqual(actual[1], expected[1], places=places)
        self.assertAlmostEqual(actual[2], expected[2], places=places)

    # ------------------------------------------------------------------
    # Group A: Direct INSERT extraction
    # ------------------------------------------------------------------

    def test_direct_insert_extracts_all_supported_primitive_types(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-DOOR")
        blk = doc.blocks.new("FIXTURE_SET")
        blk.add_line((0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        blk.add_point((0.5, 0.5, 0.0))
        blk.add_arc((0.0, 0.0, 0.0), radius=1.0, start_angle=0.0, end_angle=90.0)
        blk.add_circle((2.0, 0.0, 0.0), radius=0.5)
        blk.add_ellipse((4.0, 0.0, 0.0), major_axis=(1.0, 0.0, 0.0), ratio=0.5)
        blk.add_lwpolyline([(0.0, 1.0), (1.0, 1.0, 0.0, 0.0, 1.0), (2.0, 1.0)], dxfattribs={"flags": 0})
        p2d = blk.add_polyline2d([(0.0, 2.0), (1.0, 2.0)])
        p3d = blk.add_polyline3d([(0.0, 3.0, 0.0), (1.0, 3.0, 2.0)])
        self.assertIsNotNone(p2d)
        self.assertIsNotNone(p3d)

        msp = doc.modelspace()
        msp.add_line((-1.0, 0.0, 0.0), (0.0, 0.0, 0.0), dxfattribs={"layer": "A-DOOR"})
        ins = msp.add_blockref("FIXTURE_SET", (10.0, 20.0, 0.0), dxfattribs={"layer": "A-DOOR"})

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)

        self.assertEqual(
            [p.kind for p in res.primitives],
            ["line", "line", "point", "arc", "circle", "ellipse", "polyline", "polyline", "polyline"],
        )
        # First is direct modelspace entity; next 8 are expanded from FIXTURE_SET
        self.assertIsNone(res.primitives[0].provenance.root_block_name)
        for bp in res.primitives[1:]:
            self.assertEqual(bp.provenance.root_block_name, "FIXTURE_SET")
            self.assertEqual(bp.provenance.block_path, ("FIXTURE_SET",))
            self.assertEqual(bp.provenance.insert_handle_path, (ins.dxf.handle,))
            self.assertEqual(bp.provenance.resolved_layer, "A-DOOR")

        self._assert_pt_almost(res.primitives[1].start_xyz, (10.0, 20.0, 0.0))
        self._assert_pt_almost(res.primitives[1].end_xyz, (11.0, 20.0, 0.0))
        self._assert_pt_almost(res.primitives[2].position_xyz, (10.5, 20.5, 0.0))
        self._assert_pt_almost(res.primitives[3].center_xyz, (10.0, 20.0, 0.0))
        self._assert_pt_almost(res.primitives[4].center_xyz, (12.0, 20.0, 0.0))
        self._assert_pt_almost(res.primitives[5].center_xyz, (14.0, 20.0, 0.0))
        self.assertEqual(res.statistics.max_block_depth_reached, 1)
        self.assertEqual(res.statistics.source_modelspace_entities, 2)
        self.assertEqual(res.statistics.total_expanded_entities, 10)

    def test_empty_and_annotation_only_blocks(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-ANNO")
        doc.blocks.new("EMPTY_BLK")
        anno_blk = doc.blocks.new("TAG_BLK")
        anno_blk.add_text("ROOM 101", dxfattribs={"layer": "0"})
        anno_blk.add_mtext("NOTE", dxfattribs={"layer": "A-ANNO"})
        anno_blk.add_attdef("TAG", (0, 0), dxfattribs={"layer": "0"})

        msp = doc.modelspace()
        msp.add_blockref("EMPTY_BLK", (0, 0), dxfattribs={"layer": "A-ANNO"})
        msp.add_blockref("TAG_BLK", (5, 5), dxfattribs={"layer": "A-ANNO"})

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document(doc, rep)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(res.primitives, ())
        self.assertEqual(res.statistics.skipped_annotation_counts, {"ATTDEF": 1, "MTEXT": 1, "TEXT": 1})
        self.assertIn("DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED", [w.code for w in res.warnings])

    # ------------------------------------------------------------------
    # Group B: Transform composition inside INSERT
    # ------------------------------------------------------------------

    def test_insert_translation_rotation_uniform_scale_and_base_point(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-WALL")
        blk = doc.blocks.new("WING", base_point=(1.0, 2.0, 0.0))
        e_line = blk.add_line((1.0, 2.0, 0.0), (3.0, 2.0, 0.0))
        e_arc = blk.add_arc((1.0, 2.0, 0.0), radius=1.0, start_angle=0.0, end_angle=90.0)

        msp = doc.modelspace()
        ins = msp.add_blockref(
            "WING",
            (10.0, 20.0, 3.0),
            dxfattribs={"layer": "A-WALL", "xscale": 2.0, "yscale": 2.0, "zscale": 2.0, "rotation": 90.0},
        )
        m_ez = ins.matrix44()
        exp_start = tuple(m_ez.transform(e_line.dxf.start))
        exp_end = tuple(m_ez.transform(e_line.dxf.end))
        exp_arc_mid = tuple(m_ez.transform((1.0 + math.cos(math.pi / 4), 2.0 + math.sin(math.pi / 4), 0.0)))

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)
        line_p, arc_p = res.primitives
        self.assertIsInstance(line_p, ExtractedLinePrimitive)
        self.assertIsInstance(arc_p, ExtractedArcPrimitive)
        self._assert_pt_almost(line_p.start_xyz, exp_start)
        self._assert_pt_almost(line_p.end_xyz, exp_end)
        # Base point (1,2,0) subtracted -> maps exactly to insert_point (10,20,3), then (10, 24, 3)
        self._assert_pt_almost(line_p.start_xyz, (10.0, 20.0, 3.0))
        self._assert_pt_almost(line_p.end_xyz, (10.0, 24.0, 3.0))
        self.assertAlmostEqual(arc_p.radius, 2.0, places=6)
        self._assert_pt_almost(arc_p.center_xyz, (10.0, 20.0, 3.0))
        # Mid-angle on CCW arc in WCS rotated +90 from [0, 90] -> [90, 180], mid=135 deg
        mid_rad = math.radians(135.0)
        actual_mid = (
            arc_p.center_xyz[0] + arc_p.radius * math.cos(mid_rad),
            arc_p.center_xyz[1] + arc_p.radius * math.sin(mid_rad),
            arc_p.center_xyz[2],
        )
        self._assert_pt_almost(actual_mid, exp_arc_mid)
        self.assertIn("DXF_EXTRACTION_NONZERO_Z_DETECTED", [i.code for i in res.infos])

    def test_insert_non_uniform_scale_and_mirror_promotion(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-EQUIP")
        blk = doc.blocks.new("CURVE_BLK")
        blk.add_circle((0.0, 0.0, 0.0), radius=1.0)
        blk.add_arc((0.0, 0.0, 0.0), radius=1.0, start_angle=0.0, end_angle=90.0)
        bulge_45 = math.tan(math.pi / 8.0)
        blk.add_lwpolyline(
            [
                (0.0, 0.0, 0.0, 0.0, 1.0),
                (2.0, 0.0, 0.0, 0.0, -bulge_45),
                (3.0, 1.0, 0.0, 0.0, 0.0),
            ],
            format="xyseb",
        )
        blk.add_ellipse(
            center=(0.0, 0.0, 0.0),
            major_axis=(2.0, 0.0, 0.0),
            ratio=0.5,
            start_param=0.0,
            end_param=0.5 * math.pi,
        )

        msp = doc.modelspace()
        ins_nonunif = msp.add_blockref(
            "CURVE_BLK",
            (5.0, 6.0, 0.0),
            dxfattribs={"layer": "A-EQUIP", "xscale": 3.0, "yscale": 1.5, "rotation": 30.0},
        )
        ins_mirror = msp.add_blockref(
            "CURVE_BLK",
            (-5.0, 0.0, 0.0),
            dxfattribs={"layer": "A-EQUIP", "xscale": -1.0, "yscale": 1.0},
        )
        ins_mir_nonunif = msp.add_blockref(
            "CURVE_BLK",
            (2.0, -4.0, 0.0),
            dxfattribs={"layer": "A-EQUIP", "xscale": -2.0, "yscale": 1.0, "rotation": 25.0},
        )

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)
        c_nu, a_nu, p_nu, e_nu, c_m, a_m, p_m, e_m, c_mnu, a_mnu, p_mnu, e_mnu = res.primitives

        self.assertIsInstance(c_nu, ExtractedEllipsePrimitive)
        self.assertIsInstance(a_nu, ExtractedEllipsePrimitive)
        self.assertIsInstance(p_nu, ExtractedPolylinePrimitive)
        self.assertIsInstance(p_nu.segments[0], PolylineEllipticalArcSegment)
        self.assertIsInstance(p_nu.segments[1], PolylineEllipticalArcSegment)
        self.assertIsInstance(e_nu, ExtractedEllipsePrimitive)
        self.assertEqual(c_nu.provenance.diagnostic_codes, ("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED",))
        self.assertTrue(c_nu.provenance.transform_summary.has_non_uniform_scale)

        m_nu = ins_nonunif.matrix44()
        # Verify ellipse curve points match exact Matrix44 transform of local circle/arc/bulge-arc
        self._assert_pt_almost(_eval_ellipse(c_nu, c_nu.start_param), tuple(m_nu.transform((1.0, 0.0, 0.0))))
        self._assert_pt_almost(a_nu.start_xyz, tuple(m_nu.transform((1.0, 0.0, 0.0))))
        self._assert_pt_almost(a_nu.end_xyz, tuple(m_nu.transform((0.0, 1.0, 0.0))))
        arc_span = (a_nu.end_param - a_nu.start_param) % math.tau
        self._assert_pt_almost(
            _eval_ellipse(a_nu, a_nu.start_param + 0.5 * arc_span),
            tuple(m_nu.transform((math.cos(math.pi / 4.0), math.sin(math.pi / 4.0), 0.0))),
        )

        # Bulge arc midpoint from (0,0)->(2,0) bulge=1 is lower semicircle (1, -1, 0)
        poly_seg = p_nu.segments[0]
        exp_bulge_mid = tuple(m_nu.transform((1.0, -1.0, 0.0)))
        seg_span = (poly_seg.end_param - poly_seg.start_param) % math.tau
        self._assert_pt_almost(_eval_poly_ellipse_seg(poly_seg, poly_seg.start_param + 0.5 * seg_span), exp_bulge_mid)

        # Uniformly mirrored instance (xscale=-1, yscale=1)
        self.assertIsInstance(c_m, ExtractedCirclePrimitive)
        self.assertIsInstance(a_m, ExtractedArcPrimitive)
        self.assertTrue(a_m.provenance.transform_summary.is_mirrored)
        self.assertFalse(a_m.is_ccw)
        self._assert_pt_almost(a_m.start_xyz, (-6.0, 0.0, 0.0))
        self._assert_pt_almost(a_m.end_xyz, (-5.0, 1.0, 0.0))
        self.assertIsInstance(p_m, ExtractedPolylinePrimitive)
        self.assertIsInstance(e_m, ExtractedEllipsePrimitive)
        self._assert_pt_almost(_eval_ellipse(e_m, e_m.start_param), e_m.start_xyz)
        self._assert_pt_almost(_eval_ellipse(e_m, e_m.end_param), e_m.end_xyz)

        # Combined mirrored + non-uniformly scaled INSERT (xscale=-2.0, yscale=1.0, rot=25)
        m_mnu = ins_mir_nonunif.matrix44()
        self.assertIsInstance(c_mnu, ExtractedEllipsePrimitive)
        self.assertIsInstance(a_mnu, ExtractedEllipsePrimitive)
        self.assertIsInstance(p_mnu, ExtractedPolylinePrimitive)
        self.assertIsInstance(p_mnu.segments[0], PolylineEllipticalArcSegment)
        self.assertIsInstance(p_mnu.segments[1], PolylineEllipticalArcSegment)
        self.assertIsInstance(e_mnu, ExtractedEllipsePrimitive)
        self.assertTrue(a_mnu.provenance.transform_summary.is_mirrored)
        self.assertTrue(a_mnu.provenance.transform_summary.has_non_uniform_scale)

        self._assert_pt_almost(a_mnu.start_xyz, tuple(m_mnu.transform((1.0, 0.0, 0.0))))
        self._assert_pt_almost(a_mnu.end_xyz, tuple(m_mnu.transform((0.0, 1.0, 0.0))))
        self._assert_pt_almost(_eval_ellipse(a_mnu, a_mnu.start_param), a_mnu.start_xyz)
        self._assert_pt_almost(_eval_ellipse(a_mnu, a_mnu.end_param), a_mnu.end_xyz)
        mnu_arc_span = (a_mnu.end_param - a_mnu.start_param) % math.tau
        self._assert_pt_almost(
            _eval_ellipse(a_mnu, a_mnu.start_param + 0.5 * mnu_arc_span),
            tuple(m_mnu.transform((math.cos(math.pi / 4.0), math.sin(math.pi / 4.0), 0.0))),
        )

        # Positive bulge (+1.0) and negative bulge (-tan(pi/8)) under mirror + non-uniform scale
        seg0 = p_mnu.segments[0]
        seg1 = p_mnu.segments[1]
        self._assert_pt_almost(seg0.start_xyz, tuple(m_mnu.transform((0.0, 0.0, 0.0))))
        self._assert_pt_almost(seg0.end_xyz, tuple(m_mnu.transform((2.0, 0.0, 0.0))))
        self._assert_pt_almost(_eval_poly_ellipse_seg(seg0, seg0.start_param), seg0.start_xyz)
        self._assert_pt_almost(_eval_poly_ellipse_seg(seg0, seg0.end_param), seg0.end_xyz)
        seg0_span = (seg0.end_param - seg0.start_param) % math.tau
        self._assert_pt_almost(
            _eval_poly_ellipse_seg(seg0, seg0.start_param + 0.5 * seg0_span),
            tuple(m_mnu.transform((1.0, -1.0, 0.0))),
        )

        # Negative bulge from (2,0)->(3,1) with center (3,0), radius 1, CW 180->90 deg -> midpoint angle 135 deg
        self._assert_pt_almost(seg1.start_xyz, tuple(m_mnu.transform((2.0, 0.0, 0.0))))
        self._assert_pt_almost(seg1.end_xyz, tuple(m_mnu.transform((3.0, 1.0, 0.0))))
        self._assert_pt_almost(_eval_poly_ellipse_seg(seg1, seg1.start_param), seg1.start_xyz)
        self._assert_pt_almost(_eval_poly_ellipse_seg(seg1, seg1.end_param), seg1.end_xyz)
        seg1_span = (seg1.end_param - seg1.start_param) % math.tau
        local_cw_mid = (3.0 + math.cos(math.radians(135.0)), math.sin(math.radians(135.0)), 0.0)
        self._assert_pt_almost(
            _eval_poly_ellipse_seg(seg1, seg1.start_param + 0.5 * seg1_span),
            tuple(m_mnu.transform(local_cw_mid)),
        )

        # Mirrored non-uniform partial ELLIPSE matches forward parameter orientation
        self._assert_pt_almost(e_mnu.start_xyz, tuple(m_mnu.transform((2.0, 0.0, 0.0))))
        self._assert_pt_almost(e_mnu.end_xyz, tuple(m_mnu.transform((0.0, 1.0, 0.0))))
        self._assert_pt_almost(_eval_ellipse(e_mnu, e_mnu.start_param), e_mnu.start_xyz)
        self._assert_pt_almost(_eval_ellipse(e_mnu, e_mnu.end_param), e_mnu.end_xyz)
        mnu_el_span = (e_mnu.end_param - e_mnu.start_param) % math.tau
        self._assert_pt_almost(
            _eval_ellipse(e_mnu, e_mnu.start_param + 0.5 * mnu_el_span),
            tuple(m_mnu.transform((2.0 * math.cos(math.pi / 4.0), math.sin(math.pi / 4.0), 0.0))),
        )


    def test_insert_with_non_default_extrusion(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-3D")
        blk = doc.blocks.new("TILT_BLK")
        e_line = blk.add_line((1.0, 2.0, 0.0), (4.0, 2.0, 0.0))

        msp = doc.modelspace()
        ext = (1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0), 1.0 / math.sqrt(3.0))
        ins = msp.add_blockref(
            "TILT_BLK",
            (2.0, -1.0, 0.5),
            dxfattribs={"layer": "A-3D", "rotation": 40.0, "extrusion": ext},
        )
        m_ez = ins.matrix44()
        exp_s = tuple(m_ez.transform(e_line.dxf.start))
        exp_e = tuple(m_ez.transform(e_line.dxf.end))

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)
        self.assertEqual(len(res.primitives), 1)
        lp = res.primitives[0]
        self.assertIsInstance(lp, ExtractedLinePrimitive)
        self._assert_pt_almost(lp.start_xyz, exp_s)
        self._assert_pt_almost(lp.end_xyz, exp_e)

    # ------------------------------------------------------------------
    # Group C: Nested BLOCKs, Layer "0" inheritance, ATTRIBs & Provenance
    # ------------------------------------------------------------------

    def test_multi_level_nested_blocks_layer_0_inheritance_and_attribs(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-UNIT")
        doc.layers.add("A-GLAZ")
        doc.layers.add("A-DOOR-SPECIAL")

        leaf = doc.blocks.new("LEAF_PANEL")
        leaf_line = leaf.add_line((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), dxfattribs={"layer": "0"})
        leaf_glaz = leaf.add_line((0.0, 0.2, 0.0), (1.0, 0.2, 0.0), dxfattribs={"layer": "A-GLAZ"})

        mid = doc.blocks.new("SUB_ASSEMBLY", base_point=(0.0, 0.0, 0.0))
        mid_ins = mid.add_blockref(
            "LEAF_PANEL",
            (2.0, 0.0, 0.0),
            dxfattribs={"layer": "0", "rotation": 90.0},
        )
        mid_ins.add_attrib("TYPE", "DOUBLE", (0.0, 0.0))
        mid_ins.add_attrib("FINISH", "OAK", (0.0, 0.0))

        # Sibling second reference to same LEAF_PANEL on explicit layer A-DOOR-SPECIAL
        mid_ins2 = mid.add_blockref(
            "LEAF_PANEL",
            (0.0, 5.0, 0.0),
            dxfattribs={"layer": "A-DOOR-SPECIAL"},
        )

        msp = doc.modelspace()
        root_ins = msp.add_blockref(
            "SUB_ASSEMBLY",
            (10.0, 10.0, 0.0),
            dxfattribs={"layer": "A-UNIT", "xscale": 2.0, "yscale": 2.0, "rotation": 90.0},
        )
        root_ins.add_attrib("UNIT_ID", "U-204", (0.0, 0.0))
        root_ins.add_attrib("FINISH", "WALNUT", (0.0, 0.0))

        # Verify against chained ezdxf Matrix44.chain(leaf_local, root_local)
        composed_1 = self.ezdxf.math.Matrix44.chain(mid_ins.matrix44(), root_ins.matrix44())
        composed_2 = self.ezdxf.math.Matrix44.chain(mid_ins2.matrix44(), root_ins.matrix44())

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)

        self.assertEqual(len(res.primitives), 4)
        self.assertEqual(res.statistics.max_block_depth_reached, 2)

        p0, p1, p2, p3 = res.primitives
        # Layer inheritance through 2 levels: leaf layer "0" -> mid layer "0" -> root layer "A-UNIT"
        self.assertEqual(p0.provenance.source_layer, "0")
        self.assertEqual(p0.provenance.resolved_layer, "A-UNIT")
        # Explicit layer "A-GLAZ" never overwritten
        self.assertEqual(p1.provenance.source_layer, "A-GLAZ")
        self.assertEqual(p1.provenance.resolved_layer, "A-GLAZ")
        # Sibling leaf under A-DOOR-SPECIAL inherits "A-DOOR-SPECIAL"
        self.assertEqual(p2.provenance.source_layer, "0")
        self.assertEqual(p2.provenance.resolved_layer, "A-DOOR-SPECIAL")
        self.assertEqual(p3.provenance.resolved_layer, "A-GLAZ")

        # Provenance paths and ATTRIB merging (child overrides parent FINISH="OAK" over "WALNUT")
        self.assertEqual(p0.provenance.root_block_name, "SUB_ASSEMBLY")
        self.assertEqual(p0.provenance.block_path, ("SUB_ASSEMBLY", "LEAF_PANEL"))
        self.assertEqual(p0.provenance.insert_handle_path, (root_ins.dxf.handle, mid_ins.dxf.handle))
        self.assertEqual(dict(p0.provenance.attribs), {"FINISH": "OAK", "TYPE": "DOUBLE", "UNIT_ID": "U-204"})
        self.assertEqual(dict(p2.provenance.attribs), {"FINISH": "WALNUT", "UNIT_ID": "U-204"})

        # Order-sensitive composed geometry verification
        self._assert_pt_almost(p0.start_xyz, tuple(composed_1.transform(leaf_line.dxf.start)))
        self._assert_pt_almost(p0.end_xyz, tuple(composed_1.transform(leaf_line.dxf.end)))
        self._assert_pt_almost(p1.start_xyz, tuple(composed_1.transform(leaf_glaz.dxf.start)))
        self._assert_pt_almost(p2.start_xyz, tuple(composed_2.transform(leaf_line.dxf.start)))
        self._assert_pt_almost(p2.end_xyz, tuple(composed_2.transform(leaf_line.dxf.end)))

        # Distinct primitive IDs for sibling instances of the same child block
        ids = [p.provenance.primitive_id for p in res.primitives]
        self.assertEqual(len(set(ids)), 4)

    # ------------------------------------------------------------------
    # Group D: MINSERT rectangular grid arrays
    # ------------------------------------------------------------------

    def test_minsert_2x3_with_scale_rotation_and_base_point_matches_ezdxf_multi_insert(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-FURN")
        blk = doc.blocks.new("DESK", base_point=(1.0, 0.5, 0.0))
        e_line = blk.add_line((1.0, 0.5, 0.0), (2.0, 0.5, 0.0), dxfattribs={"layer": "0"})

        msp = doc.modelspace()
        ins = msp.add_blockref(
            "DESK",
            (10.0, 20.0, 0.0),
            dxfattribs={
                "layer": "A-FURN",
                "xscale": 2.0,
                "yscale": 1.5,
                "rotation": 30.0,
                "row_count": 2,
                "column_count": 3,
                "row_spacing": 5.0,
                "column_spacing": 4.0,
            },
        )

        # ezdxf Insert.multi_insert() yields matrices row-by-row (or col-by-col? Verify cell positions explicitly!)
        rad = math.radians(30.0)
        expected_grid_starts: list[tuple[int, int, tuple[float, float, float], tuple[float, float, float]]] = []
        for r in range(2):
            for c in range(3):
                # Local base point is (1.0, 0.5) so line start maps to insert_pt + Rot(30)*(c*4, r*5)
                dx = c * 4.0 * math.cos(rad) - r * 5.0 * math.sin(rad)
                dy = c * 4.0 * math.sin(rad) + r * 5.0 * math.cos(rad)
                sx = 10.0 + dx
                sy = 20.0 + dy
                # Line end is (+1, 0) in block -> scaled by xscale=2 -> +2 along Rot(30)
                ex = sx + 2.0 * math.cos(rad)
                ey = sy + 2.0 * math.sin(rad)
                expected_grid_starts.append((r, c, (sx, sy, 0.0), (ex, ey, 0.0)))

        # Also cross-check our cell starts against ezdxf's multi_insert() virtual entities
        ez_virtuals = list(ins.multi_insert())
        self.assertEqual(len(ez_virtuals), 6)
        ez_starts = {
            (round(tuple(v.matrix44().transform(e_line.dxf.start))[0], 6),
             round(tuple(v.matrix44().transform(e_line.dxf.start))[1], 6))
            for v in ez_virtuals
        }

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)
        self.assertEqual(len(res.primitives), 6)
        self.assertIn("DXF_EXTRACTION_MINSERT_EXPANDED", [i.code for i in res.infos])

        for idx, (prim, (r, c, exp_s, exp_e)) in enumerate(zip(res.primitives, expected_grid_starts)):
            self.assertEqual(prim.provenance.minsert_grid_index, (r, c), msg=f"cell {idx}")
            self.assertIn("DXF_EXTRACTION_MINSERT_EXPANDED", prim.provenance.diagnostic_codes)
            self._assert_pt_almost(prim.start_xyz, exp_s)
            self._assert_pt_almost(prim.end_xyz, exp_e)
            self.assertIn((round(prim.start_xyz[0], 6), round(prim.start_xyz[1], 6)), ez_starts)

        self.assertEqual(len({p.provenance.primitive_id for p in res.primitives}), 6)

    def test_minsert_1row_1col_nested_minsert_and_limit_cap(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-GRID")
        cell_blk = doc.blocks.new("BAY_COL")
        cell_blk.add_point((0.0, 0.0, 0.0))

        # Nested 2x2 MINSERT inside 2x2 MINSERT -> 16 points (with inner scale=2 and outer shift=(100,0))
        sub_grid = doc.blocks.new("BAY_2X2")
        sub_grid.add_blockref(
            "BAY_COL",
            (0.0, 0.0, 0.0),
            dxfattribs={
                "xscale": 2.0,
                "yscale": 2.0,
                "row_count": 2,
                "column_count": 2,
                "row_spacing": 1.0,
                "column_spacing": 1.0,
            },
        )

        msp = doc.modelspace()
        # 1x3 MINSERT -> (0,0), (2,0), (4,0)
        msp.add_blockref(
            "BAY_COL",
            (0.0, 0.0, 0.0),
            dxfattribs={"layer": "A-GRID", "row_count": 1, "column_count": 3, "column_spacing": 2.0},
        )
        # 3x1 MINSERT -> (10,0), (10,2), (10,4)
        msp.add_blockref(
            "BAY_COL",
            (10.0, 0.0, 0.0),
            dxfattribs={"layer": "A-GRID", "row_count": 3, "column_count": 1, "row_spacing": 2.0},
        )
        # Nested 2x2 MINSERT inside 2x2 MINSERT -> 16 points at (100 + c_o*10 + c_i*1, r_o*10 + r_i*1)
        msp.add_blockref(
            "BAY_2X2",
            (100.0, 0.0, 0.0),
            dxfattribs={"layer": "A-GRID", "row_count": 2, "column_count": 2, "row_spacing": 10.0, "column_spacing": 10.0},
        )

        rep = self._inspect_doc(doc)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)
        self.assertEqual(len(res.primitives), 3 + 3 + 16)
        self.assertEqual(len({p.provenance.primitive_id for p in res.primitives}), 22)
        self.assertTrue(all(isinstance(p, ExtractedPointPrimitive) for p in res.primitives))

        # Verify 1x3 MINSERT coordinates & grid indices
        for col_idx, prim in enumerate(res.primitives[:3]):
            self.assertEqual(prim.provenance.minsert_grid_index, (0, col_idx))
            self._assert_pt_almost(prim.position_xyz, (col_idx * 2.0, 0.0, 0.0))

        # Verify 3x1 MINSERT coordinates & grid indices
        for row_idx, prim in enumerate(res.primitives[3:6]):
            self.assertEqual(prim.provenance.minsert_grid_index, (row_idx, 0))
            self._assert_pt_almost(prim.position_xyz, (10.0, row_idx * 2.0, 0.0))

        # Verify nested 2x2-inside-2x2 MINSERT world coordinates & inner grid indices
        nested_prims = res.primitives[6:]
        expected_nested = [
            (
                (r_i, c_i),
                (100.0 + c_o * 10.0 + c_i * 1.0, r_o * 10.0 + r_i * 1.0, 0.0),
            )
            for r_o in range(2)
            for c_o in range(2)
            for r_i in range(2)
            for c_i in range(2)
        ]
        for prim, (exp_grid, exp_pos) in zip(nested_prims, expected_nested):
            self.assertEqual(prim.provenance.block_path, ("BAY_2X2", "BAY_COL"))
            self.assertEqual(prim.provenance.minsert_grid_index, exp_grid)
            self._assert_pt_almost(prim.position_xyz, exp_pos)

        # Reject when MINSERT exceeds max_minsert_instances
        doc_big = self._new_metric_doc()
        b = doc_big.blocks.new("COL")
        b.add_point((0, 0, 0))
        doc_big.modelspace().add_blockref(
            "COL",
            (0, 0, 0),
            dxfattribs={"row_count": 3, "column_count": 4, "row_spacing": 1.0, "column_spacing": 1.0},
        )
        rep_big = self._inspect_doc(doc_big, "minsert_cap.dxf")
        res_cap = extract_dxf_geometry_from_document(
            doc_big,
            rep_big,
            config=DxfGeometryExtractionConfig(max_minsert_instances=10),
        )
        self.assertFalse(res_cap.ok)
        self.assertEqual(res_cap.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_cap.primitives, ())

    # ------------------------------------------------------------------
    # Group E: Safety, Cycles, Depth/Entity/Time Caps, XREF, Malformed
    # ------------------------------------------------------------------

    def test_circular_block_reference_fails_closed(self) -> None:
        # Indirect case-insensitive cycle: A -> B -> C -> a
        doc = self._new_metric_doc()
        ba = doc.blocks.new("BLOCK_A")
        bb = doc.blocks.new("BLOCK_B")
        bc = doc.blocks.new("BLOCK_C")
        ba.add_blockref("BLOCK_B", (0, 0))
        bb.add_blockref("BLOCK_C", (0, 0))
        bc.add_blockref("block_a", (0, 0))
        doc.modelspace().add_line((0, 0), (1, 0))
        doc.modelspace().add_blockref("BLOCK_A", (0, 0))

        rep = self._inspect_doc(doc, "cycle.dxf")
        res = extract_dxf_geometry_from_document(doc, rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_CIRCULAR_BLOCK_REF")
        self.assertEqual(res.primitives, ())

        # Direct self-cycle: SELF -> SELF
        doc_self = self._new_metric_doc()
        bs = doc_self.blocks.new("SELF_BLK")
        bs.add_blockref("SELF_BLK", (0, 0))
        doc_self.modelspace().add_blockref("SELF_BLK", (0, 0))
        rep_self = self._inspect_doc(doc_self, "self_cycle.dxf")
        res_self = extract_dxf_geometry_from_document(doc_self, rep_self)
        self.assertFalse(res_self.ok)
        self.assertEqual(res_self.primary_error_code, "DXF_EXTRACTION_CIRCULAR_BLOCK_REF")
        self.assertEqual(res_self.primitives, ())

    def test_block_depth_entity_bomb_and_timeout_caps_fail_closed(self) -> None:
        doc = self._new_metric_doc()
        b3 = doc.blocks.new("B3")
        b3.add_line((0, 0), (1, 0))
        b3.add_line((0, 1), (1, 1))
        b2 = doc.blocks.new("B2")
        for i in range(4):
            b2.add_blockref("B3", (float(i), 0.0))
        b1 = doc.blocks.new("B1")
        for i in range(4):
            b1.add_blockref("B2", (0.0, float(i)))
        doc.modelspace().add_blockref("B1", (0.0, 0.0))

        rep = self._inspect_doc(doc, "bomb.dxf")

        # 1. Depth exceeded (needs 3 levels, cap at 2)
        res_depth = extract_dxf_geometry_from_document(
            doc,
            rep,
            config=DxfGeometryExtractionConfig(max_block_depth=2),
        )
        self.assertFalse(res_depth.ok)
        self.assertEqual(res_depth.primary_error_code, "DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED")
        self.assertEqual(res_depth.primitives, ())

        # 2. Expanded entity explosion cap (4*4*2 = 32 leaves + intermediate inserts > 15)
        res_ent = extract_dxf_geometry_from_document(
            doc,
            rep,
            config=DxfGeometryExtractionConfig(max_expanded_entities=15),
        )
        self.assertFalse(res_ent.ok)
        self.assertEqual(res_ent.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_ent.primitives, ())

        # 3. Processing timeout fail-closed
        with patch("designoo_dxf.extractor.time.monotonic", side_effect=[10.0, 50.0]):
            res_time = extract_dxf_geometry_from_document(
                doc,
                rep,
                config=DxfGeometryExtractionConfig(max_processing_seconds=5.0),
            )
        self.assertFalse(res_time.ok)
        self.assertEqual(res_time.primary_error_code, "DXF_EXTRACTION_TIMEOUT")
        self.assertEqual(res_time.primitives, ())

    def test_missing_block_xref_malformed_insert_and_nested_unsupported_entities(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-SITE")

        # XREF block definition pointing to nonexistent path (must NEVER attempt disk I/O)
        xref_blk = doc.blocks.new("EXTERNAL_SITE_XREF")
        xref_blk.block.dxf.flags = xref_blk.block.dxf.flags | 4
        if xref_blk.block.dxf.is_supported("xref_path"):
            xref_blk.block.dxf.xref_path = "/nonexistent/secret/path/site.dwg"

        nested = doc.blocks.new("MIXED_BLK")
        nested.add_line((0, 0), (2, 0), dxfattribs={"layer": "0"})
        nested.add_3dface([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dxfattribs={"layer": "0"})
        nested.add_spline([(0, 0, 0), (1, 1, 0), (2, 0, 0)], dxfattribs={"layer": "0"})

        msp = doc.modelspace()
        msp.add_blockref("NO_SUCH_BLOCK", (0, 0), dxfattribs={"layer": "A-SITE"})
        msp.add_blockref("EXTERNAL_SITE_XREF", (0, 0), dxfattribs={"layer": "A-SITE"})
        ins_mixed = msp.add_blockref("MIXED_BLK", (5, 0), dxfattribs={"layer": "A-SITE"})
        bad_ins = msp.add_blockref("MIXED_BLK", (0, 0), dxfattribs={"layer": "A-SITE"})
        bad_rows = msp.add_blockref("MIXED_BLK", (0, 0), dxfattribs={"layer": "A-SITE"})

        rep = self._inspect_doc(doc, "resilience.dxf")
        bad_ins.dxf.xscale = float("nan")
        # Bypass ezdxf DXFNamespace.__setattr__ fixer (is_greater_zero -> 1) to simulate corrupt row_count=0 tag
        bad_rows.dxf.__dict__["row_count"] = 0
        self.assertEqual(bad_rows.dxf.row_count, 0)
        res = extract_dxf_geometry_from_document_or_raise(doc, rep)

        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 1)
        self._assert_pt_almost(res.primitives[0].start_xyz, (5.0, 0.0, 0.0))
        self._assert_pt_almost(res.primitives[0].end_xyz, (7.0, 0.0, 0.0))
        self.assertEqual(res.statistics.skipped_xref_blocks, ("EXTERNAL_SITE_XREF",))

        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_MISSING_BLOCK_DEF", warn_codes)
        self.assertIn("DXF_EXTRACTION_XREF_SKIPPED", warn_codes)
        self.assertIn("DXF_EXTRACTION_MALFORMED_ENTITY", warn_codes)
        self.assertIn("DXF_EXTRACTION_UNSUPPORTED_ENTITIES", warn_codes)
        self.assertIn("DXF_EXTRACTION_DEFERRED_ENTITIES", warn_codes)

        # Verify nested unsupported & deferred entities carry block_path & insert_handle_path
        nested_3dface = [u for u in res.unsupported_entities if u.entity_type == "3DFACE"]
        self.assertEqual(len(nested_3dface), 1)
        self.assertEqual(nested_3dface[0].block_path, ("MIXED_BLK",))
        self.assertEqual(nested_3dface[0].insert_handle_path, (ins_mixed.dxf.handle,))
        self.assertEqual(nested_3dface[0].resolved_layer, "A-SITE")

    # ------------------------------------------------------------------
    # Group F: Single-parse end-to-end & P2.1 API compatibility
    # ------------------------------------------------------------------

    def test_single_parse_entry_points_match_document_extraction_and_parse_once(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("A-WALL")
        blk = doc.blocks.new("MOD")
        blk.add_line((0, 0), (1, 0), dxfattribs={"layer": "0"})
        doc.modelspace().add_blockref(
            "MOD",
            (2, 3),
            dxfattribs={"layer": "A-WALL", "row_count": 2, "column_count": 2, "row_spacing": 2.0, "column_spacing": 2.0},
        )
        raw_bytes = _doc_to_bytes(doc)

        # Wrap real ezdxf.read to count parses with zero mocking of parsing/math
        parse_count = 0
        real_read = self.ezdxf.read

        def _counting_read(stream):
            nonlocal parse_count
            parse_count += 1
            return real_read(stream)

        spy_ezdxf = types.SimpleNamespace(
            __version__=self.ezdxf.__version__,
            DXFError=self.ezdxf.DXFError,
            DXFStructureError=self.ezdxf.DXFStructureError,
            DXFVersionError=self.ezdxf.DXFVersionError,
            DXFValueError=self.ezdxf.DXFValueError,
            math=self.ezdxf.math,
            read=_counting_read,
        )

        src_input = DxfInput(content=raw_bytes, original_filename="single_parse.dxf")
        res_single = extract_dxf_geometry_or_raise(
            src_input,
            ezdxf_module=spy_ezdxf,
        )
        self.assertEqual(parse_count, 1)
        self.assertEqual(len(res_single.primitives), 4)

        # Two-step inspect_dxf + extract_dxf_geometry_from_document must produce identical output
        insp = inspect_dxf_or_raise(src_input, ezdxf_module=self.ezdxf)
        self.assertIsInstance(insp, DxfInspectionReport)
        res_two_step = extract_dxf_geometry_from_document_or_raise(doc, insp, ezdxf_module=self.ezdxf)
        self.assertEqual(res_single.canonical_json(), res_two_step.canonical_json())

    # ------------------------------------------------------------------
    # Group G: Determinism, Arabic metadata, zero collisions, immutability
    # ------------------------------------------------------------------

    def test_determinism_unicode_names_and_zero_immutability_side_effects(self) -> None:
        doc = self._new_metric_doc()
        doc.layers.add("أبواب")
        blk = doc.blocks.new("باب_غرفة")
        blk.add_line((0.0, 0.0, 0.0), (0.9, 0.0, 0.0), dxfattribs={"layer": "0"})
        ins = doc.modelspace().add_blockref(
            "باب_غرفة",
            (1.0, 2.0, 0.0),
            dxfattribs={"layer": "أبواب", "row_count": 1, "column_count": 2, "column_spacing": 3.0},
        )
        ins.add_attrib("LABEL", "مدخل", (0.0, 0.0))

        before_insert = tuple(ins.dxf.insert)
        before_block_line = tuple(list(blk)[0].dxf.end)

        raw = _doc_to_bytes(doc)
        res1 = extract_dxf_geometry_or_raise(raw)
        res2 = extract_dxf_geometry_or_raise(raw)

        self.assertEqual(res1.canonical_json(), res2.canonical_json())
        self.assertEqual(len(res1.primitives), 2)
        self.assertEqual(res1.primitives[0].provenance.root_block_name, "باب_غرفة")
        self.assertEqual(res1.primitives[0].provenance.resolved_layer, "أبواب")
        self.assertEqual(res1.primitives[0].provenance.attribs["LABEL"], "مدخل")
        self.assertNotEqual(res1.primitives[0].provenance.primitive_id, res1.primitives[1].provenance.primitive_id)

        # Input doc unmutated
        self.assertEqual(tuple(ins.dxf.insert), before_insert)
        self.assertEqual(tuple(list(blk)[0].dxf.end), before_block_line)


if __name__ == "__main__":
    unittest.main()
