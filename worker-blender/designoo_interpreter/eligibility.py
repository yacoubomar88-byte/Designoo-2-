from __future__ import annotations

from typing import Any

from designoo_dxf.extraction_types import DxfGeometryExtractionResult, ExtractedPrimitive
from designoo_dxf.types import DxfInspectionReport, DxfLayerInfo
from designoo_interpreter.layer_classifier import classify_layer
from designoo_interpreter.types import (
    DataOrigin,
    ExtractionEligibilityReport,
    InterpretationIssue,
    InterpreterConfig,
    LayerClassificationResult,
    PrimitiveEligibilityRecord,
    PrimitiveEligibilityStatus,
    UnitEligibilitySummary,
    UnmappedLayerRecord,
)


def _build_layer_info_lookup(
    inspection: DxfInspectionReport,
) -> tuple[dict[str, DxfLayerInfo], dict[str, DxfLayerInfo]]:
    exact: dict[str, DxfLayerInfo] = {}
    upper: dict[str, DxfLayerInfo] = {}
    for layer in inspection.layers:
        exact[layer.name] = layer
        upper_key = layer.name.upper()
        if upper_key not in upper:
            upper[upper_key] = layer
    return exact, upper


def _lookup_layer_info(
    layer_name: str,
    exact_lookup: dict[str, DxfLayerInfo],
    upper_lookup: dict[str, DxfLayerInfo],
) -> DxfLayerInfo | None:
    if layer_name in exact_lookup:
        return exact_lookup[layer_name]
    return upper_lookup.get(layer_name.upper())


def _evaluate_unit_eligibility(
    result: DxfGeometryExtractionResult,
    config: InterpreterConfig,
) -> tuple[UnitEligibilitySummary, InterpretationIssue | None]:
    units = result.units
    unit_data_origin: DataOrigin = (
        "user_confirmed" if units.confirmed_unit_override is not None else "detected"
    )
    metric_ready = bool(
        units.units_confirmed
        and units.scale_applied
        and units.coordinate_unit == "meters"
        and units.scale_factor_to_meters is not None
    )
    if metric_ready:
        return (
            UnitEligibilitySummary(
                detected_unit_label=units.detected_unit_label,
                unit_status=units.unit_status,
                confirmed_unit_label=units.confirmed_unit_label,
                coordinate_unit=units.coordinate_unit,
                scale_applied=units.scale_applied,
                units_confirmed=units.units_confirmed,
                unit_data_origin=unit_data_origin,
                metric_interpretation_allowed=True,
                blocking_reason_code=None,
                blocking_reason=None,
            ),
            None,
        )

    if units.unit_status == "unitless":
        issue_code = "UNITLESS_DXF"
        reason = (
            "DXF drawing units are unitless ($INSUNITS=0/unset) and unconfirmed; coordinates remain in "
            "'drawing_units' and cannot be interpreted as meters without confirmed unit scale."
        )
    elif units.unit_status == "unsupported":
        issue_code = "UNSUPPORTED_DXF_INSUNITS"
        reason = (
            f"DXF $INSUNITS unit_status='unsupported' ({units.detected_unit_label}) lacks a confirmed "
            "metric scale override; coordinates remain in 'drawing_units'."
        )
    else:
        issue_code = "UNCONFIRMED_DRAWING_UNITS_BLOCKED"
        reason = (
            f"DXF units are unconfirmed (unit_status={units.unit_status!r}, "
            f"detected={units.detected_unit_label!r}, coordinate_unit={units.coordinate_unit!r}); "
            "metric architectural interpretation is blocked until units are confirmed."
        )

    severity = "error" if config.require_confirmed_units else "warning"
    issue = InterpretationIssue(
        issue_code=issue_code,
        severity=severity,
        data_origin=unit_data_origin,
        message=reason,
        details={
            "detected_unit_label": units.detected_unit_label,
            "unit_status": units.unit_status,
            "coordinate_unit": units.coordinate_unit,
            "units_confirmed": units.units_confirmed,
            "scale_applied": units.scale_applied,
        },
    )
    return (
        UnitEligibilitySummary(
            detected_unit_label=units.detected_unit_label,
            unit_status=units.unit_status,
            confirmed_unit_label=units.confirmed_unit_label,
            coordinate_unit=units.coordinate_unit,
            scale_applied=units.scale_applied,
            units_confirmed=units.units_confirmed,
            unit_data_origin=unit_data_origin,
            metric_interpretation_allowed=False,
            blocking_reason_code=issue_code,
            blocking_reason=reason,
        ),
        issue,
    )


def evaluate_extraction_eligibility(
    result: DxfGeometryExtractionResult,
    config: InterpreterConfig | None = None,
) -> ExtractionEligibilityReport:
    """Evaluate result-level and per-primitive eligibility without silently discarding records."""
    if not isinstance(result, DxfGeometryExtractionResult):
        raise TypeError(
            f"result must be a DxfGeometryExtractionResult, got {type(result).__name__}"
        )

    cfg = config or InterpreterConfig()
    unit_summary, unit_issue = _evaluate_unit_eligibility(result, cfg)

    all_layer_names: set[str] = {layer.name for layer in result.inspection.layers}
    for prim in result.primitives:
        all_layer_names.add(prim.provenance.resolved_layer)

    classification_by_layer: dict[str, LayerClassificationResult] = {}
    for layer_name in sorted(all_layer_names, key=lambda name: (name.casefold(), name)):
        classification_by_layer[layer_name] = classify_layer(layer_name, config=cfg)

    sorted_classifications = tuple(
        classification_by_layer[name]
        for name in sorted(classification_by_layer.keys(), key=lambda name: (name.casefold(), name))
    )

    issues: list[InterpretationIssue] = []
    if not result.ok:
        issues.append(
            InterpretationIssue(
                issue_code="REJECTED_EXTRACTION_INPUT",
                severity="error",
                data_origin="detected",
                message=(
                    "P2.2 geometry extraction result has status='rejected' "
                    f"(primary_error_code={result.primary_error_code!r}); interpretation cannot proceed."
                ),
                details={
                    "extraction_status": result.status,
                    "primary_error_code": result.primary_error_code,
                },
            )
        )
    if unit_issue is not None:
        issues.append(unit_issue)

    if not result.ok:
        return ExtractionEligibilityReport(
            extraction_status=result.status,
            can_interpret_metric_geometry=False,
            unit_summary=unit_summary,
            layer_classifications=sorted_classifications,
            primitive_records=(),
            eligible_primitive_ids=(),
            eligible_counts_by_category={},
            excluded_counts_by_status={},
            unmapped_layers=(),
            issues=tuple(issues),
            total_input_primitives=len(result.primitives),
            eligible_primitive_count=0,
            invisible_primitive_count=0,
            ignored_primitive_count=0,
            unmapped_primitive_count=0,
            ambiguous_primitive_count=0,
        )

    exact_layer_lookup, upper_layer_lookup = _build_layer_info_lookup(result.inspection)

    primitive_records: list[PrimitiveEligibilityRecord] = []
    eligible_primitive_ids: list[str] = []
    eligible_counts_by_category: dict[str, int] = {}
    excluded_counts_by_status: dict[str, int] = {}

    invisible_primitive_ids: list[str] = []
    invisible_layer_names: set[str] = set()
    ignored_primitive_ids: list[str] = []
    ignored_layer_names: set[str] = set()
    non_arch_primitive_ids: list[str] = []
    non_arch_layer_names: set[str] = set()

    unmapped_buckets: dict[str, dict[str, Any]] = {}
    ambiguous_buckets: dict[str, dict[str, Any]] = {}

    invisible_count = 0
    ignored_count = 0
    unmapped_count = 0
    ambiguous_count = 0

    for prim in result.primitives:
        prov = prim.provenance
        resolved_layer = prov.resolved_layer
        classification = classification_by_layer.get(resolved_layer)
        if classification is None:
            classification = classify_layer(resolved_layer, config=cfg)
            classification_by_layer[resolved_layer] = classification

        layer_info = _lookup_layer_info(resolved_layer, exact_layer_lookup, upper_layer_lookup)
        layer_visibility_flag = (
            (layer_info.is_on and not layer_info.is_frozen) if layer_info is not None else None
        )
        effective_visible = prov.is_visible and (
            layer_visibility_flag
            if (cfg.respect_layer_visibility_flags and layer_visibility_flag is not None)
            else True
        )

        eligibility_status: PrimitiveEligibilityStatus
        is_eligible = False
        reason_code: str
        reason: str

        if cfg.exclude_invisible_primitives and not effective_visible:
            eligibility_status = "excluded_invisible"
            reason_code = "INVISIBLE_PRIMITIVES_EXCLUDED"
            reason = (
                f"Primitive on layer '{resolved_layer}' is invisible "
                f"(provenance.is_visible={prov.is_visible}, layer_visible={layer_visibility_flag})."
            )
            invisible_count += 1
            invisible_primitive_ids.append(prov.primitive_id)
            invisible_layer_names.add(resolved_layer)
        elif classification.status == "ambiguous":
            eligibility_status = "deferred_ambiguous_layer"
            reason_code = "AMBIGUOUS_LAYER_CLASSIFICATION"
            reason = classification.reason
            ambiguous_count += 1
            bucket = ambiguous_buckets.setdefault(
                resolved_layer,
                {
                    "classification": classification,
                    "count": 0,
                    "primitive_ids": [],
                    "handles": [],
                },
            )
            bucket["count"] += 1
            bucket["primitive_ids"].append(prov.primitive_id)
            if prov.entity_handle:
                bucket["handles"].append(prov.entity_handle)
        elif classification.status == "unmapped":
            eligibility_status = "deferred_unmapped_layer"
            reason_code = "UNMAPPED_LAYER_ENTITIES"
            reason = classification.reason
            unmapped_count += 1
            bucket = unmapped_buckets.setdefault(
                resolved_layer,
                {
                    "classification": classification,
                    "count": 0,
                    "primitive_ids": [],
                    "handles": [],
                },
            )
            bucket["count"] += 1
            bucket["primitive_ids"].append(prov.primitive_id)
            if prov.entity_handle:
                bucket["handles"].append(prov.entity_handle)
        elif classification.category == "ignore" and cfg.exclude_ignored_layers:
            eligibility_status = "excluded_ignored_layer"
            reason_code = "IGNORED_LAYER_PRIMITIVES_EXCLUDED"
            reason = f"Layer '{resolved_layer}' is classified as 'ignore' ({classification.matched_rule})."
            ignored_count += 1
            ignored_primitive_ids.append(prov.primitive_id)
            ignored_layer_names.add(resolved_layer)
        elif classification.category not in cfg.eligible_categories:
            eligibility_status = "deferred_non_architectural_category"
            reason_code = "NON_ARCHITECTURAL_LAYER_PRIMITIVES_DEFERRED"
            reason = (
                f"Layer '{resolved_layer}' category '{classification.category}' is outside configured "
                f"eligible_categories {list(cfg.eligible_categories)}."
            )
            non_arch_primitive_ids.append(prov.primitive_id)
            non_arch_layer_names.add(resolved_layer)
        elif not unit_summary.metric_interpretation_allowed:
            eligibility_status = "blocked_unconfirmed_units"
            reason_code = unit_summary.blocking_reason_code or "UNCONFIRMED_DRAWING_UNITS_BLOCKED"
            reason = unit_summary.blocking_reason or (
                "Metric interpretation is blocked because coordinates are unconfirmed drawing_units."
            )
        else:
            eligibility_status = "eligible"
            is_eligible = True
            reason_code = "ELIGIBLE"
            reason = (
                f"Visible primitive on mapped '{classification.category}' layer '{resolved_layer}' "
                "with confirmed metric coordinates."
            )

        record = PrimitiveEligibilityRecord(
            primitive_id=prov.primitive_id,
            entity_handle=prov.entity_handle,
            entity_type=prov.entity_type,
            primitive_kind=prim.kind,
            source_layer=prov.source_layer,
            resolved_layer=resolved_layer,
            is_visible=effective_visible,
            layer_visibility_flag=layer_visibility_flag,
            layer_classification=classification,
            eligibility_status=eligibility_status,
            is_eligible=is_eligible,
            is_preserved_for_review=True,
            reason_code=reason_code,
            reason=reason,
        )

        if is_eligible:
            eligible_primitive_ids.append(prov.primitive_id)
            cat_key = classification.category or "unknown"
            eligible_counts_by_category[cat_key] = eligible_counts_by_category.get(cat_key, 0) + 1
            primitive_records.append(record)
        else:
            excluded_counts_by_status[eligibility_status] = (
                excluded_counts_by_status.get(eligibility_status, 0) + 1
            )
            if cfg.preserve_excluded_primitives:
                primitive_records.append(record)

    unmapped_layer_records: list[UnmappedLayerRecord] = []
    max_samples = cfg.max_sample_ids_per_record
    for bucket_map in (ambiguous_buckets, unmapped_buckets):
        for layer_name in sorted(bucket_map.keys(), key=lambda name: (name.casefold(), name)):
            b = bucket_map[layer_name]
            cls: LayerClassificationResult = b["classification"]
            sample_pids = tuple(sorted(set(b["primitive_ids"]))[:max_samples])
            sample_handles = tuple(sorted(set(b["handles"]))[:max_samples])
            unmapped_layer_records.append(
                UnmappedLayerRecord(
                    layer_name=layer_name,
                    normalized_layer_name=cls.normalized_layer_name,
                    classification_status="ambiguous" if cls.status == "ambiguous" else "unmapped",
                    candidate_categories=cls.candidate_categories,
                    reason=cls.reason,
                    primitive_count=b["count"],
                    sample_primitive_ids=sample_pids,
                    sample_entity_handles=sample_handles,
                )
            )
    unmapped_layer_records.sort(key=lambda r: (r.layer_name.casefold(), r.layer_name))

    if unmapped_count > 0:
        unmapped_pids = sorted(
            pid for b in unmapped_buckets.values() for pid in b["primitive_ids"]
        )[:max_samples]
        issues.append(
            InterpretationIssue(
                issue_code="UNMAPPED_LAYER_ENTITIES",
                severity="warning",
                data_origin="detected",
                message=(
                    f"Found {unmapped_count} visible primitive(s) across {len(unmapped_buckets)} unmapped "
                    "layer(s); preserved for explicit layer mapping."
                ),
                affected_layer_names=tuple(unmapped_buckets.keys()),
                affected_primitive_ids=tuple(unmapped_pids),
                details={"primitive_count": unmapped_count, "layer_count": len(unmapped_buckets)},
            )
        )

    if ambiguous_count > 0:
        ambiguous_pids = sorted(
            pid for b in ambiguous_buckets.values() for pid in b["primitive_ids"]
        )[:max_samples]
        issues.append(
            InterpretationIssue(
                issue_code="AMBIGUOUS_LAYER_CLASSIFICATION",
                severity="warning",
                data_origin="inferred",
                message=(
                    f"Found {ambiguous_count} visible primitive(s) across {len(ambiguous_buckets)} "
                    "ambiguous layer(s) matching multiple categories; preserved for confirmation."
                ),
                affected_layer_names=tuple(ambiguous_buckets.keys()),
                affected_primitive_ids=tuple(ambiguous_pids),
                details={"primitive_count": ambiguous_count, "layer_count": len(ambiguous_buckets)},
            )
        )

    if invisible_count > 0:
        issues.append(
            InterpretationIssue(
                issue_code="INVISIBLE_PRIMITIVES_EXCLUDED",
                severity="info",
                data_origin="detected",
                message=(
                    f"Excluded {invisible_count} invisible primitive(s) (entity hidden or layer off/frozen) "
                    "from active interpretation while preserving records."
                ),
                affected_layer_names=tuple(invisible_layer_names),
                affected_primitive_ids=tuple(sorted(set(invisible_primitive_ids))[:max_samples]),
                details={"primitive_count": invisible_count},
            )
        )

    if ignored_count > 0:
        issues.append(
            InterpretationIssue(
                issue_code="IGNORED_LAYER_PRIMITIVES_EXCLUDED",
                severity="info",
                data_origin="inferred",
                message=(
                    f"Excluded {ignored_count} primitive(s) on 'ignore' layer(s) from active "
                    "architectural interpretation while preserving records."
                ),
                affected_layer_names=tuple(ignored_layer_names),
                affected_primitive_ids=tuple(sorted(set(ignored_primitive_ids))[:max_samples]),
                details={"primitive_count": ignored_count},
            )
        )

    if non_arch_primitive_ids:
        issues.append(
            InterpretationIssue(
                issue_code="NON_ARCHITECTURAL_LAYER_PRIMITIVES_DEFERRED",
                severity="info",
                data_origin="inferred",
                message=(
                    f"Deferred {len(non_arch_primitive_ids)} primitive(s) on non-eligible category layer(s) "
                    "(e.g. dimensions) while preserving records."
                ),
                affected_layer_names=tuple(non_arch_layer_names),
                affected_primitive_ids=tuple(sorted(set(non_arch_primitive_ids))[:max_samples]),
                details={"primitive_count": len(non_arch_primitive_ids)},
            )
        )

    eligible_count = len(eligible_primitive_ids)
    can_interpret = bool(
        result.ok and unit_summary.metric_interpretation_allowed and eligible_count > 0
    )

    return ExtractionEligibilityReport(
        extraction_status=result.status,
        can_interpret_metric_geometry=can_interpret,
        unit_summary=unit_summary,
        layer_classifications=sorted_classifications,
        primitive_records=tuple(primitive_records),
        eligible_primitive_ids=tuple(eligible_primitive_ids),
        eligible_counts_by_category=eligible_counts_by_category,
        excluded_counts_by_status=excluded_counts_by_status,
        unmapped_layers=tuple(unmapped_layer_records),
        issues=tuple(issues),
        total_input_primitives=len(result.primitives),
        eligible_primitive_count=eligible_count,
        invisible_primitive_count=invisible_count,
        ignored_primitive_count=ignored_count,
        unmapped_primitive_count=unmapped_count,
        ambiguous_primitive_count=ambiguous_count,
    )


def filter_eligible_primitives(
    result: DxfGeometryExtractionResult,
    report: ExtractionEligibilityReport,
) -> tuple[ExtractedPrimitive, ...]:
    """Return eligible ExtractedPrimitive objects preserving input order when report allows metric interpretation."""
    if not isinstance(result, DxfGeometryExtractionResult):
        raise TypeError(
            f"result must be a DxfGeometryExtractionResult, got {type(result).__name__}"
        )
    if not isinstance(report, ExtractionEligibilityReport):
        raise TypeError(
            f"report must be an ExtractionEligibilityReport, got {type(report).__name__}"
        )
    if not report.can_interpret_metric_geometry:
        return ()
    eligible_ids = set(report.eligible_primitive_ids)
    return tuple(prim for prim in result.primitives if prim.primitive_id in eligible_ids)
