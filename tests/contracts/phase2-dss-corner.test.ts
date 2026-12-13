import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
  MAX_CORNER_CLUSTER_DIAMETER_M,
  clusterCornerPoints,
  clusterDssWallCorners,
  clusterWallEndpoints,
  getRepoRoot,
  polygonAreaShoelace,
  polygonPerimeter,
  validateDssSemantics,
  type DssDocument,
  type Point2D,
  type WallEndpointInput,
} from './validator';

const ROOT = getRepoRoot();
const VALID_DSS_PATH = 'fixtures/dss/valid_confirmed_apt_nasr_city.mock.json';
const UNCONFIRMED_DSS_PATH = 'fixtures/dss/valid_unconfirmed_unsupported_insunits.mock.json';

function readJson<T>(relPath: string): T {
  return JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8')) as T;
}

function deepClone<T>(obj: T): T {
  return JSON.parse(JSON.stringify(obj)) as T;
}

function makeProductionCleanDss(): DssDocument {
  const dss = readJson<DssDocument>(VALID_DSS_PATH);
  dss.source_metadata.parser_engine = 'ezdxf';
  dss.source_metadata.is_mock_fixture = false;
  for (const f of dss.floors) f.provenance.source = 'dxf_auto';
  for (const w of dss.walls) w.provenance.source = 'dxf_auto';
  for (const d of dss.doors) d.provenance.source = 'dxf_auto';
  for (const win of dss.windows) win.provenance.source = 'dxf_auto';
  for (const c of dss.columns) c.provenance.source = 'dxf_auto';
  for (const r of dss.rooms) r.provenance.source = 'dxf_auto';
  return dss;
}

test('Phase 2 DSS: valid confirmed DSS passes dev/pilot/production (when non-mock) without input mutation', () => {
  const validDss = readJson<DssDocument>(VALID_DSS_PATH);
  const snapshot = JSON.stringify(validDss);

  assert.deepEqual(validateDssSemantics(validDss, 'dev'), []);
  assert.deepEqual(validateDssSemantics(validDss, 'pilot'), []);
  assert.equal(JSON.stringify(validDss), snapshot);

  const cleanProd = makeProductionCleanDss();
  assert.deepEqual(validateDssSemantics(cleanProd, 'production'), []);

  // Unconfirmed fixture passes dev, rejected in pilot and production
  const unconfirmed = readJson<DssDocument>(UNCONFIRMED_DSS_PATH);
  assert.deepEqual(validateDssSemantics(unconfirmed, 'dev'), []);
  const pilotUnconf = validateDssSemantics(unconfirmed, 'pilot');
  assert.ok(pilotUnconf.some((v) => v.rule_id === 'SEM-07' && v.error_code === 'UNCONFIRMED_PRODUCTION_GEOMETRY'));
  const prodUnconf = validateDssSemantics(unconfirmed, 'production');
  assert.ok(prodUnconf.some((v) => v.rule_id === 'SEM-07' && v.error_code === 'UNCONFIRMED_PRODUCTION_GEOMETRY'));
});

test('Phase 2 DSS SEM-06: rejects duplicate entity IDs and cross-floor references', () => {
  const dupWallDss = readJson<DssDocument>(VALID_DSS_PATH);
  const wallCopy = deepClone(dupWallDss.walls[0]);
  dupWallDss.walls.push(wallCopy);
  dupWallDss.geometry_validation.metrics.wall_count = dupWallDss.walls.length;
  const dupViolations = validateDssSemantics(dupWallDss, 'pilot');
  assert.ok(dupViolations.some((v) => v.rule_id === 'SEM-06' && v.error_code === 'REFERENTIAL_INTEGRITY_ERROR'));

  const dupIssueDss = readJson<DssDocument>(VALID_DSS_PATH);
  dupIssueDss.geometry_validation.issues.push(deepClone(dupIssueDss.geometry_validation.issues[0]));
  assert.ok(validateDssSemantics(dupIssueDss, 'pilot').some((v) => v.rule_id === 'SEM-06' && v.error_code === 'REFERENTIAL_INTEGRITY_ERROR'));

  const dupRoomRefDss = readJson<DssDocument>(VALID_DSS_PATH);
  dupRoomRefDss.rooms[0].wall_ids.push(dupRoomRefDss.rooms[0].wall_ids[0]);
  assert.ok(validateDssSemantics(dupRoomRefDss, 'pilot').some((v) => v.rule_id === 'SEM-06' && v.error_code === 'REFERENTIAL_INTEGRITY_ERROR'));

  // Cross-floor door host and room wall_id mismatch
  const multiFloorDss = makeProductionCleanDss();
  const floor1 = deepClone(multiFloorDss.floors[0]);
  floor1.floor_id = 'floor_1';
  floor1.level_index = 1;
  floor1.elevation_m = 3.15;
  multiFloorDss.floors.push(floor1);
  multiFloorDss.geometry_validation.metrics.floor_count = 2;

  const crossFloorDoor = deepClone(multiFloorDss);
  crossFloorDoor.doors[0].floor_id = 'floor_1';
  const doorErrs = validateDssSemantics(crossFloorDoor, 'production');
  assert.ok(doorErrs.some((v) => v.rule_id === 'SEM-06' && v.error_code === 'REFERENTIAL_INTEGRITY_ERROR'));
});

test('Phase 2 DSS SEM-04 (D-8): supports negative floor & wall elevations and rejects wall below host floor', () => {
  const basementDss = makeProductionCleanDss();
  basementDss.floors[0].elevation_m = -3.0;
  for (const w of basementDss.walls) {
    w.base_elevation_m = -3.0;
  }
  basementDss.walls[0].base_elevation_m = -2.85; // Raised plinth on basement floor
  assert.deepEqual(validateDssSemantics(basementDss, 'production'), []);

  const invalidBelowFloor = deepClone(basementDss);
  invalidBelowFloor.walls[1].base_elevation_m = -3.05;
  const errs = validateDssSemantics(invalidBelowFloor, 'production');
  assert.ok(errs.some((v) => v.rule_id === 'SEM-04' && v.error_code === 'INVALID_MANIFEST_SCHEMA'));
});

test('Phase 2 DSS SEM-01: validates room holes (containment, disjointness), net area, and area/perimeter tolerances', () => {
  const withHole = makeProductionCleanDss();
  const hole: Point2D[] = [
    [2.0, 2.0],
    [3.0, 2.0],
    [3.0, 3.0],
    [2.0, 3.0],
    [2.0, 2.0],
  ];
  withHole.rooms[0].boundary.hole_polygons_xy = [hole];
  withHole.rooms[0].boundary.area_sqm = 27.52; // 28.52 - 1.00
  withHole.rooms[0].boundary.perimeter_m = 25.6; // 21.6 + 4.0
  assert.deepEqual(validateDssSemantics(withHole, 'production'), []);

  // Hole touching outer ring boundary fails SEM-01
  const holeTouchingOuter = deepClone(withHole);
  holeTouchingOuter.rooms[0].boundary.hole_polygons_xy = [
    [
      [0.125, 2.0],
      [1.125, 2.0],
      [1.125, 3.0],
      [0.125, 3.0],
      [0.125, 2.0],
    ],
  ];
  assert.ok(validateDssSemantics(holeTouchingOuter, 'production').some((v) => v.rule_id === 'SEM-01'));

  // Two overlapping / nested holes fail SEM-01
  const overlappingHoles = deepClone(withHole);
  const hole2: Point2D[] = [
    [2.5, 2.5],
    [3.5, 2.5],
    [3.5, 3.5],
    [2.5, 3.5],
    [2.5, 2.5],
  ];
  overlappingHoles.rooms[0].boundary.hole_polygons_xy = [hole, hole2];
  overlappingHoles.rooms[0].boundary.area_sqm = 26.52;
  overlappingHoles.rooms[0].boundary.perimeter_m = 29.6;
  assert.ok(validateDssSemantics(overlappingHoles, 'production').some((v) => v.rule_id === 'SEM-01'));

  // Nested hole fails SEM-01
  const nestedHoles = deepClone(withHole);
  const innerHole: Point2D[] = [
    [2.2, 2.2],
    [2.8, 2.2],
    [2.8, 2.8],
    [2.2, 2.8],
    [2.2, 2.2],
  ];
  nestedHoles.rooms[0].boundary.hole_polygons_xy = [hole, innerHole];
  assert.ok(validateDssSemantics(nestedHoles, 'production').some((v) => v.rule_id === 'SEM-01'));

  // Area & perimeter tolerance breaches fail SEM-01
  const badArea = deepClone(withHole);
  badArea.rooms[0].boundary.area_sqm = 27.52 + 0.5;
  assert.ok(validateDssSemantics(badArea, 'production').some((v) => v.rule_id === 'SEM-01'));

  const badPerim = deepClone(withHole);
  badPerim.rooms[0].boundary.perimeter_m = 25.6 + 0.5;
  assert.ok(validateDssSemantics(badPerim, 'production').some((v) => v.rule_id === 'SEM-01'));

  // Hole leaving net area <= 0.25 fails SEM-01
  const hugeHoleDss = makeProductionCleanDss();
  hugeHoleDss.rooms[1].boundary.hole_polygons_xy = [
    [
      [0.135, 4.885],
      [6.315, 4.885],
      [6.315, 6.115],
      [0.135, 6.115],
      [0.135, 4.885],
    ],
  ];
  const outer2 = polygonAreaShoelace(hugeHoleDss.rooms[1].boundary.boundary_polygon_xy);
  const hole2Area = polygonAreaShoelace(hugeHoleDss.rooms[1].boundary.hole_polygons_xy[0]);
  hugeHoleDss.rooms[1].boundary.area_sqm = Math.max(0.01, outer2 - hole2Area);
  hugeHoleDss.rooms[1].boundary.perimeter_m =
    polygonPerimeter(hugeHoleDss.rooms[1].boundary.boundary_polygon_xy) +
    polygonPerimeter(hugeHoleDss.rooms[1].boundary.hole_polygons_xy[0]);
  assert.ok(validateDssSemantics(hugeHoleDss, 'production').some((v) => v.rule_id === 'SEM-01'));
});

test('Phase 2 DSS SEM-03: enforces exact 0.02m centerline d_perp, |s_rep - s_proj|, and dual span containment', () => {
  // Exact 0.02m perpendicular offset passes
  const dssAtTol = makeProductionCleanDss();
  dssAtTol.doors[0].center_xy = [5.2, 4.82];
  assert.deepEqual(validateDssSemantics(dssAtTol, 'production'), []);

  // 0.021m perpendicular offset fails SEM-03 even though inside wall thickness/2 + 0.02
  const dssOverPerp = makeProductionCleanDss();
  dssOverPerp.doors[0].center_xy = [5.2, 4.821];
  assert.ok(validateDssSemantics(dssOverPerp, 'production').some((v) => v.rule_id === 'SEM-03' && v.error_code === 'INVALID_MANIFEST_SCHEMA'));

  // Longitudinal mismatch |s_rep - s_proj| > 0.02m fails SEM-03
  const dssLongMismatch = makeProductionCleanDss();
  dssLongMismatch.doors[0].offset_along_wall_m = 5.221;
  assert.ok(validateDssSemantics(dssLongMismatch, 'production').some((v) => v.rule_id === 'SEM-03'));

  // Projected span overhang beyond wall length fails even if reported offset is within tolerance
  const dssProjOverhang = makeProductionCleanDss();
  dssProjOverhang.doors[0].offset_along_wall_m = 5.95; // 5.95 + 0.45 = 6.40 (in [0, 6.4])
  dssProjOverhang.doors[0].center_xy = [5.96, 4.8]; // 5.96 + 0.45 = 6.41 > 6.40
  assert.ok(validateDssSemantics(dssProjOverhang, 'production').some((v) => v.rule_id === 'SEM-03'));
});

test('Phase 2 DSS SEM-07 / SEM-10 / SEM-12 / NaN safety', () => {
  // D-5 bidirectionality in dev
  const statusMismatch = readJson<DssDocument>(VALID_DSS_PATH);
  statusMismatch.geometry_validation.human_confirmed = false;
  assert.ok(validateDssSemantics(statusMismatch, 'dev').some((v) => v.rule_id === 'SEM-07' && v.error_code === 'UNCONFIRMED_PRODUCTION_GEOMETRY'));

  // Unit scale & transformation mismatch
  const badScale = makeProductionCleanDss();
  badScale.coordinate_system.transformation.source_units = 'mm';
  assert.ok(validateDssSemantics(badScale, 'production').some((v) => v.rule_id === 'SEM-07'));

  // SEM-10: element-level mock_fixture provenance forbidden in production even if source_metadata says ezdxf
  const sneakedMockElement = makeProductionCleanDss();
  sneakedMockElement.columns[0].provenance.source = 'mock_fixture';
  assert.ok(validateDssSemantics(sneakedMockElement, 'production').some((v) => v.rule_id === 'SEM-10' && v.error_code === 'MOCK_INPUT_FORBIDDEN_IN_PROD'));

  // NaN coordinate fails SEM-02 deterministically without poisoning SEM-13
  const nanWall = makeProductionCleanDss();
  nanWall.walls[0].start_xy = [Number.NaN, 0];
  const nanViolations = validateDssSemantics(nanWall, 'production');
  assert.ok(nanViolations.some((v) => v.rule_id === 'SEM-02' && v.error_code === 'INVALID_MANIFEST_SCHEMA'));

  // Non-manifold wall chain inside DSS fails SEM-02 NON_MANIFOLD_WALL_BOOLEAN
  const chainDss = makeProductionCleanDss();
  const baseWall = deepClone(chainDss.walls[0]);
  chainDss.walls.push(
    { ...deepClone(baseWall), wall_id: 'w_chain_1', start_xy: [0, 0], end_xy: [1, 0] },
    { ...deepClone(baseWall), wall_id: 'w_chain_2', start_xy: [0.009, 0], end_xy: [1, 1] },
    { ...deepClone(baseWall), wall_id: 'w_chain_3', start_xy: [0.018, 0], end_xy: [2, 1] },
    { ...deepClone(baseWall), wall_id: 'w_chain_4', start_xy: [0.027, 0], end_xy: [3, 1] },
  );
  chainDss.geometry_validation.metrics.wall_count = chainDss.walls.length;
  const chainErrs = validateDssSemantics(chainDss, 'production');
  assert.ok(chainErrs.some((v) => v.rule_id === 'SEM-02' && v.error_code === 'NON_MANIFOLD_WALL_BOOLEAN'));
});

test('Phase 2 Corner Clustering: identical, near-tolerance, exact boundary, negative coords, and 3+ walls', () => {
  // Identical endpoints & 3+ wall T/X junction
  const multiWall: WallEndpointInput[] = [
    { wall_id: 'w_a', endpoint: 'end', xy: [2.5, 4.0], floor_id: 'floor_0', base_elevation_m: 0, height_m: 3 },
    { wall_id: 'w_b', endpoint: 'start', xy: [2.5, 4.0], floor_id: 'floor_0', base_elevation_m: 0, height_m: 3 },
    { wall_id: 'w_c', endpoint: 'start', xy: [2.504, 4.003], floor_id: 'floor_0', base_elevation_m: 0, height_m: 3 },
    { wall_id: 'w_d', endpoint: 'end', xy: [2.504, 4.003], floor_id: 'floor_0', base_elevation_m: 0, height_m: 3 },
  ];
  const res = clusterWallEndpoints(multiWall);
  assert.deepEqual(res.violations, []);
  assert.equal(res.clusters.length, 1);
  assert.deepEqual(res.clusters[0].wall_ids, ['w_a', 'w_b', 'w_c', 'w_d']);
  // Centroid uses deduplicated unique positions ([2.5, 4.0] and [2.504, 4.003]), not weighted by duplicates
  assert.ok(Math.abs(res.clusters[0].representative_xy[0] - 2.502) <= 1e-12);
  assert.ok(Math.abs(res.clusters[0].representative_xy[1] - 4.0015) <= 1e-12);
  assert.equal(res.clusters[0].unique_positions_count, 2);
  assert.equal(res.clusters[0].is_manifold, true);

  // Exact tolerance boundary (0.010 m clustered vs 0.010001 m separate)
  assert.equal(DEFAULT_CORNER_CLUSTER_TOLERANCE_M, 0.010);
  const atBoundary = clusterCornerPoints([
    [1.0, 1.0],
    [1.0 + 0.010, 1.0],
  ]);
  assert.equal(atBoundary.clusters.length, 1);

  const justOutside = clusterCornerPoints([
    [1.0, 1.0],
    [1.0 + 0.010001, 1.0],
  ]);
  assert.equal(justOutside.clusters.length, 2);

  // Negative coordinates
  const neg = clusterCornerPoints([
    [-12.5, -4.0],
    [-12.494, -4.006],
  ]);
  assert.equal(neg.clusters.length, 1);
  assert.ok(Math.abs(neg.clusters[0].representative_xy[0] - -12.497) <= 1e-12);
  assert.ok(Math.abs(neg.clusters[0].representative_xy[1] - -4.003) <= 1e-12);
});

test('Phase 2 Corner Clustering: deterministic under permutation, endpoint swapping, repeated runs, and zero mutation', () => {
  const baseDss = readJson<DssDocument>(VALID_DSS_PATH);
  const baseSnapshot = JSON.stringify(baseDss);
  const baseline = clusterDssWallCorners(baseDss);
  assert.equal(JSON.stringify(baseDss), baseSnapshot);
  assert.deepEqual(baseline.violations, []);

  // Reversed walls & swapped start/end endpoints produce identical clusters & cluster IDs
  const permutedDss = deepClone(baseDss);
  permutedDss.walls.reverse();
  for (const wall of permutedDss.walls) {
    if (wall.geometry_type === 'centerline_pair' && wall.start_xy && wall.end_xy) {
      const tmp = wall.start_xy;
      wall.start_xy = wall.end_xy;
      wall.end_xy = tmp;
    }
  }
  const permutedRes = clusterDssWallCorners(permutedDss);
  assert.deepEqual(
    permutedRes.clusters.map((c) => ({
      cluster_id: c.cluster_id,
      representative_xy: c.representative_xy,
      wall_ids: c.wall_ids,
      diameter_m: c.diameter_m,
    })),
    baseline.clusters.map((c) => ({
      cluster_id: c.cluster_id,
      representative_xy: c.representative_xy,
      wall_ids: c.wall_ids,
      diameter_m: c.diameter_m,
    })),
  );

  // Repeated execution yields identical output
  const run2 = clusterDssWallCorners(baseDss);
  assert.deepEqual(run2, baseline);
});

test('Phase 2 Corner Clustering: transitive diameter cap, Z-disjoint fail-closed, multi-floor isolation, and NaN guard', () => {
  assert.equal(MAX_CORNER_CLUSTER_DIAMETER_M, 0.020);

  // Valid chain within 0.020 m diameter (0 -> 0.009 -> 0.018)
  const validChain = clusterCornerPoints([
    [0, 0],
    [0.009, 0],
    [0.018, 0],
  ]);
  assert.equal(validChain.clusters.length, 1);
  assert.equal(validChain.clusters[0].is_manifold, true);
  assert.deepEqual(validChain.violations, []);

  // Invalid transitive chain exceeding 0.020 m diameter (0 -> 0.009 -> 0.018 -> 0.027)
  const invalidChain = clusterCornerPoints([
    [0, 0],
    [0.009, 0],
    [0.018, 0],
    [0.027, 0],
  ]);
  assert.equal(invalidChain.clusters.length, 1);
  assert.equal(invalidChain.clusters[0].is_manifold, false);
  assert.ok(invalidChain.violations.some((v) => v.error_code === 'NON_MANIFOLD_WALL_BOOLEAN'));

  // Same-floor Z-disjoint walls meeting in XY within <= 0.010 m fail closed
  const zDisjoint = clusterWallEndpoints([
    { wall_id: 'w_low', endpoint: 'end', xy: [3.0, 2.0], floor_id: 'floor_0', base_elevation_m: 0.0, height_m: 1.0 },
    { wall_id: 'w_high', endpoint: 'start', xy: [3.0, 2.0], floor_id: 'floor_0', base_elevation_m: 1.5, height_m: 1.5 },
  ]);
  assert.equal(zDisjoint.clusters[0].has_z_disjoint_pair, true);
  assert.equal(zDisjoint.clusters[0].is_manifold, false);
  assert.ok(zDisjoint.violations.some((v) => v.error_code === 'NON_MANIFOLD_WALL_BOOLEAN'));

  // Multi-floor stacked walls at same XY isolate cleanly by floor_id
  const multiFloor = clusterWallEndpoints([
    { wall_id: 'w_f0', endpoint: 'start', xy: [0, 0], floor_id: 'floor_0', base_elevation_m: 0.0, height_m: 3.0 },
    { wall_id: 'w_f1', endpoint: 'start', xy: [0, 0], floor_id: 'floor_1', base_elevation_m: 3.15, height_m: 3.0 },
  ]);
  assert.equal(multiFloor.clusters.length, 2);
  assert.deepEqual(multiFloor.violations, []);

  // Non-finite coordinates reject gracefully without throwing
  const nonFinite = clusterWallEndpoints([
    { wall_id: 'w_bad', endpoint: 'start', xy: [Number.POSITIVE_INFINITY, 0], floor_id: 'floor_0' },
    { wall_id: 'w_ok', endpoint: 'start', xy: [1, 1], floor_id: 'floor_0' },
  ]);
  assert.ok(nonFinite.violations.some((v) => v.error_code === 'INVALID_MANIFEST_SCHEMA'));
  assert.equal(nonFinite.clusters.length, 1);
});
