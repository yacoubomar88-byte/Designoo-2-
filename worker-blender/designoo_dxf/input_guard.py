from __future__ import annotations

from dataclasses import dataclass
import io
import re
from typing import Any, Literal

from designoo_contracts.canonical import sha256_hex
from designoo_dxf.types import DxfInput, DxfInspectionConfig

_BINARY_DXF_SENTINEL = b"AutoCAD Binary DXF"
_NON_DXF_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"PK\x03\x04", "ZIP archive"),
    (b"PK\x05\x06", "empty ZIP archive"),
    (b"%PDF-", "PDF document"),
    (b"\x89PNG\r\n\x1a\n", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF87a", "GIF image"),
    (b"GIF89a", "GIF image"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OLE2 binary container (e.g., DWG/Office)"),
    (b"\x7fELF", "ELF executable"),
    (b"MZ", "Windows/DOS executable"),
)
_AUTOCAD_DWG_MAGIC_RE = re.compile(rb"^AC10\d\d\x00")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_READ_CHUNK_BYTES = 65536


class DxfInputValidationError(ValueError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class PreflightResult:
    raw_bytes: bytes
    decoded_text: str | None
    file_size_bytes: int
    file_sha256: str
    dxf_format: Literal["ascii", "binary"]
    header_acadver: str | None
    header_insunits: int | None
    header_measurement: int | None
    header_dwgcodepage: str | None = None


def sanitize_original_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename or filename.strip() != filename:
        raise DxfInputValidationError(
            "DXF_UNSAFE_FILENAME",
            "Original filename must be a non-empty string without leading or trailing whitespace",
        )
    if "\x00" in filename or any(ord(ch) < 32 for ch in filename):
        raise DxfInputValidationError(
            "DXF_UNSAFE_FILENAME",
            "Original filename contains forbidden control or NUL characters",
        )
    if "/" in filename or "\\" in filename or ".." in filename or _WINDOWS_DRIVE_RE.match(filename):
        raise DxfInputValidationError(
            "DXF_UNSAFE_FILENAME",
            "Original filename must be a basename with no directory traversal or path separators",
        )
    if filename.startswith("."):
        raise DxfInputValidationError(
            "DXF_UNSAFE_FILENAME",
            "Original filename must not start with '.'",
        )
    if len(filename) > 255:
        raise DxfInputValidationError(
            "DXF_UNSAFE_FILENAME",
            "Original filename exceeds 255 characters",
        )
    return filename


def _read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk_size = min(_READ_CHUNK_BYTES, (max_bytes + 1) - total)
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        if isinstance(chunk, memoryview):
            chunk = chunk.tobytes()
        elif isinstance(chunk, bytearray):
            chunk = bytes(chunk)
        elif not isinstance(chunk, bytes):
            raise DxfInputValidationError(
                "DXF_INVALID_INPUT_TYPE",
                "Binary DXF stream must return bytes-like chunks",
            )
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise DxfInputValidationError(
                "DXF_FILE_TOO_LARGE",
                f"DXF input exceeds maximum allowed size of {max_bytes} bytes",
                details={"max_file_size_bytes": max_bytes},
            )
    return b"".join(chunks)


def read_dxf_input(
    source: DxfInput | bytes | bytearray | memoryview | io.BufferedIOBase | Any,
    config: DxfInspectionConfig,
) -> tuple[bytes, str]:
    if isinstance(source, DxfInput):
        safe_name = sanitize_original_filename(source.original_filename)
        payload = source.content
    else:
        safe_name = "uploaded.dxf"
        payload = source

    if isinstance(payload, (bytes, bytearray, memoryview)):
        size = len(payload)
        if size == 0:
            raise DxfInputValidationError("DXF_EMPTY_FILE", "DXF input is empty (0 bytes)")
        if size > config.max_file_size_bytes:
            raise DxfInputValidationError(
                "DXF_FILE_TOO_LARGE",
                f"DXF input size {size} bytes exceeds maximum allowed size of {config.max_file_size_bytes} bytes",
                details={"file_size_bytes": size, "max_file_size_bytes": config.max_file_size_bytes},
            )
        raw = payload if isinstance(payload, bytes) else bytes(payload)
        return raw, safe_name

    # Never open raw str/PathLike user filesystem paths directly from untrusted callers.
    if hasattr(payload, "read") and callable(payload.read):
        raw = _read_bounded_stream(payload, config.max_file_size_bytes)
        if len(raw) == 0:
            raise DxfInputValidationError("DXF_EMPTY_FILE", "DXF input stream is empty (0 bytes)")
        return raw, safe_name

    raise DxfInputValidationError(
        "DXF_INVALID_INPUT_TYPE",
        "DXF input must be DxfInput, bytes-like object, or readable binary stream (raw host file paths are disallowed)",
    )


_DXF_CODEPAGE_MAP: dict[str, str] = {
    "ANSI_874": "cp874",
    "ANSI_932": "cp932",
    "ANSI_936": "cp936",
    "ANSI_949": "cp949",
    "ANSI_950": "cp950",
    "ANSI_1250": "cp1250",
    "ANSI_1251": "cp1251",
    "ANSI_1252": "cp1252",
    "ANSI_1253": "cp1253",
    "ANSI_1254": "cp1254",
    "ANSI_1255": "cp1255",
    "ANSI_1256": "cp1256",
    "ANSI_1257": "cp1257",
    "ANSI_1258": "cp1258",
    "DOS437": "cp437",
    "DOS850": "cp850",
    "DOS852": "cp852",
    "DOS866": "cp866",
    "DOS932": "cp932",
    "UTF-8": "utf-8-sig",
    "UTF8": "utf-8-sig",
}


def _scan_ascii_dxf_structure(lines: list[str]) -> tuple[bool, bool, str | None, int | None, int | None, str | None]:
    has_section = False
    has_eof = False
    in_header = False
    current_var: str | None = None
    acadver: str | None = None
    insunits: int | None = None
    measurement: int | None = None
    dwgcodepage: str | None = None

    idx = 0
    total = len(lines)
    while idx < total and not lines[idx].strip():
        idx += 1

    while idx + 1 < total:
        code_raw = lines[idx].strip()
        val_raw = lines[idx + 1].rstrip("\r\n")
        idx += 2

        val_stripped = val_raw.strip()
        if code_raw == "0" and val_stripped == "EOF":
            has_eof = True
            break
        if code_raw == "0" and val_stripped == "SECTION":
            has_section = True
            if idx + 1 < total and lines[idx].strip() == "2":
                sec_name = lines[idx + 1].strip()
                idx += 2
                in_header = sec_name == "HEADER"
                current_var = None
            continue
        if code_raw == "0" and val_stripped == "ENDSEC":
            in_header = False
            current_var = None
            continue
        if in_header:
            if code_raw == "9":
                current_var = val_stripped
            elif current_var == "$ACADVER" and code_raw == "1":
                acadver = val_stripped
            elif current_var == "$DWGCODEPAGE" and code_raw == "3":
                dwgcodepage = val_stripped.upper()
            elif current_var == "$INSUNITS" and code_raw == "70":
                try:
                    insunits = int(val_stripped)
                except ValueError:
                    insunits = None
            elif current_var == "$MEASUREMENT" and code_raw == "70":
                try:
                    measurement = int(val_stripped)
                except ValueError:
                    measurement = None

    return has_section, has_eof, acadver, insunits, measurement, dwgcodepage


def _extract_header_metadata_from_bytes(raw_bytes: bytes) -> tuple[str | None, str | None]:
    # Latin-1 preserves ASCII DXF framing bytes 1:1 while allowing safe inspection of $ACADVER & $DWGCODEPAGE
    head_lines = raw_bytes[:524288].decode("latin-1").splitlines()
    idx = 0
    total = len(head_lines)
    while idx < total and not head_lines[idx].strip():
        idx += 1

    in_header = False
    current_var: str | None = None
    acadver: str | None = None
    dwgcodepage: str | None = None
    while idx + 1 < total:
        code_raw = head_lines[idx].strip()
        val_stripped = head_lines[idx + 1].strip()
        idx += 2

        if code_raw == "0" and val_stripped == "SECTION":
            if idx + 1 < total and head_lines[idx].strip() == "2":
                sec_name = head_lines[idx + 1].strip()
                idx += 2
                in_header = sec_name == "HEADER"
                current_var = None
            continue
        if code_raw == "0" and val_stripped in {"ENDSEC", "EOF"}:
            if in_header or val_stripped == "EOF":
                break
        if in_header:
            if code_raw == "9":
                current_var = val_stripped
            elif current_var == "$ACADVER" and code_raw == "1":
                acadver = val_stripped
            elif current_var == "$DWGCODEPAGE" and code_raw == "3":
                dwgcodepage = val_stripped.upper()
    return acadver, dwgcodepage


def _is_r2007_or_newer(acadver: str | None) -> bool:
    if not acadver or len(acadver) != 6 or not acadver.startswith("AC"):
        return False
    try:
        return int(acadver[2:]) >= 1021
    except ValueError:
        return False


def _decode_dxf_text(raw_bytes: bytes) -> str:
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        try:
            return raw_bytes.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                "UTF-8 BOM DXF input contains invalid UTF-8 byte sequences",
            ) from exc

    acadver, declared_cp = _extract_header_metadata_from_bytes(raw_bytes)
    if _is_r2007_or_newer(acadver):
        try:
            return raw_bytes.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                f"DXF version {acadver} requires valid UTF-8 text encoding",
                details={"acadver": acadver},
            ) from exc

    if declared_cp is not None:
        if declared_cp in {"UTF-8", "UTF8"}:
            try:
                return raw_bytes.decode("utf-8-sig", errors="strict")
            except UnicodeDecodeError as exc:
                raise DxfInputValidationError(
                    "DXF_INVALID_FORMAT",
                    "Input contains invalid UTF-8 bytes for declared UTF-8 codepage",
                    details={"dwgcodepage": declared_cp},
                ) from exc
        if declared_cp not in _DXF_CODEPAGE_MAP:
            if raw_bytes.isascii():
                return raw_bytes.decode("ascii", errors="strict")
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                f"Unsupported DXF $DWGCODEPAGE '{declared_cp}' for non-ASCII content",
                details={"dwgcodepage": declared_cp},
            )
        codec = _DXF_CODEPAGE_MAP[declared_cp]
        try:
            return raw_bytes.decode(codec, errors="strict")
        except UnicodeDecodeError as exc:
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                f"Input contains invalid bytes for declared DXF codepage '{declared_cp}' ({codec})",
                details={"dwgcodepage": declared_cp},
            ) from exc

    try:
        return raw_bytes.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        try:
            return raw_bytes.decode("cp1252", errors="strict")
        except UnicodeDecodeError as exc:
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                "Input is not valid UTF-8 or CP1252 ASCII DXF text",
            ) from exc


def preflight_dxf_bytes(raw_bytes: bytes, config: DxfInspectionConfig) -> PreflightResult:
    file_size = len(raw_bytes)
    file_sha = sha256_hex(raw_bytes)

    if file_size == 0:
        raise DxfInputValidationError("DXF_EMPTY_FILE", "DXF input is empty (0 bytes)")
    if file_size > config.max_file_size_bytes:
        raise DxfInputValidationError(
            "DXF_FILE_TOO_LARGE",
            f"DXF input size {file_size} bytes exceeds maximum allowed size of {config.max_file_size_bytes} bytes",
            details={"file_size_bytes": file_size, "max_file_size_bytes": config.max_file_size_bytes},
        )

    if raw_bytes.startswith(_BINARY_DXF_SENTINEL):
        raise DxfInputValidationError(
            "DXF_UNSUPPORTED_BINARY_FORMAT",
            "Binary DXF format is unsupported in P2.1 (ASCII DXF required)",
            details={"dxf_format": "binary"},
        )

    for sig, label in _NON_DXF_MAGIC_SIGNATURES:
        if raw_bytes.startswith(sig):
            raise DxfInputValidationError(
                "DXF_INVALID_FORMAT",
                f"Input appears to be {label}, not an ASCII DXF file",
            )
    if _AUTOCAD_DWG_MAGIC_RE.match(raw_bytes):
        raise DxfInputValidationError(
            "DXF_INVALID_FORMAT",
            "Input appears to be binary AutoCAD DWG, not an ASCII DXF file",
        )

    if b"\x00" in raw_bytes:
        raise DxfInputValidationError(
            "DXF_INVALID_FORMAT",
            "Input contains NUL bytes incompatible with ASCII DXF",
        )

    head_stripped = raw_bytes[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head_stripped.startswith((b"<html", b"<!doctype", b"<?xml", b"{", b"[")):
        raise DxfInputValidationError(
            "DXF_INVALID_FORMAT",
            "Input appears to be HTML/XML/JSON markup rather than DXF group-code pairs",
        )

    decoded_text = re.sub(r"\A(?:[ \t]*\r?\n)+", "", _decode_dxf_text(raw_bytes))

    lines = decoded_text.splitlines()
    if len(lines) < 4:
        raise DxfInputValidationError(
            "DXF_INVALID_FORMAT",
            "DXF input does not contain valid group-code section framing",
        )

    has_section, has_eof, acadver, insunits, measurement, dwgcodepage = _scan_ascii_dxf_structure(lines)
    if not has_section:
        raise DxfInputValidationError(
            "DXF_INVALID_FORMAT",
            "DXF input is missing a DXF SECTION header",
        )
    if not has_eof:
        raise DxfInputValidationError(
            "DXF_TRUNCATED_FILE",
            "DXF input appears truncated: missing terminating EOF marker",
        )

    return PreflightResult(
        raw_bytes=raw_bytes,
        decoded_text=decoded_text,
        file_size_bytes=file_size,
        file_sha256=file_sha,
        dxf_format="ascii",
        header_acadver=acadver,
        header_insunits=insunits,
        header_measurement=measurement,
        header_dwgcodepage=dwgcodepage,
    )
