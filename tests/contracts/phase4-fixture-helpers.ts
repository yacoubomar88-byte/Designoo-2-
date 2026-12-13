import fs from 'node:fs';
import path from 'node:path';
import {
  getRepoRoot,
  sha256Hex,
  type AssetMetadataItem,
  type DesignAlternativeDocument,
  type DssDocument,
  type ExpectedJobContext,
  type ManifestValidationContext,
  type MaterialRegistryItem,
  type SceneManifestDocument,
} from './validator';

export interface ValidCatalogSlice {
  materials: MaterialRegistryItem[];
  assets: AssetMetadataItem[];
}

export interface ValidScenarioBundle {
  name: string;
  dss: DssDocument;
  dssSha256: string;
  alternative: DesignAlternativeDocument;
  alternativeSha256: string;
  expectedJobContext: ExpectedJobContext;
  manifest: SceneManifestDocument;
  assetRegistry: Record<string, AssetMetadataItem>;
  materialRegistry: Record<string, MaterialRegistryItem>;
}

const ROOT = getRepoRoot();

export function deepClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

export function readFixtureRawBytes(relPath: string): Buffer {
  return fs.readFileSync(path.join(ROOT, relPath));
}

export function readFixtureJson<T>(relPath: string): T {
  return JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8')) as T;
}

export function loadValidCatalogRegistries(): {
  catalog: ValidCatalogSlice;
  assetRegistry: Record<string, AssetMetadataItem>;
  materialRegistry: Record<string, MaterialRegistryItem>;
} {
  const catalog = readFixtureJson<ValidCatalogSlice>('tests/fixtures/valid/catalog_registry.valid.json');
  const assetRegistry = Object.fromEntries(catalog.assets.map((a) => [a.asset_id, a]));
  const materialRegistry = Object.fromEntries(catalog.materials.map((m) => [m.registry_material_id, m]));
  return { catalog, assetRegistry, materialRegistry };
}

export function loadValidScenarioBundle(scenarioName: string): ValidScenarioBundle {
  const base = path.posix.join('tests/fixtures/valid', scenarioName);
  const dssBytes = readFixtureRawBytes(`${base}/dss.json`);
  const altBytes = readFixtureRawBytes(`${base}/alternative.json`);
  const dss = JSON.parse(dssBytes.toString('utf8')) as DssDocument;
  const alternative = JSON.parse(altBytes.toString('utf8')) as DesignAlternativeDocument;
  const expectedJobContext = readFixtureJson<ExpectedJobContext>(`${base}/expected_job_context.json`);
  const manifest = readFixtureJson<SceneManifestDocument>(`${base}/manifest.json`);
  const { assetRegistry, materialRegistry } = loadValidCatalogRegistries();

  return {
    name: scenarioName,
    dss,
    dssSha256: sha256Hex(dssBytes),
    alternative,
    alternativeSha256: sha256Hex(altBytes),
    expectedJobContext,
    manifest,
    assetRegistry,
    materialRegistry,
  };
}

export function makeManifestValidationContext(
  bundle: ValidScenarioBundle,
  workerEnv: 'dev' | 'pilot' | 'production',
): ManifestValidationContext {
  const shared = {
    authoritativeDss: bundle.dss,
    authoritativeDssSha256: bundle.dssSha256,
    authoritativeAlternative: bundle.alternative,
    authoritativeAlternativeSha256: bundle.alternativeSha256,
    assetRegistry: bundle.assetRegistry,
    materialRegistry: bundle.materialRegistry,
  };
  if (workerEnv === 'dev') {
    return {
      workerEnv: 'dev',
      expectedJobContext: bundle.expectedJobContext,
      ...shared,
    };
  }
  return {
    workerEnv,
    expectedJobContext: bundle.expectedJobContext,
    ...shared,
  };
}

export function buildStandardMaterialsLibrary(
  catalog: ValidCatalogSlice,
): SceneManifestDocument['materials_library'] {
  const byCode = new Map(catalog.materials.map((m) => [m.material_code, m]));
  const pick = (code: string): MaterialRegistryItem => {
    const found = byCode.get(code);
    if (!found) throw new Error(`Missing catalog material ${code}`);
    return found;
  };

  const entries: Array<[string, MaterialRegistryItem]> = [
    ['mat_plaster_warm_white', pick('MAT_PLASTER_WARM_WHITE')],
    ['mat_wood_oak_floor', pick('MAT_WOOD_OAK_FLOOR')],
    ['mat_walnut_frame', pick('MAT_WALNUT_FRAME')],
    ['mat_linen_beige', pick('MAT_LINEN_BEIGE')],
    ['mat_terrazzo_grey', pick('MAT_TERRAZZO_GREY')],
  ];

  return Object.fromEntries(
    entries.map(([key, m]) => [
      key,
      {
        registry_material_id: m.registry_material_id,
        name: m.name,
        base_color_hex: m.base_color_hex,
        roughness: m.roughness,
        metallic: m.metallic,
        albedo_texture_key: m.albedo_texture_key,
        normal_texture_key: m.normal_texture_key,
        uv_scale: m.uv_scale,
      },
    ]),
  );
}

export interface MutationOp {
  path: string;
  value?: unknown;
  delete?: boolean;
  push?: unknown;
  pop?: boolean;
}

export interface StructuralInvalidCase {
  case_id: string;
  description: string;
  schema_key: 'dss' | 'scene-manifest' | 'design-alternative' | 'asset-metadata' | 'material-registry';
  base_source: string;
  ops: MutationOp[];
  expected_valid: false;
}

export interface SemanticInvalidCase {
  case_id: string;
  description: string;
  base_bundle: string;
  worker_env: 'dev' | 'pilot' | 'production';
  ops: MutationOp[];
  expected: { rule_id: string; error_code: string };
}

export interface AssetApprovalInvalidCase {
  case_id: string;
  description: string;
  base_bundle: string;
  worker_env: 'dev' | 'pilot' | 'production';
  omit_asset_registry?: boolean;
  omit_material_registry?: boolean;
  clear_asset_registry?: boolean;
  registry_asset_ops?: Array<{ asset_id: string; path: string; value?: unknown; delete?: boolean }>;
  registry_material_ops?: Array<{ registry_material_id: string; path: string; value?: unknown; delete?: boolean }>;
  manifest_ops?: MutationOp[];
  alt_ops?: MutationOp[];
  expected: { rule_id: string; error_code: string };
  forbidden_error_codes?: string[];
}

export interface ExpectedContextInvalidCase {
  case_id: string;
  description: string;
  base_bundle: string;
  worker_env: 'dev' | 'pilot' | 'production';
  omit_expected_context?: boolean;
  clear_asset_registry?: boolean;
  context_ops?: MutationOp[];
  dss_ops?: MutationOp[];
  alt_ops?: MutationOp[];
  expected: { rule_id: string; error_code: string };
  forbidden_error_codes?: string[];
}

function setOrMutateAtPath(root: unknown, op: MutationOp): void {
  const parts = op.path.split('.');
  let curr: unknown = root;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (Array.isArray(curr)) {
      const idx = Number(key);
      if (!Number.isInteger(idx) || idx < 0 || idx >= curr.length) {
        throw new Error(`Invalid array index '${key}' in path '${op.path}'`);
      }
      curr = curr[idx];
    } else if (typeof curr === 'object' && curr !== null) {
      curr = (curr as Record<string, unknown>)[key];
    } else {
      throw new Error(`Cannot traverse '${key}' in path '${op.path}'`);
    }
  }

  const last = parts[parts.length - 1];
  if (Array.isArray(curr)) {
    const idx = Number(last);
    if (op.delete) {
      curr.splice(idx, 1);
    } else if (op.pop || op.push !== undefined) {
      throw new Error(`Use parent array path for push/pop in '${op.path}'`);
    } else {
      curr[idx] = deepClone(op.value);
    }
    return;
  }

  if (typeof curr !== 'object' || curr === null) {
    throw new Error(`Target parent is not object/array for '${op.path}'`);
  }
  const obj = curr as Record<string, unknown>;
  if (op.delete) {
    delete obj[last];
  } else if (op.push !== undefined) {
    const arr = obj[last];
    if (!Array.isArray(arr)) throw new Error(`Target '${op.path}' is not an array for push`);
    arr.push(deepClone(op.push));
  } else if (op.pop) {
    const arr = obj[last];
    if (!Array.isArray(arr)) throw new Error(`Target '${op.path}' is not an array for pop`);
    arr.pop();
  } else {
    obj[last] = deepClone(op.value);
  }
}

export function applyMutationOps<T>(source: T, ops: readonly MutationOp[]): T {
  const cloned = deepClone(source);
  for (const op of ops) {
    setOrMutateAtPath(cloned, op);
  }
  return cloned;
}

