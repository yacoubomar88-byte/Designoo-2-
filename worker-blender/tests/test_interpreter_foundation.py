from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_contracts.errors.codes import DXF_LAYER_CATEGORIES  # noqa: E402
from designoo_dxf.diagnostics import DxfDiagnostic  # noqa: E402
from designoo_dxf.extraction_types import (  # noqa: E402
    DxfExtractionStatistics,
    DxfExtractionUnits,
    DxfGeometryExtractionResult,
    ExtractedArcPrimitive,
    ExtractedLinePrimitive,
    PrimitiveProvenance,
)
from designoo_dxf.types import (  # noqa: E402
    DxfInspectionReport,
    DxfLayerInfo,
    DxfUnitInfo,
    DxfVersionInfo,
)
from designoo_interpreter import (  # noqa: E402
    ANNOTATION_HANDOFF_ASSESSMENTS,
    DEFAULT_ELIGIBLE_LAYER_CATEGORIES,
    INTERPRETER_SCHEMA_TAG,
    RECOMMENDED_ANNOTATION_HANDOFF_OPTION,
    DxfAnnotationRecord,
    ExtractionEligibilityReport,
    InterpretationIssue,
    InterpreterConfig,
    LayerClassificationResult,
    classify_layer,
    classify_layers,
    derive_annotation_id,
    evaluate_extraction_eligibility,
    filter_eligible_primitives,
    normalize_layer_tokens,
)


def _make_unit_info(
    *,
    unit_status: str = "known_metric",
    detected_unit_label: str = "mm",
    insunits_raw: int | None = 4,
    scale_factor_to_meters: float | None = 0.001,
    unit_confirmation_required: bool = False,
) -> DxfUnitInfo:
    return DxfUnitInfo(
        insunits_raw=insunits_raw,
        detected_unit_label=detected_unit_label,  # type: ignore[arg-type]
        unit_status=unit_status,  # type: ignore[arg-type]
        scale_factor_to_meters=scale_factor_to_meters,
        unit_confirmation_required=unit_confirmation_required,
        measurement_raw=1,
        measurement_label="metric",
    )


def _make_extraction_units(
    *,
    unit_status: str = "known_metric",
    detected_unit_label: str = "mm",
    confirmed_unit_label: str | None = "mm",
    confirmed_unit_override: str | None = None,
    unit_override_source: str | None = None,
    scale_factor_to_meters: float | None = 0.001,
    scale_applied: bool = True,
    coordinate_unit: str = "meters",
    unit_confirmation_required: bool = False,
    units_confirmed: bool = True,
) -> DxfExtractionUnits:
    return DxfExtractionUnits(
        detected_unit_label=detected_unit_label,  # type: ignore[arg-type]
        unit_status=unit_status,  # type: ignore[arg-type]
        confirmed_unit_label=confirmed_unit_label,  # type: ignore[arg-type]
        confirmed_unit_override=confirmed_unit_override,  # type: ignore[arg-type]
        unit_override_source=unit_override_source,
        scale_factor_to_meters=scale_factor_to_meters,
        scale_applied=scale_applied,
        coordinate_unit=coordinate_unit,  # type: ignore[arg-type]
        unit_confirmation_required=unit_confirmation_required,
        units_confirmed=units_confirmed,
    )


def _make_line(
    primitive_id: str,
    *,
    resolved_layer: str,
    source_layer: str | None = None,
    entity_handle: str | None = "10",
    is_visible: bool = True,
) -> ExtractedLinePrimitive:
    return ExtractedLinePrimitive(
        start_xyz=(0.0, 0.0, 0.0),
        end_xyz=(3.0, 0.0, 0.0),
        provenance=PrimitiveProvenance(
            primitive_id=primitive_id,
            entity_handle=entity_handle,
            entity_type="LINE",
            source_layer=resolved_layer if source_layer is None else source_layer,
            resolved_layer=resolved_layer,
            is_visible=is_visible,
        ),
    )


def _make_arc(
    primitive_id: str,
    *,
    resolved_layer: str,
    entity_handle: str | None = "20",
    is_visible: bool = True,
) -> ExtractedArcPrimitive:
    return ExtractedArcPrimitive(
        center_xyz=(1.0, 0.0, 0.0),
        radius=0.9,
        start_angle_deg=0.0,
        end_angle_deg=90.0,
        start_xyz=(1.9, 0.0, 0.0),
        end_xyz=(1.0, 0.9, 0.0),
        normal_xyz=(0.0, 0.0, 1.0),
        ocs_x_axis_xyz=(1.0, 0.0, 0.0),
        is_ccw=True,
        provenance=PrimitiveProvenance(
            primitive_id=primitive_id,
            entity_handle=entity_handle,
            entity_type="ARC",
            source_layer=resolved_layer,
            resolved_layer=resolved_layer,
            is_visible=is_visible,
        ),
    )


def _make_extraction_result(
    *,
    status: str = "ok",
    primary_error_code: str | None = None,
    units: DxfExtractionUnits | None = None,
    unit_info: DxfUnitInfo | None = None,
    layers: tuple[DxfLayerInfo, ...] = (),
    primitives: tuple[ExtractedLinePrimitive | ExtractedArcPrimitive, ...] = (),
) -> DxfGeometryExtractionResult:
    resolved_unit_info = unit_info or _make_unit_info()
    resolved_units = units or _make_extraction_units()
    inspection = DxfInspectionReport(
        status="rejected" if status == "rejected" else "ok",
        primary_error_code=primary_error_code if status == "rejected" else None,
        original_filename="floorplan.dxf",
        file_size_bytes=1024,
        file_sha256="b" * 64,
        dxf_format="ascii",
        version=DxfVersionInfo(
            acadver="AC1032",
            label="AutoCAD 2018+",
            is_supported=True,
            is_legacy=False,
        ),
        units=resolved_unit_info,
        layers=layers,
    )
    diagnostics = (
        (
            DxfDiagnostic(
                code=primary_error_code,
                severity="error",
                message="Rejected test extraction result",
            ),
        )
        if status == "rejected" and primary_error_code
        else ()
    )
    return DxfGeometryExtractionResult(
        status=status,  # type: ignore[arg-type]
        primary_error_code=primary_error_code,
        inspection=inspection,
        units=resolved_units,
        primitives=() if status == "rejected" else primitives,
        statistics=DxfExtractionStatistics(
            source_modelspace_entities=len(primitives),
            total_expanded_entities=len(primitives),
            extracted_primitive_count=0 if status == "rejected" else len(primitives),
        ),
        diagnostics=diagnostics,
    )


class TestInterpreterConfigAndTypes(unittest.TestCase):
    def test_config_defaults_immutability_and_validation(self) -> None:
        cfg = InterpreterConfig()
        self.assertTrue(cfg.require_confirmed_units)
        self.assertTrue(cfg.exclude_invisible_primitives)
        self.assertTrue(cfg.exclude_ignored_layers)
        self.assertTrue(cfg.preserve_excluded_primitives)
        self.assertEqual(cfg.eligible_categories, DEFAULT_ELIGIBLE_LAYER_CATEGORIES)

        with self.assertRaises(FrozenInstanceError):
            cfg.require_confirmed_units = False  # type: ignore[misc]
        with self.assertRaises(TypeError):
            cfg.explicit_layer_mappings["A-WALL"] = "doors"  # type: ignore[index]

        for bad_tol in (0.0, -1e-6, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                InterpreterConfig(metric_tolerance_m=bad_tol)  # type: ignore[arg-type]

        for bad_count in (0, -1, True, "5"):
            with self.assertRaises(ValueError):
                InterpreterConfig(max_sample_ids_per_record=bad_count)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            InterpreterConfig(explicit_layer_mappings={"": "walls"})
        with self.assertRaises(ValueError):
            InterpreterConfig(explicit_layer_mappings={"A-WALL": "invalid_cat"})  # type: ignore[dict-item]
        with self.assertRaises(ValueError):
            InterpreterConfig(
                explicit_layer_mappings={"A-Wall": "walls", "a-wall": "doors"},
                case_insensitive_explicit_mapping=True,
            )

    def test_annotation_record_and_issue_validation_and_canonical_json(self) -> None:
        annot_id_1 = derive_annotation_id(
            file_sha256="c" * 64,
            insert_handle_path=("B1",),
            entity_handle="A1",
            entity_type="MTEXT",
            source_order_index=3,
        )
        annot_id_2 = derive_annotation_id(
            file_sha256="c" * 64,
            insert_handle_path=("B1",),
            entity_handle="A1",
            entity_type="MTEXT",
            source_order_index=3,
        )
        self.assertEqual(annot_id_1, annot_id_2)
        self.assertTrue(annot_id_1.startswith("annot_"))

        record = DxfAnnotationRecord(
            annotation_id=annot_id_1,
            entity_handle="A1",
            entity_type="MTEXT",
            raw_text="Living\\PRoom",
            normalized_text="Living Room",
            position_xyz=(-0.0, 2.5, 0.0),
            coordinate_unit="meters",
            source_layer="0",
            resolved_layer="A-ANNO-TEXT",
            rotation_deg=-0.0,
            height=0.25,
        )
        parsed = json.loads(record.canonical_json())
        self.assertEqual(parsed["position_xyz"], [0.0, 2.5, 0.0])
        self.assertFalse(math.copysign(1.0, parsed["rotation_deg"]) < 0.0)
        self.assertEqual(parsed["data_origin"], "detected")

        with self.assertRaises(ValueError):
            DxfAnnotationRecord(
                annotation_id=annot_id_1,
                entity_handle="A1",
                entity_type="MTEXT",
                raw_text="x",
                normalized_text="x",
                position_xyz=(float("nan"), 0.0, 0.0),
                coordinate_unit="meters",
                source_layer="0",
                resolved_layer="0",
            )
        with self.assertRaises(ValueError):
            DxfAnnotationRecord(
                annotation_id=annot_id_1,
                entity_handle="A1",
                entity_type="MTEXT",
                raw_text="x",
                normalized_text="x",
                position_xyz=(0.0, 0.0, 0.0),
                coordinate_unit="meters",
                source_layer="0",
                resolved_layer="0",
                height=-0.1,
            )

        issue = InterpretationIssue(
            issue_code="UNITLESS_DXF",
            severity="error",
            data_origin="detected",
            message="Missing unit confirmation",
            affected_layer_names=("Z", "A", "Z"),
            details={"scale": -0.0, "nested": {"b": 2, "a": 1}},
        )
        self.assertEqual(issue.affected_layer_names, ("A", "Z"))
        self.assertEqual(json.loads(issue.canonical_json())["details"], {"nested": {"a": 1, "b": 2}, "scale": 0.0})

        with self.assertRaises(ValueError):
            InterpretationIssue(
                issue_code="NOT_A_REAL_CODE",
                severity="error",
                data_origin="detected",
                message="bad",
            )
        with self.assertRaises(ValueError):
            LayerClassificationResult(
                original_layer_name="X",
                normalized_layer_name="X",
                tokens=("X",),
                status="ambiguous",
                category="walls",
                decision_source="ambiguous_conflict",
                data_origin="inferred",
                candidate_categories=("doors", "walls"),
                reason="invalid category on ambiguous",
            )


class TestLayerClassification(unittest.TestCase):
    def test_separator_normalization_and_all_dss_categories(self) -> None:
        wall_variants = [
            "A-WALL",
            "a_wall",
            "A WALL",
            "A/WALL",
            "A.WALL",
            "A:WALL",
            "  a-Walls  ",
            "ArchWalls",
            "I-WALL-INTR",
            "MUR_EXT",
        ]
        for layer_name in wall_variants:
            res = classify_layer(layer_name)
            self.assertEqual(res.status, "mapped", msg=layer_name)
            self.assertEqual(res.category, "walls", msg=layer_name)
            self.assertEqual(res.original_layer_name, layer_name)
            self.assertEqual(res.decision_source, "default_rule")
            self.assertEqual(res.data_origin, "inferred")
            self.assertIsInstance(res.reason, str)

        self.assertEqual(normalize_layer_tokens("  a_wall/full  ")[1], ("A", "WALL", "FULL"))

        expected_category_samples = {
            "walls": ("A-WALL", "WALLS", "PARTITION"),
            "doors": ("A-DOOR", "DOORS", "A-DR", "PORTE"),
            "windows": ("A-GLAZ", "WINDOWS", "WIN-EXT", "FENETRE"),
            "columns": ("S-COLS", "COLUMNS", "A-COL", "PILLAR"),
            "dimensions": ("A-DIM", "DIMENSIONS", "COTATION"),
            "mep": ("E-POWR", "M-HVAC", "P-SANR", "MEP-DUCT", "PLUMBING"),
            "ignore": ("DEFPOINTS", "A-XREF", "NOPLOT", "VIEWPORT", "HATCH", "FURN", "TITLEBLOCK", "BORDER"),
        }
        self.assertEqual(set(expected_category_samples.keys()), set(DXF_LAYER_CATEGORIES))
        for expected_cat, names in expected_category_samples.items():
            for name in names:
                res = classify_layer(name)
                self.assertEqual(res.status, "mapped", msg=f"{name} -> {res}")
                self.assertEqual(res.category, expected_cat, msg=f"{name} -> {res}")

    def test_false_positive_avoidance_and_ambiguous_never_become_walls(self) -> None:
        non_mapped_or_non_structural = [
            "WALLPAPER",
            "WallPaper",
            "A-WALLPAPER",
            "DRYWALL_NOTES",
            "COLOR",
            "A-COLOR",
            "WINDOW_FRAME_DETAIL",
            "DOOR_SCHEDULE",
            "DOORWAY_TEXT",
            "WALL_TEXT",
            "A-WALL-TAG",
            "A-WALL-DEMO",
            "COL_GRID",
            "COLUMN_AXIS",
            "DR",
            "AC",
            "FP",
            "0",
            "   ",
            "MISC",
            "A-AREA",
            "ROOM",
        ]
        for layer_name in non_mapped_or_non_structural:
            res = classify_layer(layer_name)
            self.assertNotIn(
                res.category,
                ("walls", "doors", "windows", "columns", "mep"),
                msg=f"False positive for {layer_name!r}: {res}",
            )

        for conflict_layer, expected_candidates in (
            ("A-WALL-DIM", ("dimensions", "walls")),
            ("WALL-DOOR", ("doors", "walls")),
            ("DOOR-WIN", ("doors", "windows")),
            ("A-WALL-MEP", ("mep", "walls")),
        ):
            res = classify_layer(conflict_layer)
            self.assertEqual(res.status, "ambiguous", msg=conflict_layer)
            self.assertIsNone(res.category)
            self.assertEqual(res.candidate_categories, expected_candidates)
            self.assertEqual(res.decision_source, "ambiguous_conflict")

    def test_explicit_override_precedence_and_determinism(self) -> None:
        cfg = InterpreterConfig(
            explicit_layer_mappings={
                "WALLPAPER": "walls",
                "A-WALL": "ignore",
                "0": "walls",
                "Custom_Dr": "doors",
            }
        )
        res_wp = classify_layer("wallpaper", config=cfg)
        self.assertEqual(res_wp.status, "mapped")
        self.assertEqual(res_wp.category, "walls")
        self.assertEqual(res_wp.decision_source, "explicit_override")
        self.assertEqual(res_wp.data_origin, "user_confirmed")
        self.assertEqual(res_wp.original_layer_name, "wallpaper")

        res_wall = classify_layer("A-WALL", config=cfg)
        self.assertEqual(res_wall.category, "ignore")
        self.assertEqual(res_wall.decision_source, "explicit_override")

        res_zero = classify_layer("0", config=cfg)
        self.assertEqual(res_zero.category, "walls")

        strict_case_cfg = InterpreterConfig(
            explicit_layer_mappings={"A-Wall": "ignore"},
            case_insensitive_explicit_mapping=False,
        )
        self.assertEqual(classify_layer("A-Wall", config=strict_case_cfg).category, "ignore")
        self.assertEqual(classify_layer("a-wall", config=strict_case_cfg).decision_source, "default_rule")

        batch_1 = classify_layers(["Z-MISC", "A-WALL", "a-door", "A-WALL"], config=cfg)
        batch_2 = classify_layers(["a-door", "Z-MISC", "A-WALL"], config=cfg)
        self.assertEqual([r.canonical_json() for r in batch_1], [r.canonical_json() for r in batch_2])


class TestEligibilityAndHandoff(unittest.TestCase):
    def test_unconfirmed_drawing_units_strictly_blocked(self) -> None:
        wall_line = _make_line("prim_wall_1", resolved_layer="A-WALL", entity_handle="1A")

        for unit_status, detected_label, insunits_raw, expected_code in (
            ("unitless", "unitless", 0, "UNITLESS_DXF"),
            ("unsupported", "unsupported", 99, "UNSUPPORTED_DXF_INSUNITS"),
            ("known_imperial", "feet", 2, "UNCONFIRMED_DRAWING_UNITS_BLOCKED"),
        ):
            res = _make_extraction_result(
                status="ok_with_warnings",
                units=_make_extraction_units(
                    unit_status=unit_status,
                    detected_unit_label=detected_label,
                    confirmed_unit_label=None,
                    scale_factor_to_meters=None if unit_status != "known_imperial" else 0.3048,
                    scale_applied=False,
                    coordinate_unit="drawing_units",
                    unit_confirmation_required=True,
                    units_confirmed=False,
                ),
                unit_info=_make_unit_info(
                    unit_status=unit_status,
                    detected_unit_label=detected_label,
                    insunits_raw=insunits_raw,
                    scale_factor_to_meters=None if unit_status != "known_imperial" else 0.3048,
                    unit_confirmation_required=True,
                ),
                primitives=(wall_line,),
            )

            report_strict = evaluate_extraction_eligibility(res)
            self.assertFalse(report_strict.can_interpret_metric_geometry)
            self.assertFalse(report_strict.unit_summary.metric_interpretation_allowed)
            self.assertEqual(report_strict.unit_summary.coordinate_unit, "drawing_units")
            self.assertEqual(report_strict.eligible_primitive_count, 0)
            self.assertEqual(report_strict.primitive_records[0].eligibility_status, "blocked_unconfirmed_units")
            self.assertEqual(report_strict.issues[0].issue_code, expected_code)
            self.assertEqual(report_strict.issues[0].severity, "error")
            self.assertEqual(filter_eligible_primitives(res, report_strict), ())

            # Even with require_confirmed_units=False, unscaled drawing_units MUST NOT become meters.
            report_lenient = evaluate_extraction_eligibility(
                res,
                config=InterpreterConfig(require_confirmed_units=False),
            )
            self.assertFalse(report_lenient.can_interpret_metric_geometry)
            self.assertFalse(report_lenient.unit_summary.metric_interpretation_allowed)
            self.assertEqual(report_lenient.issues[0].severity, "warning")
            self.assertEqual(filter_eligible_primitives(res, report_lenient), ())

    def test_visibility_ignored_unmapped_and_confirmed_override_eligibility(self) -> None:
        primitives = (
            _make_line("prim_wall_vis", resolved_layer="A-WALL", entity_handle="10", is_visible=True),
            _make_arc("prim_door_vis", resolved_layer="A-DOOR", entity_handle="11", is_visible=True),
            _make_line("prim_wall_hidden", resolved_layer="A-WALL", entity_handle="12", is_visible=False),
            _make_line("prim_layer_frozen", resolved_layer="A-WALL-FROZEN", entity_handle="13", is_visible=True),
            _make_line("prim_defpoints", resolved_layer="DEFPOINTS", entity_handle="14", is_visible=True),
            _make_line("prim_dim", resolved_layer="A-DIM", entity_handle="15", is_visible=True),
            _make_line("prim_unmapped", resolved_layer="CUSTOM_MISC", entity_handle="16", is_visible=True),
            _make_line("prim_ambig", resolved_layer="WALL-DOOR", entity_handle="17", is_visible=True),
        )
        layers = (
            DxfLayerInfo(name="A-WALL", is_on=True, is_frozen=False, is_locked=False, color=7),
            DxfLayerInfo(name="A-WALL-FROZEN", is_on=True, is_frozen=True, is_locked=False, color=7),
            DxfLayerInfo(name="A-DOOR", is_on=True, is_frozen=False, is_locked=False, color=3),
            DxfLayerInfo(name="DEFPOINTS", is_on=True, is_frozen=False, is_locked=False, color=8),
        )
        result = _make_extraction_result(
            units=_make_extraction_units(
                unit_status="unitless",
                detected_unit_label="unitless",
                confirmed_unit_label="mm",
                confirmed_unit_override="mm",
                unit_override_source="user_confirmation_dialog",
                scale_factor_to_meters=0.001,
                scale_applied=True,
                coordinate_unit="meters",
                unit_confirmation_required=False,
                units_confirmed=True,
            ),
            unit_info=_make_unit_info(
                unit_status="unitless",
                detected_unit_label="unitless",
                insunits_raw=0,
                scale_factor_to_meters=None,
                unit_confirmation_required=True,
            ),
            layers=layers,
            primitives=primitives,
        )

        report = evaluate_extraction_eligibility(result)
        self.assertIsInstance(report, ExtractionEligibilityReport)
        self.assertEqual(report.schema_tag, INTERPRETER_SCHEMA_TAG)
        self.assertTrue(report.can_interpret_metric_geometry)
        self.assertEqual(report.unit_summary.unit_data_origin, "user_confirmed")
        self.assertEqual(report.total_input_primitives, 8)
        self.assertEqual(report.eligible_primitive_count, 2)
        self.assertEqual(report.eligible_primitive_ids, ("prim_wall_vis", "prim_door_vis"))
        self.assertEqual(dict(report.eligible_counts_by_category), {"doors": 1, "walls": 1})
        self.assertEqual(report.invisible_primitive_count, 2)
        self.assertEqual(report.ignored_primitive_count, 1)
        self.assertEqual(report.unmapped_primitive_count, 1)
        self.assertEqual(report.ambiguous_primitive_count, 1)
        self.assertEqual(len(report.primitive_records), 8)

        by_id = {rec.primitive_id: rec for rec in report.primitive_records}
        self.assertEqual(by_id["prim_wall_hidden"].eligibility_status, "excluded_invisible")
        self.assertEqual(by_id["prim_layer_frozen"].eligibility_status, "excluded_invisible")
        self.assertEqual(by_id["prim_layer_frozen"].layer_visibility_flag, False)
        self.assertEqual(by_id["prim_defpoints"].eligibility_status, "excluded_ignored_layer")
        self.assertEqual(by_id["prim_dim"].eligibility_status, "deferred_non_architectural_category")
        self.assertEqual(by_id["prim_unmapped"].eligibility_status, "deferred_unmapped_layer")
        self.assertEqual(by_id["prim_ambig"].eligibility_status, "deferred_ambiguous_layer")

        unmapped_names = [u.layer_name for u in report.unmapped_layers]
        self.assertEqual(unmapped_names, ["CUSTOM_MISC", "WALL-DOOR"])

        issue_codes = {issue.issue_code for issue in report.issues}
        self.assertIn("UNMAPPED_LAYER_ENTITIES", issue_codes)
        self.assertIn("AMBIGUOUS_LAYER_CLASSIFICATION", issue_codes)
        self.assertIn("INVISIBLE_PRIMITIVES_EXCLUDED", issue_codes)
        self.assertIn("IGNORED_LAYER_PRIMITIVES_EXCLUDED", issue_codes)
        self.assertIn("NON_ARCHITECTURAL_LAYER_PRIMITIVES_DEFERRED", issue_codes)

        eligible_prims = filter_eligible_primitives(result, report)
        self.assertEqual([p.primitive_id for p in eligible_prims], ["prim_wall_vis", "prim_door_vis"])

        # Deterministic JCS serialization check
        self.assertEqual(report.canonical_json(), evaluate_extraction_eligibility(result).canonical_json())

    def test_rejected_extraction_result_fails_closed(self) -> None:
        rejected = _make_extraction_result(
            status="rejected",
            primary_error_code="DXF_EXTRACTION_INGESTION_FAILED",
            layers=(DxfLayerInfo(name="A-WALL", is_on=True, is_frozen=False, is_locked=False, color=7),),
        )
        report = evaluate_extraction_eligibility(rejected)
        self.assertFalse(report.can_interpret_metric_geometry)
        self.assertEqual(report.eligible_primitive_count, 0)
        self.assertEqual(report.issues[0].issue_code, "REJECTED_EXTRACTION_INPUT")
        self.assertEqual(report.issues[0].severity, "error")
        self.assertEqual(len(report.layer_classifications), 1)
        self.assertEqual(report.layer_classifications[0].category, "walls")

        with self.assertRaises(TypeError):
            evaluate_extraction_eligibility("not-a-result")  # type: ignore[arg-type]

    def test_annotation_handoff_decision_is_single_parse_and_backward_compatible(self) -> None:
        self.assertEqual(len(ANNOTATION_HANDOFF_ASSESSMENTS), 3)
        self.assertEqual(
            RECOMMENDED_ANNOTATION_HANDOFF_OPTION.strategy,
            "shared_single_parse_orchestration",
        )
        self.assertTrue(RECOMMENDED_ANNOTATION_HANDOFF_OPTION.single_parse_compliant)
        self.assertTrue(RECOMMENDED_ANNOTATION_HANDOFF_OPTION.p2_2_backward_compatible)


if __name__ == "__main__":
    unittest.main()
