from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import math
import time
from typing import Any

from designoo_dxf.diagnostics import DxfDiagnostic
from designoo_dxf.extraction_types import (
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
    ExtractedPrimitive,
    PolylineArcSegment,
    PolylineEllipticalArcSegment,
    PolylineLineSegment,
    PolylineSegment,
    PrimitiveProvenance,
    TransformSummary,
    UnsupportedEntityRecord,
    build_aggregated_diagnostic,
    derive_primitive_id,
    has_nonzero_z,
    normalize_finite_float,
    normalize_point3,
    normalize_positive_float,
    resolve_extraction_units,
)
from designoo_dxf.inspector import _load_and_inspect_dxf
from designoo_dxf.transforms import (
    DxfTransformDependencyError,
    TransformedArcGeometry,
    TransformedCircleGeometry,
    TransformedEllipseGeometry,
    _require_ezdxf_math,
    analyze_matrix44,
    canonicalize_plane_normal,
    chain_matrices,
    identity_matrix44,
    ocs_to_wcs_matrix44,
    ocs_to_world_matrix44,
    scale_matrix44,
    transform_arc_from_ocs,
    transform_bulge_segment_from_ocs,
    transform_circle_from_ocs,
    transform_direction,
    transform_ellipse_from_wcs,
    transform_point,
    validate_extrusion,
)
from designoo_dxf.types import (
    SUSPICIOUS_ENTITY_TYPES,
    UNSUPPORTED_GEOMETRY_ENTITY_TYPES,
    DxfInput,
    DxfInspectionReport,
)

SUPPORTED_DIRECT_PRIMITIVE_TYPES: frozenset[str] = frozenset(
    {"LINE", "ARC", "CIRCLE", "ELLIPSE", "POINT", "LWPOLYLINE", "POLYLINE"}
)

ANNOTATION_ENTITY_TYPES: frozenset[str] = frozenset(
    {"TEXT", "MTEXT", "ATTRIB", "ATTDEF", "DIMENSION", "LEADER", "MLEADER"}
)

# Entities deferred outside P2.2 MVP.
DEFERRED_ENTITY_TYPES: frozenset[str] = frozenset(
    {"SPLINE", "HATCH", "SOLID"}
)

_SUSPICIOUS_ENTITY_SET: frozenset[str] = frozenset(SUSPICIOUS_ENTITY_TYPES)
_UNSUPPORTED_GEOMETRY_SET: frozenset[str] = frozenset(UNSUPPORTED_GEOMETRY_ENTITY_TYPES)

_DEGENERATE_LINE_LENGTH_TOL = 1e-9
_SEGMENT_ZERO_LEN_TOL = 1e-12
_BULGE_ZERO_TOL = 1e-12
_BLOCK_FLAG_XREF = 4

# DXF POLYLINE (group 70) and VERTEX (group 70) bit flags for curve/spline fitting.
_POLYLINE_FLAG_CLOSED = 1
_POLYLINE_FLAG_CURVE_FIT = 2
_POLYLINE_FLAG_SPLINE_FIT = 4
_POLYLINE_FLAG_3D = 8
_POLYLINE_FLAG_POLYGON_MESH = 16
_POLYLINE_FLAG_POLYFACE_MESH = 64

_VERTEX_FLAG_EXTRA_CURVE_FIT = 1
_VERTEX_FLAG_CURVE_FIT_TANGENT = 2
_VERTEX_FLAG_SPLINE_CREATED = 8
_VERTEX_FLAG_SPLINE_CONTROL_POINT = 16


class DxfExtractionError(RuntimeError):
    """Exception raised by extract_dxf_geometry*_or_raise on rejection."""

    def __init__(self, result: DxfGeometryExtractionResult) -> None:
        code = result.primary_error_code or "DXF_EXTRACTION_INTERNAL_ERROR"
        msg = result.errors[0].message if result.errors else "DXF geometry extraction rejected"
        super().__init__(f"{code}: {msg}")
        self.result = result


class _MalformedEntityError(ValueError):
    """Internal marker for non-finite or structurally malformed DXF entity fields."""


class _DegenerateEntityError(ValueError):
    """Internal marker for finite but geometrically degenerate DXF entities."""


class _DeferredPolylineError(Exception):
    """Internal marker for curve-fit / spline-fit POLYLINE entities deferred in full."""

    def __init__(self, polyline_mode: str, relevant_flags: tuple[str, ...]) -> None:
        super().__init__(f"Deferred fitted polyline ({polyline_mode})")
        self.polyline_mode = polyline_mode
        self.relevant_flags = relevant_flags


class _UnsupportedPolylineModeError(Exception):
    """Internal marker for polygon-mesh / polyface-mesh / unknown POLYLINE modes."""

    def __init__(self, polyline_mode: str, relevant_flags: tuple[str, ...] = ()) -> None:
        super().__init__(f"Unsupported polyline mode '{polyline_mode}'")
        self.polyline_mode = polyline_mode
        self.relevant_flags = relevant_flags


class _ResourceLimitExceededError(Exception):
    """Internal marker for fail-closed resource cap breaches (e.g., max_polyline_vertices)."""

    def __init__(self, code: str, message: str, details: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details)


class _FatalExtractionError(Exception):
    """Internal marker for fail-closed fatal errors (circular block ref, block depth exceeded)."""

    def __init__(self, code: str, message: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details) if details else {}


@dataclass(frozen=True, slots=True)
class _TraversalContext:
    resolved_parent_layer: str | None = None
    root_block_name: str | None = None
    block_path: tuple[str, ...] = ()
    insert_handle_path: tuple[str, ...] = ()
    minsert_grid_index: tuple[int, int] | None = None
    attribs: Mapping[str, str] = field(default_factory=dict)
    active_block_stack_upper: tuple[str, ...] = ()
    depth: int = 0
    parent_is_visible: bool = True


class _BoundedHandleBucket:
    """Bounded deterministic accumulator keeping total count and smallest unique handles."""

    def __init__(self, max_handles: int) -> None:
        self.count = 0
        self._max_handles = max_handles
        self._handles: list[str] = []
        self._handle_set: set[str] = set()

    def add(self, handle: str | None) -> None:
        self.count += 1
        if not isinstance(handle, str) or not handle or handle in self._handle_set:
            return
        if len(self._handles) < self._max_handles:
            bisect.insort(self._handles, handle)
            self._handle_set.add(handle)
        elif handle < self._handles[-1]:
            removed = self._handles.pop()
            self._handle_set.remove(removed)
            bisect.insort(self._handles, handle)
            self._handle_set.add(handle)

    @property
    def sample_handles(self) -> tuple[str, ...]:
        return tuple(self._handles)


def _rejected_result(
    *,
    code: str,
    message: str,
    inspection: DxfInspectionReport,
    units: DxfExtractionUnits,
    source_modelspace_entities: int = 0,
    total_expanded_entities: int = 0,
    details: Mapping[str, Any] | None = None,
    prior_diagnostics: Iterable[DxfDiagnostic] = (),
) -> DxfGeometryExtractionResult:
    diag = DxfDiagnostic(
        code=code,
        severity="error",
        message=message,
        details=dict(details) if details else {},
    )
    all_diags = list(prior_diagnostics)
    all_diags.append(diag)
    return DxfGeometryExtractionResult(
        status="rejected",
        primary_error_code=code,
        inspection=inspection,
        units=units,
        primitives=(),
        statistics=DxfExtractionStatistics(
            source_modelspace_entities=source_modelspace_entities,
            total_expanded_entities=total_expanded_entities,
            extracted_primitive_count=0,
        ),
        unsupported_entities=(),
        diagnostics=tuple(all_diags),
    )


def _read_dxf_attr(dxf: Any, name: str, *, required: bool = True, default: Any = None) -> Any:
    try:
        val = getattr(dxf, name)
    except Exception as exc:
        if required:
            raise _MalformedEntityError(f"Missing or unreadable DXF attribute '{name}'") from exc
        return default
    if val is None:
        if required:
            raise _MalformedEntityError(f"Missing required DXF attribute '{name}'")
        return default
    return val


def _extract_handle(entity: Any) -> str | None:
    dxf = getattr(entity, "dxf", None)
    if dxf is None:
        return None
    try:
        raw = getattr(dxf, "handle", None)
    except Exception:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned if cleaned else None
    return None


def _extract_layer(entity: Any) -> str:
    dxf = getattr(entity, "dxf", None)
    if dxf is None:
        return "0"
    try:
        raw = getattr(dxf, "layer", "0")
    except Exception:
        return "0"
    if raw is None:
        return "0"
    text = str(raw)
    return text if text else "0"


def _validate_runtime_extraction_config(cfg: Any) -> None:
    tess_mode = getattr(cfg, "tessellation_mode", None)
    if tess_mode != "analytic_only":
        raise ValueError(
            f"Unsupported tessellation_mode: {tess_mode!r}; only 'analytic_only' is supported"
        )
    include_paperspace = getattr(cfg, "include_paperspace", False)
    if not isinstance(include_paperspace, bool):
        raise ValueError(f"include_paperspace must be a bool, got {type(include_paperspace).__name__}")
    if include_paperspace:
        raise ValueError("Unsupported configuration: include_paperspace=True is not supported")


def _build_layer_visibility_lookup(
    inspection: DxfInspectionReport,
) -> tuple[dict[str, bool], dict[str, bool]]:
    exact: dict[str, bool] = {}
    upper: dict[str, bool] = {}
    for layer in inspection.layers:
        visible = bool(layer.is_on) and (not bool(layer.is_frozen))
        exact[layer.name] = visible
        upper[layer.name.upper()] = visible
    return exact, upper


def _is_layer_visible(
    layer_name: str,
    exact_map: Mapping[str, bool],
    upper_map: Mapping[str, bool],
) -> bool:
    if layer_name in exact_map:
        return exact_map[layer_name]
    upper_name = layer_name.upper()
    if upper_name in upper_map:
        return upper_map[upper_name]
    return True


def _is_entity_invisible(dxf: Any) -> bool:
    raw = _read_dxf_attr(dxf, "invisible", required=False, default=0)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        return raw != 0
    raise _MalformedEntityError("DXF attribute 'invisible' must be an integer flag (0 or 1)")


def _read_point3_field(dxf: Any, name: str) -> tuple[float, float, float]:
    raw = _read_dxf_attr(dxf, name, required=True)
    try:
        return normalize_point3(raw, field_name=name)
    except ValueError as exc:
        raise _MalformedEntityError(str(exc)) from exc


def _read_extrusion_field(dxf: Any) -> tuple[float, float, float]:
    raw = _read_dxf_attr(dxf, "extrusion", required=False, default=(0.0, 0.0, 1.0))
    try:
        _ = normalize_point3(raw, field_name="extrusion")
    except ValueError as exc:
        raise _MalformedEntityError(str(exc)) from exc
    try:
        return validate_extrusion(raw)
    except ValueError as exc:
        raise _DegenerateEntityError(str(exc)) from exc


def _read_finite_float_field(dxf: Any, name: str, *, required: bool = True, default: float | None = None) -> float:
    raw = _read_dxf_attr(dxf, name, required=required, default=default)
    try:
        return normalize_finite_float(raw, field_name=name)
    except ValueError as exc:
        raise _MalformedEntityError(str(exc)) from exc


def _read_positive_float_field(dxf: Any, name: str, *, max_value: float | None = None) -> float:
    val = _read_finite_float_field(dxf, name, required=True)
    if val <= 0.0:
        raise _DegenerateEntityError(f"{name} must be > 0, got {val!r}")
    if max_value is not None and val > max_value:
        raise _DegenerateEntityError(f"{name} must be <= {max_value}, got {val!r}")
    return val


def _extract_nonzero_z_points(primitive: ExtractedPrimitive) -> tuple[tuple[float, float, float], ...]:
    if isinstance(primitive, ExtractedLinePrimitive):
        return (primitive.start_xyz, primitive.end_xyz)
    if isinstance(primitive, ExtractedPointPrimitive):
        return (primitive.position_xyz,)
    if isinstance(primitive, ExtractedArcPrimitive):
        return (primitive.center_xyz, primitive.start_xyz, primitive.end_xyz)
    if isinstance(primitive, ExtractedCirclePrimitive):
        cx, cy, cz = primitive.center_xyz
        nz = primitive.normal_xyz[2]
        z_reach = primitive.radius * math.sqrt(max(0.0, 1.0 - nz * nz))
        if z_reach > 0.0:
            return (
                (cx, cy, cz),
                (cx, cy, normalize_finite_float(cz - z_reach, field_name="circle_min_z")),
                (cx, cy, normalize_finite_float(cz + z_reach, field_name="circle_max_z")),
            )
        return (primitive.center_xyz,)
    if isinstance(primitive, ExtractedEllipsePrimitive):
        cx, cy, cz = primitive.center_xyz
        z_reach = math.sqrt(primitive.major_axis_xyz[2] ** 2 + primitive.minor_axis_xyz[2] ** 2)
        pts: list[tuple[float, float, float]] = [primitive.center_xyz]
        if primitive.start_xyz is not None:
            pts.append(primitive.start_xyz)
        if primitive.end_xyz is not None:
            pts.append(primitive.end_xyz)
        if z_reach > 0.0:
            pts.append((cx, cy, normalize_finite_float(cz - z_reach, field_name="ellipse_min_z")))
            pts.append((cx, cy, normalize_finite_float(cz + z_reach, field_name="ellipse_max_z")))
        return tuple(pts)
    if isinstance(primitive, ExtractedPolylinePrimitive):
        poly_pts: list[tuple[float, float, float]] = []
        for seg in primitive.segments:
            poly_pts.append(seg.start_xyz)
            poly_pts.append(seg.end_xyz)
            if isinstance(seg, PolylineArcSegment):
                poly_pts.append(seg.center_xyz)
                nz = seg.normal_xyz[2]
                z_reach = seg.radius * math.sqrt(max(0.0, 1.0 - nz * nz))
                if z_reach > 0.0:
                    cz = seg.center_xyz[2]
                    poly_pts.append((seg.center_xyz[0], seg.center_xyz[1], normalize_finite_float(cz - z_reach)))
                    poly_pts.append((seg.center_xyz[0], seg.center_xyz[1], normalize_finite_float(cz + z_reach)))
            elif isinstance(seg, PolylineEllipticalArcSegment):
                poly_pts.append(seg.center_xyz)
                z_reach = math.sqrt(seg.major_axis_xyz[2] ** 2 + seg.minor_axis_xyz[2] ** 2)
                if z_reach > 0.0:
                    cz = seg.center_xyz[2]
                    poly_pts.append((seg.center_xyz[0], seg.center_xyz[1], normalize_finite_float(cz - z_reach)))
                    poly_pts.append((seg.center_xyz[0], seg.center_xyz[1], normalize_finite_float(cz + z_reach)))
        return tuple(poly_pts)
    return ()


def _make_provenance(
    *,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    entity_type: str,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_summary: TransformSummary,
    extrusion_xyz: tuple[float, float, float],
    ctx: _TraversalContext | None = None,
    diagnostic_codes: tuple[str, ...] = (),
    is_visible: bool = True,
) -> PrimitiveProvenance:
    traversal = ctx or _TraversalContext()
    merged_diags: list[str] = list(diagnostic_codes)
    if traversal.minsert_grid_index is not None and "DXF_EXTRACTION_MINSERT_EXPANDED" not in merged_diags:
        merged_diags.append("DXF_EXTRACTION_MINSERT_EXPANDED")

    primitive_id = derive_primitive_id(
        file_sha256=inspection.file_sha256,
        insert_handle_path=traversal.insert_handle_path,
        minsert_grid_index=traversal.minsert_grid_index,
        entity_handle=entity_handle,
        entity_type=entity_type,
        source_order_index=source_order_index,
    )
    return PrimitiveProvenance(
        primitive_id=primitive_id,
        entity_handle=entity_handle,
        entity_type=entity_type,
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        root_block_name=traversal.root_block_name,
        block_path=traversal.block_path,
        insert_handle_path=traversal.insert_handle_path,
        minsert_grid_index=traversal.minsert_grid_index,
        transform_summary=transform_summary,
        attribs=traversal.attribs,
        source_units=inspection.units.detected_unit_label,
        extrusion_xyz=extrusion_xyz,
        diagnostic_codes=tuple(merged_diags),
        is_visible=is_visible,
    )


def _extract_line_primitive(
    *,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    wcs_world_matrix: Any,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> tuple[ExtractedLinePrimitive, bool]:
    start_raw = _read_point3_field(dxf, "start")
    end_raw = _read_point3_field(dxf, "end")
    extrusion = _read_extrusion_field(dxf)

    start_xyz = transform_point(wcs_world_matrix, start_raw, ezdxf_module=ezdxf_module)
    end_xyz = transform_point(wcs_world_matrix, end_raw, ezdxf_module=ezdxf_module)
    dx = end_xyz[0] - start_xyz[0]
    dy = end_xyz[1] - start_xyz[1]
    dz = end_xyz[2] - start_xyz[2]
    length = normalize_finite_float(math.sqrt(dx * dx + dy * dy + dz * dz), field_name="length")

    is_degenerate = length <= _DEGENERATE_LINE_LENGTH_TOL
    diag_codes = ("DXF_EXTRACTION_DEGENERATE_GEOMETRY",) if is_degenerate else ()
    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="LINE",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        diagnostic_codes=diag_codes,
        is_visible=is_visible,
    )
    primitive = ExtractedLinePrimitive(
        start_xyz=start_xyz,
        end_xyz=end_xyz,
        provenance=provenance,
        length=length,
    )
    return primitive, is_degenerate


def _extract_point_primitive(
    *,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    wcs_world_matrix: Any,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> ExtractedPointPrimitive:
    location_raw = _read_point3_field(dxf, "location")
    extrusion = _read_extrusion_field(dxf)
    position_xyz = transform_point(wcs_world_matrix, location_raw, ezdxf_module=ezdxf_module)
    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="POINT",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        is_visible=is_visible,
    )
    return ExtractedPointPrimitive(position_xyz=position_xyz, provenance=provenance)


def _extract_arc_primitive(
    *,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_matrix: Any | None,
    unit_scale: float,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> tuple[ExtractedArcPrimitive | ExtractedEllipsePrimitive, bool]:
    center_ocs = _read_point3_field(dxf, "center")
    radius = _read_positive_float_field(dxf, "radius")
    start_angle_deg = _read_finite_float_field(dxf, "start_angle", required=True)
    end_angle_deg = _read_finite_float_field(dxf, "end_angle", required=True)
    extrusion = _read_extrusion_field(dxf)

    try:
        transformed = transform_arc_from_ocs(
            center_ocs,
            radius,
            start_angle_deg,
            end_angle_deg,
            extrusion=extrusion,
            insert_matrix=transform_matrix,
            unit_scale=unit_scale,
            ezdxf_module=ezdxf_module,
        )
    except ValueError as exc:
        raise _DegenerateEntityError(str(exc)) from exc

    if isinstance(transformed, TransformedArcGeometry):
        provenance = _make_provenance(
            inspection=inspection,
            entity_handle=entity_handle,
            entity_type="ARC",
            source_layer=source_layer,
            resolved_layer=resolved_layer,
            source_order_index=source_order_index,
            transform_summary=wcs_transform_summary,
            extrusion_xyz=extrusion,
            ctx=ctx,
            is_visible=is_visible,
        )
        return (
            ExtractedArcPrimitive(
                center_xyz=transformed.center_xyz,
                radius=transformed.radius,
                start_angle_deg=transformed.start_angle_deg,
                end_angle_deg=transformed.end_angle_deg,
                start_xyz=transformed.start_xyz,
                end_xyz=transformed.end_xyz,
                normal_xyz=transformed.normal_xyz,
                ocs_x_axis_xyz=transformed.ocs_x_axis_xyz,
                is_ccw=transformed.is_ccw,
                provenance=provenance,
            ),
            False,
        )

    assert isinstance(transformed, TransformedEllipseGeometry)
    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="ARC",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        diagnostic_codes=("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED",),
        is_visible=is_visible,
    )
    return (
        ExtractedEllipsePrimitive(
            center_xyz=transformed.center_xyz,
            major_axis_xyz=transformed.major_axis_xyz,
            minor_axis_xyz=transformed.minor_axis_xyz,
            ratio=transformed.ratio,
            start_param=transformed.start_param,
            end_param=transformed.end_param,
            normal_xyz=transformed.normal_xyz,
            is_full_ellipse=transformed.is_full_ellipse,
            provenance=provenance,
            start_xyz=transformed.start_xyz,
            end_xyz=transformed.end_xyz,
        ),
        True,
    )


def _extract_circle_primitive(
    *,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_matrix: Any | None,
    unit_scale: float,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> tuple[ExtractedCirclePrimitive | ExtractedEllipsePrimitive, bool]:
    center_ocs = _read_point3_field(dxf, "center")
    radius = _read_positive_float_field(dxf, "radius")
    extrusion = _read_extrusion_field(dxf)

    try:
        transformed = transform_circle_from_ocs(
            center_ocs,
            radius,
            extrusion=extrusion,
            insert_matrix=transform_matrix,
            unit_scale=unit_scale,
            ezdxf_module=ezdxf_module,
        )
    except ValueError as exc:
        raise _DegenerateEntityError(str(exc)) from exc

    if isinstance(transformed, TransformedCircleGeometry):
        provenance = _make_provenance(
            inspection=inspection,
            entity_handle=entity_handle,
            entity_type="CIRCLE",
            source_layer=source_layer,
            resolved_layer=resolved_layer,
            source_order_index=source_order_index,
            transform_summary=wcs_transform_summary,
            extrusion_xyz=extrusion,
            ctx=ctx,
            is_visible=is_visible,
        )
        return (
            ExtractedCirclePrimitive(
                center_xyz=transformed.center_xyz,
                radius=transformed.radius,
                normal_xyz=transformed.normal_xyz,
                provenance=provenance,
            ),
            False,
        )

    assert isinstance(transformed, TransformedEllipseGeometry)
    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="CIRCLE",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        diagnostic_codes=("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED",),
        is_visible=is_visible,
    )
    return (
        ExtractedEllipsePrimitive(
            center_xyz=transformed.center_xyz,
            major_axis_xyz=transformed.major_axis_xyz,
            minor_axis_xyz=transformed.minor_axis_xyz,
            ratio=transformed.ratio,
            start_param=transformed.start_param,
            end_param=transformed.end_param,
            normal_xyz=transformed.normal_xyz,
            is_full_ellipse=transformed.is_full_ellipse,
            provenance=provenance,
            start_xyz=transformed.start_xyz,
            end_xyz=transformed.end_xyz,
        ),
        True,
    )


def _extract_ellipse_primitive(
    *,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_matrix: Any | None,
    unit_scale: float,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> ExtractedEllipsePrimitive:
    center_wcs = _read_point3_field(dxf, "center")
    major_axis_wcs = _read_point3_field(dxf, "major_axis")
    ratio = _read_positive_float_field(dxf, "ratio", max_value=1.0 + 1e-9)
    start_param = _read_finite_float_field(dxf, "start_param", required=False, default=0.0)
    end_param = _read_finite_float_field(dxf, "end_param", required=False, default=math.tau)
    extrusion = _read_extrusion_field(dxf)

    try:
        transformed = transform_ellipse_from_wcs(
            center_wcs,
            major_axis_wcs,
            ratio,
            start_param,
            end_param,
            extrusion=extrusion,
            insert_matrix=transform_matrix,
            unit_scale=unit_scale,
            ezdxf_module=ezdxf_module,
        )
    except ValueError as exc:
        raise _DegenerateEntityError(str(exc)) from exc

    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="ELLIPSE",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        is_visible=is_visible,
    )
    return ExtractedEllipsePrimitive(
        center_xyz=transformed.center_xyz,
        major_axis_xyz=transformed.major_axis_xyz,
        minor_axis_xyz=transformed.minor_axis_xyz,
        ratio=transformed.ratio,
        start_param=transformed.start_param,
        end_param=transformed.end_param,
        normal_xyz=transformed.normal_xyz,
        is_full_ellipse=transformed.is_full_ellipse,
        provenance=provenance,
        start_xyz=transformed.start_xyz,
        end_xyz=transformed.end_xyz,
    )


def _read_int_flag(dxf: Any, name: str, *, default: int = 0) -> int:
    raw = _read_dxf_attr(dxf, name, required=False, default=default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _MalformedEntityError(f"DXF attribute '{name}' must be an integer bitmask")
    return raw


def _read_closed_flag(entity: Any, dxf: Any, *, attr_name: str = "closed") -> bool:
    if hasattr(entity, attr_name):
        val = getattr(entity, attr_name)
        if callable(val):
            return bool(val())
        return bool(val)
    flags = _read_int_flag(dxf, "flags", default=0)
    return bool(flags & _POLYLINE_FLAG_CLOSED)


def _build_2d_polyline_segments(
    *,
    vertices_ocs: list[tuple[float, float, float, float]],
    is_closed: bool,
    extrusion: tuple[float, float, float],
    transform_matrix: Any | None,
    unit_scale: float,
    ezdxf_module: Any,
) -> tuple[tuple[PolylineSegment, ...], tuple[float, float, float], bool, bool, bool]:
    """Convert OCS 2D polyline vertices `(x, y, elev_ocs, bulge)` to world PolylineSegments."""
    if len(vertices_ocs) < 2:
        raise _DegenerateEntityError("Polyline must contain at least 2 vertices")

    try:
        m_ocs_to_world = ocs_to_world_matrix44(
            extrusion,
            insert_matrix=transform_matrix,
            unit_scale=unit_scale,
            ezdxf_module=ezdxf_module,
        )
        ex = transform_direction(m_ocs_to_world, (1.0, 0.0, 0.0), ezdxf_module=ezdxf_module)
        ey = transform_direction(m_ocs_to_world, (0.0, 1.0, 0.0), ezdxf_module=ezdxf_module)
    except ValueError as exc:
        raise _DegenerateEntityError(str(exc)) from exc

    cross = (
        ex[1] * ey[2] - ex[2] * ey[1],
        ex[2] * ey[0] - ex[0] * ey[2],
        ex[0] * ey[1] - ex[1] * ey[0],
    )
    if math.sqrt(cross[0] ** 2 + cross[1] ** 2 + cross[2] ** 2) > _SEGMENT_ZERO_LEN_TOL:
        normal_xyz = canonicalize_plane_normal(cross)
    else:
        normal_xyz = canonicalize_plane_normal(extrusion)

    world_pts = [
        transform_point(m_ocs_to_world, (vx, vy, vz), ezdxf_module=ezdxf_module)
        for vx, vy, vz, _ in vertices_ocs
    ]
    has_coincident_endpoints = math.dist(world_pts[0], world_pts[-1]) <= _DEGENERATE_LINE_LENGTH_TOL

    pair_indices = [(i, i + 1) for i in range(len(vertices_ocs) - 1)]
    if is_closed:
        pair_indices.append((len(vertices_ocs) - 1, 0))

    segments: list[PolylineSegment] = []
    saw_degenerate_segment = False
    saw_non_uniform_bulge = False

    for i, j in pair_indices:
        x1, y1, z1_ocs, b1 = vertices_ocs[i]
        x2, y2, _z2_ocs, _ = vertices_ocs[j]
        p1_w = world_pts[i]
        p2_w = world_pts[j]
        local_chord = math.hypot(x2 - x1, y2 - y1)
        world_chord = math.dist(p1_w, p2_w)

        if abs(b1) <= _BULGE_ZERO_TOL:
            if local_chord <= _SEGMENT_ZERO_LEN_TOL or world_chord <= _SEGMENT_ZERO_LEN_TOL:
                saw_degenerate_segment = True
                continue
            segments.append(PolylineLineSegment(start_xyz=p1_w, end_xyz=p2_w))
            continue

        if local_chord <= _SEGMENT_ZERO_LEN_TOL:
            raise _DegenerateEntityError("Non-zero bulge segment has coincident endpoints")

        try:
            transformed = transform_bulge_segment_from_ocs(
                (x1, y1),
                (x2, y2),
                b1,
                elevation=z1_ocs,
                extrusion=extrusion,
                insert_matrix=transform_matrix,
                unit_scale=unit_scale,
                ezdxf_module=ezdxf_module,
            )
        except ValueError as exc:
            raise _DegenerateEntityError(str(exc)) from exc

        if isinstance(transformed, TransformedArcGeometry):
            segments.append(
                PolylineArcSegment(
                    start_xyz=transformed.start_xyz,
                    end_xyz=transformed.end_xyz,
                    center_xyz=transformed.center_xyz,
                    radius=transformed.radius,
                    normal_xyz=transformed.normal_xyz,
                    sweep_angle_deg=transformed.sweep_angle_deg,
                    is_ccw=transformed.is_ccw,
                    bulge_source=b1,
                )
            )
        else:
            assert isinstance(transformed, TransformedEllipseGeometry)
            saw_non_uniform_bulge = True
            segments.append(
                PolylineEllipticalArcSegment(
                    start_xyz=transformed.start_xyz,
                    end_xyz=transformed.end_xyz,
                    center_xyz=transformed.center_xyz,
                    major_axis_xyz=transformed.major_axis_xyz,
                    minor_axis_xyz=transformed.minor_axis_xyz,
                    ratio=transformed.ratio,
                    start_param=transformed.start_param,
                    end_param=transformed.end_param,
                    normal_xyz=transformed.normal_xyz,
                    bulge_source=b1,
                )
            )

    if not segments:
        raise _DegenerateEntityError("Polyline contains no non-degenerate geometric segments")

    return (
        tuple(segments),
        normal_xyz,
        has_coincident_endpoints,
        saw_degenerate_segment,
        saw_non_uniform_bulge,
    )


def _extract_lwpolyline_primitive(
    *,
    entity: Any,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_matrix: Any | None,
    unit_scale: float,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    max_polyline_vertices: int,
    started_at: float,
    max_processing_seconds: float,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> tuple[ExtractedPolylinePrimitive, bool, bool]:
    elevation_raw = _read_finite_float_field(dxf, "elevation", required=False, default=0.0)
    extrusion = _read_extrusion_field(dxf)
    is_closed = _read_closed_flag(entity, dxf, attr_name="closed")

    if hasattr(entity, "__len__"):
        try:
            raw_len = len(entity)
        except Exception:
            raw_len = 0
        if raw_len > max_polyline_vertices:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                message=(
                    f"LWPOLYLINE vertex count ({raw_len}) exceeds configured "
                    f"max_polyline_vertices={max_polyline_vertices}"
                ),
                details={"limit": "max_polyline_vertices", "max_polyline_vertices": max_polyline_vertices},
            )

    get_points = getattr(entity, "get_points", None)
    if not callable(get_points):
        raise _MalformedEntityError("LWPOLYLINE entity does not provide get_points()")

    try:
        raw_points = get_points(format="xyseb")
    except TypeError:
        try:
            raw_points = get_points("xyseb")
        except Exception as exc:
            raise _MalformedEntityError("Unable to read LWPOLYLINE vertices") from exc
    except Exception as exc:
        raise _MalformedEntityError("Unable to read LWPOLYLINE vertices") from exc

    vertices_ocs: list[tuple[float, float, float, float]] = []
    for idx, item in enumerate(raw_points):
        if idx >= max_polyline_vertices:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                message=(
                    f"LWPOLYLINE vertex count exceeds configured "
                    f"max_polyline_vertices={max_polyline_vertices}"
                ),
                details={"limit": "max_polyline_vertices", "max_polyline_vertices": max_polyline_vertices},
            )
        if idx % 1024 == 0 and (time.monotonic() - started_at) > max_processing_seconds:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_TIMEOUT",
                message=(
                    "DXF geometry extraction exceeded configured "
                    f"max_processing_seconds={max_processing_seconds}"
                ),
                details={"max_processing_seconds": max_processing_seconds},
            )
        try:
            tup = tuple(item)
        except TypeError as exc:
            raise _MalformedEntityError("Malformed LWPOLYLINE vertex entry") from exc
        if len(tup) < 5:
            raise _MalformedEntityError(f"LWPOLYLINE xyseb entry must have 5 fields, got {len(tup)}")
        try:
            vx = normalize_finite_float(tup[0], field_name=f"lwpolyline.x[{idx}]")
            vy = normalize_finite_float(tup[1], field_name=f"lwpolyline.y[{idx}]")
            bulge = normalize_finite_float(tup[4], field_name=f"lwpolyline.bulge[{idx}]")
        except ValueError as exc:
            raise _MalformedEntityError(str(exc)) from exc
        vertices_ocs.append((vx, vy, elevation_raw, bulge))

    (
        segments,
        normal_xyz,
        has_coincident_endpoints,
        saw_degenerate_segment,
        saw_non_uniform_bulge,
    ) = _build_2d_polyline_segments(
        vertices_ocs=vertices_ocs,
        is_closed=is_closed,
        extrusion=extrusion,
        transform_matrix=transform_matrix,
        unit_scale=unit_scale,
        ezdxf_module=ezdxf_module,
    )

    diag_codes: list[str] = []
    if saw_non_uniform_bulge:
        diag_codes.append("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED")
    if saw_degenerate_segment:
        diag_codes.append("DXF_EXTRACTION_DEGENERATE_GEOMETRY")

    elev_world = normalize_finite_float(elevation_raw * unit_scale, field_name="elevation")
    provenance = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="LWPOLYLINE",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=extrusion,
        ctx=ctx,
        diagnostic_codes=tuple(diag_codes),
        is_visible=is_visible,
    )
    primitive = ExtractedPolylinePrimitive(
        is_3d=False,
        is_closed=is_closed,
        segments=segments,
        provenance=provenance,
        normal_xyz=normal_xyz,
        elevation=elev_world,
        has_coincident_endpoints=has_coincident_endpoints,
    )
    return primitive, saw_degenerate_segment, saw_non_uniform_bulge


def _resolve_polyline_mode(entity: Any, poly_flags: int) -> str:
    get_mode = getattr(entity, "get_mode", None)
    if callable(get_mode):
        try:
            mode = str(get_mode())
            if mode:
                return mode
        except Exception:
            pass
    if poly_flags & _POLYLINE_FLAG_POLYFACE_MESH:
        return "AcDbPolyFaceMesh"
    if poly_flags & _POLYLINE_FLAG_POLYGON_MESH:
        return "AcDbPolygonMesh"
    if poly_flags & _POLYLINE_FLAG_3D:
        return "AcDb3dPolyline"
    return "AcDb2dPolyline"


def _extract_polyline_primitive(
    *,
    entity: Any,
    dxf: Any,
    inspection: DxfInspectionReport,
    entity_handle: str | None,
    source_layer: str,
    resolved_layer: str,
    source_order_index: int,
    transform_matrix: Any | None,
    unit_scale: float,
    wcs_world_matrix: Any,
    wcs_transform_summary: TransformSummary,
    ctx: _TraversalContext,
    max_polyline_vertices: int,
    started_at: float,
    max_processing_seconds: float,
    ezdxf_module: Any,
    is_visible: bool = True,
) -> tuple[ExtractedPolylinePrimitive, bool, bool]:
    poly_flags = _read_int_flag(dxf, "flags", default=0)
    smooth_type = _read_int_flag(dxf, "smooth_type", default=0)
    mode = _resolve_polyline_mode(entity, poly_flags)

    if mode not in ("AcDb2dPolyline", "AcDb3dPolyline"):
        mode_flags: list[str] = []
        if poly_flags & _POLYLINE_FLAG_POLYGON_MESH:
            mode_flags.append("POLYLINE_3D_POLYMESH")
        if poly_flags & _POLYLINE_FLAG_POLYFACE_MESH:
            mode_flags.append("POLYLINE_POLYFACE")
        raise _UnsupportedPolylineModeError(mode, tuple(mode_flags))

    vertices_attr = getattr(entity, "vertices", None)
    if vertices_attr is None:
        raise _MalformedEntityError("POLYLINE entity has no vertices container")

    if hasattr(vertices_attr, "__len__"):
        try:
            v_len = len(vertices_attr)
        except Exception:
            v_len = 0
        if v_len > max_polyline_vertices:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                message=(
                    f"POLYLINE vertex count ({v_len}) exceeds configured "
                    f"max_polyline_vertices={max_polyline_vertices}"
                ),
                details={"limit": "max_polyline_vertices", "max_polyline_vertices": max_polyline_vertices},
            )

    fitted_flags: set[str] = set()
    if poly_flags & _POLYLINE_FLAG_CURVE_FIT:
        fitted_flags.add("POLYLINE_CURVE_FIT_VERTICES_ADDED")
    if poly_flags & _POLYLINE_FLAG_SPLINE_FIT:
        fitted_flags.add("POLYLINE_SPLINE_FIT_VERTICES_ADDED")
    if smooth_type != 0:
        fitted_flags.add(f"POLYLINE_SMOOTH_TYPE_{smooth_type}")

    parsed_vertices: list[tuple[tuple[float, float, float], float]] = []
    for idx, vertex in enumerate(vertices_attr):
        if idx >= max_polyline_vertices:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                message=(
                    f"POLYLINE vertex count exceeds configured "
                    f"max_polyline_vertices={max_polyline_vertices}"
                ),
                details={"limit": "max_polyline_vertices", "max_polyline_vertices": max_polyline_vertices},
            )
        if idx % 1024 == 0 and (time.monotonic() - started_at) > max_processing_seconds:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_TIMEOUT",
                message=(
                    "DXF geometry extraction exceeded configured "
                    f"max_processing_seconds={max_processing_seconds}"
                ),
                details={"max_processing_seconds": max_processing_seconds},
            )

        v_dxf = getattr(vertex, "dxf", None)
        if v_dxf is None:
            raise _MalformedEntityError("POLYLINE vertex is missing dxf attributes")

        v_flags = _read_int_flag(v_dxf, "flags", default=0)
        if v_flags & _VERTEX_FLAG_EXTRA_CURVE_FIT:
            fitted_flags.add("VERTEX_EXTRA_VERTEX_CREATED")
        if v_flags & _VERTEX_FLAG_CURVE_FIT_TANGENT:
            fitted_flags.add("VERTEX_CURVE_FIT_TANGENT")
        if v_flags & _VERTEX_FLAG_SPLINE_CREATED:
            fitted_flags.add("VERTEX_SPLINE_VERTEX_CREATED")
        if v_flags & _VERTEX_FLAG_SPLINE_CONTROL_POINT:
            fitted_flags.add("VERTEX_SPLINE_FRAME_CONTROL_POINT")

        if fitted_flags:
            continue

        loc = _read_point3_field(v_dxf, "location")
        bulge = _read_finite_float_field(v_dxf, "bulge", required=False, default=0.0)
        parsed_vertices.append((loc, bulge))

    if fitted_flags:
        raise _DeferredPolylineError(mode, tuple(sorted(fitted_flags)))

    is_closed = _read_closed_flag(entity, dxf, attr_name="is_closed")

    if mode == "AcDb2dPolyline":
        raw_elev = _read_dxf_attr(dxf, "elevation", required=False, default=(0.0, 0.0, 0.0))
        if isinstance(raw_elev, (int, float)) and not isinstance(raw_elev, bool):
            try:
                elev_raw = normalize_finite_float(raw_elev, field_name="elevation")
            except ValueError as exc:
                raise _MalformedEntityError(str(exc)) from exc
        else:
            try:
                elev_vec = normalize_point3(raw_elev, field_name="elevation")
            except ValueError as exc:
                raise _MalformedEntityError(str(exc)) from exc
            elev_raw = elev_vec[2]

        extrusion = _read_extrusion_field(dxf)
        vertices_ocs = [
            (
                loc[0],
                loc[1],
                loc[2] if abs(loc[2]) > _SEGMENT_ZERO_LEN_TOL else elev_raw,
                bulge,
            )
            for loc, bulge in parsed_vertices
        ]
        (
            segments,
            normal_xyz,
            has_coincident_endpoints,
            saw_degenerate_segment,
            saw_non_uniform_bulge,
        ) = _build_2d_polyline_segments(
            vertices_ocs=vertices_ocs,
            is_closed=is_closed,
            extrusion=extrusion,
            transform_matrix=transform_matrix,
            unit_scale=unit_scale,
            ezdxf_module=ezdxf_module,
        )

        diag_codes_2d: list[str] = []
        if saw_non_uniform_bulge:
            diag_codes_2d.append("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED")
        if saw_degenerate_segment:
            diag_codes_2d.append("DXF_EXTRACTION_DEGENERATE_GEOMETRY")

        elev_world = normalize_finite_float(elev_raw * unit_scale, field_name="elevation")
        provenance_2d = _make_provenance(
            inspection=inspection,
            entity_handle=entity_handle,
            entity_type="POLYLINE",
            source_layer=source_layer,
            resolved_layer=resolved_layer,
            source_order_index=source_order_index,
            transform_summary=wcs_transform_summary,
            extrusion_xyz=extrusion,
            ctx=ctx,
            diagnostic_codes=tuple(diag_codes_2d),
            is_visible=is_visible,
        )
        return (
            ExtractedPolylinePrimitive(
                is_3d=False,
                is_closed=is_closed,
                segments=segments,
                provenance=provenance_2d,
                normal_xyz=normal_xyz,
                elevation=elev_world,
                has_coincident_endpoints=has_coincident_endpoints,
            ),
            saw_degenerate_segment,
            saw_non_uniform_bulge,
        )

    # AcDb3dPolyline: vertices are WCS, straight segments only, no OCS transform applied.
    if len(parsed_vertices) < 2:
        raise _DegenerateEntityError("3D POLYLINE must contain at least 2 vertices")

    world_pts_3d: list[tuple[float, float, float]] = []
    for loc_wcs, bulge in parsed_vertices:
        if abs(bulge) > _BULGE_ZERO_TOL:
            raise _MalformedEntityError("3D POLYLINE vertices cannot contain non-zero bulge")
        world_pts_3d.append(transform_point(wcs_world_matrix, loc_wcs, ezdxf_module=ezdxf_module))

    has_coincident_3d = math.dist(world_pts_3d[0], world_pts_3d[-1]) <= _DEGENERATE_LINE_LENGTH_TOL
    pair_indices_3d = [(i, i + 1) for i in range(len(world_pts_3d) - 1)]
    if is_closed:
        pair_indices_3d.append((len(world_pts_3d) - 1, 0))

    segments_3d: list[PolylineSegment] = []
    saw_degenerate_3d = False
    for i, j in pair_indices_3d:
        p1 = world_pts_3d[i]
        p2 = world_pts_3d[j]
        if math.dist(p1, p2) <= _SEGMENT_ZERO_LEN_TOL:
            saw_degenerate_3d = True
            continue
        segments_3d.append(PolylineLineSegment(start_xyz=p1, end_xyz=p2))

    if not segments_3d:
        raise _DegenerateEntityError("3D POLYLINE contains no non-degenerate segments")

    diag_codes_3d = ("DXF_EXTRACTION_DEGENERATE_GEOMETRY",) if saw_degenerate_3d else ()
    provenance_3d = _make_provenance(
        inspection=inspection,
        entity_handle=entity_handle,
        entity_type="POLYLINE",
        source_layer=source_layer,
        resolved_layer=resolved_layer,
        source_order_index=source_order_index,
        transform_summary=wcs_transform_summary,
        extrusion_xyz=(0.0, 0.0, 1.0),
        ctx=ctx,
        diagnostic_codes=diag_codes_3d,
        is_visible=is_visible,
    )
    return (
        ExtractedPolylinePrimitive(
            is_3d=True,
            is_closed=is_closed,
            segments=tuple(segments_3d),
            provenance=provenance_3d,
            normal_xyz=(0.0, 0.0, 1.0),
            elevation=None,
            has_coincident_endpoints=has_coincident_3d,
        ),
        saw_degenerate_3d,
        False,
    )


def _bool_attr(obj: Any, attr_name: str, default: bool = False) -> bool:
    if not hasattr(obj, attr_name):
        return default
    val = getattr(obj, attr_name)
    if callable(val):
        return bool(val())
    return bool(val)


def _is_xref_block(block: Any) -> bool:
    if _bool_attr(block, "is_xref", False):
        return True
    block_header = getattr(block, "block", None)
    b_dxf = getattr(block_header, "dxf", None)
    if b_dxf is not None:
        raw_flags = getattr(b_dxf, "flags", 0)
        if isinstance(raw_flags, int) and not isinstance(raw_flags, bool):
            return bool(raw_flags & _BLOCK_FLAG_XREF)
    return False


def _lookup_block(doc: Any, block_name: str) -> Any | None:
    blocks = getattr(doc, "blocks", None)
    if blocks is None:
        return None
    if hasattr(blocks, "get") and callable(blocks.get):
        try:
            blk = blocks.get(block_name)
            if blk is not None:
                return blk
        except Exception:
            pass
    if isinstance(blocks, Mapping):
        target_upper = block_name.upper()
        for k, v in blocks.items():
            if isinstance(k, str) and k.upper() == target_upper:
                return v
        return None
    try:
        target_upper = block_name.upper()
        for blk in blocks:
            b_name = getattr(blk, "name", None)
            if isinstance(b_name, str) and b_name.upper() == target_upper:
                return blk
    except Exception:
        return None
    return None


def _read_block_base_point(block: Any) -> tuple[float, float, float]:
    raw_bp = getattr(block, "base_point", None)
    if raw_bp is None:
        block_header = getattr(block, "block", None)
        b_dxf = getattr(block_header, "dxf", None)
        raw_bp = getattr(b_dxf, "base_point", None) if b_dxf is not None else None
    if raw_bp is None:
        direct_dxf = getattr(block, "dxf", None)
        raw_bp = getattr(direct_dxf, "base_point", None) if direct_dxf is not None else None
    if raw_bp is None:
        return (0.0, 0.0, 0.0)
    try:
        return normalize_point3(raw_bp, field_name="block.base_point")
    except ValueError as exc:
        raise _MalformedEntityError(str(exc)) from exc


def _read_positive_int_field(dxf: Any, name: str, *, default: int = 1) -> int:
    raw = _read_dxf_attr(dxf, name, required=False, default=default)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise _MalformedEntityError(f"DXF attribute '{name}' must be an integer >= 1, got {raw!r}")
    return raw


def _read_insert_attribs(entity: Any) -> dict[str, str]:
    raw_attribs = getattr(entity, "attribs", None)
    if not raw_attribs:
        return {}
    collected: dict[str, str] = {}
    try:
        for attrib in raw_attribs:
            a_dxf = getattr(attrib, "dxf", None)
            if a_dxf is None:
                continue
            tag = getattr(a_dxf, "tag", None)
            if tag is None:
                continue
            tag_str = str(tag)
            if not tag_str:
                continue
            text = getattr(a_dxf, "text", "")
            collected[tag_str] = "" if text is None else str(text)
    except Exception:
        return {}
    return {k: collected[k] for k in sorted(collected)}


def _build_minsert_cell_matrix44(
    *,
    base_point: tuple[float, float, float],
    insert_point: tuple[float, float, float],
    xscale: float,
    yscale: float,
    zscale: float,
    rotation_deg: float,
    extrusion: tuple[float, float, float],
    row: int,
    col: int,
    row_spacing: float,
    column_spacing: float,
    ezdxf_module: Any,
) -> Any:
    """Build local block-to-parent Matrix44 for an INSERT or MINSERT cell `(row, col)`.

    Matches ezdxf 1.4.5 Insert.matrix44() and Insert.multi_insert() row-vector semantics:
    Translate(-base_point) -> Scale(sx, sy, sz) -> RotateZ(rotation_deg)
    -> Translate(insert_point + RotateZ(col * column_spacing, row * row_spacing))
    -> OCS-to-WCS(extrusion).
    """
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    steps: list[Any] = []
    bx, by, bz = base_point
    if bx != 0.0 or by != 0.0 or bz != 0.0:
        steps.append(ezdxf_math.Matrix44.translate(-bx, -by, -bz))
    if xscale != 1.0 or yscale != 1.0 or zscale != 1.0:
        steps.append(ezdxf_math.Matrix44.scale(xscale, yscale, zscale))
    rad = math.radians(rotation_deg)
    if rad != 0.0:
        steps.append(ezdxf_math.Matrix44.z_rotate(rad))

    dx_ocs = col * column_spacing * math.cos(rad) - row * row_spacing * math.sin(rad)
    dy_ocs = col * column_spacing * math.sin(rad) + row * row_spacing * math.cos(rad)
    tx, ty, tz = insert_point
    ox = tx + dx_ocs
    oy = ty + dy_ocs
    if ox != 0.0 or oy != 0.0 or tz != 0.0:
        steps.append(ezdxf_math.Matrix44.translate(ox, oy, tz))
    if extrusion != (0.0, 0.0, 1.0):
        steps.append(ocs_to_wcs_matrix44(extrusion, ezdxf_module=ezdxf_math))
    return chain_matrices(*steps, ezdxf_module=ezdxf_math)


def extract_dxf_geometry_from_document(
    doc: Any,
    inspection: DxfInspectionReport,
    config: DxfGeometryExtractionConfig | None = None,
    *,
    transform_matrix: Any | None = None,
    ezdxf_module: Any | None = None,
) -> DxfGeometryExtractionResult:
    """Extract supported DXF geometry (including recursive INSERT/BLOCK/MINSERT) from an inspected doc.

    Does not re-parse DXF bytes, does not mutate the input drawing, and fails closed on
    rejected inspection reports, circular block references, depth/entity/MINSERT/vertex caps,
    unconfirmed strict-mode units, or timeout breaches.
    """
    if not isinstance(inspection, DxfInspectionReport):
        raise TypeError(f"inspection must be a DxfInspectionReport, got {type(inspection).__name__}")

    cfg = config or DxfGeometryExtractionConfig()
    _validate_runtime_extraction_config(cfg)
    units = resolve_extraction_units(
        inspection.units,
        confirmed_unit_override=cfg.confirmed_unit_override,
        unit_override_source=cfg.unit_override_source,
    )

    if not inspection.ok:
        return _rejected_result(
            code="DXF_EXTRACTION_INGESTION_FAILED",
            message=(
                "Cannot extract DXF geometry because P2.1 inspection rejected input "
                f"({inspection.primary_error_code or 'unknown'})"
            ),
            inspection=inspection,
            units=units,
            details={"inspection_error_code": inspection.primary_error_code},
        )

    unit_diags: list[DxfDiagnostic] = []
    if units.confirmed_unit_override is not None:
        unit_diags.append(
            DxfDiagnostic(
                code="DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED",
                severity="info",
                message=(
                    f"Applied confirmed unit override '{units.confirmed_unit_override}' "
                    f"(source: {units.unit_override_source})"
                ),
                details={
                    "confirmed_unit_override": units.confirmed_unit_override,
                    "unit_override_source": units.unit_override_source,
                    "scale_factor_to_meters": units.scale_factor_to_meters,
                },
            )
        )

    if not units.units_confirmed:
        if cfg.require_confirmed_units or cfg.require_metric_scale:
            return _rejected_result(
                code="DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED",
                message=(
                    f"Explicit unit confirmation is required for DXF unit_status='{units.unit_status}' "
                    f"({units.detected_unit_label}); provide confirmed_unit_override and unit_override_source"
                ),
                inspection=inspection,
                units=units,
                details={
                    "detected_unit_label": units.detected_unit_label,
                    "unit_status": units.unit_status,
                },
                prior_diagnostics=unit_diags,
            )
        unit_diags.append(
            DxfDiagnostic(
                code="DXF_EXTRACTION_UNCONFIRMED_UNITS",
                severity="warning",
                message=(
                    f"DXF units are unconfirmed ({units.detected_unit_label}); "
                    "coordinates remain in unscaled 'drawing_units'"
                ),
                details={
                    "detected_unit_label": units.detected_unit_label,
                    "unit_status": units.unit_status,
                    "coordinate_unit": units.coordinate_unit,
                },
            )
        )

    if doc is None or not hasattr(doc, "modelspace"):
        return _rejected_result(
            code="DXF_EXTRACTION_INTERNAL_ERROR",
            message="Loaded DXF document does not provide a valid modelspace() interface",
            inspection=inspection,
            units=units,
            prior_diagnostics=unit_diags,
        )

    unit_scale = (
        normalize_positive_float(units.scale_factor_to_meters, field_name="scale_factor_to_meters")
        if units.scale_applied and units.scale_factor_to_meters is not None
        else 1.0
    )

    try:
        scale_m = scale_matrix44(unit_scale, ezdxf_module=ezdxf_module) if unit_scale != 1.0 else None
        if transform_matrix is None and scale_m is None:
            root_wcs_matrix = identity_matrix44(ezdxf_module=ezdxf_module)
        else:
            root_wcs_matrix = chain_matrices(transform_matrix, scale_m, ezdxf_module=ezdxf_module)
        root_wcs_summary = analyze_matrix44(root_wcs_matrix, ezdxf_module=ezdxf_module).summary
    except DxfTransformDependencyError:
        return _rejected_result(
            code="DXF_EXTRACTION_INGESTION_FAILED",
            message="Runtime dependency 'ezdxf' is unavailable for DXF coordinate transformations",
            inspection=inspection,
            units=units,
            prior_diagnostics=unit_diags,
        )
    except Exception:
        return _rejected_result(
            code="DXF_EXTRACTION_INTERNAL_ERROR",
            message="Invalid transformation configuration during DXF geometry extraction setup",
            inspection=inspection,
            units=units,
            prior_diagnostics=unit_diags,
        )

    started_at = time.monotonic()
    max_handles = cfg.max_sample_handles_per_diagnostic
    layer_exact_vis, layer_upper_vis = _build_layer_visibility_lookup(inspection)

    primitives: list[ExtractedPrimitive] = []
    unsupported_records: list[UnsupportedEntityRecord] = []

    counts_by_kind: dict[str, int] = {}
    counts_by_source_type: dict[str, int] = {}
    skipped_annotation_counts: dict[str, int] = {}
    unextracted_geometry_counts: dict[str, int] = {}
    suspicious_entity_counts: dict[str, int] = {}

    annotation_buckets: dict[str, _BoundedHandleBucket] = {}
    deferred_buckets: dict[str, _BoundedHandleBucket] = {}
    unsupported_polyline_mode_buckets: dict[str, _BoundedHandleBucket] = {}
    suspicious_buckets: dict[str, _BoundedHandleBucket] = {}
    unsupported_buckets: dict[str, _BoundedHandleBucket] = {}
    malformed_buckets: dict[str, _BoundedHandleBucket] = {}
    degenerate_buckets: dict[str, _BoundedHandleBucket] = {}
    non_uniform_converted_buckets: dict[str, _BoundedHandleBucket] = {}
    missing_block_bucket = _BoundedHandleBucket(max_handles)
    missing_block_names: set[str] = set()
    xref_bucket = _BoundedHandleBucket(max_handles)
    skipped_xref_blocks_set: set[str] = set()
    minsert_expanded_bucket = _BoundedHandleBucket(max_handles)
    total_minsert_instances_expanded = 0

    nonzero_z_bucket = _BoundedHandleBucket(max_handles)
    nonzero_z_min: float | None = None
    nonzero_z_max: float | None = None

    def _bucket(mapping: dict[str, _BoundedHandleBucket], key: str) -> _BoundedHandleBucket:
        b = mapping.get(key)
        if b is None:
            b = _BoundedHandleBucket(max_handles)
            mapping[key] = b
        return b

    source_modelspace_entities = 0
    total_expanded_entities = 0
    block_expanded_seq = 0
    max_block_depth_reached = 0

    def _check_timeout() -> None:
        if (time.monotonic() - started_at) > cfg.max_processing_seconds:
            raise _ResourceLimitExceededError(
                code="DXF_EXTRACTION_TIMEOUT",
                message=(
                    "DXF geometry extraction exceeded configured "
                    f"max_processing_seconds={cfg.max_processing_seconds}"
                ),
                details={"max_processing_seconds": cfg.max_processing_seconds},
            )

    def _traverse_entities(
        entities: Iterable[Any],
        *,
        ctx: _TraversalContext,
        current_insert_matrix: Any | None,
        wcs_world_matrix: Any,
        wcs_transform_summary: TransformSummary,
    ) -> None:
        nonlocal source_modelspace_entities, total_expanded_entities, block_expanded_seq
        nonlocal max_block_depth_reached, total_minsert_instances_expanded
        nonlocal nonzero_z_min, nonzero_z_max

        for local_order_index, entity in enumerate(entities):
            _check_timeout()

            if total_expanded_entities >= cfg.max_expanded_entities:
                raise _ResourceLimitExceededError(
                    code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                    message=(
                        "DXF geometry extraction entity count exceeded configured "
                        f"max_expanded_entities={cfg.max_expanded_entities}"
                    ),
                    details={
                        "limit": "max_expanded_entities",
                        "max_expanded_entities": cfg.max_expanded_entities,
                    },
                )

            if ctx.depth == 0:
                source_modelspace_entities += 1
            total_expanded_entities += 1

            raw_dxftype = getattr(entity, "dxftype", None)
            if not callable(raw_dxftype):
                raise _FatalExtractionError(
                    code="DXF_EXTRACTION_INTERNAL_ERROR",
                    message="Encountered invalid DXF entity without dxftype()",
                )

            etype = str(raw_dxftype()).upper()
            counts_by_source_type[etype] = counts_by_source_type.get(etype, 0) + 1
            entity_handle = _extract_handle(entity)
            source_layer = _extract_layer(entity)
            resolved_layer = (
                ctx.resolved_parent_layer
                if (ctx.resolved_parent_layer is not None and source_layer == "0")
                else source_layer
            )

            if etype == "INSERT":
                dxf = getattr(entity, "dxf", None)
                if dxf is None:
                    _bucket(malformed_buckets, etype).add(entity_handle)
                    continue

                try:
                    raw_name = _read_dxf_attr(dxf, "name", required=True)
                    block_name = str(raw_name)
                    if not block_name.strip():
                        raise _MalformedEntityError("INSERT block name cannot be empty")
                    insert_pt = _read_point3_field(dxf, "insert")
                    xscale = _read_finite_float_field(dxf, "xscale", required=False, default=1.0)
                    yscale = _read_finite_float_field(dxf, "yscale", required=False, default=1.0)
                    zscale = _read_finite_float_field(dxf, "zscale", required=False, default=1.0)
                    rotation_deg = _read_finite_float_field(dxf, "rotation", required=False, default=0.0)
                    extrusion = _read_extrusion_field(dxf)
                    row_count = _read_positive_int_field(dxf, "row_count", default=1)
                    column_count = _read_positive_int_field(dxf, "column_count", default=1)
                    row_spacing = _read_finite_float_field(dxf, "row_spacing", required=False, default=0.0)
                    column_spacing = _read_finite_float_field(dxf, "column_spacing", required=False, default=0.0)
                    insert_invisible = _is_entity_invisible(dxf)
                except _MalformedEntityError:
                    _bucket(malformed_buckets, etype).add(entity_handle)
                    continue
                except _DegenerateEntityError:
                    _bucket(degenerate_buckets, etype).add(entity_handle)
                    continue

                block = _lookup_block(doc, block_name)
                if block is None:
                    unextracted_geometry_counts[etype] = unextracted_geometry_counts.get(etype, 0) + 1
                    missing_block_names.add(block_name)
                    missing_block_bucket.add(entity_handle)
                    if len(unsupported_records) < cfg.max_unsupported_entity_records:
                        unsupported_records.append(
                            UnsupportedEntityRecord(
                                entity_handle=entity_handle,
                                entity_type=etype,
                                category="unsupported_geometry",
                                resolved_layer=resolved_layer,
                                block_path=ctx.block_path,
                                insert_handle_path=ctx.insert_handle_path,
                                diagnostic_code="DXF_EXTRACTION_MISSING_BLOCK_DEF",
                            )
                        )
                    continue

                if _is_xref_block(block):
                    skipped_xref_blocks_set.add(block_name)
                    suspicious_entity_counts[etype] = suspicious_entity_counts.get(etype, 0) + 1
                    xref_bucket.add(entity_handle)
                    if len(unsupported_records) < cfg.max_unsupported_entity_records:
                        unsupported_records.append(
                            UnsupportedEntityRecord(
                                entity_handle=entity_handle,
                                entity_type=etype,
                                category="suspicious",
                                resolved_layer=resolved_layer,
                                block_path=ctx.block_path,
                                insert_handle_path=ctx.insert_handle_path,
                                diagnostic_code="DXF_EXTRACTION_XREF_SKIPPED",
                            )
                        )
                    continue

                try:
                    base_point = _read_block_base_point(block)
                except _MalformedEntityError:
                    _bucket(malformed_buckets, etype).add(entity_handle)
                    continue

                block_upper = block_name.upper()
                next_block_path = (*ctx.block_path, block_name)
                next_handle_path = (*ctx.insert_handle_path, entity_handle or "")

                if block_upper in ctx.active_block_stack_upper:
                    raise _FatalExtractionError(
                        code="DXF_EXTRACTION_CIRCULAR_BLOCK_REF",
                        message=f"Circular BLOCK reference detected involving '{block_name}'",
                        details={
                            "block_name": block_name,
                            "block_path": list(next_block_path),
                            "insert_handle_path": list(next_handle_path),
                        },
                    )

                next_depth = ctx.depth + 1
                if next_depth > cfg.max_block_depth:
                    raise _FatalExtractionError(
                        code="DXF_EXTRACTION_BLOCK_DEPTH_EXCEEDED",
                        message=(
                            f"Block nesting depth {next_depth} exceeds configured "
                            f"max_block_depth={cfg.max_block_depth}"
                        ),
                        details={
                            "block_name": block_name,
                            "depth": next_depth,
                            "max_block_depth": cfg.max_block_depth,
                            "block_path": list(next_block_path),
                            "insert_handle_path": list(next_handle_path),
                        },
                    )

                grid_count = row_count * column_count
                is_minsert = row_count > 1 or column_count > 1
                if grid_count > cfg.max_minsert_instances:
                    raise _ResourceLimitExceededError(
                        code="DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED",
                        message=(
                            f"MINSERT instance count ({grid_count} = {row_count}x{column_count}) exceeds "
                            f"configured max_minsert_instances={cfg.max_minsert_instances}"
                        ),
                        details={
                            "limit": "max_minsert_instances",
                            "max_minsert_instances": cfg.max_minsert_instances,
                            "row_count": row_count,
                            "column_count": column_count,
                            "instance_count": grid_count,
                            "block_name": block_name,
                        },
                    )

                insert_attribs = _read_insert_attribs(entity)
                merged_attribs = (
                    {**ctx.attribs, **insert_attribs}
                    if (ctx.attribs or insert_attribs)
                    else {}
                )
                max_block_depth_reached = max(max_block_depth_reached, next_depth)
                if is_minsert:
                    minsert_expanded_bucket.add(entity_handle)
                    total_minsert_instances_expanded += grid_count

                block_entities = list(block)
                if not block_entities:
                    continue

                next_root_block = ctx.root_block_name or block_name
                next_active_stack = (*ctx.active_block_stack_upper, block_upper)
                insert_is_visible = (
                    ctx.parent_is_visible
                    and (not insert_invisible)
                    and _is_layer_visible(resolved_layer, layer_exact_vis, layer_upper_vis)
                )

                for row_idx in range(row_count):
                    for col_idx in range(column_count):
                        _check_timeout()
                        local_m = _build_minsert_cell_matrix44(
                            base_point=base_point,
                            insert_point=insert_pt,
                            xscale=xscale,
                            yscale=yscale,
                            zscale=zscale,
                            rotation_deg=rotation_deg,
                            extrusion=extrusion,
                            row=row_idx,
                            col=col_idx,
                            row_spacing=row_spacing,
                            column_spacing=column_spacing,
                            ezdxf_module=ezdxf_module,
                        )
                        next_insert_matrix = (
                            local_m
                            if current_insert_matrix is None
                            else chain_matrices(local_m, current_insert_matrix, ezdxf_module=ezdxf_module)
                        )
                        next_wcs_matrix = (
                            chain_matrices(next_insert_matrix, scale_m, ezdxf_module=ezdxf_module)
                            if scale_m is not None
                            else next_insert_matrix
                        )
                        next_wcs_summary = analyze_matrix44(
                            next_wcs_matrix,
                            ezdxf_module=ezdxf_module,
                        ).summary
                        child_ctx = _TraversalContext(
                            resolved_parent_layer=resolved_layer,
                            root_block_name=next_root_block,
                            block_path=next_block_path,
                            insert_handle_path=next_handle_path,
                            minsert_grid_index=(row_idx, col_idx) if is_minsert else ctx.minsert_grid_index,
                            attribs=merged_attribs,
                            active_block_stack_upper=next_active_stack,
                            depth=next_depth,
                            parent_is_visible=insert_is_visible,
                        )
                        _traverse_entities(
                            block_entities,
                            ctx=child_ctx,
                            current_insert_matrix=next_insert_matrix,
                            wcs_world_matrix=next_wcs_matrix,
                            wcs_transform_summary=next_wcs_summary,
                        )
                continue

            if etype in SUPPORTED_DIRECT_PRIMITIVE_TYPES:
                dxf = getattr(entity, "dxf", None)
                if dxf is None:
                    _bucket(malformed_buckets, etype).add(entity_handle)
                    continue

                if ctx.depth == 0:
                    id_order_index = local_order_index
                else:
                    id_order_index = block_expanded_seq
                    block_expanded_seq += 1

                extracted: ExtractedPrimitive | None = None
                try:
                    entity_invisible = _is_entity_invisible(dxf)
                    entity_is_visible = (
                        ctx.parent_is_visible
                        and (not entity_invisible)
                        and _is_layer_visible(resolved_layer, layer_exact_vis, layer_upper_vis)
                    )
                    if etype == "LINE":
                        extracted, is_zero_len = _extract_line_primitive(
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            wcs_world_matrix=wcs_world_matrix,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                        if is_zero_len:
                            _bucket(degenerate_buckets, etype).add(entity_handle)
                    elif etype == "POINT":
                        extracted = _extract_point_primitive(
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            wcs_world_matrix=wcs_world_matrix,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                    elif etype == "ARC":
                        extracted, converted = _extract_arc_primitive(
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            transform_matrix=current_insert_matrix,
                            unit_scale=unit_scale,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                        if converted:
                            _bucket(non_uniform_converted_buckets, etype).add(entity_handle)
                    elif etype == "CIRCLE":
                        extracted, converted = _extract_circle_primitive(
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            transform_matrix=current_insert_matrix,
                            unit_scale=unit_scale,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                        if converted:
                            _bucket(non_uniform_converted_buckets, etype).add(entity_handle)
                    elif etype == "ELLIPSE":
                        extracted = _extract_ellipse_primitive(
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            transform_matrix=current_insert_matrix,
                            unit_scale=unit_scale,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                    elif etype == "LWPOLYLINE":
                        extracted, saw_degen, saw_non_unif = _extract_lwpolyline_primitive(
                            entity=entity,
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            transform_matrix=current_insert_matrix,
                            unit_scale=unit_scale,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            max_polyline_vertices=cfg.max_polyline_vertices,
                            started_at=started_at,
                            max_processing_seconds=cfg.max_processing_seconds,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                        if saw_degen:
                            _bucket(degenerate_buckets, etype).add(entity_handle)
                        if saw_non_unif:
                            _bucket(non_uniform_converted_buckets, etype).add(entity_handle)
                    elif etype == "POLYLINE":
                        extracted, saw_degen, saw_non_unif = _extract_polyline_primitive(
                            entity=entity,
                            dxf=dxf,
                            inspection=inspection,
                            entity_handle=entity_handle,
                            source_layer=source_layer,
                            resolved_layer=resolved_layer,
                            source_order_index=id_order_index,
                            transform_matrix=current_insert_matrix,
                            unit_scale=unit_scale,
                            wcs_world_matrix=wcs_world_matrix,
                            wcs_transform_summary=wcs_transform_summary,
                            ctx=ctx,
                            max_polyline_vertices=cfg.max_polyline_vertices,
                            started_at=started_at,
                            max_processing_seconds=cfg.max_processing_seconds,
                            ezdxf_module=ezdxf_module,
                            is_visible=entity_is_visible,
                        )
                        if saw_degen:
                            _bucket(degenerate_buckets, etype).add(entity_handle)
                        if saw_non_unif:
                            _bucket(non_uniform_converted_buckets, etype).add(entity_handle)
                except _MalformedEntityError:
                    _bucket(malformed_buckets, etype).add(entity_handle)
                    continue
                except _DegenerateEntityError:
                    _bucket(degenerate_buckets, etype).add(entity_handle)
                    continue
                except _DeferredPolylineError as deferred_poly:
                    unextracted_geometry_counts[etype] = unextracted_geometry_counts.get(etype, 0) + 1
                    _bucket(deferred_buckets, etype).add(entity_handle)
                    if len(unsupported_records) < cfg.max_unsupported_entity_records:
                        unsupported_records.append(
                            UnsupportedEntityRecord(
                                entity_handle=entity_handle,
                                entity_type=etype,
                                category="deferred_geometry",
                                resolved_layer=resolved_layer,
                                block_path=ctx.block_path,
                                insert_handle_path=ctx.insert_handle_path,
                                diagnostic_code="DXF_EXTRACTION_DEFERRED_ENTITIES",
                                polyline_mode=deferred_poly.polyline_mode,
                                relevant_flags=deferred_poly.relevant_flags,
                            )
                        )
                    continue
                except _UnsupportedPolylineModeError as bad_mode:
                    unextracted_geometry_counts[etype] = unextracted_geometry_counts.get(etype, 0) + 1
                    _bucket(unsupported_polyline_mode_buckets, bad_mode.polyline_mode).add(entity_handle)
                    if len(unsupported_records) < cfg.max_unsupported_entity_records:
                        unsupported_records.append(
                            UnsupportedEntityRecord(
                                entity_handle=entity_handle,
                                entity_type=etype,
                                category="unsupported_polyline_mode",
                                resolved_layer=resolved_layer,
                                block_path=ctx.block_path,
                                insert_handle_path=ctx.insert_handle_path,
                                diagnostic_code="DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE",
                                polyline_mode=bad_mode.polyline_mode,
                                relevant_flags=bad_mode.relevant_flags,
                            )
                        )
                    continue

                assert extracted is not None
                primitives.append(extracted)
                counts_by_kind[extracted.kind] = counts_by_kind.get(extracted.kind, 0) + 1

                prim_nonzero = False
                for pt in _extract_nonzero_z_points(extracted):
                    if has_nonzero_z(pt, tolerance=cfg.nonzero_z_tolerance):
                        prim_nonzero = True
                        z_val = pt[2]
                        nonzero_z_min = z_val if nonzero_z_min is None else min(nonzero_z_min, z_val)
                        nonzero_z_max = z_val if nonzero_z_max is None else max(nonzero_z_max, z_val)
                if prim_nonzero:
                    nonzero_z_bucket.add(entity_handle)

            elif etype in ANNOTATION_ENTITY_TYPES:
                skipped_annotation_counts[etype] = skipped_annotation_counts.get(etype, 0) + 1
                _bucket(annotation_buckets, etype).add(entity_handle)

            elif etype in DEFERRED_ENTITY_TYPES:
                unextracted_geometry_counts[etype] = unextracted_geometry_counts.get(etype, 0) + 1
                _bucket(deferred_buckets, etype).add(entity_handle)
                if len(unsupported_records) < cfg.max_unsupported_entity_records:
                    unsupported_records.append(
                        UnsupportedEntityRecord(
                            entity_handle=entity_handle,
                            entity_type=etype,
                            category="deferred_geometry",
                            resolved_layer=resolved_layer,
                            block_path=ctx.block_path,
                            insert_handle_path=ctx.insert_handle_path,
                            diagnostic_code="DXF_EXTRACTION_DEFERRED_ENTITIES",
                        )
                    )

            elif etype in _SUSPICIOUS_ENTITY_SET:
                suspicious_entity_counts[etype] = suspicious_entity_counts.get(etype, 0) + 1
                _bucket(suspicious_buckets, etype).add(entity_handle)
                if len(unsupported_records) < cfg.max_unsupported_entity_records:
                    unsupported_records.append(
                        UnsupportedEntityRecord(
                            entity_handle=entity_handle,
                            entity_type=etype,
                            category="suspicious",
                            resolved_layer=resolved_layer,
                            block_path=ctx.block_path,
                            insert_handle_path=ctx.insert_handle_path,
                            diagnostic_code="DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED",
                        )
                    )

            else:
                # Covers _UNSUPPORTED_GEOMETRY_SET and any unrecognized DXF entity type.
                unextracted_geometry_counts[etype] = unextracted_geometry_counts.get(etype, 0) + 1
                _bucket(unsupported_buckets, etype).add(entity_handle)
                if len(unsupported_records) < cfg.max_unsupported_entity_records:
                    unsupported_records.append(
                        UnsupportedEntityRecord(
                            entity_handle=entity_handle,
                            entity_type=etype,
                            category="unsupported_geometry",
                            resolved_layer=resolved_layer,
                            block_path=ctx.block_path,
                            insert_handle_path=ctx.insert_handle_path,
                            diagnostic_code="DXF_EXTRACTION_UNSUPPORTED_ENTITIES",
                        )
                    )

    try:
        _traverse_entities(
            doc.modelspace(),
            ctx=_TraversalContext(),
            current_insert_matrix=transform_matrix,
            wcs_world_matrix=root_wcs_matrix,
            wcs_transform_summary=root_wcs_summary,
        )
    except (_ResourceLimitExceededError, _FatalExtractionError) as fatal_exc:
        return _rejected_result(
            code=fatal_exc.code,
            message=fatal_exc.message,
            inspection=inspection,
            units=units,
            source_modelspace_entities=source_modelspace_entities,
            total_expanded_entities=total_expanded_entities,
            details=fatal_exc.details,
            prior_diagnostics=unit_diags,
        )
    except DxfTransformDependencyError:
        return _rejected_result(
            code="DXF_EXTRACTION_INGESTION_FAILED",
            message="Runtime dependency 'ezdxf' is unavailable for DXF coordinate transformations",
            inspection=inspection,
            units=units,
            source_modelspace_entities=source_modelspace_entities,
            total_expanded_entities=total_expanded_entities,
            prior_diagnostics=unit_diags,
        )
    except Exception:
        return _rejected_result(
            code="DXF_EXTRACTION_INTERNAL_ERROR",
            message="DXF geometry extraction failed unexpectedly during modelspace traversal",
            inspection=inspection,
            units=units,
            source_modelspace_entities=source_modelspace_entities,
            total_expanded_entities=total_expanded_entities,
            prior_diagnostics=unit_diags,
        )

    diagnostics: list[DxfDiagnostic] = list(unit_diags)

    for etype in sorted(non_uniform_converted_buckets):
        b = non_uniform_converted_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED",
                severity="warning",
                message=(
                    f"Converted {b.count} {etype} entit(ies) to analytic ellipse primitives "
                    "due to non-uniform scaling or shear"
                ),
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    for etype in sorted(malformed_buckets):
        b = malformed_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_MALFORMED_ENTITY",
                severity="warning",
                message=f"Skipped {b.count} malformed {etype} entit(ies) with invalid or non-finite geometry",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    for etype in sorted(degenerate_buckets):
        b = degenerate_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_DEGENERATE_GEOMETRY",
                severity="warning",
                message=f"Detected {b.count} degenerate {etype} entit(ies)",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    if missing_block_bucket.count > 0:
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_MISSING_BLOCK_DEF",
                severity="warning",
                message=f"Skipped {missing_block_bucket.count} INSERT entit(ies) referencing missing BLOCK definitions",
                entity_type_or_category="INSERT",
                count=missing_block_bucket.count,
                sample_handles=missing_block_bucket.sample_handles,
                max_sample_handles=max_handles,
                extra_details={"missing_block_names": sorted(missing_block_names)[:max_handles]},
            )
        )

    if xref_bucket.count > 0:
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_XREF_SKIPPED",
                severity="warning",
                message=f"Skipped {xref_bucket.count} external XREF INSERT entit(ies) without loading external files",
                entity_type_or_category="INSERT",
                count=xref_bucket.count,
                sample_handles=xref_bucket.sample_handles,
                max_sample_handles=max_handles,
                extra_details={"skipped_xref_blocks": sorted(skipped_xref_blocks_set)[:max_handles]},
            )
        )

    for etype in sorted(deferred_buckets):
        b = deferred_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_DEFERRED_ENTITIES",
                severity="warning",
                message=f"Deferred {b.count} {etype} entit(ies) outside P2.2 direct/ordinary geometry scope",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    for poly_mode in sorted(unsupported_polyline_mode_buckets):
        b = unsupported_polyline_mode_buckets[poly_mode]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_UNSUPPORTED_POLYLINE_MODE",
                severity="warning",
                message=f"Skipped {b.count} unsupported POLYLINE entit(ies) with mode '{poly_mode}'",
                entity_type_or_category=poly_mode,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
                category_key="category",
                extra_details={"entity_type": "POLYLINE", "polyline_mode": poly_mode},
            )
        )

    for etype in sorted(unsupported_buckets):
        b = unsupported_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_UNSUPPORTED_ENTITIES",
                severity="warning",
                message=f"Skipped {b.count} unsupported geometry entit(ies) of type {etype}",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    for etype in sorted(suspicious_buckets):
        b = suspicious_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED",
                severity="warning",
                message=f"Skipped {b.count} suspicious/external entit(ies) of type {etype}",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    for etype in sorted(annotation_buckets):
        b = annotation_buckets[etype]
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED",
                severity="info",
                message=f"Skipped {b.count} annotation entit(ies) of type {etype}",
                entity_type_or_category=etype,
                count=b.count,
                sample_handles=b.sample_handles,
                max_sample_handles=max_handles,
            )
        )

    if minsert_expanded_bucket.count > 0:
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_MINSERT_EXPANDED",
                severity="info",
                message=(
                    f"Expanded {minsert_expanded_bucket.count} MINSERT array entit(ies) "
                    f"({total_minsert_instances_expanded} grid instance(s))"
                ),
                entity_type_or_category="INSERT",
                count=minsert_expanded_bucket.count,
                sample_handles=minsert_expanded_bucket.sample_handles,
                max_sample_handles=max_handles,
                extra_details={"total_instances": total_minsert_instances_expanded},
            )
        )

    if nonzero_z_bucket.count > 0 and nonzero_z_min is not None and nonzero_z_max is not None:
        diagnostics.append(
            build_aggregated_diagnostic(
                code="DXF_EXTRACTION_NONZERO_Z_DETECTED",
                severity="info",
                message=(
                    f"Detected {nonzero_z_bucket.count} extracted primitive(s) with non-zero Z "
                    f"(tolerance={cfg.nonzero_z_tolerance}; min_z={nonzero_z_min}, max_z={nonzero_z_max})"
                ),
                entity_type_or_category="3d_geometry",
                count=nonzero_z_bucket.count,
                sample_handles=nonzero_z_bucket.sample_handles,
                max_sample_handles=max_handles,
                category_key="category",
                extra_details={
                    "min_z": nonzero_z_min,
                    "max_z": nonzero_z_max,
                    "tolerance": cfg.nonzero_z_tolerance,
                },
            )
        )

    if not primitives:
        diagnostics.append(
            DxfDiagnostic(
                code="DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED",
                severity="warning",
                message="No geometric primitives were extracted from DXF modelspace",
                details={"source_modelspace_entities": source_modelspace_entities},
            )
        )

    sorted_unsupported = tuple(
        sorted(
            unsupported_records,
            key=lambda r: (
                r.category,
                r.entity_type,
                r.polyline_mode or "",
                r.block_path,
                r.insert_handle_path,
                r.entity_handle or "",
                r.resolved_layer,
            ),
        )
    )
    status = "ok_with_warnings" if any(d.severity == "warning" for d in diagnostics) else "ok"

    return DxfGeometryExtractionResult(
        status=status,
        primary_error_code=None,
        inspection=inspection,
        units=units,
        primitives=tuple(primitives),
        statistics=DxfExtractionStatistics(
            source_modelspace_entities=source_modelspace_entities,
            total_expanded_entities=total_expanded_entities,
            extracted_primitive_count=len(primitives),
            counts_by_primitive_kind=counts_by_kind,
            counts_by_source_entity_type=counts_by_source_type,
            max_block_depth_reached=max_block_depth_reached,
            skipped_annotation_counts=skipped_annotation_counts,
            unextracted_geometry_counts=unextracted_geometry_counts,
            suspicious_entity_counts=suspicious_entity_counts,
            skipped_xref_blocks=tuple(sorted(skipped_xref_blocks_set)),
        ),
        unsupported_entities=sorted_unsupported,
        diagnostics=tuple(diagnostics),
    )


def extract_dxf_geometry_from_document_or_raise(
    doc: Any,
    inspection: DxfInspectionReport,
    config: DxfGeometryExtractionConfig | None = None,
    *,
    transform_matrix: Any | None = None,
    ezdxf_module: Any | None = None,
) -> DxfGeometryExtractionResult:
    """Run extract_dxf_geometry_from_document and raise DxfExtractionError if rejected."""
    result = extract_dxf_geometry_from_document(
        doc,
        inspection,
        config=config,
        transform_matrix=transform_matrix,
        ezdxf_module=ezdxf_module,
    )
    if not result.ok:
        raise DxfExtractionError(result)
    return result


def extract_dxf_geometry(
    source: DxfInput | bytes | bytearray | memoryview | Any,
    config: DxfGeometryExtractionConfig | None = None,
    *,
    ezdxf_module: Any | None = None,
) -> DxfGeometryExtractionResult:
    """Single-parse DXF validation, inspection, and geometry extraction entry point."""
    cfg = config or DxfGeometryExtractionConfig()
    _validate_runtime_extraction_config(cfg)
    inspection, doc = _load_and_inspect_dxf(
        source,
        config=cfg.inspection_config,
        ezdxf_module=ezdxf_module,
    )
    if not inspection.ok or doc is None:
        units = resolve_extraction_units(
            inspection.units,
            confirmed_unit_override=cfg.confirmed_unit_override,
            unit_override_source=cfg.unit_override_source,
        )
        return _rejected_result(
            code="DXF_EXTRACTION_INGESTION_FAILED",
            message=(
                "Cannot extract DXF geometry because P2.1 inspection rejected input "
                f"({inspection.primary_error_code or 'unknown'})"
            ),
            inspection=inspection,
            units=units,
            details={"inspection_error_code": inspection.primary_error_code},
        )
    return extract_dxf_geometry_from_document(
        doc,
        inspection,
        config=cfg,
        ezdxf_module=ezdxf_module,
    )


def extract_dxf_geometry_or_raise(
    source: DxfInput | bytes | bytearray | memoryview | Any,
    config: DxfGeometryExtractionConfig | None = None,
    *,
    ezdxf_module: Any | None = None,
) -> DxfGeometryExtractionResult:
    """Run extract_dxf_geometry and raise DxfExtractionError if rejected."""
    result = extract_dxf_geometry(
        source,
        config=config,
        ezdxf_module=ezdxf_module,
    )
    if not result.ok:
        raise DxfExtractionError(result)
    return result


__all__ = [
    "ANNOTATION_ENTITY_TYPES",
    "DEFERRED_ENTITY_TYPES",
    "DxfExtractionError",
    "SUPPORTED_DIRECT_PRIMITIVE_TYPES",
    "extract_dxf_geometry",
    "extract_dxf_geometry_from_document",
    "extract_dxf_geometry_from_document_or_raise",
    "extract_dxf_geometry_or_raise",
]
