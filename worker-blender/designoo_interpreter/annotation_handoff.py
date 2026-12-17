"""Documented M1-A architectural decision for future single-parse annotation handoff.

Verified P2.1 / P2.2 codebase seams (inspected directly):
- ``designoo_dxf.inspector._load_and_inspect_dxf(source, config, *, ezdxf_module=None)``
  parses the DXF input once and returns ``tuple[DxfInspectionReport, Any | None]``.
- ``designoo_dxf.extractor.extract_dxf_geometry(source, config, *, ezdxf_module=None)``
  calls ``_load_and_inspect_dxf`` once, forwards ``(doc, inspection)`` to
  ``extract_dxf_geometry_from_document(doc, inspection, ...)``, and discards ``doc``
  before returning ``DxfGeometryExtractionResult``.
- ``designoo_dxf.extractor.ANNOTATION_ENTITY_TYPES`` =
  ``("ATTDEF", "ATTRIB", "DIMENSION", "LEADER", "MLEADER", "MTEXT", "TEXT")``;
  in P2.2 these entities are counted in ``statistics.skipped_annotation_counts`` and
  emitted as ``DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED`` info diagnostics rather than
  extracted into ``DxfGeometryExtractionResult.primitives``.
- ``designoo_dxf.extraction_types.DxfGeometryExtractionResult`` exposes
  ``schema_tag = "designoo.dxf_geometry.v1"`` and ``canonical_json()`` covered by P2.2
  determinism and serialization tests.

M1-A implements ONLY the ``DxfAnnotationRecord`` data model in
``designoo_interpreter.types`` and does NOT modify P2.1/P2.2 or implement DXF parsing.
This module formally records the three evaluated handoff architectures and the
recommended path for M2+.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

AnnotationHandoffStrategy = Literal[
    "additive_extraction_result_field",
    "separate_annotation_side_channel",
    "shared_single_parse_orchestration",
]


@dataclass(frozen=True, slots=True)
class AnnotationHandoffOptionAssessment:
    strategy: AnnotationHandoffStrategy
    recommended: bool
    single_parse_compliant: bool
    p2_2_backward_compatible: bool
    summary: str
    compatibility_implications: str


ANNOTATION_HANDOFF_ASSESSMENTS: tuple[AnnotationHandoffOptionAssessment, ...] = (
    AnnotationHandoffOptionAssessment(
        strategy="additive_extraction_result_field",
        recommended=False,
        single_parse_compliant=True,
        p2_2_backward_compatible=False,
        summary=(
            "Add an optional ``annotations`` field directly onto P2.2 "
            "``DxfGeometryExtractionResult`` and populate it inside ``extractor.py``."
        ),
        compatibility_implications=(
            "Changes ``DxfGeometryExtractionResult.to_dict()`` and ``canonical_json()`` "
            "output under ``designoo.dxf_geometry.v1``, couples text/dimension extraction "
            "policy and resource limits into the raw geometry extractor, and forces P2.2 schema "
            "evolution whenever P2.3 annotation attributes expand."
        ),
    ),
    AnnotationHandoffOptionAssessment(
        strategy="separate_annotation_side_channel",
        recommended=False,
        single_parse_compliant=False,
        p2_2_backward_compatible=True,
        summary=(
            "Keep ``extract_dxf_geometry(source)`` unchanged and introduce a standalone "
            "annotation reader in ``designoo_interpreter`` that reads raw ``source`` bytes."
        ),
        compatibility_implications=(
            "Performs a second independent DXF parse, violating DESIGNOO's single-parse "
            "invariant, duplicating untrusted-input preflight and entity-limit enforcement, "
            "and risking unit-override or inspection divergence between geometry and annotations."
        ),
    ),
    AnnotationHandoffOptionAssessment(
        strategy="shared_single_parse_orchestration",
        recommended=True,
        single_parse_compliant=True,
        p2_2_backward_compatible=True,
        summary=(
            "Use a single-parse orchestration entry point (future P2.2-C2 public helper "
            "promoting ``_load_and_inspect_dxf`` or returning ``(inspection, doc)``) that "
            "parses the DXF once and passes the already-parsed ``doc`` and ``inspection`` to "
            "both ``extract_dxf_geometry_from_document`` and a dedicated annotation extractor "
            "producing ``tuple[DxfAnnotationRecord, ...]``."
        ),
        compatibility_implications=(
            "Preserves 100% backward compatibility with ``DxfGeometryExtractionResult`` "
            "(``designoo.dxf_geometry.v1`` JCS hashes and all existing P2.2 tests stay intact), "
            "maintains strict single-parse ingestion and unit-policy alignment, and keeps P2.3 "
            "annotation semantics decoupled from P2.2 primitive geometry."
        ),
    ),
)

RECOMMENDED_ANNOTATION_HANDOFF_OPTION: AnnotationHandoffOptionAssessment = next(
    item for item in ANNOTATION_HANDOFF_ASSESSMENTS if item.recommended
)
