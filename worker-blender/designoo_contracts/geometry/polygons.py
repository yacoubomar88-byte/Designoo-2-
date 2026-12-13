from __future__ import annotations

import math
from typing import Any, Sequence

EPSILON = 1e-6
GEOM_EPS = 1e-9
CROSS_EPS = 1e-12
SEM03_MAX_OFFSET_ERROR_M = 0.02
MIN_ROOM_AREA_SQM = 0.25
MIN_HOLE_AREA_SQM = 1e-6
MIN_POLYLINE_WALL_AREA_SQM = 0.0025
MIN_WALL_LENGTH_M = 0.05


def is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def is_finite_point_2d(pt: Any) -> bool:
    return isinstance(pt, (list, tuple)) and len(pt) == 2 and is_finite_number(pt[0]) and is_finite_number(pt[1])


def is_finite_point_3d(pt: Any) -> bool:
    return (
        isinstance(pt, (list, tuple))
        and len(pt) == 3
        and is_finite_number(pt[0])
        and is_finite_number(pt[1])
        and is_finite_number(pt[2])
    )


def dist_2d(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def normalize_zero(n: float) -> float:
    return 0.0 if n == 0.0 else float(n)


def extract_open_ring_vertices(ring: Sequence[Sequence[float]]) -> list[list[float]]:
    if len(ring) == 0:
        return []
    first = ring[0]
    last = ring[-1]
    if (
        len(ring) >= 2
        and is_finite_point_2d(first)
        and is_finite_point_2d(last)
        and abs(first[0] - last[0]) <= EPSILON
        and abs(first[1] - last[1]) <= EPSILON
    ):
        return [list(p) for p in ring[:-1]]
    return [list(p) for p in ring]


def polygon_area_shoelace(ring: Sequence[Sequence[float]]) -> float:
    verts = extract_open_ring_vertices(ring)
    n = len(verts)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        nxt = verts[(i + 1) % n]
        total += verts[i][0] * nxt[1] - nxt[0] * verts[i][1]
    return abs(total) / 2.0


def polygon_perimeter(ring: Sequence[Sequence[float]]) -> float:
    verts = extract_open_ring_vertices(ring)
    n = len(verts)
    if n < 2:
        return 0.0
    total = 0.0
    for i in range(n):
        nxt = verts[(i + 1) % n]
        total += math.hypot(nxt[0] - verts[i][0], nxt[1] - verts[i][1])
    return total


def _orient(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(p: Sequence[float], a: Sequence[float], b: Sequence[float], eps: float = GEOM_EPS) -> bool:
    return (
        p[0] <= max(a[0], b[0]) + eps
        and p[0] >= min(a[0], b[0]) - eps
        and p[1] <= max(a[1], b[1]) + eps
        and p[1] >= min(a[1], b[1]) - eps
    )


def _point_on_segment_2d(p: Sequence[float], a: Sequence[float], b: Sequence[float], eps: float = GEOM_EPS) -> bool:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= eps:
        return math.hypot(p[0] - a[0], p[1] - a[1]) <= eps
    cross = abs(_orient(a, b, p))
    return cross / length <= eps and _on_segment(p, a, b, eps)


def _segments_intersect(
    a1: Sequence[float],
    a2: Sequence[float],
    b1: Sequence[float],
    b2: Sequence[float],
) -> bool:
    o1 = _orient(a1, a2, b1)
    o2 = _orient(a1, a2, b2)
    o3 = _orient(b1, b2, a1)
    o4 = _orient(b1, b2, a2)
    if o1 * o2 < -CROSS_EPS and o3 * o4 < -CROSS_EPS:
        return True
    if abs(o1) <= GEOM_EPS and _on_segment(b1, a1, a2):
        return True
    if abs(o2) <= GEOM_EPS and _on_segment(b2, a1, a2):
        return True
    if abs(o3) <= GEOM_EPS and _on_segment(a1, b1, b2):
        return True
    if abs(o4) <= GEOM_EPS and _on_segment(a2, b1, b2):
        return True
    return False


def has_self_intersection(ring: Sequence[Sequence[float]]) -> bool:
    verts = extract_open_ring_vertices(ring)
    n = len(verts)
    if n < 3:
        return True
    for i in range(n):
        a1 = verts[i]
        a2 = verts[(i + 1) % n]
        for j in range(i + 1, n):
            if j == (i + 1) % n or i == (j + 1) % n:
                continue
            b1 = verts[j]
            b2 = verts[(j + 1) % n]
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def _format_fixed_6(val: float) -> str:
    return f"{normalize_zero(val):.6f}"


def is_closed_ring_valid(ring: Any, min_area: float) -> dict[str, Any]:
    if not isinstance(ring, list) or len(ring) < 4:
        return {"valid": False, "reason": "Ring must have >= 4 coordinates"}
    for pt in ring:
        if not is_finite_point_2d(pt):
            return {"valid": False, "reason": "Ring contains non-finite coordinates"}
    first = ring[0]
    last = ring[-1]
    if abs(first[0] - last[0]) > EPSILON or abs(first[1] - last[1]) > EPSILON:
        return {"valid": False, "reason": f"Ring not closed (first={first}, last={last})"}
    open_vertices = extract_open_ring_vertices(ring)
    distinct = {f"{_format_fixed_6(p[0])},{_format_fixed_6(p[1])}" for p in open_vertices}
    if len(distinct) < 3 or len(distinct) != len(open_vertices):
        return {"valid": False, "reason": "Ring must have >= 3 unique open vertices with no duplicates"}
    if has_self_intersection(open_vertices):
        return {"valid": False, "reason": "Ring has edge self-intersection"}
    area = polygon_area_shoelace(open_vertices)
    if area <= min_area:
        return {"valid": False, "reason": f"Ring area {area} <= {min_area}"}
    return {"valid": True}


def point_in_polygon_2d(pt: Sequence[float], ring: Sequence[Sequence[float]]) -> bool:
    if not is_finite_point_2d(pt):
        return False
    verts = extract_open_ring_vertices(ring)
    n = len(verts)
    if n < 3:
        return False
    inside = False
    for i in range(n):
        curr = verts[i]
        prev = verts[(i + n - 1) % n]
        xi, yi = curr[0], curr[1]
        xj, yj = prev[0], prev[1]
        intersect = (yi > pt[1]) != (yj > pt[1]) and pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi
        if intersect:
            inside = not inside
    return inside


def point_on_polygon_boundary(
    pt: Sequence[float],
    ring: Sequence[Sequence[float]],
    eps: float = GEOM_EPS,
) -> bool:
    if not is_finite_point_2d(pt):
        return False
    verts = extract_open_ring_vertices(ring)
    n = len(verts)
    if n < 2:
        return False
    for i in range(n):
        if _point_on_segment_2d(pt, verts[i], verts[(i + 1) % n], eps):
            return True
    return False


def polygons_boundaries_intersect_or_touch(
    ring_a: Sequence[Sequence[float]],
    ring_b: Sequence[Sequence[float]],
) -> bool:
    verts_a = extract_open_ring_vertices(ring_a)
    verts_b = extract_open_ring_vertices(ring_b)
    n_a = len(verts_a)
    n_b = len(verts_b)
    for i in range(n_a):
        a1 = verts_a[i]
        a2 = verts_a[(i + 1) % n_a]
        for j in range(n_b):
            b1 = verts_b[j]
            b2 = verts_b[(j + 1) % n_b]
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def is_polygon_strictly_inside(
    inner_ring: Sequence[Sequence[float]],
    outer_ring: Sequence[Sequence[float]],
) -> bool:
    inner_verts = extract_open_ring_vertices(inner_ring)
    if len(inner_verts) < 3:
        return False
    for v in inner_verts:
        if point_on_polygon_boundary(v, outer_ring) or not point_in_polygon_2d(v, outer_ring):
            return False
    return not polygons_boundaries_intersect_or_touch(inner_verts, outer_ring)


def polygons_overlap_or_touch(
    ring_a: Sequence[Sequence[float]],
    ring_b: Sequence[Sequence[float]],
) -> bool:
    if polygons_boundaries_intersect_or_touch(ring_a, ring_b):
        return True
    verts_a = extract_open_ring_vertices(ring_a)
    verts_b = extract_open_ring_vertices(ring_b)
    for va in verts_a:
        if point_in_polygon_2d(va, verts_b) or point_on_polygon_boundary(va, verts_b):
            return True
    for vb in verts_b:
        if point_in_polygon_2d(vb, verts_a) or point_on_polygon_boundary(vb, verts_a):
            return True
    return False


def apply_transform(
    point_source: Sequence[float],
    scale: float,
    rotation_deg: float,
    translation_m: Sequence[float],
) -> list[float]:
    rad = math.radians(rotation_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    sx = scale * point_source[0]
    sy = scale * point_source[1]
    return [
        sx * c - sy * s + translation_m[0],
        sx * s + sy * c + translation_m[1],
    ]


def invert_transform(
    point_internal: Sequence[float],
    scale: float,
    rotation_deg: float,
    translation_m: Sequence[float],
) -> list[float]:
    dx = point_internal[0] - translation_m[0]
    dy = point_internal[1] - translation_m[1]
    rad = math.radians(-rotation_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    inv_scale = 1.0 / scale
    return [
        inv_scale * (dx * c - dy * s),
        inv_scale * (dx * s + dy * c),
    ]


def compute_wall_corner_cap(wall_a: dict[str, Any], wall_b: dict[str, Any]) -> dict[str, Any]:
    pts = [wall_a["start_xy"], wall_a["end_xy"], wall_b["start_xy"], wall_b["end_xy"]]
    min_x = min(p[0] for p in pts)
    min_y = min(p[1] for p in pts)
    max_x = max(p[0] for p in pts)
    max_y = max(p[1] for p in pts)

    shared: list[float] | None = None
    for a in (wall_a["start_xy"], wall_a["end_xy"]):
        for b in (wall_b["start_xy"], wall_b["end_xy"]):
            if math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.01:
                shared = list(a)
                break
        if shared is not None:
            break
    if shared is None:
        raise ValueError("Walls do not share a corner vertex within 0.010 m")

    def is_horizontal(w: dict[str, Any]) -> bool:
        return abs(w["end_xy"][1] - w["start_xy"][1]) <= abs(w["end_xy"][0] - w["start_xy"][0])

    h_wall = wall_a if is_horizontal(wall_a) else wall_b
    v_wall = wall_b if is_horizontal(wall_a) else wall_a
    half_x = v_wall["thickness_m"] / 2.0
    half_y = h_wall["thickness_m"] / 2.0
    cx, cy = shared

    cap = [
        [cx - half_x, cy - half_y],
        [cx + half_x, cy - half_y],
        [cx + half_x, cy + half_y],
        [cx - half_x, cy + half_y],
        [cx - half_x, cy - half_y],
    ]

    def wall_box(w: dict[str, Any]) -> list[list[float]]:
        dx = w["end_xy"][0] - w["start_xy"][0]
        dy = w["end_xy"][1] - w["start_xy"][1]
        length = math.hypot(dx, dy)
        nx = (-dy / length) * (w["thickness_m"] / 2.0)
        ny = (dx / length) * (w["thickness_m"] / 2.0)
        return [
            [w["start_xy"][0] + nx, w["start_xy"][1] + ny],
            [w["start_xy"][0] - nx, w["start_xy"][1] - ny],
            [w["end_xy"][0] + nx, w["end_xy"][1] + ny],
            [w["end_xy"][0] - nx, w["end_xy"][1] - ny],
        ]

    all_outer = [*wall_box(wall_a), *wall_box(wall_b), *cap]
    return {
        "centerline_bbox": {"min_x": min_x, "min_y": min_y, "max_x": max_x, "max_y": max_y},
        "outer_face_bbox": {
            "min_x": min(p[0] for p in all_outer),
            "min_y": min(p[1] for p in all_outer),
            "max_x": max(p[0] for p in all_outer),
            "max_y": max(p[1] for p in all_outer),
        },
        "corner_cap_polygon_xy": cap,
    }
