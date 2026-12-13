import fs from 'node:fs';
import {
  DESIGNOO_UUIDV5_NAMESPACE,
  ERROR_CODES,
  MVP_PLANNER_SUPPORTED_ROOM_TYPES,
  ROOM_TYPES,
  canonicalizeJcs,
  clusterDssWallCorners,
  clusterWallEndpoints,
  computeWallCornerCap,
  convertDssToSceneManifest,
  createContractValidators,
  deriveManifestId,
  sha256Hex,
  uuidv5,
  validateDssSemantics,
  validateExpectedJobContext,
  validateManifestSemantics,
  type ConvertOptions,
  type ManifestValidationContext,
  type SchemaKey,
  type SemanticViolation,
} from './validator';

interface EvalTask {
  id: string;
  op:
    | 'constants'
    | 'jcs'
    | 'uuidv5'
    | 'derive_manifest_id'
    | 'schema'
    | 'corner_cap'
    | 'corner_cluster'
    | 'dss_cluster'
    | 'dss_validate'
    | 'manifest_validate'
    | 'expected_context'
    | 'convert';
  payload: Record<string, unknown>;
}

const { validators } = createContractValidators();

function mapViolations(vs: readonly SemanticViolation[]): Array<{ rule_id: string; error_code: string; message: string }> {
  return vs.map((v) => ({
    rule_id: v.rule_id,
    error_code: v.error_code,
    message: v.message,
  }));
}

function runTask(task: EvalTask): unknown {
  const p = task.payload;
  switch (task.op) {
    case 'constants':
      return {
        error_codes: [...ERROR_CODES],
        mvp_planner_supported_room_types: [...MVP_PLANNER_SUPPORTED_ROOM_TYPES],
        room_types: [...ROOM_TYPES],
        designoo_uuidv5_namespace: DESIGNOO_UUIDV5_NAMESPACE,
      };

    case 'jcs': {
      try {
        const canonical = canonicalizeJcs(p.value);
        return { ok: true, canonical, sha256: sha256Hex(canonical) };
      } catch (err) {
        return { ok: false, error: (err as Error).message };
      }
    }

    case 'uuidv5':
      return { uuid: uuidv5(p.namespace as string, p.name as string) };

    case 'derive_manifest_id':
      return {
        manifest_id: deriveManifestId(
          p.project_id as string,
          p.version_id as string,
          p.alternative_id as string,
          p.dss_sha256 as string,
          p.alternative_sha256 as string,
        ),
      };

    case 'schema': {
      const key = p.schema_key as SchemaKey;
      const fn = validators[key];
      const valid = Boolean(fn(p.instance));
      return { valid };
    }

    case 'corner_cap':
      return computeWallCornerCap(
        p.wall_a as { start_xy: [number, number]; end_xy: [number, number]; thickness_m: number },
        p.wall_b as { start_xy: [number, number]; end_xy: [number, number]; thickness_m: number },
      );

    case 'corner_cluster':
      return clusterWallEndpoints(
        p.endpoints as Parameters<typeof clusterWallEndpoints>[0],
        p.options as Parameters<typeof clusterWallEndpoints>[1],
      );

    case 'dss_cluster':
      return clusterDssWallCorners(
        p.dss as Parameters<typeof clusterDssWallCorners>[0],
        p.options as Parameters<typeof clusterDssWallCorners>[1],
      );

    case 'dss_validate':
      return {
        violations: mapViolations(
          validateDssSemantics(
            p.dss as Parameters<typeof validateDssSemantics>[0],
            p.worker_env as Parameters<typeof validateDssSemantics>[1],
          ),
        ),
      };

    case 'expected_context':
      return {
        violations: mapViolations(
          validateExpectedJobContext(
            p.expected,
            p.options as Parameters<typeof validateExpectedJobContext>[1],
          ),
        ),
      };

    case 'manifest_validate':
      return {
        violations: mapViolations(
          validateManifestSemantics(
            p.manifest as Parameters<typeof validateManifestSemantics>[0],
            p.ctx as ManifestValidationContext,
          ),
        ),
      };

    case 'convert': {
      try {
        const manifest = convertDssToSceneManifest(
          p.dss as Parameters<typeof convertDssToSceneManifest>[0],
          p.alternative as Parameters<typeof convertDssToSceneManifest>[1],
          p.options as ConvertOptions,
        );
        const jcs = canonicalizeJcs(manifest);
        return {
          ok: true,
          manifest_id: manifest.manifest_id,
          jcs,
          sha256: sha256Hex(jcs),
        };
      } catch (err) {
        const msg = (err as Error).message;
        const matched = msg.match(/^([A-Z0-9_]+):/);
        return {
          ok: false,
          error_code: matched ? matched[1] : null,
          message: msg,
        };
      }
    }
  }
}

const rawInput = fs.readFileSync(0, 'utf8');
const tasks = JSON.parse(rawInput) as EvalTask[];
const results: Record<string, unknown> = {};
for (const task of tasks) {
  results[task.id] = runTask(task);
}
process.stdout.write(Buffer.from(JSON.stringify(results), 'utf8'));
