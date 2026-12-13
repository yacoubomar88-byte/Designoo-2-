from __future__ import annotations

import datetime as _dt
import math
from typing import Any, Callable, Sequence

from designoo_contracts.errors.codes import (
    UNIT_SCALE_BY_LABEL,
    SemanticViolation,
    assert_valid_worker_env,
)
from designoo_contracts.geometry.corner_clustering import cluster_dss_wall_corners
from designoo_contracts.geometry.polygons import (
    EPSILON,
    GEOM_EPS,
    MIN_HOLE_AREA_SQM,
    MIN_POLYLINE_WALL_AREA_SQM,
    MIN_ROOM_AREA_SQM,
    MIN_WALL_LENGTH_M,
    SEM03_MAX_OFFSET_ERROR_M,
    dist_2d,
    is_closed_ring_valid,
    is_finite_number,
    is_finite_point_2d,
    is_polygon_strictly_inside,
    polygon_area_shoelace,
    polygon_perimeter,
    polygons_overlap_or_touch,
)


def is_non_empty_string(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def _is_int_strict(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def parse_finite_timestamp(val: Any) -> float | None:
    if not is_non_empty_string(val):
        return None
    normalized = f"{val[:-1]}Z" if val.endswith("z") else val
    try:
        dt = _dt.datetime.fromisoformat(normalized)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        return None
    dt = dt.replace(microsecond=(dt.microsecond // 1000) * 1000)
    ts = dt.timestamp()
    return ts if math.isfinite(ts) else None


def is_confirmed_value_valid(cv: Any) -> bool:
    if not isinstance(cv, dict):
        return False
    return (
        cv.get("confirmed") is True
        and is_non_empty_string(cv.get("confirmed_by_user_id"))
        and parse_finite_timestamp(cv.get("confirmed_at")) is not None
        and is_non_empty_string(cv.get("confirmation_event_id"))
    )


def is_confirmed_swing_valid(sw: Any) -> bool:
    if not isinstance(sw, dict):
        return False
    return (
        sw.get("confirmed") is True
        and sw.get("swing_direction") != "unknown"
        and sw.get("hinge_side") != "unknown"
        and is_non_empty_string(sw.get("confirmed_by_user_id"))
        and parse_finite_timestamp(sw.get("confirmed_at")) is not None
        and is_non_empty_string(sw.get("confirmation_event_id"))
    )


def is_confirmed_boundary_valid(bd: Any) -> bool:
    if not isinstance(bd, dict):
        return False
    return (
        bd.get("confirmed") is True
        and is_non_empty_string(bd.get("confirmed_by_user_id"))
        and parse_finite_timestamp(bd.get("confirmed_at")) is not None
        and is_non_empty_string(bd.get("confirmation_event_id"))
    )


def collect_element_confirmed_fields(
    el_type: str,
    el: dict[str, Any],
) -> list[dict[str, Any]]:
    if el_type == "floor":
        return [
            {
                "ok": is_confirmed_value_valid(el["default_ceiling_height_m"]),
                "confirmed": el["default_ceiling_height_m"].get("confirmed", False),
                "confirmed_at": el["default_ceiling_height_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_value_valid(el["slab_thickness_m"]),
                "confirmed": el["slab_thickness_m"].get("confirmed", False),
                "confirmed_at": el["slab_thickness_m"].get("confirmed_at"),
            },
        ]
    if el_type == "wall":
        return [
            {
                "ok": is_confirmed_value_valid(el["thickness_m"]),
                "confirmed": el["thickness_m"].get("confirmed", False),
                "confirmed_at": el["thickness_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_value_valid(el["height_m"]),
                "confirmed": el["height_m"].get("confirmed", False),
                "confirmed_at": el["height_m"].get("confirmed_at"),
            },
        ]
    if el_type == "door":
        return [
            {
                "ok": is_confirmed_value_valid(el["width_m"]),
                "confirmed": el["width_m"].get("confirmed", False),
                "confirmed_at": el["width_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_value_valid(el["height_m"]),
                "confirmed": el["height_m"].get("confirmed", False),
                "confirmed_at": el["height_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_swing_valid(el["swing"]),
                "confirmed": el["swing"].get("confirmed", False),
                "confirmed_at": el["swing"].get("confirmed_at"),
            },
        ]
    if el_type == "window":
        return [
            {
                "ok": is_confirmed_value_valid(el["width_m"]),
                "confirmed": el["width_m"].get("confirmed", False),
                "confirmed_at": el["width_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_value_valid(el["sill_height_m"]),
                "confirmed": el["sill_height_m"].get("confirmed", False),
                "confirmed_at": el["sill_height_m"].get("confirmed_at"),
            },
            {
                "ok": is_confirmed_value_valid(el["head_height_m"]),
                "confirmed": el["head_height_m"].get("confirmed", False),
                "confirmed_at": el["head_height_m"].get("confirmed_at"),
            },
        ]
    if el_type == "column":
        dims = el.get("dimensions", {})
        out: list[dict[str, Any]] = [
            {
                "ok": is_confirmed_value_valid(el["height_m"]),
                "confirmed": el["height_m"].get("confirmed", False),
                "confirmed_at": el["height_m"].get("confirmed_at"),
            }
        ]
        if el.get("shape") == "rectangular":
            wm = dims.get("width_m")
            dm = dims.get("depth_m")
            out.extend(
                [
                    {
                        "ok": bool(wm) and is_confirmed_value_valid(wm),
                        "confirmed": wm.get("confirmed", False) if isinstance(wm, dict) else False,
                        "confirmed_at": wm.get("confirmed_at") if isinstance(wm, dict) else None,
                    },
                    {
                        "ok": bool(dm) and is_confirmed_value_valid(dm),
                        "confirmed": dm.get("confirmed", False) if isinstance(dm, dict) else False,
                        "confirmed_at": dm.get("confirmed_at") if isinstance(dm, dict) else None,
                    },
                ]
            )
        else:
            diam = dims.get("diameter_m")
            out.append(
                {
                    "ok": bool(diam) and is_confirmed_value_valid(diam),
                    "confirmed": diam.get("confirmed", False) if isinstance(diam, dict) else False,
                    "confirmed_at": diam.get("confirmed_at") if isinstance(diam, dict) else None,
                }
            )
        return out

    # room
    return [
        {
            "ok": is_confirmed_boundary_valid(el["boundary"]),
            "confirmed": el["boundary"].get("confirmed", False),
            "confirmed_at": el["boundary"].get("confirmed_at"),
        },
        {
            "ok": is_confirmed_value_valid(el["ceiling_height_m"]),
            "confirmed": el["ceiling_height_m"].get("confirmed", False),
            "confirmed_at": el["ceiling_height_m"].get("confirmed_at"),
        },
    ]


def validate_dss_opening_placement(
    opening_label: str,
    center_xy: Sequence[float],
    offset_along_wall_m: float,
    width_m: float,
    host_wall: dict[str, Any],
) -> list[SemanticViolation]:
    out: list[SemanticViolation] = []
    if (
        host_wall.get("geometry_type") != "centerline_pair"
        or host_wall.get("start_xy") is None
        or host_wall.get("end_xy") is None
    ):
        out.append(
            SemanticViolation(
                rule_id="SEM-03B",
                error_code="UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE",
                message=f"{opening_label} references non-centerline_pair wall {host_wall['wall_id']}",
            )
        )
        return out

    if (
        not is_finite_point_2d(center_xy)
        or not is_finite_number(offset_along_wall_m)
        or not is_finite_number(width_m)
        or width_m <= 0
    ):
        out.append(
            SemanticViolation(
                rule_id="SEM-03",
                error_code="INVALID_MANIFEST_SCHEMA",
                message=f"{opening_label} has non-finite placement geometry on wall {host_wall['wall_id']}",
            )
        )
        return out

    start_xy = host_wall["start_xy"]
    end_xy = host_wall["end_xy"]
    if not is_finite_point_2d(start_xy) or not is_finite_point_2d(end_xy):
        return out

    dx = end_xy[0] - start_xy[0]
    dy = end_xy[1] - start_xy[1]
    wall_len = math.hypot(dx, dy)
    if wall_len < MIN_WALL_LENGTH_M:
        return out

    ux = dx / wall_len
    uy = dy / wall_len
    nx = -uy
    ny = ux
    rx = center_xy[0] - start_xy[0]
    ry = center_xy[1] - start_xy[1]

    d_perp = abs(rx * nx + ry * ny)
    s_proj = rx * ux + ry * uy
    s_rep = float(offset_along_wall_m)
    half_w = float(width_m) / 2.0

    perp_bad = d_perp > SEM03_MAX_OFFSET_ERROR_M + GEOM_EPS
    offset_mismatch = abs(s_rep - s_proj) > SEM03_MAX_OFFSET_ERROR_M + GEOM_EPS
    rep_span_out = (s_rep - half_w < -GEOM_EPS) or (s_rep + half_w > wall_len + GEOM_EPS)
    proj_span_out = (s_proj - half_w < -GEOM_EPS) or (s_proj + half_w > wall_len + GEOM_EPS)

    if perp_bad or offset_mismatch or rep_span_out or proj_span_out:
        reasons: list[str] = []
        if perp_bad:
            reasons.append(f"d_perp={d_perp:.4f}m > {SEM03_MAX_OFFSET_ERROR_M}m")
        if offset_mismatch:
            reasons.append(f"|s_rep-s_proj|={abs(s_rep - s_proj):.4f}m > {SEM03_MAX_OFFSET_ERROR_M}m")
        if rep_span_out:
            reasons.append(
                f"reported span [{(s_rep - half_w):.4f}, {(s_rep + half_w):.4f}] outside [0, {wall_len:.4f}]"
            )
        if proj_span_out:
            reasons.append(
                f"projected span [{(s_proj - half_w):.4f}, {(s_proj + half_w):.4f}] outside [0, {wall_len:.4f}]"
            )
        out.append(
            SemanticViolation(
                rule_id="SEM-03",
                error_code="INVALID_MANIFEST_SCHEMA",
                message=f"{opening_label} placement violates SEM-03 on wall {host_wall['wall_id']}: {'; '.join(reasons)}",
            )
        )

    return out


def _validate_unique_ids_and_index(
    items: Sequence[dict[str, Any]],
    get_id: Callable[[dict[str, Any]], Any],
    entity_label: str,
    violations: list[SemanticViolation],
) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        item_id = get_id(item)
        if not is_non_empty_string(item_id):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"{entity_label} has empty or missing identifier",
                )
            )
            continue
        if item_id in by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Duplicate {entity_label} ID: {item_id}",
                )
            )
        else:
            by_id[item_id] = item
    return by_id


def _validate_coordinate_system_and_units_consistency(
    dss: dict[str, Any],
    violations: list[SemanticViolation],
) -> None:
    tx = dss["coordinate_system"]["transformation"]
    scale_factor = tx.get("scale_factor")
    if (
        not is_finite_point_2d(tx["source_coordinate_system"]["source_origin_xy"])
        or not is_finite_number(tx.get("rotation_deg"))
        or not is_finite_point_2d(tx.get("translation_m"))
        or (scale_factor is not None and (not is_finite_number(scale_factor) or scale_factor <= 0))
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-13",
                error_code="INVALID_MANIFEST_SCHEMA",
                message="coordinate_system.transformation contains non-finite or non-positive transformation parameters",
            )
        )

    units = dss["units"]
    insunits = units["detected_dxf_insunits"]
    expected_label = (
        "unitless"
        if insunits == 0
        else "inches"
        if insunits == 1
        else "feet"
        if insunits == 2
        else "mm"
        if insunits == 4
        else "cm"
        if insunits == 5
        else "m"
        if insunits == 6
        else "unsupported"
    )

    if units["detected_unit_label"] != expected_label:
        violations.append(
            SemanticViolation(
                rule_id="SEM-07",
                error_code="INVALID_MANIFEST_SCHEMA",
                message=f"units.detected_unit_label '{units['detected_unit_label']}' does not match detected_dxf_insunits={insunits} ('{expected_label}')",
            )
        )

    requires_unit_confirm = insunits in (0, 1, 2) or expected_label == "unsupported"
    if requires_unit_confirm and units.get("unit_confirmation_required") is not True:
        violations.append(
            SemanticViolation(
                rule_id="SEM-07",
                error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                message=f"detected_dxf_insunits={insunits} requires unit_confirmation_required=true",
            )
        )

    confirmed_label = units.get("confirmed_unit_label")
    if confirmed_label is not None:
        expected_scale = UNIT_SCALE_BY_LABEL.get(confirmed_label)
        scale_to_m = units.get("scale_factor_to_meters")
        if (
            expected_scale is None
            or scale_to_m is None
            or not is_finite_number(scale_to_m)
            or abs(scale_to_m - expected_scale) > GEOM_EPS
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=(
                        f"units.scale_factor_to_meters ({scale_to_m}) mismatches "
                        f"confirmed_unit_label '{confirmed_label}' (expected {expected_scale})"
                    ),
                )
            )
        if tx.get("source_units") is not None and tx.get("source_units") != confirmed_label:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=(
                        f"coordinate_system.transformation.source_units '{tx.get('source_units')}' "
                        f"mismatches units.confirmed_unit_label '{confirmed_label}'"
                    ),
                )
            )
        if (
            scale_factor is not None
            and scale_to_m is not None
            and is_finite_number(scale_factor)
            and is_finite_number(scale_to_m)
            and abs(scale_factor - scale_to_m) > GEOM_EPS
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=(
                        f"coordinate_system.transformation.scale_factor ({scale_factor}) "
                        f"mismatches units.scale_factor_to_meters ({scale_to_m})"
                    ),
                )
            )


def _validate_rooms_semantics(dss: dict[str, Any], violations: list[SemanticViolation]) -> None:
    for room in dss["rooms"]:
        bd = room["boundary"]
        outer_ring = bd["boundary_polygon_xy"]
        outer_check = is_closed_ring_valid(outer_ring, MIN_ROOM_AREA_SQM)
        if not outer_check["valid"]:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Room {room['room_id']}: {outer_check['reason']}",
                )
            )

        valid_holes: list[list[list[float]]] = []
        hole_polys = bd["hole_polygons_xy"]
        for idx, hole in enumerate(hole_polys):
            hole_check = is_closed_ring_valid(hole, MIN_HOLE_AREA_SQM)
            if not hole_check["valid"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Room {room['room_id']} hole[{idx}]: {hole_check['reason']}",
                    )
                )
                continue
            if outer_check["valid"] and not is_polygon_strictly_inside(hole, outer_ring):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Room {room['room_id']} hole[{idx}] is not strictly inside outer boundary_polygon_xy",
                    )
                )
            valid_holes.append(hole)

        for i in range(len(valid_holes)):
            for j in range(i + 1, len(valid_holes)):
                if polygons_overlap_or_touch(valid_holes[i], valid_holes[j]):
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Room {room['room_id']} holes are not pairwise disjoint",
                        )
                    )

        area_sqm = bd.get("area_sqm")
        perimeter_m = bd.get("perimeter_m")
        ceil_val = room["ceiling_height_m"].get("value")

        if not is_finite_number(area_sqm) or area_sqm <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Room {room['room_id']} has non-finite or non-positive area_sqm",
                )
            )
        if not is_finite_number(perimeter_m) or perimeter_m <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Room {room['room_id']} has non-finite or non-positive perimeter_m",
                )
            )
        if not is_finite_number(ceil_val) or ceil_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-01",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Room {room['room_id']} has non-finite or non-positive ceiling_height_m",
                )
            )

        if outer_check["valid"] and len(valid_holes) == len(hole_polys):
            outer_area = polygon_area_shoelace(outer_ring)
            holes_area = sum(polygon_area_shoelace(h) for h in valid_holes)
            net_area = outer_area - holes_area
            if net_area <= MIN_ROOM_AREA_SQM:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-01",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Room {room['room_id']} net area {net_area:.4f} <= {MIN_ROOM_AREA_SQM} sqm",
                    )
                )
            if is_finite_number(area_sqm):
                area_tol = max(0.05, 0.01 * net_area)
                if abs(area_sqm - net_area) > area_tol + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=(
                                f"Room {room['room_id']} reported area_sqm ({area_sqm}) differs from "
                                f"computed net area ({net_area:.4f}) beyond tolerance {area_tol:.4f}"
                            ),
                        )
                    )
            computed_perim = polygon_perimeter(outer_ring) + sum(polygon_perimeter(h) for h in valid_holes)
            if is_finite_number(perimeter_m):
                perim_tol = max(0.05, 0.01 * computed_perim)
                if abs(perimeter_m - computed_perim) > perim_tol + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=(
                                f"Room {room['room_id']} reported perimeter_m ({perimeter_m}) differs from "
                                f"computed perimeter ({computed_perim:.4f}) beyond tolerance {perim_tol:.4f}"
                            ),
                        )
                    )

        mep_zones = room.get("mep_zones")
        if mep_zones is not None:
            zone_ids: set[str] = set()
            for zone in mep_zones:
                zid = zone.get("zone_id")
                if not is_non_empty_string(zid) or zid in zone_ids:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-06",
                            error_code="REFERENTIAL_INTEGRITY_ERROR",
                            message=f"Room {room['room_id']} has invalid or duplicate mep_zone zone_id '{zid}'",
                        )
                    )
                else:
                    zone_ids.add(zid)
                if not is_finite_point_2d(zone.get("position_xy")):
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-01",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Room {room['room_id']} mep_zone {zid} has non-finite position_xy",
                        )
                    )


def _validate_walls_and_corners_semantics(
    dss: dict[str, Any],
    floor_by_id: dict[str, dict[str, Any]],
    violations: list[SemanticViolation],
) -> None:
    min_wall_x = math.inf
    min_wall_y = math.inf
    has_finite_wall_vertex = False
    all_walls_have_finite_coords = True

    for wall in dss["walls"]:
        wid = wall["wall_id"]
        host_floor = floor_by_id.get(wall["floor_id"])
        if host_floor is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Wall {wid} unknown floor {wall['floor_id']}",
                )
            )

        t_val = wall["thickness_m"].get("value")
        h_val = wall["height_m"].get("value")
        base_elev = wall.get("base_elevation_m")

        if not is_finite_number(t_val) or t_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has invalid thickness_m ({t_val})",
                )
            )
        if not is_finite_number(h_val) or h_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has invalid height_m ({h_val})",
                )
            )
        if not is_finite_number(base_elev):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has non-finite base_elevation_m",
                )
            )
        elif (
            host_floor is not None
            and is_finite_number(host_floor.get("elevation_m"))
            and base_elev < host_floor["elevation_m"] - GEOM_EPS
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=(
                        f"Wall {wid} base_elevation_m ({base_elev}) is below host floor "
                        f"{host_floor['floor_id']} elevation_m ({host_floor['elevation_m']})"
                    ),
                )
            )

        gtype = wall.get("geometry_type")
        if gtype == "centerline_pair":
            if "polygon_xy" in wall and wall["polygon_xy"] is not None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has geometry_type='centerline_pair' but carries polygon_xy",
                    )
                )
            s_xy = wall.get("start_xy")
            e_xy = wall.get("end_xy")
            if not is_finite_point_2d(s_xy) or not is_finite_point_2d(e_xy):
                all_walls_have_finite_coords = False
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has missing or non-finite start_xy/end_xy",
                    )
                )
            else:
                if dist_2d(s_xy, e_xy) < MIN_WALL_LENGTH_M:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-02",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Wall {wid} length < {MIN_WALL_LENGTH_M} m",
                        )
                    )
                has_finite_wall_vertex = True
                min_wall_x = min(min_wall_x, s_xy[0], e_xy[0])
                min_wall_y = min(min_wall_y, s_xy[1], e_xy[1])
        elif gtype == "closed_polyline":
            if ("start_xy" in wall and wall["start_xy"] is not None) or (
                "end_xy" in wall and wall["end_xy"] is not None
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid} has geometry_type='closed_polyline' but carries start_xy/end_xy",
                    )
                )
            poly = wall.get("polygon_xy")
            ring_check = (
                is_closed_ring_valid(poly, MIN_POLYLINE_WALL_AREA_SQM)
                if poly is not None
                else {"valid": False, "reason": "missing polygon_xy"}
            )
            if not ring_check["valid"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-02",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Wall {wid}: {ring_check['reason']}",
                    )
                )
            for pt in poly or []:
                if not is_finite_point_2d(pt):
                    all_walls_have_finite_coords = False
                else:
                    has_finite_wall_vertex = True
                    min_wall_x = min(min_wall_x, pt[0])
                    min_wall_y = min(min_wall_y, pt[1])
        else:
            all_walls_have_finite_coords = False
            violations.append(
                SemanticViolation(
                    rule_id="SEM-02",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Wall {wid} has unsupported geometry_type '{gtype}'",
                )
            )

    if (
        len(dss["walls"]) > 0
        and all_walls_have_finite_coords
        and has_finite_wall_vertex
        and (abs(min_wall_x) > EPSILON or abs(min_wall_y) > EPSILON)
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-13",
                error_code="INVALID_MANIFEST_SCHEMA",
                message=f"Wall bbox min ({min_wall_x}, {min_wall_y}) must equal (0, 0) within 1e-6 m",
            )
        )

    clustering = cluster_dss_wall_corners(dss)
    for cv in clustering["semantic_violations"]:
        if cv["error_code"] == "NON_MANIFOLD_WALL_BOOLEAN":
            violations.append(
                SemanticViolation(
                    rule_id=cv["rule_id"],
                    error_code=cv["error_code"],
                    message=cv["message"],
                )
            )


def validate_dss_semantics(dss: dict[str, Any], worker_env: str) -> list[SemanticViolation]:
    assert_valid_worker_env(worker_env)
    violations: list[SemanticViolation] = []

    _validate_coordinate_system_and_units_consistency(dss, violations)

    for floor in dss["floors"]:
        if (
            not is_finite_number(floor.get("elevation_m"))
            or not is_finite_number(floor["default_ceiling_height_m"].get("value"))
            or floor["default_ceiling_height_m"]["value"] <= 0
            or not is_finite_number(floor["slab_thickness_m"].get("value"))
            or floor["slab_thickness_m"]["value"] <= 0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Floor {floor['floor_id']} has non-finite or non-positive elevation/height/slab dimensions",
                )
            )

    floor_by_id = _validate_unique_ids_and_index(dss["floors"], lambda f: f.get("floor_id"), "floor", violations)
    wall_by_id = _validate_unique_ids_and_index(dss["walls"], lambda w: w.get("wall_id"), "wall", violations)
    door_by_id = _validate_unique_ids_and_index(dss["doors"], lambda d: d.get("door_id"), "door", violations)
    window_by_id = _validate_unique_ids_and_index(dss["windows"], lambda w: w.get("window_id"), "window", violations)
    _validate_unique_ids_and_index(dss["columns"], lambda c: c.get("column_id"), "column", violations)
    _validate_unique_ids_and_index(dss["rooms"], lambda r: r.get("room_id"), "room", violations)
    _validate_unique_ids_and_index(
        dss["geometry_validation"]["issues"], lambda iss: iss.get("issue_id"), "validation issue", violations
    )

    _validate_rooms_semantics(dss, violations)
    _validate_walls_and_corners_semantics(dss, floor_by_id, violations)

    for door in dss["doors"]:
        did = door["door_id"]
        if door["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Door {did} unknown floor {door['floor_id']}",
                )
            )
        w_val = door["width_m"].get("value")
        h_val = door["height_m"].get("value")
        if not is_finite_number(w_val) or w_val <= 0 or not is_finite_number(h_val) or h_val <= 0:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Door {did} has non-finite or non-positive width_m/height_m",
                )
            )
        angle = door["swing"].get("swing_angle_deg")
        if not is_finite_number(angle) or angle < 0 or angle > 180:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-03",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Door {did} has invalid swing_angle_deg ({angle})",
                )
            )
        host_wall_id = door.get("host_wall_id")
        if host_wall_id is not None:
            host = wall_by_id.get(host_wall_id)
            if host is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Door {did} unknown host_wall_id {host_wall_id}",
                    )
                )
            else:
                if door["floor_id"] != host["floor_id"]:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-06",
                            error_code="REFERENTIAL_INTEGRITY_ERROR",
                            message=f"Door {did} floor {door['floor_id']} mismatches host wall {host['wall_id']} floor {host['floor_id']}",
                        )
                    )
                violations.extend(
                    validate_dss_opening_placement(
                        f"Door {did}",
                        door["center_xy"],
                        door["offset_along_wall_m"],
                        w_val,
                        host,
                    )
                )
                host_h = host["height_m"].get("value")
                if is_finite_number(h_val) and is_finite_number(host_h) and h_val > host_h + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-04",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Door {did} height exceeds host wall height",
                        )
                    )
        elif not is_finite_point_2d(door.get("center_xy")) or not is_finite_number(door.get("offset_along_wall_m")):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-03",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Door {did} has non-finite center_xy or offset_along_wall_m",
                )
            )

    for win in dss["windows"]:
        win_id = win["window_id"]
        if win["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Window {win_id} unknown floor {win['floor_id']}",
                )
            )
        w_val = win["width_m"].get("value")
        sill_val = win["sill_height_m"].get("value")
        head_val = win["head_height_m"].get("value")
        if (
            not is_finite_number(w_val)
            or w_val <= 0
            or not is_finite_number(sill_val)
            or not is_finite_number(head_val)
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Window {win_id} has non-finite dimensions",
                )
            )
        elif head_val <= sill_val:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-04",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Window {win_id} head_height_m <= sill_height_m",
                )
            )
        host_wall_id = win.get("host_wall_id")
        if host_wall_id is not None:
            host = wall_by_id.get(host_wall_id)
            if host is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Window {win_id} unknown host_wall_id {host_wall_id}",
                    )
                )
            else:
                if win["floor_id"] != host["floor_id"]:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-06",
                            error_code="REFERENTIAL_INTEGRITY_ERROR",
                            message=f"Window {win_id} floor {win['floor_id']} mismatches host wall {host['wall_id']} floor {host['floor_id']}",
                        )
                    )
                violations.extend(
                    validate_dss_opening_placement(
                        f"Window {win_id}",
                        win["center_xy"],
                        win["offset_along_wall_m"],
                        w_val,
                        host,
                    )
                )
                host_h = host["height_m"].get("value")
                if is_finite_number(head_val) and is_finite_number(host_h) and head_val > host_h + GEOM_EPS:
                    violations.append(
                        SemanticViolation(
                            rule_id="SEM-04",
                            error_code="INVALID_MANIFEST_SCHEMA",
                            message=f"Window {win_id} head_height_m exceeds host wall height",
                        )
                    )
        elif not is_finite_point_2d(win.get("center_xy")) or not is_finite_number(win.get("offset_along_wall_m")):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-03",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Window {win_id} has non-finite center_xy or offset_along_wall_m",
                )
            )

    for col in dss["columns"]:
        cid = col["column_id"]
        if col["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Column {cid} unknown floor {col['floor_id']}",
                )
            )
        ch_val = col["height_m"].get("value")
        if (
            not is_finite_point_2d(col.get("center_xy"))
            or not is_finite_number(col.get("rotation_deg"))
            or not is_finite_number(ch_val)
            or ch_val <= 0
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-05",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"Column {cid} has non-finite center_xy, rotation_deg, or invalid height_m",
                )
            )
        dims = col.get("dimensions", {})
        if col.get("shape") == "rectangular":
            wm = dims.get("width_m")
            dm = dims.get("depth_m")
            if (
                not wm
                or not dm
                or dims.get("diameter_m") is not None
                or not is_finite_number(wm.get("value"))
                or wm["value"] <= 0
                or not is_finite_number(dm.get("value"))
                or dm["value"] <= 0
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-05",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Rectangular column {cid} invalid dims",
                    )
                )
        else:
            diam = dims.get("diameter_m")
            if (
                not diam
                or dims.get("width_m") is not None
                or dims.get("depth_m") is not None
                or not is_finite_number(diam.get("value"))
                or diam["value"] <= 0
            ):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-05",
                        error_code="INVALID_MANIFEST_SCHEMA",
                        message=f"Circular column {cid} invalid dims",
                    )
                )

    for room in dss["rooms"]:
        rid = room["room_id"]
        if room["floor_id"] not in floor_by_id:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-06",
                    error_code="REFERENTIAL_INTEGRITY_ERROR",
                    message=f"Room {rid} unknown floor {room['floor_id']}",
                )
            )
        seen_walls: set[str] = set()
        for wid in room["wall_ids"]:
            if wid in seen_walls:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} has duplicate wall_id {wid}",
                    )
                )
            seen_walls.add(wid)
            wall = wall_by_id.get(wid)
            if wall is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown wall {wid}",
                    )
                )
            elif wall["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references wall {wid} on floor {wall['floor_id']}",
                    )
                )

        seen_doors: set[str] = set()
        for did in room["door_ids"]:
            if did in seen_doors:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} has duplicate door_id {did}",
                    )
                )
            seen_doors.add(did)
            door = door_by_id.get(did)
            if door is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown door {did}",
                    )
                )
            elif door["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references door {did} on floor {door['floor_id']}",
                    )
                )

        seen_wins: set[str] = set()
        for win_id in room["window_ids"]:
            if win_id in seen_wins:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} has duplicate window_id {win_id}",
                    )
                )
            seen_wins.add(win_id)
            win = window_by_id.get(win_id)
            if win is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} unknown window {win_id}",
                    )
                )
            elif win["floor_id"] != room["floor_id"]:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-06",
                        error_code="REFERENTIAL_INTEGRITY_ERROR",
                        message=f"Room {rid} (floor {room['floor_id']}) references window {win_id} on floor {win['floor_id']}",
                    )
                )

    all_typed_elements: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = [
        *[("floor", f["floor_id"], f["provenance"], f) for f in dss["floors"]],
        *[("wall", w["wall_id"], w["provenance"], w) for w in dss["walls"]],
        *[("door", d["door_id"], d["provenance"], d) for d in dss["doors"]],
        *[("window", w["window_id"], w["provenance"], w) for w in dss["windows"]],
        *[("column", c["column_id"], c["provenance"], c) for c in dss["columns"]],
        *[("room", r["room_id"], r["provenance"], r) for r in dss["rooms"]],
    ]

    src_meta = dss["source_metadata"]
    if (src_meta["parser_engine"] == "mock_fixture" and not src_meta["is_mock_fixture"]) or (
        src_meta["parser_engine"] == "ezdxf" and src_meta["is_mock_fixture"]
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-10",
                error_code="INVALID_MANIFEST_SCHEMA",
                message="parser_engine / is_mock_fixture mismatch",
            )
        )

    if worker_env == "production":
        if src_meta["is_mock_fixture"] or src_meta["parser_engine"] == "mock_fixture":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="MOCK_INPUT_FORBIDDEN_IN_PROD",
                    message="Mock fixture DSS forbidden in production",
                )
            )
        mock_elements = [el for el in all_typed_elements if el[2].get("source") == "mock_fixture"]
        if mock_elements:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-10",
                    error_code="MOCK_INPUT_FORBIDDEN_IN_PROD",
                    message=(
                        f"Element provenance source='mock_fixture' forbidden in production "
                        f"({mock_elements[0][0]} {mock_elements[0][1]})"
                    ),
                )
            )

    all_confirmed_timestamps: list[float] = []
    has_invalid_confirmed_timestamp = False
    if dss["units"]["unit_confirmed_by_human"] or dss["units"]["confirmed_at"] is not None:
        unit_ts = parse_finite_timestamp(dss["units"]["confirmed_at"])
        if unit_ts is None:
            if dss["units"]["unit_confirmed_by_human"]:
                has_invalid_confirmed_timestamp = True
        else:
            all_confirmed_timestamps.append(unit_ts)

    for el_type, el_id, prov, item in all_typed_elements:
        conf_score = prov.get("confidence_score")
        if not is_finite_number(conf_score) or conf_score < 0 or conf_score > 1:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="INVALID_MANIFEST_SCHEMA",
                    message=f"{el_type} {el_id} provenance.confidence_score must be finite in [0, 1]",
                )
            )
        fields = collect_element_confirmed_fields(el_type, item)
        for f in fields:
            if f["confirmed"]:
                parsed = parse_finite_timestamp(f["confirmed_at"])
                if parsed is None:
                    has_invalid_confirmed_timestamp = True
                else:
                    all_confirmed_timestamps.append(parsed)
        if prov.get("confirmation_status") == "confirmed" and not all(f["ok"] for f in fields):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-11",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message=f"{el_type} {el_id} has confirmation_status='confirmed' with unconfirmed per-value fields",
                )
            )

    gv = dss["geometry_validation"]
    m = gv["metrics"]
    if (
        m.get("floor_count") != len(dss["floors"])
        or m.get("wall_count") != len(dss["walls"])
        or m.get("door_count") != len(dss["doors"])
        or m.get("window_count") != len(dss["windows"])
        or m.get("column_count") != len(dss["columns"])
        or m.get("room_count") != len(dss["rooms"])
        or not _is_int_strict(m.get("open_gap_count"))
        or m["open_gap_count"] < 0
        or not _is_int_strict(m.get("unmapped_entity_count"))
        or m["unmapped_entity_count"] < 0
    ):
        violations.append(
            SemanticViolation(
                rule_id="SEM-12",
                error_code="INVALID_MANIFEST_SCHEMA",
                message="geometry_validation.metrics counts do not match element array lengths or contain invalid counters",
            )
        )

    top_confirmed = bool(gv.get("human_confirmed")) or gv.get("status") == "confirmed"
    if top_confirmed:
        top_ts = parse_finite_timestamp(gv.get("confirmed_at"))
        if (
            top_ts is None
            or has_invalid_confirmed_timestamp
            or any(top_ts < t for t in all_confirmed_timestamps)
        ):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-12",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="geometry_validation.confirmed_at must be valid and >= every unit and element confirmed_at",
                )
            )

    if gv.get("human_confirmed") and gv.get("status") != "confirmed":
        violations.append(
            SemanticViolation(
                rule_id="SEM-07",
                error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                message=f"geometry_validation.human_confirmed=true requires status='confirmed' (got '{gv.get('status')}')",
            )
        )
    if gv.get("status") == "confirmed" and not gv.get("human_confirmed"):
        violations.append(
            SemanticViolation(
                rule_id="SEM-07",
                error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                message="geometry_validation.status='confirmed' requires human_confirmed=true",
            )
        )

    require_confirmed_gate = worker_env != "dev" or top_confirmed
    if require_confirmed_gate:
        if not gv.get("human_confirmed") or gv.get("status") != "confirmed":
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message=f"DSS must be human_confirmed=true and status='confirmed' for worker_env={worker_env}",
                )
            )
        if not is_non_empty_string(gv.get("confirmed_by_user_id")) or parse_finite_timestamp(gv.get("confirmed_at")) is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="geometry_validation missing valid confirmed_by_user_id or confirmed_at",
                )
            )
        u = dss["units"]
        units_ok = (
            u.get("unit_confirmed_by_human") is True
            and u.get("confirmed_unit_label") in ("mm", "cm", "m")
            and is_finite_number(u.get("scale_factor_to_meters"))
            and u["scale_factor_to_meters"] > 0
            and is_non_empty_string(u.get("confirmed_by_user_id"))
            and parse_finite_timestamp(u.get("confirmed_at")) is not None
            and is_non_empty_string(u.get("confirmation_event_id"))
        )
        if not units_ok:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="Units not human-confirmed",
                )
            )
        tx = dss["coordinate_system"]["transformation"]
        if tx.get("source_units") is None or tx.get("scale_factor") is None:
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="coordinate_system.transformation must have non-null source_units and scale_factor when confirmed",
                )
            )
        for el_type, el_id, prov, item in all_typed_elements:
            fields = collect_element_confirmed_fields(el_type, item)
            if prov.get("confirmation_status") != "confirmed" or not all(f["ok"] for f in fields):
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-07",
                        error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                        message=f"{el_type} {el_id} has unconfirmed provenance or per-value fields",
                    )
                )
        for door in dss["doors"]:
            if door.get("host_wall_id") is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-07",
                        error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                        message=f"Door {door['door_id']} has null host_wall_id",
                    )
                )
        for win in dss["windows"]:
            if win.get("host_wall_id") is None:
                violations.append(
                    SemanticViolation(
                        rule_id="SEM-07",
                        error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                        message=f"Window {win['window_id']} has null host_wall_id",
                    )
                )
        if any(not iss.get("resolved") and iss.get("severity") in ("error", "ambiguity") for iss in gv["issues"]):
            violations.append(
                SemanticViolation(
                    rule_id="SEM-07",
                    error_code="UNCONFIRMED_PRODUCTION_GEOMETRY",
                    message="Unresolved error or ambiguity issues present",
                )
            )

    return violations
