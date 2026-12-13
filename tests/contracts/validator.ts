import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import Ajv2020, { type ValidateFunction, type ErrorObject } from 'ajv/dist/2020';
import addFormats from 'ajv-formats';
import {
  extractOpenRingVertices,
  hasSelfIntersection,
  isClosedRingValid,
  isPolygonStrictlyInside,
  pointInPolygon2D,
  pointOnPolygonBoundary,
  polygonAreaShoelace,
  polygonPerimeter,
  polygonsBoundariesIntersectOrTouch,
  polygonsOverlapOrTouch,
  validateDssOpeningPlacement,
  validateDssSemantics,
} from './dss-semantics';
import {
  convertDssToSceneManifestImpl,
  validateExpectedJobContext,
  validateManifestSemanticsImpl,
  type ConvertOptionsInput,
  type ExpectedJobContextValidationOptions,
} from './manifest-semantics';
export {
  validateExpectedJobContext,
  type ExpectedJobContextValidationOptions,
};
export {
  extractOpenRingVertices,
  hasSelfIntersection,
  isClosedRingValid,
  isPolygonStrictlyInside,
  pointInPolygon2D,
  pointOnPolygonBoundary,
  polygonAreaShoelace,
  polygonPerimeter,
  polygonsBoundariesIntersectOrTouch,
  polygonsOverlapOrTouch,
  validateDssOpeningPlacement,
  validateDssSemantics,
};
export {
  DEFAULT_CORNER_CLUSTER_TOLERANCE_M,
  MAX_CORNER_CLUSTER_DIAMETER_M,
  Z_OVERLAP_EPSILON_M,
  DISTANCE_BOUNDARY_EPSILON_M,
  clusterWallEndpoints,
  clusterCornerPoints,
  extractDssWallEndpoints,
  clusterDssWallCorners,
  type CornerEndpointKind,
  type WallEndpointInput,
  type CornerClusterMember,
  type CornerCluster,
  type CornerClusteringViolation,
  type CornerClusteringOptions,
  type CornerClusteringResult,
} from './corner-clustering';

export type WorkerEnv = 'dev' | 'pilot' | 'production';
export type Point2D = [number, number];
export type Point3D = [number, number, number];

export const MVP_PLANNER_SUPPORTED_ROOM_TYPES = [
  'living',
  'dining',
  'living_dining',
  'bedroom',
  'master_bedroom',
  'office',
] as const;

export type MvpPlannerSupportedRoomType = (typeof MVP_PLANNER_SUPPORTED_ROOM_TYPES)[number];

export const ROOM_TYPES = [
  ...MVP_PLANNER_SUPPORTED_ROOM_TYPES,
  'kitchen',
  'bathroom',
  'guest_bathroom',
  'entrance',
  'balcony',
  'laundry',
  'storage',
  'corridor',
  'reception',
  'meeting_room',
  'conference_room',
  'retail',
  'other',
] as const;

export type RoomType = (typeof ROOM_TYPES)[number];
export type PlannerRoomStatus = 'PLANNED' | 'NOT_SUPPORTED_IN_MVP' | 'INFEASIBLE';
export type DxfLayerCategory = 'walls' | 'doors' | 'windows' | 'columns' | 'dimensions' | 'mep' | 'ignore';
export type ValidationIssueCode =
  | 'UNITLESS_DXF'
  | 'UNSUPPORTED_DXF_INSUNITS'
  | 'UNCLOSED_ROOM_BOUNDARY'
  | 'WALL_GAP_DETECTED'
  | 'UNKNOWN_DOOR_SWING'
  | 'UNHOSTED_OPENING'
  | 'DEFAULT_HEIGHT_APPLIED'
  | 'OVERLAPPING_WALLS'
  | 'UNMAPPED_LAYER_ENTITIES'
  | 'UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE';
export type DesignRuleCode =
  | 'CONTAINMENT'
  | 'NO_OVERLAP'
  | 'DOOR_SWING_EXCLUSION'
  | 'CIRCULATION_PATH'
  | 'SERVICE_CLEARANCE'
  | 'WINDOW_LIGHTING'
  | 'MEP_CONSTRAINTS';
export type MaterialCategory = 'paint' | 'plaster' | 'wood' | 'tile' | 'marble' | 'fabric' | 'metal' | 'glass';
export type AssetCategory =
  | 'sofa'
  | 'armchair'
  | 'coffee_table'
  | 'side_table'
  | 'tv_unit'
  | 'dining_table'
  | 'dining_chair'
  | 'bed'
  | 'nightstand'
  | 'wardrobe'
  | 'desk'
  | 'office_chair'
  | 'lamp'
  | 'rug'
  | 'other';
export type AssetApprovalGateId =
  | 'GATE_1_TRANSFORM'
  | 'GATE_2_DIMENSIONS'
  | 'GATE_3_TOPOLOGY'
  | 'GATE_4_MATERIALS_UV'
  | 'GATE_5_GLB_FBX_PARITY'
  | 'GATE_6_LEGAL_OWNERSHIP';
export type SemanticRuleId =
  | 'SEM-01'
  | 'SEM-02'
  | 'SEM-03'
  | 'SEM-03B'
  | 'SEM-04'
  | 'SEM-05'
  | 'SEM-06'
  | 'SEM-07'
  | 'SEM-08'
  | 'SEM-09'
  | 'SEM-10'
  | 'SEM-11'
  | 'SEM-12'
  | 'SEM-13'
  | 'SEM-14'
  | 'SEM-15';

export const ERROR_CODES = [
  'UNAUTHORIZED_WORKER_CLIENT',
  'FORBIDDEN_TENANT_ACCESS',
  'INVALID_MANIFEST_SCHEMA',
  'UNCONFIRMED_PRODUCTION_GEOMETRY',
  'MOCK_INPUT_FORBIDDEN_IN_PROD',
  'DSS_HASH_MISMATCH',
  'MANIFEST_DSS_MISMATCH',
  'ALTERNATIVE_HASH_MISMATCH',
  'LAYOUT_RULE_VALIDATION_FAILED',
  'LAYOUT_INTEGRITY_MISMATCH',
  'INVALID_STORAGE_KEY',
  'ASSET_NOT_FOUND',
  'ASSET_INACTIVE',
  'ASSET_NOT_COMMERCIAL_APPROVED',
  'ALTERNATIVE_NOT_APPROVED',
  'MATERIAL_NOT_FOUND',
  'REFERENTIAL_INTEGRITY_ERROR',
  'UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE',
  'CAMERA_LIMIT_EXCEEDED',
  'CAMERA_OUTSIDE_ROOM',
  'NON_MANIFOLD_WALL_BOOLEAN',
  'STAGE_TIMEOUT',
  'QUEUE_TTL_EXPIRED',
  'JOB_TIMEOUT',
  'ASSET_REGISTRY_UNREACHABLE',
  'STORAGE_TRANSIENT_ERROR',
  'STORAGE_UPLOAD_FAILED',
  'BLENDER_PROCESS_CRASH',
  'OUT_OF_VRAM',
  'WORKER_LEASE_EXPIRED',
  'WORKER_LEASE_LOST',
  'JOB_ALREADY_TERMINAL',
  'IDEMPOTENCY_CONFLICT',
  'BLENDER_WORKER_UNAVAILABLE',
  'INTERNAL_ERROR',
] as const;

export type ErrorCode = (typeof ERROR_CODES)[number];

export interface ExpectedJobContext {
  organization_id: string;
  project_id: string;
  version_id: string;
  alternative_id: string;
  dss_id: string;
  dss_schema_version: '1.0.0';
}

export interface ConfirmedValue<T = number> {
  value: T;
  confirmed: boolean;
  value_source: 'dxf_measured' | 'default_preset' | 'user_entered';
  confirmed_by_user_id: string | null;
  confirmed_at: string | null;
  confirmation_event_id: string | null;
  bulk_action_id?: string | null;
}

export interface ConfirmedDoorSwing {
  swing_direction: 'left_in' | 'left_out' | 'right_in' | 'right_out' | 'sliding' | 'double' | 'unknown';
  hinge_side: 'start' | 'end' | 'both' | 'none' | 'unknown';
  swing_angle_deg: number;
  confirmed: boolean;
  value_source: 'dxf_measured' | 'default_preset' | 'user_entered';
  confirmed_by_user_id: string | null;
  confirmed_at: string | null;
  confirmation_event_id: string | null;
  bulk_action_id?: string | null;
}

export interface ConfirmedRoomBoundary {
  boundary_polygon_xy: Point2D[];
  hole_polygons_xy: Point2D[][];
  area_sqm: number;
  perimeter_m: number;
  confirmed: boolean;
  value_source: 'dxf_measured' | 'default_preset' | 'user_entered';
  confirmed_by_user_id: string | null;
  confirmed_at: string | null;
  confirmation_event_id: string | null;
  bulk_action_id?: string | null;
}

export interface ElementProvenance {
  source: 'dxf_auto' | 'user_edited' | 'mock_fixture';
  confirmation_status: 'unconfirmed' | 'confirmed' | 'flagged';
  confidence_score: number;
  source_entity_handles?: string[];
}

export interface CoordinateTransformation {
  source_coordinate_system: {
    handedness: 'right_handed';
    up_axis: 'Z';
    floor_plane: 'XY';
    source_origin_xy: Point2D;
  };
  source_units: 'mm' | 'cm' | 'm' | null;
  scale_factor: number | null;
  rotation_deg: number;
  rotation_convention: 'ccw_positive_around_plus_z';
  translation_m: Point2D;
  operation_order: 'scale_then_rotate_z_then_translate';
  formula: 'p_internal = scale * R(rotation_deg) * p_source + translation_m';
  inverse_formula: 'p_source = (1 / scale) * R(-rotation_deg) * (p_internal - translation_m)';
  coordinates_already_internal: true;
}

export interface DssFloor {
  floor_id: string;
  level_index: number;
  elevation_m: number;
  default_ceiling_height_m: ConfirmedValue<number>;
  slab_thickness_m: ConfirmedValue<number>;
  provenance: ElementProvenance;
}

export interface DssWall {
  wall_id: string;
  floor_id: string;
  geometry_type: 'centerline_pair' | 'closed_polyline';
  start_xy?: Point2D;
  end_xy?: Point2D;
  polygon_xy?: Point2D[];
  thickness_m: ConfirmedValue<number>;
  height_m: ConfirmedValue<number>;
  base_elevation_m: number;
  is_exterior?: boolean;
  layer_name: string;
  provenance: ElementProvenance;
}

export interface DssDoor {
  door_id: string;
  floor_id: string;
  host_wall_id: string | null;
  center_xy: Point2D;
  offset_along_wall_m: number;
  width_m: ConfirmedValue<number>;
  height_m: ConfirmedValue<number>;
  swing: ConfirmedDoorSwing;
  block_name?: string | null;
  provenance: ElementProvenance;
}

export interface DssWindow {
  window_id: string;
  floor_id: string;
  host_wall_id: string | null;
  center_xy: Point2D;
  offset_along_wall_m: number;
  width_m: ConfirmedValue<number>;
  sill_height_m: ConfirmedValue<number>;
  head_height_m: ConfirmedValue<number>;
  window_type: 'casement' | 'sliding' | 'fixed' | 'balcony_door' | 'unknown';
  block_name?: string | null;
  provenance: ElementProvenance;
}

export interface DssColumn {
  column_id: string;
  floor_id: string;
  shape: 'rectangular' | 'circular';
  center_xy: Point2D;
  rotation_deg: number;
  dimensions: {
    width_m?: ConfirmedValue<number>;
    depth_m?: ConfirmedValue<number>;
    diameter_m?: ConfirmedValue<number>;
  };
  height_m: ConfirmedValue<number>;
  provenance: ElementProvenance;
}

export interface DssRoom {
  room_id: string;
  floor_id: string;
  name: string;
  room_type: RoomType;
  boundary: ConfirmedRoomBoundary;
  ceiling_height_m: ConfirmedValue<number>;
  wall_ids: string[];
  door_ids: string[];
  window_ids: string[];
  mep_zones?: Array<{
    zone_id: string;
    mep_type: 'electrical_panel' | 'tv_outlet' | 'ac_drain' | 'plumbing';
    position_xy: Point2D;
    note: string;
  }>;
  provenance: ElementProvenance;
}

export interface DssDocument {
  schema_version: '1.0.0';
  dss_id: string;
  project_id: string;
  floor_plan_id: string;
  coordinate_system: {
    handedness: 'right_handed';
    up_axis: 'Z';
    floor_plane: 'XY';
    internal_unit: 'meters';
    origin_convention: 'wall_centerline_bbox_min_corner_at_0_0_0';
    transformation: CoordinateTransformation;
  };
  units: {
    detected_dxf_insunits: number;
    detected_unit_label: 'unitless' | 'inches' | 'feet' | 'mm' | 'cm' | 'm' | 'unsupported';
    confirmed_unit_label: 'mm' | 'cm' | 'm' | null;
    scale_factor_to_meters: number | null;
    unit_confirmation_required: boolean;
    unit_confirmed_by_human: boolean;
    confirmed_by_user_id: string | null;
    confirmed_at: string | null;
    confirmation_event_id: string | null;
  };
  source_metadata: {
    source_file_id: string;
    original_filename: string;
    file_sha256: string;
    dxf_version?: string;
    parser_engine: 'ezdxf' | 'mock_fixture';
    is_mock_fixture: boolean;
    layer_mapping: Record<string, DxfLayerCategory>;
    raw_bbox_meters_preview?: { width_m: number; depth_m: number };
  };
  geometry_validation: {
    status: 'pending_mapping' | 'extracted' | 'needs_review' | 'confirmed' | 'failed';
    human_confirmed: boolean;
    confirmed_by_user_id: string | null;
    confirmed_at: string | null;
    metrics: {
      floor_count: number;
      wall_count: number;
      door_count: number;
      window_count: number;
      column_count: number;
      room_count: number;
      open_gap_count: number;
      unmapped_entity_count: number;
    };
    issues: Array<{
      issue_id: string;
      severity: 'error' | 'warning' | 'ambiguity';
      code: ValidationIssueCode;
      message: string;
      affected_element_ids: string[];
      suggested_resolution?: string;
      resolved: boolean;
    }>;
  };
  floors: DssFloor[];
  walls: DssWall[];
  doors: DssDoor[];
  windows: DssWindow[];
  columns: DssColumn[];
  rooms: DssRoom[];
}

export interface DesignAlternativeDocument {
  schema_version: '1.0.0';
  alternative_id: string;
  organization_id: string;
  project_id: string;
  dss_id: string;
  dss_sha256: string;
  room_id: string;
  room_type: RoomType;
  planner_room_status: PlannerRoomStatus;
  name: string;
  strategy: 'balanced' | 'max_circulation' | 'cozy' | 'mock_fixture';
  rules_version: string;
  rule_validation_passed: boolean;
  rule_report: Array<{
    rule_code: DesignRuleCode;
    passed: boolean;
    measured_value: number | string | null;
    required_threshold: number | string | null;
    message: string;
  }>;
  approval_status: 'draft' | 'approved' | 'rejected';
  approved_by_user_id?: string | null;
  approved_at?: string | null;
  is_mock_fixture: boolean;
  placements: Array<{
    placement_id: string;
    asset_id: string;
    sku: string;
    instance_name: string;
    room_id: string;
    asset_storage_key: string;
    asset_format: 'blend' | 'glb';
    transform: {
      position_xyz: Point3D;
      rotation_euler_deg: Point3D;
      scale_xyz: [1, 1, 1];
    };
    material_slot_overrides: Record<string, string>;
    clearance_status: 'valid' | 'warning' | 'invalid';
  }>;
  created_at: string;
}

export interface MaterialRegistryItem {
  schema_version: '1.0.0';
  registry_material_id: string;
  material_code: string;
  name: string;
  category: MaterialCategory;
  base_color_hex: string;
  roughness: number;
  metallic: number;
  albedo_texture_key: string | null;
  normal_texture_key: string | null;
  albedo_texture_sha256?: string | null;
  normal_texture_sha256?: string | null;
  uv_scale: number;
  license: string;
  validation_status: 'draft' | 'approved' | 'rejected' | 'revoked';
  commercial_approved: boolean;
  created_at: string;
  updated_at: string;
}

export interface AssetMetadataItem {
  schema_version: '1.0.0';
  asset_id: string;
  sku: string;
  name: string;
  category: AssetCategory;
  style_tags: string[];
  room_types: RoomType[];
  dimensions_cm: { width_cm: number; depth_cm: number; height_cm: number };
  coordinate_convention: {
    origin: 'bottom_center';
    forward_axis: '+Y';
    up_axis: '+Z';
    units: 'meters';
    applied_scale: [1, 1, 1];
  };
  clearance_rules_cm: {
    front_cm: number;
    left_cm: number;
    right_cm: number;
    back_cm: number;
    requires_wall_back: boolean;
  };
  editable_materials: Array<{
    slot_name: string;
    display_label: string;
    default_registry_material_id: string;
  }>;
  files: Record<'blend' | 'glb' | 'fbx' | 'svg_2d', { storage_key: string; sha256: string; size_bytes: number }>;
  source_type: 'in_house_modeled' | 'licensed_commercial' | 'internal_dev_placeholder';
  author: string;
  license: string;
  validation_status: 'draft' | 'in_review' | 'approved' | 'rejected' | 'revoked';
  approval_audit: {
    reviewer_id: string;
    reviewed_at: string;
    gates: Array<{
      gate_id: AssetApprovalGateId;
      passed: boolean;
      evidence_ref: string;
      tool_used: string;
      blender_version: string;
    }>;
  } | null;
  revocation: {
    revoked_by: string;
    revoked_at: string;
    reason: string;
  } | null;
  commercial_approved: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface SceneManifestDocument {
  schema_version: '1.0.0';
  manifest_id: string;
  job_context: ExpectedJobContext;
  provenance_trace: {
    dss_storage_key: string;
    dss_sha256: string;
    alternative_storage_key: string;
    alternative_sha256: string;
    source_file_id: string;
    source_parser_engine: 'ezdxf' | 'mock_fixture';
    units_snapshot: {
      confirmed_unit_label: 'mm' | 'cm' | 'm';
      scale_factor_to_meters: number;
    };
    coordinate_transformation: CoordinateTransformation;
    source_element_counts: {
      floors: number;
      rooms: number;
      walls: number;
      doors: number;
      windows: number;
      columns: number;
    };
  };
  units_and_axes: {
    units: 'meters';
    handedness: 'right_handed';
    up_axis: 'Z';
    forward_axis: '+Y';
    unit_scale: 1.0;
  };
  architecture: {
    floors: Array<
      DssFloor & {
        source_dss_element_id: string;
        source_dss_element_type: 'floor';
        original_confirmation_status: ElementProvenance['confirmation_status'];
      }
    >;
    rooms: Array<
      Omit<DssRoom, 'mep_zones'> & {
        source_dss_element_id: string;
        source_dss_element_type: 'room';
        floor_material_id: string;
        ceiling_material_id: string;
        original_confirmation_status: ElementProvenance['confirmation_status'];
      }
    >;
    walls: Array<
      DssWall & {
        source_dss_element_id: string;
        source_dss_element_type: 'wall';
        material_id: string;
        original_confirmation_status: ElementProvenance['confirmation_status'];
      }
    >;
    openings: Array<{
      opening_id: string;
      source_dss_element_id: string;
      source_dss_element_type: 'door' | 'window';
      opening_type: 'door' | 'window';
      floor_id: string;
      host_wall_id: string;
      center_xy: Point2D;
      offset_along_wall_m: number;
      width_m: ConfirmedValue<number>;
      height_m?: ConfirmedValue<number>;
      swing?: ConfirmedDoorSwing;
      sill_height_m?: ConfirmedValue<number>;
      head_height_m?: ConfirmedValue<number>;
      window_type?: 'casement' | 'sliding' | 'fixed' | 'balcony_door' | 'unknown';
      block_name?: string | null;
      frame_material_id: string;
      original_confirmation_status: ElementProvenance['confirmation_status'];
      provenance: ElementProvenance;
    }>;
    columns: Array<
      DssColumn & {
        source_dss_element_id: string;
        source_dss_element_type: 'column';
        material_id: string;
        original_confirmation_status: ElementProvenance['confirmation_status'];
      }
    >;
  };
  materials_library: Record<
    string,
    {
      registry_material_id: string;
      name: string;
      base_color_hex: string;
      roughness: number;
      metallic: number;
      albedo_texture_key: string | null;
      normal_texture_key: string | null;
      uv_scale: number;
    }
  >;
  assets_manifest: Array<{
    placement_id: string;
    asset_id: string;
    sku: string;
    instance_name: string;
    room_id: string;
    asset_storage_key: string;
    asset_format: 'blend' | 'glb';
    transform: {
      position_xyz: Point3D;
      rotation_euler_deg: Point3D;
      scale_xyz: [1, 1, 1];
    };
    material_slot_overrides: Record<string, string>;
  }>;
  lighting: {
    sky_preset: 'nishita_daylight' | 'overcast_soft' | 'warm_evening';
    sun_elevation_deg: number;
    sun_azimuth_deg: number;
    sun_strength: number;
    interior_lights: Array<{
      light_id: string;
      room_id: string;
      light_type: 'AREA' | 'POINT' | 'SPOT';
      position_xyz: Point3D;
      target_xyz?: Point3D;
      power_watts: number;
      color_temp_k: number;
      size_m?: number;
    }>;
  };
  cameras: Array<{
    camera_id: string;
    name: string;
    room_id: string;
    position_xyz: Point3D;
    target_xyz: Point3D;
    focal_length_mm: number;
  }>;
  scene_settings: {
    collections: {
      architecture: '01_Architecture';
      openings: '02_Openings';
      furniture: '03_Furniture';
      lighting_cameras: '04_Lighting_Cameras';
    };
    wall_corner_join_rule: 'CORNER_EXTERIOR_SQUARE_CAP';
    interchange_profile: 'blender_and_3dsmax_fbx' | 'blender_only';
    pack_textures_in_blend: boolean;
  };
  export_requirements: {
    formats: Array<'blend' | 'glb' | 'fbx'>;
    fbx_options: {
      interchange_test_status: 'unverified_tbd' | 'verified_3dsmax';
      axis_forward: '-Z' | 'Y' | '-Y' | 'Z' | 'X' | '-X' | null;
      axis_up: 'Y' | 'Z' | '-Y' | '-Z' | null;
      apply_unit_scale: boolean;
      embed_textures: boolean;
    };
    render_options: {
      enabled: boolean;
      engine: 'CYCLES' | 'BLENDER_EEVEE_NEXT';
      quality_preset: 'draft_review' | 'studio_review';
      resolution_w: number;
      resolution_h: number;
      samples: number;
      image_format: 'PNG' | 'WEBP';
      timeout_seconds: number;
    };
  };
}

export interface SemanticViolation {
  rule_id: SemanticRuleId;
  error_code: ErrorCode;
  message: string;
}

export function isValidErrorCode(code: string): code is ErrorCode {
  return (ERROR_CODES as readonly string[]).includes(code);
}

export function assertValidWorkerEnv(workerEnv: WorkerEnv): void {
  if (workerEnv !== 'dev' && workerEnv !== 'pilot' && workerEnv !== 'production') {
    throw new Error(`Invalid workerEnv: ${String(workerEnv)}`);
  }
}

export type SchemaKey =
  | 'common'
  | 'dss'
  | 'scene-manifest'
  | 'design-alternative'
  | 'asset-metadata'
  | 'material-registry';

const SCHEMA_FILES: Record<SchemaKey, string> = {
  common: 'common.v1.schema.json',
  dss: 'dss.v1.schema.json',
  'scene-manifest': 'scene-manifest.v1.schema.json',
  'design-alternative': 'design-alternative.v1.schema.json',
  'asset-metadata': 'asset-metadata.v1.schema.json',
  'material-registry': 'material-registry.v1.schema.json',
};

export const DESIGNOO_UUIDV5_NAMESPACE = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';
const EPSILON = 1e-6;

export function getRepoRoot(): string {
  return path.resolve(import.meta.dirname, '..', '..');
}

export function createContractValidators(schemasDir = path.join(getRepoRoot(), 'contracts', 'schemas')): {
  ajv: Ajv2020;
  validators: Record<SchemaKey, ValidateFunction>;
} {
  const ajv = new Ajv2020({
    allErrors: true,
    strict: false,
    validateFormats: true,
  });
  addFormats(ajv);

  const loaded: Record<string, Record<string, unknown>> = {};
  for (const [key, filename] of Object.entries(SCHEMA_FILES) as Array<[SchemaKey, string]>) {
    const schemaPath = path.join(schemasDir, filename);
    const parsed = JSON.parse(fs.readFileSync(schemaPath, 'utf8')) as Record<string, unknown>;
    loaded[key] = parsed;
    ajv.addSchema(parsed, parsed.$id as string);
  }

  const validators = {} as Record<SchemaKey, ValidateFunction>;
  for (const key of Object.keys(SCHEMA_FILES) as SchemaKey[]) {
    const id = loaded[key].$id as string;
    const validate = ajv.getSchema(id);
    if (!validate) {
      throw new Error(`Failed to load schema validator for ${key} (${id})`);
    }
    validators[key] = validate;
  }

  return { ajv, validators };
}

export function formatAjvErrors(errors: ErrorObject[] | null | undefined): string {
  if (!errors || errors.length === 0) return 'none';
  return errors.map((e) => `${e.instancePath || '/'} ${e.message ?? ''}`).join('; ');
}

/**
 * RFC 8785 JSON Canonicalization Scheme (JCS).
 * ECMAScript JSON number/string serialization + lexicographic UTF-16 code-unit key sorting.
 */
export function canonicalizeJcs(value: unknown): string {
  if (value === null) return 'null';
  const t = typeof value;
  if (t === 'boolean') return value ? 'true' : 'false';
  if (t === 'number') {
    const n = value as number;
    if (!Number.isFinite(n)) {
      throw new Error(`RFC 8785 forbids non-finite numbers: ${n}`);
    }
    return Object.is(n, -0) ? '0' : JSON.stringify(n);
  }
  if (t === 'string') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => (item === undefined ? 'null' : canonicalizeJcs(item))).join(',')}]`;
  }
  if (t === 'object') {
    const obj = value as Record<string, unknown>;
    const keys = Object.keys(obj)
      .filter((k) => obj[k] !== undefined)
      .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalizeJcs(obj[k])}`).join(',')}}`;
  }
  throw new Error(`Unsupported JCS value type: ${t}`);
}

export function sha256Hex(input: string | Buffer): string {
  return crypto.createHash('sha256').update(input).digest('hex');
}

export function uuidToBytes(uuid: string): Buffer {
  const clean = uuid.replace(/-/g, '');
  if (!/^[0-9a-fA-F]{32}$/.test(clean)) {
    throw new Error(`Invalid UUID: ${uuid}`);
  }
  return Buffer.from(clean, 'hex');
}

export function bytesToUuid(buf: Buffer): string {
  const hex = buf.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

export function uuidv5(namespaceUuid: string, name: string): string {
  const nsBytes = uuidToBytes(namespaceUuid);
  const nameBytes = Buffer.from(name, 'utf8');
  const hash = crypto.createHash('sha1').update(Buffer.concat([nsBytes, nameBytes])).digest();
  const out = Buffer.from(hash.subarray(0, 16));
  out[6] = (out[6] & 0x0f) | 0x50; // version 5
  out[8] = (out[8] & 0x3f) | 0x80; // variant RFC 4122
  return bytesToUuid(out);
}

export function deriveManifestId(
  projectId: string,
  versionId: string,
  alternativeId: string,
  dssSha256: string,
  alternativeSha256: string,
): string {
  const payload = `${projectId}:${versionId}:${alternativeId}:${dssSha256}:${alternativeSha256}`;
  return uuidv5(DESIGNOO_UUIDV5_NAMESPACE, payload);
}

export function applyTransform(
  pointSource: Point2D,
  scale: number,
  rotationDeg: number,
  translationM: Point2D,
): Point2D {
  const rad = (rotationDeg * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  const sx = scale * pointSource[0];
  const sy = scale * pointSource[1];
  return [
    sx * cos - sy * sin + translationM[0],
    sx * sin + sy * cos + translationM[1],
  ];
}

export function invertTransform(
  pointInternal: Point2D,
  scale: number,
  rotationDeg: number,
  translationM: Point2D,
): Point2D {
  const dx = pointInternal[0] - translationM[0];
  const dy = pointInternal[1] - translationM[1];
  const rad = (-rotationDeg * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  const invScale = 1 / scale;
  return [
    invScale * (dx * cos - dy * sin),
    invScale * (dx * sin + dy * cos),
  ];
}

export function computeWallCornerCap(
  wallA: { start_xy: Point2D; end_xy: Point2D; thickness_m: number },
  wallB: { start_xy: Point2D; end_xy: Point2D; thickness_m: number },
): {
  centerline_bbox: { min_x: number; min_y: number; max_x: number; max_y: number };
  outer_face_bbox: { min_x: number; min_y: number; max_x: number; max_y: number };
  corner_cap_polygon_xy: Point2D[];
} {
  const pts = [wallA.start_xy, wallA.end_xy, wallB.start_xy, wallB.end_xy];
  const minX = Math.min(...pts.map((p) => p[0]));
  const minY = Math.min(...pts.map((p) => p[1]));
  const maxX = Math.max(...pts.map((p) => p[0]));
  const maxY = Math.max(...pts.map((p) => p[1]));

  // Find shared endpoint within 0.010 m
  const endpointsA = [wallA.start_xy, wallA.end_xy];
  const endpointsB = [wallB.start_xy, wallB.end_xy];
  let shared: Point2D | null = null;
  for (const a of endpointsA) {
    for (const b of endpointsB) {
      if (Math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.01) {
        shared = a;
        break;
      }
    }
    if (shared) break;
  }
  if (!shared) {
    throw new Error('Walls do not share a corner vertex within 0.010 m');
  }

  const isHorizontal = (w: { start_xy: Point2D; end_xy: Point2D }) =>
    Math.abs(w.end_xy[1] - w.start_xy[1]) <= Math.abs(w.end_xy[0] - w.start_xy[0]);
  const hWall = isHorizontal(wallA) ? wallA : wallB;
  const vWall = isHorizontal(wallA) ? wallB : wallA;

  const halfX = vWall.thickness_m / 2;
  const halfY = hWall.thickness_m / 2;
  const [cx, cy] = shared;

  const cap: Point2D[] = [
    [cx - halfX, cy - halfY],
    [cx + halfX, cy - halfY],
    [cx + halfX, cy + halfY],
    [cx - halfX, cy + halfY],
    [cx - halfX, cy - halfY],
  ];

  // Outer face bbox across walls + cap
  const wallBox = (w: { start_xy: Point2D; end_xy: Point2D; thickness_m: number }) => {
    const dx = w.end_xy[0] - w.start_xy[0];
    const dy = w.end_xy[1] - w.start_xy[1];
    const len = Math.hypot(dx, dy);
    const nx = (-dy / len) * (w.thickness_m / 2);
    const ny = (dx / len) * (w.thickness_m / 2);
    return [
      [w.start_xy[0] + nx, w.start_xy[1] + ny],
      [w.start_xy[0] - nx, w.start_xy[1] - ny],
      [w.end_xy[0] + nx, w.end_xy[1] + ny],
      [w.end_xy[0] - nx, w.end_xy[1] - ny],
    ] as Point2D[];
  };
  const allOuter = [...wallBox(wallA), ...wallBox(wallB), ...cap];

  return {
    centerline_bbox: { min_x: minX, min_y: minY, max_x: maxX, max_y: maxY },
    outer_face_bbox: {
      min_x: Math.min(...allOuter.map((p) => p[0])),
      min_y: Math.min(...allOuter.map((p) => p[1])),
      max_x: Math.max(...allOuter.map((p) => p[0])),
      max_y: Math.max(...allOuter.map((p) => p[1])),
    },
    corner_cap_polygon_xy: cap,
  };
}

export interface ManifestValidationContextBase {
  authoritativeDss?: DssDocument;
  authoritativeDssSha256?: string;
  authoritativeAlternative?: DesignAlternativeDocument;
  authoritativeAlternativeSha256?: string;
  assetRegistry?: Record<string, AssetMetadataItem>;
  materialRegistry?: Record<string, MaterialRegistryItem>;
}

export type ManifestValidationContext =
  | (ManifestValidationContextBase & {
      workerEnv: 'dev';
      expectedJobContext?: ExpectedJobContext;
    })
  | (ManifestValidationContextBase & {
      workerEnv: 'pilot' | 'production';
      expectedJobContext: ExpectedJobContext;
    });

export function validateManifestSemantics(
  manifest: SceneManifestDocument,
  ctx: ManifestValidationContext,
): SemanticViolation[] {
  return validateManifestSemanticsImpl(manifest, ctx);
}

export type ConvertOptions = ConvertOptionsInput;

export function convertDssToSceneManifest(
  dss: DssDocument,
  alternative: DesignAlternativeDocument,
  options: ConvertOptions,
): SceneManifestDocument {
  return convertDssToSceneManifestImpl(dss, alternative, options);
}
