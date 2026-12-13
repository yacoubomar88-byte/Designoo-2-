from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

WorkerEnv = Literal["dev", "pilot", "production"]
WORKER_ENVS: tuple[WorkerEnv, ...] = ("dev", "pilot", "production")

MVP_PLANNER_SUPPORTED_ROOM_TYPES: tuple[str, ...] = (
    "living",
    "dining",
    "living_dining",
    "bedroom",
    "master_bedroom",
    "office",
)

ROOM_TYPES: tuple[str, ...] = (
    *MVP_PLANNER_SUPPORTED_ROOM_TYPES,
    "kitchen",
    "bathroom",
    "guest_bathroom",
    "entrance",
    "balcony",
    "laundry",
    "storage",
    "corridor",
    "reception",
    "meeting_room",
    "conference_room",
    "retail",
    "other",
)

RoomType = Literal[
    "living",
    "dining",
    "living_dining",
    "bedroom",
    "master_bedroom",
    "office",
    "kitchen",
    "bathroom",
    "guest_bathroom",
    "entrance",
    "balcony",
    "laundry",
    "storage",
    "corridor",
    "reception",
    "meeting_room",
    "conference_room",
    "retail",
    "other",
]

PLANNER_ROOM_STATUSES: tuple[str, ...] = ("PLANNED", "NOT_SUPPORTED_IN_MVP", "INFEASIBLE")
PlannerRoomStatus = Literal["PLANNED", "NOT_SUPPORTED_IN_MVP", "INFEASIBLE"]

DXF_LAYER_CATEGORIES: tuple[str, ...] = (
    "walls",
    "doors",
    "windows",
    "columns",
    "dimensions",
    "mep",
    "ignore",
)
DxfLayerCategory = Literal["walls", "doors", "windows", "columns", "dimensions", "mep", "ignore"]

VALIDATION_ISSUE_CODES: tuple[str, ...] = (
    "UNITLESS_DXF",
    "UNSUPPORTED_DXF_INSUNITS",
    "UNCLOSED_ROOM_BOUNDARY",
    "WALL_GAP_DETECTED",
    "UNKNOWN_DOOR_SWING",
    "UNHOSTED_OPENING",
    "DEFAULT_HEIGHT_APPLIED",
    "OVERLAPPING_WALLS",
    "UNMAPPED_LAYER_ENTITIES",
    "UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE",
)
ValidationIssueCode = Literal[
    "UNITLESS_DXF",
    "UNSUPPORTED_DXF_INSUNITS",
    "UNCLOSED_ROOM_BOUNDARY",
    "WALL_GAP_DETECTED",
    "UNKNOWN_DOOR_SWING",
    "UNHOSTED_OPENING",
    "DEFAULT_HEIGHT_APPLIED",
    "OVERLAPPING_WALLS",
    "UNMAPPED_LAYER_ENTITIES",
    "UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE",
]

DESIGN_RULE_CODES: tuple[str, ...] = (
    "CONTAINMENT",
    "NO_OVERLAP",
    "DOOR_SWING_EXCLUSION",
    "CIRCULATION_PATH",
    "SERVICE_CLEARANCE",
    "WINDOW_LIGHTING",
    "MEP_CONSTRAINTS",
)
DesignRuleCode = Literal[
    "CONTAINMENT",
    "NO_OVERLAP",
    "DOOR_SWING_EXCLUSION",
    "CIRCULATION_PATH",
    "SERVICE_CLEARANCE",
    "WINDOW_LIGHTING",
    "MEP_CONSTRAINTS",
]

MATERIAL_CATEGORIES: tuple[str, ...] = (
    "paint",
    "plaster",
    "wood",
    "tile",
    "marble",
    "fabric",
    "metal",
    "glass",
)
MaterialCategory = Literal["paint", "plaster", "wood", "tile", "marble", "fabric", "metal", "glass"]

ASSET_CATEGORIES: tuple[str, ...] = (
    "sofa",
    "armchair",
    "coffee_table",
    "side_table",
    "tv_unit",
    "dining_table",
    "dining_chair",
    "bed",
    "nightstand",
    "wardrobe",
    "desk",
    "office_chair",
    "lamp",
    "rug",
    "other",
)
AssetCategory = Literal[
    "sofa",
    "armchair",
    "coffee_table",
    "side_table",
    "tv_unit",
    "dining_table",
    "dining_chair",
    "bed",
    "nightstand",
    "wardrobe",
    "desk",
    "office_chair",
    "lamp",
    "rug",
    "other",
]

ASSET_APPROVAL_GATE_IDS: tuple[str, ...] = (
    "GATE_1_TRANSFORM",
    "GATE_2_DIMENSIONS",
    "GATE_3_TOPOLOGY",
    "GATE_4_MATERIALS_UV",
    "GATE_5_GLB_FBX_PARITY",
    "GATE_6_LEGAL_OWNERSHIP",
)
AssetApprovalGateId = Literal[
    "GATE_1_TRANSFORM",
    "GATE_2_DIMENSIONS",
    "GATE_3_TOPOLOGY",
    "GATE_4_MATERIALS_UV",
    "GATE_5_GLB_FBX_PARITY",
    "GATE_6_LEGAL_OWNERSHIP",
]

SEMANTIC_RULE_IDS: tuple[str, ...] = (
    "SEM-01",
    "SEM-02",
    "SEM-03",
    "SEM-03B",
    "SEM-04",
    "SEM-05",
    "SEM-06",
    "SEM-07",
    "SEM-08",
    "SEM-09",
    "SEM-10",
    "SEM-11",
    "SEM-12",
    "SEM-13",
    "SEM-14",
    "SEM-15",
)
SemanticRuleId = Literal[
    "SEM-01",
    "SEM-02",
    "SEM-03",
    "SEM-03B",
    "SEM-04",
    "SEM-05",
    "SEM-06",
    "SEM-07",
    "SEM-08",
    "SEM-09",
    "SEM-10",
    "SEM-11",
    "SEM-12",
    "SEM-13",
    "SEM-14",
    "SEM-15",
]

ERROR_CODES: tuple[str, ...] = (
    "UNAUTHORIZED_WORKER_CLIENT",
    "FORBIDDEN_TENANT_ACCESS",
    "INVALID_MANIFEST_SCHEMA",
    "UNCONFIRMED_PRODUCTION_GEOMETRY",
    "MOCK_INPUT_FORBIDDEN_IN_PROD",
    "DSS_HASH_MISMATCH",
    "MANIFEST_DSS_MISMATCH",
    "ALTERNATIVE_HASH_MISMATCH",
    "LAYOUT_RULE_VALIDATION_FAILED",
    "LAYOUT_INTEGRITY_MISMATCH",
    "INVALID_STORAGE_KEY",
    "ASSET_NOT_FOUND",
    "ASSET_INACTIVE",
    "ASSET_NOT_COMMERCIAL_APPROVED",
    "ALTERNATIVE_NOT_APPROVED",
    "MATERIAL_NOT_FOUND",
    "REFERENTIAL_INTEGRITY_ERROR",
    "UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE",
    "CAMERA_LIMIT_EXCEEDED",
    "CAMERA_OUTSIDE_ROOM",
    "NON_MANIFOLD_WALL_BOOLEAN",
    "STAGE_TIMEOUT",
    "QUEUE_TTL_EXPIRED",
    "JOB_TIMEOUT",
    "ASSET_REGISTRY_UNREACHABLE",
    "STORAGE_TRANSIENT_ERROR",
    "STORAGE_UPLOAD_FAILED",
    "BLENDER_PROCESS_CRASH",
    "OUT_OF_VRAM",
    "WORKER_LEASE_EXPIRED",
    "WORKER_LEASE_LOST",
    "JOB_ALREADY_TERMINAL",
    "IDEMPOTENCY_CONFLICT",
    "BLENDER_WORKER_UNAVAILABLE",
    "INTERNAL_ERROR",
)

ErrorCode = Literal[
    "UNAUTHORIZED_WORKER_CLIENT",
    "FORBIDDEN_TENANT_ACCESS",
    "INVALID_MANIFEST_SCHEMA",
    "UNCONFIRMED_PRODUCTION_GEOMETRY",
    "MOCK_INPUT_FORBIDDEN_IN_PROD",
    "DSS_HASH_MISMATCH",
    "MANIFEST_DSS_MISMATCH",
    "ALTERNATIVE_HASH_MISMATCH",
    "LAYOUT_RULE_VALIDATION_FAILED",
    "LAYOUT_INTEGRITY_MISMATCH",
    "INVALID_STORAGE_KEY",
    "ASSET_NOT_FOUND",
    "ASSET_INACTIVE",
    "ASSET_NOT_COMMERCIAL_APPROVED",
    "ALTERNATIVE_NOT_APPROVED",
    "MATERIAL_NOT_FOUND",
    "REFERENTIAL_INTEGRITY_ERROR",
    "UNSUPPORTED_HOST_WALL_GEOMETRY_TYPE",
    "CAMERA_LIMIT_EXCEEDED",
    "CAMERA_OUTSIDE_ROOM",
    "NON_MANIFOLD_WALL_BOOLEAN",
    "STAGE_TIMEOUT",
    "QUEUE_TTL_EXPIRED",
    "JOB_TIMEOUT",
    "ASSET_REGISTRY_UNREACHABLE",
    "STORAGE_TRANSIENT_ERROR",
    "STORAGE_UPLOAD_FAILED",
    "BLENDER_PROCESS_CRASH",
    "OUT_OF_VRAM",
    "WORKER_LEASE_EXPIRED",
    "WORKER_LEASE_LOST",
    "JOB_ALREADY_TERMINAL",
    "IDEMPOTENCY_CONFLICT",
    "BLENDER_WORKER_UNAVAILABLE",
    "INTERNAL_ERROR",
]

UNIT_SCALE_BY_LABEL: dict[str, float] = {
    "mm": 0.001,
    "cm": 0.01,
    "m": 1.0,
}


@dataclass(frozen=True, slots=True)
class SemanticViolation:
    rule_id: SemanticRuleId | str
    error_code: ErrorCode | str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "rule_id": self.rule_id,
            "error_code": self.error_code,
            "message": self.message,
        }


def is_valid_error_code(code: Any) -> bool:
    return isinstance(code, str) and code in ERROR_CODES


def assert_valid_worker_env(worker_env: Any) -> None:
    if worker_env not in WORKER_ENVS:
        raise ValueError(f"Invalid workerEnv: {worker_env}")
