from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

DxfDiagnosticSeverity = Literal["error", "warning", "info"]

DXF_INGESTION_ERROR_CODES: tuple[str, ...] = (
    "DXF_EMPTY_FILE",
    "DXF_FILE_TOO_LARGE",
    "DXF_UNSAFE_FILENAME",
    "DXF_INVALID_INPUT_TYPE",
    "DXF_INVALID_FORMAT",
    "DXF_UNSUPPORTED_BINARY_FORMAT",
    "DXF_TRUNCATED_FILE",
    "DXF_UNSUPPORTED_VERSION",
    "DXF_RESOURCE_LIMIT_EXCEEDED",
    "DXF_PARSER_UNAVAILABLE",
    "DXF_INSPECTION_ERROR",
)

DxfIngestionErrorCode = Literal[
    "DXF_EMPTY_FILE",
    "DXF_FILE_TOO_LARGE",
    "DXF_UNSAFE_FILENAME",
    "DXF_INVALID_INPUT_TYPE",
    "DXF_INVALID_FORMAT",
    "DXF_UNSUPPORTED_BINARY_FORMAT",
    "DXF_TRUNCATED_FILE",
    "DXF_UNSUPPORTED_VERSION",
    "DXF_RESOURCE_LIMIT_EXCEEDED",
    "DXF_PARSER_UNAVAILABLE",
    "DXF_INSPECTION_ERROR",
]

DXF_INGESTION_WARNING_CODES: tuple[str, ...] = (
    "DXF_LEGACY_VERSION",
    "DXF_MISSING_UNITS",
    "DXF_UNITLESS",
    "DXF_UNSUPPORTED_UNITS",
    "DXF_MEASUREMENT_UNITS_CONFLICT",
    "DXF_EMPTY_DRAWING",
    "DXF_NO_ARCHITECTURAL_LAYER_HINTS",
    "DXF_UNSUPPORTED_ENTITIES",
    "DXF_SUSPICIOUS_ENTITIES",
    "DXF_EXTERNAL_XREF_DETECTED",
)

DxfIngestionWarningCode = Literal[
    "DXF_LEGACY_VERSION",
    "DXF_MISSING_UNITS",
    "DXF_UNITLESS",
    "DXF_UNSUPPORTED_UNITS",
    "DXF_MEASUREMENT_UNITS_CONFLICT",
    "DXF_EMPTY_DRAWING",
    "DXF_NO_ARCHITECTURAL_LAYER_HINTS",
    "DXF_UNSUPPORTED_ENTITIES",
    "DXF_SUSPICIOUS_ENTITIES",
    "DXF_EXTERNAL_XREF_DETECTED",
]

DXF_INGESTION_INFO_CODES: tuple[str, ...] = (
    "DXF_PAPERSPACE_PRESENT",
    "DXF_BLOCKS_PRESENT",
)

DxfIngestionInfoCode = Literal[
    "DXF_PAPERSPACE_PRESENT",
    "DXF_BLOCKS_PRESENT",
]

_SEVERITY_ORDER: dict[DxfDiagnosticSeverity, int] = {
    "error": 0,
    "warning": 1,
    "info": 2,
}


@dataclass(frozen=True, slots=True)
class DxfDiagnostic:
    code: str
    severity: DxfDiagnosticSeverity
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }
        if self.details:
            out["details"] = {k: self.details[k] for k in sorted(self.details)}
        return out


def sort_diagnostics(items: list[DxfDiagnostic]) -> list[DxfDiagnostic]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[DxfDiagnostic] = []
    for item in items:
        key = (item.severity, item.code, item.message)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return sorted(unique, key=lambda d: (_SEVERITY_ORDER[d.severity], d.code, d.message))
