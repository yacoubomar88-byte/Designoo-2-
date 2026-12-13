from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, BinaryIO, Literal

from designoo_contracts.canonical import canonicalize_jcs
from designoo_dxf.diagnostics import DxfDiagnostic

DxfInspectionStatus = Literal["ok", "ok_with_warnings", "rejected"]
DxfUnitStatus = Literal["known_metric", "known_imperial", "unitless", "unsupported", "missing"]
DxfDetectedUnitLabel = Literal["mm", "cm", "m", "inches", "feet", "unitless", "unsupported", "missing"]

DEFAULT_MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_ENTITIES = 250_000
DEFAULT_MAX_BLOCKS = 10_000
DEFAULT_MAX_LAYERS = 5_000

DEFAULT_SUPPORTED_DXF_VERSIONS: tuple[str, ...] = (
    "AC1015",  # AutoCAD 2000
    "AC1018",  # AutoCAD 2004
    "AC1021",  # AutoCAD 2007
    "AC1024",  # AutoCAD 2010
    "AC1027",  # AutoCAD 2013
    "AC1032",  # AutoCAD 2018+
)

DEFAULT_LEGACY_WARNING_DXF_VERSIONS: tuple[str, ...] = (
    "AC1009",  # AutoCAD R12
    "AC1012",  # AutoCAD R13
    "AC1014",  # AutoCAD R14
)

DEFAULT_ARCHITECTURAL_LAYER_HINTS: tuple[str, ...] = (
    "WALL",
    "WALLS",
    "A-WALL",
    "DOOR",
    "DOORS",
    "A-DOOR",
    "WIN",
    "WINDOW",
    "WINDOWS",
    "A-GLAZ",
    "COL",
    "COLUMN",
    "COLUMNS",
    "A-COLS",
    "ROOM",
    "ROOMS",
    "AREA",
)

SUPPORTED_ARCHITECTURE_ENTITY_TYPES: tuple[str, ...] = (
    "ARC",
    "ATTDEF",
    "ATTRIB",
    "CIRCLE",
    "DIMENSION",
    "ELLIPSE",
    "HATCH",
    "INSERT",
    "LEADER",
    "LINE",
    "LWPOLYLINE",
    "MLEADER",
    "MTEXT",
    "POINT",
    "POLYLINE",
    "SOLID",
    "SPLINE",
    "TEXT",
)

SUSPICIOUS_ENTITY_TYPES: tuple[str, ...] = (
    "ACAD_PROXY_ENTITY",
    "DGNUNDERLAY",
    "DWFUNDERLAY",
    "IMAGE",
    "OLE2FRAME",
    "PDFUNDERLAY",
    "PROXY_ENTITY",
    "UNDERLAY",
)

UNSUPPORTED_GEOMETRY_ENTITY_TYPES: tuple[str, ...] = (
    "3DFACE",
    "3DSOLID",
    "BODY",
    "MESH",
    "MULTILEADER",
    "RAY",
    "REGION",
    "SURFACE",
    "TRACE",
    "VERTEX",
    "WIPEOUT",
    "XLINE",
)


@dataclass(frozen=True, slots=True)
class DxfInput:
    """In-memory or read-only binary stream DXF wrapper without raw host path exposure."""

    content: bytes | bytearray | memoryview | BinaryIO
    original_filename: str = "uploaded.dxf"


@dataclass(frozen=True, slots=True)
class DxfInspectionConfig:
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES
    max_entities: int = DEFAULT_MAX_ENTITIES
    max_blocks: int = DEFAULT_MAX_BLOCKS
    max_layers: int = DEFAULT_MAX_LAYERS
    supported_versions: tuple[str, ...] = DEFAULT_SUPPORTED_DXF_VERSIONS
    legacy_warning_versions: tuple[str, ...] = DEFAULT_LEGACY_WARNING_DXF_VERSIONS
    architectural_layer_hints: tuple[str, ...] = DEFAULT_ARCHITECTURAL_LAYER_HINTS

    def __post_init__(self) -> None:
        if self.max_file_size_bytes <= 0:
            raise ValueError("max_file_size_bytes must be > 0")
        if self.max_entities <= 0:
            raise ValueError("max_entities must be > 0")
        if self.max_blocks <= 0:
            raise ValueError("max_blocks must be > 0")
        if self.max_layers <= 0:
            raise ValueError("max_layers must be > 0")


@dataclass(frozen=True, slots=True)
class DxfVersionInfo:
    acadver: str | None
    label: str | None
    is_supported: bool
    is_legacy: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "acadver": self.acadver,
            "label": self.label,
            "is_supported": self.is_supported,
            "is_legacy": self.is_legacy,
        }


@dataclass(frozen=True, slots=True)
class DxfUnitInfo:
    insunits_raw: int | None
    detected_unit_label: DxfDetectedUnitLabel
    unit_status: DxfUnitStatus
    scale_factor_to_meters: float | None
    unit_confirmation_required: bool
    measurement_raw: int | None
    measurement_label: Literal["metric", "imperial", "unknown"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "insunits_raw": self.insunits_raw,
            "detected_unit_label": self.detected_unit_label,
            "unit_status": self.unit_status,
            "scale_factor_to_meters": self.scale_factor_to_meters,
            "unit_confirmation_required": self.unit_confirmation_required,
            "measurement_raw": self.measurement_raw,
            "measurement_label": self.measurement_label,
        }


@dataclass(frozen=True, slots=True)
class DxfLayerInfo:
    name: str
    is_on: bool
    is_frozen: bool
    is_locked: bool
    color: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "is_on": self.is_on,
            "is_frozen": self.is_frozen,
            "is_locked": self.is_locked,
            "color": self.color,
        }


@dataclass(frozen=True, slots=True)
class DxfBlockInfo:
    name: str
    entity_count: int
    is_anonymous: bool
    is_layout: bool
    is_xref: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "entity_count": self.entity_count,
            "is_anonymous": self.is_anonymous,
            "is_layout": self.is_layout,
            "is_xref": self.is_xref,
        }


@dataclass(frozen=True, slots=True)
class DxfPaperspaceInfo:
    layout_count: int
    total_entity_count: int
    layout_names: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout_count": self.layout_count,
            "total_entity_count": self.total_entity_count,
            "layout_names": list(self.layout_names),
        }


@dataclass(frozen=True, slots=True)
class DxfInspectionReport:
    status: DxfInspectionStatus
    primary_error_code: str | None
    original_filename: str | None
    file_size_bytes: int | None
    file_sha256: str | None
    dxf_format: Literal["ascii", "binary", "unknown"]
    version: DxfVersionInfo
    units: DxfUnitInfo
    layers: tuple[DxfLayerInfo, ...] = ()
    blocks: tuple[DxfBlockInfo, ...] = ()
    modelspace_entity_count: int = 0
    total_inspected_entities: int = 0
    entity_counts_by_type: dict[str, int] = field(default_factory=dict)
    modelspace_entity_counts_by_type: dict[str, int] = field(default_factory=dict)
    unsupported_entity_counts: dict[str, int] = field(default_factory=dict)
    suspicious_entity_counts: dict[str, int] = field(default_factory=dict)
    paperspace: DxfPaperspaceInfo = field(default_factory=lambda: DxfPaperspaceInfo(0, 0, ()))
    diagnostics: tuple[DxfDiagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status != "rejected"

    @property
    def errors(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "error")

    @property
    def warnings(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "warning")

    @property
    def infos(self) -> tuple[DxfDiagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity == "info")

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "primary_error_code": self.primary_error_code,
            "original_filename": self.original_filename,
            "file_size_bytes": self.file_size_bytes,
            "file_sha256": self.file_sha256,
            "dxf_format": self.dxf_format,
            "version": self.version.to_dict(),
            "units": self.units.to_dict(),
            "layers": [layer.to_dict() for layer in self.layers],
            "blocks": [block.to_dict() for block in self.blocks],
            "modelspace_entity_count": self.modelspace_entity_count,
            "total_inspected_entities": self.total_inspected_entities,
            "entity_counts_by_type": {k: self.entity_counts_by_type[k] for k in sorted(self.entity_counts_by_type)},
            "modelspace_entity_counts_by_type": {
                k: self.modelspace_entity_counts_by_type[k]
                for k in sorted(self.modelspace_entity_counts_by_type)
            },
            "unsupported_entity_counts": {
                k: self.unsupported_entity_counts[k] for k in sorted(self.unsupported_entity_counts)
            },
            "suspicious_entity_counts": {
                k: self.suspicious_entity_counts[k] for k in sorted(self.suspicious_entity_counts)
            },
            "paperspace": self.paperspace.to_dict(),
            "errors": [d.to_dict() for d in self.errors],
            "warnings": [d.to_dict() for d in self.warnings],
            "infos": [d.to_dict() for d in self.infos],
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }

    def canonical_json(self) -> str:
        return canonicalize_jcs(self.to_dict())
