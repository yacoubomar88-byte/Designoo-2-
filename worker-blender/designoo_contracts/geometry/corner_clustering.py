from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import math
from typing import Any, Literal, Sequence

from designoo_contracts.canonical.jcs import canonicalize_jcs
from designoo_contracts.geometry.polygons import is_finite_number, normalize_zero

DEFAULT_CORNER_CLUSTER_TOLERANCE_M = 0.010
MAX_CORNER_CLUSTER_DIAMETER_M = 0.020
Z_OVERLAP_EPSILON_M = 1e-9
DISTANCE_BOUNDARY_EPSILON_M = 1e-12

CornerEndpointKind = Literal["start", "end"]


@dataclass(frozen=True, slots=True)
class CornerClusterMember:
    wall_id: str
    endpoint: CornerEndpointKind | str
    xy: list[float]
    floor_id: str | None
    base_elevation_m: float | None = None
    height_m: float | None = None
    thickness_m: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "wall_id": self.wall_id,
            "endpoint": self.endpoint,
            "xy": list(self.xy),
            "floor_id": self.floor_id,
        }
        if self.base_elevation_m is not None:
            out["base_elevation_m"] = self.base_elevation_m
        if self.height_m is not None:
            out["height_m"] = self.height_m
        if self.thickness_m is not None:
            out["thickness_m"] = self.thickness_m
        return out


class _UnionFind:
    def __init__(self, size: int) -> None:
        self._parent = list(range(size))
        self._rank = [0] * size

    def find(self, x: int) -> int:
        root = x
        while self._parent[root] != root:
            root = self._parent[root]
        curr = x
        while curr != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def union(self, a: int, b: int) -> None:
        ra = self.find(a)
        rb = self.find(b)
        if ra == rb:
            return
        if self._rank[ra] < self._rank[rb]:
            self._parent[ra] = rb
        elif self._rank[ra] > self._rank[rb]:
            self._parent[rb] = ra
        else:
            self._parent[rb] = ra
            self._rank[ra] += 1


def _to_js_fixed9_num(val: float) -> float:
    if abs(val) < 1e15:
        q = float(Decimal(val).quantize(Decimal("1e-9"), rounding=ROUND_HALF_UP))
        return normalize_zero(q)
    return normalize_zero(float(val))


def _derive_corner_cluster_id(
    floor_id: str | None,
    representative_xy: Sequence[float],
    sorted_wall_ids: Sequence[str],
) -> str:
    payload_obj = {
        "floor_id": floor_id,
        "rep_xy": [_to_js_fixed9_num(representative_xy[0]), _to_js_fixed9_num(representative_xy[1])],
        "wall_ids": list(sorted_wall_ids),
    }
    # Keys ("floor_id", "rep_xy", "wall_ids") are already lexicographically sorted; JCS emits exact ES JSON number formatting (e.g. 1e-8).
    payload = canonicalize_jcs(payload_obj)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"corner_{digest[:12]}"


def _member_sort_key(m: CornerClusterMember) -> tuple[float, float, str, str]:
    return (m.xy[0], m.xy[1], m.wall_id, str(m.endpoint))


def _validate_clustering_options(
    tolerance_m: float = DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
    max_diameter_m: float = MAX_CORNER_CLUSTER_DIAMETER_M,
    partition_by_floor: bool = True,
) -> tuple[float, float, bool]:
    if not is_finite_number(tolerance_m) or tolerance_m < 0:
        raise ValueError(f"Invalid corner clustering toleranceM: {tolerance_m}")
    if not is_finite_number(max_diameter_m) or max_diameter_m < tolerance_m:
        raise ValueError(
            f"Invalid corner clustering maxDiameterM ({max_diameter_m}); "
            f"must be finite and >= toleranceM ({tolerance_m})"
        )
    return float(tolerance_m), float(max_diameter_m), bool(partition_by_floor)


def _validate_member(
    item: dict[str, Any],
    partition_by_floor: bool,
) -> tuple[CornerClusterMember | None, dict[str, Any] | None]:
    floor_id = item.get("floor_id") if partition_by_floor else None
    wall_id = item.get("wall_id")
    endpoint = item.get("endpoint")
    xy = item.get("xy")

    if not isinstance(wall_id, str) or len(wall_id) == 0:
        return None, {
            "rule_id": "SEM-02",
            "error_code": "INVALID_MANIFEST_SCHEMA",
            "message": "Wall endpoint entry is missing a valid wall_id",
            "floor_id": floor_id,
            "wall_ids": [],
        }

    if (
        not isinstance(xy, (list, tuple))
        or len(xy) != 2
        or not is_finite_number(xy[0])
        or not is_finite_number(xy[1])
    ):
        return None, {
            "rule_id": "SEM-02",
            "error_code": "INVALID_MANIFEST_SCHEMA",
            "message": f"Wall {wall_id} {endpoint} endpoint has non-finite coordinates",
            "floor_id": floor_id,
            "wall_ids": [wall_id],
        }

    base_elev = item.get("base_elevation_m")
    if base_elev is not None and not is_finite_number(base_elev):
        return None, {
            "rule_id": "SEM-02",
            "error_code": "INVALID_MANIFEST_SCHEMA",
            "message": f"Wall {wall_id} has non-finite base_elevation_m",
            "floor_id": floor_id,
            "wall_ids": [wall_id],
        }

    height_m = item.get("height_m")
    if height_m is not None and (not is_finite_number(height_m) or height_m <= 0):
        return None, {
            "rule_id": "SEM-02",
            "error_code": "INVALID_MANIFEST_SCHEMA",
            "message": f"Wall {wall_id} has invalid height_m ({height_m})",
            "floor_id": floor_id,
            "wall_ids": [wall_id],
        }

    thickness_m = item.get("thickness_m")
    if thickness_m is not None and (not is_finite_number(thickness_m) or thickness_m <= 0):
        return None, {
            "rule_id": "SEM-02",
            "error_code": "INVALID_MANIFEST_SCHEMA",
            "message": f"Wall {wall_id} has invalid thickness_m ({thickness_m})",
            "floor_id": floor_id,
            "wall_ids": [wall_id],
        }

    member = CornerClusterMember(
        wall_id=wall_id,
        endpoint=str(endpoint),
        xy=[normalize_zero(xy[0]), normalize_zero(xy[1])],
        floor_id=item.get("floor_id") if item.get("floor_id") is not None else None,
        base_elevation_m=normalize_zero(base_elev) if base_elev is not None else None,
        height_m=float(height_m) if height_m is not None else None,
        thickness_m=float(thickness_m) if thickness_m is not None else None,
    )
    return member, None


def _cluster_partition(
    partition_members: list[CornerClusterMember],
    partition_floor_id: str | None,
    tolerance_m: float,
    max_diameter_m: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not partition_members:
        return [], []

    sorted_members = sorted(partition_members, key=_member_sort_key)
    n = len(sorted_members)
    uf = _UnionFind(n)

    cell_size = max(tolerance_m, 1e-6) + 1e-9
    grid: dict[tuple[int, int], list[int]] = {}
    for i, m in enumerate(sorted_members):
        gx = math.floor(m.xy[0] / cell_size)
        gy = math.floor(m.xy[1] / cell_size)
        grid.setdefault((gx, gy), []).append(i)

    threshold = tolerance_m + DISTANCE_BOUNDARY_EPSILON_M
    neighbor_offsets = (-1, 0, 1)

    for i, m_i in enumerate(sorted_members):
        xi, yi = m_i.xy
        gx = math.floor(xi / cell_size)
        gy = math.floor(yi / cell_size)
        for dx in neighbor_offsets:
            for dy in neighbor_offsets:
                bucket = grid.get((gx + dx, gy + dy))
                if not bucket:
                    continue
                for j in bucket:
                    if j <= i:
                        continue
                    xj, yj = sorted_members[j].xy
                    if math.hypot(xi - xj, yi - yj) <= threshold:
                        uf.union(i, j)

    component_groups: dict[int, list[CornerClusterMember]] = {}
    for i, m in enumerate(sorted_members):
        root = uf.find(i)
        component_groups.setdefault(root, []).append(m)

    clusters: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    for raw_members in component_groups.values():
        members = sorted(raw_members, key=_member_sort_key)
        unique_positions: list[list[float]] = []
        for m in members:
            if not unique_positions or unique_positions[-1][0] != m.xy[0] or unique_positions[-1][1] != m.xy[1]:
                unique_positions.append(m.xy)

        sum_x = sum(p[0] for p in unique_positions)
        sum_y = sum(p[1] for p in unique_positions)
        representative_xy = [
            normalize_zero(sum_x / len(unique_positions)),
            normalize_zero(sum_y / len(unique_positions)),
        ]

        diameter_m = 0.0
        for a in range(len(unique_positions)):
            for b in range(a + 1, len(unique_positions)):
                d = math.hypot(
                    unique_positions[a][0] - unique_positions[b][0],
                    unique_positions[a][1] - unique_positions[b][1],
                )
                if d > diameter_m:
                    diameter_m = d

        wall_ids = sorted({m.wall_id for m in members})

        walls_with_z: dict[str, tuple[float, float]] = {}
        for m in members:
            if m.base_elevation_m is not None and m.height_m is not None and m.wall_id not in walls_with_z:
                walls_with_z[m.wall_id] = (m.base_elevation_m, m.base_elevation_m + m.height_m)

        has_z_disjoint_pair = False
        z_overlap_interval: list[float] | None = None
        if len(walls_with_z) >= 2:
            z_entries = sorted(walls_with_z.items(), key=lambda kv: kv[0])
            max_base = max(z[0] for _, z in z_entries)
            min_top = min(z[1] for _, z in z_entries)
            if max_base >= min_top - Z_OVERLAP_EPSILON_M:
                has_z_disjoint_pair = True
            else:
                z_overlap_interval = [normalize_zero(max_base), normalize_zero(min_top)]
        elif len(walls_with_z) == 1:
            base_z, top_z = next(iter(walls_with_z.values()))
            z_overlap_interval = [normalize_zero(base_z), normalize_zero(top_z)]

        exceeds_diameter = diameter_m > max_diameter_m + DISTANCE_BOUNDARY_EPSILON_M
        is_manifold = not exceeds_diameter and not has_z_disjoint_pair
        cluster_id = _derive_corner_cluster_id(partition_floor_id, representative_xy, wall_ids)

        if exceeds_diameter:
            violations.append(
                {
                    "rule_id": "SEM-02",
                    "error_code": "NON_MANIFOLD_WALL_BOOLEAN",
                    "message": (
                        f"Corner cluster {cluster_id} exceeds max diameter {max_diameter_m} m "
                        f"(measured {diameter_m:.6f} m across walls [{', '.join(wall_ids)}])"
                    ),
                    "floor_id": partition_floor_id,
                    "cluster_id": cluster_id,
                    "wall_ids": wall_ids,
                }
            )
        if has_z_disjoint_pair:
            violations.append(
                {
                    "rule_id": "SEM-02",
                    "error_code": "NON_MANIFOLD_WALL_BOOLEAN",
                    "message": (
                        f"Corner cluster {cluster_id} joins Z-disjoint walls [{', '.join(wall_ids)}] "
                        f"within <= {tolerance_m} m in XY"
                    ),
                    "floor_id": partition_floor_id,
                    "cluster_id": cluster_id,
                    "wall_ids": wall_ids,
                }
            )

        clusters.append(
            {
                "cluster_id": cluster_id,
                "floor_id": partition_floor_id,
                "representative_xy": representative_xy,
                "members": [m.to_dict() for m in members],
                "wall_ids": wall_ids,
                "diameter_m": normalize_zero(diameter_m),
                "unique_positions_count": len(unique_positions),
                "has_z_disjoint_pair": has_z_disjoint_pair,
                "is_manifold": is_manifold,
                "z_overlap_interval_m": z_overlap_interval,
            }
        )

    return clusters, violations


def cluster_wall_endpoints(
    endpoints: Sequence[dict[str, Any]],
    *,
    tolerance_m: float = DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
    max_diameter_m: float = MAX_CORNER_CLUSTER_DIAMETER_M,
    partition_by_floor: bool = True,
) -> dict[str, Any]:
    tol, max_diam, part_floor = _validate_clustering_options(tolerance_m, max_diameter_m, partition_by_floor)
    violations: list[dict[str, Any]] = []
    valid_members: list[CornerClusterMember] = []

    for item in endpoints:
        member, violation = _validate_member(item, part_floor)
        if violation is not None:
            violations.append(violation)
        elif member is not None:
            valid_members.append(member)

    partitions: dict[str, tuple[str | None, list[CornerClusterMember]]] = {}
    for m in valid_members:
        key = m.floor_id if (part_floor and m.floor_id is not None) else "__global__"
        part_floor_id = m.floor_id if part_floor else None
        if key not in partitions:
            partitions[key] = (part_floor_id, [])
        partitions[key][1].append(m)

    all_clusters: list[dict[str, Any]] = []
    for key in sorted(partitions.keys()):
        part_floor_id, items = partitions[key]
        part_clusters, part_violations = _cluster_partition(items, part_floor_id, tol, max_diam)
        all_clusters.extend(part_clusters)
        violations.extend(part_violations)

    all_clusters.sort(
        key=lambda c: (
            c["floor_id"] or "",
            c["representative_xy"][0],
            c["representative_xy"][1],
            c["wall_ids"][0] if c["wall_ids"] else "",
        )
    )
    violations.sort(key=lambda v: (v["error_code"], v.get("cluster_id") or "", v["message"]))

    endpoint_to_cluster_id: dict[str, str] = {}
    for c in all_clusters:
        for m in c["members"]:
            endpoint_to_cluster_id[f"{m['wall_id']}:{m['endpoint']}"] = c["cluster_id"]

    return {
        "tolerance_m": tol,
        "max_diameter_m": max_diam,
        "clusters": all_clusters,
        "endpoint_to_cluster_id": endpoint_to_cluster_id,
        "violations": violations,
    }


def cluster_corner_points(
    points: Sequence[Sequence[float]],
    *,
    tolerance_m: float = DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
    max_diameter_m: float = MAX_CORNER_CLUSTER_DIAMETER_M,
) -> dict[str, Any]:
    inputs = [
        {"wall_id": f"pt_{idx:06d}", "endpoint": "start", "xy": list(pt)}
        for idx, pt in enumerate(points)
    ]
    return cluster_wall_endpoints(
        inputs,
        tolerance_m=tolerance_m,
        max_diameter_m=max_diameter_m,
        partition_by_floor=False,
    )


def extract_dss_wall_endpoints(dss: dict[str, Any]) -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = []
    for wall in dss.get("walls", []):
        if wall.get("geometry_type") != "centerline_pair":
            continue
        base_fields = {
            "wall_id": wall["wall_id"],
            "floor_id": wall.get("floor_id"),
            "base_elevation_m": wall.get("base_elevation_m"),
            "height_m": wall["height_m"]["value"],
            "thickness_m": wall["thickness_m"]["value"],
        }
        if wall.get("start_xy") is not None:
            endpoints.append({**base_fields, "endpoint": "start", "xy": wall["start_xy"]})
        if wall.get("end_xy") is not None:
            endpoints.append({**base_fields, "endpoint": "end", "xy": wall["end_xy"]})
    return endpoints


def cluster_dss_wall_corners(
    dss: dict[str, Any],
    *,
    tolerance_m: float = DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
    max_diameter_m: float = MAX_CORNER_CLUSTER_DIAMETER_M,
    partition_by_floor: bool = True,
) -> dict[str, Any]:
    endpoints = extract_dss_wall_endpoints(dss)
    result = cluster_wall_endpoints(
        endpoints,
        tolerance_m=tolerance_m,
        max_diameter_m=max_diameter_m,
        partition_by_floor=partition_by_floor,
    )
    semantic_violations = [
        {
            "rule_id": v["rule_id"],
            "error_code": v["error_code"],
            "message": v["message"],
        }
        for v in result["violations"]
    ]
    return {**result, "semantic_violations": semantic_violations}
