import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ERROR_CODES,
  MVP_PLANNER_SUPPORTED_ROOM_TYPES,
  applyTransform,
  assertValidWorkerEnv,
  canonicalizeJcs,
  computeWallCornerCap,
  convertDssToSceneManifest,
  createContractValidators,
  deriveManifestId,
  extractOpenRingVertices,
  formatAjvErrors,
  getRepoRoot,
  hasSelfIntersection,
  invertTransform,
  isClosedRingValid,
  isValidErrorCode,
  pointInPolygon2D,
  polygonAreaShoelace,
  polygonPerimeter,
  sha256Hex,
  validateDssSemantics,
  validateManifestSemantics,
  type AssetMetadataItem,
  type DesignAlternativeDocument,
  type DssDocument,
  type ExpectedJobContext,
  type ManifestValidationContext,
  type MaterialRegistryItem,
  type Point2D,
  type SceneManifestDocument,
  type WorkerEnv,
} from './validator';

const ROOT = getRepoRoot();
const { validators } = createContractValidators();

function readJson<T>(relPath: string): T {
  return JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8')) as T;
}

function readRawBytes(relPath: string): Buffer {
  return fs.readFileSync(path.join(ROOT, relPath));
}

function deepClone<T>(obj: T): T {
  return JSON.parse(JSON.stringify(obj)) as T;
}

interface MutationSpec {
  path: string;
  value?: unknown;
  delete?: boolean;
  pop?: boolean;
  duplicate_first?: boolean;
  slice_to?: number;
  append_copies_to_length?: number;
}

function applyMutation(target: unknown, spec: MutationSpec): unknown {
  const clone = deepClone(target) as Record<string, unknown>;
  const parts = spec.path.split('.');
  let curr: unknown = clone;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (Array.isArray(curr)) {
      curr = curr[Number(key)];
    } else if (curr && typeof curr === 'object') {
      curr = (curr as Record<string, unknown>)[key];
    } else {
      throw new Error(`Cannot traverse path ${spec.path} at ${key}`);
    }
  }
  const last = parts[parts.length - 1];

  if (spec.delete) {
    if (Array.isArray(curr)) {
      curr.splice(Number(last), 1);
    } else if (curr && typeof curr === 'object') {
      delete (curr as Record<string, unknown>)[last];
    }
    return clone;
  }

  const getTarget = () =>
    Array.isArray(curr) ? curr[Number(last)] : (curr as Record<string, unknown>)[last];
  const setTarget = (val: unknown) => {
    if (Array.isArray(curr)) {
      curr[Number(last)] = val;
    } else {
      (curr as Record<string, unknown>)[last] = val;
    }
  };

  if (spec.pop) {
    const arr = getTarget() as unknown[];
    arr.pop();
    return clone;
  }
  if (spec.duplicate_first) {
    const arr = getTarget() as unknown[];
    arr.push(deepClone(arr[0]));
    return clone;
  }
  if (typeof spec.slice_to === 'number') {
    const arr = getTarget() as unknown[];
    setTarget(arr.slice(0, spec.slice_to));
    return clone;
  }
  if (typeof spec.append_copies_to_length === 'number') {
    const arr = getTarget() as unknown[];
    while (arr.length < spec.append_copies_to_length) {
      const copy = deepClone(arr[0]) as Record<string, unknown>;
      copy.camera_id = `cam_extra_${arr.length + 1}`;
      copy.name = `Cam_Extra_${arr.length + 1}`;
      arr.push(copy);
    }
    return clone;
  }

  setTarget(spec.value);
  return clone;
}

const VALID_DSS_PATH = 'fixtures/dss/valid_confirmed_apt_nasr_city.mock.json';
const UNCONFIRMED_DSS_PATH = 'fixtures/dss/valid_unconfirmed_unsupported_insunits.mock.json';
const VALID_ALT_PATH = 'fixtures/alternatives/valid_alternative_apt_nasr_city.mock.json';
const VALID_MANIFEST_PATH = 'fixtures/manifests/valid_manifest_apt_nasr_city.mock.json';
const VALID_CATALOG_PATH = 'fixtures/catalog/valid_assets_and_materials.mock.json';

test('Positive schemas: DSS, Alternative, SceneManifest, Assets, and Materials pass Draft 2020-12', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const unconfirmedDss = readJson<DssDocument>(UNCONFIRMED_DSS_PATH);
  const validAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const validManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);

  assert.equal(validators.dss(validDss), true, formatAjvErrors(validators.dss.errors));
  assert.equal(validators.dss(unconfirmedDss), true, formatAjvErrors(validators.dss.errors));
  assert.equal(validators['design-alternative'](validAlt), true, formatAjvErrors(validators['design-alternative'].errors));
  assert.equal(validators['scene-manifest'](validManifest), true, formatAjvErrors(validators['scene-manifest'].errors));

  for (const mat of catalog.materials) {
    assert.equal(validators['material-registry'](mat), true, formatAjvErrors(validators['material-registry'].errors));
  }
  for (const asset of catalog.assets) {
    assert.equal(validators['asset-metadata'](asset), true, formatAjvErrors(validators['asset-metadata'].errors));
  }
});

test('Positive semantics: valid_confirmed_apt_nasr_city passes SEM-01..SEM-15 and Option B trust', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const dssSha = sha256Hex(readRawBytes(VALID_DSS_PATH));
  const validAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const altSha = sha256Hex(readRawBytes(VALID_ALT_PATH));
  const validManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);

  assert.equal(dssSha, validManifest.provenance_trace.dss_sha256);
  assert.equal(altSha, validManifest.provenance_trace.alternative_sha256);
  assert.equal(dssSha, validAlt.dss_sha256);

  const dssViolations = validateDssSemantics(validDss, 'pilot');
  assert.deepEqual(dssViolations, []);

  // Mock fixture DSS must be rejected in production (SEM-10)
  const prodDssViolations = validateDssSemantics(validDss, 'production');
  assert.ok(prodDssViolations.some((v) => v.rule_id === 'SEM-10' && v.error_code === 'MOCK_INPUT_FORBIDDEN_IN_PROD'));

  const assetRegistry = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, a]));
  const materialRegistry = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));

  const manifestViolations = validateManifestSemantics(validManifest, {
    workerEnv: 'pilot',
    expectedJobContext: validManifest.job_context,
    authoritativeDss: validDss,
    authoritativeDssSha256: dssSha,
    authoritativeAlternative: validAlt,
    authoritativeAlternativeSha256: altSha,
    assetRegistry,
    materialRegistry,
  });
  assert.deepEqual(manifestViolations, []);
});

test('DSS-to-SceneManifest lossless conversion matches fixture and canonicalizes deterministically', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const dssSha = sha256Hex(readRawBytes(VALID_DSS_PATH));
  const validAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const altSha = sha256Hex(readRawBytes(VALID_ALT_PATH));
  const expectedManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  const generated = convertDssToSceneManifest(validDss, validAlt, {
    workerEnv: 'pilot',
    organization_id: expectedManifest.job_context.organization_id,
    version_id: expectedManifest.job_context.version_id,
    dss_sha256: dssSha,
    alternative_sha256: altSha,
    materials_library: expectedManifest.materials_library,
    lighting: expectedManifest.lighting,
    cameras: expectedManifest.cameras,
    scene_settings: expectedManifest.scene_settings,
    export_requirements: expectedManifest.export_requirements,
  });

  assert.equal(
    generated.manifest_id,
    deriveManifestId(
      validDss.project_id,
      expectedManifest.job_context.version_id,
      validAlt.alternative_id,
      dssSha,
      altSha,
    ),
  );
  assert.deepEqual(generated, expectedManifest);
  assert.equal(canonicalizeJcs(generated), canonicalizeJcs(expectedManifest));
  assert.equal(sha256Hex(canonicalizeJcs(generated)), sha256Hex(canonicalizeJcs(expectedManifest)));
});

test('RFC 8785 JCS canonicalization & SHA-256 vectors match across test vectors', () => {
  const vectors = readJson<
    Array<{
      name: string;
      input: unknown;
      expected_canonical: string;
      expected_sha256: string;
    }>
  >('fixtures/rfc8785_vectors.json');

  for (const vec of vectors) {
    const canonical = canonicalizeJcs(vec.input);
    assert.equal(canonical, vec.expected_canonical, `Canonical mismatch on ${vec.name}`);
    const digest = sha256Hex(Buffer.from(canonical, 'utf8'));
    assert.equal(digest, vec.expected_sha256, `SHA-256 mismatch on ${vec.name}`);
  }
});

test('Coordinate transformation: forward, inverse, 90-deg CCW rotation, and round-trip <= 1e-9', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const tx = validDss.coordinate_system.transformation;
  assert.equal(tx.scale_factor, 0.01);

  // Fixture transform: cm -> m (0.01), rotation 0, translation [-1.5, -2.0]
  const internalPt = applyTransform([150, 200], tx.scale_factor!, tx.rotation_deg, tx.translation_m);
  assert.ok(Math.abs(internalPt[0] - 0) <= 1e-9);
  assert.ok(Math.abs(internalPt[1] - 0) <= 1e-9);

  // Explicit 90-deg CCW rotation check: (100 cm, 0) * 0.01 rotated +90 deg CCW -> (0, 1)
  const rot90 = applyTransform([100, 0], 0.01, 90, [0, 0]);
  assert.ok(Math.abs(rot90[0] - 0) <= 1e-9);
  assert.ok(Math.abs(rot90[1] - 1) <= 1e-9);

  // Arbitrary 37.5-deg transform round-trip
  const sourcePt: [number, number] = [423.75, -189.25];
  const fwd = applyTransform(sourcePt, 0.01, 37.5, [-1.5, -2.0]);
  const rev = invertTransform(fwd, 0.01, 37.5, [-1.5, -2.0]);
  assert.ok(Math.abs(rev[0] - sourcePt[0]) <= 1e-9);
  assert.ok(Math.abs(rev[1] - sourcePt[1]) <= 1e-9);
});

test('Corner join geometry fixture matches CORNER_EXTERIOR_SQUARE_CAP and negative outer overhang', () => {
  const fixture = readJson<{
    walls: Array<{ start_xy: [number, number]; end_xy: [number, number]; thickness_m: number }>;
    expected_centerline_bbox: { min_x: number; min_y: number; max_x: number; max_y: number };
    expected_outer_face_bbox: { min_x: number; min_y: number; max_x: number; max_y: number };
    expected_corner_cap_polygon_xy: Array<[number, number]>;
  }>('fixtures/dss/corner_join_l_shape.mock.json');

  const computed = computeWallCornerCap(fixture.walls[0], fixture.walls[1]);
  assert.deepEqual(computed.centerline_bbox, fixture.expected_centerline_bbox);
  assert.deepEqual(computed.outer_face_bbox, fixture.expected_outer_face_bbox);
  assert.deepEqual(computed.corner_cap_polygon_xy, fixture.expected_corner_cap_polygon_xy);
});

test('DesignAlternative NOT_SUPPORTED_IN_MVP enforces 0 placements for corridor rooms', () => {
  const baseAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const corridorValid = deepClone(baseAlt);
  corridorValid.room_id = 'room_corridor_01';
  corridorValid.room_type = 'corridor';
  corridorValid.planner_room_status = 'NOT_SUPPORTED_IN_MVP';
  corridorValid.placements = [];
  assert.equal(validators['design-alternative'](corridorValid), true, formatAjvErrors(validators['design-alternative'].errors));

  const corridorInvalid = deepClone(corridorValid);
  corridorInvalid.placements = deepClone(baseAlt.placements);
  assert.equal(validators['design-alternative'](corridorInvalid), false);
});

test('Negative catalog: all 16 schema_negative_cases fail schema validation deterministically', () => {
  const catalogNeg = readJson<{
    schema_negative_cases: Array<{
      case_id: string;
      target_schema: 'dss' | 'manifest';
      description: string;
      mutation: MutationSpec;
    }>;
  }>('fixtures/negative/negative_cases.json');

  const baseDss = readJson<DssDocument>(VALID_DSS_PATH);
  const baseManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  assert.equal(catalogNeg.schema_negative_cases.length, 16);

  for (const tc of catalogNeg.schema_negative_cases) {
    if (tc.target_schema === 'dss') {
      const mutated = applyMutation(baseDss, tc.mutation);
      const ok = validators.dss(mutated);
      assert.equal(ok, false, `Expected schema failure for ${tc.case_id}: ${tc.description}`);
    } else {
      const mutated = applyMutation(baseManifest, tc.mutation);
      const ok = validators['scene-manifest'](mutated);
      assert.equal(ok, false, `Expected schema failure for ${tc.case_id}: ${tc.description}`);
    }
  }
});

test('Negative catalog: all 23 semantic_negative_cases trigger their expected SEM-xx rules', () => {
  const catalogNeg = readJson<{
    semantic_negative_cases: Array<{
      case_id: string;
      target: 'dss' | 'manifest' | 'alternative';
      expected_rule: string;
      worker_env?: WorkerEnv;
      description: string;
      mutation: MutationSpec;
    }>;
  }>('fixtures/negative/negative_cases.json');

  const baseDss = readJson<DssDocument>(VALID_DSS_PATH);
  const dssSha = sha256Hex(readRawBytes(VALID_DSS_PATH));
  const baseAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const altSha = sha256Hex(readRawBytes(VALID_ALT_PATH));
  const baseManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const assetRegistry = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, a]));
  const materialRegistry = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));

  assert.equal(catalogNeg.semantic_negative_cases.length, 23);

  for (const tc of catalogNeg.semantic_negative_cases) {
    const env: WorkerEnv = tc.worker_env ?? 'pilot';
    const expectedJobContext: ExpectedJobContext = baseManifest.job_context;
    const makeCtx = (alt: DesignAlternativeDocument): ManifestValidationContext =>
      env === 'dev'
        ? {
            workerEnv: 'dev',
            expectedJobContext,
            authoritativeDss: baseDss,
            authoritativeDssSha256: dssSha,
            authoritativeAlternative: alt,
            authoritativeAlternativeSha256: altSha,
            assetRegistry,
            materialRegistry,
          }
        : {
            workerEnv: env,
            expectedJobContext,
            authoritativeDss: baseDss,
            authoritativeDssSha256: dssSha,
            authoritativeAlternative: alt,
            authoritativeAlternativeSha256: altSha,
            assetRegistry,
            materialRegistry,
          };

    if (tc.target === 'dss') {
      const mutated = applyMutation(baseDss, tc.mutation) as DssDocument;
      const violations = validateDssSemantics(mutated, env);
      assert.ok(
        violations.some((v) => v.rule_id === tc.expected_rule),
        `Case ${tc.case_id} (${tc.description}) expected ${tc.expected_rule}, got: ${JSON.stringify(violations)}`,
      );
    } else if (tc.target === 'manifest') {
      const mutated = applyMutation(baseManifest, tc.mutation) as SceneManifestDocument;
      const violations = validateManifestSemantics(mutated, makeCtx(baseAlt));
      assert.ok(
        violations.some((v) => v.rule_id === tc.expected_rule),
        `Case ${tc.case_id} (${tc.description}) expected ${tc.expected_rule}, got: ${JSON.stringify(violations)}`,
      );
    } else {
      const mutatedAlt = applyMutation(baseAlt, tc.mutation) as DesignAlternativeDocument;
      const violations = validateManifestSemantics(baseManifest, makeCtx(mutatedAlt));
      assert.ok(
        violations.some((v) => v.rule_id === tc.expected_rule),
        `Case ${tc.case_id} (${tc.description}) expected ${tc.expected_rule}, got: ${JSON.stringify(violations)}`,
      );
    }
  }
});

test('Asset & Material Registry trust rules reject forged commercial_approved and unapproved assets in production', () => {
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const dssSha = sha256Hex(readRawBytes(VALID_DSS_PATH));
  const validAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const altSha = sha256Hex(readRawBytes(VALID_ALT_PATH));
  const validManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  // Revoked asset claiming commercial_approved=true fails asset-metadata schema
  const revokedAsset = deepClone(catalog.assets[0]);
  revokedAsset.validation_status = 'revoked';
  revokedAsset.commercial_approved = true;
  assert.equal(validators['asset-metadata'](revokedAsset), false);

  // Placeholder asset claiming commercial_approved=true fails asset-metadata schema
  const forgedPlaceholder = deepClone(catalog.assets[1]);
  forgedPlaceholder.commercial_approved = true;
  assert.equal(validators['asset-metadata'](forgedPlaceholder), false);

  // Manifest referencing unapproved asset in production is rejected via authoritative Asset Registry
  const tamperedAlt = deepClone(validAlt);
  tamperedAlt.is_mock_fixture = false;
  tamperedAlt.placements[0].asset_id = catalog.assets[1].asset_id;
  tamperedAlt.placements[0].sku = catalog.assets[1].sku;
  tamperedAlt.placements[0].asset_storage_key = catalog.assets[1].files.glb.storage_key;

  const prodManifest = deepClone(validManifest);
  prodManifest.provenance_trace.source_parser_engine = 'ezdxf';
  prodManifest.assets_manifest[0].asset_id = catalog.assets[1].asset_id;
  prodManifest.assets_manifest[0].sku = catalog.assets[1].sku;
  prodManifest.assets_manifest[0].asset_storage_key = catalog.assets[1].files.glb.storage_key;

  const assetRegistry = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, a]));
  const materialRegistry = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));

  const violations = validateManifestSemantics(prodManifest, {
    workerEnv: 'production',
    expectedJobContext: prodManifest.job_context,
    authoritativeDss: validDss,
    authoritativeDssSha256: dssSha,
    authoritativeAlternative: tamperedAlt,
    authoritativeAlternativeSha256: altSha,
    assetRegistry,
    materialRegistry,
  });
  assert.ok(violations.some((v) => v.error_code === 'ASSET_NOT_COMMERCIAL_APPROVED'));

  // Option B SHA-256 mismatch on DSS bytes triggers DSS_HASH_MISMATCH (SEM-14)
  const hashViolations = validateManifestSemantics(validManifest, {
    workerEnv: 'pilot',
    expectedJobContext: validManifest.job_context,
    authoritativeDss: validDss,
    authoritativeDssSha256: '0'.repeat(64),
    authoritativeAlternative: validAlt,
    authoritativeAlternativeSha256: altSha,
    assetRegistry,
    materialRegistry,
  });
  assert.ok(hashViolations.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'DSS_HASH_MISMATCH'));
});

test('Unconfirmed DSS fixture passes schema validation but fails SEM-07 if human_confirmed forced true', () => {
  const unconfirmedDss = readJson<DssDocument>(UNCONFIRMED_DSS_PATH);
  assert.equal(validators.dss(unconfirmedDss), true, formatAjvErrors(validators.dss.errors));
  assert.deepEqual(validateDssSemantics(unconfirmedDss, 'dev'), []);

  const forced = deepClone(unconfirmedDss);
  forced.geometry_validation.human_confirmed = true;
  forced.geometry_validation.status = 'confirmed';
  forced.geometry_validation.confirmed_by_user_id = '9f2a14c0-7a3e-4b2f-9d1a-900000000001';
  forced.geometry_validation.confirmed_at = '2026-12-11T10:30:00Z';
  assert.equal(validators.dss(forced), true);
  const violations = validateDssSemantics(forced, 'pilot');
  assert.ok(violations.some((v) => v.rule_id === 'SEM-07' && v.error_code === 'UNCONFIRMED_PRODUCTION_GEOMETRY'));
});

test('Phase 1 D-1: ErrorCode enum in schema and TypeScript union match 1:1 with new codes', () => {
  const commonSchema = readJson<{
    $defs: {
      ErrorCode: { enum: string[] };
      MvpPlannerSupportedRoomType: { enum: string[] };
    };
  }>('contracts/schemas/common.v1.schema.json');

  const schemaCodes = commonSchema.$defs.ErrorCode.enum;
  assert.ok(schemaCodes.includes('ASSET_INACTIVE'));
  assert.ok(schemaCodes.includes('ALTERNATIVE_NOT_APPROVED'));
  assert.equal(new Set(schemaCodes).size, schemaCodes.length);
  assert.deepEqual([...schemaCodes].sort(), [...ERROR_CODES].sort());

  assert.equal(isValidErrorCode('ASSET_INACTIVE'), true);
  assert.equal(isValidErrorCode('ALTERNATIVE_NOT_APPROVED'), true);
  assert.equal(isValidErrorCode('UNKNOWN_NONEXISTENT_ERROR_CODE'), false);
  assert.equal(isValidErrorCode('MATERIAL_NOT_COMMERCIAL_APPROVED'), false);

  const schemaMvpRooms = commonSchema.$defs.MvpPlannerSupportedRoomType.enum;
  assert.deepEqual([...schemaMvpRooms].sort(), [...MVP_PLANNER_SUPPORTED_ROOM_TYPES].sort());
});

test('Phase 1 D-4: ConfirmedDoorSwing forbids unknown hinge_side and swing_direction when confirmed=true', () => {
  const baseDss = readJson<DssDocument>(VALID_DSS_PATH);
  const baseManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  // Confirmed door with unknown hinge_side -> fails schema & semantics
  const dssUnknownHinge = deepClone(baseDss);
  dssUnknownHinge.doors[0].swing.hinge_side = 'unknown';
  assert.equal(validators.dss(dssUnknownHinge), false);
  assert.ok(validateDssSemantics(dssUnknownHinge, 'pilot').some((v) => v.rule_id === 'SEM-07'));

  const manifestUnknownHinge = deepClone(baseManifest);
  manifestUnknownHinge.architecture.openings[0].swing!.hinge_side = 'unknown';
  assert.equal(validators['scene-manifest'](manifestUnknownHinge), false);

  // Confirmed door with unknown swing_direction -> fails schema & semantics
  const dssUnknownSwing = deepClone(baseDss);
  dssUnknownSwing.doors[0].swing.swing_direction = 'unknown';
  assert.equal(validators.dss(dssUnknownSwing), false);
  assert.ok(validateDssSemantics(dssUnknownSwing, 'pilot').some((v) => v.rule_id === 'SEM-07'));

  // Confirmed sliding (none) and double (both) doors pass schema & semantics
  const dssSliding = deepClone(baseDss);
  dssSliding.doors[0].swing.swing_direction = 'sliding';
  dssSliding.doors[0].swing.hinge_side = 'none';
  dssSliding.doors[0].swing.swing_angle_deg = 0;
  assert.equal(validators.dss(dssSliding), true, formatAjvErrors(validators.dss.errors));
  assert.deepEqual(validateDssSemantics(dssSliding, 'pilot'), []);

  // Unconfirmed door may keep hinge_side=unknown & swing_direction=unknown
  const unconfirmedDss = deepClone(readJson<DssDocument>(UNCONFIRMED_DSS_PATH));
  const unconfirmedDoor = deepClone(baseDss.doors[0]);
  unconfirmedDoor.swing = {
    swing_direction: 'unknown',
    hinge_side: 'unknown',
    swing_angle_deg: 0,
    confirmed: false,
    value_source: 'default_preset',
    confirmed_by_user_id: null,
    confirmed_at: null,
    confirmation_event_id: null,
  };
  unconfirmedDoor.width_m.confirmed = false;
  unconfirmedDoor.width_m.confirmed_by_user_id = null;
  unconfirmedDoor.width_m.confirmed_at = null;
  unconfirmedDoor.width_m.confirmation_event_id = null;
  unconfirmedDoor.height_m.confirmed = false;
  unconfirmedDoor.height_m.confirmed_by_user_id = null;
  unconfirmedDoor.height_m.confirmed_at = null;
  unconfirmedDoor.height_m.confirmation_event_id = null;
  unconfirmedDoor.provenance.confirmation_status = 'unconfirmed';
  unconfirmedDss.doors.push(unconfirmedDoor);
  unconfirmedDss.geometry_validation.metrics.door_count = 1;
  assert.equal(validators.dss(unconfirmedDss), true, formatAjvErrors(validators.dss.errors));
});

test('Phase 1 D-5: DSS status=confirmed enforces explicit human_confirmed=true', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  assert.equal(validators.dss(validDss), true);

  const falseConfirmed = deepClone(validDss);
  falseConfirmed.geometry_validation.status = 'confirmed';
  falseConfirmed.geometry_validation.human_confirmed = false;
  assert.equal(validators.dss(falseConfirmed), false);

  const missingFlag = deepClone(validDss) as unknown as {
    geometry_validation: Record<string, unknown>;
  };
  delete missingFlag.geometry_validation.human_confirmed;
  assert.equal(validators.dss(missingFlag), false);

  const unconfirmedDss = readJson<DssDocument>(UNCONFIRMED_DSS_PATH);
  assert.equal(validators.dss(unconfirmedDss), true);
});

test('Phase 1 D-3 & D-6: DesignAlternative enforces INFEASIBLE, mandatory props, and non-MVP room rules', () => {
  const baseAlt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);

  // INFEASIBLE valid: rule_validation_passed=false and zero placements
  const infeasibleValid = deepClone(baseAlt);
  infeasibleValid.planner_room_status = 'INFEASIBLE';
  infeasibleValid.rule_validation_passed = false;
  infeasibleValid.placements = [];
  assert.equal(validators['design-alternative'](infeasibleValid), true, formatAjvErrors(validators['design-alternative'].errors));

  // INFEASIBLE invalid: rule_validation_passed=true
  const infeasiblePassedTrue = deepClone(infeasibleValid);
  infeasiblePassedTrue.rule_validation_passed = true;
  assert.equal(validators['design-alternative'](infeasiblePassedTrue), false);

  // INFEASIBLE invalid: non-empty placements
  const infeasibleNonEmpty = deepClone(infeasibleValid);
  infeasibleNonEmpty.placements = deepClone(baseAlt.placements);
  assert.equal(validators['design-alternative'](infeasibleNonEmpty), false);

  // Missing mandatory fields rejected
  const missingStatus = deepClone(baseAlt) as unknown as Record<string, unknown>;
  delete missingStatus.planner_room_status;
  assert.equal(validators['design-alternative'](missingStatus), false);

  const missingPlacements = deepClone(baseAlt) as unknown as Record<string, unknown>;
  delete missingPlacements.placements;
  assert.equal(validators['design-alternative'](missingPlacements), false);

  // Non-MVP room type requires NOT_SUPPORTED_IN_MVP and zero placements
  const kitchenPlanned = deepClone(baseAlt);
  kitchenPlanned.room_type = 'kitchen';
  kitchenPlanned.planner_room_status = 'PLANNED';
  assert.equal(validators['design-alternative'](kitchenPlanned), false);

  const kitchenInfeasible = deepClone(baseAlt);
  kitchenInfeasible.room_type = 'kitchen';
  kitchenInfeasible.planner_room_status = 'INFEASIBLE';
  kitchenInfeasible.rule_validation_passed = false;
  kitchenInfeasible.placements = [];
  assert.equal(validators['design-alternative'](kitchenInfeasible), false);

  const kitchenValid = deepClone(baseAlt);
  kitchenValid.room_type = 'kitchen';
  kitchenValid.planner_room_status = 'NOT_SUPPORTED_IN_MVP';
  kitchenValid.placements = [];
  assert.equal(validators['design-alternative'](kitchenValid), true, formatAjvErrors(validators['design-alternative'].errors));
});

test('Phase 1 D-2: AssetMetadata enforces 6 distinct passing gates and keeps inactive/unapproved semantics intact', () => {
  const catalog = readJson<{ assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const baseApproved = catalog.assets[0];

  assert.equal(validators['asset-metadata'](baseApproved), true, formatAjvErrors(validators['asset-metadata'].errors));

  // Fewer than 6 gates rejected
  const fiveGates = deepClone(baseApproved);
  fiveGates.approval_audit!.gates = fiveGates.approval_audit!.gates.slice(0, 5);
  assert.equal(validators['asset-metadata'](fiveGates), false);

  // Duplicate gate IDs (6 items with missing GATE_6) rejected
  const dupGates = deepClone(baseApproved);
  dupGates.approval_audit!.gates[5] = deepClone(dupGates.approval_audit!.gates[0]);
  assert.equal(validators['asset-metadata'](dupGates), false);

  // Failed gate with commercial_approved=true rejected
  const failedGateApproved = deepClone(baseApproved);
  failedGateApproved.approval_audit!.gates[2].passed = false;
  assert.equal(validators['asset-metadata'](failedGateApproved), false);

  // Failed gate with in_review & commercial_approved=false remains schema-valid for QA records
  const inReviewFailed = deepClone(baseApproved);
  inReviewFailed.validation_status = 'in_review';
  inReviewFailed.commercial_approved = false;
  inReviewFailed.approval_audit!.gates[2].passed = false;
  assert.equal(validators['asset-metadata'](inReviewFailed), true, formatAjvErrors(validators['asset-metadata'].errors));

  // Historical inactive asset remains schema-valid
  const historicalInactive = deepClone(baseApproved);
  historicalInactive.is_active = false;
  assert.equal(validators['asset-metadata'](historicalInactive), true, formatAjvErrors(validators['asset-metadata'].errors));
});

test('Phase 1 D-8: Negative and non-negative wall base_elevation_m pass structural schemas', () => {
  const dss = readJson<DssDocument>(VALID_DSS_PATH);
  const manifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  dss.floors[0].elevation_m = -3.0;
  dss.walls[0].base_elevation_m = -3.0;
  dss.walls[1].base_elevation_m = 0.0;
  dss.walls[2].base_elevation_m = 0.15;
  assert.equal(validators.dss(dss), true, formatAjvErrors(validators.dss.errors));

  manifest.architecture.floors[0].elevation_m = -3.0;
  manifest.architecture.walls[0].base_elevation_m = -3.0;
  manifest.architecture.walls[1].base_elevation_m = 0.0;
  manifest.architecture.walls[2].base_elevation_m = 0.15;
  assert.equal(validators['scene-manifest'](manifest), true, formatAjvErrors(validators['scene-manifest'].errors));
});

test('Phase 1 Polygon Rules: unique open vertices, modulo wrap-around, and no appended duplicate closing point', () => {
  const closedRect: Point2D[] = [
    [0, 0],
    [4, 0],
    [4, 3],
    [0, 3],
    [0, 0],
  ];
  const openRect: Point2D[] = [
    [0, 0],
    [4, 0],
    [4, 3],
    [0, 3],
  ];
  const snapshotLen = openRect.length;

  assert.equal(isClosedRingValid(closedRect, 0.25).valid, true);
  assert.deepEqual(extractOpenRingVertices(closedRect), openRect);
  assert.deepEqual(extractOpenRingVertices(openRect), openRect);

  // Modulo area/perimeter/intersection/PiP operate identically without appending a closing point
  assert.ok(Math.abs(polygonAreaShoelace(closedRect) - 12) <= 1e-9);
  assert.ok(Math.abs(polygonAreaShoelace(openRect) - 12) <= 1e-9);
  assert.ok(Math.abs(polygonPerimeter(closedRect) - 14) <= 1e-9);
  assert.ok(Math.abs(polygonPerimeter(openRect) - 14) <= 1e-9);
  assert.equal(hasSelfIntersection(openRect), false);
  assert.equal(pointInPolygon2D([2, 1.5], openRect), true);
  assert.equal(pointInPolygon2D([5, 1.5], openRect), false);
  assert.equal(openRect.length, snapshotLen);

  // Closed ring containing an internal duplicate vertex is rejected
  const dupInteriorVertexRing: Point2D[] = [
    [0, 0],
    [4, 0],
    [4, 3],
    [4, 3],
    [0, 3],
    [0, 0],
  ];
  const dupCheck = isClosedRingValid(dupInteriorVertexRing, 0.25);
  assert.equal(dupCheck.valid, false);
});

test('Phase 1 Context Signatures: invalid workerEnv throws and missing expectedJobContext fails closed outside dev', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const validManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  assert.throws(() => assertValidWorkerEnv('staging' as unknown as WorkerEnv));
  assert.throws(() => validateDssSemantics(validDss, 'staging' as unknown as WorkerEnv));

  const runtimeMissingCtx = {
    workerEnv: 'pilot',
  } as unknown as ManifestValidationContext;
  const violations = validateManifestSemantics(validManifest, runtimeMissingCtx);
  assert.ok(violations.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS'));
});
