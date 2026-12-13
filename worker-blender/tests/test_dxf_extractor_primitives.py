from __future__ import annotations

import importlib.util
import io
import math
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf.extraction_types import (  # noqa: E402
    DxfGeometryExtractionConfig,
    ExtractedArcPrimitive,
    ExtractedCirclePrimitive,
    ExtractedEllipsePrimitive,
    ExtractedLinePrimitive,
    ExtractedPointPrimitive,
)
from designoo_dxf.extractor import (  # noqa: E402
    DxfExtractionError,
    extract_dxf_geometry_from_document,
    extract_dxf_geometry_from_document_or_raise,
)
from designoo_dxf.inspector import inspect_dxf  # noqa: E402
from designoo_dxf.transforms import build_insert_matrix44  # noqa: E402
from designoo_dxf.diagnostics import DxfDiagnostic  # noqa: E402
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
            f"P2.2 primitive extractor tests require ezdxf=={EXPECTED_EZDXF_VERSION}, found {detected!r}"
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
        original_filename="test_plan.dxf",
        file_size_bytes=256,
        file_sha256="c" * 64,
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


class _DummyEntity:
    def __init__(self, dxftype_name: str, **dxf_attrs: object) -> None:
        self._dxftype = dxftype_name
        self.dxf = _DummyDxf(**dxf_attrs)

    def dxftype(self) -> str:
        return self._dxftype


class TestExtractorPoliciesAndLimitsStdlib(unittest.TestCase):
    """Stdlib boundary, fail-closed policy, and dependency-gate tests."""

    def test_rejected_inspection_fails_closed(self) -> None:
        bad_report = _make_inspection_report(
            status="rejected",
            primary_error_code="DXF_INVALID_FORMAT",
        )
        res = extract_dxf_geometry_from_document(_DummyDoc(), bad_report)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())
        with self.assertRaises(DxfExtractionError) as ctx:
            extract_dxf_geometry_from_document_or_raise(_DummyDoc(), bad_report)
        self.assertEqual(ctx.exception.result.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")

    def test_strict_unit_confirmation_gates(self) -> None:
        for label, status, insunits, raw_scale in (
            ("inches", "known_imperial", 1, 0.0254),
            ("feet", "known_imperial", 2, 0.3048),
            ("unitless", "unitless", 0, None),
            ("missing", "missing", None, None),
            ("unsupported", "unsupported", 14, None),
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
            res_req = extract_dxf_geometry_from_document(
                _DummyDoc(),
                rep,
                config=DxfGeometryExtractionConfig(require_confirmed_units=True),
            )
            self.assertFalse(res_req.ok)
            self.assertEqual(res_req.primary_error_code, "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED")
            self.assertEqual(res_req.primitives, ())

            res_metric = extract_dxf_geometry_from_document(
                _DummyDoc(),
                rep,
                config=DxfGeometryExtractionConfig(require_metric_scale=True),
            )
            self.assertFalse(res_metric.ok)
            self.assertEqual(res_metric.primary_error_code, "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED")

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
        res = extract_dxf_geometry_from_document(_DummyDoc(), rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())

    def test_invalid_doc_and_inspection_type_rejected(self) -> None:
        with self.assertRaises(TypeError):
            extract_dxf_geometry_from_document(_DummyDoc(), "not_a_report")  # type: ignore[arg-type]

        rep = _make_inspection_report()
        res = extract_dxf_geometry_from_document(object(), rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INTERNAL_ERROR")
        self.assertEqual(res.primitives, ())


@unittest.skipUnless(HAS_EZDXF, "Requires live ezdxf==1.4.5 (not installed in container)")
class TestExtractorPrimitivesWithEzdxf(unittest.TestCase):
    """Real ezdxf-generated DXF integration tests for Batch 2 direct primitive extraction."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    @staticmethod
    def _inspect_doc(doc: object, filename: str = "plan.dxf") -> DxfInspectionReport:
        buf = io.StringIO()
        doc.write(buf)  # type: ignore[attr-defined]
        raw = buf.getvalue().encode("utf-8")
        return inspect_dxf(DxfInput(raw, filename))

    def _assert_vec3_close(self, actual: tuple[float, float, float], expected: tuple[float, float, float]) -> None:
        for idx in range(3):
            self.assertAlmostEqual(actual[idx], expected[idx], delta=TOL)

    def test_line_2d_3d_zero_length_and_point_3d(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        doc.layers.add("A-LEVEL")
        msp = doc.modelspace()

        l2d = msp.add_line((0.0, 0.0, 0.0), (4.0, 3.0, 0.0), dxfattribs={"layer": "A-WALL"})
        l3d = msp.add_line((1.0, 2.0, 2.75), (4.0, 2.0, 5.75), dxfattribs={"layer": "A-WALL"})
        l_zero = msp.add_line((1.0, 1.0, 0.0), (1.0, 1.0, 0.0), dxfattribs={"layer": "A-WALL"})
        pt3d = msp.add_point((7.5, -2.25, 3.125), dxfattribs={"layer": "A-LEVEL"})

        inspection = self._inspect_doc(doc, "lines_points.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 4)

        p0, p1, p2, p3 = res.primitives
        assert isinstance(p0, ExtractedLinePrimitive)
        assert isinstance(p1, ExtractedLinePrimitive)
        assert isinstance(p2, ExtractedLinePrimitive)
        assert isinstance(p3, ExtractedPointPrimitive)

        self._assert_vec3_close(p0.start_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(p0.end_xyz, (4.0, 3.0, 0.0))
        self.assertAlmostEqual(p0.length or 0.0, 5.0, delta=TOL)
        self.assertEqual(p0.provenance.entity_handle, l2d.dxf.handle)
        self.assertEqual(p0.provenance.source_layer, "A-WALL")
        self.assertEqual(p0.provenance.resolved_layer, "A-WALL")
        self.assertEqual(p0.provenance.block_path, ())
        self.assertEqual(p0.provenance.insert_handle_path, ())
        self.assertIsNone(p0.provenance.minsert_grid_index)

        # 3D Z coordinates must never be flattened
        self._assert_vec3_close(p1.start_xyz, (1.0, 2.0, 2.75))
        self._assert_vec3_close(p1.end_xyz, (4.0, 2.0, 5.75))
        self.assertEqual(p1.provenance.entity_handle, l3d.dxf.handle)

        # Zero-length finite line flagged as degenerate geometry
        self.assertEqual(p2.length, 0.0)
        self.assertEqual(p2.provenance.entity_handle, l_zero.dxf.handle)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", p2.provenance.diagnostic_codes)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", [w.code for w in res.warnings])

        # POINT in 3D preserves Z
        self._assert_vec3_close(p3.position_xyz, (7.5, -2.25, 3.125))
        self.assertEqual(p3.provenance.entity_handle, pt3d.dxf.handle)

        # Aggregated DXF_EXTRACTION_NONZERO_Z_DETECTED info emitted with min_z/max_z
        nz_infos = [i for i in res.infos if i.code == "DXF_EXTRACTION_NONZERO_Z_DETECTED"]
        self.assertEqual(len(nz_infos), 1)
        self.assertEqual(nz_infos[0].details["count"], 2)
        self.assertAlmostEqual(nz_infos[0].details["min_z"], 2.75, delta=TOL)
        self.assertAlmostEqual(nz_infos[0].details["max_z"], 5.75, delta=TOL)

    def test_arc_standard_and_extruded_orientations(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-DOOR")
        msp = doc.modelspace()

        # Standard +Z arc with negative/wrap angle normalization (-90 -> 90 == 270 -> 90)
        a_std = msp.add_arc(
            center=(1.0, 2.0, 0.5),
            radius=0.9,
            start_angle=-90.0,
            end_angle=90.0,
            dxfattribs={"layer": "A-DOOR"},
        )
        # Inverted extrusion (0, 0, -1): OCS x-axis is (-1, 0, 0)
        a_neg = msp.add_arc(
            center=(2.0, 0.0, 0.0),
            radius=1.5,
            start_angle=0.0,
            end_angle=90.0,
            dxfattribs={"layer": "A-DOOR", "extrusion": (0.0, 0.0, -1.0)},
        )
        # Tilted extrusion (1, 1, 1)
        ext_tilt = (1.0, 1.0, 1.0)
        a_tilt = msp.add_arc(
            center=(1.0, 0.5, 0.25),
            radius=2.0,
            start_angle=0.0,
            end_angle=120.0,
            dxfattribs={"layer": "A-DOOR", "extrusion": ext_tilt},
        )

        inspection = self._inspect_doc(doc, "arcs.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.primitives), 3)

        p_std, p_neg, p_tilt = res.primitives
        assert isinstance(p_std, ExtractedArcPrimitive)
        assert isinstance(p_neg, ExtractedArcPrimitive)
        assert isinstance(p_tilt, ExtractedArcPrimitive)

        self._assert_vec3_close(p_std.center_xyz, (1.0, 2.0, 0.5))
        self.assertAlmostEqual(p_std.radius, 0.9, delta=TOL)
        self.assertAlmostEqual(p_std.start_angle_deg, 270.0, delta=TOL)
        self.assertAlmostEqual(p_std.end_angle_deg, 90.0, delta=TOL)
        self._assert_vec3_close(p_std.start_xyz, (1.0, 1.1, 0.5))
        self._assert_vec3_close(p_std.end_xyz, (1.0, 2.9, 0.5))
        self.assertTrue(p_std.is_ccw)

        # Verify inverted extrusion arc endpoints match ezdxf's own OCS start_point/end_point
        self._assert_vec3_close(p_neg.start_xyz, tuple(float(c) for c in a_neg.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(p_neg.end_xyz, tuple(float(c) for c in a_neg.end_point))  # type: ignore[arg-type]
        self.assertEqual(p_neg.provenance.extrusion_xyz, (0.0, 0.0, -1.0))
        # Canonical plane normal is +Z, so OCS CCW around -Z traverses CW around canonical +Z normal!
        self.assertEqual(p_neg.normal_xyz, (0.0, 0.0, 1.0))
        self.assertFalse(p_neg.is_ccw)

        # Verify tilted extrusion arc endpoints match ezdxf start_point/end_point & center
        self._assert_vec3_close(p_tilt.start_xyz, tuple(float(c) for c in a_tilt.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(p_tilt.end_xyz, tuple(float(c) for c in a_tilt.end_point))  # type: ignore[arg-type]
        ocs_tilt = self.ezdxf.math.OCS(ext_tilt)
        self._assert_vec3_close(p_tilt.center_xyz, tuple(float(c) for c in ocs_tilt.to_wcs((1.0, 0.5, 0.25))))  # type: ignore[arg-type]
        self.assertEqual(p_tilt.provenance.entity_handle, a_tilt.dxf.handle)
        self.assertEqual(p_std.provenance.entity_handle, a_std.dxf.handle)

    def test_circle_and_ellipse_full_partial_and_extruded(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-COLS")
        msp = doc.modelspace()

        c_std = msp.add_circle((3.0, 4.0, 1.5), radius=0.4, dxfattribs={"layer": "A-COLS"})
        ext_c = (0.0, 1.0, 1.0)
        c_tilt = msp.add_circle((1.0, 2.0, 0.5), radius=0.75, dxfattribs={"layer": "A-COLS", "extrusion": ext_c})

        e_full = msp.add_ellipse(
            center=(0.0, 0.0, 0.0),
            major_axis=(2.5, 0.0, 0.0),
            ratio=0.5,
            dxfattribs={"layer": "A-COLS"},
        )
        e_partial = msp.add_ellipse(
            center=(1.0, 2.0, 0.5),
            major_axis=(0.0, 3.0, 0.0),
            ratio=0.4,
            start_param=1.5 * math.pi,
            end_param=0.5 * math.pi,
            dxfattribs={"layer": "A-COLS"},
        )

        inspection = self._inspect_doc(doc, "circles_ellipses.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 4)

        pc_std, pc_tilt, pe_full, pe_partial = res.primitives
        assert isinstance(pc_std, ExtractedCirclePrimitive)
        assert isinstance(pc_tilt, ExtractedCirclePrimitive)
        assert isinstance(pe_full, ExtractedEllipsePrimitive)
        assert isinstance(pe_partial, ExtractedEllipsePrimitive)

        self._assert_vec3_close(pc_std.center_xyz, (3.0, 4.0, 1.5))
        self.assertAlmostEqual(pc_std.radius, 0.4, delta=TOL)
        self.assertEqual(pc_std.normal_xyz, (0.0, 0.0, 1.0))
        self.assertEqual(pc_std.provenance.entity_handle, c_std.dxf.handle)

        ocs_c = self.ezdxf.math.OCS(ext_c)
        self._assert_vec3_close(pc_tilt.center_xyz, tuple(float(c) for c in ocs_c.to_wcs((1.0, 2.0, 0.5))))  # type: ignore[arg-type]
        self.assertAlmostEqual(pc_tilt.radius, 0.75, delta=TOL)
        self.assertEqual(pc_tilt.provenance.entity_handle, c_tilt.dxf.handle)

        self.assertTrue(pe_full.is_full_ellipse)
        self.assertAlmostEqual(pe_full.ratio, 0.5, delta=TOL)
        self._assert_vec3_close(pe_full.major_axis_xyz, (2.5, 0.0, 0.0))
        self._assert_vec3_close(pe_full.minor_axis_xyz, (0.0, 1.25, 0.0))
        self.assertEqual(pe_full.provenance.entity_handle, e_full.dxf.handle)

        self.assertFalse(pe_partial.is_full_ellipse)
        self._assert_vec3_close(pe_partial.start_xyz or (0, 0, 0), tuple(float(c) for c in e_partial.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(pe_partial.end_xyz or (0, 0, 0), tuple(float(c) for c in e_partial.end_point))  # type: ignore[arg-type]
        self.assertEqual(pe_partial.provenance.entity_handle, e_partial.dxf.handle)

    def test_unit_policy_metric_imperial_unitless_and_override(self) -> None:
        # 1. Metric mm auto-scales to meters
        doc_mm = self.ezdxf.new("R2018")
        doc_mm.header["$INSUNITS"] = 4
        doc_mm.header["$MEASUREMENT"] = 1
        doc_mm.layers.add("A-WALL")
        doc_mm.modelspace().add_line((0.0, 0.0, 0.0), (3500.0, 0.0, 2800.0), dxfattribs={"layer": "A-WALL"})
        res_mm = extract_dxf_geometry_from_document(doc_mm, self._inspect_doc(doc_mm, "mm.dxf"))
        self.assertEqual(res_mm.status, "ok")
        self.assertTrue(res_mm.units.units_confirmed)
        self.assertTrue(res_mm.units.scale_applied)
        self.assertEqual(res_mm.units.coordinate_unit, "meters")
        line_mm = res_mm.primitives[0]
        assert isinstance(line_mm, ExtractedLinePrimitive)
        self._assert_vec3_close(line_mm.end_xyz, (3.5, 0.0, 2.8))
        self.assertEqual(line_mm.provenance.source_units, "mm")

        # 2. Metric cm auto-scales to meters
        doc_cm = self.ezdxf.new("R2018")
        doc_cm.header["$INSUNITS"] = 5
        doc_cm.header["$MEASUREMENT"] = 1
        doc_cm.layers.add("A-WALL")
        doc_cm.modelspace().add_circle((250.0, 100.0, 0.0), radius=50.0, dxfattribs={"layer": "A-WALL"})
        res_cm = extract_dxf_geometry_from_document(doc_cm, self._inspect_doc(doc_cm, "cm.dxf"))
        circ_cm = res_cm.primitives[0]
        assert isinstance(circ_cm, ExtractedCirclePrimitive)
        self._assert_vec3_close(circ_cm.center_xyz, (2.5, 1.0, 0.0))
        self.assertAlmostEqual(circ_cm.radius, 0.5, delta=TOL)

        # 3. Imperial inches & unitless remain in drawing_units unless confirmed override is supplied
        for insunits_val, fname in ((1, "inches.dxf"), (0, "unitless.dxf")):
            doc_unconf = self.ezdxf.new("R2018")
            doc_unconf.header["$INSUNITS"] = insunits_val
            doc_unconf.layers.add("A-WALL")
            doc_unconf.modelspace().add_line((0.0, 0.0, 0.0), (120.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
            rep_unconf = self._inspect_doc(doc_unconf, fname)

            res_unscaled = extract_dxf_geometry_from_document(doc_unconf, rep_unconf)
            self.assertEqual(res_unscaled.status, "ok_with_warnings")
            self.assertFalse(res_unscaled.units.units_confirmed)
            self.assertFalse(res_unscaled.units.scale_applied)
            self.assertEqual(res_unscaled.units.coordinate_unit, "drawing_units")
            self.assertIn("DXF_EXTRACTION_UNCONFIRMED_UNITS", [w.code for w in res_unscaled.warnings])
            p_raw = res_unscaled.primitives[0]
            assert isinstance(p_raw, ExtractedLinePrimitive)
            self._assert_vec3_close(p_raw.end_xyz, (120.0, 0.0, 0.0))

            res_override = extract_dxf_geometry_from_document(
                doc_unconf,
                rep_unconf,
                config=DxfGeometryExtractionConfig(
                    confirmed_unit_override="inches",
                    unit_override_source="studio_confirmation",
                ),
            )
            self.assertEqual(res_override.status, "ok")
            self.assertTrue(res_override.units.units_confirmed)
            self.assertTrue(res_override.units.scale_applied)
            self.assertEqual(res_override.units.coordinate_unit, "meters")
            self.assertEqual(res_override.units.unit_override_source, "studio_confirmation")
            self.assertIn("DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED", [i.code for i in res_override.infos])
            p_meters = res_override.primitives[0]
            assert isinstance(p_meters, ExtractedLinePrimitive)
            self._assert_vec3_close(p_meters.end_xyz, (120.0 * 0.0254, 0.0, 0.0))

    def test_non_uniform_scaling_promotes_arc_and_circle_to_ellipse(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-ARCH")
        msp = doc.modelspace()
        msp.add_arc((0.0, 0.0, 0.0), radius=2.0, start_angle=0.0, end_angle=90.0, dxfattribs={"layer": "A-ARCH"})
        msp.add_circle((1.0, 1.0, 0.0), radius=1.0, dxfattribs={"layer": "A-ARCH"})

        inspection = self._inspect_doc(doc, "nonuniform.dxf")
        m_nonuniform = build_insert_matrix44(xscale=3.0, yscale=1.0, zscale=1.0, rotation_deg=90.0)
        res = extract_dxf_geometry_from_document(doc, inspection, transform_matrix=m_nonuniform)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 2)
        self.assertEqual(res.statistics.counts_by_primitive_kind, {"ellipse": 2})
        self.assertEqual(res.statistics.counts_by_source_entity_type, {"ARC": 1, "CIRCLE": 1})

        warn_codes = [w.code for w in res.warnings]
        self.assertEqual(warn_codes.count("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED"), 2)

        arc_ell, circ_ell = res.primitives
        assert isinstance(arc_ell, ExtractedEllipsePrimitive)
        assert isinstance(circ_ell, ExtractedEllipsePrimitive)
        self.assertFalse(arc_ell.is_full_ellipse)
        self._assert_vec3_close(arc_ell.start_xyz or (0, 0, 0), (0.0, 6.0, 0.0))
        self._assert_vec3_close(arc_ell.end_xyz or (0, 0, 0), (-2.0, 0.0, 0.0))
        self.assertIn("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED", arc_ell.provenance.diagnostic_codes)

        self.assertTrue(circ_ell.is_full_ellipse)
        self._assert_vec3_close(circ_ell.center_xyz, (-1.0, 3.0, 0.0))
        self.assertAlmostEqual(circ_ell.ratio, 1.0 / 3.0, delta=TOL)

    def test_invalid_non_finite_and_degenerate_entities_handled_safely(self) -> None:
        rep = _make_inspection_report()
        bad_entities = [
            _DummyEntity("LINE", handle="10", layer="A-WALL", start=(float("nan"), 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("POINT", handle="11", layer="A-WALL", location=(1.0, float("inf"), 0.0)),
            _DummyEntity("ARC", handle="12", layer="A-WALL", center=(0.0, 0.0, 0.0), radius=0.0, start_angle=0.0, end_angle=90.0),
            _DummyEntity("CIRCLE", handle="13", layer="A-WALL", center=(0.0, 0.0, 0.0), radius=-2.0),
            _DummyEntity("ELLIPSE", handle="14", layer="A-WALL", center=(0.0, 0.0, 0.0), major_axis=(0.0, 0.0, 0.0), ratio=0.5),
            _DummyEntity("ELLIPSE", handle="15", layer="A-WALL", center=(0.0, 0.0, 0.0), major_axis=(1.0, 0.0, 0.0), ratio=1.5),
            _DummyEntity("LINE", handle="16", layer="A-WALL", start=(0.0, 0.0, 0.0), end=(2.0, 0.0, 0.0)),
        ]
        res = extract_dxf_geometry_from_document(_DummyDoc(bad_entities), rep)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 1)
        self.assertEqual(res.primitives[0].provenance.entity_handle, "16")
        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_MALFORMED_ENTITY", warn_codes)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", warn_codes)

    def test_determinism_ordering_empty_modelspace_and_immutability(self) -> None:
        # Empty modelspace
        empty_doc = self.ezdxf.new("R2018")
        empty_doc.header["$INSUNITS"] = 6
        empty_doc.header["$MEASUREMENT"] = 1
        res_empty = extract_dxf_geometry_from_document(empty_doc, self._inspect_doc(empty_doc, "empty.dxf"))
        self.assertTrue(res_empty.ok)
        self.assertEqual(res_empty.status, "ok_with_warnings")
        self.assertEqual(res_empty.primitives, ())
        self.assertIn("DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED", [w.code for w in res_empty.warnings])

        # Ordering, repeat determinism, and input immutability
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 4
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        msp = doc.modelspace()
        e_pt = msp.add_point((100.0, 200.0, 300.0), dxfattribs={"layer": "A-WALL"})
        e_line = msp.add_line((0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
        e_arc = msp.add_arc((500.0, 500.0, 0.0), radius=250.0, start_angle=0.0, end_angle=180.0, dxfattribs={"layer": "A-WALL"})

        before_pt = tuple(e_pt.dxf.location)
        before_line_end = tuple(e_line.dxf.end)
        before_arc_r = float(e_arc.dxf.radius)

        rep = self._inspect_doc(doc, "det.dxf")
        res1 = extract_dxf_geometry_from_document(doc, rep)
        res2 = extract_dxf_geometry_from_document(doc, rep)
        self.assertEqual(res1.canonical_json(), res2.canonical_json())
        self.assertEqual([p.kind for p in res1.primitives], ["point", "line", "arc"])

        # Original entities must not be scaled or mutated
        self.assertEqual(tuple(e_pt.dxf.location), before_pt)
        self.assertEqual(tuple(e_line.dxf.end), before_line_end)
        self.assertEqual(float(e_arc.dxf.radius), before_arc_r)

    def test_unsupported_deferred_aggregation_and_resource_limits(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        blk = doc.blocks.new("DOOR_BLK")
        blk.add_line((0, 0), (0.9, 0))
        msp = doc.modelspace()

        msp.add_line((0.0, 0.0, 0.0), (5.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
        msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], dxfattribs={"layer": "A-WALL"})
        msp.add_blockref("DOOR_BLK", (1.0, 0.0), dxfattribs={"layer": "A-WALL"})
        msp.add_spline([(0, 0, 0), (1, 1, 0), (2, 0, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_solid([(0, 2, 0), (1, 2, 0), (0, 3, 0), (1, 3, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_text("LIVING", dxfattribs={"layer": "A-WALL"})
        for i in range(6):
            msp.add_3dface([(i, 0, 0), (i + 1, 0, 0), (i + 1, 1, 0), (i, 1, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_image(
            image_def=doc.add_image_def(filename="ref.png", size_in_pixel=(100, 100)),
            insert=(0, 0),
            size_in_units=(1, 1),
            dxfattribs={"layer": "A-WALL"},
        )

        rep = self._inspect_doc(doc, "mixed_entities.dxf")
        cfg = DxfGeometryExtractionConfig(
            max_sample_handles_per_diagnostic=3,
            max_unsupported_entity_records=5,
        )
        res = extract_dxf_geometry_from_document(doc, rep, config=cfg)
        self.assertEqual(res.status, "ok_with_warnings")
        # Direct LINE + LWPOLYLINE (Batch 3) + expanded DOOR_BLK LINE (Batch 4) all extract.
        self.assertEqual(len(res.primitives), 3)
        self.assertEqual([p.kind for p in res.primitives], ["line", "polyline", "line"])
        self.assertEqual(res.primitives[2].provenance.root_block_name, "DOOR_BLK")
        self.assertEqual(res.statistics.skipped_annotation_counts, {"TEXT": 1})
        self.assertEqual(res.statistics.suspicious_entity_counts, {"IMAGE": 1})
        self.assertEqual(
            res.statistics.unextracted_geometry_counts,
            {"3DFACE": 6, "SOLID": 1, "SPLINE": 1},
        )
        self.assertLessEqual(len(res.unsupported_entities), 5)

        face_warn = [
            w for w in res.warnings
            if w.code == "DXF_EXTRACTION_UNSUPPORTED_ENTITIES" and w.details.get("entity_type") == "3DFACE"
        ]
        self.assertEqual(len(face_warn), 1)
        self.assertEqual(face_warn[0].details["count"], 6)
        self.assertEqual(len(face_warn[0].details["sample_handles"]), 3)
        self.assertTrue(face_warn[0].details["truncated"])

        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_DEFERRED_ENTITIES", warn_codes)
        self.assertIn("DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED", warn_codes)
        self.assertIn("DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED", [i.code for i in res.infos])

        # Entity cap failure fails closed with primitives=()
        res_cap = extract_dxf_geometry_from_document(
            doc,
            rep,
            config=DxfGeometryExtractionConfig(max_expanded_entities=3),
        )
        self.assertFalse(res_cap.ok)
        self.assertEqual(res_cap.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_cap.primitives, ())

        # Timeout cap fails closed deterministically with primitives=()
        with patch("designoo_dxf.extractor.time.monotonic", side_effect=[100.0, 200.0]):
            res_timeout = extract_dxf_geometry_from_document(
                doc,
                rep,
                config=DxfGeometryExtractionConfig(max_processing_seconds=5.0),
            )
        self.assertFalse(res_timeout.ok)
        self.assertEqual(res_timeout.primary_error_code, "DXF_EXTRACTION_TIMEOUT")
        self.assertEqual(res_timeout.primitives, ())


if __name__ == "__main__":
    unittest.main()
