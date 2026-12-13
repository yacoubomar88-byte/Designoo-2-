import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ERROR_CODES,
  canonicalizeJcs,
  clusterDssWallCorners,
  clusterWallEndpoints,
  computeWallCornerCap,
  convertDssToSceneManifest,
  createContractValidators,
  deriveManifestId,
  formatAjvErrors,
  sha256Hex,
  uuidv5,
  DESIGNOO_UUIDV5_NAMESPACE,
  validateDssOpeningPlacement,
  validateDssSemantics,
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
import {
  applyMutationOps,
  deepClone,
  loadValidCatalogRegistries,
  loadValidScenarioBundle,
  makeManifestValidationContext,
  readFixtureJson,
  readFixtureRawBytes,
  type AssetApprovalInvalidCase,
  type ExpectedContextInvalidCase,
  type SemanticInvalidCase,
  type StructuralInvalidCase,
} from './phase4-fixture-helpers';

const { validators } = createContractValidators();

const SCENARIO_NAMES = [
  'studio_simple_m',
  'apartment_multiroom_mm',
  'duplex_multifloor_negative_elev',
  'tolerance_boundaries',
] as const;

function reverseCopy<T>(items: readonly T[]): T[] {
  return [...items].reverse();
}

function rotateCopy<T>(items: readonly T[], shift: number): T[] {
  if (items.length === 0) return [];
  const k = ((shift % items.length) + items.length) % items.length;
  return [...items.slice(k), ...items.slice(0, k)];
}

function buildContextFromCase(
  baseName: string,
  env: WorkerEnv,
  overrides?: {
    omitAssetRegistry?: boolean;
    omitMaterialRegistry?: boolean;
    clearAssetRegistry?: boolean;
    omitExpectedContext?: boolean;
    expectedJobContext?: ExpectedJobContext;
    authoritativeDss?: DssDocument;
    authoritativeAlternative?: DesignAlternativeDocument;
    assetRegistry?: Record<string, AssetMetadataItem>;
    materialRegistry?: Record<string, MaterialRegistryItem>;
  },
): ManifestValidationContext {
  const bundle = loadValidScenarioBundle(baseName);
  const baseCtx = makeManifestValidationContext(bundle, env);

  const assetRegistry = overrides?.omitAssetRegistry
    ? undefined
    : overrides?.clearAssetRegistry
      ? {}
      : (overrides?.assetRegistry ?? baseCtx.assetRegistry);

  const materialRegistry = overrides?.omitMaterialRegistry
    ? undefined
    : (overrides?.materialRegistry ?? baseCtx.materialRegistry);

  const authoritativeDss = overrides?.authoritativeDss ?? bundle.dss;
  const authoritativeAlternative = overrides?.authoritativeAlternative ?? bundle.alternative;

  const shared = {
    authoritativeDss,
    authoritativeDssSha256: bundle.dssSha256,
    authoritativeAlternative,
    authoritativeAlternativeSha256: bundle.alternativeSha256,
    ...(assetRegistry !== undefined ? { assetRegistry } : {}),
    ...(materialRegistry !== undefined ? { materialRegistry } : {}),
  };

  if (env === 'dev') {
    return {
      workerEnv: 'dev',
      ...(overrides?.omitExpectedContext
        ? {}
        : { expectedJobContext: overrides?.expectedJobContext ?? bundle.expectedJobContext }),
      ...shared,
    };
  }

  return {
    workerEnv: env,
    expectedJobContext: overrides?.omitExpectedContext
      ? (undefined as unknown as ExpectedJobContext)
      : (overrides?.expectedJobContext ?? bundle.expectedJobContext),
    ...shared,
  };
}

// ============================================================================
// A. VALID FIXTURE & BUNDLE INTEGRITY
// ============================================================================

test('Phase 4A: Valid catalog registry materials and 6-gate commercial assets pass schemas', () => {
  const { catalog } = loadValidCatalogRegistries();
  assert.equal(catalog.materials.length, 5);
  assert.equal(catalog.assets.length, 3);

  for (const mat of catalog.materials) {
    assert.equal(
      validators['material-registry'](mat),
      true,
      `Material ${mat.material_code} failed schema: ${formatAjvErrors(validators['material-registry'].errors)}`,
    );
    assert.equal(mat.validation_status, 'approved');
    assert.equal(mat.commercial_approved, true);
  }

  for (const asset of catalog.assets) {
    assert.equal(
      validators['asset-metadata'](asset),
      true,
      `Asset ${asset.sku} failed schema: ${formatAjvErrors(validators['asset-metadata'].errors)}`,
    );
    assert.equal(asset.is_active, true);
    assert.equal(asset.commercial_approved, true);
    assert.equal(asset.approval_audit?.gates.length, 6);
  }
});

test('Phase 4A: All 4 valid multi-scenario bundles pass Schemas, DSS Semantics, Clustering, Conversion, and Manifest Semantics in dev/pilot/production', () => {
  for (const name of SCENARIO_NAMES) {
    const bundle = loadValidScenarioBundle(name);

    // 1. Structural JSON Schema validation
    assert.equal(
      validators.dss(bundle.dss),
      true,
      `${name}/dss.json schema errors: ${formatAjvErrors(validators.dss.errors)}`,
    );
    assert.equal(
      validators['design-alternative'](bundle.alternative),
      true,
      `${name}/alternative.json schema errors: ${formatAjvErrors(validators['design-alternative'].errors)}`,
    );
    assert.equal(
      validators['scene-manifest'](bundle.manifest),
      true,
      `${name}/manifest.json schema errors: ${formatAjvErrors(validators['scene-manifest'].errors)}`,
    );

    // 2. Cryptographic disk SHA-256 and UUIDv5 parity
    assert.equal(bundle.alternative.dss_sha256, bundle.dssSha256, `${name} alt dss_sha256 mismatch`);
    assert.equal(bundle.manifest.provenance_trace.dss_sha256, bundle.dssSha256, `${name} manifest dss_sha256 mismatch`);
    assert.equal(
      bundle.manifest.provenance_trace.alternative_sha256,
      bundle.alternativeSha256,
      `${name} manifest alternative_sha256 mismatch`,
    );
    assert.equal(
      bundle.manifest.manifest_id,
      deriveManifestId(
        bundle.expectedJobContext.project_id,
        bundle.expectedJobContext.version_id,
        bundle.expectedJobContext.alternative_id,
        bundle.dssSha256,
        bundle.alternativeSha256,
      ),
      `${name} manifest_id UUIDv5 mismatch`,
    );

    // 3. ExpectedJobContext validation
    assert.deepEqual(
      validateExpectedJobContext(bundle.expectedJobContext, { requirePresent: true }),
      [],
      `${name} ExpectedJobContext invalid`,
    );

    // 4. Deterministic corner clustering
    const clustering = clusterDssWallCorners(bundle.dss);
    assert.deepEqual(clustering.violations, [], `${name} clustering violations`);
    assert.ok(clustering.clusters.every((c) => c.is_manifold), `${name} non-manifold cluster`);

    // 5. All three worker environments: DSS, Manifest, and live conversion parity
    const envs: WorkerEnv[] = ['dev', 'pilot', 'production'];
    for (const workerEnv of envs) {
      assert.deepEqual(
        validateDssSemantics(bundle.dss, workerEnv),
        [],
        `${name} DSS semantic errors (${workerEnv})`,
      );
      assert.deepEqual(
        validateManifestSemantics(bundle.manifest, makeManifestValidationContext(bundle, workerEnv)),
        [],
        `${name} Manifest semantic errors (${workerEnv})`,
      );

      const converted = convertDssToSceneManifest(bundle.dss, bundle.alternative, {
        workerEnv,
        organization_id: bundle.expectedJobContext.organization_id,
        version_id: bundle.expectedJobContext.version_id,
        dss_sha256: bundle.dssSha256,
        alternative_sha256: bundle.alternativeSha256,
        expectedJobContext: bundle.expectedJobContext,
        materials_library: bundle.manifest.materials_library,
        lighting: bundle.manifest.lighting,
        cameras: bundle.manifest.cameras,
        scene_settings: bundle.manifest.scene_settings,
        export_requirements: bundle.manifest.export_requirements,
        assetRegistry: bundle.assetRegistry,
        materialRegistry: bundle.materialRegistry,
      });

      assert.equal(
        canonicalizeJcs(converted),
        canonicalizeJcs(bundle.manifest),
        `${name} converted manifest drifted from disk manifest.json (${workerEnv})`,
      );
    }
  }
});

test('Phase 4A: Tolerance-boundary variant artifacts (D-3 INFEASIBLE, D-6 unsupported corridor, dev draft/1-camera)', () => {
  const bundle = loadValidScenarioBundle('tolerance_boundaries');

  const infeasibleAlt = readFixtureJson<DesignAlternativeDocument>(
    'tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json',
  );
  assert.equal(validators['design-alternative'](infeasibleAlt), true);
  assert.throws(
    () =>
      convertDssToSceneManifest(bundle.dss, infeasibleAlt, {
        workerEnv: 'production',
        organization_id: bundle.expectedJobContext.organization_id,
        version_id: bundle.expectedJobContext.version_id,
        dss_sha256: bundle.dssSha256,
        alternative_sha256: sha256Hex(
          readFixtureRawBytes('tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json'),
        ),
        expectedJobContext: {
          ...bundle.expectedJobContext,
          alternative_id: infeasibleAlt.alternative_id,
        },
        materials_library: bundle.manifest.materials_library,
        lighting: bundle.manifest.lighting,
        cameras: bundle.manifest.cameras,
        scene_settings: bundle.manifest.scene_settings,
        export_requirements: bundle.manifest.export_requirements,
        assetRegistry: bundle.assetRegistry,
        materialRegistry: bundle.materialRegistry,
      }),
    /LAYOUT_RULE_VALIDATION_FAILED/,
  );

  const unsupportedAlt = readFixtureJson<DesignAlternativeDocument>(
    'tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json',
  );
  assert.equal(validators['design-alternative'](unsupportedAlt), true);
  assert.throws(
    () =>
      convertDssToSceneManifest(bundle.dss, unsupportedAlt, {
        workerEnv: 'production',
        organization_id: bundle.expectedJobContext.organization_id,
        version_id: bundle.expectedJobContext.version_id,
        dss_sha256: bundle.dssSha256,
        alternative_sha256: sha256Hex(
          readFixtureRawBytes('tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json'),
        ),
        expectedJobContext: {
          ...bundle.expectedJobContext,
          alternative_id: unsupportedAlt.alternative_id,
        },
        materials_library: bundle.manifest.materials_library,
        lighting: bundle.manifest.lighting,
        cameras: bundle.manifest.cameras,
        scene_settings: bundle.manifest.scene_settings,
        export_requirements: bundle.manifest.export_requirements,
        assetRegistry: bundle.assetRegistry,
        materialRegistry: bundle.materialRegistry,
      }),
    /LAYOUT_INTEGRITY_MISMATCH/,
  );

  const draftAltBytes = readFixtureRawBytes('tests/fixtures/valid/tolerance_boundaries/alternative_draft.json');
  const draftAlt = JSON.parse(draftAltBytes.toString('utf8')) as DesignAlternativeDocument;
  const draftAltSha = sha256Hex(draftAltBytes);
  const devMinimalManifest = readFixtureJson<SceneManifestDocument>(
    'tests/fixtures/valid/tolerance_boundaries/manifest_dev_minimal.json',
  );

  assert.equal(validators['design-alternative'](draftAlt), true);
  assert.equal(validators['scene-manifest'](devMinimalManifest), true);
  assert.equal(devMinimalManifest.cameras.length, 1);

  const devCtx: ManifestValidationContext = {
    workerEnv: 'dev',
    expectedJobContext: devMinimalManifest.job_context,
    authoritativeDss: bundle.dss,
    authoritativeDssSha256: bundle.dssSha256,
    authoritativeAlternative: draftAlt,
    authoritativeAlternativeSha256: draftAltSha,
    assetRegistry: bundle.assetRegistry,
    materialRegistry: bundle.materialRegistry,
  };
  assert.deepEqual(validateManifestSemantics(devMinimalManifest, devCtx), []);

  const pilotCtx: ManifestValidationContext = {
    ...devCtx,
    workerEnv: 'pilot',
    expectedJobContext: devMinimalManifest.job_context,
  };
  const pilotViolations = validateManifestSemantics(devMinimalManifest, pilotCtx);
  assert.ok(pilotViolations.some((v) => v.error_code === 'ALTERNATIVE_NOT_APPROVED'));
  assert.ok(pilotViolations.some((v) => v.error_code === 'CAMERA_LIMIT_EXCEEDED'));
});

// ============================================================================
// A2. INVALID FIXTURE CATALOG RUNNERS
// ============================================================================

test('Phase 4A2: All structural JSON Schema invalid cases fail schema validation', () => {
  const { catalog } = loadValidCatalogRegistries();
  const doc = readFixtureJson<{ cases: StructuralInvalidCase[] }>(
    'tests/fixtures/invalid/structural_schema_cases.json',
  );
  assert.equal(doc.cases.length, 16);

  const resolveBase = (source: string): unknown => {
    if (source === 'valid:catalog:asset_0') return catalog.assets[0];
    if (source === 'valid:catalog:material_0') return catalog.materials[0];
    if (source === 'valid:tolerance_boundaries:alternative_infeasible') {
      return readFixtureJson('tests/fixtures/valid/tolerance_boundaries/alternative_infeasible.json');
    }
    if (source === 'valid:tolerance_boundaries:alternative_unsupported_corridor') {
      return readFixtureJson('tests/fixtures/valid/tolerance_boundaries/alternative_unsupported_corridor.json');
    }
    const parts = source.split(':');
    if (parts[0] !== 'valid' || parts.length !== 3) {
      throw new Error(`Unsupported base_source: ${source}`);
    }
    const bundle = loadValidScenarioBundle(parts[1]);
    if (parts[2] === 'dss') return bundle.dss;
    if (parts[2] === 'manifest') return bundle.manifest;
    if (parts[2] === 'alternative') return bundle.alternative;
    throw new Error(`Unsupported base_source kind: ${source}`);
  };

  for (const tc of doc.cases) {
    const mutated = applyMutationOps(resolveBase(tc.base_source), tc.ops);
    const validateFn = validators[tc.schema_key];
    const ok = validateFn(mutated);
    assert.equal(ok, tc.expected_valid, `${tc.case_id} (${tc.description}) unexpectedly passed schema validation`);
  }
});

test('Phase 4A2: All DSS semantic invalid cases fail with exact rule_id and error_code', () => {
  const doc = readFixtureJson<{ cases: SemanticInvalidCase[] }>('tests/fixtures/invalid/dss_semantic_cases.json');
  assert.equal(doc.cases.length, 19);

  for (const tc of doc.cases) {
    const bundle = loadValidScenarioBundle(tc.base_bundle);
    const mutatedDss = applyMutationOps(bundle.dss, tc.ops);
    const violations = validateDssSemantics(mutatedDss, tc.worker_env);
    assert.ok(
      violations.some((v) => v.rule_id === tc.expected.rule_id && v.error_code === tc.expected.error_code),
      `${tc.case_id} expected ${tc.expected.rule_id}/${tc.expected.error_code}, got: ${JSON.stringify(violations)}`,
    );
  }
});

test('Phase 4A2: All Manifest semantic invalid cases fail with exact rule_id and error_code', () => {
  const doc = readFixtureJson<{ cases: SemanticInvalidCase[] }>(
    'tests/fixtures/invalid/manifest_semantic_cases.json',
  );
  assert.equal(doc.cases.length, 15);

  for (const tc of doc.cases) {
    const bundle = loadValidScenarioBundle(tc.base_bundle);
    const mutatedManifest = applyMutationOps(bundle.manifest, tc.ops);
    const violations = validateManifestSemantics(
      mutatedManifest,
      makeManifestValidationContext(bundle, tc.worker_env),
    );
    assert.ok(
      violations.some((v) => v.rule_id === tc.expected.rule_id && v.error_code === tc.expected.error_code),
      `${tc.case_id} expected ${tc.expected.rule_id}/${tc.expected.error_code}, got: ${JSON.stringify(violations)}`,
    );
  }
});

test('Phase 4A2: All asset activity, commercial approval, and alternative approval invalid cases verify exact codes & precedence', () => {
  const doc = readFixtureJson<{ cases: AssetApprovalInvalidCase[] }>(
    'tests/fixtures/invalid/asset_and_approval_cases.json',
  );
  assert.equal(doc.cases.length, 13);

  for (const tc of doc.cases) {
    const bundle = loadValidScenarioBundle(tc.base_bundle);
    const manifest = tc.manifest_ops ? applyMutationOps(bundle.manifest, tc.manifest_ops) : deepClone(bundle.manifest);
    const alt = tc.alt_ops ? applyMutationOps(bundle.alternative, tc.alt_ops) : deepClone(bundle.alternative);

    const assetRegistry = deepClone(bundle.assetRegistry);
    if (tc.registry_asset_ops) {
      for (const rop of tc.registry_asset_ops) {
        const current = assetRegistry[rop.asset_id];
        assert.ok(current, `${tc.case_id}: missing asset ${rop.asset_id}`);
        assetRegistry[rop.asset_id] = applyMutationOps(current, [
          { path: rop.path, value: rop.value, delete: rop.delete },
        ]);
      }
    }

    const materialRegistry = deepClone(bundle.materialRegistry);
    if (tc.registry_material_ops) {
      for (const mop of tc.registry_material_ops) {
        const current = materialRegistry[mop.registry_material_id];
        assert.ok(current, `${tc.case_id}: missing material ${mop.registry_material_id}`);
        materialRegistry[mop.registry_material_id] = applyMutationOps(current, [
          { path: mop.path, value: mop.value, delete: mop.delete },
        ]);
      }
    }

    const ctx = buildContextFromCase(tc.base_bundle, tc.worker_env, {
      omitAssetRegistry: tc.omit_asset_registry,
      omitMaterialRegistry: tc.omit_material_registry,
      clearAssetRegistry: tc.clear_asset_registry,
      authoritativeAlternative: alt,
      assetRegistry,
      materialRegistry,
    });

    const violations = validateManifestSemantics(manifest, ctx);
    assert.ok(
      violations.some((v) => v.rule_id === tc.expected.rule_id && v.error_code === tc.expected.error_code),
      `${tc.case_id} expected ${tc.expected.rule_id}/${tc.expected.error_code}, got: ${JSON.stringify(violations)}`,
    );
    for (const forbidden of tc.forbidden_error_codes ?? []) {
      assert.equal(
        violations.some((v) => v.error_code === forbidden),
        false,
        `${tc.case_id} emitted forbidden error_code ${forbidden}: ${JSON.stringify(violations)}`,
      );
    }
  }
});

test('Phase 4A2: All ExpectedJobContext invalid cases fail closed with exact tenant codes & early halt precedence', () => {
  const doc = readFixtureJson<{ cases: ExpectedContextInvalidCase[] }>(
    'tests/fixtures/invalid/expected_job_context_cases.json',
  );
  assert.equal(doc.cases.length, 8);

  for (const tc of doc.cases) {
    const bundle = loadValidScenarioBundle(tc.base_bundle);
    const expectedJobContext = tc.context_ops
      ? applyMutationOps(bundle.expectedJobContext, tc.context_ops)
      : deepClone(bundle.expectedJobContext);
    const dss = tc.dss_ops ? applyMutationOps(bundle.dss, tc.dss_ops) : deepClone(bundle.dss);
    const alt = tc.alt_ops ? applyMutationOps(bundle.alternative, tc.alt_ops) : deepClone(bundle.alternative);

    const ctx = buildContextFromCase(tc.base_bundle, tc.worker_env, {
      omitExpectedContext: tc.omit_expected_context,
      clearAssetRegistry: tc.clear_asset_registry,
      expectedJobContext,
      authoritativeDss: dss,
      authoritativeAlternative: alt,
    });

    const violations = validateManifestSemantics(bundle.manifest, ctx);
    assert.ok(
      violations.some((v) => v.rule_id === tc.expected.rule_id && v.error_code === tc.expected.error_code),
      `${tc.case_id} expected ${tc.expected.rule_id}/${tc.expected.error_code}, got: ${JSON.stringify(violations)}`,
    );
    for (const forbidden of tc.forbidden_error_codes ?? []) {
      assert.equal(
        violations.some((v) => v.error_code === forbidden),
        false,
        `${tc.case_id} emitted forbidden error_code ${forbidden}: ${JSON.stringify(violations)}`,
      );
    }
  }
});

test('Phase 4A2: Explicit SEM-05 column shape-dimension exclusivity semantic fallbacks in DSS and Manifest', () => {
  const apt = loadValidScenarioBundle('apartment_multiroom_mm');

  // Rectangular column carrying diameter_m in DSS & Manifest
  const badRectDss = deepClone(apt.dss);
  badRectDss.columns[0].dimensions.diameter_m = deepClone(badRectDss.columns[1].dimensions.diameter_m);
  assert.ok(
    validateDssSemantics(badRectDss, 'production').some(
      (v) => v.rule_id === 'SEM-05' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );

  // Circular column missing diameter_m in Manifest
  const badCircMan = deepClone(apt.manifest);
  delete badCircMan.architecture.columns[1].dimensions.diameter_m;
  assert.ok(
    validateManifestSemantics(badCircMan, makeManifestValidationContext(apt, 'production')).some(
      (v) => v.rule_id === 'SEM-05' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );
});

// ============================================================================
// B. CROSS-PHASE REGRESSION (PHASE 1 + PHASE 2 + PHASE 3)
// ============================================================================

test('Phase 4B: Cross-phase regression (ErrorCodes, CornerCap, JCS/UUIDv5, Skewed SEM-03, Multi-Floor Isolation)', () => {
  // Phase 1 ErrorCode sync & RFC 8785 / UUIDv5
  assert.equal(ERROR_CODES.length, 35);
  assert.ok(ERROR_CODES.includes('ASSET_INACTIVE'));
  assert.ok(ERROR_CODES.includes('ALTERNATIVE_NOT_APPROVED'));
  assert.equal(canonicalizeJcs({ b: -0, a: [2, 1] }), '{"a":[2,1],"b":0}');
  assert.throws(() => canonicalizeJcs({ x: Number.NaN }), /non-finite/i);
  const id1 = uuidv5(DESIGNOO_UUIDV5_NAMESPACE, 'proj:ver:alt:dss:altsha');
  const id2 = uuidv5(DESIGNOO_UUIDV5_NAMESPACE, 'proj:ver:alt:dss:altsha');
  assert.equal(id1, id2);

  // Corner cap orthogonal + acute-angle Part 1 behavior
  const orthoCap = computeWallCornerCap(
    { start_xy: [0, 0], end_xy: [4, 0], thickness_m: 0.2 },
    { start_xy: [0, 0], end_xy: [0, 4], thickness_m: 0.3 },
  );
  assert.equal(orthoCap.corner_cap_polygon_xy[0][0], -0.15);
  assert.equal(orthoCap.corner_cap_polygon_xy[0][1], -0.1);
  const acuteCap = computeWallCornerCap(
    { start_xy: [0, 0], end_xy: [4, 0], thickness_m: 0.2 },
    { start_xy: [0, 0], end_xy: [3, 1], thickness_m: 0.2 },
  );
  assert.equal(acuteCap.corner_cap_polygon_xy.length, 5);

  // Phase 2 angled 3-4-5 chamfer wall SEM-03
  const apt = loadValidScenarioBundle('apartment_multiroom_mm');
  const chamferWall = apt.dss.walls.find((w) => w.wall_id === 'wall_chamfer');
  const chamferWin = apt.dss.windows.find((w) => w.window_id === 'win_chamfer_01');
  assert.ok(chamferWall && chamferWin);
  assert.deepEqual(
    validateDssOpeningPlacement('win_chamfer_01', chamferWin.center_xy, chamferWin.offset_along_wall_m, chamferWin.width_m.value, chamferWall),
    [],
  );

  // Phase 2 strict floor partitioning across stacked coincident footprints
  const duplex = loadValidScenarioBundle('duplex_multifloor_negative_elev');
  const clustering = clusterDssWallCorners(duplex.dss);
  assert.deepEqual(clustering.violations, []);
  const floorIdsInClusters = new Set(clustering.clusters.map((c) => c.floor_id));
  assert.deepEqual(floorIdsInClusters, new Set(['floor_basement', 'floor_ground', 'floor_upper']));
  // Each floor has 4 exterior corner clusters (total 12), never merged vertically at [0,0]
  assert.equal(clustering.clusters.length, 12);
});

// ============================================================================
// C. DETERMINISM & PERMUTATION INVARIANCE
// ============================================================================

test('Phase 4C: Repeated validation runs, conversions, and input permutations are 100% deterministic', () => {
  const apt = loadValidScenarioBundle('apartment_multiroom_mm');
  const duplex = loadValidScenarioBundle('duplex_multifloor_negative_elev');

  // 1. Repeated conversion canonical JCS + SHA-256 bit-identical
  const convOpts = {
    workerEnv: 'production' as const,
    organization_id: apt.expectedJobContext.organization_id,
    version_id: apt.expectedJobContext.version_id,
    dss_sha256: apt.dssSha256,
    alternative_sha256: apt.alternativeSha256,
    expectedJobContext: apt.expectedJobContext,
    materials_library: apt.manifest.materials_library,
    lighting: apt.manifest.lighting,
    cameras: apt.manifest.cameras,
    scene_settings: apt.manifest.scene_settings,
    export_requirements: apt.manifest.export_requirements,
    assetRegistry: apt.assetRegistry,
    materialRegistry: apt.materialRegistry,
  };
  const jcs1 = canonicalizeJcs(convertDssToSceneManifest(apt.dss, apt.alternative, convOpts));
  const jcs2 = canonicalizeJcs(convertDssToSceneManifest(apt.dss, apt.alternative, convOpts));
  assert.equal(jcs1, jcs2);
  assert.equal(sha256Hex(jcs1), sha256Hex(jcs2));

  // 2. Permuting walls, floors, doors, windows, columns produces identical cluster IDs and coordinates
  for (const bundle of [apt, duplex]) {
    const baseline = clusterDssWallCorners(bundle.dss);
    const permutedDss = deepClone(bundle.dss);
    permutedDss.floors = reverseCopy(permutedDss.floors);
    permutedDss.walls = rotateCopy(reverseCopy(permutedDss.walls), 3);
    permutedDss.doors = reverseCopy(permutedDss.doors);
    permutedDss.windows = reverseCopy(permutedDss.windows);
    permutedDss.columns = reverseCopy(permutedDss.columns);
    permutedDss.rooms = reverseCopy(permutedDss.rooms);

    const permutedClustering = clusterDssWallCorners(permutedDss);
    assert.deepEqual(permutedClustering.clusters, baseline.clusters);
    assert.deepEqual(permutedClustering.violations, baseline.violations);
    assert.deepEqual(validateDssSemantics(permutedDss, 'production'), []);

    // Flipping start_xy <-> end_xy on an unhosted wall preserves cluster_id, representative_xy, wall_ids, and diameter_m
    const flippedDss = deepClone(permutedDss);
    const hostedWallIds = new Set([
      ...flippedDss.doors.map((d) => d.host_wall_id).filter((id): id is string => id !== null),
      ...flippedDss.windows.map((w) => w.host_wall_id).filter((id): id is string => id !== null),
    ]);
    for (const w of flippedDss.walls) {
      if (!hostedWallIds.has(w.wall_id) && w.start_xy && w.end_xy) {
        const tmp = w.start_xy;
        w.start_xy = w.end_xy;
        w.end_xy = tmp;
        break;
      }
    }
    const flippedClustering = clusterDssWallCorners(flippedDss);
    assert.deepEqual(
      flippedClustering.clusters.map((c) => ({
        cluster_id: c.cluster_id,
        floor_id: c.floor_id,
        representative_xy: c.representative_xy,
        wall_ids: c.wall_ids,
        diameter_m: c.diameter_m,
        is_manifold: c.is_manifold,
      })),
      baseline.clusters.map((c) => ({
        cluster_id: c.cluster_id,
        floor_id: c.floor_id,
        representative_xy: c.representative_xy,
        wall_ids: c.wall_ids,
        diameter_m: c.diameter_m,
        is_manifold: c.is_manifold,
      })),
    );
    assert.deepEqual(validateDssSemantics(flippedDss, 'production'), []);

    // Canonical manifest elements normalized by ID remain bit-for-bit identical under permutation
    const permConv = convertDssToSceneManifest(permutedDss, bundle.alternative, {
      workerEnv: 'production',
      organization_id: bundle.expectedJobContext.organization_id,
      version_id: bundle.expectedJobContext.version_id,
      dss_sha256: bundle.dssSha256,
      alternative_sha256: bundle.alternativeSha256,
      expectedJobContext: bundle.expectedJobContext,
      materials_library: bundle.manifest.materials_library,
      lighting: bundle.manifest.lighting,
      cameras: bundle.manifest.cameras,
      scene_settings: bundle.manifest.scene_settings,
      export_requirements: bundle.manifest.export_requirements,
      assetRegistry: bundle.assetRegistry,
      materialRegistry: bundle.materialRegistry,
    });
    const sortById = <T>(arr: readonly T[], key: (item: T) => string) =>
      [...arr].sort((a, b) => key(a).localeCompare(key(b)));

    assert.equal(
      canonicalizeJcs(sortById(permConv.architecture.walls, (x) => x.wall_id)),
      canonicalizeJcs(sortById(bundle.manifest.architecture.walls, (x) => x.wall_id)),
    );
    assert.equal(
      canonicalizeJcs(sortById(permConv.architecture.floors, (x) => x.floor_id)),
      canonicalizeJcs(sortById(bundle.manifest.architecture.floors, (x) => x.floor_id)),
    );
    assert.equal(
      canonicalizeJcs(sortById(permConv.architecture.rooms, (x) => x.room_id)),
      canonicalizeJcs(sortById(bundle.manifest.architecture.rooms, (x) => x.room_id)),
    );
  }

  // 3. Repeated invalid semantic checks yield deterministic exact ordering
  const invalidDoc = readFixtureJson<{ cases: SemanticInvalidCase[] }>('tests/fixtures/invalid/dss_semantic_cases.json');
  const sampleCase = invalidDoc.cases[0];
  const sampleBundle = loadValidScenarioBundle(sampleCase.base_bundle);
  const sampleMutated = applyMutationOps(sampleBundle.dss, sampleCase.ops);
  const runA = validateDssSemantics(sampleMutated, sampleCase.worker_env);
  const runB = validateDssSemantics(sampleMutated, sampleCase.worker_env);
  assert.deepEqual(runA, runB);
});

// ============================================================================
// D. INPUT IMMUTABILITY & NON-ALIASING
// ============================================================================

test('Phase 4D: Validators, clustering, and converter never mutate inputs and outputs do not alias inputs', () => {
  const duplex = loadValidScenarioBundle('duplex_multifloor_negative_elev');
  const dssSnapshot = JSON.stringify(duplex.dss);
  const altSnapshot = JSON.stringify(duplex.alternative);
  const ctxSnapshot = JSON.stringify(duplex.expectedJobContext);
  const manSnapshot = JSON.stringify(duplex.manifest);
  const assetRegSnapshot = JSON.stringify(duplex.assetRegistry);
  const matRegSnapshot = JSON.stringify(duplex.materialRegistry);

  // Valid pipeline calls
  clusterDssWallCorners(duplex.dss);
  validateDssSemantics(duplex.dss, 'production');
  validateManifestSemantics(duplex.manifest, makeManifestValidationContext(duplex, 'production'));

  const converted = convertDssToSceneManifest(duplex.dss, duplex.alternative, {
    workerEnv: 'production',
    organization_id: duplex.expectedJobContext.organization_id,
    version_id: duplex.expectedJobContext.version_id,
    dss_sha256: duplex.dssSha256,
    alternative_sha256: duplex.alternativeSha256,
    expectedJobContext: duplex.expectedJobContext,
    materials_library: duplex.manifest.materials_library,
    lighting: duplex.manifest.lighting,
    cameras: duplex.manifest.cameras,
    scene_settings: duplex.manifest.scene_settings,
    export_requirements: duplex.manifest.export_requirements,
    assetRegistry: duplex.assetRegistry,
    materialRegistry: duplex.materialRegistry,
  });

  // Invalid pipeline calls also leave inputs untouched
  const brokenManifest = deepClone(duplex.manifest);
  brokenManifest.cameras = [];
  brokenManifest.provenance_trace.dss_sha256 = '0'.repeat(64);
  validateManifestSemantics(brokenManifest, makeManifestValidationContext(duplex, 'production'));

  assert.equal(JSON.stringify(duplex.dss), dssSnapshot);
  assert.equal(JSON.stringify(duplex.alternative), altSnapshot);
  assert.equal(JSON.stringify(duplex.expectedJobContext), ctxSnapshot);
  assert.equal(JSON.stringify(duplex.manifest), manSnapshot);
  assert.equal(JSON.stringify(duplex.assetRegistry), assetRegSnapshot);
  assert.equal(JSON.stringify(duplex.materialRegistry), matRegSnapshot);

  // Deep non-aliasing: mutate converted manifest deeply and re-verify source DSS & Alternative
  converted.architecture.walls[0].start_xy![0] = 999;
  converted.architecture.rooms[0].boundary.boundary_polygon_xy[0][0] = 999;
  converted.architecture.rooms[0].wall_ids.push('mutated_wall');
  converted.assets_manifest[0].transform.position_xyz[0] = 999;
  converted.cameras[0].position_xyz[2] = 999;

  assert.equal(JSON.stringify(duplex.dss), dssSnapshot);
  assert.equal(JSON.stringify(duplex.alternative), altSnapshot);
  assert.equal(JSON.stringify(duplex.manifest), manSnapshot);
});

// ============================================================================
// E. BOUNDARY, FLOATING-POINT & RUNTIME NaN EDGE CASES
// ============================================================================

test('Phase 4E: Corner proximity, SEM-03, SEM-01, and camera Z exact pass/fail thresholds', () => {
  // 1. Corner proximity: 0.010 pass vs 0.010001 separate clusters
  const passCorner = clusterWallEndpoints([
    { wall_id: 'w1', endpoint: 'end', xy: [5.0, 0.0], floor_id: 'f0', base_elevation_m: 0, height_m: 3 },
    { wall_id: 'w2', endpoint: 'start', xy: [5.0, 0.01], floor_id: 'f0', base_elevation_m: 0, height_m: 3 },
  ]);
  assert.equal(passCorner.clusters.length, 1);
  assert.deepEqual(passCorner.violations, []);

  const separateCorner = clusterWallEndpoints([
    { wall_id: 'w1', endpoint: 'end', xy: [5.0, 0.0], floor_id: 'f0', base_elevation_m: 0, height_m: 3 },
    { wall_id: 'w2', endpoint: 'start', xy: [5.0, 0.010001], floor_id: 'f0', base_elevation_m: 0, height_m: 3 },
  ]);
  assert.equal(separateCorner.clusters.length, 2);

  // 2. SEM-03 exact 0.020 m pass vs 0.0205 m fail + flush s_rep = w/2 pass vs -0.001 overhang fail
  const tol = loadValidScenarioBundle('tolerance_boundaries');
  const wallSouth = tol.dss.walls.find((w) => w.wall_id === 'wall_south')!;
  assert.deepEqual(validateDssOpeningPlacement('exact_002', [5.02, 0.02], 5.0, 1.2, wallSouth), []);
  assert.equal(validateDssOpeningPlacement('over_002', [5.0205, 0.0], 5.0, 1.2, wallSouth).length, 1);
  assert.deepEqual(validateDssOpeningPlacement('flush_start', [0.45, 0.0], 0.45, 0.9, wallSouth), []);
  assert.equal(validateDssOpeningPlacement('overhang_start', [0.449, 0.0], 0.449, 0.9, wallSouth).length, 1);

  // 3. SEM-01 exact boundary: 100 sqm (tol=1.0 -> 101.000 passes, 101.001 fails) & 3 sqm (tol=0.05 -> 3.050 passes, 3.051 fails)
  const boundaryDssPass = deepClone(tol.dss);
  boundaryDssPass.rooms[0].boundary.area_sqm = 101.0;
  boundaryDssPass.rooms[0].boundary.perimeter_m = 40.4;
  boundaryDssPass.rooms[1].boundary.area_sqm = 3.05;
  boundaryDssPass.rooms[1].boundary.perimeter_m = 7.07;
  assert.deepEqual(validateDssSemantics(boundaryDssPass, 'production'), []);

  const boundaryDssFail = deepClone(tol.dss);
  boundaryDssFail.rooms[1].boundary.perimeter_m = 7.071;
  assert.ok(
    validateDssSemantics(boundaryDssFail, 'production').some(
      (v) => v.rule_id === 'SEM-01' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );

  // 4. Camera Z floor-relative boundaries on negative basement floor (elev=-3.2, ceil=2.8 => [-2.900, -0.500])
  const duplex = loadValidScenarioBundle('duplex_multifloor_negative_elev');
  const exactCamZ = deepClone(duplex.manifest);
  exactCamZ.cameras[0].position_xyz[2] = -2.9;
  exactCamZ.cameras[1].position_xyz[2] = 2.9; // floor_ground elev=0, ceil=3.0 => maxZ=2.9
  assert.deepEqual(
    validateManifestSemantics(exactCamZ, makeManifestValidationContext(duplex, 'production')),
    [],
  );

  const failLowBasementZ = deepClone(duplex.manifest);
  failLowBasementZ.cameras[0].position_xyz[2] = -2.901;
  assert.ok(
    validateManifestSemantics(failLowBasementZ, makeManifestValidationContext(duplex, 'production')).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );
});

test('Phase 4E: Runtime NaN, Infinity, and empty optional collection edge cases fail cleanly / pass cleanly', () => {
  const studio = loadValidScenarioBundle('studio_simple_m');

  // Empty optional collections verified cleanly across all envs
  assert.equal(studio.dss.columns.length, 0);
  assert.equal(studio.dss.rooms[0].boundary.hole_polygons_xy.length, 0);
  assert.equal(studio.manifest.lighting.interior_lights.length, 0);

  const emptyAssetsManifest = deepClone(studio.manifest);
  const emptyAlt = deepClone(studio.alternative);
  emptyAlt.placements = [];
  emptyAssetsManifest.assets_manifest = [];
  const emptyAltBytes = Buffer.from(JSON.stringify(emptyAlt), 'utf8');
  const emptyAltSha = sha256Hex(emptyAltBytes);
  emptyAssetsManifest.provenance_trace.alternative_sha256 = emptyAltSha;
  emptyAssetsManifest.manifest_id = deriveManifestId(
    emptyAssetsManifest.job_context.project_id,
    emptyAssetsManifest.job_context.version_id,
    emptyAssetsManifest.job_context.alternative_id,
    studio.dssSha256,
    emptyAltSha,
  );
  assert.deepEqual(
    validateManifestSemantics(emptyAssetsManifest, {
      workerEnv: 'production',
      expectedJobContext: studio.expectedJobContext,
      authoritativeDss: studio.dss,
      authoritativeDssSha256: studio.dssSha256,
      authoritativeAlternative: emptyAlt,
      authoritativeAlternativeSha256: emptyAltSha,
      assetRegistry: studio.assetRegistry,
      materialRegistry: studio.materialRegistry,
    }),
    [],
  );

  // Runtime NaN / Infinity safety guards (impossible to serialize in JSON, constructed in-memory)
  const nanEndpointRes = clusterWallEndpoints([
    { wall_id: 'w_nan', endpoint: 'start', xy: [Number.NaN, 0] as Point2D, floor_id: 'floor_0' },
  ]);
  assert.ok(nanEndpointRes.violations.some((v) => v.error_code === 'INVALID_MANIFEST_SCHEMA'));

  const nanFloorDss = deepClone(studio.dss);
  nanFloorDss.floors[0].elevation_m = Number.NaN;
  assert.ok(
    validateDssSemantics(nanFloorDss, 'production').some(
      (v) => v.rule_id === 'SEM-04' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );

  const infCeilDss = deepClone(studio.dss);
  infCeilDss.rooms[0].ceiling_height_m.value = Number.POSITIVE_INFINITY;
  assert.ok(
    validateDssSemantics(infCeilDss, 'production').some(
      (v) => v.rule_id === 'SEM-01' && v.error_code === 'INVALID_MANIFEST_SCHEMA',
    ),
  );

  const nanCamMan = deepClone(studio.manifest);
  nanCamMan.cameras[0].position_xyz[2] = Number.NaN;
  assert.ok(
    validateManifestSemantics(nanCamMan, makeManifestValidationContext(studio, 'production')).some(
      (v) => v.rule_id === 'SEM-09' && v.error_code === 'CAMERA_OUTSIDE_ROOM',
    ),
  );
});
