from __future__ import annotations

import io
import re
from typing import Any

from designoo_contracts.canonical import sha256_hex
from designoo_contracts.errors.codes import UNIT_SCALE_BY_LABEL
from designoo_dxf.diagnostics import DxfDiagnostic, sort_diagnostics
from designoo_dxf.input_guard import (
    DxfInputValidationError,
    PreflightResult,
    preflight_dxf_bytes,
    read_dxf_input,
)
from designoo_dxf.types import (
    SUSPICIOUS_ENTITY_TYPES,
    SUPPORTED_ARCHITECTURE_ENTITY_TYPES,
    UNSUPPORTED_GEOMETRY_ENTITY_TYPES,
    DxfBlockInfo,
    DxfDetectedUnitLabel,
    DxfInput,
    DxfInspectionConfig,
    DxfInspectionReport,
    DxfLayerInfo,
    DxfPaperspaceInfo,
    DxfUnitInfo,
    DxfUnitStatus,
    DxfVersionInfo,
)

_ACADVER_LABELS: dict[str, str] = {
    "AC1006": "AutoCAD R10",
    "AC1009": "AutoCAD R11/R12",
    "AC1012": "AutoCAD R13",
    "AC1014": "AutoCAD R14",
    "AC1015": "AutoCAD 2000",
    "AC1018": "AutoCAD 2004",
    "AC1021": "AutoCAD 2007",
    "AC1024": "AutoCAD 2010",
    "AC1027": "AutoCAD 2013",
    "AC1032": "AutoCAD 2018+",
}
_VALID_ACADVER_RE = re.compile(r"\AAC\d{4}\Z")


class DxfIngestionError(RuntimeError):
    """Exception raised by inspect_dxf_or_raise when DXF ingestion rejects input."""

    def __init__(self, report: DxfInspectionReport) -> None:
        code = report.primary_error_code or "DXF_INSPECTION_ERROR"
        msg = report.errors[0].message if report.errors else "DXF ingestion rejected"
        super().__init__(f"{code}: {msg}")
        self.report = report


def _unknown_version_info(acadver: str | None = None) -> DxfVersionInfo:
    return DxfVersionInfo(
        acadver=acadver,
        label=_ACADVER_LABELS.get(acadver) if acadver else None,
        is_supported=False,
        is_legacy=False,
    )


def _unknown_unit_info(
    *,
    insunits_raw: int | None = None,
    measurement_raw: int | None = None,
) -> DxfUnitInfo:
    return _interpret_units(insunits_raw, measurement_raw)


def _interpret_units(insunits_raw: Any, measurement_raw: Any) -> DxfUnitInfo:
    if isinstance(measurement_raw, bool) or not isinstance(measurement_raw, int):
        meas_val: int | None = None
        meas_label = "unknown"
    elif measurement_raw == 1:
        meas_val = 1
        meas_label = "metric"
    elif measurement_raw == 0:
        meas_val = 0
        meas_label = "imperial"
    else:
        meas_val = measurement_raw
        meas_label = "unknown"

    if insunits_raw is None or isinstance(insunits_raw, bool) or not isinstance(insunits_raw, int):
        return DxfUnitInfo(
            insunits_raw=None,
            detected_unit_label="missing",
            unit_status="missing",
            scale_factor_to_meters=None,
            unit_confirmation_required=True,
            measurement_raw=meas_val,
            measurement_label=meas_label,  # type: ignore[arg-type]
        )

    if insunits_raw == 0:
        label: DxfDetectedUnitLabel = "unitless"
        status: DxfUnitStatus = "unitless"
        scale = None
        confirm_req = True
    elif insunits_raw == 1:
        label = "inches"
        status = "known_imperial"
        scale = 0.0254
        confirm_req = True
    elif insunits_raw == 2:
        label = "feet"
        status = "known_imperial"
        scale = 0.3048
        confirm_req = True
    elif insunits_raw == 4:
        label = "mm"
        status = "known_metric"
        scale = UNIT_SCALE_BY_LABEL["mm"]
        confirm_req = False
    elif insunits_raw == 5:
        label = "cm"
        status = "known_metric"
        scale = UNIT_SCALE_BY_LABEL["cm"]
        confirm_req = False
    elif insunits_raw == 6:
        label = "m"
        status = "known_metric"
        scale = UNIT_SCALE_BY_LABEL["m"]
        confirm_req = False
    else:
        label = "unsupported"
        status = "unsupported"
        scale = None
        confirm_req = True

    return DxfUnitInfo(
        insunits_raw=insunits_raw,
        detected_unit_label=label,
        unit_status=status,
        scale_factor_to_meters=scale,
        unit_confirmation_required=confirm_req,
        measurement_raw=meas_val,
        measurement_label=meas_label,  # type: ignore[arg-type]
    )


def _evaluate_version(
    acadver: str | None,
    config: DxfInspectionConfig,
) -> tuple[DxfVersionInfo, list[DxfDiagnostic]]:
    diags: list[DxfDiagnostic] = []
    if not acadver or not isinstance(acadver, str):
        diags.append(
            DxfDiagnostic(
                code="DXF_UNSUPPORTED_VERSION",
                severity="error",
                message="DXF header is missing $ACADVER version metadata",
            )
        )
        return _unknown_version_info(None), diags

    ver = acadver.strip()
    label = _ACADVER_LABELS.get(ver)
    if ver in config.supported_versions:
        return DxfVersionInfo(acadver=ver, label=label, is_supported=True, is_legacy=False), diags

    if ver in config.legacy_warning_versions:
        diags.append(
            DxfDiagnostic(
                code="DXF_LEGACY_VERSION",
                severity="warning",
                message=f"DXF version {ver} ({label or 'legacy'}) is legacy; verify geometry fidelity",
                details={"acadver": ver},
            )
        )
        return DxfVersionInfo(acadver=ver, label=label, is_supported=True, is_legacy=True), diags

    reason = (
        f"Malformed $ACADVER token '{ver}'"
        if not _VALID_ACADVER_RE.match(ver)
        else f"Unsupported DXF version '{ver}' ({label or 'unknown release'})"
    )
    diags.append(
        DxfDiagnostic(
            code="DXF_UNSUPPORTED_VERSION",
            severity="error",
            message=reason,
            details={"acadver": ver},
        )
    )
    return _unknown_version_info(ver), diags


def _load_ezdxf_module(explicit_module: Any | None = None) -> Any:
    if explicit_module is not None:
        return explicit_module
    try:
        import ezdxf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DxfInputValidationError(
            "DXF_PARSER_UNAVAILABLE",
            "Runtime dependency 'ezdxf' is not installed in this Python environment",
        ) from exc
    return ezdxf


def _rejected_report(
    *,
    code: str,
    message: str,
    original_filename: str | None,
    file_size_bytes: int | None = None,
    file_sha256: str | None = None,
    dxf_format: str = "unknown",
    version: DxfVersionInfo | None = None,
    units: DxfUnitInfo | None = None,
    details: dict[str, Any] | None = None,
) -> DxfInspectionReport:
    diag = DxfDiagnostic(code=code, severity="error", message=message, details=details or {})
    return DxfInspectionReport(
        status="rejected",
        primary_error_code=code,
        original_filename=original_filename,
        file_size_bytes=file_size_bytes,
        file_sha256=file_sha256,
        dxf_format=dxf_format,  # type: ignore[arg-type]
        version=version or _unknown_version_info(None),
        units=units or _unknown_unit_info(),
        diagnostics=(diag,),
    )


def _bool_attr(obj: Any, attr_name: str, default: bool = False) -> bool:
    if not hasattr(obj, attr_name):
        return default
    val = getattr(obj, attr_name)
    if callable(val):
        return bool(val())
    return bool(val)


def _layer_matches_arch_hints(layer_names: list[str], hints: tuple[str, ...]) -> bool:
    if not hints:
        return True
    normalized_hints = tuple(h.upper() for h in hints if h)
    for name in layer_names:
        upper = name.upper()
        if any(hint in upper for hint in normalized_hints):
            return True
    return False


def _add_unit_diagnostics(units: DxfUnitInfo, diags: list[DxfDiagnostic]) -> None:
    if units.unit_status == "missing":
        diags.append(
            DxfDiagnostic(
                code="DXF_MISSING_UNITS",
                severity="warning",
                message="DXF header $INSUNITS is missing; units are unknown and require human confirmation",
            )
        )
    elif units.unit_status == "unitless":
        diags.append(
            DxfDiagnostic(
                code="DXF_UNITLESS",
                severity="warning",
                message="DXF header $INSUNITS=0 (unitless); explicit human unit confirmation is required",
                details={"insunits": 0},
            )
        )
    elif units.unit_status == "unsupported":
        diags.append(
            DxfDiagnostic(
                code="DXF_UNSUPPORTED_UNITS",
                severity="warning",
                message=(
                    f"DXF header $INSUNITS={units.insunits_raw} is not a supported MVP unit "
                    "(mm/cm/m/inches/feet); human unit confirmation is required"
                ),
                details={"insunits": units.insunits_raw},
            )
        )

    if (
        (units.unit_status == "known_metric" and units.measurement_label == "imperial")
        or (units.unit_status == "known_imperial" and units.measurement_label == "metric")
    ):
        diags.append(
            DxfDiagnostic(
                code="DXF_MEASUREMENT_UNITS_CONFLICT",
                severity="warning",
                message=(
                    f"DXF header $INSUNITS ({units.detected_unit_label}) conflicts with "
                    f"$MEASUREMENT={units.measurement_raw} ({units.measurement_label})"
                ),
                details={
                    "insunits": units.insunits_raw,
                    "measurement": units.measurement_raw,
                },
            )
        )


def _safe_read_ezdxf_doc(ezdxf_mod: Any, decoded_text: str) -> Any:
    stream = io.StringIO(decoded_text)
    try:
        return ezdxf_mod.read(stream)
    except Exception as exc:
        exc_name = type(exc).__name__
        if exc_name == "DXFVersionError":
            raise DxfInputValidationError(
                "DXF_UNSUPPORTED_VERSION",
                "DXF document version is unsupported or invalid",
            ) from exc
        if exc_name in {
            "DXFStructureError",
            "DXFValueError",
            "DXFTableEntryError",
            "DXFKeyError",
            "DXFEncodingError",
            "DXFError",
        } or isinstance(exc, (UnicodeError, LookupError)):
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                "Malformed or corrupted DXF structure could not be parsed safely",
            ) from exc
        raise DxfInputValidationError(
            "DXF_INSPECTION_ERROR",
            "DXF inspection failed unexpectedly during document decoding",
        ) from exc


def _load_and_inspect_dxf(
    source: DxfInput | bytes | bytearray | memoryview | Any,
    config: DxfInspectionConfig | None = None,
    *,
    ezdxf_module: Any | None = None,
) -> tuple[DxfInspectionReport, Any | None]:
    """Validate, single-parse, and inspect an untrusted DXF payload.

    Returns ``(report, doc)`` where ``doc`` is ``None`` whenever validation,
    parsing, version checks, or inspection resource limits reject the payload.
    """
    cfg = config or DxfInspectionConfig()
    safe_name: str | None = (
        source.original_filename
        if isinstance(source, DxfInput) and isinstance(source.original_filename, str)
        else "uploaded.dxf"
    )
    preflight: PreflightResult | None = None

    try:
        raw_bytes, safe_name = read_dxf_input(source, cfg)
    except DxfInputValidationError as exc:
        return (
            _rejected_report(
                code=exc.code,
                message=exc.message,
                original_filename=None if exc.code == "DXF_UNSAFE_FILENAME" else safe_name,
                details=exc.details,
            ),
            None,
        )

    try:
        preflight = preflight_dxf_bytes(raw_bytes, cfg)
    except DxfInputValidationError as exc:
        return (
            _rejected_report(
                code=exc.code,
                message=exc.message,
                original_filename=safe_name,
                file_size_bytes=len(raw_bytes),
                file_sha256=sha256_hex(raw_bytes) if len(raw_bytes) > 0 else None,
                dxf_format="binary" if exc.code == "DXF_UNSUPPORTED_BINARY_FORMAT" else "unknown",
                details=exc.details,
            ),
            None,
        )

    version_info, version_diags = _evaluate_version(preflight.header_acadver, cfg)
    pre_units = _interpret_units(preflight.header_insunits, preflight.header_measurement)
    if any(d.severity == "error" for d in version_diags):
        return (
            DxfInspectionReport(
                status="rejected",
                primary_error_code=version_diags[0].code,
                original_filename=safe_name,
                file_size_bytes=preflight.file_size_bytes,
                file_sha256=preflight.file_sha256,
                dxf_format=preflight.dxf_format,
                version=version_info,
                units=pre_units,
                diagnostics=tuple(sort_diagnostics(version_diags)),
            ),
            None,
        )

    try:
        ezdxf_mod = _load_ezdxf_module(ezdxf_module)
        if preflight.decoded_text is None:
            raise DxfInputValidationError(
                "DXF_UNSUPPORTED_BINARY_FORMAT",
                "Binary DXF decoding is not enabled in P2.1",
            )
        doc = _safe_read_ezdxf_doc(ezdxf_mod, preflight.decoded_text)
    except DxfInputValidationError as exc:
        return (
            _rejected_report(
                code=exc.code,
                message=exc.message,
                original_filename=safe_name,
                file_size_bytes=preflight.file_size_bytes,
                file_sha256=preflight.file_sha256,
                dxf_format=preflight.dxf_format,
                version=version_info,
                units=pre_units,
                details=exc.details,
            ),
            None,
        )

    try:
        header = getattr(doc, "header", {})
        doc_acadver = getattr(doc, "dxfversion", None) or (
            header.get("$ACADVER") if hasattr(header, "get") else None
        ) or preflight.header_acadver
        version_info, doc_version_diags = _evaluate_version(doc_acadver, cfg)
        doc_insunits = header.get("$INSUNITS", preflight.header_insunits) if hasattr(header, "get") else preflight.header_insunits
        doc_meas = header.get("$MEASUREMENT", preflight.header_measurement) if hasattr(header, "get") else preflight.header_measurement
        units_info = _interpret_units(doc_insunits, doc_meas)

        if any(d.severity == "error" for d in doc_version_diags):
            return (
                DxfInspectionReport(
                    status="rejected",
                    primary_error_code=doc_version_diags[0].code,
                    original_filename=safe_name,
                    file_size_bytes=preflight.file_size_bytes,
                    file_sha256=preflight.file_sha256,
                    dxf_format=preflight.dxf_format,
                    version=version_info,
                    units=units_info,
                    diagnostics=tuple(sort_diagnostics(doc_version_diags)),
                ),
                None,
            )

        diags: list[DxfDiagnostic] = list(doc_version_diags)
        _add_unit_diagnostics(units_info, diags)

        # Inspect layers deterministically with bounded cap
        layers_list: list[DxfLayerInfo] = []
        for layer in doc.layers:
            if len(layers_list) >= cfg.max_layers:
                return (
                    _rejected_report(
                        code="DXF_RESOURCE_LIMIT_EXCEEDED",
                        message=f"Layer count exceeds configured max_layers={cfg.max_layers}",
                        original_filename=safe_name,
                        file_size_bytes=preflight.file_size_bytes,
                        file_sha256=preflight.file_sha256,
                        dxf_format=preflight.dxf_format,
                        version=version_info,
                        units=units_info,
                        details={"limit": "max_layers", "max_layers": cfg.max_layers},
                    ),
                    None,
                )
            layer_name = str(getattr(layer.dxf, "name", "") if hasattr(layer, "dxf") else getattr(layer, "name", ""))
            is_on = _bool_attr(layer, "is_on", True)
            is_frozen = _bool_attr(layer, "is_frozen", False)
            is_locked = _bool_attr(layer, "is_locked", False)
            raw_color = getattr(layer.dxf, "color", None) if hasattr(layer, "dxf") else getattr(layer, "color", None)
            color = raw_color if isinstance(raw_color, int) and not isinstance(raw_color, bool) else None
            layers_list.append(
                DxfLayerInfo(
                    name=layer_name,
                    is_on=is_on,
                    is_frozen=is_frozen,
                    is_locked=is_locked,
                    color=color,
                )
            )
        layers_sorted = tuple(sorted(layers_list, key=lambda l: l.name))

        # Counters across inspected entities (modelspace + blocks + paperspace)
        total_inspected_entities = 0
        all_entity_counts: dict[str, int] = {}
        msp_entity_counts: dict[str, int] = {}
        unsupported_counts: dict[str, int] = {}
        suspicious_counts: dict[str, int] = {}

        def _record_entity_type(etype: str, *, in_modelspace: bool) -> DxfInspectionReport | None:
            nonlocal total_inspected_entities
            if total_inspected_entities >= cfg.max_entities:
                return _rejected_report(
                    code="DXF_RESOURCE_LIMIT_EXCEEDED",
                    message=f"Inspected entity count exceeds configured max_entities={cfg.max_entities}",
                    original_filename=safe_name,
                    file_size_bytes=preflight.file_size_bytes,
                    file_sha256=preflight.file_sha256,
                    dxf_format=preflight.dxf_format,
                    version=version_info,
                    units=units_info,
                    details={"limit": "max_entities", "max_entities": cfg.max_entities},
                )
            total_inspected_entities += 1
            all_entity_counts[etype] = all_entity_counts.get(etype, 0) + 1
            if in_modelspace:
                msp_entity_counts[etype] = msp_entity_counts.get(etype, 0) + 1
            if etype in SUSPICIOUS_ENTITY_TYPES:
                suspicious_counts[etype] = suspicious_counts.get(etype, 0) + 1
            elif etype in UNSUPPORTED_GEOMETRY_ENTITY_TYPES or etype not in SUPPORTED_ARCHITECTURE_ENTITY_TYPES:
                unsupported_counts[etype] = unsupported_counts.get(etype, 0) + 1
            return None

        # Inspect modelspace entities
        msp_count = 0
        for entity in doc.modelspace():
            etype = str(entity.dxftype()).upper()
            limit_err = _record_entity_type(etype, in_modelspace=True)
            if limit_err is not None:
                return limit_err, None
            msp_count += 1

        # Inspect block definitions (bounded)
        blocks_list: list[DxfBlockInfo] = []
        xref_block_names: list[str] = []
        user_block_names: list[str] = []
        for block in doc.blocks:
            if len(blocks_list) >= cfg.max_blocks:
                return (
                    _rejected_report(
                        code="DXF_RESOURCE_LIMIT_EXCEEDED",
                        message=f"Block count exceeds configured max_blocks={cfg.max_blocks}",
                        original_filename=safe_name,
                        file_size_bytes=preflight.file_size_bytes,
                        file_sha256=preflight.file_sha256,
                        dxf_format=preflight.dxf_format,
                        version=version_info,
                        units=units_info,
                        details={"limit": "max_blocks", "max_blocks": cfg.max_blocks},
                    ),
                    None,
                )
            b_name = str(getattr(block, "name", ""))
            upper_b = b_name.upper()
            is_layout = bool(
                _bool_attr(block, "is_any_layout", False)
                or upper_b.startswith("*MODEL_SPACE")
                or upper_b.startswith("*PAPER_SPACE")
            )
            is_anon = _bool_attr(block, "is_anonymous", b_name.startswith("*"))
            is_xref = _bool_attr(block, "is_xref", False)

            b_entity_count = 0
            if not is_layout:
                for ent in block:
                    etype = str(ent.dxftype()).upper()
                    limit_err = _record_entity_type(etype, in_modelspace=False)
                    if limit_err is not None:
                        return limit_err, None
                    b_entity_count += 1
                user_block_names.append(b_name)
                if is_xref:
                    xref_block_names.append(b_name)
            else:
                b_entity_count = len(block) if hasattr(block, "__len__") else 0

            blocks_list.append(
                DxfBlockInfo(
                    name=b_name,
                    entity_count=b_entity_count,
                    is_anonymous=is_anon,
                    is_layout=is_layout,
                    is_xref=is_xref,
                )
            )
        blocks_sorted = tuple(sorted(blocks_list, key=lambda b: b.name))

        # Inspect paperspace layouts safely without inflating modelspace metrics
        paperspace_names: list[str] = []
        paperspace_entity_total = 0
        layouts = getattr(doc, "layouts", ())
        for layout in layouts:
            l_name = str(getattr(layout, "name", ""))
            is_msp = _bool_attr(layout, "is_modelspace", l_name.lower() == "model")
            if is_msp:
                continue
            paperspace_names.append(l_name)
            for ent in layout:
                etype = str(ent.dxftype()).upper()
                limit_err = _record_entity_type(etype, in_modelspace=False)
                if limit_err is not None:
                    return limit_err, None
                paperspace_entity_total += 1
        paperspace_info = DxfPaperspaceInfo(
            layout_count=len(paperspace_names),
            total_entity_count=paperspace_entity_total,
            layout_names=tuple(sorted(paperspace_names)),
        )

        if msp_count == 0:
            diags.append(
                DxfDiagnostic(
                    code="DXF_EMPTY_DRAWING",
                    severity="warning",
                    message="DXF modelspace contains 0 entities",
                )
            )
        elif not _layer_matches_arch_hints([l.name for l in layers_sorted], cfg.architectural_layer_hints):
            diags.append(
                DxfDiagnostic(
                    code="DXF_NO_ARCHITECTURAL_LAYER_HINTS",
                    severity="warning",
                    message=(
                        "No layer names matched configured architectural layer hints; "
                        "manual layer mapping will be required"
                    ),
                )
            )

        if unsupported_counts:
            diags.append(
                DxfDiagnostic(
                    code="DXF_UNSUPPORTED_ENTITIES",
                    severity="warning",
                    message=(
                        "Unsupported DXF entity types detected for architectural 2D extraction: "
                        + ", ".join(sorted(unsupported_counts))
                    ),
                    details={"entity_counts": {k: unsupported_counts[k] for k in sorted(unsupported_counts)}},
                )
            )

        if suspicious_counts:
            diags.append(
                DxfDiagnostic(
                    code="DXF_SUSPICIOUS_ENTITIES",
                    severity="warning",
                    message=(
                        "External-reference or embedded container entities detected (ignored during safe ingestion): "
                        + ", ".join(sorted(suspicious_counts))
                    ),
                    details={"entity_counts": {k: suspicious_counts[k] for k in sorted(suspicious_counts)}},
                )
            )

        if xref_block_names:
            diags.append(
                DxfDiagnostic(
                    code="DXF_EXTERNAL_XREF_DETECTED",
                    severity="warning",
                    message=(
                        f"External XREF block definitions detected ({len(xref_block_names)}); "
                        "external references are never loaded or resolved"
                    ),
                    details={"block_names": sorted(xref_block_names)},
                )
            )

        if user_block_names:
            diags.append(
                DxfDiagnostic(
                    code="DXF_BLOCKS_PRESENT",
                    severity="info",
                    message=f"Found {len(user_block_names)} non-layout block definition(s)",
                    details={"block_count": len(user_block_names)},
                )
            )

        if paperspace_info.layout_count > 0 and paperspace_info.total_entity_count > 0:
            diags.append(
                DxfDiagnostic(
                    code="DXF_PAPERSPACE_PRESENT",
                    severity="info",
                    message=(
                        f"Paper-space layouts contain {paperspace_info.total_entity_count} entit(ies) "
                        f"across {paperspace_info.layout_count} layout(s)"
                    ),
                    details={
                        "layout_count": paperspace_info.layout_count,
                        "total_entity_count": paperspace_info.total_entity_count,
                    },
                )
            )

        sorted_diags = tuple(sort_diagnostics(diags))
        status = "ok_with_warnings" if any(d.severity == "warning" for d in sorted_diags) else "ok"
        report = DxfInspectionReport(
            status=status,
            primary_error_code=None,
            original_filename=safe_name,
            file_size_bytes=preflight.file_size_bytes,
            file_sha256=preflight.file_sha256,
            dxf_format=preflight.dxf_format,
            version=version_info,
            units=units_info,
            layers=layers_sorted,
            blocks=blocks_sorted,
            modelspace_entity_count=msp_count,
            total_inspected_entities=total_inspected_entities,
            entity_counts_by_type={k: all_entity_counts[k] for k in sorted(all_entity_counts)},
            modelspace_entity_counts_by_type={k: msp_entity_counts[k] for k in sorted(msp_entity_counts)},
            unsupported_entity_counts={k: unsupported_counts[k] for k in sorted(unsupported_counts)},
            suspicious_entity_counts={k: suspicious_counts[k] for k in sorted(suspicious_counts)},
            paperspace=paperspace_info,
            diagnostics=sorted_diags,
        )
        return report, doc
    except DxfInputValidationError as exc:
        return (
            _rejected_report(
                code=exc.code,
                message=exc.message,
                original_filename=safe_name,
                file_size_bytes=preflight.file_size_bytes,
                file_sha256=preflight.file_sha256,
                dxf_format=preflight.dxf_format,
                version=version_info,
                units=pre_units,
                details=exc.details,
            ),
            None,
        )
    except Exception:
        return (
            _rejected_report(
                code="DXF_INSPECTION_ERROR",
                message="DXF inspection failed with an internal inspection error",
                original_filename=safe_name,
                file_size_bytes=preflight.file_size_bytes,
                file_sha256=preflight.file_sha256,
                dxf_format=preflight.dxf_format,
                version=version_info,
                units=pre_units,
            ),
            None,
        )


def inspect_dxf(
    source: DxfInput | bytes | bytearray | memoryview | Any,
    config: DxfInspectionConfig | None = None,
    *,
    ezdxf_module: Any | None = None,
) -> DxfInspectionReport:
    """Safely ingest and inspect an untrusted DXF payload without geometry extraction."""
    report, _ = _load_and_inspect_dxf(source, config=config, ezdxf_module=ezdxf_module)
    return report


def inspect_dxf_or_raise(
    source: DxfInput | bytes | bytearray | memoryview | Any,
    config: DxfInspectionConfig | None = None,
    *,
    ezdxf_module: Any | None = None,
) -> DxfInspectionReport:
    report = inspect_dxf(source, config=config, ezdxf_module=ezdxf_module)
    if not report.ok:
        raise DxfIngestionError(report)
    return report
