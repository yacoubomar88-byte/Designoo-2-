import crypto from 'node:crypto';
import type { DssDocument, ErrorCode, Point2D, SemanticRuleId, SemanticViolation } from './validator';

export const DEFAULT_CORNER_CLUSTER_TOLERANCE_M = 0.010;
export const MAX_CORNER_CLUSTER_DIAMETER_M = 0.020;
export const Z_OVERLAP_EPSILON_M = 1e-9;
export const DISTANCE_BOUNDARY_EPSILON_M = 1e-12;

export type CornerEndpointKind = 'start' | 'end';

export interface WallEndpointInput {
  wall_id: string;
  endpoint: CornerEndpointKind;
  xy: Point2D;
  floor_id?: string;
  base_elevation_m?: number;
  height_m?: number;
  thickness_m?: number;
}

export interface CornerClusterMember {
  wall_id: string;
  endpoint: CornerEndpointKind;
  xy: Point2D;
  floor_id: string | null;
  base_elevation_m?: number;
  height_m?: number;
  thickness_m?: number;
}

export interface CornerCluster {
  cluster_id: string;
  floor_id: string | null;
  representative_xy: Point2D;
  members: CornerClusterMember[];
  wall_ids: string[];
  diameter_m: number;
  unique_positions_count: number;
  has_z_disjoint_pair: boolean;
  is_manifold: boolean;
  z_overlap_interval_m: [number, number] | null;
}

export interface CornerClusteringViolation {
  rule_id: SemanticRuleId;
  error_code: ErrorCode;
  message: string;
  floor_id: string | null;
  cluster_id?: string;
  wall_ids: string[];
}

export interface CornerClusteringOptions {
  toleranceM?: number;
  maxDiameterM?: number;
  partitionByFloor?: boolean;
}

export interface CornerClusteringResult {
  tolerance_m: number;
  max_diameter_m: number;
  clusters: CornerCluster[];
  endpoint_to_cluster_id: Record<string, string>;
  violations: CornerClusteringViolation[];
}

function normalizeZero(n: number): number {
  return Object.is(n, -0) || n === 0 ? 0 : n;
}

function clonePoint2D(pt: Point2D): Point2D {
  return [normalizeZero(pt[0]), normalizeZero(pt[1])];
}

function compareStringsLex(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compareMembersCanonical(a: CornerClusterMember, b: CornerClusterMember): number {
  if (a.xy[0] !== b.xy[0]) return a.xy[0] - b.xy[0];
  if (a.xy[1] !== b.xy[1]) return a.xy[1] - b.xy[1];
  const wallCmp = compareStringsLex(a.wall_id, b.wall_id);
  if (wallCmp !== 0) return wallCmp;
  return compareStringsLex(a.endpoint, b.endpoint);
}

function deriveCornerClusterId(
  floorId: string | null,
  representativeXy: Point2D,
  sortedWallIds: string[],
): string {
  const payload = JSON.stringify({
    floor_id: floorId,
    rep_xy: [Number(representativeXy[0].toFixed(9)), Number(representativeXy[1].toFixed(9))],
    wall_ids: sortedWallIds,
  });
  const digest = crypto.createHash('sha256').update(payload, 'utf8').digest('hex');
  return `corner_${digest.slice(0, 12)}`;
}

class UnionFind {
  private readonly parent: Int32Array;
  private readonly rank: Uint8Array;

  constructor(size: number) {
    this.parent = new Int32Array(size);
    this.rank = new Uint8Array(size);
    for (let i = 0; i < size; i++) {
      this.parent[i] = i;
    }
  }

  find(x: number): number {
    let root = x;
    while (this.parent[root] !== root) {
      root = this.parent[root];
    }
    let curr = x;
    while (curr !== root) {
      const next = this.parent[curr];
      this.parent[curr] = root;
      curr = next;
    }
    return root;
  }

  union(a: number, b: number): void {
    const ra = this.find(a);
    const rb = this.find(b);
    if (ra === rb) return;
    if (this.rank[ra] < this.rank[rb]) {
      this.parent[ra] = rb;
    } else if (this.rank[ra] > this.rank[rb]) {
      this.parent[rb] = ra;
    } else {
      this.parent[rb] = ra;
      this.rank[ra] += 1;
    }
  }
}

function validateClusteringOptions(options?: CornerClusteringOptions): {
  toleranceM: number;
  maxDiameterM: number;
  partitionByFloor: boolean;
} {
  const toleranceM = options?.toleranceM ?? DEFAULT_CORNER_CLUSTER_TOLERANCE_M;
  const maxDiameterM = options?.maxDiameterM ?? MAX_CORNER_CLUSTER_DIAMETER_M;
  const partitionByFloor = options?.partitionByFloor ?? true;

  if (!Number.isFinite(toleranceM) || toleranceM < 0) {
    throw new RangeError(`Invalid corner clustering toleranceM: ${String(toleranceM)}`);
  }
  if (!Number.isFinite(maxDiameterM) || maxDiameterM < toleranceM) {
    throw new RangeError(
      `Invalid corner clustering maxDiameterM (${String(maxDiameterM)}); must be finite and >= toleranceM (${toleranceM})`,
    );
  }
  return { toleranceM, maxDiameterM, partitionByFloor };
}

function isMemberValid(
  input: WallEndpointInput,
  partitionByFloor: boolean,
): { member?: CornerClusterMember; violation?: CornerClusteringViolation } {
  const floorId = partitionByFloor ? (input.floor_id ?? null) : null;
  if (typeof input.wall_id !== 'string' || input.wall_id.length === 0) {
    return {
      violation: {
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: 'Wall endpoint entry is missing a valid wall_id',
        floor_id: floorId,
        wall_ids: [],
      },
    };
  }
  if (!Array.isArray(input.xy) || input.xy.length !== 2 || !Number.isFinite(input.xy[0]) || !Number.isFinite(input.xy[1])) {
    return {
      violation: {
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${input.wall_id} ${input.endpoint} endpoint has non-finite coordinates`,
        floor_id: floorId,
        wall_ids: [input.wall_id],
      },
    };
  }
  if (input.base_elevation_m !== undefined && !Number.isFinite(input.base_elevation_m)) {
    return {
      violation: {
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${input.wall_id} has non-finite base_elevation_m`,
        floor_id: floorId,
        wall_ids: [input.wall_id],
      },
    };
  }
  if (input.height_m !== undefined && (!Number.isFinite(input.height_m) || input.height_m <= 0)) {
    return {
      violation: {
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${input.wall_id} has invalid height_m (${String(input.height_m)})`,
        floor_id: floorId,
        wall_ids: [input.wall_id],
      },
    };
  }
  if (input.thickness_m !== undefined && (!Number.isFinite(input.thickness_m) || input.thickness_m <= 0)) {
    return {
      violation: {
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${input.wall_id} has invalid thickness_m (${String(input.thickness_m)})`,
        floor_id: floorId,
        wall_ids: [input.wall_id],
      },
    };
  }

  return {
    member: {
      wall_id: input.wall_id,
      endpoint: input.endpoint,
      xy: clonePoint2D(input.xy),
      floor_id: input.floor_id ?? null,
      ...(input.base_elevation_m !== undefined ? { base_elevation_m: normalizeZero(input.base_elevation_m) } : {}),
      ...(input.height_m !== undefined ? { height_m: input.height_m } : {}),
      ...(input.thickness_m !== undefined ? { thickness_m: input.thickness_m } : {}),
    },
  };
}

function clusterPartition(
  partitionMembers: CornerClusterMember[],
  partitionFloorId: string | null,
  toleranceM: number,
  maxDiameterM: number,
): {
  clusters: CornerCluster[];
  violations: CornerClusteringViolation[];
} {
  if (partitionMembers.length === 0) {
    return { clusters: [], violations: [] };
  }

  // Canonical pre-sort guarantees deterministic union-find edge processing regardless of input ordering.
  const sorted = [...partitionMembers].sort(compareMembersCanonical);
  const n = sorted.length;
  const uf = new UnionFind(n);

  // Use a cell size slightly larger than toleranceM so any pair within tolerance + boundary epsilon
  // always lands in the same or adjacent (+/-1) 3x3 grid cell.
  const cellSize = Math.max(toleranceM, 1e-6) + 1e-9;
  const grid = new Map<string, number[]>();

  for (let i = 0; i < n; i++) {
    const [x, y] = sorted[i].xy;
    const gx = Math.floor(x / cellSize);
    const gy = Math.floor(y / cellSize);
    const key = `${gx},${gy}`;
    let bucket = grid.get(key);
    if (!bucket) {
      bucket = [];
      grid.set(key, bucket);
    }
    bucket.push(i);
  }

  const neighborOffsets = [-1, 0, 1];
  const threshold = toleranceM + DISTANCE_BOUNDARY_EPSILON_M;

  for (let i = 0; i < n; i++) {
    const [xi, yi] = sorted[i].xy;
    const gx = Math.floor(xi / cellSize);
    const gy = Math.floor(yi / cellSize);

    for (const dx of neighborOffsets) {
      for (const dy of neighborOffsets) {
        const bucket = grid.get(`${gx + dx},${gy + dy}`);
        if (!bucket) continue;
        for (const j of bucket) {
          if (j <= i) continue;
          const [xj, yj] = sorted[j].xy;
          if (Math.hypot(xi - xj, yi - yj) <= threshold) {
            uf.union(i, j);
          }
        }
      }
    }
  }

  const componentGroups = new Map<number, CornerClusterMember[]>();
  for (let i = 0; i < n; i++) {
    const root = uf.find(i);
    let group = componentGroups.get(root);
    if (!group) {
      group = [];
      componentGroups.set(root, group);
    }
    group.push(sorted[i]);
  }

  const clusters: CornerCluster[] = [];
  const violations: CornerClusteringViolation[] = [];

  for (const rawMembers of componentGroups.values()) {
    const members = [...rawMembers].sort(compareMembersCanonical);

    // Deduplicate exact identical coordinates before averaging so duplicated points do not skew centroid.
    const uniquePositions: Point2D[] = [];
    for (const m of members) {
      const prev = uniquePositions[uniquePositions.length - 1];
      if (!prev || prev[0] !== m.xy[0] || prev[1] !== m.xy[1]) {
        uniquePositions.push(m.xy);
      }
    }

    let sumX = 0;
    let sumY = 0;
    for (const pos of uniquePositions) {
      sumX += pos[0];
      sumY += pos[1];
    }
    const representativeXy: Point2D = [
      normalizeZero(sumX / uniquePositions.length),
      normalizeZero(sumY / uniquePositions.length),
    ];

    let diameterM = 0;
    for (let a = 0; a < uniquePositions.length; a++) {
      for (let b = a + 1; b < uniquePositions.length; b++) {
        const d = Math.hypot(
          uniquePositions[a][0] - uniquePositions[b][0],
          uniquePositions[a][1] - uniquePositions[b][1],
        );
        if (d > diameterM) diameterM = d;
      }
    }

    const wallIds = Array.from(new Set(members.map((m) => m.wall_id))).sort(compareStringsLex);

    // Verify strict pairwise Z-overlap whenever walls supply elevation/height bounds.
    const wallsWithZ = new Map<string, { base: number; top: number }>();
    for (const m of members) {
      if (m.base_elevation_m !== undefined && m.height_m !== undefined && !wallsWithZ.has(m.wall_id)) {
        wallsWithZ.set(m.wall_id, {
          base: m.base_elevation_m,
          top: m.base_elevation_m + m.height_m,
        });
      }
    }

    let hasZDisjointPair = false;
    let zOverlapInterval: [number, number] | null = null;
    if (wallsWithZ.size >= 2) {
      const zEntries = Array.from(wallsWithZ.entries()).sort((a, b) => compareStringsLex(a[0], b[0]));
      let maxBase = -Infinity;
      let minTop = Infinity;
      for (const [, z] of zEntries) {
        if (z.base > maxBase) maxBase = z.base;
        if (z.top < minTop) minTop = z.top;
      }
      if (maxBase >= minTop - Z_OVERLAP_EPSILON_M) {
        hasZDisjointPair = true;
      } else {
        zOverlapInterval = [normalizeZero(maxBase), normalizeZero(minTop)];
      }
    } else if (wallsWithZ.size === 1) {
      const single = Array.from(wallsWithZ.values())[0];
      zOverlapInterval = [normalizeZero(single.base), normalizeZero(single.top)];
    }

    const exceedsDiameter = diameterM > maxDiameterM + DISTANCE_BOUNDARY_EPSILON_M;
    const isManifold = !exceedsDiameter && !hasZDisjointPair;
    const clusterId = deriveCornerClusterId(partitionFloorId, representativeXy, wallIds);

    if (exceedsDiameter) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'NON_MANIFOLD_WALL_BOOLEAN',
        message: `Corner cluster ${clusterId} exceeds max diameter ${maxDiameterM} m (measured ${diameterM.toFixed(6)} m across walls [${wallIds.join(', ')}])`,
        floor_id: partitionFloorId,
        cluster_id: clusterId,
        wall_ids: wallIds,
      });
    }
    if (hasZDisjointPair) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'NON_MANIFOLD_WALL_BOOLEAN',
        message: `Corner cluster ${clusterId} joins Z-disjoint walls [${wallIds.join(', ')}] within <= ${toleranceM} m in XY`,
        floor_id: partitionFloorId,
        cluster_id: clusterId,
        wall_ids: wallIds,
      });
    }

    clusters.push({
      cluster_id: clusterId,
      floor_id: partitionFloorId,
      representative_xy: representativeXy,
      members,
      wall_ids: wallIds,
      diameter_m: normalizeZero(diameterM),
      unique_positions_count: uniquePositions.length,
      has_z_disjoint_pair: hasZDisjointPair,
      is_manifold: isManifold,
      z_overlap_interval_m: zOverlapInterval,
    });
  }

  return { clusters, violations };
}

/**
 * Deterministic spatial-grid corner clustering for wall endpoints.
 *
 * Algorithmic & domain policies:
 * - Tolerance: 0.010 m (from docs/SEMANTIC_VALIDATION_RULES.md Section 3).
 * - Transitive chains: single-linkage components are order-independent; components whose
 *   Euclidean diameter exceeds 0.020 m fail closed with NON_MANIFOLD_WALL_BOOLEAN.
 * - Representative coordinate: bit-deterministic arithmetic mean of canonically sorted
 *   unique member coordinates in the cluster.
 */
export function clusterWallEndpoints(
  endpoints: readonly WallEndpointInput[],
  options?: CornerClusteringOptions,
): CornerClusteringResult {
  const { toleranceM, maxDiameterM, partitionByFloor } = validateClusteringOptions(options);
  const violations: CornerClusteringViolation[] = [];
  const validMembers: CornerClusterMember[] = [];

  for (const item of endpoints) {
    const checked = isMemberValid(item, partitionByFloor);
    if (checked.violation) {
      violations.push(checked.violation);
    } else if (checked.member) {
      validMembers.push(checked.member);
    }
  }

  const partitions = new Map<string, { floorId: string | null; items: CornerClusterMember[] }>();
  for (const m of validMembers) {
    const key = partitionByFloor && m.floor_id !== null ? m.floor_id : '__global__';
    const partitionFloorId = partitionByFloor ? m.floor_id : null;
    let bucket = partitions.get(key);
    if (!bucket) {
      bucket = { floorId: partitionFloorId, items: [] };
      partitions.set(key, bucket);
    }
    bucket.items.push(m);
  }

  const allClusters: CornerCluster[] = [];
  const sortedPartitionKeys = Array.from(partitions.keys()).sort(compareStringsLex);
  for (const key of sortedPartitionKeys) {
    const part = partitions.get(key)!;
    const res = clusterPartition(part.items, part.floorId, toleranceM, maxDiameterM);
    allClusters.push(...res.clusters);
    violations.push(...res.violations);
  }

  allClusters.sort((a, b) => {
    const fa = a.floor_id ?? '';
    const fb = b.floor_id ?? '';
    const floorCmp = compareStringsLex(fa, fb);
    if (floorCmp !== 0) return floorCmp;
    if (a.representative_xy[0] !== b.representative_xy[0]) {
      return a.representative_xy[0] - b.representative_xy[0];
    }
    if (a.representative_xy[1] !== b.representative_xy[1]) {
      return a.representative_xy[1] - b.representative_xy[1];
    }
    return compareStringsLex(a.wall_ids[0] ?? '', b.wall_ids[0] ?? '');
  });

  violations.sort((a, b) => {
    const errCmp = compareStringsLex(a.error_code, b.error_code);
    if (errCmp !== 0) return errCmp;
    const idCmp = compareStringsLex(a.cluster_id ?? '', b.cluster_id ?? '');
    if (idCmp !== 0) return idCmp;
    return compareStringsLex(a.message, b.message);
  });

  const endpointToClusterId: Record<string, string> = {};
  for (const cluster of allClusters) {
    for (const member of cluster.members) {
      endpointToClusterId[`${member.wall_id}:${member.endpoint}`] = cluster.cluster_id;
    }
  }

  return {
    tolerance_m: toleranceM,
    max_diameter_m: maxDiameterM,
    clusters: allClusters,
    endpoint_to_cluster_id: endpointToClusterId,
    violations,
  };
}

/**
 * Convenience wrapper for clustering raw 2D points using synthetic stable point IDs.
 */
export function clusterCornerPoints(
  points: readonly Point2D[],
  options?: Omit<CornerClusteringOptions, 'partitionByFloor'>,
): CornerClusteringResult {
  const inputs: WallEndpointInput[] = points.map((xy, idx) => ({
    wall_id: `pt_${String(idx).padStart(6, '0')}`,
    endpoint: 'start',
    xy,
  }));
  return clusterWallEndpoints(inputs, { ...options, partitionByFloor: false });
}

/**
 * Extracts centerline_pair wall endpoints from a DSS without mutating the input document.
 */
export function extractDssWallEndpoints(dss: DssDocument): WallEndpointInput[] {
  const endpoints: WallEndpointInput[] = [];
  for (const wall of dss.walls) {
    if (wall.geometry_type !== 'centerline_pair') continue;
    if (wall.start_xy) {
      endpoints.push({
        wall_id: wall.wall_id,
        endpoint: 'start',
        xy: wall.start_xy,
        floor_id: wall.floor_id,
        base_elevation_m: wall.base_elevation_m,
        height_m: wall.height_m.value,
        thickness_m: wall.thickness_m.value,
      });
    }
    if (wall.end_xy) {
      endpoints.push({
        wall_id: wall.wall_id,
        endpoint: 'end',
        xy: wall.end_xy,
        floor_id: wall.floor_id,
        base_elevation_m: wall.base_elevation_m,
        height_m: wall.height_m.value,
        thickness_m: wall.thickness_m.value,
      });
    }
  }
  return endpoints;
}

/**
 * Clusters all DSS centerline_pair wall corners (partitioned by floor_id) and maps violations
 * into canonical SemanticViolation entries.
 */
export function clusterDssWallCorners(
  dss: DssDocument,
  options?: CornerClusteringOptions,
): CornerClusteringResult & { semanticViolations: SemanticViolation[] } {
  const endpoints = extractDssWallEndpoints(dss);
  const result = clusterWallEndpoints(endpoints, options);
  const semanticViolations: SemanticViolation[] = result.violations.map((v) => ({
    rule_id: v.rule_id,
    error_code: v.error_code,
    message: v.message,
  }));
  return { ...result, semanticViolations };
}
