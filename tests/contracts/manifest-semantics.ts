import path from 'node:path';
import type { ValidateFunction } from 'ajv/dist/2020';
import { clusterWallEndpoints, type WallEndpointInput } from './corner-clustering';
import {
  isClosedRingValid,
  isConfirmedBoundaryValid,
  isConfirmedSwingValid,
  isConfirmedValueValid,
  isPolygonStrictlyInside,
  pointInPolygon2D,
  pointOnPolygonBoundary,
  polygonAreaShoelace,
  polygonPerimeter,
  polygonsOverlapOrTouch,
  validateDssOpeningPlacement,
  validateDssSemantics,
} from './dss-semantics';
import {
  MVP_PLANNER_SUPPORTED_ROOM_TYPES,
  assertValidWorkerEnv,
  canonicalizeJcs,
  createContractValidators,
  deriveManifestId,
  formatAjvErrors,
  getRepoRoot,
  type AssetMetadataItem,
  type DesignAlternativeDocument,
  type DssDocument,
  type DssWall,
  type ElementProvenance,
  type ExpectedJobContext,
  type ManifestValidationContext,
  type MaterialRegistryItem,
  type Point2D,
  type Point3D,
  type SceneManifestDocument,
  type SchemaKey,
  type SemanticViolation,
  type WorkerEnv,
} from './validator';

const EPSILON = 1e-6;
const GEOM_EPS = 1e-9;
const MIN_ROOM_AREA_SQM = 0.25;
const MIN_HOLE_AREA_SQM = 1e-6;
const MIN_POLYLINE_WALL_AREA_SQM = 0.0025;
const MIN_WALL_LENGTH_M = 0.05;

const UNIT_SCALE_BY_LABEL: Record<'mm' | 'cm' | 'm', number> = {
  mm: 0.001,
  cm: 0.01,
  m: 1.0,
};

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SHA256_RE = /^[0-9a-fA-F]{64}$/;
const MODEL_STORAGE_KEY_RE = /^assets\/[a-zA-Z0-9_\-]+(?:\/[a-zA-Z0-9_\-]+)*\.(blend|glb)$/;
const TEXTURE_STORAGE_KEY_RE = /^textures\/[a-zA-Z0-9_\-]+(?:\/[a-zA-Z0-9_\-]+)*\.(png|jpg|jpeg|webp)$/;
const EXPECTED_JOB_CONTEXT_KEYS = [
  'organization_id',
  'project_id',
  'version_id',
  'alternative_id',
  'dss_id',
  'dss_schema_version',
] as const;

let cachedValidators: Record<SchemaKey, ValidateFunction> | null = null;
function getCachedValidators(): Record<SchemaKey, ValidateFunction> {
  if (!cachedValidators) {
    cachedValidators = createContractValidators(path.join(getRepoRoot(), 'contracts', 'schemas')).validators;
  }
  return cachedValidators;
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

function isNonEmptyString(val: unknown): val is string {
  return typeof val === 'string' && val.length > 0;
}

function isUuid(val: unknown): val is string {
  return typeof val === 'string' && UUID_RE.test(val);
}

function isFinitePoint2D(pt: unknown): pt is Point2D {
  return Array.isArray(pt) && pt.length === 2 && Number.isFinite(pt[0]) && Number.isFinite(pt[1]);
}

function isFinitePoint3D(pt: unknown): pt is Point3D {
  return (
    Array.isArray(pt) &&
    pt.length === 3 &&
    Number.isFinite(pt[0]) &&
    Number.isFinite(pt[1]) &&
    Number.isFinite(pt[2])
  );
}

function dist2D(a: Point2D, b: Point2D): number {
  return Math.hypot(a[0] - b[0], a[1] - b[1]);
}

function deepClone<T>(val: T): T {
  return JSON.parse(JSON.stringify(val)) as T;
}

function hasPathTraversalOrExternalScheme(key: string): boolean {
  return key.includes('..') || key.includes('://') || key.includes('\\') || key.startsWith('/');
}

function isValidModelStorageKey(key: unknown): key is string {
  return typeof key === 'string' && !hasPathTraversalOrExternalScheme(key) && MODEL_STORAGE_KEY_RE.test(key);
}

function isValidTextureStorageKey(key: unknown): key is string {
  return typeof key === 'string' && !hasPathTraversalOrExternalScheme(key) && TEXTURE_STORAGE_KEY_RE.test(key);
}

function safeCanonicalJcs(val: unknown): string | null {
  try {
    return canonicalizeJcs(val);
  } catch {
    return null;
  }
}

export interface ExpectedJobContextValidationOptions {
  requirePresent?: boolean;
  label?: string;
}

export function validateExpectedJobContext(
  expected: unknown,
  options?: ExpectedJobContextValidationOptions,
): SemanticViolation[] {
  const label = options?.label ?? 'expectedJobContext';
  const requirePresent = options?.requirePresent ?? false;

  if (expected === undefined || expected === null) {
    if (!requirePresent) return [];
    return [
      {
        rule_id: 'SEM-14',
        error_code: 'FORBIDDEN_TENANT_ACCESS',
        message: `${label} is required`,
      },
    ];
  }

  if (!isPlainObject(expected)) {
    return [
      {
        rule_id: 'SEM-14',
        error_code: 'FORBIDDEN_TENANT_ACCESS',
        message: `${label} must be a JSON object`,
      },
    ];
  }

  const violations: SemanticViolation[] = [];
  const allowedKeys = new Set<string>(EXPECTED_JOB_CONTEXT_KEYS);
  for (const k of Object.keys(expected)) {
    if (!allowedKeys.has(k)) {
      violations.push({
        rule_id: 'SEM-14',
        error_code: 'FORBIDDEN_TENANT_ACCESS',
        message: `${label} contains unexpected property '${k}'`,
      });
    }
  }

  const uuidFields = ['organization_id', 'project_id', 'version_id', 'alternative_id', 'dss_id'] as const;
  for (const field of uuidFields) {
    const val = expected[field];
    if (!isUuid(val)) {
      violations.push({
        rule_id: 'SEM-14',
        error_code: 'FORBIDDEN_TENANT_ACCESS',
        message: `${label}.${field} must be a valid UUID (got ${String(val)})`,
      });
    }
  }

  if (expected.dss_schema_version !== '1.0.0') {
    violations.push({
      rule_id: 'SEM-14',
      error_code: 'FORBIDDEN_TENANT_ACCESS',
      message: `${label}.dss_schema_version must equal '1.0.0' (got ${String(expected.dss_schema_version)})`,
    });
  }

  return violations;
}

function validateUniqueIdsAndIndex<T>(
  items: readonly T[],
  getId: (item: T) => string,
  entityLabel: string,
  violations: SemanticViolation[],
  ruleId: SemanticViolation['rule_id'] = 'SEM-06',
): Map<string, T> {
  const byId = new Map<string, T>();
  for (const item of items) {
    const id = getId(item);
    if (!isNonEmptyString(id)) {
      violations.push({
        rule_id: ruleId,
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Manifest ${entityLabel} has empty or missing identifier`,
      });
      continue;
    }
    if (byId.has(id)) {
      violations.push({
        rule_id: ruleId,
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Duplicate manifest ${entityLabel} ID: ${id}`,
      });
    } else {
      byId.set(id, item);
    }
  }
  return byId;
}

function validateExpectedJobContextBindings(
  manifest: SceneManifestDocument,
  ctx: ManifestValidationContext,
): SemanticViolation[] {
  const violations: SemanticViolation[] = [];

  // Validate manifest.job_context shape in all environments
  violations.push(
    ...validateExpectedJobContext(manifest.job_context, {
      requirePresent: true,
      label: 'manifest.job_context',
    }),
  );

  // Outside dev, ExpectedJobContext is mandatory; inside dev, validate when provided.
  const expViolations = validateExpectedJobContext(ctx.expectedJobContext, {
    requirePresent: ctx.workerEnv !== 'dev',
    label: `expectedJobContext (worker_env=${ctx.workerEnv})`,
  });
  violations.push(...expViolations);

  if (ctx.expectedJobContext && expViolations.length === 0) {
    const exp = ctx.expectedJobContext;
    const job = manifest.job_context;
    const contextPairs: Array<[keyof ExpectedJobContext, unknown, unknown]> = [
      ['organization_id', exp.organization_id, job.organization_id],
      ['project_id', exp.project_id, job.project_id],
      ['version_id', exp.version_id, job.version_id],
      ['alternative_id', exp.alternative_id, job.alternative_id],
      ['dss_id', exp.dss_id, job.dss_id],
      ['dss_schema_version', exp.dss_schema_version, job.dss_schema_version],
    ];
    for (const [field, expectedVal, actualVal] of contextPairs) {
      if (expectedVal !== actualVal) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `manifest.job_context.${field} (${String(actualVal)}) mismatches expectedJobContext.${field} (${String(expectedVal)})`,
        });
      }
    }

    if (ctx.authoritativeDss) {
      if (ctx.authoritativeDss.project_id !== exp.project_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeDss.project_id (${ctx.authoritativeDss.project_id}) mismatches expectedJobContext.project_id (${exp.project_id})`,
        });
      }
      if (ctx.authoritativeDss.dss_id !== exp.dss_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeDss.dss_id (${ctx.authoritativeDss.dss_id}) mismatches expectedJobContext.dss_id (${exp.dss_id})`,
        });
      }
      if (ctx.authoritativeDss.schema_version !== exp.dss_schema_version) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeDss.schema_version (${ctx.authoritativeDss.schema_version}) mismatches expectedJobContext.dss_schema_version (${exp.dss_schema_version})`,
        });
      }
    }

    if (ctx.authoritativeAlternative) {
      const alt = ctx.authoritativeAlternative;
      if (alt.organization_id !== exp.organization_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeAlternative.organization_id (${alt.organization_id}) mismatches expectedJobContext.organization_id (${exp.organization_id})`,
        });
      }
      if (alt.project_id !== exp.project_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeAlternative.project_id (${alt.project_id}) mismatches expectedJobContext.project_id (${exp.project_id})`,
        });
      }
      if (alt.alternative_id !== exp.alternative_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeAlternative.alternative_id (${alt.alternative_id}) mismatches expectedJobContext.alternative_id (${exp.alternative_id})`,
        });
      }
      if (alt.dss_id !== exp.dss_id) {
        violations.push({
          rule_id: 'SEM-14',
          error_code: 'FORBIDDEN_TENANT_ACCESS',
          message: `authoritativeAlternative.dss_id (${alt.dss_id}) mismatches expectedJobContext.dss_id (${exp.dss_id})`,
        });
      }
    }
  }

  return violations;
}

function collectManifestElementConfirmedFieldsValid(
  elType: 'floor' | 'room' | 'wall' | 'opening' | 'column',
  el: unknown,
): boolean {
  if (elType === 'floor') {
    const f = el as SceneManifestDocument['architecture']['floors'][number];
    return isConfirmedValueValid(f.default_ceiling_height_m) && isConfirmedValueValid(f.slab_thickness_m);
  }
  if (elType === 'room') {
    const r = el as SceneManifestDocument['architecture']['rooms'][number];
    return isConfirmedBoundaryValid(r.boundary) && isConfirmedValueValid(r.ceiling_height_m);
  }
  if (elType === 'wall') {
    const w = el as SceneManifestDocument['architecture']['walls'][number];
    return isConfirmedValueValid(w.thickness_m) && isConfirmedValueValid(w.height_m);
  }
  if (elType === 'opening') {
    const op = el as SceneManifestDocument['architecture']['openings'][number];
    if (!isConfirmedValueValid(op.width_m)) return false;
    if (op.opening_type === 'door') {
      return Boolean(op.height_m && isConfirmedValueValid(op.height_m) && op.swing && isConfirmedSwingValid(op.swing));
    }
    return Boolean(
      op.sill_height_m &&
        isConfirmedValueValid(op.sill_height_m) &&
        op.head_height_m &&
        isConfirmedValueValid(op.head_height_m),
    );
  }
  const c = el as SceneManifestDocument['architecture']['columns'][number];
  if (!isConfirmedValueValid(c.height_m)) return false;
  if (c.shape === 'rectangular') {
    return Boolean(
      c.dimensions.width_m &&
        isConfirmedValueValid(c.dimensions.width_m) &&
        c.dimensions.depth_m &&
        isConfirmedValueValid(c.dimensions.depth_m),
    );
  }
  return Boolean(c.dimensions.diameter_m && isConfirmedValueValid(c.dimensions.diameter_m));
}

function extractManifestWallEndpoints(walls: SceneManifestDocument['architecture']['walls']): WallEndpointInput[] {
  const endpoints: WallEndpointInput[] = [];
  for (const wall of walls) {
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

function validateDssToManifestParity(
  manifest: SceneManifestDocument,
  dss: DssDocument,
  violations: SemanticViolation[],
): void {
  const mismatch = (detail: string) => {
    violations.push({
      rule_id: 'SEM-08',
      error_code: 'MANIFEST_DSS_MISMATCH',
      message: detail,
    });
  };

  if (dss.project_id !== manifest.job_context.project_id) {
    violations.push({
      rule_id: 'SEM-14',
      error_code: 'FORBIDDEN_TENANT_ACCESS',
      message: `authoritativeDss.project_id (${dss.project_id}) mismatches manifest.job_context.project_id (${manifest.job_context.project_id})`,
    });
  }
  if (dss.dss_id !== manifest.job_context.dss_id || dss.schema_version !== manifest.job_context.dss_schema_version) {
    mismatch('authoritativeDss.dss_id or schema_version mismatches manifest.job_context');
  }

  const pt = manifest.provenance_trace;
  if (pt.source_file_id !== dss.source_metadata.source_file_id) {
    mismatch(`provenance_trace.source_file_id (${pt.source_file_id}) mismatches dss.source_metadata.source_file_id (${dss.source_metadata.source_file_id})`);
  }
  if (pt.source_parser_engine !== dss.source_metadata.parser_engine) {
    mismatch(`provenance_trace.source_parser_engine (${pt.source_parser_engine}) mismatches dss.source_metadata.parser_engine (${dss.source_metadata.parser_engine})`);
  }
  if (
    dss.units.confirmed_unit_label === null ||
    dss.units.scale_factor_to_meters === null ||
    pt.units_snapshot.confirmed_unit_label !== dss.units.confirmed_unit_label ||
    Math.abs(pt.units_snapshot.scale_factor_to_meters - dss.units.scale_factor_to_meters) > GEOM_EPS
  ) {
    mismatch('provenance_trace.units_snapshot does not match authoritative DSS units');
  }
  const dssTxCanon = safeCanonicalJcs(dss.coordinate_system.transformation);
  const manTxCanon = safeCanonicalJcs(pt.coordinate_transformation);
  if (dssTxCanon === null || manTxCanon === null || dssTxCanon !== manTxCanon) {
    mismatch('provenance_trace.coordinate_transformation mismatches authoritative DSS transformation');
  }

  const manifestDoors = manifest.architecture.openings.filter((o) => o.opening_type === 'door');
  const manifestWindows = manifest.architecture.openings.filter((o) => o.opening_type === 'window');

  if (
    pt.source_element_counts.floors !== dss.floors.length ||
    pt.source_element_counts.rooms !== dss.rooms.length ||
    pt.source_element_counts.walls !== dss.walls.length ||
    pt.source_element_counts.doors !== dss.doors.length ||
    pt.source_element_counts.windows !== dss.windows.length ||
    pt.source_element_counts.columns !== dss.columns.length
  ) {
    mismatch('provenance_trace.source_element_counts does not match authoritative DSS element counts');
  }

  if (
    dss.floors.length !== manifest.architecture.floors.length ||
    dss.rooms.length !== manifest.architecture.rooms.length ||
    dss.walls.length !== manifest.architecture.walls.length ||
    dss.doors.length !== manifestDoors.length ||
    dss.windows.length !== manifestWindows.length ||
    dss.columns.length !== manifest.architecture.columns.length
  ) {
    mismatch('Manifest element counts do not match authoritative DSS 1:1');
    return;
  }

  // Floors 1:1 parity
  const manFloorById = new Map(manifest.architecture.floors.map((f) => [f.floor_id, f]));
  for (const df of dss.floors) {
    const mf = manFloorById.get(df.floor_id);
    if (!mf) {
      mismatch(`DSS floor ${df.floor_id} missing in Manifest`);
      continue;
    }
    if (mf.source_dss_element_id !== df.floor_id || mf.source_dss_element_type !== 'floor') {
      mismatch(`Manifest floor ${mf.floor_id} has invalid source_dss_element mapping`);
    }
    if (mf.original_confirmation_status !== df.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Floor ${df.floor_id} original_confirmation_status ${mf.original_confirmation_status} !== ${df.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      floor_id: df.floor_id,
      level_index: df.level_index,
      elevation_m: df.elevation_m,
      default_ceiling_height_m: df.default_ceiling_height_m,
      slab_thickness_m: df.slab_thickness_m,
      provenance: df.provenance,
    };
    const manProj = {
      floor_id: mf.floor_id,
      level_index: mf.level_index,
      elevation_m: mf.elevation_m,
      default_ceiling_height_m: mf.default_ceiling_height_m,
      slab_thickness_m: mf.slab_thickness_m,
      provenance: mf.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Floor ${df.floor_id} geometry/metadata in Manifest drifted from authoritative DSS`);
    }
  }

  // Rooms 1:1 parity
  const manRoomById = new Map(manifest.architecture.rooms.map((r) => [r.room_id, r]));
  for (const dr of dss.rooms) {
    const mr = manRoomById.get(dr.room_id);
    if (!mr) {
      mismatch(`DSS room ${dr.room_id} missing in Manifest`);
      continue;
    }
    if (mr.source_dss_element_id !== dr.room_id || mr.source_dss_element_type !== 'room') {
      mismatch(`Manifest room ${mr.room_id} has invalid source_dss_element mapping`);
    }
    if (mr.original_confirmation_status !== dr.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Room ${dr.room_id} original_confirmation_status ${mr.original_confirmation_status} !== ${dr.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      room_id: dr.room_id,
      floor_id: dr.floor_id,
      name: dr.name,
      room_type: dr.room_type,
      boundary: dr.boundary,
      ceiling_height_m: dr.ceiling_height_m,
      wall_ids: dr.wall_ids,
      door_ids: dr.door_ids,
      window_ids: dr.window_ids,
      provenance: dr.provenance,
    };
    const manProj = {
      room_id: mr.room_id,
      floor_id: mr.floor_id,
      name: mr.name,
      room_type: mr.room_type,
      boundary: mr.boundary,
      ceiling_height_m: mr.ceiling_height_m,
      wall_ids: mr.wall_ids,
      door_ids: mr.door_ids,
      window_ids: mr.window_ids,
      provenance: mr.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Room ${dr.room_id} geometry/metadata in Manifest drifted from authoritative DSS`);
    }
  }

  // Walls 1:1 parity
  const manWallById = new Map(manifest.architecture.walls.map((w) => [w.wall_id, w]));
  for (const dw of dss.walls) {
    const mw = manWallById.get(dw.wall_id);
    if (!mw) {
      mismatch(`DSS wall ${dw.wall_id} missing in Manifest`);
      continue;
    }
    if (mw.source_dss_element_id !== dw.wall_id || mw.source_dss_element_type !== 'wall') {
      mismatch(`Manifest wall ${mw.wall_id} has invalid source_dss_element mapping`);
    }
    if (mw.original_confirmation_status !== dw.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Wall ${dw.wall_id} original_confirmation_status ${mw.original_confirmation_status} !== ${dw.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      wall_id: dw.wall_id,
      floor_id: dw.floor_id,
      geometry_type: dw.geometry_type,
      start_xy: dw.start_xy,
      end_xy: dw.end_xy,
      polygon_xy: dw.polygon_xy,
      thickness_m: dw.thickness_m,
      height_m: dw.height_m,
      base_elevation_m: dw.base_elevation_m,
      is_exterior: dw.is_exterior,
      layer_name: dw.layer_name,
      provenance: dw.provenance,
    };
    const manProj = {
      wall_id: mw.wall_id,
      floor_id: mw.floor_id,
      geometry_type: mw.geometry_type,
      start_xy: mw.start_xy,
      end_xy: mw.end_xy,
      polygon_xy: mw.polygon_xy,
      thickness_m: mw.thickness_m,
      height_m: mw.height_m,
      base_elevation_m: mw.base_elevation_m,
      is_exterior: mw.is_exterior,
      layer_name: mw.layer_name,
      provenance: mw.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Wall ${dw.wall_id} geometry/elevation/metadata in Manifest drifted from authoritative DSS`);
    }
  }

  // Doors 1:1 parity
  const manDoorById = new Map(manifestDoors.map((d) => [d.opening_id, d]));
  for (const dd of dss.doors) {
    const md = manDoorById.get(dd.door_id);
    if (!md) {
      mismatch(`DSS door ${dd.door_id} missing in Manifest`);
      continue;
    }
    if (md.source_dss_element_id !== dd.door_id || md.source_dss_element_type !== 'door') {
      mismatch(`Manifest door ${md.opening_id} has invalid source_dss_element mapping`);
    }
    if (md.original_confirmation_status !== dd.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Door ${dd.door_id} original_confirmation_status ${md.original_confirmation_status} !== ${dd.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      id: dd.door_id,
      floor_id: dd.floor_id,
      host_wall_id: dd.host_wall_id,
      center_xy: dd.center_xy,
      offset_along_wall_m: dd.offset_along_wall_m,
      width_m: dd.width_m,
      height_m: dd.height_m,
      swing: dd.swing,
      block_name: dd.block_name,
      provenance: dd.provenance,
    };
    const manProj = {
      id: md.opening_id,
      floor_id: md.floor_id,
      host_wall_id: md.host_wall_id,
      center_xy: md.center_xy,
      offset_along_wall_m: md.offset_along_wall_m,
      width_m: md.width_m,
      height_m: md.height_m,
      swing: md.swing,
      block_name: md.block_name,
      provenance: md.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Door ${dd.door_id} geometry/metadata in Manifest drifted from authoritative DSS`);
    }
  }

  // Windows 1:1 parity
  const manWindowById = new Map(manifestWindows.map((w) => [w.opening_id, w]));
  for (const dwin of dss.windows) {
    const mwin = manWindowById.get(dwin.window_id);
    if (!mwin) {
      mismatch(`DSS window ${dwin.window_id} missing in Manifest`);
      continue;
    }
    if (mwin.source_dss_element_id !== dwin.window_id || mwin.source_dss_element_type !== 'window') {
      mismatch(`Manifest window ${mwin.opening_id} has invalid source_dss_element mapping`);
    }
    if (mwin.original_confirmation_status !== dwin.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Window ${dwin.window_id} original_confirmation_status ${mwin.original_confirmation_status} !== ${dwin.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      id: dwin.window_id,
      floor_id: dwin.floor_id,
      host_wall_id: dwin.host_wall_id,
      center_xy: dwin.center_xy,
      offset_along_wall_m: dwin.offset_along_wall_m,
      width_m: dwin.width_m,
      sill_height_m: dwin.sill_height_m,
      head_height_m: dwin.head_height_m,
      window_type: dwin.window_type,
      block_name: dwin.block_name,
      provenance: dwin.provenance,
    };
    const manProj = {
      id: mwin.opening_id,
      floor_id: mwin.floor_id,
      host_wall_id: mwin.host_wall_id,
      center_xy: mwin.center_xy,
      offset_along_wall_m: mwin.offset_along_wall_m,
      width_m: mwin.width_m,
      sill_height_m: mwin.sill_height_m,
      head_height_m: mwin.head_height_m,
      window_type: mwin.window_type,
      block_name: mwin.block_name,
      provenance: mwin.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Window ${dwin.window_id} geometry/metadata in Manifest drifted from authoritative DSS`);
    }
  }

  // Columns 1:1 parity
  const manColById = new Map(manifest.architecture.columns.map((c) => [c.column_id, c]));
  for (const dc of dss.columns) {
    const mc = manColById.get(dc.column_id);
    if (!mc) {
      mismatch(`DSS column ${dc.column_id} missing in Manifest`);
      continue;
    }
    if (mc.source_dss_element_id !== dc.column_id || mc.source_dss_element_type !== 'column') {
      mismatch(`Manifest column ${mc.column_id} has invalid source_dss_element mapping`);
    }
    if (mc.original_confirmation_status !== dc.provenance.confirmation_status) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'MANIFEST_DSS_MISMATCH',
        message: `Column ${dc.column_id} original_confirmation_status ${mc.original_confirmation_status} !== ${dc.provenance.confirmation_status}`,
      });
    }
    const dssProj = {
      column_id: dc.column_id,
      floor_id: dc.floor_id,
      shape: dc.shape,
      center_xy: dc.center_xy,
      rotation_deg: dc.rotation_deg,
      dimensions: dc.dimensions,
      height_m: dc.height_m,
      provenance: dc.provenance,
    };
    const manProj = {
      column_id: mc.column_id,
      floor_id: mc.floor_id,
      shape: mc.shape,
      center_xy: mc.center_xy,
      rotation_deg: mc.rotation_deg,
      dimensions: mc.dimensions,
      height_m: mc.height_m,
      provenance: mc.provenance,
    };
    const dssCanon = safeCanonicalJcs(dssProj);
    const manCanon = safeCanonicalJcs(manProj);
    if (dssCanon === null || manCanon === null || dssCanon !== manCanon) {
      mismatch(`Column ${dc.column_id} geometry/metadata in Manifest drifted from authoritative DSS`);
    }
  }
}

export interface InternalManifestValidationOptions {
  skipAssetRegistryPresenceGate?: boolean;
  skipMaterialRegistryPresenceGate?: boolean;
}

export function validateManifestSemanticsImpl(
  manifest: SceneManifestDocument,
  ctx: ManifestValidationContext,
  internalOpts?: InternalManifestValidationOptions,
): SemanticViolation[] {
  assertValidWorkerEnv(ctx.workerEnv);

  // SEM-14: ExpectedJobContext validation & tenant binding must fail closed before trusting manifest content
  const contextBindingViolations = validateExpectedJobContextBindings(manifest, ctx);
  if (contextBindingViolations.length > 0) {
    return contextBindingViolations;
  }

  const violations: SemanticViolation[] = [];

  // Unique ID indexing across all manifest collections (SEM-06, SEM-09 for cameras)
  const floorById = validateUniqueIdsAndIndex(manifest.architecture.floors, (f) => f.floor_id, 'floor', violations);
  const roomById = validateUniqueIdsAndIndex(manifest.architecture.rooms, (r) => r.room_id, 'room', violations);
  const wallById = validateUniqueIdsAndIndex(manifest.architecture.walls, (w) => w.wall_id, 'wall', violations);
  const openingById = validateUniqueIdsAndIndex(
    manifest.architecture.openings,
    (op) => op.opening_id,
    'opening',
    violations,
  );
  validateUniqueIdsAndIndex(manifest.architecture.columns, (c) => c.column_id, 'column', violations);
  validateUniqueIdsAndIndex(manifest.lighting.interior_lights, (l) => l.light_id, 'interior_light', violations);
  validateUniqueIdsAndIndex(manifest.assets_manifest, (p) => p.placement_id, 'asset placement', violations);
  validateUniqueIdsAndIndex(manifest.cameras, (c) => c.camera_id, 'camera', violations, 'SEM-09');

  const doorIds = new Set(
    manifest.architecture.openings.filter((o) => o.opening_type === 'door').map((o) => o.opening_id),
  );
  const windowIds = new Set(
    manifest.architecture.openings.filter((o) => o.opening_type === 'window').map((o) => o.opening_id),
  );
  const matKeys = new Set(Object.keys(manifest.materials_library));

  // SEM-04: Validate finite floor scalars (negative elevation_m permitted per D-8)
  for (const floor of manifest.architecture.floors) {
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
        message: `Manifest floor ${floor.floor_id} has non-finite or invalid elevation/height/slab dimensions`,
      });
    }
  }

  // SEM-01 & SEM-06: Rooms
  for (const room of manifest.architecture.rooms) {
    const outerRing = room.boundary.boundary_polygon_xy;
    const outerCheck = isClosedRingValid(outerRing, MIN_ROOM_AREA_SQM);
    if (!outerCheck.valid) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest room ${room.room_id}: ${outerCheck.reason}`,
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
          message: `Manifest room ${room.room_id} hole[${idx}]: ${holeCheck.reason}`,
        });
        continue;
      }
      if (outerCheck.valid && !isPolygonStrictlyInside(hole, outerRing)) {
        violations.push({
          rule_id: 'SEM-01',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Manifest room ${room.room_id} hole[${idx}] is not strictly inside outer boundary_polygon_xy`,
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
            message: `Manifest room ${room.room_id} holes are not pairwise disjoint`,
          });
        }
      }
    }

    if (!Number.isFinite(room.boundary.area_sqm) || room.boundary.area_sqm <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest room ${room.room_id} has non-finite or non-positive area_sqm`,
      });
    }
    if (!Number.isFinite(room.boundary.perimeter_m) || room.boundary.perimeter_m <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest room ${room.room_id} has non-finite or non-positive perimeter_m`,
      });
    }
    if (!Number.isFinite(room.ceiling_height_m.value) || room.ceiling_height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-01',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest room ${room.room_id} has non-finite or non-positive ceiling_height_m`,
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
          message: `Manifest room ${room.room_id} net area ${netArea.toFixed(4)} <= ${MIN_ROOM_AREA_SQM} sqm`,
        });
      }
      if (Number.isFinite(room.boundary.area_sqm)) {
        const areaTol = Math.max(0.05, 0.01 * netArea);
        if (Math.abs(room.boundary.area_sqm - netArea) > areaTol + GEOM_EPS) {
          violations.push({
            rule_id: 'SEM-01',
            error_code: 'INVALID_MANIFEST_SCHEMA',
            message: `Manifest room ${room.room_id} area_sqm (${room.boundary.area_sqm}) differs from computed net area (${netArea.toFixed(4)})`,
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
            message: `Manifest room ${room.room_id} perimeter_m (${room.boundary.perimeter_m}) differs from computed perimeter (${computedPerimeter.toFixed(4)})`,
          });
        }
      }
    }

    if (!floorById.has(room.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Manifest room ${room.room_id} unknown floor ${room.floor_id}`,
      });
    }
    if (!matKeys.has(room.floor_material_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'MATERIAL_NOT_FOUND',
        message: `Missing floor_material_id ${room.floor_material_id}`,
      });
    }
    if (!matKeys.has(room.ceiling_material_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'MATERIAL_NOT_FOUND',
        message: `Missing ceiling_material_id ${room.ceiling_material_id}`,
      });
    }

    const seenWalls = new Set<string>();
    for (const wid of room.wall_ids) {
      if (seenWalls.has(wid)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Manifest room ${room.room_id} has duplicate wall_id ${wid}`,
        });
      }
      seenWalls.add(wid);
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

    const seenDoors = new Set<string>();
    for (const did of room.door_ids) {
      if (seenDoors.has(did)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Manifest room ${room.room_id} has duplicate door_id ${did}`,
        });
      }
      seenDoors.add(did);
      const door = openingById.get(did);
      if (!door || !doorIds.has(did)) {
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

    const seenWins = new Set<string>();
    for (const winId of room.window_ids) {
      if (seenWins.has(winId)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Manifest room ${room.room_id} has duplicate window_id ${winId}`,
        });
      }
      seenWins.add(winId);
      const win = openingById.get(winId);
      if (!win || !windowIds.has(winId)) {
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

  // SEM-02, SEM-04, SEM-06, SEM-13 on walls & corner clustering
  let minX = Infinity;
  let minY = Infinity;
  let hasFiniteWallVertex = false;
  let allWallsHaveFiniteCoords = true;

  for (const wall of manifest.architecture.walls) {
    const hostFloor = floorById.get(wall.floor_id);
    if (!hostFloor) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Wall ${wall.wall_id} unknown floor ${wall.floor_id}`,
      });
    }
    if (!matKeys.has(wall.material_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'MATERIAL_NOT_FOUND',
        message: `Wall ${wall.wall_id} missing material_id ${wall.material_id}`,
      });
    }
    if (!Number.isFinite(wall.thickness_m.value) || wall.thickness_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has invalid thickness_m`,
      });
    }
    if (!Number.isFinite(wall.height_m.value) || wall.height_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-02',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has invalid height_m`,
      });
    }
    if (!Number.isFinite(wall.base_elevation_m)) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Wall ${wall.wall_id} has non-finite base_elevation_m`,
      });
    } else if (
      hostFloor &&
      Number.isFinite(hostFloor.elevation_m) &&
      wall.base_elevation_m < hostFloor.elevation_m - GEOM_EPS
    ) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest wall ${wall.wall_id} base_elevation_m (${wall.base_elevation_m}) is below host floor ${hostFloor.floor_id} elevation_m (${hostFloor.elevation_m})`,
      });
    }

    if (wall.geometry_type === 'centerline_pair') {
      if (wall.polygon_xy !== undefined) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id} has geometry_type='centerline_pair' with polygon_xy`,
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
        minX = Math.min(minX, wall.start_xy[0], wall.end_xy[0]);
        minY = Math.min(minY, wall.start_xy[1], wall.end_xy[1]);
      }
    } else if (wall.geometry_type === 'closed_polyline') {
      if (wall.start_xy !== undefined || wall.end_xy !== undefined) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id} has geometry_type='closed_polyline' with start_xy/end_xy`,
        });
      }
      const chk = wall.polygon_xy
        ? isClosedRingValid(wall.polygon_xy, MIN_POLYLINE_WALL_AREA_SQM)
        : { valid: false, reason: 'missing polygon_xy' };
      if (!chk.valid) {
        violations.push({
          rule_id: 'SEM-02',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Wall ${wall.wall_id}: ${chk.reason}`,
        });
      }
      for (const pt of wall.polygon_xy ?? []) {
        if (!isFinitePoint2D(pt)) {
          allWallsHaveFiniteCoords = false;
        } else {
          hasFiniteWallVertex = true;
          minX = Math.min(minX, pt[0]);
          minY = Math.min(minY, pt[1]);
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
    manifest.architecture.walls.length > 0 &&
    allWallsHaveFiniteCoords &&
    hasFiniteWallVertex &&
    (Math.abs(minX) > EPSILON || Math.abs(minY) > EPSILON)
  ) {
    violations.push({
      rule_id: 'SEM-13',
      error_code: 'INVALID_MANIFEST_SCHEMA',
      message: `Manifest wall bbox min (${minX}, ${minY}) != [0, 0]`,
    });
  }

  const cornerClustering = clusterWallEndpoints(extractManifestWallEndpoints(manifest.architecture.walls));
  for (const cv of cornerClustering.violations) {
    if (cv.error_code === 'NON_MANIFOLD_WALL_BOOLEAN') {
      violations.push({
        rule_id: cv.rule_id,
        error_code: cv.error_code,
        message: cv.message,
      });
    }
  }

  // Openings: SEM-03, SEM-03B, SEM-04, SEM-06
  for (const op of manifest.architecture.openings) {
    if (!floorById.has(op.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Opening ${op.opening_id} unknown floor ${op.floor_id}`,
      });
    }
    if (!matKeys.has(op.frame_material_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'MATERIAL_NOT_FOUND',
        message: `Opening ${op.opening_id} missing frame_material_id ${op.frame_material_id}`,
      });
    }
    if (!Number.isFinite(op.width_m.value) || op.width_m.value <= 0) {
      violations.push({
        rule_id: 'SEM-04',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Opening ${op.opening_id} has non-finite or non-positive width_m`,
      });
    }

    if (op.opening_type === 'door') {
      if (op.sill_height_m !== undefined || op.head_height_m !== undefined || op.window_type !== undefined) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Door opening ${op.opening_id} contains window-only properties`,
        });
      }
      if (!op.height_m || !Number.isFinite(op.height_m.value) || op.height_m.value <= 0) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Door opening ${op.opening_id} missing valid height_m`,
        });
      }
      if (!op.swing || !Number.isFinite(op.swing.swing_angle_deg) || op.swing.swing_angle_deg < 0 || op.swing.swing_angle_deg > 180) {
        violations.push({
          rule_id: 'SEM-03',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Door opening ${op.opening_id} has invalid swing configuration`,
        });
      }
    } else {
      if (op.height_m !== undefined || op.swing !== undefined) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Window opening ${op.opening_id} contains door-only properties`,
        });
      }
      if (
        !op.sill_height_m ||
        !op.head_height_m ||
        !Number.isFinite(op.sill_height_m.value) ||
        !Number.isFinite(op.head_height_m.value)
      ) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Window opening ${op.opening_id} missing valid sill_height_m/head_height_m`,
        });
      } else if (op.head_height_m.value <= op.sill_height_m.value) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Window ${op.opening_id} head <= sill`,
        });
      }
    }

    const host = wallById.get(op.host_wall_id);
    if (!host) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Opening ${op.opening_id} unknown host wall ${op.host_wall_id}`,
      });
    } else {
      if (op.floor_id !== host.floor_id) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'REFERENTIAL_INTEGRITY_ERROR',
          message: `Opening ${op.opening_id} floor ${op.floor_id} mismatches host wall ${host.wall_id} floor ${host.floor_id}`,
        });
      }
      const hostAsDssWall: DssWall = host;
      violations.push(
        ...validateDssOpeningPlacement(
          `Opening ${op.opening_id}`,
          op.center_xy,
          op.offset_along_wall_m,
          op.width_m.value,
          hostAsDssWall,
        ),
      );
      if (
        op.opening_type === 'door' &&
        op.height_m &&
        Number.isFinite(op.height_m.value) &&
        Number.isFinite(host.height_m.value) &&
        op.height_m.value > host.height_m.value + GEOM_EPS
      ) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Door ${op.opening_id} height exceeds host wall`,
        });
      }
      if (
        op.opening_type === 'window' &&
        op.head_height_m &&
        Number.isFinite(op.head_height_m.value) &&
        Number.isFinite(host.height_m.value) &&
        op.head_height_m.value > host.height_m.value + GEOM_EPS
      ) {
        violations.push({
          rule_id: 'SEM-04',
          error_code: 'INVALID_MANIFEST_SCHEMA',
          message: `Window ${op.opening_id} head exceeds host wall`,
        });
      }
    }
  }

  // Columns: SEM-05 & SEM-06
  for (const col of manifest.architecture.columns) {
    if (!floorById.has(col.floor_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Column ${col.column_id} unknown floor ${col.floor_id}`,
      });
    }
    if (!matKeys.has(col.material_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'MATERIAL_NOT_FOUND',
        message: `Column ${col.column_id} missing material ${col.material_id}`,
      });
    }
    if (
      !isFinitePoint2D(col.center_xy) ||
      !Number.isFinite(col.rotation_deg) ||
      !Number.isFinite(col.height_m.value) ||
      col.height_m.value <= 0
    ) {
      violations.push({
        rule_id: 'SEM-05',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Column ${col.column_id} has non-finite position/rotation or invalid height_m`,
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
          message: `Column ${col.column_id} invalid rectangular dims`,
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
        message: `Column ${col.column_id} invalid circular dims`,
      });
    }
  }

  // Materials library validation (SEM-06 & SEM-10 storage keys)
  for (const [matKey, matEntry] of Object.entries(manifest.materials_library)) {
    if (
      !Number.isFinite(matEntry.roughness) ||
      matEntry.roughness < 0 ||
      matEntry.roughness > 1 ||
      !Number.isFinite(matEntry.metallic) ||
      matEntry.metallic < 0 ||
      matEntry.metallic > 1 ||
      !Number.isFinite(matEntry.uv_scale) ||
      matEntry.uv_scale <= 0
    ) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Material ${matKey} has non-finite or out-of-range PBR parameters`,
      });
    }
    if (matEntry.albedo_texture_key !== null && !isValidTextureStorageKey(matEntry.albedo_texture_key)) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'INVALID_STORAGE_KEY',
        message: `Material ${matKey} has invalid albedo_texture_key '${String(matEntry.albedo_texture_key)}'`,
      });
    }
    if (matEntry.normal_texture_key !== null && !isValidTextureStorageKey(matEntry.normal_texture_key)) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'INVALID_STORAGE_KEY',
        message: `Material ${matKey} has invalid normal_texture_key '${String(matEntry.normal_texture_key)}'`,
      });
    }
  }

  // Lighting & Assets placements: SEM-06 & SEM-10
  for (const light of manifest.lighting.interior_lights) {
    if (!roomById.has(light.room_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Light ${light.light_id} unknown room ${light.room_id}`,
      });
    }
    if (
      !isFinitePoint3D(light.position_xyz) ||
      (light.target_xyz !== undefined && !isFinitePoint3D(light.target_xyz)) ||
      !Number.isFinite(light.power_watts) ||
      light.power_watts < 0 ||
      !Number.isFinite(light.color_temp_k) ||
      (light.size_m !== undefined && (!Number.isFinite(light.size_m) || light.size_m <= 0))
    ) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Light ${light.light_id} has non-finite or invalid geometry/photometrics`,
      });
    }
  }

  for (const item of manifest.assets_manifest) {
    if (!roomById.has(item.room_id)) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'REFERENTIAL_INTEGRITY_ERROR',
        message: `Asset placement ${item.placement_id} unknown room ${item.room_id}`,
      });
    }
    if (
      !isFinitePoint3D(item.transform.position_xyz) ||
      !isFinitePoint3D(item.transform.rotation_euler_deg) ||
      !Array.isArray(item.transform.scale_xyz) ||
      item.transform.scale_xyz.length !== 3 ||
      item.transform.scale_xyz.some((s) => s !== 1)
    ) {
      violations.push({
        rule_id: 'SEM-06',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Asset placement ${item.placement_id} has invalid transform`,
      });
    }
    if (!isValidModelStorageKey(item.asset_storage_key)) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'INVALID_STORAGE_KEY',
        message: `Asset placement ${item.placement_id} has invalid asset_storage_key '${String(item.asset_storage_key)}'`,
      });
    }
    for (const matId of Object.values(item.material_slot_overrides)) {
      if (!matKeys.has(matId)) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'MATERIAL_NOT_FOUND',
          message: `Placement ${item.placement_id} missing override material ${matId}`,
        });
      }
    }
  }

  // Registry trust gates (SEM-10 / SEM-06) with deterministic precedence:
  // 1) Missing registry outside dev -> ASSET_REGISTRY_UNREACHABLE
  // 2) Missing asset -> ASSET_NOT_FOUND
  // 3) Inactive asset (pilot/prod) -> ASSET_INACTIVE
  // 4) Unapproved/revoked/incomplete-gates asset (pilot/prod) -> ASSET_NOT_COMMERCIAL_APPROVED
  const requireAssetRegistry = ctx.workerEnv !== 'dev' && !internalOpts?.skipAssetRegistryPresenceGate;
  if (requireAssetRegistry && !ctx.assetRegistry) {
    violations.push({
      rule_id: 'SEM-10',
      error_code: 'ASSET_REGISTRY_UNREACHABLE',
      message: `Authoritative assetRegistry is unavailable for worker_env=${ctx.workerEnv}`,
    });
  }
  const requireMaterialRegistry = ctx.workerEnv !== 'dev' && !internalOpts?.skipMaterialRegistryPresenceGate;
  if (requireMaterialRegistry && !ctx.materialRegistry) {
    violations.push({
      rule_id: 'SEM-10',
      error_code: 'ASSET_REGISTRY_UNREACHABLE',
      message: `Authoritative materialRegistry is unavailable for worker_env=${ctx.workerEnv}`,
    });
  }

  if (ctx.assetRegistry) {
    for (const item of manifest.assets_manifest) {
      const regAsset = ctx.assetRegistry[item.asset_id];
      if (!regAsset) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'ASSET_NOT_FOUND',
          message: `Asset ${item.asset_id} not in authoritative registry`,
        });
        continue;
      }
      if (ctx.workerEnv !== 'dev' && regAsset.is_active !== true) {
        violations.push({
          rule_id: 'SEM-10',
          error_code: 'ASSET_INACTIVE',
          message: `Asset ${item.sku} (${item.asset_id}) is inactive (is_active=false)`,
        });
        continue;
      }
      if (
        ctx.workerEnv !== 'dev' &&
        (regAsset.commercial_approved !== true ||
          regAsset.validation_status !== 'approved' ||
          regAsset.revocation !== null)
      ) {
        violations.push({
          rule_id: 'SEM-10',
          error_code: 'ASSET_NOT_COMMERCIAL_APPROVED',
          message: `Asset ${item.sku} is not commercial_approved`,
        });
      }
      if (regAsset.sku !== item.sku) {
        violations.push({
          rule_id: 'SEM-10',
          error_code: 'LAYOUT_INTEGRITY_MISMATCH',
          message: `Placement ${item.placement_id} sku (${item.sku}) mismatches registry sku (${regAsset.sku})`,
        });
      }
      const regFile = regAsset.files[item.asset_format];
      if (!regFile || regFile.storage_key !== item.asset_storage_key) {
        violations.push({
          rule_id: 'SEM-10',
          error_code: 'INVALID_STORAGE_KEY',
          message: `Placement ${item.placement_id} asset_storage_key (${item.asset_storage_key}) mismatches authoritative registry`,
        });
      }
    }
  }

  if (ctx.materialRegistry) {
    for (const [matKey, matEntry] of Object.entries(manifest.materials_library)) {
      const regMat = ctx.materialRegistry[matEntry.registry_material_id];
      if (!regMat) {
        violations.push({
          rule_id: 'SEM-06',
          error_code: 'MATERIAL_NOT_FOUND',
          message: `Material ${matKey} (${matEntry.registry_material_id}) missing in Material Registry`,
        });
        continue;
      }
      if (
        ctx.workerEnv !== 'dev' &&
        (regMat.commercial_approved !== true || regMat.validation_status !== 'approved')
      ) {
        violations.push({
          rule_id: 'SEM-10',
          error_code: 'ASSET_NOT_COMMERCIAL_APPROVED',
          message: `Material ${matKey} is not commercial_approved`,
        });
      }
    }
  }

  // SEM-09: Cameras (exclusive room ownership per D-7, hole exclusion, and floor-relative Z bounds)
  const minCams = ctx.workerEnv === 'dev' ? 1 : 3;
  if (manifest.cameras.length < minCams || manifest.cameras.length > 5) {
    violations.push({
      rule_id: 'SEM-09',
      error_code: 'CAMERA_LIMIT_EXCEEDED',
      message: `Camera count ${manifest.cameras.length} outside [${minCams}, 5] for worker_env=${ctx.workerEnv}`,
    });
  }
  for (const cam of manifest.cameras) {
    if (
      !isFinitePoint3D(cam.position_xyz) ||
      !isFinitePoint3D(cam.target_xyz) ||
      !Number.isFinite(cam.focal_length_mm) ||
      cam.focal_length_mm < 16 ||
      cam.focal_length_mm > 85
    ) {
      violations.push({
        rule_id: 'SEM-09',
        error_code: 'CAMERA_OUTSIDE_ROOM',
        message: `Camera ${cam.camera_id} has non-finite coordinates or out-of-range focal_length_mm`,
      });
      continue;
    }

    const room = roomById.get(cam.room_id);
    if (!room) {
      violations.push({
        rule_id: 'SEM-09',
        error_code: 'CAMERA_OUTSIDE_ROOM',
        message: `Camera ${cam.camera_id} unknown room ${cam.room_id}`,
      });
      continue;
    }

    const hostFloor = floorById.get(room.floor_id);
    if (
      !hostFloor ||
      !Number.isFinite(hostFloor.elevation_m) ||
      !Number.isFinite(room.ceiling_height_m.value) ||
      room.ceiling_height_m.value < 2.0 ||
      room.ceiling_height_m.value > 10.0
    ) {
      violations.push({
        rule_id: 'SEM-09',
        error_code: 'CAMERA_OUTSIDE_ROOM',
        message: `Camera ${cam.camera_id} host floor (${room.floor_id}) missing or invalid elevation_m / ceiling_height_m`,
      });
      continue;
    }

    const camXy: Point2D = [cam.position_xyz[0], cam.position_xyz[1]];
    const camZ = cam.position_xyz[2];
    const outerRing = room.boundary.boundary_polygon_xy;
    const insideOuter = pointInPolygon2D(camXy, outerRing) && !pointOnPolygonBoundary(camXy, outerRing);
    const inAnyHole = room.boundary.hole_polygons_xy.some(
      (hole) => pointInPolygon2D(camXy, hole) || pointOnPolygonBoundary(camXy, hole),
    );
    const minZ = hostFloor.elevation_m + 0.3;
    const maxZ = hostFloor.elevation_m + room.ceiling_height_m.value - 0.1;

    if (!insideOuter || inAnyHole || camZ < minZ - GEOM_EPS || camZ > maxZ + GEOM_EPS) {
      violations.push({
        rule_id: 'SEM-09',
        error_code: 'CAMERA_OUTSIDE_ROOM',
        message: `Camera ${cam.camera_id} outside room ${cam.room_id} XY boundary/holes or Z [${minZ.toFixed(3)}, ${maxZ.toFixed(3)}] (z=${camZ})`,
      });
    }
  }

  // SEM-10: Production mock blocking on Manifest
  if (ctx.workerEnv === 'production') {
    if (manifest.provenance_trace.source_parser_engine === 'mock_fixture') {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'MOCK_INPUT_FORBIDDEN_IN_PROD',
        message: 'mock_fixture manifest forbidden in production',
      });
    }
    const manifestTypedElements: Array<{ type: string; id: string; provenance: ElementProvenance }> = [
      ...manifest.architecture.floors.map((f) => ({ type: 'floor', id: f.floor_id, provenance: f.provenance })),
      ...manifest.architecture.rooms.map((r) => ({ type: 'room', id: r.room_id, provenance: r.provenance })),
      ...manifest.architecture.walls.map((w) => ({ type: 'wall', id: w.wall_id, provenance: w.provenance })),
      ...manifest.architecture.openings.map((o) => ({ type: 'opening', id: o.opening_id, provenance: o.provenance })),
      ...manifest.architecture.columns.map((c) => ({ type: 'column', id: c.column_id, provenance: c.provenance })),
    ];
    const mockEl = manifestTypedElements.find((el) => el.provenance.source === 'mock_fixture');
    if (mockEl) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'MOCK_INPUT_FORBIDDEN_IN_PROD',
        message: `Manifest ${mockEl.type} ${mockEl.id} provenance.source='mock_fixture' forbidden in production`,
      });
    }
  }

  // SEM-11: Confidence bounds & internal confirmation consistency across all manifest elements
  const manifestElements: Array<{
    type: 'floor' | 'room' | 'wall' | 'opening' | 'column';
    id: string;
    provenance: ElementProvenance;
    item: unknown;
  }> = [
    ...manifest.architecture.floors.map((f) => ({ type: 'floor' as const, id: f.floor_id, provenance: f.provenance, item: f })),
    ...manifest.architecture.rooms.map((r) => ({ type: 'room' as const, id: r.room_id, provenance: r.provenance, item: r })),
    ...manifest.architecture.walls.map((w) => ({ type: 'wall' as const, id: w.wall_id, provenance: w.provenance, item: w })),
    ...manifest.architecture.openings.map((o) => ({ type: 'opening' as const, id: o.opening_id, provenance: o.provenance, item: o })),
    ...manifest.architecture.columns.map((c) => ({ type: 'column' as const, id: c.column_id, provenance: c.provenance, item: c })),
  ];
  for (const el of manifestElements) {
    if (
      !Number.isFinite(el.provenance.confidence_score) ||
      el.provenance.confidence_score < 0 ||
      el.provenance.confidence_score > 1
    ) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'INVALID_MANIFEST_SCHEMA',
        message: `Manifest ${el.type} ${el.id} provenance.confidence_score must be finite in [0, 1]`,
      });
    }
    if (
      el.provenance.confirmation_status === 'confirmed' &&
      !collectManifestElementConfirmedFieldsValid(el.type, el.item)
    ) {
      violations.push({
        rule_id: 'SEM-11',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: `Manifest ${el.type} ${el.id} has confirmation_status='confirmed' with unconfirmed/invalid per-value fields`,
      });
    }
  }

  // SEM-08: Structural & unit/transform self-consistency of Manifest
  const ua = manifest.units_and_axes;
  if (
    ua.units !== 'meters' ||
    ua.handedness !== 'right_handed' ||
    ua.up_axis !== 'Z' ||
    ua.forward_axis !== '+Y' ||
    ua.unit_scale !== 1.0
  ) {
    violations.push({
      rule_id: 'SEM-08',
      error_code: 'MANIFEST_DSS_MISMATCH',
      message: 'Manifest units_and_axes violates normalized meters/right_handed/Z/+Y/1.0 contract',
    });
  }

  const pt = manifest.provenance_trace;
  const snapLabel = pt.units_snapshot.confirmed_unit_label;
  const expectedSnapScale = UNIT_SCALE_BY_LABEL[snapLabel];
  if (
    !expectedSnapScale ||
    !Number.isFinite(pt.units_snapshot.scale_factor_to_meters) ||
    Math.abs(pt.units_snapshot.scale_factor_to_meters - expectedSnapScale) > GEOM_EPS ||
    pt.coordinate_transformation.source_units !== snapLabel ||
    pt.coordinate_transformation.scale_factor === null ||
    Math.abs(pt.coordinate_transformation.scale_factor - pt.units_snapshot.scale_factor_to_meters) > GEOM_EPS
  ) {
    violations.push({
      rule_id: 'SEM-08',
      error_code: 'MANIFEST_DSS_MISMATCH',
      message: 'Manifest provenance_trace.units_snapshot and coordinate_transformation units/scale are inconsistent',
    });
  }

  const mDoorCount = manifest.architecture.openings.filter((o) => o.opening_type === 'door').length;
  const mWindowCount = manifest.architecture.openings.filter((o) => o.opening_type === 'window').length;
  if (
    pt.source_element_counts.floors !== manifest.architecture.floors.length ||
    pt.source_element_counts.rooms !== manifest.architecture.rooms.length ||
    pt.source_element_counts.walls !== manifest.architecture.walls.length ||
    pt.source_element_counts.doors !== mDoorCount ||
    pt.source_element_counts.windows !== mWindowCount ||
    pt.source_element_counts.columns !== manifest.architecture.columns.length
  ) {
    violations.push({
      rule_id: 'SEM-08',
      error_code: 'MANIFEST_DSS_MISMATCH',
      message: 'Manifest provenance_trace.source_element_counts does not match architecture arrays',
    });
  }

  const expectedManifestId = deriveManifestId(
    manifest.job_context.project_id,
    manifest.job_context.version_id,
    manifest.job_context.alternative_id,
    pt.dss_sha256,
    pt.alternative_sha256,
  );
  if (manifest.manifest_id !== expectedManifestId) {
    violations.push({
      rule_id: 'SEM-08',
      error_code: 'MANIFEST_DSS_MISMATCH',
      message: `manifest_id (${manifest.manifest_id}) does not match derived UUIDv5 (${expectedManifestId})`,
    });
  }

  // SEM-14: Option B DSS trust & full DSS semantics/parity
  const expectedDssKey = `dss/${manifest.job_context.project_id}/${manifest.job_context.dss_id}.json`;
  if (pt.dss_storage_key !== expectedDssKey || hasPathTraversalOrExternalScheme(pt.dss_storage_key)) {
    violations.push({
      rule_id: 'SEM-14',
      error_code: 'INVALID_STORAGE_KEY',
      message: `dss_storage_key ${pt.dss_storage_key} !== ${expectedDssKey}`,
    });
  }
  if (!SHA256_RE.test(pt.dss_sha256)) {
    violations.push({
      rule_id: 'SEM-14',
      error_code: 'DSS_HASH_MISMATCH',
      message: 'provenance_trace.dss_sha256 is not a valid 64-hex SHA-256 digest',
    });
  } else if (ctx.authoritativeDssSha256 && pt.dss_sha256 !== ctx.authoritativeDssSha256) {
    violations.push({
      rule_id: 'SEM-14',
      error_code: 'DSS_HASH_MISMATCH',
      message: 'provenance_trace.dss_sha256 does not match authoritative DSS digest',
    });
  }
  if (ctx.authoritativeDss) {
    if (ctx.workerEnv !== 'dev' && !ctx.authoritativeDss.geometry_validation.human_confirmed) {
      violations.push({
        rule_id: 'SEM-14',
        error_code: 'UNCONFIRMED_PRODUCTION_GEOMETRY',
        message: 'Authoritative DSS is not human_confirmed',
      });
    }
    violations.push(...validateDssSemantics(ctx.authoritativeDss, ctx.workerEnv));
    validateDssToManifestParity(manifest, ctx.authoritativeDss, violations);
  }

  // SEM-15: Option B Alternative trust & approval / feasibility / room / placement parity
  const expectedAltKey = `alternatives/${manifest.job_context.project_id}/${manifest.job_context.alternative_id}.json`;
  if (pt.alternative_storage_key !== expectedAltKey || hasPathTraversalOrExternalScheme(pt.alternative_storage_key)) {
    violations.push({
      rule_id: 'SEM-15',
      error_code: 'INVALID_STORAGE_KEY',
      message: `alternative_storage_key ${pt.alternative_storage_key} !== ${expectedAltKey}`,
    });
  }
  if (!SHA256_RE.test(pt.alternative_sha256)) {
    violations.push({
      rule_id: 'SEM-15',
      error_code: 'ALTERNATIVE_HASH_MISMATCH',
      message: 'provenance_trace.alternative_sha256 is not a valid 64-hex SHA-256 digest',
    });
  } else if (ctx.authoritativeAlternativeSha256 && pt.alternative_sha256 !== ctx.authoritativeAlternativeSha256) {
    violations.push({
      rule_id: 'SEM-15',
      error_code: 'ALTERNATIVE_HASH_MISMATCH',
      message: 'provenance_trace.alternative_sha256 does not match authoritative DesignAlternative digest',
    });
  }

  if (ctx.authoritativeAlternative) {
    const alt = ctx.authoritativeAlternative;
    if (
      alt.organization_id !== manifest.job_context.organization_id ||
      alt.project_id !== manifest.job_context.project_id
    ) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'FORBIDDEN_TENANT_ACCESS',
        message: 'Authoritative DesignAlternative organization_id/project_id mismatches manifest.job_context',
      });
    }
    if (
      alt.alternative_id !== manifest.job_context.alternative_id ||
      alt.dss_id !== manifest.job_context.dss_id ||
      alt.dss_sha256 !== pt.dss_sha256
    ) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: 'DesignAlternative alternative_id, dss_id, or dss_sha256 mismatch with manifest',
      });
    }

    if (alt.approval_status === 'rejected') {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'ALTERNATIVE_NOT_APPROVED',
        message: `DesignAlternative ${alt.alternative_id} is rejected (forbidden in all environments)`,
      });
    } else if (ctx.workerEnv !== 'dev' && alt.approval_status !== 'approved') {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'ALTERNATIVE_NOT_APPROVED',
        message: `DesignAlternative ${alt.alternative_id} has approval_status='${alt.approval_status}' (requires 'approved' in worker_env=${ctx.workerEnv})`,
      });
    }

    if (alt.rule_validation_passed !== true) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_RULE_VALIDATION_FAILED',
        message: 'Authoritative DesignAlternative rule_validation_passed is false',
      });
    }

    if (alt.planner_room_status === 'INFEASIBLE') {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_RULE_VALIDATION_FAILED',
        message: `DesignAlternative ${alt.alternative_id} has planner_room_status='INFEASIBLE'`,
      });
    } else if (alt.planner_room_status !== 'PLANNED') {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: `DesignAlternative ${alt.alternative_id} has non-renderable planner_room_status='${alt.planner_room_status}'`,
      });
    }

    if (!(MVP_PLANNER_SUPPORTED_ROOM_TYPES as readonly string[]).includes(alt.room_type)) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: `DesignAlternative ${alt.alternative_id} room_type '${alt.room_type}' is not supported in MVP planner`,
      });
    }

    const altRoom = roomById.get(alt.room_id);
    if (!altRoom) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: `DesignAlternative room_id '${alt.room_id}' does not exist in manifest rooms`,
      });
    } else if (altRoom.room_type !== alt.room_type) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: `DesignAlternative room_type '${alt.room_type}' mismatches manifest room ${alt.room_id} room_type '${altRoom.room_type}'`,
      });
    }

    for (const p of alt.placements) {
      if (p.room_id !== alt.room_id) {
        violations.push({
          rule_id: 'SEM-15',
          error_code: 'LAYOUT_INTEGRITY_MISMATCH',
          message: `DesignAlternative placement ${p.placement_id} room_id '${p.room_id}' mismatches alt.room_id '${alt.room_id}'`,
        });
      }
    }

    if (ctx.workerEnv === 'production' && (alt.is_mock_fixture || alt.strategy === 'mock_fixture')) {
      violations.push({
        rule_id: 'SEM-10',
        error_code: 'MOCK_INPUT_FORBIDDEN_IN_PROD',
        message: 'Mock DesignAlternative forbidden in production',
      });
    }

    const normalizedAltPlacements = alt.placements.map((p) => ({
      placement_id: p.placement_id,
      asset_id: p.asset_id,
      sku: p.sku,
      instance_name: p.instance_name,
      room_id: p.room_id,
      asset_storage_key: p.asset_storage_key,
      asset_format: p.asset_format,
      transform: p.transform,
      material_slot_overrides: p.material_slot_overrides,
    }));
    const altPlacementsCanon = safeCanonicalJcs(normalizedAltPlacements);
    const manifestAssetsCanon = safeCanonicalJcs(manifest.assets_manifest);
    if (
      altPlacementsCanon === null ||
      manifestAssetsCanon === null ||
      altPlacementsCanon !== manifestAssetsCanon
    ) {
      violations.push({
        rule_id: 'SEM-15',
        error_code: 'LAYOUT_INTEGRITY_MISMATCH',
        message: 'Manifest assets_manifest does not match authoritative alternative placements 1:1',
      });
    }
  }

  return violations;
}

export interface ConvertOptionsInput {
  workerEnv: WorkerEnv;
  organization_id: string;
  version_id: string;
  dss_sha256: string;
  alternative_sha256: string;
  expectedJobContext?: ExpectedJobContext;
  materials_library: SceneManifestDocument['materials_library'];
  lighting: SceneManifestDocument['lighting'];
  cameras: SceneManifestDocument['cameras'];
  scene_settings: SceneManifestDocument['scene_settings'];
  export_requirements: SceneManifestDocument['export_requirements'];
  default_materials?: {
    wall: string;
    floor: string;
    ceiling: string;
    frame: string;
    column: string;
  };
  assetRegistry?: Record<string, AssetMetadataItem>;
  materialRegistry?: Record<string, MaterialRegistryItem>;
}

export function convertDssToSceneManifestImpl(
  dss: DssDocument,
  alternative: DesignAlternativeDocument,
  options: ConvertOptionsInput,
): SceneManifestDocument {
  assertValidWorkerEnv(options.workerEnv);

  if (!isUuid(options.organization_id) || !isUuid(options.version_id)) {
    throw new Error('FORBIDDEN_TENANT_ACCESS: ConvertOptions organization_id and version_id must be valid UUIDs');
  }
  if (!SHA256_RE.test(options.dss_sha256) || !SHA256_RE.test(options.alternative_sha256)) {
    throw new Error('DSS_HASH_MISMATCH: ConvertOptions dss_sha256 and alternative_sha256 must be valid 64-hex SHA-256 digests');
  }

  const validators = getCachedValidators();
  if (!validators.dss(dss)) {
    throw new Error(`INVALID_MANIFEST_SCHEMA: DSS failed schema validation: ${formatAjvErrors(validators.dss.errors)}`);
  }
  if (!validators['design-alternative'](alternative)) {
    throw new Error(
      `INVALID_MANIFEST_SCHEMA: DesignAlternative failed schema validation: ${formatAjvErrors(validators['design-alternative'].errors)}`,
    );
  }

  if (options.expectedJobContext !== undefined) {
    const expViolations = validateExpectedJobContext(options.expectedJobContext, {
      requirePresent: true,
      label: 'options.expectedJobContext',
    });
    if (expViolations.length > 0) {
      throw new Error(`${expViolations[0].error_code}: ${expViolations.map((v) => v.message).join('; ')}`);
    }
    const exp = options.expectedJobContext;
    if (
      exp.organization_id !== options.organization_id ||
      exp.version_id !== options.version_id ||
      exp.project_id !== dss.project_id ||
      exp.dss_id !== dss.dss_id ||
      exp.dss_schema_version !== dss.schema_version ||
      exp.organization_id !== alternative.organization_id ||
      exp.project_id !== alternative.project_id ||
      exp.alternative_id !== alternative.alternative_id ||
      exp.dss_id !== alternative.dss_id
    ) {
      throw new Error('FORBIDDEN_TENANT_ACCESS: options.expectedJobContext mismatches conversion inputs');
    }
  }

  if (
    dss.geometry_validation.status !== 'confirmed' ||
    !dss.geometry_validation.human_confirmed ||
    !dss.units.unit_confirmed_by_human ||
    !dss.units.confirmed_unit_label ||
    !dss.units.scale_factor_to_meters
  ) {
    throw new Error('UNCONFIRMED_PRODUCTION_GEOMETRY: Cannot convert unconfirmed DSS to SceneManifest');
  }

  const dssViolations = validateDssSemantics(dss, options.workerEnv);
  if (dssViolations.length > 0) {
    throw new Error(
      `DSS failed semantic validation: ${dssViolations.map((v) => `${v.rule_id}(${v.error_code}): ${v.message}`).join('; ')}`,
    );
  }

  if (alternative.organization_id !== options.organization_id || alternative.project_id !== dss.project_id) {
    throw new Error('FORBIDDEN_TENANT_ACCESS: DesignAlternative tenant/project mismatches DSS or ConvertOptions');
  }
  if (alternative.dss_id !== dss.dss_id || alternative.dss_sha256 !== options.dss_sha256) {
    throw new Error('LAYOUT_INTEGRITY_MISMATCH: DesignAlternative dss_id or dss_sha256 mismatches DSS');
  }
  if (options.workerEnv === 'production' && (alternative.is_mock_fixture || alternative.strategy === 'mock_fixture')) {
    throw new Error('MOCK_INPUT_FORBIDDEN_IN_PROD: Mock DesignAlternative cannot be converted in production');
  }
  if (alternative.approval_status === 'rejected') {
    throw new Error('ALTERNATIVE_NOT_APPROVED: Rejected DesignAlternative cannot be converted');
  }
  if (options.workerEnv !== 'dev' && alternative.approval_status !== 'approved') {
    throw new Error(
      `ALTERNATIVE_NOT_APPROVED: DesignAlternative approval_status='${alternative.approval_status}' requires 'approved' in ${options.workerEnv}`,
    );
  }
  if (alternative.rule_validation_passed !== true || alternative.planner_room_status === 'INFEASIBLE') {
    throw new Error('LAYOUT_RULE_VALIDATION_FAILED: DesignAlternative failed layout validation or is INFEASIBLE');
  }
  if (alternative.planner_room_status !== 'PLANNED') {
    throw new Error(`LAYOUT_INTEGRITY_MISMATCH: DesignAlternative planner_room_status='${alternative.planner_room_status}' is not PLANNED`);
  }

  const targetRoom = dss.rooms.find((r) => r.room_id === alternative.room_id);
  if (!targetRoom || targetRoom.room_type !== alternative.room_type) {
    throw new Error(
      `LAYOUT_INTEGRITY_MISMATCH: DesignAlternative room (${alternative.room_id}/${alternative.room_type}) mismatches authoritative DSS`,
    );
  }
  if (alternative.placements.some((p) => p.room_id !== alternative.room_id)) {
    throw new Error('LAYOUT_INTEGRITY_MISMATCH: DesignAlternative placement references unexpected room_id');
  }

  const mats = options.default_materials ?? {
    wall: 'mat_plaster_warm_white',
    floor: 'mat_wood_oak_floor',
    ceiling: 'mat_plaster_warm_white',
    frame: 'mat_walnut_frame',
    column: 'mat_plaster_warm_white',
  };

  for (const [role, matId] of Object.entries(mats)) {
    if (!Object.prototype.hasOwnProperty.call(options.materials_library, matId)) {
      throw new Error(`MATERIAL_NOT_FOUND: default_materials.${role} (${matId}) missing from options.materials_library`);
    }
  }

  const manifestId = deriveManifestId(
    dss.project_id,
    options.version_id,
    alternative.alternative_id,
    options.dss_sha256,
    options.alternative_sha256,
  );

  // Build deep-cloned manifest to guarantee zero input/output mutation aliasing
  const manifest: SceneManifestDocument = {
    schema_version: '1.0.0',
    manifest_id: manifestId,
    job_context: {
      organization_id: options.organization_id,
      project_id: dss.project_id,
      version_id: options.version_id,
      alternative_id: alternative.alternative_id,
      dss_id: dss.dss_id,
      dss_schema_version: dss.schema_version,
    },
    provenance_trace: {
      dss_storage_key: `dss/${dss.project_id}/${dss.dss_id}.json`,
      dss_sha256: options.dss_sha256,
      alternative_storage_key: `alternatives/${dss.project_id}/${alternative.alternative_id}.json`,
      alternative_sha256: options.alternative_sha256,
      source_file_id: dss.source_metadata.source_file_id,
      source_parser_engine: dss.source_metadata.parser_engine,
      units_snapshot: {
        confirmed_unit_label: dss.units.confirmed_unit_label,
        scale_factor_to_meters: dss.units.scale_factor_to_meters,
      },
      coordinate_transformation: deepClone(dss.coordinate_system.transformation),
      source_element_counts: {
        floors: dss.floors.length,
        rooms: dss.rooms.length,
        walls: dss.walls.length,
        doors: dss.doors.length,
        windows: dss.windows.length,
        columns: dss.columns.length,
      },
    },
    units_and_axes: {
      units: 'meters',
      handedness: 'right_handed',
      up_axis: 'Z',
      forward_axis: '+Y',
      unit_scale: 1.0,
    },
    architecture: {
      floors: dss.floors.map((f) => ({
        floor_id: f.floor_id,
        source_dss_element_id: f.floor_id,
        source_dss_element_type: 'floor',
        level_index: f.level_index,
        elevation_m: f.elevation_m,
        default_ceiling_height_m: deepClone(f.default_ceiling_height_m),
        slab_thickness_m: deepClone(f.slab_thickness_m),
        original_confirmation_status: f.provenance.confirmation_status,
        provenance: deepClone(f.provenance),
      })),
      rooms: dss.rooms.map((r) => ({
        room_id: r.room_id,
        source_dss_element_id: r.room_id,
        source_dss_element_type: 'room',
        floor_id: r.floor_id,
        name: r.name,
        room_type: r.room_type,
        boundary: deepClone(r.boundary),
        ceiling_height_m: deepClone(r.ceiling_height_m),
        wall_ids: r.wall_ids.slice(),
        door_ids: r.door_ids.slice(),
        window_ids: r.window_ids.slice(),
        floor_material_id: mats.floor,
        ceiling_material_id: mats.ceiling,
        original_confirmation_status: r.provenance.confirmation_status,
        provenance: deepClone(r.provenance),
      })),
      walls: dss.walls.map((w) => ({
        wall_id: w.wall_id,
        source_dss_element_id: w.wall_id,
        source_dss_element_type: 'wall',
        floor_id: w.floor_id,
        geometry_type: w.geometry_type,
        ...(w.start_xy !== undefined ? { start_xy: [w.start_xy[0], w.start_xy[1]] as Point2D } : {}),
        ...(w.end_xy !== undefined ? { end_xy: [w.end_xy[0], w.end_xy[1]] as Point2D } : {}),
        ...(w.polygon_xy !== undefined ? { polygon_xy: deepClone(w.polygon_xy) } : {}),
        thickness_m: deepClone(w.thickness_m),
        height_m: deepClone(w.height_m),
        base_elevation_m: w.base_elevation_m,
        ...(w.is_exterior !== undefined ? { is_exterior: w.is_exterior } : {}),
        layer_name: w.layer_name,
        material_id: mats.wall,
        original_confirmation_status: w.provenance.confirmation_status,
        provenance: deepClone(w.provenance),
      })),
      openings: [
        ...dss.doors.map((d) => ({
          opening_id: d.door_id,
          source_dss_element_id: d.door_id,
          source_dss_element_type: 'door' as const,
          opening_type: 'door' as const,
          floor_id: d.floor_id,
          host_wall_id: d.host_wall_id as string,
          center_xy: [d.center_xy[0], d.center_xy[1]] as Point2D,
          offset_along_wall_m: d.offset_along_wall_m,
          width_m: deepClone(d.width_m),
          height_m: deepClone(d.height_m),
          swing: deepClone(d.swing),
          ...(d.block_name !== undefined ? { block_name: d.block_name } : {}),
          frame_material_id: mats.frame,
          original_confirmation_status: d.provenance.confirmation_status,
          provenance: deepClone(d.provenance),
        })),
        ...dss.windows.map((w) => ({
          opening_id: w.window_id,
          source_dss_element_id: w.window_id,
          source_dss_element_type: 'window' as const,
          opening_type: 'window' as const,
          floor_id: w.floor_id,
          host_wall_id: w.host_wall_id as string,
          center_xy: [w.center_xy[0], w.center_xy[1]] as Point2D,
          offset_along_wall_m: w.offset_along_wall_m,
          width_m: deepClone(w.width_m),
          sill_height_m: deepClone(w.sill_height_m),
          head_height_m: deepClone(w.head_height_m),
          window_type: w.window_type,
          ...(w.block_name !== undefined ? { block_name: w.block_name } : {}),
          frame_material_id: mats.frame,
          original_confirmation_status: w.provenance.confirmation_status,
          provenance: deepClone(w.provenance),
        })),
      ],
      columns: dss.columns.map((c) => ({
        column_id: c.column_id,
        source_dss_element_id: c.column_id,
        source_dss_element_type: 'column',
        floor_id: c.floor_id,
        shape: c.shape,
        center_xy: [c.center_xy[0], c.center_xy[1]] as Point2D,
        rotation_deg: c.rotation_deg,
        dimensions: deepClone(c.dimensions),
        height_m: deepClone(c.height_m),
        material_id: mats.column,
        original_confirmation_status: c.provenance.confirmation_status,
        provenance: deepClone(c.provenance),
      })),
    },
    materials_library: deepClone(options.materials_library),
    assets_manifest: alternative.placements.map((p) => ({
      placement_id: p.placement_id,
      asset_id: p.asset_id,
      sku: p.sku,
      instance_name: p.instance_name,
      room_id: p.room_id,
      asset_storage_key: p.asset_storage_key,
      asset_format: p.asset_format,
      transform: deepClone(p.transform),
      material_slot_overrides: deepClone(p.material_slot_overrides),
    })),
    lighting: deepClone(options.lighting),
    cameras: deepClone(options.cameras),
    scene_settings: deepClone(options.scene_settings),
    export_requirements: deepClone(options.export_requirements),
  };

  if (!validators['scene-manifest'](manifest)) {
    throw new Error(
      `INVALID_MANIFEST_SCHEMA: Converted SceneManifest failed schema validation: ${formatAjvErrors(validators['scene-manifest'].errors)}`,
    );
  }

  const jobCtx = options.expectedJobContext ?? deepClone(manifest.job_context);
  const validationCtx: ManifestValidationContext =
    options.workerEnv === 'dev'
      ? {
          workerEnv: 'dev',
          expectedJobContext: jobCtx,
          authoritativeDss: dss,
          authoritativeDssSha256: options.dss_sha256,
          authoritativeAlternative: alternative,
          authoritativeAlternativeSha256: options.alternative_sha256,
          ...(options.assetRegistry ? { assetRegistry: options.assetRegistry } : {}),
          ...(options.materialRegistry ? { materialRegistry: options.materialRegistry } : {}),
        }
      : {
          workerEnv: options.workerEnv,
          expectedJobContext: jobCtx,
          authoritativeDss: dss,
          authoritativeDssSha256: options.dss_sha256,
          authoritativeAlternative: alternative,
          authoritativeAlternativeSha256: options.alternative_sha256,
          ...(options.assetRegistry ? { assetRegistry: options.assetRegistry } : {}),
          ...(options.materialRegistry ? { materialRegistry: options.materialRegistry } : {}),
        };

  const manifestViolations = validateManifestSemanticsImpl(manifest, validationCtx, {
    skipAssetRegistryPresenceGate: !options.assetRegistry,
    skipMaterialRegistryPresenceGate: !options.materialRegistry,
  });
  if (manifestViolations.length > 0) {
    throw new Error(
      `Converted SceneManifest failed semantic validation: ${manifestViolations.map((v) => `${v.rule_id}(${v.error_code}): ${v.message}`).join('; ')}`,
    );
  }

  return manifest;
}
