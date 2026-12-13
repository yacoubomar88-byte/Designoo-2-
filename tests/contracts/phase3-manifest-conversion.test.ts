import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  canonicalizeJcs,
  convertDssToSceneManifest,
  getRepoRoot,
  sha256Hex,
  validateExpectedJobContext,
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
const VALID_DSS_PATH = 'fixtures/dss/valid_confirmed_apt_nasr_city.mock.json';
const VALID_ALT_PATH = 'fixtures/alternatives/valid_alternative_apt_nasr_city.mock.json';
const VALID_MANIFEST_PATH = 'fixtures/manifests/valid_manifest_apt_nasr_city.mock.json';
const VALID_CATALOG_PATH = 'fixtures/catalog/valid_assets_and_materials.mock.json';

function readJson<T>(relPath: string): T {
  return JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8')) as T;
}

function readRawBytes(relPath: string): Buffer {
  return fs.readFileSync(path.join(ROOT, relPath));
}

function deepClone<T>(obj: T): T {
  return JSON.parse(JSON.stringify(obj)) as T;
}

function loadProductionCleanFixtures(): {
  dss: DssDocument;
  dssSha: string;
  alt: DesignAlternativeDocument;
  altSha: string;
  manifest: SceneManifestDocument;
  assetRegistry: Record<string, AssetMetadataItem>;
  materialRegistry: Record<string, MaterialRegistryItem>;
} {
  const dss = readJson<DssDocument>(VALID_DSS_PATH);
  dss.source_metadata.parser_engine = 'ezdxf';
  dss.source_metadata.is_mock_fixture = false;
  for (const f of dss.floors) f.provenance.source = 'dxf_auto';
  for (const w of dss.walls) w.provenance.source = 'dxf_auto';
  for (const d of dss.doors) d.provenance.source = 'dxf_auto';
  for (const win of dss.windows) win.provenance.source = 'dxf_auto';
  for (const c of dss.columns) c.provenance.source = 'dxf_auto';
  for (const r of dss.rooms) r.provenance.source = 'dxf_auto';

  const alt = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  alt.is_mock_fixture = false;
  alt.strategy = 'balanced';

  const dssSha = sha256Hex(Buffer.from(canonicalizeJcs(dss), 'utf8'));
  alt.dss_sha256 = dssSha;
  const altSha = sha256Hex(Buffer.from(canonicalizeJcs(alt), 'utf8'));

  const baseManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const assetRegistry = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, a]));
  const materialRegistry = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));

  const manifest = convertDssToSceneManifest(dss, alt, {
    workerEnv: 'production',
    organization_id: baseManifest.job_context.organization_id,
    version_id: baseManifest.job_context.version_id,
    expectedJobContext: {
      ...baseManifest.job_context,
    },
    dss_sha256: dssSha,
    alternative_sha256: altSha,
    materials_library: baseManifest.materials_library,
    lighting: baseManifest.lighting,
    cameras: baseManifest.cameras,
    scene_settings: baseManifest.scene_settings,
    export_requirements: baseManifest.export_requirements,
    assetRegistry,
    materialRegistry,
  });

  return { dss, dssSha, alt, altSha, manifest, assetRegistry, materialRegistry };
}

test('Phase 3 ExpectedJobContext: validates shape, UUIDs, extra keys, and cross-artifact tenant bindings', () => {
  const f = loadProductionCleanFixtures();

  // Valid ExpectedJobContext passes cleanly
  assert.deepEqual(validateExpectedJobContext(f.manifest.job_context, { requirePresent: true }), []);

  // Optional in dev when undefined
  assert.deepEqual(validateExpectedJobContext(undefined, { requirePresent: false }), []);
  assert.ok(
    validateExpectedJobContext(undefined, { requirePresent: true }).some(
      (v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS',
    ),
  );

  // Unexpected extra key rejected (additionalProperties: false)
  const extraPropCtx = { ...f.manifest.job_context, tenant_override: 'evil' };
  const extraViolations = validateManifestSemantics(f.manifest, {
    workerEnv: 'production',
    expectedJobContext: extraPropCtx as unknown as ExpectedJobContext,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });
  assert.ok(extraViolations.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS'));

  // Malformed UUID rejected
  const badUuidCtx: ExpectedJobContext = { ...f.manifest.job_context, project_id: 'not-a-uuid' };
  assert.ok(
    validateExpectedJobContext(badUuidCtx, { requirePresent: true }).some(
      (v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS',
    ),
  );

  // Invalid dss_schema_version rejected
  const badVerCtx = { ...f.manifest.job_context, dss_schema_version: '2.0.0' };
  assert.ok(
    validateExpectedJobContext(badVerCtx, { requirePresent: true }).some(
      (v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS',
    ),
  );

  // Even in dev, supplied ExpectedJobContext mismatching manifest/DSS/alt fails closed
  const mismatchedOrgCtx: ExpectedJobContext = {
    ...f.manifest.job_context,
    organization_id: '00000000-0000-4000-8000-000000000999',
  };
  const devMismatch = validateManifestSemantics(f.manifest, {
    workerEnv: 'dev',
    expectedJobContext: mismatchedOrgCtx,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
  });
  assert.ok(devMismatch.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS'));

  // Authoritative DSS project_id mismatch with ExpectedJobContext fails closed
  const foreignDss = deepClone(f.dss);
  foreignDss.project_id = '00000000-0000-4000-8000-000000000777';
  const dssTenantViolations = validateManifestSemantics(f.manifest, {
    workerEnv: 'pilot',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: foreignDss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });
  assert.ok(dssTenantViolations.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS'));

  // Authoritative Alternative organization_id mismatch fails closed
  const foreignAlt = deepClone(f.alt);
  foreignAlt.organization_id = '00000000-0000-4000-8000-000000000888';
  const altTenantViolations = validateManifestSemantics(f.manifest, {
    workerEnv: 'production',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: foreignAlt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });
  assert.ok(altTenantViolations.some((v) => v.rule_id === 'SEM-14' && v.error_code === 'FORBIDDEN_TENANT_ACCESS'));
});

test('Phase 3 SEM-08: detects silent DSS-to-Manifest drift in geometry, elevation, units, source IDs, and manifest_id', () => {
  const f = loadProductionCleanFixtures();

  const ctx: ManifestValidationContext = {
    workerEnv: 'production',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  };
  assert.deepEqual(validateManifestSemantics(f.manifest, ctx), []);

  // Tamper wall start_xy slightly without removing wall ID
  const driftedWall = deepClone(f.manifest);
  driftedWall.architecture.walls[0].end_xy = [6.39, 0.0];
  assert.ok(
    validateManifestSemantics(driftedWall, ctx).some(
      (v) => v.rule_id === 'SEM-08' && v.error_code === 'MANIFEST_DSS_MISMATCH',
    ),
  );

  // Tamper manifest_id UUIDv5
  const tamperedId = deepClone(f.manifest);
  tamperedId.manifest_id = '11111111-1111-5111-8111-111111111111';
  assert.ok(
    validateManifestSemantics(tamperedId, ctx).some(
      (v) => v.rule_id === 'SEM-08' && v.error_code === 'MANIFEST_DSS_MISMATCH',
    ),
  );

  // Tamper opening original_confirmation_status
  const driftedOpeningStatus = deepClone(f.manifest);
  driftedOpeningStatus.architecture.openings[0].original_confirmation_status = 'unconfirmed';
  assert.ok(
    validateManifestSemantics(driftedOpeningStatus, ctx).some(
      (v) => v.rule_id === 'SEM-11' && v.error_code === 'MANIFEST_DSS_MISMATCH',
    ),
  );

  // Tamper units_snapshot scale factor
  const driftedUnits = deepClone(f.manifest);
  driftedUnits.provenance_trace.units_snapshot.scale_factor_to_meters = 0.001;
  assert.ok(
    validateManifestSemantics(driftedUnits, ctx).some(
      (v) => v.rule_id === 'SEM-08' && v.error_code === 'MANIFEST_DSS_MISMATCH',
    ),
  );
});

test('Phase 3 SEM-09 & D-8: enforces floor-relative camera Z bounds, negative elevations, hole exclusion, and missing floor rejection', () => {
  const f = loadProductionCleanFixtures();

  // Basement floor at -3.0m, upper floor at +3.2m
  f.dss.floors[0].elevation_m = -3.0;
  for (const w of f.dss.walls) w.base_elevation_m = -3.0;

  // Add a structural shaft hole inside room_living_01: [2.0, 1.0]..[2.6, 1.6]
  const room0 = f.dss.rooms[0];
  const hole: Point2D[] = [
    [2.0, 1.0],
    [2.6, 1.0],
    [2.6, 1.6],
    [2.0, 1.6],
    [2.0, 1.0],
  ];
  room0.boundary.hole_polygons_xy = [hole];
  room0.boundary.area_sqm = 28.52 - 0.36;
  room0.boundary.perimeter_m = 21.6 + 2.4;

  f.dssSha = sha256Hex(Buffer.from(canonicalizeJcs(f.dss), 'utf8'));
  f.alt.dss_sha256 = f.dssSha;
  f.altSha = sha256Hex(Buffer.from(canonicalizeJcs(f.alt), 'utf8'));

  const basementCams = deepClone(f.manifest.cameras);
  basementCams[0].position_xyz = [0.6, 0.6, -1.45]; // within [-2.7, -0.1]
  basementCams[1].position_xyz = [5.8, 4.2, -1.45];
  basementCams[2].position_xyz = [0.6, 5.5, -1.45];

  const basementManifest = convertDssToSceneManifest(f.dss, f.alt, {
    workerEnv: 'production',
    organization_id: f.manifest.job_context.organization_id,
    version_id: f.manifest.job_context.version_id,
    expectedJobContext: f.manifest.job_context,
    dss_sha256: f.dssSha,
    alternative_sha256: f.altSha,
    materials_library: f.manifest.materials_library,
    lighting: f.manifest.lighting,
    cameras: basementCams,
    scene_settings: f.manifest.scene_settings,
    export_requirements: f.manifest.export_requirements,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });

  // Negative elevation preserved losslessly in conversion and passes validation
  assert.equal(basementManifest.architecture.floors[0].elevation_m, -3.0);
  assert.equal(basementManifest.architecture.walls[0].base_elevation_m, -3.0);

  const validCtx: ManifestValidationContext = {
    workerEnv: 'production',
    expectedJobContext: basementManifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  };
  assert.deepEqual(validateManifestSemantics(basementManifest, validCtx), []);

  // Camera placed at global z = 1.55 inside -3.0m basement fails SEM-09
  const wrongGlobalZ = deepClone(basementManifest);
  wrongGlobalZ.cameras[0].position_xyz[2] = 1.55;
  assert.ok(
    validateManifestSemantics(wrongGlobalZ, validCtx).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );

  // Camera placed inside room hole [2.3, 1.3] fails SEM-09 even at valid relative Z
  const camInHole = deepClone(basementManifest);
  camInHole.cameras[0].position_xyz = [2.3, 1.3, -1.45];
  assert.ok(
    validateManifestSemantics(camInHole, validCtx).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );

  // Camera placed on hole boundary [2.0, 1.3] fails SEM-09
  const camOnHoleBoundary = deepClone(basementManifest);
  camOnHoleBoundary.cameras[0].position_xyz = [2.0, 1.3, -1.45];
  assert.ok(
    validateManifestSemantics(camOnHoleBoundary, validCtx).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );

  // Missing host floor / missing floor elevation never falls back to 0 and rejects camera cleanly
  const missingFloor = deepClone(basementManifest);
  missingFloor.architecture.floors[0].elevation_m = Number.NaN;
  assert.ok(
    validateManifestSemantics(missingFloor, validCtx).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );

  // Wall below negative floor elevation (-3.05 < -3.0) fails SEM-04
  const wallBelowFloor = deepClone(basementManifest);
  wallBelowFloor.architecture.walls[0].base_elevation_m = -3.05;
  assert.ok(
    validateManifestSemantics(wallBelowFloor, validCtx).some(
      (v) => v.rule_id === 'SEM-04' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );
});

test('Phase 3 SEM-10 Registry Precedence: ASSET_REGISTRY_UNREACHABLE > ASSET_NOT_FOUND > ASSET_INACTIVE > ASSET_NOT_COMMERCIAL_APPROVED', () => {
  const f = loadProductionCleanFixtures();

  // 1) Missing assetRegistry or materialRegistry fails closed outside dev with ASSET_REGISTRY_UNREACHABLE
  const missingRegViolations = validateManifestSemantics(f.manifest, {
    workerEnv: 'pilot',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
  });
  assert.ok(
    missingRegViolations.some((v) => v.rule_id === 'SEM-10' && v.error_code === 'ASSET_REGISTRY_UNREACHABLE'),
  );

  // 2) Missing asset ID -> ASSET_NOT_FOUND
  const emptyAssets = validateManifestSemantics(f.manifest, {
    workerEnv: 'production',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: {},
    materialRegistry: f.materialRegistry,
  });
  assert.ok(emptyAssets.some((v) => v.error_code === 'ASSET_NOT_FOUND'));

  // 3) Inactive commercial asset (is_active=false, commercial_approved=true) -> ASSET_INACTIVE in pilot & production
  const inactiveApprovedRegistry = deepClone(f.assetRegistry);
  inactiveApprovedRegistry[f.manifest.assets_manifest[0].asset_id].is_active = false;
  for (const env of ['pilot', 'production'] as const) {
    const res = validateManifestSemantics(f.manifest, {
      workerEnv: env,
      expectedJobContext: f.manifest.job_context,
      authoritativeDss: f.dss,
      authoritativeDssSha256: f.dssSha,
      authoritativeAlternative: f.alt,
      authoritativeAlternativeSha256: f.altSha,
      assetRegistry: inactiveApprovedRegistry,
      materialRegistry: f.materialRegistry,
    });
    assert.ok(res.some((v) => v.rule_id === 'SEM-10' && v.error_code === 'ASSET_INACTIVE'));
    assert.equal(
      res.some((v) => v.error_code === 'ASSET_NOT_COMMERCIAL_APPROVED'),
      false,
    );
  }

  // 4) Precedence: inactive + unapproved asset emits ASSET_INACTIVE before ASSET_NOT_COMMERCIAL_APPROVED
  const inactiveAndUnapproved = deepClone(inactiveApprovedRegistry);
  inactiveAndUnapproved[f.manifest.assets_manifest[0].asset_id].commercial_approved = false;
  const bothViolations = validateManifestSemantics(f.manifest, {
    workerEnv: 'production',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: inactiveAndUnapproved,
    materialRegistry: f.materialRegistry,
  });
  assert.ok(bothViolations.some((v) => v.error_code === 'ASSET_INACTIVE'));
  assert.equal(
    bothViolations.some((v) => v.error_code === 'ASSET_NOT_COMMERCIAL_APPROVED'),
    false,
  );

  // 5) Active unapproved asset in pilot/production -> ASSET_NOT_COMMERCIAL_APPROVED; dev allows placeholder
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const devPlaceholder = catalog.assets[1];
  const placeholderAlt = deepClone(f.alt);
  placeholderAlt.placements[0].asset_id = devPlaceholder.asset_id;
  placeholderAlt.placements[0].sku = devPlaceholder.sku;
  placeholderAlt.placements[0].asset_storage_key = devPlaceholder.files.glb.storage_key;
  const placeholderAltSha = sha256Hex(Buffer.from(canonicalizeJcs(placeholderAlt), 'utf8'));

  const placeholderManifest = convertDssToSceneManifest(f.dss, placeholderAlt, {
    workerEnv: 'dev',
    organization_id: f.manifest.job_context.organization_id,
    version_id: f.manifest.job_context.version_id,
    dss_sha256: f.dssSha,
    alternative_sha256: placeholderAltSha,
    materials_library: f.manifest.materials_library,
    lighting: f.manifest.lighting,
    cameras: f.manifest.cameras,
    scene_settings: f.manifest.scene_settings,
    export_requirements: f.manifest.export_requirements,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });
  assert.deepEqual(
    validateManifestSemantics(placeholderManifest, {
      workerEnv: 'dev',
      expectedJobContext: placeholderManifest.job_context,
      authoritativeDss: f.dss,
      authoritativeDssSha256: f.dssSha,
      authoritativeAlternative: placeholderAlt,
      authoritativeAlternativeSha256: placeholderAltSha,
      assetRegistry: f.assetRegistry,
      materialRegistry: f.materialRegistry,
    }),
    [],
  );

  const pilotPlaceholder = validateManifestSemantics(placeholderManifest, {
    workerEnv: 'pilot',
    expectedJobContext: placeholderManifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: placeholderAlt,
    authoritativeAlternativeSha256: placeholderAltSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  });
  assert.ok(pilotPlaceholder.some((v) => v.rule_id === 'SEM-10' && v.error_code === 'ASSET_NOT_COMMERCIAL_APPROVED'));
});

test('Phase 3 SEM-15 Alternative Approval: dev permits draft, pilot/production require approved, rejected fails everywhere', () => {
  const f = loadProductionCleanFixtures();

  const makeCtx = (env: WorkerEnv, alt: DesignAlternativeDocument): ManifestValidationContext =>
    env === 'dev'
      ? {
          workerEnv: 'dev',
          expectedJobContext: f.manifest.job_context,
          authoritativeDss: f.dss,
          authoritativeDssSha256: f.dssSha,
          authoritativeAlternative: alt,
          authoritativeAlternativeSha256: f.altSha,
          assetRegistry: f.assetRegistry,
          materialRegistry: f.materialRegistry,
        }
      : {
          workerEnv: env,
          expectedJobContext: f.manifest.job_context,
          authoritativeDss: f.dss,
          authoritativeDssSha256: f.dssSha,
          authoritativeAlternative: alt,
          authoritativeAlternativeSha256: f.altSha,
          assetRegistry: f.assetRegistry,
          materialRegistry: f.materialRegistry,
        };

  // Draft allowed in dev, rejected in pilot and production
  const draftAlt = deepClone(f.alt);
  draftAlt.approval_status = 'draft';
  assert.deepEqual(validateManifestSemantics(f.manifest, makeCtx('dev', draftAlt)), []);
  assert.ok(
    validateManifestSemantics(f.manifest, makeCtx('pilot', draftAlt)).some(
      (v) => v.rule_id === 'SEM-15' && v.error_code === 'ALTERNATIVE_NOT_APPROVED',
    ),
  );
  assert.ok(
    validateManifestSemantics(f.manifest, makeCtx('production', draftAlt)).some(
      (v) => v.rule_id === 'SEM-15' && v.error_code === 'ALTERNATIVE_NOT_APPROVED',
    ),
  );

  // Rejected forbidden in ALL environments (dev, pilot, production)
  const rejectedAlt = deepClone(f.alt);
  rejectedAlt.approval_status = 'rejected';
  for (const env of ['dev', 'pilot', 'production'] as const) {
    assert.ok(
      validateManifestSemantics(f.manifest, makeCtx(env, rejectedAlt)).some(
        (v) => v.rule_id === 'SEM-15' && v.error_code === 'ALTERNATIVE_NOT_APPROVED',
      ),
    );
  }

  // INFEASIBLE alternative cannot pass SEM-15
  const infeasibleAlt = deepClone(f.alt);
  infeasibleAlt.planner_room_status = 'INFEASIBLE';
  infeasibleAlt.rule_validation_passed = false;
  infeasibleAlt.placements = [];
  const infeasibleViolations = validateManifestSemantics(f.manifest, makeCtx('pilot', infeasibleAlt));
  assert.ok(
    infeasibleViolations.some(
      (v) => v.rule_id === 'SEM-15' && v.error_code === 'LAYOUT_RULE_VALIDATION_FAILED',
    ),
  );

  // Room ID mismatch between alternative and DSS/Manifest room fails SEM-15
  const wrongRoomAlt = deepClone(f.alt);
  wrongRoomAlt.room_id = 'room_corridor_01';
  wrongRoomAlt.placements[0].room_id = 'room_corridor_01';
  const wrongRoomViolations = validateManifestSemantics(f.manifest, makeCtx('pilot', wrongRoomAlt));
  assert.ok(
    wrongRoomViolations.some((v) => v.rule_id === 'SEM-15' && v.error_code === 'LAYOUT_INTEGRITY_MISMATCH'),
  );
});

test('Phase 3 SEM-02/SEM-03/SEM-06 on Manifest: reuses DSS placement & corner clustering + rejects duplicate IDs', () => {
  const f = loadProductionCleanFixtures();
  const ctx: ManifestValidationContext = {
    workerEnv: 'production',
    expectedJobContext: f.manifest.job_context,
    authoritativeDss: f.dss,
    authoritativeDssSha256: f.dssSha,
    authoritativeAlternative: f.alt,
    authoritativeAlternativeSha256: f.altSha,
    assetRegistry: f.assetRegistry,
    materialRegistry: f.materialRegistry,
  };

  // Opening center_xy 0.03m perpendicular off centerline on 0.25m wall -> SEM-03 failure
  // (Old inline check used thickness/2 + 0.02 = 0.145m and passed this erroneously)
  const offCenterManifest = deepClone(f.manifest);
  offCenterManifest.architecture.openings[1].center_xy = [3.2, 0.03];
  assert.ok(
    validateManifestSemantics(offCenterManifest, ctx).some(
      (v) => v.rule_id === 'SEM-03' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );

  // Corner Z-disjoint walls on same floor in manifest trigger NON_MANIFOLD_WALL_BOOLEAN (SEM-02)
  const zDisjointManifest = deepClone(f.manifest);
  zDisjointManifest.architecture.walls[1].base_elevation_m = 3.0;
  assert.ok(
    validateManifestSemantics(zDisjointManifest, ctx).some(
      (v) => v.rule_id === 'SEM-02' && v.error_code === 'NON_MANIFOLD_WALL_BOOLEAN',
    ),
  );

  // Duplicate camera_id or light_id triggers REFERENTIAL_INTEGRITY_ERROR
  const dupLightManifest = deepClone(f.manifest);
  dupLightManifest.lighting.interior_lights.push(deepClone(dupLightManifest.lighting.interior_lights[0]));
  assert.ok(
    validateManifestSemantics(dupLightManifest, ctx).some(
      (v) => v.error_code === 'REFERENTIAL_INTEGRITY_ERROR',
    ),
  );
});

test('Phase 3 Conversion Hardening: rejects invalid inputs/context/approvals, preserves immutability & determinism', () => {
  const dssRaw = readJson<DssDocument>(VALID_DSS_PATH);
  const dssSha = sha256Hex(readRawBytes(VALID_DSS_PATH));
  const altRaw = readJson<DesignAlternativeDocument>(VALID_ALT_PATH);
  const altSha = sha256Hex(readRawBytes(VALID_ALT_PATH));
  const baseManifest = readJson<SceneManifestDocument>(VALID_MANIFEST_PATH);

  const dssSnap = JSON.stringify(dssRaw);
  const altSnap = JSON.stringify(altRaw);

  const baseOpts = {
    workerEnv: 'pilot' as const,
    organization_id: baseManifest.job_context.organization_id,
    version_id: baseManifest.job_context.version_id,
    dss_sha256: dssSha,
    alternative_sha256: altSha,
    materials_library: baseManifest.materials_library,
    lighting: baseManifest.lighting,
    cameras: baseManifest.cameras,
    scene_settings: baseManifest.scene_settings,
    export_requirements: baseManifest.export_requirements,
  };

  // Run conversion and verify deterministic identical JSON and zero input mutation
  const outA = convertDssToSceneManifest(dssRaw, altRaw, baseOpts);
  const outB = convertDssToSceneManifest(dssRaw, altRaw, baseOpts);
  assert.equal(canonicalizeJcs(outA), canonicalizeJcs(outB));
  assert.equal(JSON.stringify(dssRaw), dssSnap);
  assert.equal(JSON.stringify(altRaw), altSnap);

  // Output mutations must not affect original DSS/Alternative inputs
  outA.architecture.walls[0].base_elevation_m = 9.99;
  outA.assets_manifest[0].transform.position_xyz[0] = 99.0;
  assert.equal(dssRaw.walls[0].base_elevation_m, 0.0);
  assert.equal(altRaw.placements[0].transform.position_xyz[0], 2.8);

  // Reject mismatched expectedJobContext
  assert.throws(
    () =>
      convertDssToSceneManifest(dssRaw, altRaw, {
        ...baseOpts,
        expectedJobContext: {
          ...baseManifest.job_context,
          dss_id: '00000000-0000-4000-8000-000000000123',
        },
      }),
    /FORBIDDEN_TENANT_ACCESS/,
  );

  // Reject draft alternative in pilot conversion, allow in dev
  const draftAlt = deepClone(altRaw);
  draftAlt.approval_status = 'draft';
  assert.throws(
    () => convertDssToSceneManifest(dssRaw, draftAlt, baseOpts),
    /ALTERNATIVE_NOT_APPROVED/,
  );
  const devConverted = convertDssToSceneManifest(dssRaw, draftAlt, {
    ...baseOpts,
    workerEnv: 'dev',
  });
  assert.equal(devConverted.job_context.alternative_id, draftAlt.alternative_id);

  // Reject rejected alternative even in dev
  const rejectedAlt = deepClone(altRaw);
  rejectedAlt.approval_status = 'rejected';
  assert.throws(
    () => convertDssToSceneManifest(dssRaw, rejectedAlt, { ...baseOpts, workerEnv: 'dev' }),
    /ALTERNATIVE_NOT_APPROVED/,
  );

  // Reject mock fixture conversion in production
  assert.throws(
    () => convertDssToSceneManifest(dssRaw, altRaw, { ...baseOpts, workerEnv: 'production' }),
    /MOCK_INPUT_FORBIDDEN_IN_PROD/,
  );

  // Reject missing default material key in materials_library
  assert.throws(
    () =>
      convertDssToSceneManifest(dssRaw, altRaw, {
        ...baseOpts,
        default_materials: {
          wall: 'mat_nonexistent',
          floor: 'mat_wood_oak_floor',
          ceiling: 'mat_plaster_warm_white',
          frame: 'mat_walnut_frame',
          column: 'mat_plaster_warm_white',
        },
      }),
    /MATERIAL_NOT_FOUND/,
  );

  // Reject camera outside room during conversion (e.g., global Z outside floor bounds)
  const badCams = deepClone(baseManifest.cameras);
  badCams[0].position_xyz[2] = 2.98;
  assert.throws(
    () => convertDssToSceneManifest(dssRaw, altRaw, { ...baseOpts, cameras: badCams }),
    /CAMERA_OUTSIDE_ROOM/,
  );

  // Reject inactive asset when assetRegistry + materialRegistry provided
  const catalog = readJson<{ materials: MaterialRegistryItem[]; assets: AssetMetadataItem[] }>(VALID_CATALOG_PATH);
  const inactiveAssetReg = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, deepClone(a)]));
  inactiveAssetReg[altRaw.placements[0].asset_id].is_active = false;
  const matReg = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));
  assert.throws(
    () =>
      convertDssToSceneManifest(dssRaw, altRaw, {
        ...baseOpts,
        assetRegistry: inactiveAssetReg,
        materialRegistry: matReg,
      }),
    /ASSET_INACTIVE/,
  );
});
