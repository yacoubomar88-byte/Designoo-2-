from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import math
from types import MappingProxyType
from typing import Any, Literal

from designoo_contracts.canonical import canonicalize_jcs, sha256_hex
from designoo_contracts.errors.codes import UNIT_SCALE_BY_LABEL
from designoo_dxf.diagnostics import DxfDiagnostic, DxfDiagnosticSeverity, sort_diagnostics
from designoo_dxf.types import (
    DxfDetectedUnitLabel,
    DxfInspectionConfig,
    DxfInspectionReport,
    DxfInspectionStatus,
    DxfUnitInfo,
    DxfUnitStatus,
)

Point3D = tuple[float, float, float]

DXF_GEOMETRY_SCHEMA_TAG = "designoo.dxf_geometry.v1"

DEFAULT_MAX_BLOCK_DEPTH = 16
DEFAULT_MAX_EXPANDED_ENTITIES = 500_000
DEFAULT_MAX_MINSERT_INSTANCES = 1_000
DEFAULT_MAX_POLYLINE_VERTICES = 50_000
DEFAULT_MAX_SEGMENTS_PER_CURVE = 256
DEFAULT_MIN_SEGMENTS_PER_CIRCLE = 16
DEFAULT_MAX_TOTAL_TESSELLATED_POINTS = 1_000_000
DEFAULT_MAX_CHORD_ERROR_M = 0.005
DEFAULT_MAX_SAMPLE_HANDLES_PER_DIAGNOSTIC = 20
DEFAULT_MAX_UNSUPPORTED_ENTITY_RECORDS = 200
DEFAULT_NONZERO_Z_TOLERANCE = 1e-6
DEFAULT_MAX_PROCESSING_SECONDS = 30.0

ConfirmedUnitLabel = Literal["mm", "cm", "m", "inches", "feet"]
CoordinateUnit = Literal["meters", "drawing_units"]
TessellationMode = Literal["analytic_only", "analytic_with_tessellation"]
DxfExtractionStatus = DxfInspectionStatus
UnsupportedCategory = Literal[
    "deferred_geometry",
    "unsupported_geometry",
    "suspicious",
    "unsupported_polyline_mode",
]

CONFIRMED_UNIT_SCALES_TO_METERS: dict[ConfirmedUnitLabel, float] = {
    "mm": UNIT_SCALE_BY_LABEL["mm"],
    "cm": UNIT_SCALE_BY_LABEL["cm"],
    "m": UNIT_SCALE_BY_LABEL["m"],
    "inches": 0.0254,
    "feet": 0.3048,
}

DXF_EXTRACTION_ERROR_CODES: tuple[str, ...] = (
    "DXF_EXTRACTION_INGESTION_FAILED",
    "DXF_EXTRACTION_CIRCULAR_BLOCK_REF",
    "DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED",
    "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
    "DXF_EXTRACTION_TESSELLATION_LIMIT_EXCEEDED",
    "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED",
    "DXF_EXTRACTION_TIMEOUT",
    "DXF_EXTRACTION_INTERNAL_ERROR",
)

DXF_EXTRACTION_WARNING_CODES: tuple[str, ...] = (
    "DXF_EXTRACTION_UNCONFIRMED_UNITS",
    "DXF_EXTRACTION_DEGENERATE_GEOMETRY",
    "DXF_EXTRACTION_MALFORMED_ENTITY",
    "DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED",
    "DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE",
    "DXF_EXTRACTION_MISSING_BLOCK_DEF",
    "DXF_EXTRACTION_XREF_SKIPPED",
    "DXF_EXTRACTION_DEFERRED_ENTITIES",
    "DXF_EXTRACTION_UNSUPPORTED_ENTITIES",
    "DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED",
    "DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED",
)

DXF_EXTRACTION_INFO_CODES: tuple[str, ...] = (
    "DXF_EXTRACTION_NONZERO_Z_DETECTED",
    "DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED",
    "DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED",
    "DXF_EXTRACTION_MINSERT_EXPANDED",
)

_SEVERITY_ORDER: dict[DxfDiagnosticSeverity, int] = {
    "error": 0,
    "warning": 1,
    "info": 2,
}


def normalize_finite_float(value: Any, *, field_name: str = "value") -> float:
    """Validate finite real number and normalize -0.0 to 0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite real number, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return 0.0 if out == 0.0 else out


def normalize_positive_float(value: Any, *, field_name: str = "value") -> float:
    out = normalize_finite_float(value, field_name=field_name)
    if out <= 0.0:
        raise ValueError(f"{field_name} must be > 0, got {out!r}")
    return out


def normalize_point3(point: Any, *, field_name: str = "point") -> Point3D:
    """Validate and freeze an arbitrary 3-component coordinate into an immutable Point3D."""
    if isinstance(point, (str, bytes, Mapping)):
        raise ValueError(f"{field_name} must be a 3-element numeric sequence")
    try:
        items = tuple(point)
    except TypeError as exc:
        raise ValueError(f"{field_name} must be a 3-element numeric sequence") from exc
    if len(items) != 3:
        raise ValueError(f"{field_name} must have exactly 3 coordinates, got {len(items)}")
    return (
        normalize_finite_float(items[0], field_name=f"{field_name}[0]"),
        normalize_finite_float(items[1], field_name=f"{field_name}[1]"),
        normalize_finite_float(items[2], field_name=f"{field_name}[2]"),
    )


def normalize_point3_tuple(points: Iterable[Any], *, field_name: str = "points") -> tuple[Point3D, ...]:
    return tuple(
        normalize_point3(pt, field_name=f"{field_name}[{idx}]")
        for idx, pt in enumerate(points)
    )


def normalize_unit_vector3(vector: Any, *, field_name: str = "normal_xyz") -> Point3D:
    x, y, z = normalize_point3(vector, field_name=field_name)
    mag = math.sqrt(x * x + y * y + z * z)
    if mag <= 1e-12:
        raise ValueError(f"{field_name} must be non-zero")
    return (
        normalize_finite_float(x / mag, field_name=f"{field_name}[0]"),
        normalize_finite_float(y / mag, field_name=f"{field_name}[1]"),
        normalize_finite_float(z / mag, field_name=f"{field_name}[2]"),
    )


def has_nonzero_z(point: Point3D, *, tolerance: float = DEFAULT_NONZERO_Z_TOLERANCE) -> bool:
    tol = normalize_finite_float(tolerance, field_name="tolerance")
    if tol < 0.0:
        raise ValueError("tolerance must be >= 0")
    z = normalize_finite_float(point[2], field_name="point[2]")
    return abs(z) > tol


def _freeze_str_mapping(mapping: Mapping[str, str] | None, *, field_name: str) -> Mapping[str, str]:
    if mapping is None:
        return MappingProxyType({})
    cleaned: dict[str, str] = {}
    for k in sorted(mapping.keys()):
        if not isinstance(k, str) or not isinstance(mapping[k], str):
            raise ValueError(f"{field_name} keys and values must be strings")
        cleaned[k] = mapping[k]
    return MappingProxyType(cleaned)


def _freeze_int_counts(mapping: Mapping[str, int] | None, *, field_name: str) -> Mapping[str, int]:
    if mapping is None:
        return MappingProxyType({})
    cleaned: dict[str, int] = {}
    for k in sorted(mapping.keys()):
        val = mapping[k]
        if not isinstance(k, str) or isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"{field_name} must map str -> non-negative int")
        cleaned[k] = val
    return MappingProxyType(cleaned)


def derive_primitive_id(
    *,
    file_sha256: str | None,
    insert_handle_path: tuple[str, ...],
    minsert_grid_index: tuple[int, int] | None,
    entity_handle: str | None,
    entity_type: str,
    source_order_index: int,
) -> str:
    """Derive deterministic cross-run primitive identifier (prim_<16hex>)."""
    if isinstance(source_order_index, bool) or not isinstance(source_order_index, int) or source_order_index < 0:
        raise ValueError("source_order_index must be a non-negative integer")
    payload = {
        "file_sha256": file_sha256,
        "insert_handle_path": list(insert_handle_path),
        "minsert_grid_index": list(minsert_grid_index) if minsert_grid_index is not None else None,
        "entity_handle": entity_handle,
        "entity_type": entity_type,
        "source_order_index": source_order_index,
    }
    return f"prim_{sha256_hex(canonicalize_jcs(payload))[:16]}"


def build_aggregated_diagnostic(
    *,
    code: str,
    severity: DxfDiagnosticSeverity,
    message: str,
    entity_type_or_category: str,
    count: int,
    sample_handles: Iterable[str],
    max_sample_handles: int = DEFAULT_MAX_SAMPLE_HANDLES_PER_DIAGNOSTIC,
    category_key: Literal["entity_type", "category"] = "entity_type",
    extra_details: Mapping[str, Any] | None = None,
) -> DxfDiagnostic:
    """Build a bounded, deterministic aggregated diagnostic for repetitive conditions."""
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ValueError("Aggregated diagnostic count must be > 0")
    if isinstance(max_sample_handles, bool) or not isinstance(max_sample_handles, int) or max_sample_handles <= 0:
        raise ValueError("max_sample_handles must be > 0")

    unique_handles = sorted({str(h) for h in sample_handles if isinstance(h, str) and h})
    bounded_handles = unique_handles[:max_sample_handles]
    truncated = count > len(bounded_handles) or len(unique_handles) > max_sample_handles

    details: dict[str, Any] = {
        category_key: entity_type_or_category,
        "count": count,
        "sample_handles": bounded_handles,
        "truncated": truncated,
    }
    if extra_details:
        for k, v in extra_details.items():
            if k not in details:
                details[k] = v

    return DxfDiagnostic(
        code=code,
        severity=severity,
        message=message,
        details=details,
    )


@dataclass(frozen=True, slots=True)
class DxfGeometryExtractionConfig:
    inspection_config: DxfInspectionConfig = field(default_factory=DxfInspectionConfig)
    confirmed_unit_override: ConfirmedUnitLabel | None = None
    unit_override_source: str | None = None
    require_confirmed_units: bool = False
    require_metric_scale: bool = False
    max_block_depth: int = DEFAULT_MAX_BLOCK_DEPTH
    max_expanded_entities: int = DEFAULT_MAX_EXPANDED_ENTITIES
    max_minsert_instances: int = DEFAULT_MAX_MINSERT_INSTANCES
    max_polyline_vertices: int = DEFAULT_MAX_POLYLINE_VERTICES
    max_segments_per_curve: int = DEFAULT_MAX_SEGMENTS_PER_CURVE
    min_segments_per_circle: int = DEFAULT_MIN_SEGMENTS_PER_CIRCLE
    max_total_tessellated_points: int = DEFAULT_MAX_TOTAL_TESSELLATED_POINTS
    max_chord_error_m: float = DEFAULT_MAX_CHORD_ERROR_M
    tessellation_tolerance_drawing_units: float | None = None
    tessellation_mode: TessellationMode = "analytic_only"
    fail_on_tessellation_cap: bool = True
    max_sample_handles_per_diagnostic: int = DEFAULT_MAX_SAMPLE_HANDLES_PER_DIAGNOSTIC
    max_unsupported_entity_records: int = DEFAULT_MAX_UNSUPPORTED_ENTITY_RECORDS
    nonzero_z_tolerance: float = DEFAULT_NONZERO_Z_TOLERANCE
    include_paperspace: bool = False
    max_processing_seconds: float = DEFAULT_MAX_PROCESSING_SECONDS

    def __post_init__(self) -> None:
        if self.confirmed_unit_override is not None:
            if self.confirmed_unit_override not in CONFIRMED_UNIT_SCALES_TO_METERS:
                raise ValueError(f"Unsupported confirmed_unit_override: {self.confirmed_unit_override!r}")
            if not isinstance(self.unit_override_source, str) or not self.unit_override_source.strip():
                raise ValueError("unit_override_source must be a non-empty string when confirmed_unit_override is set")
        if self.tessellation_mode != "analytic_only":
            raise ValueError(
                f"Unsupported tessellation_mode: {self.tessellation_mode!r}; only 'analytic_only' is supported"
            )
        if not isinstance(self.include_paperspace, bool):
            raise ValueError(f"include_paperspace must be a bool, got {type(self.include_paperspace).__name__}")
        if self.include_paperspace:
            raise ValueError("Unsupported configuration: include_paperspace=True is not supported")
        for int_name in (
            "max_block_depth",
            "max_expanded_entities",
            "max_minsert_instances",
            "max_polyline_vertices",
            "max_segments_per_curve",
            "min_segments_per_circle",
            "max_total_tessellated_points",
            "max_sample_handles_per_diagnostic",
            "max_unsupported_entity_records",
        ):
            val = getattr(self, int_name)
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ValueError(f"{int_name} must be a positive integer")
        if self.min_segments_per_circle > self.max_segments_per_curve:
            raise ValueError("min_segments_per_circle cannot exceed max_segments_per_curve")
        object.__setattr__(
            self,
            "max_chord_error_m",
            normalize_positive_float(self.max_chord_error_m, field_name="max_chord_error_m"),
        )
        if self.tessellation_tolerance_drawing_units is not None:
            object.__setattr__(
                self,
                "tessellation_tolerance_drawing_units",
                normalize_positive_float(
                    self.tessellation_tolerance_drawing_units,
                    field_name="tessellation_tolerance_drawing_units",
                ),
            )
        nz_tol = normalize_finite_float(self.nonzero_z_tolerance, field_name="nonzero_z_tolerance")
        if nz_tol < 0.0:
            raise ValueError("nonzero_z_tolerance must be >= 0")
        object.__setattr__(self, "nonzero_z_tolerance", nz_tol)
        object.__setattr__(
            self,
            "max_processing_seconds",
            normalize_positive_float(self.max_processing_seconds, field_name="max_processing_seconds"),
        )


@dataclass(frozen=True, slots=True)
class DxfExtractionUnits:
    detected_unit_label: DxfDetectedUnitLabel
    unit_status: DxfUnitStatus
    confirmed_unit_label: ConfirmedUnitLabel | None
    confirmed_unit_override: ConfirmedUnitLabel | None
    unit_override_source: str | None
    scale_factor_to_meters: float | None
    scale_applied: bool
    coordinate_unit: CoordinateUnit
    unit_confirmation_required: bool
    units_confirmed: bool

    def __post_init__(self) -> None:
        if self.confirmed_unit_override is not None:
            if self.confirmed_unit_override not in CONFIRMED_UNIT_SCALES_TO_METERS:
                raise ValueError(f"Invalid confirmed_unit_override: {self.confirmed_unit_override!r}")
            if not isinstance(self.unit_override_source, str) or not self.unit_override_source.strip():
                raise ValueError("unit_override_source must be recorded when confirmed_unit_override is set")
        if self.confirmed_unit_label is not None and self.confirmed_unit_label not in CONFIRMED_UNIT_SCALES_TO_METERS:
            raise ValueError(f"Invalid confirmed_unit_label: {self.confirmed_unit_label!r}")
        if self.scale_factor_to_meters is not None:
            object.__setattr__(
                self,
                "scale_factor_to_meters",
                normalize_positive_float(self.scale_factor_to_meters, field_name="scale_factor_to_meters"),
            )
        if not self.units_confirmed:
            if self.scale_applied:
                raise ValueError("scale_applied cannot be True when units_confirmed is False")
            if self.coordinate_unit != "drawing_units":
                raise ValueError("coordinate_unit must remain 'drawing_units' when units_confirmed is False")
        else:
            if not self.scale_applied:
                raise ValueError("scale_applied must be True when units_confirmed is True")
            if self.coordinate_unit != "meters":
                raise ValueError("coordinate_unit must be 'meters' when units_confirmed is True")
            if self.scale_factor_to_meters is None:
                raise ValueError("scale_factor_to_meters must be present when units_confirmed is True")

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected_unit_label": self.detected_unit_label,
            "unit_status": self.unit_status,
            "confirmed_unit_label": self.confirmed_unit_label,
            "confirmed_unit_override": self.confirmed_unit_override,
            "unit_override_source": self.unit_override_source,
            "scale_factor_to_meters": self.scale_factor_to_meters,
            "scale_applied": self.scale_applied,
            "coordinate_unit": self.coordinate_unit,
            "unit_confirmation_required": self.unit_confirmation_required,
            "units_confirmed": self.units_confirmed,
        }


def resolve_extraction_units(
    unit_info: DxfUnitInfo,
    *,
    confirmed_unit_override: ConfirmedUnitLabel | None = None,
    unit_override_source: str | None = None,
) -> DxfExtractionUnits:
    """Resolve strict P2.2 unit normalization policy from P2.1 DxfUnitInfo."""
    if confirmed_unit_override is not None:
        if confirmed_unit_override not in CONFIRMED_UNIT_SCALES_TO_METERS:
            raise ValueError(f"Unsupported confirmed_unit_override: {confirmed_unit_override!r}")
        if not isinstance(unit_override_source, str) or not unit_override_source.strip():
            raise ValueError("unit_override_source is required when confirmed_unit_override is provided")
        return DxfExtractionUnits(
            detected_unit_label=unit_info.detected_unit_label,
            unit_status=unit_info.unit_status,
            confirmed_unit_label=confirmed_unit_override,
            confirmed_unit_override=confirmed_unit_override,
            unit_override_source=unit_override_source.strip(),
            scale_factor_to_meters=CONFIRMED_UNIT_SCALES_TO_METERS[confirmed_unit_override],
            scale_applied=True,
            coordinate_unit="meters",
            unit_confirmation_required=False,
            units_confirmed=True,
        )

    # Automatic conversion is strictly limited to known_metric (mm, cm, m).
    if unit_info.unit_status == "known_metric" and unit_info.detected_unit_label in ("mm", "cm", "m"):
        metric_label: ConfirmedUnitLabel = unit_info.detected_unit_label  # type: ignore[assignment]
        return DxfExtractionUnits(
            detected_unit_label=unit_info.detected_unit_label,
            unit_status=unit_info.unit_status,
            confirmed_unit_label=metric_label,
            confirmed_unit_override=None,
            unit_override_source=None,
            scale_factor_to_meters=CONFIRMED_UNIT_SCALES_TO_METERS[metric_label],
            scale_applied=True,
            coordinate_unit="meters",
            unit_confirmation_required=False,
            units_confirmed=True,
        )

    # Unconfirmed imperial (inches/feet), unitless, missing, and unsupported NEVER silently become meters.
    return DxfExtractionUnits(
        detected_unit_label=unit_info.detected_unit_label,
        unit_status=unit_info.unit_status,
        confirmed_unit_label=None,
        confirmed_unit_override=None,
        unit_override_source=None,
        scale_factor_to_meters=unit_info.scale_factor_to_meters,
        scale_applied=False,
        coordinate_unit="drawing_units",
        unit_confirmation_required=True,
        units_confirmed=False,
    )


@dataclass(frozen=True, slots=True)
class TransformSummary:
    is_identity: bool
    has_non_uniform_scale: bool
    is_mirrored: bool
    matrix44_row_major: tuple[float, ...] = (
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    )

    def __post_init__(self) -> None:
        raw = tuple(self.matrix44_row_major)
        if len(raw) != 16:
            raise ValueError(f"matrix44_row_major must contain 16 entries, got {len(raw)}")
        normalized = tuple(
            normalize_finite_float(v, field_name=f"matrix44_row_major[{idx}]")
            for idx, v in enumerate(raw)
        )
        object.__setattr__(self, "matrix44_row_major", normalized)

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_identity": self.is_identity,
            "has_non_uniform_scale": self.has_non_uniform_scale,
            "is_mirrored": self.is_mirrored,
            "matrix44_row_major": list(self.matrix44_row_major),
        }


@dataclass(frozen=True, slots=True)
class PrimitiveProvenance:
    primitive_id: str
    entity_handle: str | None
    entity_type: str
    source_layer: str
    resolved_layer: str
    root_block_name: str | None = None
    block_path: tuple[str, ...] = ()
    insert_handle_path: tuple[str, ...] = ()
    minsert_grid_index: tuple[int, int] | None = None
    transform_summary: TransformSummary = field(
        default_factory=lambda: TransformSummary(
            is_identity=True,
            has_non_uniform_scale=False,
            is_mirrored=False,
        )
    )
    attribs: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    source_units: str = "unitless"
    extrusion_xyz: Point3D = (0.0, 0.0, 1.0)
    diagnostic_codes: tuple[str, ...] = ()
    is_visible: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.primitive_id, str) or not self.primitive_id:
            raise ValueError("primitive_id must be a non-empty string")
        if not isinstance(self.entity_type, str) or not self.entity_type:
            raise ValueError("entity_type must be a non-empty string")
        if not isinstance(self.is_visible, bool):
            raise ValueError(f"is_visible must be a bool, got {type(self.is_visible).__name__}")
        object.__setattr__(self, "block_path", tuple(self.block_path))
        object.__setattr__(self, "insert_handle_path", tuple(self.insert_handle_path))
        if self.minsert_grid_index is not None:
            r, c = self.minsert_grid_index
            if isinstance(r, bool) or isinstance(c, bool) or not isinstance(r, int) or not isinstance(c, int):
                raise ValueError("minsert_grid_index must be (int, int)")
            if r < 0 or c < 0:
                raise ValueError("minsert_grid_index entries must be >= 0")
            object.__setattr__(self, "minsert_grid_index", (r, c))
        object.__setattr__(self, "attribs", _freeze_str_mapping(self.attribs, field_name="attribs"))
        object.__setattr__(self, "extrusion_xyz", normalize_unit_vector3(self.extrusion_xyz, field_name="extrusion_xyz"))
        object.__setattr__(self, "diagnostic_codes", tuple(self.diagnostic_codes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "primitive_id": self.primitive_id,
            "entity_handle": self.entity_handle,
            "entity_type": self.entity_type,
            "source_layer": self.source_layer,
            "resolved_layer": self.resolved_layer,
            "root_block_name": self.root_block_name,
            "block_path": list(self.block_path),
            "insert_handle_path": list(self.insert_handle_path),
            "minsert_grid_index": list(self.minsert_grid_index) if self.minsert_grid_index is not None else None,
            "transform_summary": self.transform_summary.to_dict(),
            "attribs": {k: self.attribs[k] for k in sorted(self.attribs)},
            "source_units": self.source_units,
            "extrusion_xyz": list(self.extrusion_xyz),
            "diagnostic_codes": list(self.diagnostic_codes),
            "is_visible": self.is_visible,
        }


@dataclass(frozen=True, slots=True)
class PolylineLineSegment:
    start_xyz: Point3D
    end_xyz: Point3D
    kind: Literal["line"] = "line"

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_xyz", normalize_point3(self.start_xyz, field_name="start_xyz"))
        object.__setattr__(self, "end_xyz", normalize_point3(self.end_xyz, field_name="end_xyz"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "start_xyz": list(self.start_xyz),
            "end_xyz": list(self.end_xyz),
        }


@dataclass(frozen=True, slots=True)
class PolylineArcSegment:
    start_xyz: Point3D
    end_xyz: Point3D
    center_xyz: Point3D
    radius: float
    normal_xyz: Point3D
    sweep_angle_deg: float
    is_ccw: bool
    bulge_source: float
    approximated_points_xyz: tuple[Point3D, ...] | None = None
    kind: Literal["arc"] = "arc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_xyz", normalize_point3(self.start_xyz, field_name="start_xyz"))
        object.__setattr__(self, "end_xyz", normalize_point3(self.end_xyz, field_name="end_xyz"))
        object.__setattr__(self, "center_xyz", normalize_point3(self.center_xyz, field_name="center_xyz"))
        object.__setattr__(self, "radius", normalize_positive_float(self.radius, field_name="radius"))
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        object.__setattr__(
            self,
            "sweep_angle_deg",
            normalize_positive_float(self.sweep_angle_deg, field_name="sweep_angle_deg"),
        )
        object.__setattr__(self, "bulge_source", normalize_finite_float(self.bulge_source, field_name="bulge_source"))
        if abs(self.bulge_source) <= 1e-12:
            raise ValueError("PolylineArcSegment bulge_source must be non-zero")
        if self.approximated_points_xyz is not None:
            object.__setattr__(
                self,
                "approximated_points_xyz",
                normalize_point3_tuple(self.approximated_points_xyz, field_name="approximated_points_xyz"),
            )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "start_xyz": list(self.start_xyz),
            "end_xyz": list(self.end_xyz),
            "center_xyz": list(self.center_xyz),
            "radius": self.radius,
            "normal_xyz": list(self.normal_xyz),
            "sweep_angle_deg": self.sweep_angle_deg,
            "is_ccw": self.is_ccw,
            "bulge_source": self.bulge_source,
        }
        if self.approximated_points_xyz is not None:
            out["approximated_points_xyz"] = [list(pt) for pt in self.approximated_points_xyz]
        return out


@dataclass(frozen=True, slots=True)
class PolylineEllipticalArcSegment:
    start_xyz: Point3D
    end_xyz: Point3D
    center_xyz: Point3D
    major_axis_xyz: Point3D
    minor_axis_xyz: Point3D
    ratio: float
    start_param: float
    end_param: float
    normal_xyz: Point3D
    bulge_source: float
    approximated_points_xyz: tuple[Point3D, ...] | None = None
    kind: Literal["elliptical_arc"] = "elliptical_arc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_xyz", normalize_point3(self.start_xyz, field_name="start_xyz"))
        object.__setattr__(self, "end_xyz", normalize_point3(self.end_xyz, field_name="end_xyz"))
        object.__setattr__(self, "center_xyz", normalize_point3(self.center_xyz, field_name="center_xyz"))
        object.__setattr__(self, "major_axis_xyz", normalize_point3(self.major_axis_xyz, field_name="major_axis_xyz"))
        object.__setattr__(self, "minor_axis_xyz", normalize_point3(self.minor_axis_xyz, field_name="minor_axis_xyz"))
        ratio_val = normalize_positive_float(self.ratio, field_name="ratio")
        if ratio_val > 1.0 + 1e-9:
            raise ValueError(f"Ellipse ratio must be <= 1.0, got {ratio_val!r}")
        object.__setattr__(self, "ratio", min(1.0, ratio_val))
        object.__setattr__(self, "start_param", normalize_finite_float(self.start_param, field_name="start_param"))
        object.__setattr__(self, "end_param", normalize_finite_float(self.end_param, field_name="end_param"))
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        object.__setattr__(self, "bulge_source", normalize_finite_float(self.bulge_source, field_name="bulge_source"))
        if self.approximated_points_xyz is not None:
            object.__setattr__(
                self,
                "approximated_points_xyz",
                normalize_point3_tuple(self.approximated_points_xyz, field_name="approximated_points_xyz"),
            )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "start_xyz": list(self.start_xyz),
            "end_xyz": list(self.end_xyz),
            "center_xyz": list(self.center_xyz),
            "major_axis_xyz": list(self.major_axis_xyz),
            "minor_axis_xyz": list(self.minor_axis_xyz),
            "ratio": self.ratio,
            "start_param": self.start_param,
            "end_param": self.end_param,
            "normal_xyz": list(self.normal_xyz),
            "bulge_source": self.bulge_source,
        }
        if self.approximated_points_xyz is not None:
            out["approximated_points_xyz"] = [list(pt) for pt in self.approximated_points_xyz]
        return out


PolylineSegment = PolylineLineSegment | PolylineArcSegment | PolylineEllipticalArcSegment


@dataclass(frozen=True, slots=True)
class ExtractedLinePrimitive:
    start_xyz: Point3D
    end_xyz: Point3D
    provenance: PrimitiveProvenance
    length: float | None = None
    kind: Literal["line"] = "line"

    def __post_init__(self) -> None:
        s = normalize_point3(self.start_xyz, field_name="start_xyz")
        e = normalize_point3(self.end_xyz, field_name="end_xyz")
        object.__setattr__(self, "start_xyz", s)
        object.__setattr__(self, "end_xyz", e)
        computed = math.sqrt((e[0] - s[0]) ** 2 + (e[1] - s[1]) ** 2 + (e[2] - s[2]) ** 2)
        if self.length is None:
            object.__setattr__(self, "length", normalize_finite_float(computed, field_name="length"))
        else:
            len_val = normalize_finite_float(self.length, field_name="length")
            if len_val < 0.0:
                raise ValueError("line length must be >= 0")
            object.__setattr__(self, "length", len_val)

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "start_xyz": list(self.start_xyz),
            "end_xyz": list(self.end_xyz),
            "length": self.length,
            "provenance": self.provenance.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class ExtractedPolylinePrimitive:
    is_3d: bool
    is_closed: bool
    segments: tuple[PolylineSegment, ...]
    provenance: PrimitiveProvenance
    normal_xyz: Point3D = (0.0, 0.0, 1.0)
    elevation: float | None = None
    has_coincident_endpoints: bool = False
    has_bulges: bool | None = None
    kind: Literal["polyline"] = "polyline"

    def __post_init__(self) -> None:
        segs = tuple(self.segments)
        if not segs:
            raise ValueError("ExtractedPolylinePrimitive must contain at least 1 segment")
        if self.is_3d and any(isinstance(seg, (PolylineArcSegment, PolylineEllipticalArcSegment)) for seg in segs):
            raise ValueError("3D polylines cannot contain bulge arc segments")
        object.__setattr__(self, "segments", segs)
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        if self.elevation is not None:
            object.__setattr__(self, "elevation", normalize_finite_float(self.elevation, field_name="elevation"))
        inferred_bulges = any(isinstance(seg, (PolylineArcSegment, PolylineEllipticalArcSegment)) for seg in segs)
        if self.has_bulges is None:
            object.__setattr__(self, "has_bulges", inferred_bulges)

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "is_3d": self.is_3d,
            "is_closed": self.is_closed,
            "has_bulges": self.has_bulges,
            "has_coincident_endpoints": self.has_coincident_endpoints,
            "normal_xyz": list(self.normal_xyz),
            "segments": [seg.to_dict() for seg in self.segments],
            "provenance": self.provenance.to_dict(),
        }
        if self.elevation is not None:
            out["elevation"] = self.elevation
        return out


@dataclass(frozen=True, slots=True)
class ExtractedArcPrimitive:
    center_xyz: Point3D
    radius: float
    start_angle_deg: float
    end_angle_deg: float
    start_xyz: Point3D
    end_xyz: Point3D
    normal_xyz: Point3D
    ocs_x_axis_xyz: Point3D
    is_ccw: bool
    provenance: PrimitiveProvenance
    approximated_points_xyz: tuple[Point3D, ...] | None = None
    kind: Literal["arc"] = "arc"

    def __post_init__(self) -> None:
        object.__setattr__(self, "center_xyz", normalize_point3(self.center_xyz, field_name="center_xyz"))
        object.__setattr__(self, "radius", normalize_positive_float(self.radius, field_name="radius"))
        object.__setattr__(
            self, "start_angle_deg", normalize_finite_float(self.start_angle_deg, field_name="start_angle_deg")
        )
        object.__setattr__(
            self, "end_angle_deg", normalize_finite_float(self.end_angle_deg, field_name="end_angle_deg")
        )
        object.__setattr__(self, "start_xyz", normalize_point3(self.start_xyz, field_name="start_xyz"))
        object.__setattr__(self, "end_xyz", normalize_point3(self.end_xyz, field_name="end_xyz"))
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        object.__setattr__(
            self, "ocs_x_axis_xyz", normalize_unit_vector3(self.ocs_x_axis_xyz, field_name="ocs_x_axis_xyz")
        )
        if self.approximated_points_xyz is not None:
            object.__setattr__(
                self,
                "approximated_points_xyz",
                normalize_point3_tuple(self.approximated_points_xyz, field_name="approximated_points_xyz"),
            )

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "center_xyz": list(self.center_xyz),
            "radius": self.radius,
            "start_angle_deg": self.start_angle_deg,
            "end_angle_deg": self.end_angle_deg,
            "start_xyz": list(self.start_xyz),
            "end_xyz": list(self.end_xyz),
            "normal_xyz": list(self.normal_xyz),
            "ocs_x_axis_xyz": list(self.ocs_x_axis_xyz),
            "is_ccw": self.is_ccw,
            "provenance": self.provenance.to_dict(),
        }
        if self.approximated_points_xyz is not None:
            out["approximated_points_xyz"] = [list(pt) for pt in self.approximated_points_xyz]
        return out


@dataclass(frozen=True, slots=True)
class ExtractedCirclePrimitive:
    center_xyz: Point3D
    radius: float
    normal_xyz: Point3D
    provenance: PrimitiveProvenance
    approximated_points_xyz: tuple[Point3D, ...] | None = None
    kind: Literal["circle"] = "circle"

    def __post_init__(self) -> None:
        object.__setattr__(self, "center_xyz", normalize_point3(self.center_xyz, field_name="center_xyz"))
        object.__setattr__(self, "radius", normalize_positive_float(self.radius, field_name="radius"))
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        if self.approximated_points_xyz is not None:
            object.__setattr__(
                self,
                "approximated_points_xyz",
                normalize_point3_tuple(self.approximated_points_xyz, field_name="approximated_points_xyz"),
            )

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "center_xyz": list(self.center_xyz),
            "radius": self.radius,
            "normal_xyz": list(self.normal_xyz),
            "provenance": self.provenance.to_dict(),
        }
        if self.approximated_points_xyz is not None:
            out["approximated_points_xyz"] = [list(pt) for pt in self.approximated_points_xyz]
        return out


@dataclass(frozen=True, slots=True)
class ExtractedEllipsePrimitive:
    center_xyz: Point3D
    major_axis_xyz: Point3D
    minor_axis_xyz: Point3D
    ratio: float
    start_param: float
    end_param: float
    normal_xyz: Point3D
    is_full_ellipse: bool
    provenance: PrimitiveProvenance
    start_xyz: Point3D | None = None
    end_xyz: Point3D | None = None
    approximated_points_xyz: tuple[Point3D, ...] | None = None
    kind: Literal["ellipse"] = "ellipse"

    def __post_init__(self) -> None:
        object.__setattr__(self, "center_xyz", normalize_point3(self.center_xyz, field_name="center_xyz"))
        maj = normalize_point3(self.major_axis_xyz, field_name="major_axis_xyz")
        if math.sqrt(maj[0] ** 2 + maj[1] ** 2 + maj[2] ** 2) <= 1e-12:
            raise ValueError("major_axis_xyz must be non-zero")
        object.__setattr__(self, "major_axis_xyz", maj)
        object.__setattr__(self, "minor_axis_xyz", normalize_point3(self.minor_axis_xyz, field_name="minor_axis_xyz"))
        ratio_val = normalize_positive_float(self.ratio, field_name="ratio")
        if ratio_val > 1.0 + 1e-9:
            raise ValueError(f"Ellipse ratio must be <= 1.0, got {ratio_val!r}")
        object.__setattr__(self, "ratio", min(1.0, ratio_val))
        object.__setattr__(self, "start_param", normalize_finite_float(self.start_param, field_name="start_param"))
        object.__setattr__(self, "end_param", normalize_finite_float(self.end_param, field_name="end_param"))
        object.__setattr__(self, "normal_xyz", normalize_unit_vector3(self.normal_xyz, field_name="normal_xyz"))
        if self.start_xyz is not None:
            object.__setattr__(self, "start_xyz", normalize_point3(self.start_xyz, field_name="start_xyz"))
        if self.end_xyz is not None:
            object.__setattr__(self, "end_xyz", normalize_point3(self.end_xyz, field_name="end_xyz"))
        if self.approximated_points_xyz is not None:
            object.__setattr__(
                self,
                "approximated_points_xyz",
                normalize_point3_tuple(self.approximated_points_xyz, field_name="approximated_points_xyz"),
            )

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "center_xyz": list(self.center_xyz),
            "major_axis_xyz": list(self.major_axis_xyz),
            "minor_axis_xyz": list(self.minor_axis_xyz),
            "ratio": self.ratio,
            "start_param": self.start_param,
            "end_param": self.end_param,
            "normal_xyz": list(self.normal_xyz),
            "is_full_ellipse": self.is_full_ellipse,
            "provenance": self.provenance.to_dict(),
        }
        if self.start_xyz is not None:
            out["start_xyz"] = list(self.start_xyz)
        if self.end_xyz is not None:
            out["end_xyz"] = list(self.end_xyz)
        if self.approximated_points_xyz is not None:
            out["approximated_points_xyz"] = [list(pt) for pt in self.approximated_points_xyz]
        return out


@dataclass(frozen=True, slots=True)
class ExtractedPointPrimitive:
    position_xyz: Point3D
    provenance: PrimitiveProvenance
    kind: Literal["point"] = "point"

    def __post_init__(self) -> None:
        object.__setattr__(self, "position_xyz", normalize_point3(self.position_xyz, field_name="position_xyz"))

    @property
    def primitive_id(self) -> str:
        return self.provenance.primitive_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "primitive_id": self.provenance.primitive_id,
            "kind": self.kind,
            "position_xyz": list(self.position_xyz),
            "provenance": self.provenance.to_dict(),
        }


ExtractedPrimitive = (
    ExtractedLinePrimitive
    | ExtractedPolylinePrimitive
    | ExtractedArcPrimitive
    | ExtractedCirclePrimitive
    | ExtractedEllipsePrimitive
    | ExtractedPointPrimitive
)


@dataclass(frozen=True, slots=True)
class UnsupportedEntityRecord:
    entity_handle: str | None
    entity_type: str
    category: UnsupportedCategory
    resolved_layer: str
    diagnostic_code: str
    block_path: tuple[str, ...] = ()
    insert_handle_path: tuple[str, ...] = ()
    polyline_mode: str | None = None
    relevant_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "block_path", tuple(self.block_path))
        object.__setattr__(self, "insert_handle_path", tuple(self.insert_handle_path))
        object.__setattr__(self, "relevant_flags", tuple(sorted(set(self.relevant_flags))))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "entity_handle": self.entity_handle,
            "entity_type": self.entity_type,
            "category": self.category,
            "resolved_layer": self.resolved_layer,
            "block_path": list(self.block_path),
            "insert_handle_path": list(self.insert_handle_path),
            "diagnostic_code": self.diagnostic_code,
        }
        if self.polyline_mode is not None:
            out["polyline_mode"] = self.polyline_mode
        if self.relevant_flags:
            out["relevant_flags"] = list(self.relevant_flags)
        return out


@dataclass(frozen=True, slots=True)
class DxfExtractionStatistics:
    source_modelspace_entities: int = 0
    total_expanded_entities: int = 0
    extracted_primitive_count: int = 0
    counts_by_primitive_kind: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    counts_by_source_entity_type: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    max_block_depth_reached: int = 0
    skipped_annotation_counts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    unextracted_geometry_counts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    suspicious_entity_counts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    skipped_xref_blocks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for int_name in (
            "source_modelspace_entities",
            "total_expanded_entities",
            "extracted_primitive_count",
            "max_block_depth_reached",
        ):
            val = getattr(self, int_name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"{int_name} must be a non-negative integer")
        for map_name in (
            "counts_by_primitive_kind",
            "counts_by_source_entity_type",
            "skipped_annotation_counts",
            "unextracted_geometry_counts",
            "suspicious_entity_counts",
        ):
            object.__setattr__(
                self,
                map_name,
                _freeze_int_counts(getattr(self, map_name), field_name=map_name),
            )
        object.__setattr__(self, "skipped_xref_blocks", tuple(sorted(set(self.skipped_xref_blocks))))

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_modelspace_entities": self.source_modelspace_entities,
            "total_expanded_entities": self.total_expanded_entities,
            "extracted_primitive_count": self.extracted_primitive_count,
            "counts_by_primitive_kind": dict(self.counts_by_primitive_kind),
            "counts_by_source_entity_type": dict(self.counts_by_source_entity_type),
            "max_block_depth_reached": self.max_block_depth_reached,
            "skipped_annotation_counts": dict(self.skipped_annotation_counts),
            "unextracted_geometry_counts": dict(self.unextracted_geometry_counts),
            "suspicious_entity_counts": dict(self.suspicious_entity_counts),
            "skipped_xref_blocks": list(self.skipped_xref_blocks),
        }


@dataclass(frozen=True, slots=True)
class DxfGeometryExtractionResult:
    status: DxfExtractionStatus
    primary_error_code: str | None
    inspection: DxfInspectionReport
    units: DxfExtractionUnits
    primitives: tuple[ExtractedPrimitive, ...] = ()
    statistics: DxfExtractionStatistics = field(default_factory=DxfExtractionStatistics)
    unsupported_entities: tuple[UnsupportedEntityRecord, ...] = ()
    diagnostics: tuple[DxfDiagnostic, ...] = ()
    schema_tag: str = DXF_GEOMETRY_SCHEMA_TAG

    def __post_init__(self) -> None:
        if self.status not in ("ok", "ok_with_warnings", "rejected"):
            raise ValueError(f"Invalid extraction status: {self.status!r}")
        if self.status == "rejected":
            if not self.primary_error_code:
                raise ValueError("Rejected extraction result requires primary_error_code")
            if self.primitives:
                raise ValueError("Rejected extraction result must fail closed with empty primitives")
        object.__setattr__(self, "primitives", tuple(self.primitives))
        object.__setattr__(self, "unsupported_entities", tuple(self.unsupported_entities))
        object.__setattr__(self, "diagnostics", tuple(sort_diagnostics(list(self.diagnostics))))

    @property
    def ok(self) -> bool:
        return self.status != "rejected"

    @property
    def errors(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "error")

    @property
    def warnings(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "warning")

    @property
    def infos(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "info")

    @property
    def coordinate_convention(self) -> dict[str, str]:
        return {
            "handedness": "right_handed",
            "up_axis": "Z",
            "space": "WCS",
            "coordinate_unit": self.units.coordinate_unit,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_tag": self.schema_tag,
            "status": self.status,
            "primary_error_code": self.primary_error_code,
            "inspection": self.inspection.to_dict(),
            "units": self.units.to_dict(),
            "coordinate_convention": self.coordinate_convention,
            "primitives": [p.to_dict() for p in self.primitives],
            "statistics": self.statistics.to_dict(),
            "unsupported_entities": [rec.to_dict() for rec in self.unsupported_entities],
            "errors": [d.to_dict() for d in self.errors],
            "warnings": [d.to_dict() for d in self.warnings],
            "infos": [d.to_dict() for d in self.infos],
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())
