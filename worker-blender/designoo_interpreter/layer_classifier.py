from __future__ import annotations

from collections.abc import Iterable
import re

from designoo_contracts.errors.codes import DxfLayerCategory
from designoo_interpreter.types import (
    InterpreterConfig,
    LayerClassificationResult,
)

_DELIMITER_RE = re.compile(r"[-_./\\:|\s,;()\[\]]+")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_ALPHA_DIGIT_BOUNDARY_RE = re.compile(r"([A-Za-z])([0-9])|([0-9])([A-Za-z])")

# Compound words that must stay intact rather than being camelCase-split into false-positive tokens.
_COMPOUND_WORD_EXCLUSIONS: frozenset[str] = frozenset(
    {
        "COLOR",
        "COLORS",
        "COLOUR",
        "COLOURS",
        "COLLAGE",
        "DOORBELL",
        "DOORKNOB",
        "DOORSILL",
        "DOORWAY",
        "DOORWAYS",
        "DRYWALL",
        "WALLBOARD",
        "WALLPAPER",
        "WALLPAPERS",
        "WATERCOLOR",
        "WINDOWSILL",
    }
)

_CATEGORY_TOKENS: dict[DxfLayerCategory, frozenset[str]] = {
    "walls": frozenset(
        {
            "WALL",
            "WALLS",
            "PART",
            "PARTITION",
            "PARTITIONS",
            "MUR",
            "MURS",
            "MURO",
            "MUROS",
            "PAROI",
            "CLOISON",
            "CLOISONS",
            "WAND",
            "WAENDE",
        }
    ),
    "doors": frozenset(
        {
            "DOOR",
            "DOORS",
            "PORTE",
            "PORTES",
            "PORTA",
            "PUERTA",
            "PUERTAS",
            "TUER",
            "TUEREN",
        }
    ),
    "windows": frozenset(
        {
            "WIN",
            "WINS",
            "WINDOW",
            "WINDOWS",
            "GLAZ",
            "GLAZING",
            "FENETRE",
            "FENETRES",
            "VENTANA",
            "VENTANAS",
            "FINESTRA",
            "FENSTER",
        }
    ),
    "columns": frozenset(
        {
            "COL",
            "COLS",
            "COLUMN",
            "COLUMNS",
            "PILLAR",
            "PILLARS",
            "PILASTER",
            "PILASTERS",
            "POTEAU",
            "POTEAUX",
            "PILIER",
            "PILIERS",
            "COLUMNA",
            "COLUMNAS",
            "STUTZE",
        }
    ),
    "dimensions": frozenset(
        {
            "DIM",
            "DIMS",
            "DIMENSION",
            "DIMENSIONS",
            "COTATION",
            "COTATIONS",
            "COTA",
            "COTAS",
        }
    ),
    "mep": frozenset(
        {
            "MEP",
            "ELEC",
            "ELECTRICAL",
            "POWER",
            "POWR",
            "LIGHTING",
            "LITE",
            "LTG",
            "TELECOM",
            "PLUMB",
            "PLUMBING",
            "SANITARY",
            "SANR",
            "DOMW",
            "DRAINAGE",
            "SEWER",
            "HVAC",
            "MECHANICAL",
            "MECH",
            "DUCT",
            "DUCTWORK",
            "VENTILATION",
            "PIPE",
            "PIPES",
            "PIPING",
            "SPRINKLER",
            "SPRINKLERS",
        }
    ),
    "ignore": frozenset(
        {
            "DEFPOINTS",
            "NOPLOT",
            "NPLT",
            "NOPRINT",
            "VIEWPORT",
            "VIEWPORTS",
            "VPORT",
            "VPORTS",
            "MVIEW",
            "TITLEBLOCK",
            "TBLOCK",
            "BORDER",
            "BORDERS",
            "STAMP",
            "LOGO",
            "XREF",
            "XREFS",
            "UNDERLAY",
            "UNDERLAYS",
            "RASTER",
            "WIPEOUT",
            "PROXY",
            "HATCH",
            "HATCHING",
            "PATT",
            "PATTERN",
            "POCHE",
            "FURN",
            "FURNITURE",
            "CASEWORK",
            "MILLWORK",
            "ENTOURAGE",
            "LANDSCAPE",
            "SHADOW",
            "SHADOWS",
            "SCRATCH",
            "TEMP",
        }
    ),
}

# Qualified AIA discipline + 4-letter codes that are ambiguous standalone without a discipline prefix.
_DISCIPLINE_QUALIFIED_CATEGORY_TOKENS: dict[tuple[frozenset[str], frozenset[str]], DxfLayerCategory] = {
    (frozenset({"A", "I"}), frozenset({"DR", "DRS"})): "doors",
    (frozenset({"E"}), frozenset({"LIGHT", "DATA", "COMM", "COMMS", "FIRE"})): "mep",
    (frozenset({"M", "P", "FP"}), frozenset({"WATER", "VENT", "FIRE", "AC", "FP"})): "mep",
}

# Pure drafting / annotation / reference tokens that map to "ignore" only when NO structural
# architectural category token is present alongside them.
_PURE_ANNOTATION_IGNORE_TOKENS: frozenset[str] = frozenset(
    {
        "TEXT",
        "TXT",
        "NOTE",
        "NOTES",
        "ANNO",
        "ANNOTATION",
        "ANNOTATIONS",
        "LEGEND",
        "LEGENDS",
        "KEYNOTE",
        "KEYNOTES",
        "TITLE",
        "SHEET",
        "SHEETS",
        "GRID",
        "GRIDS",
        "AXIS",
        "AXES",
    }
)

# Qualifiers that prevent a layer with a structural/opening token from being auto-classified
# into architectural geometry (e.g., WALL_TEXT, DOOR_SCHEDULE, WINDOW_FRAME_DETAIL, COL_GRID, WALL_DEMO).
_ARCHITECTURAL_DISQUALIFIER_TOKENS: frozenset[str] = frozenset(
    {
        "ABOVE",
        "ANNO",
        "ANNOTATION",
        "ANNOTATIONS",
        "AXES",
        "AXIS",
        "BELOW",
        "CALLOUT",
        "CALLOUTS",
        "CENTERLINE",
        "CL",
        "DEMO",
        "DEMOLITION",
        "DETAIL",
        "DETAILS",
        "ELEV",
        "ELEVATION",
        "GRID",
        "GRIDS",
        "HATCH",
        "HATCHING",
        "KEY",
        "KEYNOTE",
        "KEYNOTES",
        "LABEL",
        "LABELS",
        "LEADER",
        "LEGEND",
        "MARK",
        "MARKS",
        "NOTE",
        "NOTES",
        "NUM",
        "NUMBER",
        "OH",
        "OVERHEAD",
        "PATT",
        "PATTERN",
        "POCHE",
        "REF",
        "REFERENCE",
        "REMOVAL",
        "REMOVE",
        "SCHED",
        "SCHEDULE",
        "SECT",
        "SECTION",
        "SYMB",
        "SYMBOL",
        "SYMBOLS",
        "TAG",
        "TAGS",
        "TEMP",
        "TEXT",
        "TXT",
    }
)

_ARCHITECTURAL_ELEMENT_CATEGORIES: frozenset[DxfLayerCategory] = frozenset(
    {"walls", "doors", "windows", "columns", "mep"}
)


def normalize_layer_tokens(layer_name: str) -> tuple[str, tuple[str, ...]]:
    """Normalize a DXF layer name into canonical uppercase form and tokens without mutating the source."""
    if not isinstance(layer_name, str):
        raise TypeError(f"layer_name must be a str, got {type(layer_name).__name__}")
    trimmed = layer_name.strip()
    if not trimmed:
        return "", ()

    rough_parts = [part for part in _DELIMITER_RE.split(trimmed) if part]
    tokens: list[str] = []
    for part in rough_parts:
        upper_part = part.upper()
        if upper_part in _COMPOUND_WORD_EXCLUSIONS:
            tokens.append(upper_part)
            continue
        split_camel = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", part)
        split_alnum = _ALPHA_DIGIT_BOUNDARY_RE.sub(
            lambda m: f"{m.group(1)}_{m.group(2)}" if m.group(1) else f"{m.group(3)}_{m.group(4)}",
            split_camel,
        )
        for sub in split_alnum.split("_"):
            cleaned = sub.strip().upper()
            if cleaned:
                tokens.append(cleaned)

    normalized = "-".join(tokens) if tokens else trimmed.upper()
    return normalized, tuple(tokens)


def _lookup_explicit_mapping(
    layer_name: str,
    config: InterpreterConfig,
) -> tuple[DxfLayerCategory, str] | None:
    if not config.explicit_layer_mappings:
        return None
    if layer_name in config.explicit_layer_mappings:
        return config.explicit_layer_mappings[layer_name], f"explicit_exact:{layer_name}"

    if config.case_insensitive_explicit_mapping:
        folded = layer_name.strip().casefold()
        for key, category in config.explicit_layer_mappings.items():
            if key.strip().casefold() == folded:
                return category, f"explicit_case_insensitive:{key}"
    return None


def classify_layer(
    layer_name: str,
    *,
    config: InterpreterConfig | None = None,
) -> LayerClassificationResult:
    """Deterministically classify a single DXF layer name using explicit overrides then token rules."""
    if not isinstance(layer_name, str):
        raise TypeError(f"layer_name must be a str, got {type(layer_name).__name__}")

    cfg = config or InterpreterConfig()
    normalized_name, tokens = normalize_layer_tokens(layer_name)

    explicit = _lookup_explicit_mapping(layer_name, cfg)
    if explicit is not None:
        category, rule_name = explicit
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="mapped",
            category=category,
            decision_source="explicit_override",
            data_origin="user_confirmed",
            matched_rule=rule_name,
            reason=f"Matched explicit layer mapping override ({rule_name}) -> '{category}'.",
        )

    if not tokens:
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name="",
            tokens=(),
            status="unmapped",
            category=None,
            decision_source="unmapped_default",
            data_origin="detected",
            matched_rule="empty_layer_name",
            reason="Empty or whitespace-only DXF layer name cannot be classified automatically.",
        )

    if tokens == ("0",):
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="unmapped",
            category=None,
            decision_source="unmapped_default",
            data_origin="detected",
            matched_rule="dxf_default_layer_zero",
            reason=(
                "DXF default layer '0' is preserved as unmapped unless an explicit layer mapping "
                "or parent block layer resolution assigns a semantic category."
            ),
        )

    token_set = set(tokens)
    matched_categories: set[DxfLayerCategory] = set()
    matched_tokens_by_category: dict[DxfLayerCategory, list[str]] = {}

    for category, vocab in _CATEGORY_TOKENS.items():
        hits = sorted(tok for tok in token_set if tok in vocab)
        if hits:
            matched_categories.add(category)
            matched_tokens_by_category[category] = hits

    if len(tokens) >= 2:
        rest_tokens = set(tokens[1:])
        for (prefixes, short_tokens), category in _DISCIPLINE_QUALIFIED_CATEGORY_TOKENS.items():
            if tokens[0] in prefixes:
                hits = sorted(tok for tok in rest_tokens if tok in short_tokens)
                if hits:
                    matched_categories.add(category)
                    matched_tokens_by_category.setdefault(category, []).extend(hits)

    # Disqualify architectural geometry when combined with non-plan / annotation / grid / demo qualifiers.
    arch_matches = sorted(cat for cat in matched_categories if cat in _ARCHITECTURAL_ELEMENT_CATEGORIES)
    disqualifiers = sorted(tok for tok in token_set if tok in _ARCHITECTURAL_DISQUALIFIER_TOKENS)
    if arch_matches and disqualifiers:
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="unmapped",
            category=None,
            candidate_categories=tuple(arch_matches) if len(arch_matches) >= 2 else (),
            decision_source="unmapped_default",
            data_origin="detected",
            matched_rule=f"disqualified_architectural_qualifier:{','.join(disqualifiers)}",
            reason=(
                f"Layer contains architectural token(s) for {arch_matches} alongside non-plan "
                f"qualifier(s) {disqualifiers}; kept unmapped to avoid false-positive classification."
            ),
        )

    if len(matched_categories) > 1:
        candidates = tuple(sorted(matched_categories))
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="ambiguous",
            category=None,
            candidate_categories=candidates,
            decision_source="ambiguous_conflict",
            data_origin="inferred",
            matched_rule=f"ambiguous_conflict:{','.join(candidates)}",
            reason=(
                f"Layer tokens {list(tokens)} match multiple conflicting DSS categories "
                f"{list(candidates)}; human confirmation is required."
            ),
        )

    if len(matched_categories) == 1:
        category = next(iter(matched_categories))
        hits = sorted(set(matched_tokens_by_category[category]))
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="mapped",
            category=category,
            decision_source="default_rule",
            data_origin="inferred",
            matched_rule=f"default_rule:{category}:{','.join(hits)}",
            reason=f"Token(s) {hits} deterministically matched DSS layer category '{category}'.",
        )

    pure_ignore_hits = sorted(tok for tok in token_set if tok in _PURE_ANNOTATION_IGNORE_TOKENS)
    if pure_ignore_hits:
        return LayerClassificationResult(
            original_layer_name=layer_name,
            normalized_layer_name=normalized_name,
            tokens=tokens,
            status="mapped",
            category="ignore",
            decision_source="default_rule",
            data_origin="inferred",
            matched_rule=f"default_rule:ignore:{','.join(pure_ignore_hits)}",
            reason=(
                f"Non-structural drafting token(s) {pure_ignore_hits} without architectural "
                "geometry tokens matched category 'ignore'."
            ),
        )

    return LayerClassificationResult(
        original_layer_name=layer_name,
        normalized_layer_name=normalized_name,
        tokens=tokens,
        status="unmapped",
        category=None,
        decision_source="unmapped_default",
        data_origin="detected",
        matched_rule="unmapped_no_matching_rule",
        reason=(
            f"No deterministic classification rule matched normalized layer '{normalized_name}'; "
            "explicit mapping is required."
        ),
    )


def classify_layers(
    layer_names: Iterable[str],
    *,
    config: InterpreterConfig | None = None,
) -> tuple[LayerClassificationResult, ...]:
    """Classify a collection of layer names deterministically in sorted unique order."""
    cfg = config or InterpreterConfig()
    unique_names = sorted(set(layer_names), key=lambda name: (name.casefold(), name))
    return tuple(classify_layer(name, config=cfg) for name in unique_names)
