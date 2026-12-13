import { clusterDssWallCorners } from './corner-clustering';
import type {
  ConfirmedDoorSwing,
  ConfirmedRoomBoundary,
  ConfirmedValue,
  DssColumn,
  DssDocument,
  DssDoor,
  DssFloor,
  DssRoom,
  DssWall,
  DssWindow,
  ElementProvenance,
  Point2D,
  SemanticViolation,
  WorkerEnv,
} from './validator';

const EPSILON = 1e-6;
const GEOM_EPS = 1e-9;
const CROSS_EPS = 1e-12;
const SEM03_MAX_OFFSET_ERROR_M = 0.02;
const MIN_ROOM_AREA_SQM = 0.25;
const MIN_HOLE_AREA_SQM = 1e-6;
const MIN_POLYLINE_WALL_AREA_SQM = 0.0025;
const MIN_WALL_LENGTH_M = 0.05;

const UNIT_SCALE_BY_LABEL: Record<'mm' | 'cm' | 'm', number> = {
  mm: 0.001,
  cm: 0.01,
  m: 1.0,
};

function assertWorkerEnvLocal(workerEnv: WorkerEnv): void {
  if (workerEnv !== 'dev' && workerEnv !== 'pilot' && workerEnv !== 'production') {
    throw new Error(`Invalid workerEnv: ${String(workerEnv)}`);
  }
}

function isFinitePoint2D(pt: unknown): pt is Point2D {
  return Array.isArray(pt) && pt.length === 2 && Number.isFinite(pt[0]) && Number.isFinite(pt[1]);
}

function dist2D(a: Point2D, b: Point2D): number {
  return Math.hypot(a[0] - b[0], a[1] - b[1]);
}

export function extractOpenRingVertices(ring: readonly Point2D[]): Point2D[] {
  if (ring.length === 0) return [];
  const first = ring[0];
  const last = ring[ring.length - 1];
  if (
    ring.length >= 2 &&
    Number.isFinite(first[0]) &&
    Number.isFinite(first[1]) &&
    Number.isFinite(last[0]) &&
    Number.isFinite(last[1]) &&
    Math.abs(first[0] - last[0]) <= EPSILON &&
    Math.abs(first[1] - last[1]) <= EPSILON
  ) {
    return ring.slice(0, -1);
  }
  return ring.slice();
}

export function polygonAreaShoelace(ring: readonly Point2D[]): number {
  const verts = extractOpenRingVertices(ring);
  const n = verts.length;
  if (n < 3) return 0;
  let sum = 0;
  for (let i = 0; i < n; i++) {
    const next = verts[(i + 1) % n];
    sum += verts[i][0] * next[1] - next[0] * verts[i][1];
  }
  return Math.abs(sum) / 2;
}

export function polygonPerimeter(ring: readonly Point2D[]): number {
  const verts = extractOpenRingVertices(ring);
  const n = verts.length;
  if (n < 2) return 0;
  let total = 0;
  for (let i = 0; i < n; i++) {
    const next = verts[(i + 1) % n];
    total += Math.hypot(next[0] - verts[i][0], next[1] - verts[i][1]);
  }
  return total;
}

function orient(a: Point2D, b: Point2D, c: Point2D): number {
  return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
}

function onSegment(p: Point2D, a: Point2D, b: Point2D, eps = GEOM_EPS): boolean {
  return (
    p[0] <= Math.max(a[0], b[0]) + eps &&
    p[0] >= Math.min(a[0], b[0]) - eps &&
    p[1] <= Math.max(a[1], b[1]) + eps &&
    p[1] >= Math.min(a[1], b[1]) - eps
  );
}

function pointOnSegment2D(p: Point2D, a: Point2D, b: Point2D, eps = GEOM_EPS): boolean {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const len = Math.hypot(dx, dy);
  if (len <= eps) {
    return Math.hypot(p[0] - a[0], p[1] - a[1]) <= eps;
  }
  const cross = Math.abs(orient(a, b, p));
  return cross / len <= eps && onSegment(p, a, b, eps);
}

function segmentsIntersect(a1: Point2D, a2: Point2D, b1: Point2D, b2: Point2D): boolean {
  const o1 = orient(a1, a2, b1);
  const o2 = orient(a1, a2, b2);
  const o3 = orient(b1, b2, a1);
  const o4 = orient(b1, b2, a2);
  if (o1 * o2 < -CROSS_EPS && o3 * o4 < -CROSS_EPS) return true;
  if (Math.abs(o1) <= GEOM_EPS && onSegment(b1, a1, a2)) return true;
  if (Math.abs(o2) <= GEOM_EPS && onSegment(b2, a1, a2)) return true;
  if (Math.abs(o3) <= GEOM_EPS && onSegment(a1, b1, b2)) return true;
  if (Math.abs(o4) <= GEOM_EPS && onSegment(a2, b1, b2)) return true;
  return false;
}

export function hasSelfIntersection(ring: readonly Point2D[]): boolean {
  const verts = extractOpenRingVertices(ring);
  const n = verts.length;
  if (n < 3) return true;
  for (let i = 0; i < n; i++) {
    const a1 = verts[i];
    const a2 = verts[(i + 1) % n];
    for (let j = i + 1; j < n; j++) {
      // Skip adjacent edges in modulo ring
      if (j === (i + 1) % n || i === (j + 1) % n) continue;
      const b1 = verts[j];
      const b2 = verts[(j + 1) % n];
      if (segmentsIntersect(a1, a2, b1, b2)) {
        return true;
      }
    }
  }
  return false;
}

export function isClosedRingValid(ring: readonly Point2D[], minArea: number): { valid: boolean; reason?: string } {
  if (!Array.isArray(ring) || ring.length < 4) {
    return { valid: false, reason: 'Ring must have >= 4 coordinates' };
  }
  for (const pt of ring) {
    if (!isFinitePoint2D(pt)) {
      return { valid: false, reason: 'Ring contains non-finite coordinates' };
    }
  }
  const first = ring[0];
  const last = ring[ring.length - 1];
  if (Math.abs(first[0] - last[0]) > EPSILON || Math.abs(first[1] - last[1]) > EPSILON) {
    return { valid: false, reason: `Ring not closed (first=${first}, last=${last})` };
  }
  const openVertices = extractOpenRingVertices(ring);
  const distinctVertices = new Set(openVertices.map((p) => `${p[0].toFixed(6)},${p[1].toFixed(6)}`));
  if (distinctVertices.size < 3 || distinctVertices.size !== openVertices.length) {
    return { valid: false, reason: 'Ring must have >= 3 unique open vertices with no duplicates' };
  }
  if (hasSelfIntersection(openVertices)) {
    return { valid: false, reason: 'Ring has edge self-intersection' };
  }
  const area = polygonAreaShoelace(openVertices);
  if (area <= minArea) {
    return { valid: false, reason: `Ring area ${area} <= ${minArea}` };
  }
  return { valid: true };
}

export function pointInPolygon2D(pt: Point2D, ring: readonly Point2D[]): boolean {
  if (!isFinitePoint2D(pt)) return false;
  const verts = extractOpenRingVertices(ring);
  const n = verts.length;
  if (n < 3) return false;
  let inside = false;
  for (let i = 0; i < n; i++) {
    const curr = verts[i];
    const prev = verts[(i + n - 1) % n];
    const xi = curr[0];
    const yi = curr[1];
    const xj = prev[0];
    const yj = prev[1];
    const intersect = yi > pt[1] !== yj > pt[1] && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

export function pointOnPolygonBoundary(pt: Point2D, ring: readonly Point2D[], eps = GEOM_EPS): boolean {
  if (!isFinitePoint2D(pt)) return false;
  const verts = extractOpenRingVertices(ring);
  const n = verts.length;
  if (n < 2) return false;
  for (let i = 0; i < n; i++) {
    if (pointOnSegment2D(pt, verts[i], verts[(i + 1) % n], eps)) {
      return true;
    }
  }
  return false;
}

export function polygonsBoundariesIntersectOrTouch(ringA: readonly Point2D[], ringB: readonly Point2D[]): boolean {
  const vertsA = extractOpenRingVertices(ringA);
  const vertsB = extractOpenRingVertices(ringB);
  const nA = vertsA.length;
  const nB = vertsB.length;
  for (let i = 0; i < nA; i++) {
    const a1 = vertsA[i];
    const a2 = vertsA[(i + 1) % nA];
    for (let j = 0; j < nB; j++) {
      const b1 = vertsB[j];
      const b2 = vertsB[(j + 1) % nB];
      if (segmentsIntersect(a1, a2, b1, b2)) {
        return true;
      }
    }
  }
  return false;
}

export function isPolygonStrictlyInside(innerRing: readonly Point2D[], outerRing: readonly Point2D[]): boolean {
  const innerVerts = extractOpenRingVertices(innerRing);
  if (innerVerts.length < 3) return false;
  for (const v of innerVerts) {
    if (pointOnPolygonBoundary(v, outerRing) || !pointInPolygon2D(v, outerRing)) {
      return false;
    }
  }
  return !polygonsBoundariesIntersectOrTouch(innerVerts, outerRing);
}

export function polygonsOverlapOrTouch(ringA: readonly Point2D[], ringB: readonly Point2D[]): boolean {
  if (polygonsBoundariesIntersectOrTouch(ringA, ringB)) {
    return true;
  }
  const vertsA = extractOpenRingVertices(ringA);
  const vertsB = extractOpenRingVertices(ringB);
  for (const va of vertsA) {
    if (pointInPolygon2D(va, vertsB) || pointOnPolygonBoundary(va, vertsB)) {
      return true;
    }
  }
  for (const vb of vertsB) {
    if (pointInPolygon2D(vb, vertsA) || pointOnPolygonBoundary(vb, vertsA)) {
      return true;
    }
  }
  return false;
}

function isNonEmptyString(val: unknown): val is string {
  return typeof val === 'string' && val.length > 0;
}

function parseFiniteTimestamp(val: unknown): number | null {
  if (!isNonEmptyString(val)) return null;
  const ts = Date.parse(val);
  return Number.isFinite(ts) ? ts : null;
}

export function isConfirmedValueValid(cv: ConfirmedValue<unknown>): boolean {
  return (
    cv.confirmed === true &&
    isNonEmptyString(cv.confirmed_by_user_id) &&
    parseFiniteTimestamp(cv.confirmed_at) !== null &&
    isNonEmptyString(cv.confirmation_event_id)
  );
}

export function isConfirmedSwingValid(sw: ConfirmedDoorSwing): boolean {
  return (
    sw.confirmed === true &&
    sw.swing_direction !== 'unknown' &&
    sw.hinge_side !== 'unknown' &&
    isNonEmptyString(sw.confirmed_by_user_id) &&
    parseFiniteTimestamp(sw.confirmed_at) !== null &&
    isNonEmptyString(sw.confirmation_event_id)
  );
}

export function isConfirmedBoundaryValid(bd: ConfirmedRoomBoundary): boolean {
  return (
    bd.confirmed === true &&
    isNonEmptyString(bd.confirmed_by_user_id) &&
    parseFiniteTimestamp(bd.confirmed_at) !== null &&
    isNonEmptyString(bd.confirmation_event_id)
  );
}

export function collectElementConfirmedFields(
  elType: 'floor' | 'wall' | 'door' | 'window' | 'column' | 'room',
  el: unknown,
): Array<{ ok: boolean; confirmed: boolean; confirmed_at: string | null }> {
  if (elType === 'floor') {
    const f = el as DssFloor;
    return [
      {
        ok: isConfirmedValueValid(f.default_ceiling_height_m),
        confirmed: f.default_ceiling_height_m.confirmed,
        confirmed_at: f.default_ceiling_height_m.confirmed_at,
      },
      {
        ok: isConfirmedValueValid(f.slab_thickness_m),
        confirmed: f.slab_thickness_m.confirmed,
        confirmed_at: f.slab_thickness_m.confirmed_at,
      },
    ];
  }
  if (elType === 'wall') {
    const w = el as DssWall;
    return [
      {
        ok: isConfirmedValueValid(w.thickness_m),
        confirmed: w.thickness_m.confirmed,
        confirmed_at: w.thickness_m.confirmed_at,
      },
      {
        ok: isConfirmedValueValid(w.height_m),
        confirmed: w.height_m.confirmed,
        confirmed_at: w.height_m.confirmed_at,
      },
    ];
  }
  if (elType === 'door') {
    const d = el as DssDoor;
    return [
      {
        ok: isConfirmedValueValid(d.width_m),
        confirmed: d.width_m.confirmed,
        confirmed_at: d.width_m.confirmed_at,
      },
      {
        ok: isConfirmedValueValid(d.height_m),
        confirmed: d.height_m.confirmed,
        confirmed_at: d.height_m.confirmed_at,
      },
      {
        ok: isConfirmedSwingValid(d.swing),
        confirmed: d.swing.confirmed,
        confirmed_at: d.swing.confirmed_at,
      },
    ];
  }
  if (elType === 'window') {
    const w = el as DssWindow;
    return [
      {
        ok: isConfirmedValueValid(w.width_m),
        confirmed: w.width_m.confirmed,
        confirmed_at: w.width_m.confirmed_at,
      },
      {
        ok: isConfirmedValueValid(w.sill_height_m),
        confirmed: w.sill_height_m.confirmed,
        confirmed_at: w.sill_height_m.confirmed_at,
      },
      {
        ok: isConfirmedValueValid(w.head_height_m),
        confirmed: w.head_height_m.confirmed,
        confirmed_at: w.head_height_m.confirmed_at,
      },
    ];
  }
  if (elType === 'column') {
    const c = el as DssColumn;
    const out: Array<{ ok: boolean; confirmed: boolean; confirmed_at: string | null }> = [
      {
        ok: isConfirmedValueValid(c.height_m),
        confirmed: c.height_m.confirmed,
        confirmed_at: c.height_m.confirmed_at,
      },
    ];
    if (c.shape === 'rectangular') {
      out.push(
        {
          ok: !!c.dimensions.width_m && isConfirmedValueValid(c.dimensions.width_m),
          confirmed: c.dimensions.width_m?.confirmed ?? false,
          confirmed_at: c.dimensions.width_m?.confirmed_at ?? null,
        },
        {
          ok: !!c.dimensions.depth_m && isConfirmedValueValid(c.dimensions.depth_m),
          confirmed: c.dimensions.depth_m?.confirmed ?? false,
          confirmed_at: c.dimensions.depth_m?.confirmed_at ?? null,
        },
      );
    } else {
      out.push({
        ok: !!c.dimensions.diameter_m && isConfirmedValueValid(c.dimensions.diameter_m),
        confirmed: c.dimensions.diameter_m?.confirmed ?? false,
        confirmed_at: c.dimensions.diameter_m?.confirmed_at ?? null,
      });
    }
    return out;
  }
  const r = el as DssRoom;
  return [
    {
      ok: isConfirmedBoundaryValid(r.boundary),
      confirmed: r.boundary.confirmed,
      confirmed_at: r.boundary.confirmed_at,
    },
    {
      ok: isConfirmedValueValid(r.ceiling_height_m),
      confirmed: r.ceiling_height_m.confirmed,
      confirmed_at: r.ceiling_height_m.confirmed_at,
    },
  ];
}

/**
 * Exact SEM-03 opening centerline & dual longitudinal span placement validation.
 */
export function validateDssOpeningPlacement(
  openingLabel: string,
  centerXy: Point2D,
  offsetAlongWallM: number,
  widthM: number,
  hostWall: DssWall,
): SemanticViolation[] {
  const out: SemanticViolation[] = [];
  if (hostWall.geometry_type !== 'centerline_pair' || !hostWall.start_xy || !hostWall.end_xy) {
    out.push({
      rule_id: 'SEM-03B',
      error_code: 'UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE',
      message: `${openingLabel} references non-centerline_pair wall ${hostWall.wall_id}`,
    });
    return out;
  }
  if (
    !isFinitePoint2D(centerXy) ||
    !Number.isFinite(offsetAlongWallM) ||
    !Number.isFinite(widthM) ||
    widthM <= 0
  ) {
    out.push({
      rule_id: 'SEM-03',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: `${openingLabel} has non-finite placement geometry on wall ${hostWall.wall_id}`,
    });
    return out;
  }
  if (!isFinitePoint2D(hostWall.start_xy) || !isFinitePoint2D(hostWall.end_xy)) {
    return out; // Covered by SEM-02 wall coordinate check
  }

  const dx = hostWall.end_xy[0] - hostWall.start_xy[0];
  const dy = hostWall.end_xy[1] - hostWall.start_xy[1];
  const wallLen = Math.hypot(dx, dy);
  if (wallLen < MIN_WALL_LENGTH_M) {
    return out; // Covered by SEM-02 minimum length check
  }

  const ux = dx / wallLen;
  const uy = dy / wallLen;
  const nx = -uy;
  const ny = ux;
  const rx = centerXy[0] - hostWall.start_xy[0];
  const ry = centerXy[1] - hostWall.start_xy[1];

  const dPerp = Math.abs(rx * nx + ry * ny);
  const sProj = rx * ux + ry * uy;
  const sRep = offsetAlongWallM;
  const halfW = widthM / 2;

  const perpBad = dPerp > SEM03_MAX_OFFSET_ERROR_M + GEOM_EPS;
  const offsetMismatch = Math.abs(sRep - sProj) > SEM03_MAX_OFFSET_ERROR_M + GEOM_EPS;
  const repSpanOut = sRep - halfW < -GEOM_EPS || sRep + halfW > wallLen + GEOM_EPS;
  const projSpanOut = sProj - halfW < -GEOM_EPS || sProj + halfW > wallLen + GEOM_EPS;

  if (perpBad || offsetMismatch || repSpanOut || projSpanOut) {
    const reasons: string[] = [];
    if (perpBad) reasons.push(`d_perp=${dPerp.toFixed(4)}m > ${SEM03_MAX_OFFSET_ERROR_M}m`);
    if (offsetMismatch) reasons.push(`|s_rep-s_proj|=${Math.abs(sRep - sProj).toFixed(4)}m > ${SEM03_MAX_OFFSET_ERROR_M}m`);
    if (repSpanOut) reasons.push(`reported span [${(sRep - halfW).toFixed(4)}, ${(sRep + halfW).toFixed(4)}] outside [0, ${wallLen.toFixed(4)}]`);
    if (projSpanOut) reasons.push(`projected span [${(sProj - halfW).toFixed(4)}, ${(sProj + halfW).toFixed(4)}] outside [0, ${wallLen.toFixed(4)}]`);

    out.push({
      rule_id: 'SEM-03',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: `${openingLabel} placement violates SEM-03 on wall ${hostWall.wall_id}: ${reasons.join('; ')}`,
    });
  }

  return out;
}

function validateUniqueIdsAndIndex<T>(
  items: readonly T[],
  getId: (item: T) => string,
  entityLabel: string,
  violations: SemanticViolation[],
): Map<string, T> {
  const byId = new Map<string, T>();
  for (const item of items) {
    const id = getId(item);
    if (!isNonEmptyString(id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `${entityLabel} has empty or missing identifier`,
      });
      continue;
    }
    if (byId.has(id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Duplicate ${entityLabel} ID: ${id}`,
      });
    } else {
      byId.set(id, item);
    }
  }
  return byId;
}

function validateCoordinateSystemAndUnitsConsistency(
  dss: DssDocument,
  violations: SemanticViolation[],
): void {
  const tx = dss.coordinate_system.transformation;
  if (
    !isFinitePoint2D(tx.source_coordinate_system.source_origin_xy) ||
    !Number.isFinite(tx.rotation_deg) ||
    !isFinitePoint2D(tx.translation_m) ||
    (tx.scale_factor !== null && (!Number.isFinite(tx.scale_factor) || tx.scale_factor <= 0))
  ) {
    violations.push({
      rule_id: 'SEM-13',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: 'coordinate_system.transformation contains non-finite or non-positive transformation parameters',
    });
  }

  const insunits = dss.units.detected_dxf_insunits;
  const expectedLabel =
    insunits === 0
      ? 'unitless'
      : insunits === 1
        ? 'inches'
        : insunits === 2
          ? 'feet'
          : insunits === 4
            ? 'mm'
            : insunits === 5
              ? 'cm'
              : insunits === 6
                ? 'm'
                : 'unsupported';

  if (dss.units.detected_unit_label !== expectedLabel) {
    violations.push({
      rule_id: 'SEM-07',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: `units.detected_unit_label '${dss.units.detected_unit_label}' does not match detected_dxf_insunits=${insunits} ('${expectedLabel}')`,
    });
  }

  const requiresUnitConfirm = insunits === 0 || insunits === 1 || insunits === 2 || expectedLabel === 'unsupported';
  if (requiresUnitConfirm && dss.units.unit_confirmation_required !== true) {
    violations.push({
      rule_id: 'SEM-07',
      error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
      message: `detected_dxf_insunits=${insunits} requires unit_confirmation_required=true`,
    });
  }

  if (dss.units.confirmed_unit_label !== null) {
    const expectedScale = UNIT_SCALE_BY_LABEL[dss.units.confirmed_unit_label];
    if (
      dss.units.scale_factor_to_meters === null ||
      !Number.isFinite(dss.units.scale_factor_to_meters) ||
      Math.abs(dss.units.scale_factor_to_meters - expectedScale) > GEOM_EPS
    ) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `units.scale_factor_to_meters (${String(dss.units.scale_factor_to_meters)}) mismatches confirmed_unit_label '${dss.units.confirmed_unit_label}' (expected ${expectedScale})`,
      });
    }
    if (tx.source_units !== null && tx.source_units !== dss.units.confirmed_unit_label) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `coordinate_system.transformation.source_units '${tx.source_units}' mismatches units.confirmed_unit_label '${dss.units.confirmed_unit_label}'`,
      });
    }
    if (
      tx.scale_factor !== null &&
      dss.units.scale_factor_to_meters !== null &&
      Math.abs(tx.scale_factor - dss.units.scale_factor_to_meters) > GEOM_EPS
    ) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `coordinate_system.transformation.scale_factor (${tx.scale_factor}) mismatches units.scale_factor_to_meters (${dss.units.scale_factor_to_meters})`,
      });
    }
  }
}

function validateRoomsSemantics(dss: DssDocument, violations: SemanticViolation[]): void {
  for (const room of dss.rooms) {
    const outerRing = room.boundary.boundary_polygon_xy;
    const outerCheck = isClosedRingValid(outerRing, MIN_ROOM_AREA_SQM);
    if (!outerCheck.valid) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Room ${room.room_id}: ${outerCheck.reason}`,
      });
    }

    const validHoles: Point2D[][] = [];
    for (let idx = 0; idx < room.boundary.hole_polygons_xy.length; idx++) {
      const hole = room.boundary.hole_polygons_xy[idx];
      const holeCheck = isClosedRingValid(hole, MIN_HOLE_AREA_SQM);
      if (!holeCheck.valid) {
        violations.push({
          rule_id: 'SEM-01',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Room ${room.room_id} hole[${idx}]: ${holeCheck.reason}`,
        });
        continue;
      }
      if (outerCheck.valid && !isPolygonStrictlyInside(hole, outerRing)) {
        violations.push({
          rule_id: 'SEM-01',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Room ${room.room_id} hole[${idx}] is not strictly inside outer boundary_polygon_xy`,
        });
      }
      validHoles.push(hole);
    }

    for (let i = 0; i < validHoles.length; i++) {
      for (let j = i + 1; j < validHoles.length; j++) {
        if (polygonsOverlapOrTouch(validHoles[i], validHoles[j])) {
          violations.push({
            rule_id: 'SEM-01',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Room ${room.room_id} holes are not pairwise disjoint`,
          });
        }
      }
    }

    if (!Number.isFinite(room.boundary.area_sqm) || room.boundary.area_sqm <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Room ${room.room_id} has non-finite or non-positive area_sqm`,
      });
    }
    if (!Number.isFinite(room.boundary.perimeter_m) || room.boundary.perimeter_m <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Room ${room.room_id} has non-finite or non-positive perimeter_m`,
      });
    }
    if (!Number.isFinite(room.ceiling_height_m.value) || room.ceiling_height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Room ${room.room_id} has non-finite or non-positive ceiling_height_m`,
      });
    }

    if (outerCheck.valid && validHoles.length === room.boundary.hole_polygons_xy.length) {
      const outerArea = polygonAreaShoelace(outerRing);
      const holesArea = validHoles.reduce((acc, h) => acc + polygonAreaShoelace(h), 0);
      const netArea = outerArea - holesArea;
      if (netArea <= MIN_ROOM_AREA_SQM) {
        violations.push({
          rule_id: 'SEM-01',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Room ${room.room_id} net area ${netArea.toFixed(4)} <= ${MIN_ROOM_AREA_SQM} sqm`,
        });
      }

      if (Number.isFinite(room.boundary.area_sqm)) {
        const areaTol = Math.max(0.05, 0.01 * netArea);
        if (Math.abs(room.boundary.area_sqm - netArea) > areaTol + GEOM_EPS) {
          violations.push({
            rule_id: 'SEM-01',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Room ${room.room_id} reported area_sqm (${room.boundary.area_sqm}) differs from computed net area (${netArea.toFixed(4)}) beyond tolerance ${areaTol.toFixed(4)}`,
          });
        }
      }

      const computedPerimeter =
        polygonPerimeter(outerRing) + validHoles.reduce((acc, h) => acc + polygonPerimeter(h), 0);
      if (Number.isFinite(room.boundary.perimeter_m)) {
        const perimTol = Math.max(0.05, 0.01 * computedPerimeter);
        if (Math.abs(room.boundary.perimeter_m - computedPerimeter) > perimTol + GEOM_EPS) {
          violations.push({
            rule_id: 'SEM-01',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Room ${room.room_id} reported perimeter_m (${room.boundary.perimeter_m}) differs from computed perimeter (${computedPerimeter.toFixed(4)}) beyond tolerance ${perimTol.toFixed(4)}`,
          });
        }
      }
    }

    if (room.mep_zones) {
      const zoneIds = new Set<string>();
      for (const zone of room.mep_zones) {
        if (!isNonEmptyString(zone.zone_id) || zoneIds.has(zone.zone_id)) {
          violations.push({
            rule_id: 'SEM-06',
            error_code: 'REFERENTIAL_INTEGRITY_ERROR',
            message: `Room ${room.room_id} has invalid or duplicate mep_zone zone_id '${zone.zone_id}'`,
          });
        } else {
          zoneIds.add(zone.zone_id);
        }
        if (!isFinitePoint2D(zone.position_xy)) {
          violations.push({
            rule_id: 'SEM-01',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Room ${room.room_id} mep_zone ${zone.zone_id} has non-finite position_xy`,
          });
        }
      }
    }
  }
}

function validateWallsAndCornersSemantics(
  dss: DssDocument,
  floorById: Map<string, DssFloor>,
  violations: SemanticViolation[],
): void {
  let minWallX = Infinity;
  let minWallY = Infinity;
  let hasFiniteWallVertex = false;
  let allWallsHaveFiniteCoords = true;

  for (const wall of dss.walls) {
    const hostFloor = floorById.get(wall.floor_id);
    if (!hostFloor) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Wall ${wall.wall_id} unknown floor ${wall.floor_id}`,
      });
    }

    if (!Number.isFinite(wall.thickness_m.value) || wall.thickness_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has invalid thickness_m (${String(wall.thickness_m.value)})`,
      });
    }
    if (!Number.isFinite(wall.height_m.value) || wall.height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has invalid height_m (${String(wall.height_m.value)})`,
      });
    }
    if (!Number.isFinite(wall.base_elevation_m)) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has non-finite base_elevation_m`,
      });
    } else if (hostFloor && Number.isFinite(hostFloor.elevation_m) && wall.base_elevation_m < hostFloor.elevation_m - GEOM_EPS) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} base_elevation_m (${wall.base_elevation_m}) is below host floor ${hostFloor.floor_id} elevation_m (${hostFloor.elevation_m})`,
      });
    }

    if (wall.geometry_type === 'centerline_pair') {
      if (wall.polygon_xy !== undefined) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id} has geometry_type='centerline_pair' but carries polygon_xy`,
        });
      }
      if (!isFinitePoint2D(wall.start_xy) || !isFinitePoint2D(wall.end_xy)) {
        allWallsHaveFiniteCoords = false;
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id} has missing or non-finite start_xy/end_xy`,
        });
      } else {
        if (dist2D(wall.start_xy, wall.end_xy) < MIN_WALL_LENGTH_M) {
          violations.push({
            rule_id: 'SEM-02',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Wall ${wall.wall_id} length < ${MIN_WALL_LENGTH_M} m`,
          });
        }
        hasFiniteWallVertex = true;
        minWallX = Math.min(minWallX, wall.start_xy[0], wall.end_xy[0]);
        minWallY = Math.min(minWallY, wall.start_xy[1], wall.end_xy[1]);
      }
    } else if (wall.geometry_type === 'closed_polyline') {
      if (wall.start_xy !== undefined || wall.end_xy !== undefined) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id} has geometry_type='closed_polyline' but carries start_xy/end_xy`,
        });
      }
      const ringCheck = wall.polygon_xy
        ? isClosedRingValid(wall.polygon_xy, MIN_POLYLINE_WALL_AREA_SQM)
        : { valid: false, reason: 'missing polygon_xy' };
      if (!ringCheck.valid) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id}: ${ringCheck.reason}`,
        });
      }
      for (const pt of wall.polygon_xy ?? []) {
        if (!isFinitePoint2D(pt)) {
          allWallsHaveFiniteCoords = false;
        } else {
          hasFiniteWallVertex = true;
          minWallX = Math.min(minWallX, pt[0]);
          minWallY = Math.min(minWallY, pt[1]);
        }
      }
    } else {
      allWallsHaveFiniteCoords = false;
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has unsupported geometry_type '${String(wall.geometry_type)}'`,
      });
    }
  }

  if (
    dss.walls.length > 0 &&
    allWallsHaveFiniteCoords &&
    hasFiniteWallVertex &&
    (Math.abs(minWallX) > EPSILON || Math.abs(minWallY) > EPSILON)
  ) {
    violations.push({
      rule_id: 'SEM-13',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: `Wall bbox min (${minWallX}, ${minWallY}) must equal (0, 0) within 1e-6 m`,
    });
  }

  // Deterministic corner clustering manifold & Z-overlap validation
  const clustering = clusterDssWallCorners(dss);
  for (const cv of clustering.semanticViolations) {
    if (cv.error_code === 'NON_MANIFOLD_WALL_BOOLEAN') {
      violations.push(cv);
    }
  }
}

export function validateDssSemantics(dss: DssDocument, workerEnv: WorkerEnv): SemanticViolation[] {
  assertWorkerEnvLocal(workerEnv);
  const violations: SemanticViolation[] = [];

  validateCoordinateSystemAndUnitsConsistency(dss, violations);

  // Validate finite floor scalars and duplicate IDs across all entity collections
  for (const floor of dss.floors) {
    if (
      !Number.isFinite(floor.elevation_m) ||
      !Number.isFinite(floor.default_ceiling_height_m.value) ||
      floor.default_ceiling_height_m.value <= 0 ||
      !Number.isFinite(floor.slab_thickness_m.value) ||
      floor.slab_thickness_m.value <= 0
    ) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Floor ${floor.floor_id} has non-finite or non-positive elevation/height/slab dimensions`,
      });
    }
  }

  const floorById = validateUniqueIdsAndIndex(dss.floors, (f) => f.floor_id, 'floor', violations);
  const wallById = validateUniqueIdsAndIndex(dss.walls, (w) => w.wall_id, 'wall', violations);
  const doorById = validateUniqueIdsAndIndex(dss.doors, (d) => d.door_id, 'door', violations);
  const windowById = validateUniqueIdsAndIndex(dss.windows, (w) => w.window_id, 'window', violations);
  validateUniqueIdsAndIndex(dss.columns, (c) => c.column_id, 'column', violations);
  validateUniqueIdsAndIndex(dss.rooms, (r) => r.room_id, 'room', violations);
  validateUniqueIdsAndIndex(dss.geometry_validation.issues, (iss) => iss.issue_id, 'validation issue', violations);

  // SEM-01: Rooms polygons, holes, net area & tolerance checks
  validateRoomsSemantics(dss, violations);

  // SEM-02, SEM-04, SEM-06, SEM-13: Walls, elevations, corner clustering & origin
  validateWallsAndCornersSemantics(dss, floorById, violations);

  // Doors: SEM-06, SEM-03B, SEM-03, SEM-04
  for (const door of dss.doors) {
    if (!floorById.has(door.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Door ${door.door_id} unknown floor ${door.floor_id}`,
      });
    }
    if (!Number.isFinite(door.width_m.value) || door.width_m.value <= 0 || !Number.isFinite(door.height_m.value) || door.height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Door ${door.door_id} has non-finite or non-positive width_m/height_m`,
      });
    }
    if (!Number.isFinite(door.swing.swing_angle_deg) || door.swing.swing_angle_deg < 0 || door.swing.swing_angle_deg > 180) {
      violations.push({
        rule_id: 'SEM-03',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Door ${door.door_id} has invalid swing_angle_deg (${String(door.swing.swing_angle_deg)})`,
      });
    }
    if (door.host_wall_id !== null) {
      const host = wallById.get(door.host_wall_id);
      if (!host) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Door ${door.door_id} unknown host_wall_id ${door.host_wall_id}`,
        });
      } else {
        if (door.floor_id !== host.floor_id) {
          violations.push({
            rule_id: 'SEM-06',
            error_code: 'REFERENTIAL_INTEGRITY_ERROR',
            message: `Door ${door.door_id} floor ${door.floor_id} mismatches host wall ${host.wall_id} floor ${host.floor_id}`,
          });
        }
        violations.push(
          ...validateDssOpeningPlacement(
            `Door ${door.door_id}`,
            door.center_xy,
            door.offset_along_wall_m,
            door.width_m.value,
            host,
          ),
        );
        if (Number.isFinite(door.height_m.value) && Number.isFinite(host.height_m.value) && door.height_m.value > host.height_m.value + GEOM_EPS) {
          violations.push({
            rule_id: 'SEM-04',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Door ${door.door_id} height exceeds host wall height`,
          });
        }
      }
    } else if (!isFinitePoint2D(door.center_xy) || !Number.isFinite(door.offset_along_wall_m)) {
      violations.push({
        rule_id: 'SEM-03',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Door ${door.door_id} has non-finite center_xy or offset_along_wall_m`,
      });
    }
  }

  // Windows: SEM-06, SEM-03B, SEM-03, SEM-04
  for (const win of dss.windows) {
    if (!floorById.has(win.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Window ${win.window_id} unknown floor ${win.floor_id}`,
      });
    }
    if (
      !Number.isFinite(win.width_m.value) ||
      win.width_m.value <= 0 ||
      !Number.isFinite(win.sill_height_m.value) ||
      !Number.isFinite(win.head_height_m.value)
    ) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Window ${win.window_id} has non-finite dimensions`,
      });
    } else if (win.head_height_m.value <= win.sill_height_m.value) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Window ${win.window_id} head_height_m <= sill_height_m`,
      });
    }
    if (win.host_wall_id !== null) {
      const host = wallById.get(win.host_wall_id);
      if (!host) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Window ${win.window_id} unknown host_wall_id ${win.host_wall_id}`,
        });
      } else {
        if (win.floor_id !== host.floor_id) {
          violations.push({
            rule_id: 'SEM-06',
            error_code: 'REFERENTIAL_INTEGRITY_ERROR',
            message: `Window ${win.window_id} floor ${win.floor_id} mismatches host wall ${host.wall_id} floor ${host.floor_id}`,
          });
        }
        violations.push(
          ...validateDssOpeningPlacement(
            `Window ${win.window_id}`,
            win.center_xy,
            win.offset_along_wall_m,
            win.width_m.value,
            host,
          ),
        );
        if (
          Number.isFinite(win.head_height_m.value) &&
          Number.isFinite(host.height_m.value) &&
          win.head_height_m.value > host.height_m.value + GEOM_EPS
        ) {
          violations.push({
            rule_id: 'SEM-04',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Window ${win.window_id} head_height_m exceeds host wall height`,
          });
        }
      }
    } else if (!isFinitePoint2D(win.center_xy) || !Number.isFinite(win.offset_along_wall_m)) {
      violations.push({
        rule_id: 'SEM-03',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Window ${win.window_id} has non-finite center_xy or offset_along_wall_m`,
      });
    }
  }

  // Columns: SEM-05 & SEM-06
  for (const col of dss.columns) {
    if (!floorById.has(col.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Column ${col.column_id} unknown floor ${col.floor_id}`,
      });
    }
    if (!isFinitePoint2D(col.center_xy) || !Number.isFinite(col.rotation_deg) || !Number.isFinite(col.height_m.value) || col.height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-05',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Column ${col.column_id} has non-finite center_xy, rotation_deg, or invalid height_m`,
      });
    }
    if (col.shape === 'rectangular') {
      if (
        !col.dimensions.width_m ||
        !col.dimensions.depth_m ||
        col.dimensions.diameter_m !== undefined ||
        !Number.isFinite(col.dimensions.width_m.value) ||
        col.dimensions.width_m.value <= 0 ||
        !Number.isFinite(col.dimensions.depth_m.value) ||
        col.dimensions.depth_m.value <= 0
      ) {
        violations.push({
          rule_id: 'SEM-05',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Rectangular column ${col.column_id} invalid dims`,
        });
      }
    } else if (
      !col.dimensions.diameter_m ||
      col.dimensions.width_m !== undefined ||
      col.dimensions.depth_m !== undefined ||
      !Number.isFinite(col.dimensions.diameter_m.value) ||
      col.dimensions.diameter_m.value <= 0
    ) {
      violations.push({
        rule_id: 'SEM-05',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Circular column ${col.column_id} invalid dims`,
      });
    }
  }

  // Rooms: SEM-06 (references, duplicates, and same-floor integrity)
  for (const room of dss.rooms) {
    if (!floorById.has(room.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Room ${room.room_id} unknown floor ${room.floor_id}`,
      });
    }

    const seenWallRefs = new Set<string>();
    for (const wid of room.wall_ids) {
      if (seenWallRefs.has(wid)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} has duplicate wall_id ${wid}`,
        });
      }
      seenWallRefs.add(wid);
      const wall = wallById.get(wid);
      if (!wall) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} unknown wall ${wid}`,
        });
      } else if (wall.floor_id !== room.floor_id) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} (floor ${room.floor_id}) references wall ${wid} on floor ${wall.floor_id}`,
        });
      }
    }

    const seenDoorRefs = new Set<string>();
    for (const did of room.door_ids) {
      if (seenDoorRefs.has(did)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} has duplicate door_id ${did}`,
        });
      }
      seenDoorRefs.add(did);
      const door = doorById.get(did);
      if (!door) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} unknown door ${did}`,
        });
      } else if (door.floor_id !== room.floor_id) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} (floor ${room.floor_id}) references door ${did} on floor ${door.floor_id}`,
        });
      }
    }

    const seenWindowRefs = new Set<string>();
    for (const winId of room.window_ids) {
      if (seenWindowRefs.has(winId)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} has duplicate window_id ${winId}`,
        });
      }
      seenWindowRefs.add(winId);
      const win = windowById.get(winId);
      if (!win) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} unknown window ${winId}`,
        });
      } else if (win.floor_id !== room.floor_id) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Room ${room.room_id} (floor ${room.floor_id}) references window ${winId} on floor ${win.floor_id}`,
        });
      }
    }
  }

  // Gather typed elements once for SEM-10 / SEM-11 / SEM-12 / SEM-07
  const allTypedElements: Array<{
    type: 'floor' | 'wall' | 'door' | 'window' | 'column' | 'room';
    id: string;
    provenance: ElementProvenance;
    item: unknown;
  }> = [
    ...dss.floors.map((f) => ({ type: 'floor' as const, id: f.floor_id, provenance: f.provenance, item: f })),
    ...dss.walls.map((w) => ({ type: 'wall' as const, id: w.wall_id, provenance: w.provenance, item: w })),
    ...dss.doors.map((d) => ({ type: 'door' as const, id: d.door_id, provenance: d.provenance, item: d })),
    ...dss.windows.map((w) => ({ type: 'window' as const, id: w.window_id, provenance: w.provenance, item: w })),
    ...dss.columns.map((c) => ({ type: 'column' as const, id: c.column_id, provenance: c.provenance, item: c })),
    ...dss.rooms.map((r) => ({ type: 'room' as const, id: r.room_id, provenance: r.provenance, item: r })),
  ];

  // SEM-10: Mock / safety checks (metadata & element provenance)
  if (
    (dss.source_metadata.parser_engine === 'mock_fixture' && !dss.source_metadata.is_mock_fixture) ||
    (dss.source_metadata.parser_engine === 'ezdxf' && dss.source_metadata.is_mock_fixture)
  ) {
    violations.push({
      rule_id: 'SEM-10',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: 'parser_engine / is_mock_fixture mismatch',
    });
  }
  if (workerEnv === 'production') {
    if (dss.source_metadata.is_mock_fixture || dss.source_metadata.parser_engine === 'mock_fixture') {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'MOCK_INPUT_FORBIDDEN_IN_PROD',
        message: 'Mock fixture DSS forbidden in production',
      });
    }
    const mockElements = allTypedElements.filter((el) => el.provenance.source === 'mock_fixture');
    if (mockElements.length > 0) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'MOCK_INPUT_FORBIDDEN_IN_PROD',
        message: `Element provenance source='mock_fixture' forbidden in production (${mockElements[0].type} ${mockElements[0].id})`,
      });
    }
  }

  // SEM-11: Precedence & confidence score on each element
  const allConfirmedTimestamps: number[] = [];
  let hasInvalidConfirmedTimestamp = false;
  if (dss.units.unit_confirmed_by_human || dss.units.confirmed_at !== null) {
    const unitTs = parseFiniteTimestamp(dss.units.confirmed_at);
    if (unitTs === null) {
      if (dss.units.unit_confirmed_by_human) hasInvalidConfirmedTimestamp = true;
    } else {
      allConfirmedTimestamps.push(unitTs);
    }
  }

  for (const el of allTypedElements) {
    if (!Number.isFinite(el.provenance.confidence_score) || el.provenance.confidence_score < 0 || el.provenance.confidence_score > 1) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `${el.type} ${el.id} provenance.confidence_score must be finite in [0, 1]`,
      });
    }

    const fields = collectElementConfirmedFields(el.type, el.item);
    for (const f of fields) {
      if (f.confirmed) {
        const parsed = parseFiniteTimestamp(f.confirmed_at);
        if (parsed === null) {
          hasInvalidConfirmedTimestamp = true;
        } else {
          allConfirmedTimestamps.push(parsed);
        }
      }
    }
    if (el.provenance.confirmation_status === 'confirmed' && !fields.every((f) => f.ok)) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: `${el.type} ${el.id} has confirmation_status='confirmed' with unconfirmed per-value fields`,
      });
    }
  }

  // SEM-12: Metrics & timestamps
  const m = dss.geometry_validation.metrics;
  if (
    m.floor_count !== dss.floors.length ||
    m.wall_count !== dss.walls.length ||
    m.door_count !== dss.doors.length ||
    m.window_count !== dss.windows.length ||
    m.column_count !== dss.columns.length ||
    m.room_count !== dss.rooms.length ||
    !Number.isInteger(m.open_gap_count) ||
    m.open_gap_count < 0 ||
    !Number.isInteger(m.unmapped_entity_count) ||
    m.unmapped_entity_count < 0
  ) {
    violations.push({
      rule_id: 'SEM-12',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: 'geometry_validation.metrics counts do not match element array lengths or contain invalid counters',
    });
  }

  const gv = dss.geometry_validation;
  const topConfirmed = gv.human_confirmed || gv.status === 'confirmed';
  if (topConfirmed) {
    const topTs = parseFiniteTimestamp(gv.confirmed_at);
    if (topTs === null || hasInvalidConfirmedTimestamp || allConfirmedTimestamps.some((t) => topTs < t)) {
      violations.push({
        rule_id: 'SEM-12',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'geometry_validation.confirmed_at must be valid and >= every unit and element confirmed_at',
      });
    }
  }

  // SEM-07: Bidirectional confirmation consistency (D-5) & Pilot/Production Confirmation Gate
  if (gv.human_confirmed && gv.status !== 'confirmed') {
    violations.push({
      rule_id: 'SEM-07',
      error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
      message: `geometry_validation.human_confirmed=true requires status='confirmed' (got '${gv.status}')`,
    });
  }
  if (gv.status === 'confirmed' && !gv.human_confirmed) {
    violations.push({
      rule_id: 'SEM-07',
      error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
      message: "geometry_validation.status='confirmed' requires human_confirmed=true",
    });
  }

  const requireConfirmedGate = workerEnv !== 'dev' || topConfirmed;
  if (requireConfirmedGate) {
    if (!gv.human_confirmed || gv.status !== 'confirmed') {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: `DSS must be human_confirmed=true and status='confirmed' for worker_env=${workerEnv}`,
      });
    }
    if (!isNonEmptyString(gv.confirmed_by_user_id) || parseFiniteTimestamp(gv.confirmed_at) === null) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'geometry_validation missing valid confirmed_by_user_id or confirmed_at',
      });
    }

    const unitsOk =
      dss.units.unit_confirmed_by_human === true &&
      (dss.units.confirmed_unit_label === 'mm' || dss.units.confirmed_unit_label === 'cm' || dss.units.confirmed_unit_label === 'm') &&
      typeof dss.units.scale_factor_to_meters === 'number' &&
      Number.isFinite(dss.units.scale_factor_to_meters) &&
      dss.units.scale_factor_to_meters > 0 &&
      isNonEmptyString(dss.units.confirmed_by_user_id) &&
      parseFiniteTimestamp(dss.units.confirmed_at) !== null &&
      isNonEmptyString(dss.units.confirmation_event_id);
    if (!unitsOk) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'Units not human-confirmed',
      });
    }

    const tx = dss.coordinate_system.transformation;
    if (tx.source_units === null || tx.scale_factor === null) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'coordinate_system.transformation must have non-null source_units and scale_factor when confirmed',
      });
    }

    for (const el of allTypedElements) {
      const fields = collectElementConfirmedFields(el.type, el.item);
      if (el.provenance.confirmation_status !== 'confirmed' || !fields.every((f) => f.ok)) {
        violations.push({
          rule_id: 'SEM-07',
          error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
          message: `${el.type} ${el.id} has unconfirmed provenance or per-value fields`,
        });
      }
    }

    for (const door of dss.doors) {
      if (door.host_wall_id === null) {
        violations.push({
          rule_id: 'SEM-07',
          error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
          message: `Door ${door.door_id} has null host_wall_id`,
        });
      }
    }
    for (const win of dss.windows) {
      if (win.host_wall_id === null) {
        violations.push({
          rule_id: 'SEM-07',
          error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
          message: `Window ${win.window_id} has null host_wall_id`,
        });
      }
    }
    if (gv.issues.some((i) => !i.resolved && (i.severity === 'error' || i.severity === 'ambiguity'))) {
      violations.push({
        rule_id: 'SEM-07',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'Unresolved error or ambiguity issues present',
      });
    }
  }

  return violations;
}
