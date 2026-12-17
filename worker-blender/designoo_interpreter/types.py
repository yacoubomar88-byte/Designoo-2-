from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from designoo_contracts.canonical import canonicalize_jcs, sha256_hex
from designoo_contracts.errors.codes import (
    DXF_LAYER_CATEGORIES,
    VALIDATION_ISSUE_CODES,
    DxfLayerCategory,
    ValidationIssueCode,
)
from designoo_dxf.extraction_types import (
    CoordinateUnit,
    Point3D,
    normalize_finite_float,
    normalize_point3,
    normalize_positive_float,
)

INTERPRETER_SCHEMA_TAG = "designoo.interpreter.m1a.v1"
DEFAULT_METRIC_TOLERANCE_M = 1e-6
DEFAULT_MAX_SAMPLE_IDS_PER_RECORD = 20

LayerClassificationStatus = Literal["mapped", "ambiguous", "unmapped"]
LayerDecisionSource = Literal[
    "explicit_override",
    "default_rule",
    "ambiguous_conflict",
    "unmapped_default",
]
DataOrigin = Literal["detected", "inferred", "defaulted", "user_confirmed"]
IssueSeverity = Literal["error", "warning", "info"]

INTERPRETER_SPECIFIC_ISSUE_CODES: tuple[str, ...] = (
    "UNCONFIRMED_DRAWING_UNITS_BLOCKED",
    "REJECTED_EXTRACTION_INPUT",
    "AMBIGUOUS_LAYER_CLASSIFICATION",
    "INVISIBLE_PRIMITIVES_EXCLUDED",
    "IGNORED_LAYER_PRIMITIVES_EXCLUDED",
    "NON_ARCHITECTURAL_LAYER_PRIMITIVES_DEFERRED",
)

InterpretationIssueCode = (
    ValidationIssueCode
    | Literal[
        "UNCONFIRMED_DRAWING_UNITS_BLOCKED",
        "REJECTED_EXTRACTION_INPUT",
        "AMBIGUOUS_LAYER_CLASSIFICATION",
        "INVISIBLE_PRIMITIVES_EXCLUDED",
        "IGNORED_LAYER_PRIMITIVES_EXCLUDED",
        "NON_ARCHITECTURAL_LAYER_PRIMITIVES_DEFERRED",
    ]
)

ALL_INTERPRETATION_ISSUE_CODES: tuple[str, ...] = (
    *VALIDATION_ISSUE_CODES,
    *INTERPRETER_SPECIFIC_ISSUE_CODES,
)

PrimitiveEligibilityStatus = Literal[
    "eligible",
    "blocked_unconfirmed_units",
    "blocked_rejected_extraction",
    "excluded_invisible",
    "excluded_ignored_layer",
    "deferred_unmapped_layer",
    "deferred_ambiguous_layer",
    "deferred_non_architectural_category",
]

DEFAULT_ELIGIBLE_LAYER_CATEGORIES: tuple[DxfLayerCategory, ...] = (
    "walls",
    "doors",
    "windows",
    "columns",
    "mep",
)

ANNOTATION_RECORD_ENTITY_TYPES: tuple[str, ...] = (
    "TEXT",
    "MTEXT",
    "ATTRIB",
    "ATTDEF",
    "DIMENSION",
    "LEADER",
    "MLEADER",
)
AnnotationEntityType = Literal[
    "TEXT",
    "MTEXT",
    "ATTRIB",
    "ATTDEF",
    "DIMENSION",
    "LEADER",
    "MLEADER",
]


def _freeze_str_to_category_mapping(
    mapping: Mapping[str, DxfLayerCategory] | None,
    *,
    case_insensitive: bool,
) -> Mapping[str, DxfLayerCategory]:
    if mapping is None:
        return MappingProxyType({})
    if not isinstance(mapping, Mapping):
        raise TypeError(
            f"explicit_layer_mappings must be a Mapping[str, DxfLayerCategory], got {type(mapping).__name__}"
        )

    cleaned: dict[str, DxfLayerCategory] = {}
    seen_casefolded: dict[str, tuple[str, DxfLayerCategory]] = {}

    for key in sorted(mapping.keys()):
        val = mapping[key]
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"explicit_layer_mappings keys must be non-empty strings, got {key!r}")
        if not isinstance(val, str) or val not in DXF_LAYER_CATEGORIES:
            raise ValueError(
                f"explicit_layer_mappings[{key!r}] must be one of {DXF_LAYER_CATEGORIES}, got {val!r}"
            )
        if case_insensitive:
            folded = key.strip().casefold()
            prev = seen_casefolded.get(folded)
            if prev is not None and prev[1] != val:
                raise ValueError(
                    "Conflicting case-insensitive explicit_layer_mappings entries for "
                    f"{prev[0]!r} ({prev[1]}) and {key!r} ({val})"
                )
            seen_casefolded[folded] = (key, val)
        cleaned[key] = val  # type: ignore[assignment]
    return MappingProxyType(cleaned)


def _freeze_int_counts(mapping: Mapping[str, int] | None, *, field_name: str) -> Mapping[str, int]:
    if mapping is None:
        return MappingProxyType({})
    if not isinstance(mapping, Mapping):
        raise TypeError(f"{field_name} must be a Mapping[str, int], got {type(mapping).__name__}")
    cleaned: dict[str, int] = {}
    for k in sorted(mapping.keys()):
        val = mapping[k]
        if not isinstance(k, str) or isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"{field_name} must map str -> non-negative int")
        cleaned[k] = val
    return MappingProxyType(cleaned)


def _freeze_json_value(value: Any, *, field_name: str) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return normalize_finite_float(value, field_name=field_name)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k in sorted(value.keys()):
            if not isinstance(k, str):
                raise ValueError(f"{field_name} dictionary keys must be strings, got {type(k).__name__}")
            out[k] = _freeze_json_value(value[k], field_name=f"{field_name}.{k}")
        return MappingProxyType(out)
    if isinstance(value, (list, tuple)):
        return tuple(
            _freeze_json_value(item, field_name=f"{field_name}[{idx}]")
            for idx, item in enumerate(value)
        )
    raise ValueError(f"{field_name} contains unsupported metadata type: {type(value).__name__}")


def _unfreeze_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _unfreeze_json_value(value[k]) for k in sorted(value.keys())}
    if isinstance(value, tuple):
        return [_unfreeze_json_value(item) for item in value]
    return value


def _validate_category_tuple(
    categories: Iterable[Any],
    *,
    field_name: str,
    allow_empty: bool = False,
) -> tuple[DxfLayerCategory, ...]:
    raw = tuple(categories)
    if not raw and not allow_empty:
        raise ValueError(f"{field_name} cannot be empty")
    deduped: list[DxfLayerCategory] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or item not in DXF_LAYER_CATEGORIES:
            raise ValueError(f"{field_name} entries must be valid DxfLayerCategory values, got {item!r}")
        if item not in seen:
            seen.add(item)
            deduped.append(item)  # type: ignore[arg-type]
    return tuple(deduped)


def derive_annotation_id(
    *,
    file_sha256: str | None,
    insert_handle_path: tuple[str, ...],
    entity_handle: str | None,
    entity_type: str,
    source_order_index: int,
) -> str:
    """Derive deterministic cross-run annotation identifier (annot_<16hex>)."""
    if isinstance(source_order_index, bool) or not isinstance(source_order_index, int) or source_order_index < 0:
        raise ValueError("source_order_index must be a non-negative integer")
    if not isinstance(entity_type, str) or entity_type not in ANNOTATION_RECORD_ENTITY_TYPES:
        raise ValueError(f"Unsupported annotation entity_type: {entity_type!r}")
    payload = {
        "file_sha256": file_sha256,
        "insert_handle_path": list(insert_handle_path),
        "entity_handle": entity_handle,
        "entity_type": entity_type,
        "source_order_index": source_order_index,
    }
    return f"annot_{sha256_hex(canonicalize_jcs(payload))[:16]}"


@dataclass(frozen=True, slots=True)
class InterpreterConfig:
    """Immutable configuration for M1-A layer classification and eligibility checks."""

    explicit_layer_mappings: Mapping[str, DxfLayerCategory] = field(
        default_factory=lambda: MappingProxyType({})
    )
    case_insensitive_explicit_mapping: bool = True
    require_confirmed_units: bool = True
    exclude_invisible_primitives: bool = True
    respect_layer_visibility_flags: bool = True
    exclude_ignored_layers: bool = True
    eligible_categories: tuple[DxfLayerCategory, ...] = DEFAULT_ELIGIBLE_LAYER_CATEGORIES
    preserve_excluded_primitives: bool = True
    max_sample_ids_per_record: int = DEFAULT_MAX_SAMPLE_IDS_PER_RECORD
    metric_tolerance_m: float = DEFAULT_METRIC_TOLERANCE_M

    def __post_init__(self) -> None:
        for bool_name in (
            "case_insensitive_explicit_mapping",
            "require_confirmed_units",
            "exclude_invisible_primitives",
            "respect_layer_visibility_flags",
            "exclude_ignored_layers",
            "preserve_excluded_primitives",
        ):
            val = getattr(self, bool_name)
            if not isinstance(val, bool):
                raise ValueError(f"{bool_name} must be a bool, got {type(val).__name__}")

        if (
            isinstance(self.max_sample_ids_per_record, bool)
            or not isinstance(self.max_sample_ids_per_record, int)
            or self.max_sample_ids_per_record <= 0
        ):
            raise ValueError("max_sample_ids_per_record must be a positive integer")

        object.__setattr__(
            self,
            "metric_tolerance_m",
            normalize_positive_float(self.metric_tolerance_m, field_name="metric_tolerance_m"),
        )
        object.__setattr__(
            self,
            "explicit_layer_mappings",
            _freeze_str_to_category_mapping(
                self.explicit_layer_mappings,
                case_insensitive=self.case_insensitive_explicit_mapping,
            ),
        )
        object.__setattr__(
            self,
            "eligible_categories",
            _validate_category_tuple(
                self.eligible_categories,
                field_name="eligible_categories",
                allow_empty=False,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "explicit_layer_mappings": {
                k: self.explicit_layer_mappings[k] for k in sorted(self.explicit_layer_mappings)
            },
            "case_insensitive_explicit_mapping": self.case_insensitive_explicit_mapping,
            "require_confirmed_units": self.require_confirmed_units,
            "exclude_invisible_primitives": self.exclude_invisible_primitives,
            "respect_layer_visibility_flags": self.respect_layer_visibility_flags,
            "exclude_ignored_layers": self.exclude_ignored_layers,
            "eligible_categories": list(self.eligible_categories),
            "preserve_excluded_primitives": self.preserve_excluded_primitives,
            "max_sample_ids_per_record": self.max_sample_ids_per_record,
            "metric_tolerance_m": self.metric_tolerance_m,
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class LayerClassificationResult:
    """Deterministic classification result for a single DXF layer name."""

    original_layer_name: str
    normalized_layer_name: str
    tokens: tuple[str, ...]
    status: LayerClassificationStatus
    category: DxfLayerCategory | None
    decision_source: LayerDecisionSource
    data_origin: DataOrigin
    matched_rule: str | None = None
    candidate_categories: tuple[DxfLayerCategory, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.original_layer_name, str):
            raise ValueError("original_layer_name must be a str")
        if not isinstance(self.normalized_layer_name, str):
            raise ValueError("normalized_layer_name must be a str")
        if self.status not in ("mapped", "ambiguous", "unmapped"):
            raise ValueError(f"Invalid layer classification status: {self.status!r}")
        if self.decision_source not in (
            "explicit_override",
            "default_rule",
            "ambiguous_conflict",
            "unmapped_default",
        ):
            raise ValueError(f"Invalid layer decision_source: {self.decision_source!r}")
        if self.data_origin not in ("detected", "inferred", "defaulted", "user_confirmed"):
            raise ValueError(f"Invalid data_origin: {self.data_origin!r}")

        tokens_tuple = tuple(str(t) for t in self.tokens)
        object.__setattr__(self, "tokens", tokens_tuple)

        candidates = tuple(
            sorted(
                _validate_category_tuple(
                    self.candidate_categories,
                    field_name="candidate_categories",
                    allow_empty=True,
                )
            )
        )
        object.__setattr__(self, "candidate_categories", candidates)  # type: ignore[arg-type]

        if self.status == "mapped":
            if self.category is None or self.category not in DXF_LAYER_CATEGORIES:
                raise ValueError("mapped classification requires a valid DxfLayerCategory")
        else:
            if self.category is not None:
                raise ValueError(f"{self.status} classification must have category=None")
            if self.status == "ambiguous" and len(candidates) < 2:
                raise ValueError("ambiguous classification must record at least 2 candidate_categories")

        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty explanation string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_layer_name": self.original_layer_name,
            "normalized_layer_name": self.normalized_layer_name,
            "tokens": list(self.tokens),
            "status": self.status,
            "category": self.category,
            "candidate_categories": list(self.candidate_categories),
            "decision_source": self.decision_source,
            "data_origin": self.data_origin,
            "matched_rule": self.matched_rule,
            "reason": self.reason,
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class UnmappedLayerRecord:
    """Preserved diagnostic record for an unmapped or ambiguous layer encountered in input."""

    layer_name: str
    normalized_layer_name: str
    classification_status: Literal["unmapped", "ambiguous"]
    reason: str
    primitive_count: int
    candidate_categories: tuple[DxfLayerCategory, ...] = ()
    sample_primitive_ids: tuple[str, ...] = ()
    sample_entity_handles: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.layer_name, str):
            raise ValueError("layer_name must be a str")
        if not isinstance(self.normalized_layer_name, str):
            raise ValueError("normalized_layer_name must be a str")
        if self.classification_status not in ("unmapped", "ambiguous"):
            raise ValueError(f"Invalid unmapped classification_status: {self.classification_status!r}")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string")
        if isinstance(self.primitive_count, bool) or not isinstance(self.primitive_count, int) or self.primitive_count < 0:
            raise ValueError("primitive_count must be a non-negative integer")
        candidates = tuple(
            sorted(
                _validate_category_tuple(
                    self.candidate_categories,
                    field_name="candidate_categories",
                    allow_empty=True,
                )
            )
        )
        object.__setattr__(self, "candidate_categories", candidates)  # type: ignore[arg-type]
        object.__setattr__(self, "sample_primitive_ids", tuple(sorted(set(str(x) for x in self.sample_primitive_ids))))
        object.__setattr__(
            self,
            "sample_entity_handles",
            tuple(sorted(set(str(x) for x in self.sample_entity_handles if x))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_name": self.layer_name,
            "normalized_layer_name": self.normalized_layer_name,
            "classification_status": self.classification_status,
            "candidate_categories": list(self.candidate_categories),
            "reason": self.reason,
            "primitive_count": self.primitive_count,
            "sample_primitive_ids": list(self.sample_primitive_ids),
            "sample_entity_handles": list(self.sample_entity_handles),
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class InterpretationIssue:
    """Structured interpretation issue separating contract ValidationIssueCode and M1-A diagnostics."""

    issue_code: InterpretationIssueCode | str
    severity: IssueSeverity
    data_origin: DataOrigin
    message: str
    affected_layer_names: tuple[str, ...] = ()
    affected_primitive_ids: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.issue_code, str) or self.issue_code not in ALL_INTERPRETATION_ISSUE_CODES:
            raise ValueError(f"Unsupported interpretation issue_code: {self.issue_code!r}")
        if self.severity not in ("error", "warning", "info"):
            raise ValueError(f"Invalid issue severity: {self.severity!r}")
        if self.data_origin not in ("detected", "inferred", "defaulted", "user_confirmed"):
            raise ValueError(f"Invalid data_origin: {self.data_origin!r}")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("message must be a non-empty string")
        object.__setattr__(
            self,
            "affected_layer_names",
            tuple(sorted(set(str(x) for x in self.affected_layer_names))),
        )
        object.__setattr__(
            self,
            "affected_primitive_ids",
            tuple(sorted(set(str(x) for x in self.affected_primitive_ids if x))),
        )
        frozen_details = _freeze_json_value(self.details or {}, field_name="details")
        if not isinstance(frozen_details, Mapping):
            raise ValueError("details must be a mapping")
        object.__setattr__(self, "details", frozen_details)

    def to_dict(self) -> dict[str, Any]:
        return {
            "issue_code": self.issue_code,
            "severity": self.severity,
            "data_origin": self.data_origin,
            "message": self.message,
            "affected_layer_names": list(self.affected_layer_names),
            "affected_primitive_ids": list(self.affected_primitive_ids),
            "details": _unfreeze_json_value(self.details),
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class DxfAnnotationRecord:
    """Typed annotation data model for future M2+ text/dimension handoff without modifying P2.2."""

    annotation_id: str
    entity_handle: str | None
    entity_type: AnnotationEntityType
    raw_text: str
    normalized_text: str
    position_xyz: Point3D
    coordinate_unit: CoordinateUnit
    source_layer: str
    resolved_layer: str
    is_visible: bool = True
    rotation_deg: float | None = None
    height: float | None = None
    block_path: tuple[str, ...] = ()
    insert_handle_path: tuple[str, ...] = ()
    data_origin: Literal["detected"] = "detected"

    def __post_init__(self) -> None:
        if not isinstance(self.annotation_id, str) or not self.annotation_id.strip():
            raise ValueError("annotation_id must be a non-empty string")
        if self.entity_handle is not None and not isinstance(self.entity_handle, str):
            raise ValueError("entity_handle must be a str or None")
        if self.entity_type not in ANNOTATION_RECORD_ENTITY_TYPES:
            raise ValueError(f"Unsupported annotation entity_type: {self.entity_type!r}")
        if not isinstance(self.raw_text, str):
            raise ValueError("raw_text must be a str")
        if not isinstance(self.normalized_text, str):
            raise ValueError("normalized_text must be a str")
        object.__setattr__(self, "position_xyz", normalize_point3(self.position_xyz, field_name="position_xyz"))
        if self.coordinate_unit not in ("meters", "drawing_units"):
            raise ValueError(f"Invalid coordinate_unit: {self.coordinate_unit!r}")
        if not isinstance(self.source_layer, str) or not isinstance(self.resolved_layer, str):
            raise ValueError("source_layer and resolved_layer must be strings")
        if not isinstance(self.is_visible, bool):
            raise ValueError(f"is_visible must be a bool, got {type(self.is_visible).__name__}")
        if self.rotation_deg is not None:
            object.__setattr__(
                self,
                "rotation_deg",
                normalize_finite_float(self.rotation_deg, field_name="rotation_deg"),
            )
        if self.height is not None:
            h = normalize_finite_float(self.height, field_name="height")
            if h < 0.0:
                raise ValueError("annotation height must be >= 0")
            object.__setattr__(self, "height", h)
        object.__setattr__(self, "block_path", tuple(str(b) for b in self.block_path))
        object.__setattr__(self, "insert_handle_path", tuple(str(h) for h in self.insert_handle_path))
        if self.data_origin != "detected":
            raise ValueError("DxfAnnotationRecord data_origin must be 'detected'")

    def to_dict(self) -> dict[str, Any]:
        return {
            "annotation_id": self.annotation_id,
            "entity_handle": self.entity_handle,
            "entity_type": self.entity_type,
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "position_xyz": list(self.position_xyz),
            "coordinate_unit": self.coordinate_unit,
            "source_layer": self.source_layer,
            "resolved_layer": self.resolved_layer,
            "is_visible": self.is_visible,
            "rotation_deg": self.rotation_deg,
            "height": self.height,
            "block_path": list(self.block_path),
            "insert_handle_path": list(self.insert_handle_path),
            "data_origin": self.data_origin,
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class UnitEligibilitySummary:
    """Explicit unit-safety assessment for metric architectural interpretation."""

    detected_unit_label: str
    unit_status: str
    confirmed_unit_label: str | None
    coordinate_unit: CoordinateUnit
    scale_applied: bool
    units_confirmed: bool
    unit_data_origin: DataOrigin
    metric_interpretation_allowed: bool
    blocking_reason_code: str | None = None
    blocking_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scale_applied, bool) or not isinstance(self.units_confirmed, bool):
            raise ValueError("scale_applied and units_confirmed must be booleans")
        if not isinstance(self.metric_interpretation_allowed, bool):
            raise ValueError("metric_interpretation_allowed must be a boolean")
        if self.coordinate_unit not in ("meters", "drawing_units"):
            raise ValueError(f"Invalid coordinate_unit: {self.coordinate_unit!r}")
        if self.coordinate_unit != "meters" and self.metric_interpretation_allowed:
            raise ValueError("metric_interpretation_allowed cannot be True when coordinate_unit is 'drawing_units'")
        if not self.units_confirmed and self.metric_interpretation_allowed:
            raise ValueError("metric_interpretation_allowed cannot be True when units_confirmed is False")

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected_unit_label": self.detected_unit_label,
            "unit_status": self.unit_status,
            "confirmed_unit_label": self.confirmed_unit_label,
            "coordinate_unit": self.coordinate_unit,
            "scale_applied": self.scale_applied,
            "units_confirmed": self.units_confirmed,
            "unit_data_origin": self.unit_data_origin,
            "metric_interpretation_allowed": self.metric_interpretation_allowed,
            "blocking_reason_code": self.blocking_reason_code,
            "blocking_reason": self.blocking_reason,
        }


@dataclass(frozen=True, slots=True)
class PrimitiveEligibilityRecord:
    """Per-primitive eligibility record preserving provenance, visibility, and classification."""

    primitive_id: str
    entity_handle: str | None
    entity_type: str
    primitive_kind: str
    source_layer: str
    resolved_layer: str
    is_visible: bool
    layer_visibility_flag: bool | None
    layer_classification: LayerClassificationResult
    eligibility_status: PrimitiveEligibilityStatus
    is_eligible: bool
    is_preserved_for_review: bool
    reason_code: str
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.primitive_id, str) or not self.primitive_id:
            raise ValueError("primitive_id must be a non-empty string")
        if not isinstance(self.is_visible, bool) or not isinstance(self.is_eligible, bool):
            raise ValueError("is_visible and is_eligible must be booleans")
        if not isinstance(self.is_preserved_for_review, bool):
            raise ValueError("is_preserved_for_review must be a boolean")
        if self.is_eligible and self.eligibility_status != "eligible":
            raise ValueError("is_eligible=True requires eligibility_status='eligible'")
        if not self.is_eligible and self.eligibility_status == "eligible":
            raise ValueError("eligibility_status='eligible' requires is_eligible=True")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "primitive_id": self.primitive_id,
            "entity_handle": self.entity_handle,
            "entity_type": self.entity_type,
            "primitive_kind": self.primitive_kind,
            "source_layer": self.source_layer,
            "resolved_layer": self.resolved_layer,
            "is_visible": self.is_visible,
            "layer_visibility_flag": self.layer_visibility_flag,
            "layer_classification": self.layer_classification.to_dict(),
            "eligibility_status": self.eligibility_status,
            "is_eligible": self.is_eligible,
            "is_preserved_for_review": self.is_preserved_for_review,
            "reason_code": self.reason_code,
            "reason": self.reason,
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())


@dataclass(frozen=True, slots=True)
class ExtractionEligibilityReport:
    """Result-level eligibility assessment over a P2.2 DxfGeometryExtractionResult."""

    extraction_status: str
    can_interpret_metric_geometry: bool
    unit_summary: UnitEligibilitySummary
    layer_classifications: tuple[LayerClassificationResult, ...]
    primitive_records: tuple[PrimitiveEligibilityRecord, ...]
    eligible_primitive_ids: tuple[str, ...]
    eligible_counts_by_category: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    excluded_counts_by_status: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    unmapped_layers: tuple[UnmappedLayerRecord, ...] = ()
    issues: tuple[InterpretationIssue, ...] = ()
    total_input_primitives: int = 0
    eligible_primitive_count: int = 0
    invisible_primitive_count: int = 0
    ignored_primitive_count: int = 0
    unmapped_primitive_count: int = 0
    ambiguous_primitive_count: int = 0
    schema_tag: str = INTERPRETER_SCHEMA_TAG

    def __post_init__(self) -> None:
        if not isinstance(self.can_interpret_metric_geometry, bool):
            raise ValueError("can_interpret_metric_geometry must be a bool")
        if self.can_interpret_metric_geometry and not self.unit_summary.metric_interpretation_allowed:
            raise ValueError(
                "can_interpret_metric_geometry cannot be True when unit_summary.metric_interpretation_allowed is False"
            )
        object.__setattr__(self, "layer_classifications", tuple(self.layer_classifications))
        object.__setattr__(self, "primitive_records", tuple(self.primitive_records))
        object.__setattr__(self, "eligible_primitive_ids", tuple(self.eligible_primitive_ids))
        object.__setattr__(self, "unmapped_layers", tuple(self.unmapped_layers))
        object.__setattr__(self, "issues", tuple(self.issues))
        object.__setattr__(
            self,
            "eligible_counts_by_category",
            _freeze_int_counts(self.eligible_counts_by_category, field_name="eligible_counts_by_category"),
        )
        object.__setattr__(
            self,
            "excluded_counts_by_status",
            _freeze_int_counts(self.excluded_counts_by_status, field_name="excluded_counts_by_status"),
        )
        for int_name in (
            "total_input_primitives",
            "eligible_primitive_count",
            "invisible_primitive_count",
            "ignored_primitive_count",
            "unmapped_primitive_count",
            "ambiguous_primitive_count",
        ):
            val = getattr(self, int_name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"{int_name} must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_tag": self.schema_tag,
            "extraction_status": self.extraction_status,
            "can_interpret_metric_geometry": self.can_interpret_metric_geometry,
            "unit_summary": self.unit_summary.to_dict(),
            "total_input_primitives": self.total_input_primitives,
            "eligible_primitive_count": self.eligible_primitive_count,
            "invisible_primitive_count": self.invisible_primitive_count,
            "ignored_primitive_count": self.ignored_primitive_count,
            "unmapped_primitive_count": self.unmapped_primitive_count,
            "ambiguous_primitive_count": self.ambiguous_primitive_count,
            "eligible_primitive_ids": list(self.eligible_primitive_ids),
            "eligible_counts_by_category": dict(self.eligible_counts_by_category),
            "excluded_counts_by_status": dict(self.excluded_counts_by_status),
            "layer_classifications": [item.to_dict() for item in self.layer_classifications],
            "unmapped_layers": [item.to_dict() for item in self.unmapped_layers],
            "issues": [item.to_dict() for item in self.issues],
            "primitive_records": [item.to_dict() for item in self.primitive_records],
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())
