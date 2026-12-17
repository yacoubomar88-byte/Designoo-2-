"""DESIGNOO P2.3 M1-A: Interpreter Foundation, Layer Classification, and Eligibility."""

from __future__ import annotations

from designoo_interpreter.annotation_handoff import (
    ANNOTATION_HANDOFF_ASSESSMENTS,
    RECOMMENDED_ANNOTATION_HANDOFF_OPTION,
    AnnotationHandoffOptionAssessment,
    AnnotationHandoffStrategy,
)
from designoo_interpreter.eligibility import (
    evaluate_extraction_eligibility,
    filter_eligible_primitives,
)
from designoo_interpreter.layer_classifier import (
    classify_layer,
    classify_layers,
    normalize_layer_tokens,
)
from designoo_interpreter.types import (
    ALL_INTERPRETATION_ISSUE_CODES,
    ANNOTATION_RECORD_ENTITY_TYPES,
    DEFAULT_ELIGIBLE_LAYER_CATEGORIES,
    DEFAULT_MAX_SAMPLE_IDS_PER_RECORD,
    DEFAULT_METRIC_TOLERANCE_M,
    INTERPRETER_SCHEMA_TAG,
    INTERPRETER_SPECIFIC_ISSUE_CODES,
    AnnotationEntityType,
    DataOrigin,
    DxfAnnotationRecord,
    ExtractionEligibilityReport,
    InterpretationIssue,
    InterpretationIssueCode,
    InterpreterConfig,
    IssueSeverity,
    LayerClassificationResult,
    LayerClassificationStatus,
    LayerDecisionSource,
    PrimitiveEligibilityRecord,
    PrimitiveEligibilityStatus,
    UnitEligibilitySummary,
    UnmappedLayerRecord,
    derive_annotation_id,
)

__all__ = [
    "ALL_INTERPRETATION_ISSUE_CODES",
    "ANNOTATION_HANDOFF_ASSESSMENTS",
    "ANNOTATION_RECORD_ENTITY_TYPES",
    "AnnotationEntityType",
    "AnnotationHandoffOptionAssessment",
    "AnnotationHandoffStrategy",
    "DEFAULT_ELIGIBLE_LAYER_CATEGORIES",
    "DEFAULT_MAX_SAMPLE_IDS_PER_RECORD",
    "DEFAULT_METRIC_TOLERANCE_M",
    "DataOrigin",
    "DxfAnnotationRecord",
    "ExtractionEligibilityReport",
    "INTERPRETER_SCHEMA_TAG",
    "INTERPRETER_SPECIFIC_ISSUE_CODES",
    "InterpretationIssue",
    "InterpretationIssueCode",
    "InterpreterConfig",
    "IssueSeverity",
    "LayerClassificationResult",
    "LayerClassificationStatus",
    "LayerDecisionSource",
    "PrimitiveEligibilityRecord",
    "PrimitiveEligibilityStatus",
    "RECOMMENDED_ANNOTATION_HANDOFF_OPTION",
    "UnitEligibilitySummary",
    "UnmappedLayerRecord",
    "classify_layer",
    "classify_layers",
    "derive_annotation_id",
    "evaluate_extraction_eligibility",
    "filter_eligible_primitives",
    "normalize_layer_tokens",
]
