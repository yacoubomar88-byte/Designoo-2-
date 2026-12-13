from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable, Literal

from designoo_dxf.extraction_types import (
    Point3D,
    TransformSummary,
    normalize_finite_float,
    normalize_point3,
    normalize_positive_float,
    normalize_unit_vector3,
)

DEFAULT_CONFORMAL_REL_TOL = 1e-6
DEFAULT_SINGULAR_TOL = 1e-12


class DxfTransformDependencyError(RuntimeError):
    """Raised when ezdxf runtime geometry utilities are unavailable."""


def _require_ezdxf_math(ezdxf_module: Any | None = None) -> Any:
    if ezdxf_module is not None:
        return ezdxf_module.math if hasattr(ezdxf_module, "math") else ezdxf_module
    try:
        import ezdxf.math as ezdxf_math  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DxfTransformDependencyError(
            "Runtime dependency 'ezdxf' is required for DXF coordinate transformations"
        ) from exc
    return ezdxf_math


def _vec_sub(a: Point3D, b: Point3D) -> Point3D:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vec_dot(a: Point3D, b: Point3D) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vec_cross(a: Point3D, b: Point3D) -> Point3D:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _vec_norm(v: Point3D) -> float:
    return math.sqrt(_vec_dot(v, v))


def canonicalize_plane_normal(normal: Any) -> Point3D:
    """Return a canonical unit plane normal with deterministic hemisphere sign."""
    nx, ny, nz = normalize_unit_vector3(normal, field_name="plane_normal")
    eps = 1e-12
    if nz < -eps or (abs(nz) <= eps and (ny < -eps or (abs(ny) <= eps and nx < -eps))):
        nx, ny, nz = (-nx, -ny, -nz)
    return (
        normalize_finite_float(nx, field_name="plane_normal[0]"),
        normalize_finite_float(ny, field_name="plane_normal[1]"),
        normalize_finite_float(nz, field_name="plane_normal[2]"),
    )


def validate_extrusion(extrusion: Any = (0.0, 0.0, 1.0)) -> Point3D:
    """Validate and return a finite, non-zero unit extrusion vector."""
    return normalize_unit_vector3(extrusion, field_name="extrusion")


def matrix44_row_major(matrix: Any) -> tuple[float, ...]:
    """Extract 16 finite row-major floats from a Matrix44 without mutating it."""
    if not hasattr(matrix, "get_row"):
        raise TypeError(f"Expected ezdxf Matrix44-compatible object, got {type(matrix).__name__}")
    entries: list[float] = []
    for row_idx in range(4):
        row = tuple(matrix.get_row(row_idx))
        if len(row) != 4:
            raise ValueError(f"Matrix44 row {row_idx} must have 4 elements, got {len(row)}")
        for col_idx, val in enumerate(row):
            entries.append(
                normalize_finite_float(val, field_name=f"matrix[{row_idx},{col_idx}]")
            )
    return tuple(entries)


def validate_matrix44(matrix: Any, *, ezdxf_module: Any | None = None) -> Any:
    """Validate all 16 entries of a Matrix44 (or 16-float sequence) and return a fresh Matrix44 copy."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    if isinstance(matrix, ezdxf_math.Matrix44):
        _ = matrix44_row_major(matrix)
        return matrix.copy()

    if isinstance(matrix, (tuple, list)):
        if len(matrix) == 16 and all(not isinstance(item, (tuple, list)) for item in matrix):
            vals = tuple(
                normalize_finite_float(v, field_name=f"matrix[{idx}]")
                for idx, v in enumerate(matrix)
            )
            return ezdxf_math.Matrix44(vals)
        if len(matrix) == 4:
            vals_list: list[float] = []
            for r_idx, row in enumerate(matrix):
                row_t = tuple(row)
                if len(row_t) != 4:
                    raise ValueError(f"Matrix44 row {r_idx} must have 4 entries")
                for c_idx, val in enumerate(row_t):
                    vals_list.append(
                        normalize_finite_float(val, field_name=f"matrix[{r_idx},{c_idx}]")
                    )
            return ezdxf_math.Matrix44(tuple(vals_list))

    raise TypeError(f"Expected Matrix44 or 4x4/16-element numeric sequence, got {type(matrix).__name__}")


def identity_matrix44(*, ezdxf_module: Any | None = None) -> Any:
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    return ezdxf_math.Matrix44()


def scale_matrix44(scale_factor: float, *, ezdxf_module: Any | None = None) -> Any:
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    s = normalize_positive_float(scale_factor, field_name="scale_factor")
    return ezdxf_math.Matrix44.scale(s, s, s)


def ocs_to_wcs_matrix44(
    extrusion: Point3D = (0.0, 0.0, 1.0),
    *,
    ezdxf_module: Any | None = None,
) -> Any:
    """Construct OCS-to-WCS Matrix44 via Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz).

    CRITICAL VERIFIED BEHAVIOR (ezdxf 1.4.5):
    OCS exposes ux, uy, uz, to_wcs(), and from_wcs() (no .matrix property).
    Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz) directly returns the OCS-to-WCS
    transformation matrix. Do NOT call .transpose().
    """
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    ext = validate_extrusion(extrusion)
    ocs = ezdxf_math.OCS(ext)
    m = ezdxf_math.Matrix44.ucs(ocs.ux, ocs.uy, ocs.uz)
    _ = matrix44_row_major(m)
    return m


def chain_matrices(*matrices: Any, ezdxf_module: Any | None = None) -> Any:
    """Compose matrices left-to-right using ezdxf row-vector Matrix44.chain().

    Under row-vector post-multiplication (v' = v @ M), chain_matrices(m1, m2)
    applies m1 FIRST, then m2 (e.g. child_matrix then parent_matrix).
    """
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    validated = [validate_matrix44(m, ezdxf_module=ezdxf_math) for m in matrices if m is not None]
    if not validated:
        return ezdxf_math.Matrix44()
    if len(validated) == 1:
        return validated[0]
    composed = ezdxf_math.Matrix44.chain(*validated)
    _ = matrix44_row_major(composed)
    return composed


def build_insert_matrix44(
    *,
    insert_point: Point3D = (0.0, 0.0, 0.0),
    xscale: float = 1.0,
    yscale: float = 1.0,
    zscale: float = 1.0,
    rotation_deg: float = 0.0,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    ezdxf_module: Any | None = None,
) -> Any:
    """Build DXF INSERT block-to-parent Matrix44 (Scale -> RotateZ -> Translate -> OCS-to-WCS)."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    tx, ty, tz = normalize_point3(insert_point, field_name="insert_point")
    sx = normalize_finite_float(xscale, field_name="xscale")
    sy = normalize_finite_float(yscale, field_name="yscale")
    sz = normalize_finite_float(zscale, field_name="zscale")
    rot_rad = math.radians(normalize_finite_float(rotation_deg, field_name="rotation_deg"))
    ext = validate_extrusion(extrusion)

    steps = [
        ezdxf_math.Matrix44.scale(sx, sy, sz),
        ezdxf_math.Matrix44.z_rotate(rot_rad),
        ezdxf_math.Matrix44.translate(tx, ty, tz),
    ]
    if ext != (0.0, 0.0, 1.0):
        steps.append(ocs_to_wcs_matrix44(ext, ezdxf_module=ezdxf_math))
    return chain_matrices(*steps, ezdxf_module=ezdxf_math)


def minsert_instance_matrix44(
    insert_matrix: Any,
    *,
    row: int = 0,
    col: int = 0,
    row_spacing: float = 0.0,
    column_spacing: float = 0.0,
    ezdxf_module: Any | None = None,
) -> Any:
    """Compose a deterministic MINSERT grid offset before an INSERT matrix in row-vector order."""
    if isinstance(row, bool) or isinstance(col, bool) or not isinstance(row, int) or not isinstance(col, int):
        raise ValueError("MINSERT row and col must be integers")
    if row < 0 or col < 0:
        raise ValueError("MINSERT row and col must be >= 0")
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    dx = col * normalize_finite_float(column_spacing, field_name="column_spacing")
    dy = row * normalize_finite_float(row_spacing, field_name="row_spacing")
    base_m = validate_matrix44(insert_matrix, ezdxf_module=ezdxf_math)
    if dx == 0.0 and dy == 0.0:
        return base_m
    return chain_matrices(ezdxf_math.Matrix44.translate(dx, dy, 0.0), base_m, ezdxf_module=ezdxf_math)


def ocs_to_world_matrix44(
    extrusion: Point3D = (0.0, 0.0, 1.0),
    insert_matrix: Any | None = None,
    *,
    unit_scale: float = 1.0,
    ezdxf_module: Any | None = None,
) -> Any:
    """Compose OCS-to-WCS -> optional INSERT Matrix44 -> optional metric unit scale."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    ocs_m = ocs_to_wcs_matrix44(extrusion, ezdxf_module=ezdxf_math)
    steps: list[Any] = [ocs_m]
    if insert_matrix is not None:
        steps.append(validate_matrix44(insert_matrix, ezdxf_module=ezdxf_math))
    unit_s = normalize_positive_float(unit_scale, field_name="unit_scale")
    if unit_s != 1.0:
        steps.append(scale_matrix44(unit_s, ezdxf_module=ezdxf_math))
    return chain_matrices(*steps, ezdxf_module=ezdxf_math)


@dataclass(frozen=True, slots=True)
class MatrixAnalysis:
    scale_x: float
    scale_y: float
    scale_z: float
    determinant_3x3: float
    is_identity: bool
    is_mirrored: bool
    has_non_uniform_scale: bool
    is_2d_conformal: bool
    is_singular_2d: bool
    is_singular_3d: bool
    summary: TransformSummary


def analyze_matrix44(
    matrix: Any,
    *,
    rel_tol: float = DEFAULT_CONFORMAL_REL_TOL,
    singular_tol: float = DEFAULT_SINGULAR_TOL,
    ezdxf_module: Any | None = None,
) -> MatrixAnalysis:
    """Inspect scaling, mirroring, orthogonality, and singularity of a Matrix44."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    m = validate_matrix44(matrix, ezdxf_module=ezdxf_math)

    ex = tuple(float(c) for c in m.transform_direction((1.0, 0.0, 0.0)))
    ey = tuple(float(c) for c in m.transform_direction((0.0, 1.0, 0.0)))
    ez = tuple(float(c) for c in m.transform_direction((0.0, 0.0, 1.0)))

    sx = normalize_finite_float(_vec_norm(ex), field_name="scale_x")  # type: ignore[arg-type]
    sy = normalize_finite_float(_vec_norm(ey), field_name="scale_y")  # type: ignore[arg-type]
    sz = normalize_finite_float(_vec_norm(ez), field_name="scale_z")  # type: ignore[arg-type]

    cross_xy = _vec_cross(ex, ey)  # type: ignore[arg-type]
    norm_xy = _vec_norm(cross_xy)
    det_3x3 = normalize_finite_float(_vec_dot(cross_xy, ez), field_name="determinant_3x3")  # type: ignore[arg-type]

    is_singular_2d = sx <= singular_tol or sy <= singular_tol or norm_xy <= singular_tol
    is_singular_3d = is_singular_2d or sz <= singular_tol or abs(det_3x3) <= singular_tol
    is_mirrored = det_3x3 < -singular_tol

    if is_singular_2d:
        is_2d_conformal = False
    else:
        max_s2 = max(sx, sy)
        dot_xy = _vec_dot(ex, ey)  # type: ignore[arg-type]
        scale_uniform_2d = abs(sx - sy) / max_s2 <= rel_tol
        ortho_2d = abs(dot_xy) / (sx * sy) <= rel_tol
        is_2d_conformal = scale_uniform_2d and ortho_2d

    if is_singular_3d:
        has_non_uniform_scale = True
    else:
        max_s3 = max(sx, sy, sz)
        dot_xy = _vec_dot(ex, ey)  # type: ignore[arg-type]
        dot_yz = _vec_dot(ey, ez)  # type: ignore[arg-type]
        dot_xz = _vec_dot(ex, ez)  # type: ignore[arg-type]
        uniform_3d = (max(abs(sx - sy), abs(sy - sz), abs(sx - sz)) / max_s3) <= rel_tol
        ortho_3d = (
            abs(dot_xy) / (sx * sy) <= rel_tol
            and abs(dot_yz) / (sy * sz) <= rel_tol
            and abs(dot_xz) / (sx * sz) <= rel_tol
        )
        has_non_uniform_scale = not (uniform_3d and ortho_3d)

    row_major = matrix44_row_major(m)
    ident = (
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
    is_identity = all(abs(a - b) <= 1e-12 for a, b in zip(row_major, ident))

    summary = TransformSummary(
        is_identity=is_identity,
        has_non_uniform_scale=has_non_uniform_scale,
        is_mirrored=is_mirrored,
        matrix44_row_major=row_major,
    )
    return MatrixAnalysis(
        scale_x=sx,
        scale_y=sy,
        scale_z=sz,
        determinant_3x3=det_3x3,
        is_identity=is_identity,
        is_mirrored=is_mirrored,
        has_non_uniform_scale=has_non_uniform_scale,
        is_2d_conformal=is_2d_conformal,
        is_singular_2d=is_singular_2d,
        is_singular_3d=is_singular_3d,
        summary=summary,
    )


def transform_point(matrix: Any, point: Any, *, ezdxf_module: Any | None = None) -> Point3D:
    """Transform a 3D point via validated Matrix44 without mutating caller inputs."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    m = validate_matrix44(matrix, ezdxf_module=ezdxf_math)
    pt = normalize_point3(point, field_name="point")
    out = m.transform(pt)
    return normalize_point3((out[0], out[1], out[2]), field_name="transformed_point")


def transform_points(
    matrix: Any,
    points: Iterable[Any],
    *,
    ezdxf_module: Any | None = None,
) -> tuple[Point3D, ...]:
    """Transform an iterable of 3D points via a single validated Matrix44."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    m = validate_matrix44(matrix, ezdxf_module=ezdxf_math)
    result: list[Point3D] = []
    for idx, raw_pt in enumerate(points):
        pt = normalize_point3(raw_pt, field_name=f"points[{idx}]")
        out = m.transform(pt)
        result.append(normalize_point3((out[0], out[1], out[2]), field_name=f"transformed_points[{idx}]"))
    return tuple(result)


def transform_direction(matrix: Any, vector: Any, *, ezdxf_module: Any | None = None) -> Point3D:
    """Transform a 3D direction vector via Matrix44 (translation ignored)."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    m = validate_matrix44(matrix, ezdxf_module=ezdxf_math)
    vec = normalize_point3(vector, field_name="vector")
    out = m.transform_direction(vec)
    return normalize_point3((out[0], out[1], out[2]), field_name="transformed_vector")


def ocs_point_to_wcs(
    point_ocs: Any,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    *,
    ezdxf_module: Any | None = None,
) -> Point3D:
    """Convert an OCS point (x, y, elevation) to WCS via ezdxf.math.OCS."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    pt = normalize_point3(point_ocs, field_name="point_ocs")
    ext = validate_extrusion(extrusion)
    out = ezdxf_math.OCS(ext).to_wcs(pt)
    return normalize_point3((out[0], out[1], out[2]), field_name="wcs_point")


@dataclass(frozen=True, slots=True)
class TransformedArcGeometry:
    center_xyz: Point3D
    radius: float
    start_angle_deg: float
    end_angle_deg: float
    start_xyz: Point3D
    end_xyz: Point3D
    normal_xyz: Point3D
    ocs_x_axis_xyz: Point3D
    sweep_angle_deg: float
    is_ccw: bool
    kind: Literal["arc"] = "arc"


@dataclass(frozen=True, slots=True)
class TransformedCircleGeometry:
    center_xyz: Point3D
    radius: float
    normal_xyz: Point3D
    kind: Literal["circle"] = "circle"


@dataclass(frozen=True, slots=True)
class TransformedEllipseGeometry:
    center_xyz: Point3D
    major_axis_xyz: Point3D
    minor_axis_xyz: Point3D
    ratio: float
    start_param: float
    end_param: float
    normal_xyz: Point3D
    is_full_ellipse: bool
    start_xyz: Point3D
    end_xyz: Point3D
    was_converted_from_circular: bool = False
    kind: Literal["ellipse"] = "ellipse"


def _compute_world_arc_is_ccw(
    center_xyz: Point3D,
    start_xyz: Point3D,
    mid_xyz: Point3D,
    end_xyz: Point3D,
    normal_xyz: Point3D,
) -> bool:
    v1 = _vec_sub(start_xyz, center_xyz)
    v2 = _vec_sub(mid_xyz, center_xyz)
    v3 = _vec_sub(end_xyz, center_xyz)
    c1 = _vec_cross(v1, v2)
    c2 = _vec_cross(v2, v3)
    cross_sum = (c1[0] + c2[0], c1[1] + c2[1], c1[2] + c2[2])
    return _vec_dot(cross_sum, normal_xyz) >= 0.0


def _angle_in_ocs_deg(point_xyz: Point3D, center_xyz: Point3D, ocs: Any) -> float:
    rel = _vec_sub(point_xyz, center_xyz)
    ux = (float(ocs.ux[0]), float(ocs.ux[1]), float(ocs.ux[2]))
    uy = (float(ocs.uy[0]), float(ocs.uy[1]), float(ocs.uy[2]))
    x = _vec_dot(rel, ux)
    y = _vec_dot(rel, uy)
    deg = math.degrees(math.atan2(y, x))
    if deg < 0.0:
        deg += 360.0
    return normalize_finite_float(0.0 if abs(deg - 360.0) <= 1e-12 else deg, field_name="angle_deg")


def _extract_construction_ellipse_geometry(
    ct: Any,
    *,
    start_xyz: Point3D | None = None,
    end_xyz: Point3D | None = None,
    was_converted_from_circular: bool = False,
) -> TransformedEllipseGeometry:
    center_xyz = normalize_point3((ct.center[0], ct.center[1], ct.center[2]), field_name="center_xyz")
    major_xyz = normalize_point3((ct.major_axis[0], ct.major_axis[1], ct.major_axis[2]), field_name="major_axis_xyz")
    minor_xyz = normalize_point3((ct.minor_axis[0], ct.minor_axis[1], ct.minor_axis[2]), field_name="minor_axis_xyz")
    maj_len = _vec_norm(major_xyz)
    min_len = _vec_norm(minor_xyz)
    if maj_len <= DEFAULT_SINGULAR_TOL or min_len <= DEFAULT_SINGULAR_TOL:
        raise ValueError("Transformed ellipse has degenerate zero-length axis")

    ratio_val = normalize_positive_float(ct.ratio, field_name="ratio")
    if ratio_val > 1.0 + 1e-9:
        raise ValueError(f"Transformed ellipse ratio must be <= 1.0, got {ratio_val!r}")
    ratio_clamped = min(1.0, ratio_val)

    start_param = normalize_finite_float(ct.start_param, field_name="start_param")
    end_param = normalize_finite_float(ct.end_param, field_name="end_param")
    normal_xyz = normalize_unit_vector3(
        (ct.extrusion[0], ct.extrusion[1], ct.extrusion[2]),
        field_name="normal_xyz",
    )

    span = abs(end_param - start_param)
    is_full = abs(span - math.tau) <= 1e-6 or (abs(span) <= 1e-9 and start_param != end_param)
    if start_xyz is None:
        sp = ct.start_point
        start_xyz = normalize_point3((sp[0], sp[1], sp[2]), field_name="start_xyz")
    if end_xyz is None:
        ep = ct.end_point
        end_xyz = normalize_point3((ep[0], ep[1], ep[2]), field_name="end_xyz")

    if not is_full:
        p_start_eval: Point3D = (
            center_xyz[0] + math.cos(start_param) * major_xyz[0] + math.sin(start_param) * minor_xyz[0],
            center_xyz[1] + math.cos(start_param) * major_xyz[1] + math.sin(start_param) * minor_xyz[1],
            center_xyz[2] + math.cos(start_param) * major_xyz[2] + math.sin(start_param) * minor_xyz[2],
        )
        if _vec_norm(_vec_sub(p_start_eval, end_xyz)) + 1e-9 < _vec_norm(_vec_sub(p_start_eval, start_xyz)):
            u_start = (-end_param) % math.tau
            u_end = (-start_param) % math.tau
            if abs(u_start - math.tau) <= 1e-12:
                u_start = 0.0
            if abs(u_end - math.tau) <= 1e-12:
                u_end = 0.0
            start_param = normalize_finite_float(u_start, field_name="start_param")
            end_param = normalize_finite_float(u_end, field_name="end_param")
            minor_xyz = (
                normalize_finite_float(-minor_xyz[0], field_name="minor_axis_xyz[0]"),
                normalize_finite_float(-minor_xyz[1], field_name="minor_axis_xyz[1]"),
                normalize_finite_float(-minor_xyz[2], field_name="minor_axis_xyz[2]"),
            )
            normal_xyz = (
                normalize_finite_float(-normal_xyz[0], field_name="normal_xyz[0]"),
                normalize_finite_float(-normal_xyz[1], field_name="normal_xyz[1]"),
                normalize_finite_float(-normal_xyz[2], field_name="normal_xyz[2]"),
            )

    return TransformedEllipseGeometry(
        center_xyz=center_xyz,
        major_axis_xyz=major_xyz,
        minor_axis_xyz=minor_xyz,
        ratio=ratio_clamped,
        start_param=start_param,
        end_param=end_param,
        normal_xyz=normal_xyz,
        is_full_ellipse=is_full,
        start_xyz=start_xyz,
        end_xyz=end_xyz,
        was_converted_from_circular=was_converted_from_circular,
    )


def transform_arc_from_ocs(
    center_ocs: Point3D,
    radius: float,
    start_angle_deg: float,
    end_angle_deg: float,
    *,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    insert_matrix: Any | None = None,
    unit_scale: float = 1.0,
    rel_tol: float = DEFAULT_CONFORMAL_REL_TOL,
    ezdxf_module: Any | None = None,
) -> TransformedArcGeometry | TransformedEllipseGeometry:
    """Transform an OCS ARC into WCS, promoting non-uniformly scaled arcs to analytic ellipses."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    cx, cy, cz = normalize_point3(center_ocs, field_name="center_ocs")
    r = normalize_positive_float(radius, field_name="radius")
    a0 = normalize_finite_float(start_angle_deg, field_name="start_angle_deg")
    a1 = normalize_finite_float(end_angle_deg, field_name="end_angle_deg")

    sweep_deg = (a1 - a0) % 360.0
    if sweep_deg <= 1e-9:
        sweep_deg = 360.0
    mid_deg = a0 + 0.5 * sweep_deg

    m_total = ocs_to_world_matrix44(
        extrusion,
        insert_matrix=insert_matrix,
        unit_scale=unit_scale,
        ezdxf_module=ezdxf_math,
    )
    analysis = analyze_matrix44(m_total, rel_tol=rel_tol, ezdxf_module=ezdxf_math)
    if analysis.is_singular_2d:
        raise ValueError("Singular 2D transformation cannot transform ARC geometry")

    start_ocs = (cx + r * math.cos(math.radians(a0)), cy + r * math.sin(math.radians(a0)), cz)
    mid_ocs = (cx + r * math.cos(math.radians(mid_deg)), cy + r * math.sin(math.radians(mid_deg)), cz)
    end_ocs = (cx + r * math.cos(math.radians(a1)), cy + r * math.sin(math.radians(a1)), cz)

    start_xyz = transform_point(m_total, start_ocs, ezdxf_module=ezdxf_math)
    end_xyz = transform_point(m_total, end_ocs, ezdxf_module=ezdxf_math)

    if analysis.is_2d_conformal:
        center_xyz = transform_point(m_total, (cx, cy, cz), ezdxf_module=ezdxf_math)
        mid_xyz = transform_point(m_total, mid_ocs, ezdxf_module=ezdxf_math)
        ex = transform_direction(m_total, (1.0, 0.0, 0.0), ezdxf_module=ezdxf_math)
        ey = transform_direction(m_total, (0.0, 1.0, 0.0), ezdxf_module=ezdxf_math)
        normal_xyz = canonicalize_plane_normal(_vec_cross(ex, ey))
        arc_ocs = ezdxf_math.OCS(normal_xyz)
        ocs_x_axis = normalize_unit_vector3(
            (arc_ocs.ux[0], arc_ocs.ux[1], arc_ocs.ux[2]),
            field_name="ocs_x_axis_xyz",
        )
        is_ccw = _compute_world_arc_is_ccw(center_xyz, start_xyz, mid_xyz, end_xyz, normal_xyz)
        return TransformedArcGeometry(
            center_xyz=center_xyz,
            radius=normalize_positive_float(r * analysis.scale_x, field_name="radius_world"),
            start_angle_deg=_angle_in_ocs_deg(start_xyz, center_xyz, arc_ocs),
            end_angle_deg=_angle_in_ocs_deg(end_xyz, center_xyz, arc_ocs),
            start_xyz=start_xyz,
            end_xyz=end_xyz,
            normal_xyz=normal_xyz,
            ocs_x_axis_xyz=ocs_x_axis,
            sweep_angle_deg=normalize_positive_float(sweep_deg, field_name="sweep_angle_deg"),
            is_ccw=is_ccw,
        )

    ct = ezdxf_math.ConstructionEllipse.from_arc(
        center=(cx, cy, cz),
        radius=r,
        extrusion=(0.0, 0.0, 1.0),
        start_angle=a0,
        end_angle=a1,
        ccw=True,
    )
    ct.transform(m_total)
    return _extract_construction_ellipse_geometry(
        ct,
        start_xyz=start_xyz,
        end_xyz=end_xyz,
        was_converted_from_circular=True,
    )


def transform_circle_from_ocs(
    center_ocs: Point3D,
    radius: float,
    *,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    insert_matrix: Any | None = None,
    unit_scale: float = 1.0,
    rel_tol: float = DEFAULT_CONFORMAL_REL_TOL,
    ezdxf_module: Any | None = None,
) -> TransformedCircleGeometry | TransformedEllipseGeometry:
    """Transform an OCS CIRCLE into WCS, promoting non-uniformly scaled circles to analytic ellipses."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    cx, cy, cz = normalize_point3(center_ocs, field_name="center_ocs")
    r = normalize_positive_float(radius, field_name="radius")

    m_total = ocs_to_world_matrix44(
        extrusion,
        insert_matrix=insert_matrix,
        unit_scale=unit_scale,
        ezdxf_module=ezdxf_math,
    )
    analysis = analyze_matrix44(m_total, rel_tol=rel_tol, ezdxf_module=ezdxf_math)
    if analysis.is_singular_2d:
        raise ValueError("Singular 2D transformation cannot transform CIRCLE geometry")

    if analysis.is_2d_conformal:
        center_xyz = transform_point(m_total, (cx, cy, cz), ezdxf_module=ezdxf_math)
        ex = transform_direction(m_total, (1.0, 0.0, 0.0), ezdxf_module=ezdxf_math)
        ey = transform_direction(m_total, (0.0, 1.0, 0.0), ezdxf_module=ezdxf_math)
        normal_xyz = canonicalize_plane_normal(_vec_cross(ex, ey))
        return TransformedCircleGeometry(
            center_xyz=center_xyz,
            radius=normalize_positive_float(r * analysis.scale_x, field_name="radius_world"),
            normal_xyz=normal_xyz,
        )

    ct = ezdxf_math.ConstructionEllipse.from_arc(
        center=(cx, cy, cz),
        radius=r,
        extrusion=(0.0, 0.0, 1.0),
        start_angle=0.0,
        end_angle=360.0,
        ccw=True,
    )
    ct.transform(m_total)
    return _extract_construction_ellipse_geometry(ct, was_converted_from_circular=True)


def transform_ellipse_from_wcs(
    center_wcs: Point3D,
    major_axis_wcs: Point3D,
    ratio: float,
    start_param: float,
    end_param: float,
    *,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    insert_matrix: Any | None = None,
    unit_scale: float = 1.0,
    ezdxf_module: Any | None = None,
) -> TransformedEllipseGeometry:
    """Transform a WCS/block-local ELLIPSE via Matrix44 without mutating caller inputs."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    center = normalize_point3(center_wcs, field_name="center_wcs")
    major = normalize_point3(major_axis_wcs, field_name="major_axis_wcs")
    if _vec_norm(major) <= DEFAULT_SINGULAR_TOL:
        raise ValueError("ELLIPSE major_axis_wcs must be non-zero")
    ratio_val = normalize_positive_float(ratio, field_name="ratio")
    if ratio_val > 1.0 + 1e-9:
        raise ValueError(f"ELLIPSE ratio must be <= 1.0, got {ratio_val!r}")
    t0 = normalize_finite_float(start_param, field_name="start_param")
    t1 = normalize_finite_float(end_param, field_name="end_param")
    ext = validate_extrusion(extrusion)

    ct = ezdxf_math.ConstructionEllipse(
        center=center,
        major_axis=major,
        ratio=min(1.0, ratio_val),
        extrusion=ext,
        start_param=t0,
        end_param=t1,
    )
    steps: list[Any] = []
    if insert_matrix is not None:
        steps.append(validate_matrix44(insert_matrix, ezdxf_module=ezdxf_math))
    unit_s = normalize_positive_float(unit_scale, field_name="unit_scale")
    if unit_s != 1.0:
        steps.append(scale_matrix44(unit_s, ezdxf_module=ezdxf_math))
    if steps:
        m_world = chain_matrices(*steps, ezdxf_module=ezdxf_math)
        start_xyz = transform_point(m_world, ct.start_point, ezdxf_module=ezdxf_math)
        end_xyz = transform_point(m_world, ct.end_point, ezdxf_module=ezdxf_math)
        ct.transform(m_world)
    else:
        start_xyz = None
        end_xyz = None

    return _extract_construction_ellipse_geometry(
        ct,
        start_xyz=start_xyz,
        end_xyz=end_xyz,
        was_converted_from_circular=False,
    )


def transform_bulge_segment_from_ocs(
    start_xy: tuple[float, float],
    end_xy: tuple[float, float],
    bulge: float,
    *,
    elevation: float = 0.0,
    extrusion: Point3D = (0.0, 0.0, 1.0),
    insert_matrix: Any | None = None,
    unit_scale: float = 1.0,
    rel_tol: float = DEFAULT_CONFORMAL_REL_TOL,
    ezdxf_module: Any | None = None,
) -> TransformedArcGeometry | TransformedEllipseGeometry:
    """Convert an OCS polyline bulge segment into a transformed circular or elliptical arc."""
    ezdxf_math = _require_ezdxf_math(ezdxf_module)
    x1 = normalize_finite_float(start_xy[0], field_name="start_xy[0]")
    y1 = normalize_finite_float(start_xy[1], field_name="start_xy[1]")
    x2 = normalize_finite_float(end_xy[0], field_name="end_xy[0]")
    y2 = normalize_finite_float(end_xy[1], field_name="end_xy[1]")
    elev = normalize_finite_float(elevation, field_name="elevation")
    b = normalize_finite_float(bulge, field_name="bulge")
    if abs(b) <= 1e-12:
        raise ValueError("Bulge must be non-zero to transform as a curved segment")

    center_2d, a_start_rad, a_end_rad, radius_local = ezdxf_math.bulge_to_arc((x1, y1), (x2, y2), b)
    sweep_rad = 4.0 * math.atan(abs(b))
    sweep_deg = normalize_positive_float(math.degrees(sweep_rad), field_name="sweep_angle_deg")

    # bulge_to_arc always returns CCW angles; recover directed midpoint along start_xy -> end_xy
    local_is_ccw = b > 0.0
    ang_start_directed = math.atan2(y1 - center_2d.y, x1 - center_2d.x)
    ang_mid = ang_start_directed + (0.5 * sweep_rad if local_is_ccw else -0.5 * sweep_rad)

    start_ocs = (x1, y1, elev)
    mid_ocs = (
        center_2d.x + radius_local * math.cos(ang_mid),
        center_2d.y + radius_local * math.sin(ang_mid),
        elev,
    )
    end_ocs = (x2, y2, elev)

    m_total = ocs_to_world_matrix44(
        extrusion,
        insert_matrix=insert_matrix,
        unit_scale=unit_scale,
        ezdxf_module=ezdxf_math,
    )
    analysis = analyze_matrix44(m_total, rel_tol=rel_tol, ezdxf_module=ezdxf_math)
    if analysis.is_singular_2d:
        raise ValueError("Singular 2D transformation cannot transform bulge arc segment")

    start_xyz = transform_point(m_total, start_ocs, ezdxf_module=ezdxf_math)
    end_xyz = transform_point(m_total, end_ocs, ezdxf_module=ezdxf_math)

    if analysis.is_2d_conformal:
        center_xyz = transform_point(m_total, (center_2d.x, center_2d.y, elev), ezdxf_module=ezdxf_math)
        mid_xyz = transform_point(m_total, mid_ocs, ezdxf_module=ezdxf_math)
        ex = transform_direction(m_total, (1.0, 0.0, 0.0), ezdxf_module=ezdxf_math)
        ey = transform_direction(m_total, (0.0, 1.0, 0.0), ezdxf_module=ezdxf_math)
        normal_xyz = canonicalize_plane_normal(_vec_cross(ex, ey))
        arc_ocs = ezdxf_math.OCS(normal_xyz)
        ocs_x_axis = normalize_unit_vector3(
            (arc_ocs.ux[0], arc_ocs.ux[1], arc_ocs.ux[2]),
            field_name="ocs_x_axis_xyz",
        )
        is_ccw = _compute_world_arc_is_ccw(center_xyz, start_xyz, mid_xyz, end_xyz, normal_xyz)
        return TransformedArcGeometry(
            center_xyz=center_xyz,
            radius=normalize_positive_float(radius_local * analysis.scale_x, field_name="radius_world"),
            start_angle_deg=_angle_in_ocs_deg(start_xyz, center_xyz, arc_ocs),
            end_angle_deg=_angle_in_ocs_deg(end_xyz, center_xyz, arc_ocs),
            start_xyz=start_xyz,
            end_xyz=end_xyz,
            normal_xyz=normal_xyz,
            ocs_x_axis_xyz=ocs_x_axis,
            sweep_angle_deg=sweep_deg,
            is_ccw=is_ccw,
        )

    ct = ezdxf_math.ConstructionEllipse.from_arc(
        center=(center_2d.x, center_2d.y, elev),
        radius=radius_local,
        extrusion=(0.0, 0.0, 1.0),
        start_angle=math.degrees(a_start_rad),
        end_angle=math.degrees(a_end_rad),
        ccw=True,
    )
    ct.transform(m_total)
    return _extract_construction_ellipse_geometry(
        ct,
        start_xyz=start_xyz,
        end_xyz=end_xyz,
        was_converted_from_circular=True,
    )
