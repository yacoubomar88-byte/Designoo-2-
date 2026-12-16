from __future__ import annotations

from dataclasses import FrozenInstanceError
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf.diagnostics import DxfDiagnostic  # noqa: E402
from designoo_dxf.extraction_types import (  # noqa: E402
    CONFIRMED_UNIT_SCALES_TO_METERS,
    DXF_EXTRACTION_ERROR_CODES,
    DXF_EXTRACTION_INFO_CODES,
    DXF_EXTRACTION_WARNING_CODES,
    DXF_GEOMETRY_SCHEMA_TAG,
    DxfExtractionStatistics,
    DxfExtractionUnits,
    DxfGeometryExtractionConfig,
    DxfGeometryExtractionResult,
    ExtractedArcPrimitive,
    ExtractedCirclePrimitive,
    ExtractedEllipsePrimitive,
    ExtractedLinePrimitive,
    ExtractedPointPrimitive,
    ExtractedPolylinePrimitive,
    PolylineArcSegment,
    PolylineEllipticalArcSegment,
    PolylineLineSegment,
    PrimitiveProvenance,
    TransformSummary,
    UnsupportedEntityRecord,
    build_aggregated_diagnostic,
    derive_primitive_id,
    has_nonzero_z,
    normalize_finite_float,
    normalize_point3,
    normalize_point3_tuple,
    normalize_positive_float,
    normalize_unit_vector3,
    resolve_extraction_units,
)
from designoo_dxf.types import (  # noqa: E402
    DxfInspectionReport,
    DxfUnitInfo,
    DxfVersionInfo,
)


def _sample_inspection_report(
    *,
    status: str = "ok",
    primary_error_code: str | None = None,
    unit_info: DxfUnitInfo | None = None,
) -> DxfInspectionReport:
    if unit_info is None:
        unit_info = DxfUnitInfo(
            insunits_raw=4,
            detected_unit_label="mm",
            unit_status="known_metric",
            scale_factor_to_meters=0.001,
            unit_confirmation_required=False,
            measurement_raw=1,
            measurement_label="metric",
        )
    return DxfInspectionReport(
        status=status,  # type: ignore[arg-type]
        primary_error_code=primary_error_code,
        original_filename="plan.dxf",
        file_size_bytes=512,
        file_sha256="a" * 64,
        dxf_format="ascii",
        version=DxfVersionInfo(acadver="AC1032", label="AutoCAD 2018+", is_supported=True, is_legacy=False),
        units=unit_info,
    )


def _sample_provenance(
    *,
    primitive_id: str = "prim_0123456789abcdef",
    entity_handle: str | None = "1A",
    entity_type: str = "LINE",
    attribs: dict[str, str] | None = None,
) -> PrimitiveProvenance:
    return PrimitiveProvenance(
        primitive_id=primitive_id,
        entity_handle=entity_handle,
        entity_type=entity_type,
        source_layer="0",
        resolved_layer="A-WALL",
        root_block_name="DOOR_90",
        block_path=("DOOR_90", "LEAF"),
        insert_handle_path=("B1", "B2"),
        minsert_grid_index=(1, 2),
        transform_summary=TransformSummary(
            is_identity=False,
            has_non_uniform_scale=False,
            is_mirrored=False,
        ),
        attribs=attribs if attribs is not None else {"MARK": "D01", "FIRE_RATING": "60m"},
        source_units="mm",
        extrusion_xyz=(0.0, 0.0, 2.0),  # tests normalization to (0.0, 0.0, 1.0)
        diagnostic_codes=("DXF_EXTRACTION_MINSERT_EXPANDED",),
    )


class TestExtractionValidatorsAndUtilities(unittest.TestCase):
    def test_numeric_and_vector_validators(self) -> None:
        self.assertEqual(normalize_finite_float(-0.0), 0.0)
        self.assertFalse(math.copysign(1.0, normalize_finite_float(-0.0)) < 0.0)
        self.assertEqual(normalize_finite_float(5), 5.0)
        self.assertEqual(normalize_positive_float(0.25), 0.25)

        for bad in (float("nan"), float("inf"), float("-inf"), True, False, "1.0", None):
            with self.assertRaises(ValueError):
                normalize_finite_float(bad)
        for non_pos in (0.0, -0.0, -1.5, float("nan"), True):
            with self.assertRaises(ValueError):
                normalize_positive_float(non_pos)

        pt = normalize_point3([-0.0, 2, 3.5])
        self.assertEqual(pt, (0.0, 2.0, 3.5))
        self.assertEqual(normalize_point3_tuple([[1, 2, 3], (4, 5, -0.0)]), ((1.0, 2.0, 3.0), (4.0, 5.0, 0.0)))

        for bad_pt in ((1.0, 2.0), (1.0, 2.0, 3.0, 4.0), "123", {"x": 1, "y": 2, "z": 3}, 42):
            with self.assertRaises(ValueError):
                normalize_point3(bad_pt)

        unit = normalize_unit_vector3((0.0, 3.0, 4.0))
        self.assertAlmostEqual(unit[1], 0.6, places=12)
        self.assertAlmostEqual(unit[2], 0.8, places=12)
        with self.assertRaises(ValueError):
            normalize_unit_vector3((0.0, 0.0, 0.0))

    def test_nonzero_z_detection_never_flattens(self) -> None:
        self.assertFalse(has_nonzero_z((1.0, 2.0, 0.0)))
        self.assertFalse(has_nonzero_z((1.0, 2.0, 1e-9), tolerance=1e-6))
        self.assertTrue(has_nonzero_z((1.0, 2.0, 0.002), tolerance=1e-6))
        self.assertTrue(has_nonzero_z((1.0, 2.0, -0.5), tolerance=1e-6))
        with self.assertRaises(ValueError):
            has_nonzero_z((0.0, 0.0, 0.0), tolerance=-1e-3)

    def test_derive_primitive_id_deterministic_and_unique(self) -> None:
        id1 = derive_primitive_id(
            file_sha256="b" * 64,
            insert_handle_path=("10", "20"),
            minsert_grid_index=(1, 2),
            entity_handle="30",
            entity_type="LINE",
            source_order_index=0,
        )
        id2 = derive_primitive_id(
            file_sha256="b" * 64,
            insert_handle_path=("10", "20"),
            minsert_grid_index=(1, 2),
            entity_handle="30",
            entity_type="LINE",
            source_order_index=0,
        )
        id3 = derive_primitive_id(
            file_sha256="b" * 64,
            insert_handle_path=("10", "20"),
            minsert_grid_index=(1, 3),
            entity_handle="30",
            entity_type="LINE",
            source_order_index=0,
        )
        self.assertTrue(id1.startswith("prim_"))
        self.assertEqual(len(id1), len("prim_") + 16)
        self.assertEqual(id1, id2)
        self.assertNotEqual(id1, id3)

        with self.assertRaises(ValueError):
            derive_primitive_id(
                file_sha256=None,
                insert_handle_path=(),
                minsert_grid_index=None,
                entity_handle="30",
                entity_type="LINE",
                source_order_index=-1,
            )

    def test_build_aggregated_diagnostic_bounded_sorted_and_deduped(self) -> None:
        diag = build_aggregated_diagnostic(
            code="DXF_EXTRACTION_DEFERRED_ENTITIES",
            severity="warning",
            message="Deferred entities skipped",
            entity_type_or_category="SPLINE",
            count=25,
            sample_handles=["C1", "A1", "B1", "A1", "", "D1", "E1"],
            max_sample_handles=3,
            extra_details={"reason": "deferred_curve"},
        )
        self.assertEqual(diag.code, "DXF_EXTRACTION_DEFERRED_ENTITIES")
        self.assertEqual(diag.severity, "warning")
        self.assertEqual(diag.details["entity_type"], "SPLINE")
        self.assertEqual(diag.details["count"], 25)
        self.assertEqual(diag.details["sample_handles"], ["A1", "B1", "C1"])
        self.assertTrue(diag.details["truncated"])
        self.assertEqual(diag.details["reason"], "deferred_curve")

        diag_exact = build_aggregated_diagnostic(
            code="DXF_EXTRACTION_UNSUPPORTED_ENTITIES",
            severity="warning",
            message="Unsupported entities skipped",
            entity_type_or_category="unsupported_geometry",
            count=2,
            sample_handles=["20", "10", "10"],
            max_sample_handles=5,
            category_key="category",
        )
        self.assertEqual(diag_exact.details["category"], "unsupported_geometry")
        self.assertEqual(diag_exact.details["sample_handles"], ["10", "20"])
        self.assertFalse(diag_exact.details["truncated"])


class TestUnitPolicyAndConfig(unittest.TestCase):
    def test_config_validation(self) -> None:
        cfg = DxfGeometryExtractionConfig(
            confirmed_unit_override="feet",
            unit_override_source="operator_prompt",
        )
        self.assertEqual(cfg.confirmed_unit_override, "feet")
        self.assertEqual(cfg.tessellation_mode, "analytic_only")
        self.assertFalse(cfg.include_paperspace)
        DxfGeometryExtractionConfig(tessellation_mode="analytic_only", include_paperspace=False)
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(confirmed_unit_override="mm", unit_override_source="   ")
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(confirmed_unit_override="yards")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(min_segments_per_circle=64, max_segments_per_curve=32)
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(max_block_depth=0)
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(max_chord_error_m=0.0)
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(tessellation_mode="analytic_with_tessellation")
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(tessellation_mode="invalid")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(include_paperspace=True)
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(include_paperspace="false")  # type: ignore[arg-type]

    def test_resolve_extraction_units_policy(self) -> None:
        # Known metric auto-confirms & scales to meters
        for label, insunits, expected_scale in (
            ("mm", 4, 0.001),
            ("cm", 5, 0.01),
            ("m", 6, 1.0),
        ):
            info = DxfUnitInfo(
                insunits_raw=insunits,
                detected_unit_label=label,  # type: ignore[arg-type]
                unit_status="known_metric",
                scale_factor_to_meters=expected_scale,
                unit_confirmation_required=False,
                measurement_raw=1,
                measurement_label="metric",
            )
            units = resolve_extraction_units(info)
            self.assertTrue(units.units_confirmed)
            self.assertTrue(units.scale_applied)
            self.assertFalse(units.unit_confirmation_required)
            self.assertEqual(units.coordinate_unit, "meters")
            self.assertEqual(units.confirmed_unit_label, label)
            self.assertEqual(units.scale_factor_to_meters, expected_scale)

        # Unconfirmed imperial, unitless, missing, unsupported NEVER silently convert to meters
        non_auto_cases = (
            ("inches", "known_imperial", 1, 0.0254),
            ("feet", "known_imperial", 2, 0.3048),
            ("unitless", "unitless", 0, None),
            ("missing", "missing", None, None),
            ("unsupported", "unsupported", 14, None),
        )
        for label, status, insunits, raw_scale in non_auto_cases:
            info = DxfUnitInfo(
                insunits_raw=insunits,
                detected_unit_label=label,  # type: ignore[arg-type]
                unit_status=status,  # type: ignore[arg-type]
                scale_factor_to_meters=raw_scale,
                unit_confirmation_required=True,
                measurement_raw=0 if status == "known_imperial" else None,
                measurement_label="imperial" if status == "known_imperial" else "unknown",
            )
            units = resolve_extraction_units(info)
            self.assertFalse(units.units_confirmed)
            self.assertFalse(units.scale_applied)
            self.assertTrue(units.unit_confirmation_required)
            self.assertEqual(units.coordinate_unit, "drawing_units")
            self.assertIsNone(units.confirmed_unit_label)

            # Confirmed override converts explicitly and records source
            confirmed = resolve_extraction_units(
                info,
                confirmed_unit_override="inches",
                unit_override_source="studio_confirmation",
            )
            self.assertTrue(confirmed.units_confirmed)
            self.assertTrue(confirmed.scale_applied)
            self.assertFalse(confirmed.unit_confirmation_required)
            self.assertEqual(confirmed.coordinate_unit, "meters")
            self.assertEqual(confirmed.confirmed_unit_override, "inches")
            self.assertEqual(confirmed.unit_override_source, "studio_confirmation")
            self.assertEqual(confirmed.scale_factor_to_meters, CONFIRMED_UNIT_SCALES_TO_METERS["inches"])

        with self.assertRaises(ValueError):
            resolve_extraction_units(
                DxfUnitInfo(0, "unitless", "unitless", None, True, None, "unknown"),
                confirmed_unit_override="mm",
                unit_override_source="",
            )

        # Cross-field DxfExtractionUnits invariants
        with self.assertRaises(ValueError):
            DxfExtractionUnits(
                detected_unit_label="unitless",
                unit_status="unitless",
                confirmed_unit_label=None,
                confirmed_unit_override=None,
                unit_override_source=None,
                scale_factor_to_meters=None,
                scale_applied=True,
                coordinate_unit="drawing_units",
                unit_confirmation_required=True,
                units_confirmed=False,
            )


class TestPrimitivesImmutabilityAndSerialization(unittest.TestCase):
    def test_all_six_primitives_and_result_serialization(self) -> None:
        caller_attribs = {"TAG": "W-01"}
        prov = _sample_provenance(attribs=caller_attribs)
        caller_attribs["TAG"] = "MUTATED"
        self.assertEqual(prov.attribs["TAG"], "W-01")
        with self.assertRaises(TypeError):
            prov.attribs["NEW"] = "X"  # type: ignore[index]
        with self.assertRaises(FrozenInstanceError):
            prov.resolved_layer = "OTHER"  # type: ignore[misc]

        line = ExtractedLinePrimitive(
            start_xyz=(0.0, 0.0, 1.25),
            end_xyz=(3.0, 4.0, 1.25),
            provenance=_sample_provenance(primitive_id="prim_1111111111111111", entity_type="LINE"),
        )
        self.assertEqual(line.length, 5.0)
        self.assertEqual(line.start_xyz[2], 1.25)

        seg_line = PolylineLineSegment(start_xyz=(0.0, 0.0, 0.0), end_xyz=(2.0, 0.0, 0.0))
        seg_arc = PolylineArcSegment(
            start_xyz=(2.0, 0.0, 0.0),
            end_xyz=(2.0, 2.0, 0.0),
            center_xyz=(2.0, 1.0, 0.0),
            radius=1.0,
            normal_xyz=(0.0, 0.0, 1.0),
            sweep_angle_deg=180.0,
            is_ccw=True,
            bulge_source=1.0,
            approximated_points_xyz=((2.0, 0.0, 0.0), (3.0, 1.0, 0.0), (2.0, 2.0, 0.0)),
        )
        seg_ell = PolylineEllipticalArcSegment(
            start_xyz=(2.0, 2.0, 0.0),
            end_xyz=(0.0, 0.0, 0.0),
            center_xyz=(1.0, 1.0, 0.0),
            major_axis_xyz=(1.0, 0.0, 0.0),
            minor_axis_xyz=(0.0, 0.5, 0.0),
            ratio=0.5,
            start_param=0.0,
            end_param=math.pi,
            normal_xyz=(0.0, 0.0, 1.0),
            bulge_source=0.75,
        )
        poly = ExtractedPolylinePrimitive(
            is_3d=False,
            is_closed=True,
            segments=(seg_line, seg_arc, seg_ell),
            provenance=_sample_provenance(primitive_id="prim_2222222222222222", entity_type="LWPOLYLINE"),
            elevation=0.15,
            has_coincident_endpoints=False,
        )
        self.assertTrue(poly.has_bulges)

        arc = ExtractedArcPrimitive(
            center_xyz=(1.0, 2.0, 0.5),
            radius=1.5,
            start_angle_deg=0.0,
            end_angle_deg=90.0,
            start_xyz=(2.5, 2.0, 0.5),
            end_xyz=(1.0, 3.5, 0.5),
            normal_xyz=(0.0, 0.0, 1.0),
            ocs_x_axis_xyz=(1.0, 0.0, 0.0),
            is_ccw=True,
            provenance=_sample_provenance(primitive_id="prim_3333333333333333", entity_type="ARC"),
        )
        circle = ExtractedCirclePrimitive(
            center_xyz=(5.0, 5.0, 0.0),
            radius=0.75,
            normal_xyz=(0.0, 0.0, 1.0),
            provenance=_sample_provenance(primitive_id="prim_4444444444444444", entity_type="CIRCLE"),
        )
        ellipse = ExtractedEllipsePrimitive(
            center_xyz=(0.0, 0.0, 0.0),
            major_axis_xyz=(2.0, 0.0, 0.0),
            minor_axis_xyz=(0.0, 1.0, 0.0),
            ratio=0.5,
            start_param=0.0,
            end_param=math.tau,
            normal_xyz=(0.0, 0.0, 1.0),
            is_full_ellipse=True,
            provenance=_sample_provenance(primitive_id="prim_5555555555555555", entity_type="ELLIPSE"),
            start_xyz=(2.0, 0.0, 0.0),
            end_xyz=(2.0, 0.0, 0.0),
        )
        point = ExtractedPointPrimitive(
            position_xyz=(-0.0, 4.0, 2.75),
            provenance=_sample_provenance(primitive_id="prim_6666666666666666", entity_type="POINT"),
        )
        self.assertEqual(point.position_xyz, (0.0, 4.0, 2.75))

        unsupported = UnsupportedEntityRecord(
            entity_handle="99",
            entity_type="POLYLINE",
            category="deferred_geometry",
            resolved_layer="A-CURVE",
            diagnostic_code="DXF_EXTRACTION_DEFERRED_ENTITIES",
            polyline_mode="spline_fit_2d",
            relevant_flags=("POLYLINE_SPLINE_FIT_VERTICES_ADDED", "VERTEX_SPLINE_CONTROL_POINT"),
        )
        stats_counts = {"line": 1, "polyline": 1, "arc": 1, "circle": 1, "ellipse": 1, "point": 1}
        stats = DxfExtractionStatistics(
            source_modelspace_entities=7,
            total_expanded_entities=7,
            extracted_primitive_count=6,
            counts_by_primitive_kind=stats_counts,
            counts_by_source_entity_type={"LINE": 1, "LWPOLYLINE": 1, "ARC": 1, "CIRCLE": 1, "ELLIPSE": 1, "POINT": 1},
            max_block_depth_reached=2,
            unextracted_geometry_counts={"POLYLINE": 1},
            skipped_xref_blocks=("XREF_B", "XREF_A", "XREF_A"),
        )
        stats_counts["line"] = 999
        self.assertEqual(stats.counts_by_primitive_kind["line"], 1)
        self.assertEqual(stats.skipped_xref_blocks, ("XREF_A", "XREF_B"))
        with self.assertRaises(TypeError):
            stats.counts_by_primitive_kind["line"] = 5  # type: ignore[index]

        inspection = _sample_inspection_report()
        units = resolve_extraction_units(inspection.units)
        result = DxfGeometryExtractionResult(
            status="ok_with_warnings",
            primary_error_code=None,
            inspection=inspection,
            units=units,
            primitives=(line, poly, arc, circle, ellipse, point),
            statistics=stats,
            unsupported_entities=(unsupported,),
            diagnostics=(
                DxfDiagnostic(code="DXF_EXTRACTION_NONZERO_Z_DETECTED", severity="info", message="Non-zero Z", details={"count": 3}),
                DxfDiagnostic(code="DXF_EXTRACTION_DEFERRED_ENTITIES", severity="warning", message="Deferred", details={"count": 1}),
            ),
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.schema_tag, DXF_GEOMETRY_SCHEMA_TAG)
        self.assertEqual(result.coordinate_convention["coordinate_unit"], "meters")
        self.assertEqual(result.coordinate_convention["up_axis"], "Z")
        self.assertEqual(len(result.warnings), 1)
        self.assertEqual(len(result.infos), 1)
        # Warning must sort before info in diagnostics
        self.assertEqual([d.severity for d in result.diagnostics], ["warning", "info"])

        j1 = result.canonical_json()
        j2 = result.canonical_json()
        self.assertEqual(j1, j2)
        self.assertIn(DXF_GEOMETRY_SCHEMA_TAG, j1)
        self.assertIn("polyline_mode", j1)
        self.assertTrue(prov.is_visible)
        self.assertIs(prov.to_dict()["is_visible"], True)
        hidden_prov = PrimitiveProvenance(
            primitive_id="prim_7777777777777777",
            entity_handle="7A",
            entity_type="LINE",
            source_layer="A-WALL",
            resolved_layer="A-WALL",
            is_visible=False,
        )
        self.assertFalse(hidden_prov.is_visible)
        self.assertIs(hidden_prov.to_dict()["is_visible"], False)

    def test_invalid_primitive_and_result_invariants_rejected(self) -> None:
        prov = _sample_provenance()
        with self.assertRaises(ValueError):
            TransformSummary(is_identity=True, has_non_uniform_scale=False, is_mirrored=False, matrix44_row_major=(1.0,) * 15)
        with self.assertRaises(ValueError):
            PrimitiveProvenance(primitive_id="", entity_handle="1", entity_type="LINE", source_layer="0", resolved_layer="0")
        with self.assertRaises(ValueError):
            PrimitiveProvenance(
                primitive_id="prim_8888888888888888",
                entity_handle="1",
                entity_type="LINE",
                source_layer="0",
                resolved_layer="0",
                is_visible=0,  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            ExtractedPolylinePrimitive(is_3d=False, is_closed=False, segments=(), provenance=prov)
        with self.assertRaises(ValueError):
            # 3D polylines cannot contain bulge arc segments
            ExtractedPolylinePrimitive(
                is_3d=True,
                is_closed=False,
                segments=(
                    PolylineArcSegment(
                        start_xyz=(0.0, 0.0, 0.0),
                        end_xyz=(1.0, 0.0, 0.0),
                        center_xyz=(0.5, 0.0, 0.0),
                        radius=0.5,
                        normal_xyz=(0.0, 0.0, 1.0),
                        sweep_angle_deg=180.0,
                        is_ccw=True,
                        bulge_source=1.0,
                    ),
                ),
                provenance=prov,
            )
        with self.assertRaises(ValueError):
            ExtractedCirclePrimitive(center_xyz=(0.0, 0.0, 0.0), radius=-1.0, normal_xyz=(0.0, 0.0, 1.0), provenance=prov)
        with self.assertRaises(ValueError):
            ExtractedEllipsePrimitive(
                center_xyz=(0.0, 0.0, 0.0),
                major_axis_xyz=(1.0, 0.0, 0.0),
                minor_axis_xyz=(0.0, 2.0, 0.0),
                ratio=2.0,
                start_param=0.0,
                end_param=math.tau,
                normal_xyz=(0.0, 0.0, 1.0),
                is_full_ellipse=True,
                provenance=prov,
            )

        inspection = _sample_inspection_report(status="rejected", primary_error_code="DXF_EXTRACTION_INGESTION_FAILED")
        units = resolve_extraction_units(inspection.units)
        line = ExtractedLinePrimitive(start_xyz=(0.0, 0.0, 0.0), end_xyz=(1.0, 0.0, 0.0), provenance=prov)
        # Rejected results must fail closed with empty primitives and non-empty primary_error_code
        with self.assertRaises(ValueError):
            DxfGeometryExtractionResult(
                status="rejected",
                primary_error_code=None,
                inspection=inspection,
                units=units,
                primitives=(),
            )
        with self.assertRaises(ValueError):
            DxfGeometryExtractionResult(
                status="rejected",
                primary_error_code="DXF_EXTRACTION_INGESTION_FAILED",
                inspection=inspection,
                units=units,
                primitives=(line,),
            )

        rejected = DxfGeometryExtractionResult(
            status="rejected",
            primary_error_code="DXF_EXTRACTION_INGESTION_FAILED",
            inspection=inspection,
            units=units,
            primitives=(),
            diagnostics=(
                DxfDiagnostic(
                    code="DXF_EXTRACTION_INGESTION_FAILED",
                    severity="error",
                    message="Ingestion failed",
                ),
            ),
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(len(rejected.errors), 1)
        self.assertIn("DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED", DXF_EXTRACTION_ERROR_CODES)
        self.assertIn("DXF_EXTRACTION_DEFERRED_ENTITIES", DXF_EXTRACTION_WARNING_CODES)
        self.assertIn("DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED", DXF_EXTRACTION_INFO_CODES)


if __name__ == "__main__":
    unittest.main()
