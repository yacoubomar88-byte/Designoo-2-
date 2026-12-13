from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import math
from typing import Any
import uuid

DESIGNOO_UUIDV5_NAMESPACE = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"


def _format_jcs_float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError(f"RFC 8785 forbids non-finite numbers: {value}")
    if value == 0.0:
        return "0"
    abs_val = abs(value)
    if value.is_integer() and abs_val < 1e21:
        return str(int(value))
    if 1e-6 <= abs_val < 1e21:
        dec_str = format(Decimal(repr(value)).normalize(), "f")
        return dec_str.rstrip("0").rstrip(".") if "." in dec_str else dec_str
    raw = repr(value)
    if "e" in raw or "E" in raw:
        mantissa, exp_str = raw.lower().split("e", 1)
        if mantissa.endswith(".0"):
            mantissa = mantissa[:-2]
        return f"{mantissa}e{int(exp_str):+d}"
    return raw


def canonicalize_jcs(value: Any) -> str:
    """RFC 8785 JSON Canonicalization Scheme (JCS) with UTF-16 code-unit key ordering."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_jcs_float(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        items = sorted(
            value.items(),
            key=lambda kv: str(kv[0]).encode("utf-16-be"),
        )
        return (
            "{"
            + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{canonicalize_jcs(v)}" for k, v in items)
            + "}"
        )
    raise TypeError(f"Unsupported JCS value type: {type(value).__name__}")


def safe_canonical_jcs(value: Any) -> str | None:
    try:
        return canonicalize_jcs(value)
    except (TypeError, ValueError):
        return None


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def uuidv5(namespace_uuid: str | uuid.UUID, name: str) -> str:
    ns = namespace_uuid if isinstance(namespace_uuid, uuid.UUID) else uuid.UUID(str(namespace_uuid))
    return str(uuid.uuid5(ns, name))


def derive_manifest_id(
    project_id: str,
    version_id: str,
    alternative_id: str,
    dss_sha256: str,
    alternative_sha256: str,
) -> str:
    payload = f"{project_id}:{version_id}:{alternative_id}:{dss_sha256}:{alternative_sha256}"
    return uuidv5(DESIGNOO_UUIDV5_NAMESPACE, payload)
