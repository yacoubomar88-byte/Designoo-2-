from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import json
import math
from pathlib import Path
import re
from typing import Any, Literal
from urllib.parse import unquote

SchemaKey = Literal[
    "common",
    "dss",
    "scene-manifest",
    "design-alternative",
    "asset-metadata",
    "material-registry",
]

SCHEMA_FILES: dict[SchemaKey, str] = {
    "common": "common.v1.schema.json",
    "dss": "dss.v1.schema.json",
    "scene-manifest": "scene-manifest.v1.schema.json",
    "design-alternative": "design-alternative.v1.schema.json",
    "asset-metadata": "asset-metadata.v1.schema.json",
    "material-registry": "material-registry.v1.schema.json",
}

_UUID_RE = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_RFC3339_DT_RE = re.compile(
    r"\A(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})"
    r"[Tt](?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})(?:\.\d+)?"
    r"(?:[Zz]|(?P<tz_sign>[+-])(?P<tz_h>\d{2}):(?P<tz_m>\d{2}))\Z"
)


def get_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def get_schemas_dir() -> Path:
    return get_repo_root() / "contracts" / "schemas"


@dataclass(frozen=True, slots=True)
class SchemaValidationError:
    instance_path: str
    message: str
    schema_path: str = ""


def _is_bool(val: Any) -> bool:
    return isinstance(val, bool)


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _is_integer(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    if isinstance(val, float):
        return math.isfinite(val) and val.is_integer()
    return False


def _json_type_matches(val: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return val is None
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return _is_integer(val)
    if expected_type == "number":
        return _is_number(val)
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return False


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isfinite(a) and math.isfinite(b) and a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _check_format(fmt: str, val: str) -> bool:
    if fmt == "uuid":
        return bool(_UUID_RE.match(val))
    if fmt == "date-time":
        m = _RFC3339_DT_RE.match(val)
        if not m:
            return False
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
        hh, mm, ss = int(m.group("H")), int(m.group("M")), int(m.group("S"))
        try:
            _dt.date(y, mo, d)
        except ValueError:
            return False
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 60):
            return False
        if m.group("tz_sign") is not None:
            tzh, tzm = int(m.group("tz_h")), int(m.group("tz_m"))
            if not (0 <= tzh <= 23 and 0 <= tzm <= 59):
                return False
        return True
    return True


def _match_ecma_pattern(pattern: str, val: str) -> bool:
    # Wrap anchored patterns or compile directly; disallow trailing newline matching '$'
    compiled = re.compile(pattern)
    m = compiled.search(val)
    if m is None:
        return False
    # Handle case where pattern ends with unescaped '$' matching before trailing '\n'
    if pattern.endswith("$") and not pattern.endswith("\\$") and val.endswith("\n"):
        strict_pattern = f"(?:{pattern[:-1]})\\Z"
        return re.search(strict_pattern, val) is not None
    return True


def _resolve_json_pointer(doc: Any, pointer: str) -> Any:
    if pointer in ("", "#"):
        return doc
    frag = pointer[1:] if pointer.startswith("#") else pointer
    if not frag:
        return doc
    if not frag.startswith("/"):
        raise ValueError(f"Unsupported JSON Pointer: {pointer}")
    curr = doc
    for raw_part in frag.lstrip("/").split("/"):
        part = unquote(raw_part).replace("~1", "/").replace("~0", "~")
        if isinstance(curr, list):
            curr = curr[int(part)]
        elif isinstance(curr, dict):
            curr = curr[part]
        else:
            raise KeyError(f"Cannot traverse pointer segment '{part}' in {pointer}")
    return curr


def _resolve_uri_ref(base_id: str, ref: str) -> tuple[str, str]:
    if "#" in ref:
        uri_part, frag = ref.split("#", 1)
    else:
        uri_part, frag = ref, ""
    if not uri_part:
        return base_id, f"#{frag}" if frag else ""
    if "://" in uri_part:
        return uri_part, f"#{frag}" if frag else ""
    # Resolve relative path against base_id (e.g. "common.v1.schema.json")
    prefix = base_id.rsplit("/", 1)[0]
    return f"{prefix}/{uri_part}", f"#{frag}" if frag else ""


class Draft202012SchemaValidator:
    """Zero-dependency Draft 2020-12 schema validator synced to DESIGNOO schema files."""

    def __init__(
        self,
        root_schema: dict[str, Any],
        registry: dict[str, dict[str, Any]],
        filename_map: dict[str, str] | None = None,
    ) -> None:
        self._root_schema = root_schema
        self._registry = registry
        self._filename_map = filename_map or {}
        self._root_id = str(root_schema.get("$id", ""))

    def iter_errors(self, instance: Any) -> list[SchemaValidationError]:
        errors: list[SchemaValidationError] = []
        self._validate_node(
            instance,
            self._root_schema,
            current_doc_id=self._root_id,
            instance_path="",
            schema_path="#",
            errors=errors,
            collect_all=True,
        )
        return errors

    def is_valid(self, instance: Any) -> bool:
        errors: list[SchemaValidationError] = []
        self._validate_node(
            instance,
            self._root_schema,
            current_doc_id=self._root_id,
            instance_path="",
            schema_path="#",
            errors=errors,
            collect_all=False,
        )
        return len(errors) == 0

    def validate(self, instance: Any) -> None:
        errors = self.iter_errors(instance)
        if errors:
            raise ValueError(f"Schema validation failed: {format_schema_errors(errors)}")

    def __call__(self, instance: Any) -> bool:
        return self.is_valid(instance)

    def _resolve_ref(self, current_doc_id: str, ref: str) -> tuple[dict[str, Any] | bool, str]:
        target_doc_id, pointer = _resolve_uri_ref(current_doc_id, ref)
        if target_doc_id not in self._registry and target_doc_id in self._filename_map:
            target_doc_id = self._filename_map[target_doc_id]
        doc = self._registry.get(target_doc_id)
        if doc is None:
            raise KeyError(f"Unknown schema resource '{target_doc_id}' referenced by '{ref}'")
        resolved = _resolve_json_pointer(doc, pointer)
        return resolved, target_doc_id

    def _matches_subschema(self, instance: Any, schema: dict[str, Any] | bool, doc_id: str) -> bool:
        sub_errors: list[SchemaValidationError] = []
        self._validate_node(
            instance,
            schema,
            current_doc_id=doc_id,
            instance_path="",
            schema_path="",
            errors=sub_errors,
            collect_all=False,
        )
        return len(sub_errors) == 0

    def _validate_node(
        self,
        val: Any,
        schema: dict[str, Any] | bool,
        *,
        current_doc_id: str,
        instance_path: str,
        schema_path: str,
        errors: list[SchemaValidationError],
        collect_all: bool,
    ) -> None:
        def add_err(msg: str) -> None:
            errors.append(
                SchemaValidationError(
                    instance_path=instance_path or "/",
                    message=msg,
                    schema_path=schema_path,
                )
            )

        if schema is True:
            return
        if schema is False:
            add_err("disallowed by boolean false schema")
            return
        if not isinstance(schema, dict):
            return

        doc_id = str(schema.get("$id", current_doc_id))

        if "$ref" in schema:
            ref = str(schema["$ref"])
            target_schema, target_doc_id = self._resolve_ref(doc_id, ref)
            self._validate_node(
                val,
                target_schema,
                current_doc_id=target_doc_id,
                instance_path=instance_path,
                schema_path=f"{schema_path}/$ref",
                errors=errors,
                collect_all=collect_all,
            )
            if not collect_all and errors:
                return

        if "type" in schema:
            expected = schema["type"]
            allowed = expected if isinstance(expected, list) else [expected]
            if not any(_json_type_matches(val, t) for t in allowed):
                add_err(f"must be {expected}")
                if not collect_all:
                    return

        if "const" in schema:
            if not _json_equal(val, schema["const"]):
                add_err(f"must be equal to constant {schema['const']!r}")
                if not collect_all:
                    return

        if "enum" in schema:
            if not any(_json_equal(val, item) for item in schema["enum"]):
                add_err("must be equal to one of the allowed values")
                if not collect_all:
                    return

        if _is_number(val):
            if "minimum" in schema and val < schema["minimum"]:
                add_err(f"must be >= {schema['minimum']}")
            if "maximum" in schema and val > schema["maximum"]:
                add_err(f"must be <= {schema['maximum']}")
            if "exclusiveMinimum" in schema and val <= schema["exclusiveMinimum"]:
                add_err(f"must be > {schema['exclusiveMinimum']}")
            if "exclusiveMaximum" in schema and val >= schema["exclusiveMaximum"]:
                add_err(f"must be < {schema['exclusiveMaximum']}")
            if not collect_all and errors:
                return

        if isinstance(val, str):
            if "minLength" in schema and len(val) < schema["minLength"]:
                add_err(f"must NOT have fewer than {schema['minLength']} characters")
            if "maxLength" in schema and len(val) > schema["maxLength"]:
                add_err(f"must NOT have more than {schema['maxLength']} characters")
            if "pattern" in schema and not _match_ecma_pattern(schema["pattern"], val):
                add_err(f"must match pattern {schema['pattern']!r}")
            if "format" in schema and not _check_format(str(schema["format"]), val):
                add_err(f"must match format \"{schema['format']}\"")
            if not collect_all and errors:
                return

        if isinstance(val, list):
            if "minItems" in schema and len(val) < schema["minItems"]:
                add_err(f"must NOT have fewer than {schema['minItems']} items")
            if "maxItems" in schema and len(val) > schema["maxItems"]:
                add_err(f"must NOT have more than {schema['maxItems']} items")
            if schema.get("uniqueItems") is True:
                for i in range(len(val)):
                    for j in range(i + 1, len(val)):
                        if _json_equal(val[i], val[j]):
                            add_err(f"must NOT have duplicate items (items ## {i} and {j} are identical)")
                            break
                    else:
                        continue
                    break
            prefix_items = schema.get("prefixItems")
            start_idx = 0
            if isinstance(prefix_items, list):
                start_idx = len(prefix_items)
                for idx, subschema in enumerate(prefix_items):
                    if idx < len(val):
                        self._validate_node(
                            val[idx],
                            subschema,
                            current_doc_id=doc_id,
                            instance_path=f"{instance_path}/{idx}",
                            schema_path=f"{schema_path}/prefixItems/{idx}",
                            errors=errors,
                            collect_all=collect_all,
                        )
                        if not collect_all and errors:
                            return
            if "items" in schema:
                item_schema = schema["items"]
                for idx in range(start_idx, len(val)):
                    self._validate_node(
                        val[idx],
                        item_schema,
                        current_doc_id=doc_id,
                        instance_path=f"{instance_path}/{idx}",
                        schema_path=f"{schema_path}/items",
                        errors=errors,
                        collect_all=collect_all,
                    )
                    if not collect_all and errors:
                        return
            if "contains" in schema:
                contains_schema = schema["contains"]
                if not any(self._matches_subschema(elem, contains_schema, doc_id) for elem in val):
                    add_err("must contain at least 1 valid item(s)")
            if not collect_all and errors:
                return

        if isinstance(val, dict):
            if "minProperties" in schema and len(val) < schema["minProperties"]:
                add_err(f"must NOT have fewer than {schema['minProperties']} properties")
            if "required" in schema:
                for req_key in schema["required"]:
                    if req_key not in val:
                        add_err(f"must have required property '{req_key}'")
                        if not collect_all:
                            return
            props = schema.get("properties", {})
            if isinstance(props, dict):
                for prop_key, prop_schema in props.items():
                    if prop_key in val:
                        self._validate_node(
                            val[prop_key],
                            prop_schema,
                            current_doc_id=doc_id,
                            instance_path=f"{instance_path}/{prop_key}",
                            schema_path=f"{schema_path}/properties/{prop_key}",
                            errors=errors,
                            collect_all=collect_all,
                        )
                        if not collect_all and errors:
                            return
            if "additionalProperties" in schema:
                add_prop = schema["additionalProperties"]
                known_keys = set(props.keys()) if isinstance(props, dict) else set()
                for k, v in val.items():
                    if k in known_keys:
                        continue
                    if add_prop is False:
                        add_err(f"must NOT have additional properties ({k})")
                        if not collect_all:
                            return
                    elif isinstance(add_prop, dict):
                        self._validate_node(
                            v,
                            add_prop,
                            current_doc_id=doc_id,
                            instance_path=f"{instance_path}/{k}",
                            schema_path=f"{schema_path}/additionalProperties",
                            errors=errors,
                            collect_all=collect_all,
                        )
                        if not collect_all and errors:
                            return

        if "allOf" in schema:
            for idx, sub in enumerate(schema["allOf"]):
                self._validate_node(
                    val,
                    sub,
                    current_doc_id=doc_id,
                    instance_path=instance_path,
                    schema_path=f"{schema_path}/allOf/{idx}",
                    errors=errors,
                    collect_all=collect_all,
                )
                if not collect_all and errors:
                    return

        if "anyOf" in schema:
            if not any(self._matches_subschema(val, sub, doc_id) for sub in schema["anyOf"]):
                add_err("must match a schema in anyOf")
                if not collect_all:
                    return

        if "oneOf" in schema:
            matches = sum(1 for sub in schema["oneOf"] if self._matches_subschema(val, sub, doc_id))
            if matches != 1:
                add_err(f"must match exactly one schema in oneOf (matched {matches})")
                if not collect_all:
                    return

        if "not" in schema:
            if self._matches_subschema(val, schema["not"], doc_id):
                add_err("must NOT be valid")
                if not collect_all:
                    return

        if "if" in schema:
            if self._matches_subschema(val, schema["if"], doc_id):
                if "then" in schema:
                    self._validate_node(
                        val,
                        schema["then"],
                        current_doc_id=doc_id,
                        instance_path=instance_path,
                        schema_path=f"{schema_path}/then",
                        errors=errors,
                        collect_all=collect_all,
                    )
            elif "else" in schema:
                self._validate_node(
                    val,
                    schema["else"],
                    current_doc_id=doc_id,
                    instance_path=instance_path,
                    schema_path=f"{schema_path}/else",
                    errors=errors,
                    collect_all=collect_all,
                )


class ContractValidatorSet:
    def __init__(self, validators: dict[SchemaKey, Draft202012SchemaValidator]) -> None:
        self.validators = validators

    def __getitem__(self, key: SchemaKey) -> Draft202012SchemaValidator:
        return self.validators[key]

    def validate(self, schema_key: SchemaKey, instance: Any) -> list[SchemaValidationError]:
        return self.validators[schema_key].iter_errors(instance)


def format_schema_errors(errors: list[SchemaValidationError] | None) -> str:
    if not errors:
        return "none"
    return "; ".join(f"{e.instance_path or '/'} {e.message}" for e in errors)


def create_contract_validators(schemas_dir: str | Path | None = None) -> ContractValidatorSet:
    resolved_dir = Path(schemas_dir) if schemas_dir is not None else get_schemas_dir()
    loaded: dict[SchemaKey, dict[str, Any]] = {}
    registry: dict[str, dict[str, Any]] = {}
    filename_map: dict[str, str] = {}

    for key, filename in SCHEMA_FILES.items():
        schema_path = resolved_dir / filename
        parsed = json.loads(schema_path.read_text(encoding="utf-8"))
        schema_id = str(parsed["$id"])
        loaded[key] = parsed
        registry[schema_id] = parsed
        filename_map[filename] = schema_id

    validators: dict[SchemaKey, Draft202012SchemaValidator] = {
        key: Draft202012SchemaValidator(schema, registry=registry, filename_map=filename_map)
        for key, schema in loaded.items()
    }
    return ContractValidatorSet(validators)
