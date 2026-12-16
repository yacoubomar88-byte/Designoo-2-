from __future__ import annotations

import importlib.util
import io
import math
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf.extraction_types import (  # noqa: E402
    DxfGeometryExtractionConfig,
    ExtractedArcPrimitive,
    ExtractedCirclePrimitive,
    ExtractedEllipsePrimitive,
    ExtractedLinePrimitive,
    ExtractedPointPrimitive,
    ExtractedPolylinePrimitive,
)
from designoo_dxf.extractor import (  # noqa: E402
    DxfExtractionError,
    extract_dxf_geometry,
    extract_dxf_geometry_from_document,
    extract_dxf_geometry_from_document_or_raise,
)
from designoo_dxf.inspector import inspect_dxf  # noqa: E402
from designoo_dxf.transforms import build_insert_matrix44  # noqa: E402
from designoo_dxf.diagnostics import DxfDiagnostic  # noqa: E402
from designoo_dxf.types import (  # noqa: E402
    DxfInput,
    DxfInspectionReport,
    DxfLayerInfo,
    DxfUnitInfo,
    DxfVersionInfo,
)

EXPECTED_EZDXF_VERSION = "1.4.5"
HAS_EZDXF = importlib.util.find_spec("ezdxf") is not None
REQUIRE_LIVE_EZDXF = os.environ.get("DESIGNOO_REQUIRE_LIVE_EZDXF") == "1"
TOL = 1e-9


def _require_ezdxf_exact():
    import ezdxf  # type: ignore[import-not-found]

    detected = getattr(ezdxf, "__version__", None)
    if detected != EXPECTED_EZDXF_VERSION:
        raise AssertionError(
            f"P2.2 primitive extractor tests require ezdxf=={EXPECTED_EZDXF_VERSION}, found {detected!r}"
        )
    return ezdxf


def _make_inspection_report(
    *,
    status: str = "ok",
    primary_error_code: str | None = None,
    detected_unit_label: str = "m",
    unit_status: str = "known_metric",
    scale_factor_to_meters: float | None = 1.0,
    unit_confirmation_required: bool = False,
    insunits_raw: int | None = 6,
    measurement_raw: int | None = 1,
    measurement_label: str = "metric",
    layers: tuple[DxfLayerInfo, ...] = (),
) -> DxfInspectionReport:
    return DxfInspectionReport(
        status=status,  # type: ignore[arg-type]
        primary_error_code=primary_error_code,
        original_filename="test_plan.dxf",
        file_size_bytes=256,
        file_sha256="c" * 64,
        dxf_format="ascii",
        version=DxfVersionInfo(acadver="AC1032", label="AutoCAD 2018+", is_supported=True, is_legacy=False),
        units=DxfUnitInfo(
            insunits_raw=insunits_raw,
            detected_unit_label=detected_unit_label,  # type: ignore[arg-type]
            unit_status=unit_status,  # type: ignore[arg-type]
            scale_factor_to_meters=scale_factor_to_meters,
            unit_confirmation_required=unit_confirmation_required,
            measurement_raw=measurement_raw,
            measurement_label=measurement_label,  # type: ignore[arg-type]
        ),
        layers=layers,
        diagnostics=(
            (
                DxfDiagnostic(
                    code=primary_error_code,
                    severity="error",
                    message="Rejected in P2.1",
                ),
            )
            if status == "rejected" and primary_error_code
            else ()
        ),
    )


class _DummyDoc:
    def __init__(
        self,
        entities: list[object] | None = None,
        blocks: dict[str, list[object]] | None = None,
    ) -> None:
        self._entities = entities or []
        self.blocks = blocks or {}

    def modelspace(self) -> list[object]:
        return self._entities


class _DummyDxf:
    def __init__(self, **kwargs: object) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _DummyEntity:
    def __init__(self, dxftype_name: str, **dxf_attrs: object) -> None:
        self._dxftype = dxftype_name
        self.dxf = _DummyDxf(**dxf_attrs)

    def dxftype(self) -> str:
        return self._dxftype


class _DummyLwPolyline(_DummyEntity):
    def __init__(
        self,
        points_xyseb: list[tuple[float, float, float, float, float]],
        *,
        closed: bool = False,
        **dxf_attrs: object,
    ) -> None:
        super().__init__("LWPOLYLINE", **dxf_attrs)
        self._points = list(points_xyseb)
        self.closed = closed

    def __len__(self) -> int:
        return len(self._points)

    def get_points(self, format: str = "xyseb") -> list[tuple[float, float, float, float, float]]:
        return list(self._points)


class _DummyPolyline(_DummyEntity):
    def __init__(
        self,
        vertices: list[tuple[tuple[float, float, float], float]],
        *,
        is_3d: bool = False,
        is_closed: bool = False,
        **dxf_attrs: object,
    ) -> None:
        super().__init__("POLYLINE", **dxf_attrs)
        self._mode = "AcDb3dPolyline" if is_3d else "AcDb2dPolyline"
        self.is_closed = is_closed
        self.vertices = [
            _DummyEntity("VERTEX", location=loc, bulge=bulge)
            for loc, bulge in vertices
        ]

    def get_mode(self) -> str:
        return self._mode


def _make_stub_ezdxf_module(read_calls: list[int] | None = None) -> types.ModuleType:
    class _StubMatrix44:
        def __init__(self, values: tuple[float, ...] | list[float] | None = None) -> None:
            if values is None:
                self._m = [
                    1.0, 0.0, 0.0, 0.0,
                    0.0, 1.0, 0.0, 0.0,
                    0.0, 0.0, 1.0, 0.0,
                    0.0, 0.0, 0.0, 1.0,
                ]
            else:
                self._m = [float(v) for v in values]

        def copy(self) -> "_StubMatrix44":
            return _StubMatrix44(self._m)

        def get_row(self, idx: int) -> tuple[float, float, float, float]:
            off = idx * 4
            return (self._m[off], self._m[off + 1], self._m[off + 2], self._m[off + 3])

        @classmethod
        def translate(cls, dx: float, dy: float, dz: float) -> "_StubMatrix44":
            return cls([
                1.0, 0.0, 0.0, 0.0,
                0.0, 1.0, 0.0, 0.0,
                0.0, 0.0, 1.0, 0.0,
                dx, dy, dz, 1.0,
            ])

        @classmethod
        def scale(cls, sx: float, sy: float, sz: float) -> "_StubMatrix44":
            return cls([
                sx, 0.0, 0.0, 0.0,
                0.0, sy, 0.0, 0.0,
                0.0, 0.0, sz, 0.0,
                0.0, 0.0, 0.0, 1.0,
            ])

        @classmethod
        def z_rotate(cls, angle_rad: float) -> "_StubMatrix44":
            c = math.cos(angle_rad)
            s = math.sin(angle_rad)
            return cls([
                c, s, 0.0, 0.0,
                -s, c, 0.0, 0.0,
                0.0, 0.0, 1.0, 0.0,
                0.0, 0.0, 0.0, 1.0,
            ])

        @classmethod
        def ucs(cls, ux: tuple[float, ...], uy: tuple[float, ...], uz: tuple[float, ...]) -> "_StubMatrix44":
            return cls([
                ux[0], ux[1], ux[2], 0.0,
                uy[0], uy[1], uy[2], 0.0,
                uz[0], uz[1], uz[2], 0.0,
                0.0, 0.0, 0.0, 1.0,
            ])

        @classmethod
        def chain(cls, *matrices: "_StubMatrix44") -> "_StubMatrix44":
            cur = cls()
            for mat in matrices:
                out = [0.0] * 16
                for r in range(4):
                    for c in range(4):
                        out[r * 4 + c] = sum(cur._m[r * 4 + k] * mat._m[k * 4 + c] for k in range(4))
                cur = cls(out)
            return cur

        def transform(self, pt: tuple[float, float, float]) -> tuple[float, float, float]:
            x, y, z = pt
            m = self._m
            return (
                x * m[0] + y * m[4] + z * m[8] + m[12],
                x * m[1] + y * m[5] + z * m[9] + m[13],
                x * m[2] + y * m[6] + z * m[10] + m[14],
            )

        def transform_direction(self, vec: tuple[float, float, float]) -> tuple[float, float, float]:
            x, y, z = vec
            m = self._m
            return (
                x * m[0] + y * m[4] + z * m[8],
                x * m[1] + y * m[5] + z * m[9],
                x * m[2] + y * m[6] + z * m[10],
            )

    class _StubOCS:
        def __init__(self, extrusion: tuple[float, float, float]) -> None:
            nx, ny, nz = extrusion
            mag = math.sqrt(nx * nx + ny * ny + nz * nz)
            uz = (nx / mag, ny / mag, nz / mag)
            if abs(uz[0]) < 1.0 / 64.0 and abs(uz[1]) < 1.0 / 64.0:
                ax = (0.0, 1.0, 0.0)
            else:
                ax = (0.0, 0.0, 1.0)
            ux_raw = (
                ax[1] * uz[2] - ax[2] * uz[1],
                ax[2] * uz[0] - ax[0] * uz[2],
                ax[0] * uz[1] - ax[1] * uz[0],
            )
            ux_mag = math.sqrt(sum(c * c for c in ux_raw))
            ux = tuple(c / ux_mag for c in ux_raw)
            uy = (
                uz[1] * ux[2] - uz[2] * ux[1],
                uz[2] * ux[0] - uz[0] * ux[2],
                uz[0] * ux[1] - uz[1] * ux[0],
            )
            self.ux = ux
            self.uy = uy
            self.uz = uz

        def to_wcs(self, pt: tuple[float, float, float]) -> tuple[float, float, float]:
            x, y, z = pt
            return (
                x * self.ux[0] + y * self.uy[0] + z * self.uz[0],
                x * self.ux[1] + y * self.uy[1] + z * self.uz[1],
                x * self.ux[2] + y * self.uy[2] + z * self.uz[2],
            )

    class _StubConstructionEllipse:
        def __init__(
            self,
            *,
            center: tuple[float, float, float],
            major_axis: tuple[float, float, float],
            ratio: float,
            extrusion: tuple[float, float, float] = (0.0, 0.0, 1.0),
            start_param: float = 0.0,
            end_param: float = math.tau,
        ) -> None:
            self.center = tuple(float(c) for c in center)
            self.major_axis = tuple(float(c) for c in major_axis)
            self.ratio = float(ratio)
            self.extrusion = tuple(float(c) for c in extrusion)
            self.start_param = float(start_param)
            self.end_param = float(end_param)

        @property
        def minor_axis(self) -> tuple[float, float, float]:
            nx, ny, nz = self.extrusion
            nmag = math.sqrt(nx * nx + ny * ny + nz * nz)
            n = (nx / nmag, ny / nmag, nz / nmag)
            mx, my, mz = self.major_axis
            perp = (
                n[1] * mz - n[2] * my,
                n[2] * mx - n[0] * mz,
                n[0] * my - n[1] * mx,
            )
            return (perp[0] * self.ratio, perp[1] * self.ratio, perp[2] * self.ratio)

        def _eval(self, t: float) -> tuple[float, float, float]:
            mn = self.minor_axis
            ct = math.cos(t)
            st = math.sin(t)
            return (
                self.center[0] + ct * self.major_axis[0] + st * mn[0],
                self.center[1] + ct * self.major_axis[1] + st * mn[1],
                self.center[2] + ct * self.major_axis[2] + st * mn[2],
            )

        @property
        def start_point(self) -> tuple[float, float, float]:
            return self._eval(self.start_param)

        @property
        def end_point(self) -> tuple[float, float, float]:
            return self._eval(self.end_param)

        def transform(self, mat: _StubMatrix44) -> None:
            self.center = mat.transform(self.center)
            self.major_axis = mat.transform_direction(self.major_axis)
            self.extrusion = mat.transform_direction(self.extrusion)

    def _stub_read(stream):
        if read_calls is not None:
            read_calls.append(1)
        _ = stream.read()
        raise AssertionError("Stub read() must not be called when config fails closed")

    math_mod = types.ModuleType("ezdxf.math")
    math_mod.Matrix44 = _StubMatrix44  # type: ignore[attr-defined]
    math_mod.OCS = _StubOCS  # type: ignore[attr-defined]
    math_mod.ConstructionEllipse = _StubConstructionEllipse  # type: ignore[attr-defined]

    ez_mod = types.ModuleType("ezdxf_stub")
    ez_mod.__version__ = EXPECTED_EZDXF_VERSION  # type: ignore[attr-defined]
    ez_mod.DXFError = type("DXFError", (Exception,), {})  # type: ignore[attr-defined]
    ez_mod.DXFStructureError = type("DXFStructureError", (ez_mod.DXFError,), {})  # type: ignore[attr-defined]
    ez_mod.DXFVersionError = type("DXFVersionError", (ez_mod.DXFError,), {})  # type: ignore[attr-defined]
    ez_mod.DXFValueError = type("DXFValueError", (ez_mod.DXFError,), {})  # type: ignore[attr-defined]
    ez_mod.math = math_mod  # type: ignore[attr-defined]
    ez_mod.read = _stub_read  # type: ignore[attr-defined]
    return ez_mod


class TestExtractorPoliciesAndLimitsStdlib(unittest.TestCase):
    """Stdlib boundary, fail-closed policy, and dependency-gate tests."""

    def test_rejected_inspection_fails_closed(self) -> None:
        bad_report = _make_inspection_report(
            status="rejected",
            primary_error_code="DXF_INVALID_FORMAT",
        )
        res = extract_dxf_geometry_from_document(_DummyDoc(), bad_report)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())
        with self.assertRaises(DxfExtractionError) as ctx:
            extract_dxf_geometry_from_document_or_raise(_DummyDoc(), bad_report)
        self.assertEqual(ctx.exception.result.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")

    def test_strict_unit_confirmation_gates(self) -> None:
        for label, status, insunits, raw_scale in (
            ("inches", "known_imperial", 1, 0.0254),
            ("feet", "known_imperial", 2, 0.3048),
            ("unitless", "unitless", 0, None),
            ("missing", "missing", None, None),
            ("unsupported", "unsupported", 14, None),
        ):
            rep = _make_inspection_report(
                detected_unit_label=label,
                unit_status=status,
                scale_factor_to_meters=raw_scale,
                unit_confirmation_required=True,
                insunits_raw=insunits,
                measurement_raw=None,
                measurement_label="unknown",
            )
            res_req = extract_dxf_geometry_from_document(
                _DummyDoc(),
                rep,
                config=DxfGeometryExtractionConfig(require_confirmed_units=True),
            )
            self.assertFalse(res_req.ok)
            self.assertEqual(res_req.primary_error_code, "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED")
            self.assertEqual(res_req.primitives, ())

            res_metric = extract_dxf_geometry_from_document(
                _DummyDoc(),
                rep,
                config=DxfGeometryExtractionConfig(require_metric_scale=True),
            )
            self.assertFalse(res_metric.ok)
            self.assertEqual(res_metric.primary_error_code, "DXF_EXTRACTION_UNITS_CONFIRMATION_REQUIRED")

    def test_missing_ezdxf_fails_closed_without_mocks(self) -> None:
        if HAS_EZDXF:
            ezdxf = _require_ezdxf_exact()
            self.assertEqual(ezdxf.__version__, EXPECTED_EZDXF_VERSION)
            return

        if REQUIRE_LIVE_EZDXF:
            self.fail(
                "DESIGNOO_REQUIRE_LIVE_EZDXF=1 is set, but 'ezdxf' is not installed in this environment"
            )

        rep = _make_inspection_report()
        res = extract_dxf_geometry_from_document(_DummyDoc(), rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rejected")
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INGESTION_FAILED")
        self.assertEqual(res.primitives, ())

    def test_invalid_doc_and_inspection_type_rejected(self) -> None:
        with self.assertRaises(TypeError):
            extract_dxf_geometry_from_document(_DummyDoc(), "not_a_report")  # type: ignore[arg-type]

        rep = _make_inspection_report()
        res = extract_dxf_geometry_from_document(object(), rep)
        self.assertFalse(res.ok)
        self.assertEqual(res.primary_error_code, "DXF_EXTRACTION_INTERNAL_ERROR")
        self.assertEqual(res.primitives, ())

    def test_unsupported_config_rejected_before_dxf_parsing(self) -> None:
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(tessellation_mode="analytic_with_tessellation")
        with self.assertRaises(ValueError):
            DxfGeometryExtractionConfig(include_paperspace=True)

        read_calls: list[int] = []
        spy_ezdxf = _make_stub_ezdxf_module(read_calls=read_calls)

        # Even if a caller bypasses dataclass __post_init__, extractors must reject pre-parse.
        bypassed_tess = object.__new__(DxfGeometryExtractionConfig)
        for fld in DxfGeometryExtractionConfig.__dataclass_fields__:
            object.__setattr__(bypassed_tess, fld, getattr(DxfGeometryExtractionConfig(), fld))
        object.__setattr__(bypassed_tess, "tessellation_mode", "analytic_with_tessellation")

        bypassed_ps = object.__new__(DxfGeometryExtractionConfig)
        for fld in DxfGeometryExtractionConfig.__dataclass_fields__:
            object.__setattr__(bypassed_ps, fld, getattr(DxfGeometryExtractionConfig(), fld))
        object.__setattr__(bypassed_ps, "include_paperspace", True)

        valid_ascii_dxf = b"  0\nSECTION\n  2\nHEADER\n  9\n$ACADVER\n  1\nAC1032\n  0\nENDSEC\n  0\nEOF\n"
        rep = _make_inspection_report()
        for bad_cfg in (bypassed_tess, bypassed_ps):
            with self.assertRaises(ValueError):
                extract_dxf_geometry(valid_ascii_dxf, config=bad_cfg, ezdxf_module=spy_ezdxf)
            with self.assertRaises(ValueError):
                extract_dxf_geometry_from_document(_DummyDoc(), rep, config=bad_cfg, ezdxf_module=spy_ezdxf)

        self.assertEqual(read_calls, [])

    def test_entity_invisible_flag_preserved_across_all_supported_types(self) -> None:
        stub_ezdxf = _make_stub_ezdxf_module()
        rep = _make_inspection_report(
            layers=(DxfLayerInfo(name="A-WALL", is_on=True, is_frozen=False, is_locked=False, color=7),)
        )

        def _build_entities(inv: int | None) -> list[object]:
            extra: dict[str, object] = {} if inv is None else {"invisible": inv}
            return [
                _DummyEntity("LINE", handle="10", layer="A-WALL", start=(0.0, 0.0, 0.0), end=(3.0, 4.0, 0.0), **extra),
                _DummyEntity("POINT", handle="11", layer="A-WALL", location=(1.0, 2.0, 0.0), **extra),
                _DummyEntity("ARC", handle="12", layer="A-WALL", center=(0.0, 0.0, 0.0), radius=2.0, start_angle=0.0, end_angle=90.0, **extra),
                _DummyEntity("CIRCLE", handle="13", layer="A-WALL", center=(5.0, 5.0, 0.0), radius=1.5, **extra),
                _DummyEntity("ELLIPSE", handle="14", layer="A-WALL", center=(0.0, 0.0, 0.0), major_axis=(2.0, 0.0, 0.0), ratio=0.5, **extra),
                _DummyLwPolyline([(0.0, 0.0, 0.0, 0.0, 0.0), (2.0, 0.0, 0.0, 0.0, 1.0)], handle="15", layer="A-WALL", **extra),
                _DummyPolyline([((0.0, 0.0, 0.0), 0.0), ((1.0, 0.0, 0.0), 0.0)], is_3d=False, handle="16", layer="A-WALL", **extra),
                _DummyPolyline([((0.0, 0.0, 1.0), 0.0), ((0.0, 0.0, 3.0), 0.0)], is_3d=True, handle="17", layer="A-WALL", **extra),
            ]

        res_default = extract_dxf_geometry_from_document(_DummyDoc(_build_entities(None)), rep, ezdxf_module=stub_ezdxf)
        res_zero = extract_dxf_geometry_from_document(_DummyDoc(_build_entities(0)), rep, ezdxf_module=stub_ezdxf)
        res_hidden = extract_dxf_geometry_from_document(_DummyDoc(_build_entities(1)), rep, ezdxf_module=stub_ezdxf)

        self.assertTrue(res_default.ok)
        self.assertTrue(res_zero.ok)
        self.assertTrue(res_hidden.ok)
        self.assertEqual(len(res_default.primitives), 8)
        self.assertEqual(len(res_hidden.primitives), 8)
        self.assertTrue(all(p.provenance.is_visible is True for p in res_default.primitives))
        self.assertTrue(all(p.provenance.is_visible is True for p in res_zero.primitives))
        self.assertTrue(all(p.provenance.is_visible is False for p in res_hidden.primitives))
        # Hidden primitives must keep identical primitive_id and geometry.
        self.assertEqual([p.primitive_id for p in res_zero.primitives], [p.primitive_id for p in res_hidden.primitives])
        self.assertEqual(res_zero.primitives[0].start_xyz, res_hidden.primitives[0].start_xyz)  # type: ignore[union-attr]
        self.assertEqual(res_zero.primitives[0].end_xyz, res_hidden.primitives[0].end_xyz)  # type: ignore[union-attr]

    def test_layer_visibility_states_and_fallback(self) -> None:
        stub_ezdxf = _make_stub_ezdxf_module()
        rep = _make_inspection_report(
            layers=(
                DxfLayerInfo(name="L_ON", is_on=True, is_frozen=False, is_locked=False, color=7),
                DxfLayerInfo(name="L_LOCKED", is_on=True, is_frozen=False, is_locked=True, color=7),
                DxfLayerInfo(name="L_OFF", is_on=False, is_frozen=False, is_locked=False, color=-7),
                DxfLayerInfo(name="L_FROZEN", is_on=True, is_frozen=True, is_locked=False, color=7),
            )
        )
        entities = [
            _DummyEntity("LINE", handle="20", layer="L_ON", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="21", layer="L_LOCKED", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="22", layer="L_OFF", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="23", layer="L_FROZEN", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="24", layer="l_off", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="25", layer="L_UNRESOLVED", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("LINE", handle="26", layer="L_UNRESOLVED", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0), invisible=1),
        ]
        res = extract_dxf_geometry_from_document(_DummyDoc(entities), rep, ezdxf_module=stub_ezdxf)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 7)
        vis_by_handle = {p.provenance.entity_handle: p.provenance.is_visible for p in res.primitives}
        self.assertEqual(
            vis_by_handle,
            {
                "20": True,   # ON, not frozen
                "21": True,   # LOCKED does not hide geometry
                "22": False,  # Layer OFF
                "23": False,  # Layer FROZEN
                "24": False,  # Case-insensitive OFF lookup
                "25": True,   # Unresolved layer falls back safely to visible
                "26": False,  # Unresolved layer + invisible=1 -> hidden
            },
        )

    def test_nested_insert_and_minsert_visibility_inheritance(self) -> None:
        stub_ezdxf = _make_stub_ezdxf_module()
        rep = _make_inspection_report(
            layers=(
                DxfLayerInfo(name="A-VIS", is_on=True, is_frozen=False, is_locked=False, color=7),
                DxfLayerInfo(name="A-OFF", is_on=False, is_frozen=False, is_locked=False, color=-7),
                DxfLayerInfo(name="A-FRZ", is_on=True, is_frozen=True, is_locked=False, color=7),
            )
        )
        blocks: dict[str, list[object]] = {
            "LEAF": [
                _DummyEntity("LINE", handle="L0", layer="0", start=(0.0, 0.0, 0.0), end=(1.0, 0.0, 0.0)),
                _DummyEntity("LINE", handle="LVIS", layer="A-VIS", start=(0.0, 1.0, 0.0), end=(1.0, 1.0, 0.0)),
                _DummyEntity("LINE", handle="LOFF", layer="A-OFF", start=(0.0, 2.0, 0.0), end=(1.0, 2.0, 0.0)),
                _DummyEntity("LINE", handle="LINV", layer="A-VIS", start=(0.0, 3.0, 0.0), end=(1.0, 3.0, 0.0), invisible=1),
            ],
            "NESTED_HIDDEN_INNER": [
                _DummyEntity("INSERT", handle="IHID", name="LEAF", layer="A-VIS", insert=(0.0, 0.0, 0.0), invisible=1),
            ],
            "NESTED_VIS_INNER": [
                _DummyEntity("INSERT", handle="IVIS", name="LEAF", layer="A-VIS", insert=(0.0, 0.0, 0.0)),
            ],
        }
        entities = [
            # 1. Visible outer INSERT -> LEAF: only L0 & LVIS are visible; LOFF & LINV are hidden.
            _DummyEntity("INSERT", handle="I1", name="LEAF", layer="A-VIS", insert=(0.0, 0.0, 0.0)),
            # 2. Parent INSERT on OFF layer -> ALL children hidden (even LVIS on explicit A-VIS).
            _DummyEntity("INSERT", handle="I2", name="LEAF", layer="A-OFF", insert=(10.0, 0.0, 0.0)),
            # 3. Parent INSERT invisible=1 on visible layer -> ALL children hidden.
            _DummyEntity("INSERT", handle="I3", name="LEAF", layer="A-VIS", insert=(20.0, 0.0, 0.0), invisible=1),
            # 4. Visible outer INSERT -> hidden inner INSERT -> LEAF -> ALL children hidden.
            _DummyEntity("INSERT", handle="I4", name="NESTED_HIDDEN_INNER", layer="A-VIS", insert=(30.0, 0.0, 0.0)),
            # 5. Frozen outer INSERT -> visible inner INSERT -> LEAF -> ALL children hidden.
            _DummyEntity("INSERT", handle="I5", name="NESTED_VIS_INNER", layer="A-FRZ", insert=(40.0, 0.0, 0.0)),
            # 6. MINSERT 2x2 on OFF layer -> all expanded primitives hidden.
            _DummyEntity(
                "INSERT",
                handle="M1",
                name="LEAF",
                layer="A-OFF",
                insert=(50.0, 0.0, 0.0),
                row_count=2,
                column_count=2,
                row_spacing=5.0,
                column_spacing=5.0,
            ),
        ]
        res = extract_dxf_geometry_from_document(_DummyDoc(entities, blocks=blocks), rep, ezdxf_module=stub_ezdxf)
        self.assertTrue(res.ok)
        # 5 single INSERTs * 4 LEAF lines + 1 2x2 MINSERT * 4 LEAF lines = 36 primitives
        self.assertEqual(len(res.primitives), 36)

        by_root_handle: dict[str, dict[str, bool]] = {}
        for prim in res.primitives:
            root_h = prim.provenance.insert_handle_path[0]
            ent_h = prim.provenance.entity_handle or ""
            by_root_handle.setdefault(root_h, {})[ent_h] = prim.provenance.is_visible

        self.assertEqual(by_root_handle["I1"], {"L0": True, "LVIS": True, "LOFF": False, "LINV": False})
        self.assertEqual(by_root_handle["I2"], {"L0": False, "LVIS": False, "LOFF": False, "LINV": False})
        self.assertEqual(by_root_handle["I3"], {"L0": False, "LVIS": False, "LOFF": False, "LINV": False})
        self.assertEqual(by_root_handle["I4"], {"L0": False, "LVIS": False, "LOFF": False, "LINV": False})
        self.assertEqual(by_root_handle["I5"], {"L0": False, "LVIS": False, "LOFF": False, "LINV": False})
        self.assertEqual(by_root_handle["M1"], {"L0": False, "LVIS": False, "LOFF": False, "LINV": False})


@unittest.skipUnless(HAS_EZDXF, "Requires live ezdxf==1.4.5 (not installed in container)")
class TestExtractorPrimitivesWithEzdxf(unittest.TestCase):
    """Real ezdxf-generated DXF integration tests for Batch 2 direct primitive extraction."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ezdxf = _require_ezdxf_exact()

    @staticmethod
    def _inspect_doc(doc: object, filename: str = "plan.dxf") -> DxfInspectionReport:
        buf = io.StringIO()
        doc.write(buf)  # type: ignore[attr-defined]
        raw = buf.getvalue().encode("utf-8")
        return inspect_dxf(DxfInput(raw, filename))

    def _assert_vec3_close(self, actual: tuple[float, float, float], expected: tuple[float, float, float]) -> None:
        for idx in range(3):
            self.assertAlmostEqual(actual[idx], expected[idx], delta=TOL)

    def test_line_2d_3d_zero_length_and_point_3d(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        doc.layers.add("A-LEVEL")
        msp = doc.modelspace()

        l2d = msp.add_line((0.0, 0.0, 0.0), (4.0, 3.0, 0.0), dxfattribs={"layer": "A-WALL"})
        l3d = msp.add_line((1.0, 2.0, 2.75), (4.0, 2.0, 5.75), dxfattribs={"layer": "A-WALL"})
        l_zero = msp.add_line((1.0, 1.0, 0.0), (1.0, 1.0, 0.0), dxfattribs={"layer": "A-WALL"})
        pt3d = msp.add_point((7.5, -2.25, 3.125), dxfattribs={"layer": "A-LEVEL"})

        inspection = self._inspect_doc(doc, "lines_points.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 4)

        p0, p1, p2, p3 = res.primitives
        assert isinstance(p0, ExtractedLinePrimitive)
        assert isinstance(p1, ExtractedLinePrimitive)
        assert isinstance(p2, ExtractedLinePrimitive)
        assert isinstance(p3, ExtractedPointPrimitive)

        self._assert_vec3_close(p0.start_xyz, (0.0, 0.0, 0.0))
        self._assert_vec3_close(p0.end_xyz, (4.0, 3.0, 0.0))
        self.assertAlmostEqual(p0.length or 0.0, 5.0, delta=TOL)
        self.assertEqual(p0.provenance.entity_handle, l2d.dxf.handle)
        self.assertEqual(p0.provenance.source_layer, "A-WALL")
        self.assertEqual(p0.provenance.resolved_layer, "A-WALL")
        self.assertEqual(p0.provenance.block_path, ())
        self.assertEqual(p0.provenance.insert_handle_path, ())
        self.assertIsNone(p0.provenance.minsert_grid_index)

        # 3D Z coordinates must never be flattened
        self._assert_vec3_close(p1.start_xyz, (1.0, 2.0, 2.75))
        self._assert_vec3_close(p1.end_xyz, (4.0, 2.0, 5.75))
        self.assertEqual(p1.provenance.entity_handle, l3d.dxf.handle)

        # Zero-length finite line flagged as degenerate geometry
        self.assertEqual(p2.length, 0.0)
        self.assertEqual(p2.provenance.entity_handle, l_zero.dxf.handle)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", p2.provenance.diagnostic_codes)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", [w.code for w in res.warnings])

        # POINT in 3D preserves Z
        self._assert_vec3_close(p3.position_xyz, (7.5, -2.25, 3.125))
        self.assertEqual(p3.provenance.entity_handle, pt3d.dxf.handle)

        # Aggregated DXF_EXTRACTION_NONZERO_Z_DETECTED info emitted with min_z/max_z
        nz_infos = [i for i in res.infos if i.code == "DXF_EXTRACTION_NONZERO_Z_DETECTED"]
        self.assertEqual(len(nz_infos), 1)
        self.assertEqual(nz_infos[0].details["count"], 2)
        self.assertAlmostEqual(nz_infos[0].details["min_z"], 2.75, delta=TOL)
        self.assertAlmostEqual(nz_infos[0].details["max_z"], 5.75, delta=TOL)

    def test_arc_standard_and_extruded_orientations(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-DOOR")
        msp = doc.modelspace()

        # Standard +Z arc with negative/wrap angle normalization (-90 -> 90 == 270 -> 90)
        a_std = msp.add_arc(
            center=(1.0, 2.0, 0.5),
            radius=0.9,
            start_angle=-90.0,
            end_angle=90.0,
            dxfattribs={"layer": "A-DOOR"},
        )
        # Inverted extrusion (0, 0, -1): OCS x-axis is (-1, 0, 0)
        a_neg = msp.add_arc(
            center=(2.0, 0.0, 0.0),
            radius=1.5,
            start_angle=0.0,
            end_angle=90.0,
            dxfattribs={"layer": "A-DOOR", "extrusion": (0.0, 0.0, -1.0)},
        )
        # Tilted extrusion (1, 1, 1)
        ext_tilt = (1.0, 1.0, 1.0)
        a_tilt = msp.add_arc(
            center=(1.0, 0.5, 0.25),
            radius=2.0,
            start_angle=0.0,
            end_angle=120.0,
            dxfattribs={"layer": "A-DOOR", "extrusion": ext_tilt},
        )

        inspection = self._inspect_doc(doc, "arcs.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.primitives), 3)

        p_std, p_neg, p_tilt = res.primitives
        assert isinstance(p_std, ExtractedArcPrimitive)
        assert isinstance(p_neg, ExtractedArcPrimitive)
        assert isinstance(p_tilt, ExtractedArcPrimitive)

        self._assert_vec3_close(p_std.center_xyz, (1.0, 2.0, 0.5))
        self.assertAlmostEqual(p_std.radius, 0.9, delta=TOL)
        self.assertAlmostEqual(p_std.start_angle_deg, 270.0, delta=TOL)
        self.assertAlmostEqual(p_std.end_angle_deg, 90.0, delta=TOL)
        self._assert_vec3_close(p_std.start_xyz, (1.0, 1.1, 0.5))
        self._assert_vec3_close(p_std.end_xyz, (1.0, 2.9, 0.5))
        self.assertTrue(p_std.is_ccw)

        # Verify inverted extrusion arc endpoints match ezdxf's own OCS start_point/end_point
        self._assert_vec3_close(p_neg.start_xyz, tuple(float(c) for c in a_neg.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(p_neg.end_xyz, tuple(float(c) for c in a_neg.end_point))  # type: ignore[arg-type]
        self.assertEqual(p_neg.provenance.extrusion_xyz, (0.0, 0.0, -1.0))
        # Canonical plane normal is +Z, so OCS CCW around -Z traverses CW around canonical +Z normal!
        self.assertEqual(p_neg.normal_xyz, (0.0, 0.0, 1.0))
        self.assertFalse(p_neg.is_ccw)

        # Verify tilted extrusion arc endpoints match ezdxf start_point/end_point & center
        self._assert_vec3_close(p_tilt.start_xyz, tuple(float(c) for c in a_tilt.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(p_tilt.end_xyz, tuple(float(c) for c in a_tilt.end_point))  # type: ignore[arg-type]
        ocs_tilt = self.ezdxf.math.OCS(ext_tilt)
        self._assert_vec3_close(p_tilt.center_xyz, tuple(float(c) for c in ocs_tilt.to_wcs((1.0, 0.5, 0.25))))  # type: ignore[arg-type]
        self.assertEqual(p_tilt.provenance.entity_handle, a_tilt.dxf.handle)
        self.assertEqual(p_std.provenance.entity_handle, a_std.dxf.handle)

    def test_circle_and_ellipse_full_partial_and_extruded(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-COLS")
        msp = doc.modelspace()

        c_std = msp.add_circle((3.0, 4.0, 1.5), radius=0.4, dxfattribs={"layer": "A-COLS"})
        ext_c = (0.0, 1.0, 1.0)
        c_tilt = msp.add_circle((1.0, 2.0, 0.5), radius=0.75, dxfattribs={"layer": "A-COLS", "extrusion": ext_c})

        e_full = msp.add_ellipse(
            center=(0.0, 0.0, 0.0),
            major_axis=(2.5, 0.0, 0.0),
            ratio=0.5,
            dxfattribs={"layer": "A-COLS"},
        )
        e_partial = msp.add_ellipse(
            center=(1.0, 2.0, 0.5),
            major_axis=(0.0, 3.0, 0.0),
            ratio=0.4,
            start_param=1.5 * math.pi,
            end_param=0.5 * math.pi,
            dxfattribs={"layer": "A-COLS"},
        )

        inspection = self._inspect_doc(doc, "circles_ellipses.dxf")
        res = extract_dxf_geometry_from_document(doc, inspection)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 4)

        pc_std, pc_tilt, pe_full, pe_partial = res.primitives
        assert isinstance(pc_std, ExtractedCirclePrimitive)
        assert isinstance(pc_tilt, ExtractedCirclePrimitive)
        assert isinstance(pe_full, ExtractedEllipsePrimitive)
        assert isinstance(pe_partial, ExtractedEllipsePrimitive)

        self._assert_vec3_close(pc_std.center_xyz, (3.0, 4.0, 1.5))
        self.assertAlmostEqual(pc_std.radius, 0.4, delta=TOL)
        self.assertEqual(pc_std.normal_xyz, (0.0, 0.0, 1.0))
        self.assertEqual(pc_std.provenance.entity_handle, c_std.dxf.handle)

        ocs_c = self.ezdxf.math.OCS(ext_c)
        self._assert_vec3_close(pc_tilt.center_xyz, tuple(float(c) for c in ocs_c.to_wcs((1.0, 2.0, 0.5))))  # type: ignore[arg-type]
        self.assertAlmostEqual(pc_tilt.radius, 0.75, delta=TOL)
        self.assertEqual(pc_tilt.provenance.entity_handle, c_tilt.dxf.handle)

        self.assertTrue(pe_full.is_full_ellipse)
        self.assertAlmostEqual(pe_full.ratio, 0.5, delta=TOL)
        self._assert_vec3_close(pe_full.major_axis_xyz, (2.5, 0.0, 0.0))
        self._assert_vec3_close(pe_full.minor_axis_xyz, (0.0, 1.25, 0.0))
        self.assertEqual(pe_full.provenance.entity_handle, e_full.dxf.handle)

        self.assertFalse(pe_partial.is_full_ellipse)
        self._assert_vec3_close(pe_partial.start_xyz or (0, 0, 0), tuple(float(c) for c in e_partial.start_point))  # type: ignore[arg-type]
        self._assert_vec3_close(pe_partial.end_xyz or (0, 0, 0), tuple(float(c) for c in e_partial.end_point))  # type: ignore[arg-type]
        self.assertEqual(pe_partial.provenance.entity_handle, e_partial.dxf.handle)

    def test_unit_policy_metric_imperial_unitless_and_override(self) -> None:
        # 1. Metric mm auto-scales to meters
        doc_mm = self.ezdxf.new("R2018")
        doc_mm.header["$INSUNITS"] = 4
        doc_mm.header["$MEASUREMENT"] = 1
        doc_mm.layers.add("A-WALL")
        doc_mm.modelspace().add_line((0.0, 0.0, 0.0), (3500.0, 0.0, 2800.0), dxfattribs={"layer": "A-WALL"})
        res_mm = extract_dxf_geometry_from_document(doc_mm, self._inspect_doc(doc_mm, "mm.dxf"))
        self.assertEqual(res_mm.status, "ok")
        self.assertTrue(res_mm.units.units_confirmed)
        self.assertTrue(res_mm.units.scale_applied)
        self.assertEqual(res_mm.units.coordinate_unit, "meters")
        line_mm = res_mm.primitives[0]
        assert isinstance(line_mm, ExtractedLinePrimitive)
        self._assert_vec3_close(line_mm.end_xyz, (3.5, 0.0, 2.8))
        self.assertEqual(line_mm.provenance.source_units, "mm")

        # 2. Metric cm auto-scales to meters
        doc_cm = self.ezdxf.new("R2018")
        doc_cm.header["$INSUNITS"] = 5
        doc_cm.header["$MEASUREMENT"] = 1
        doc_cm.layers.add("A-WALL")
        doc_cm.modelspace().add_circle((250.0, 100.0, 0.0), radius=50.0, dxfattribs={"layer": "A-WALL"})
        res_cm = extract_dxf_geometry_from_document(doc_cm, self._inspect_doc(doc_cm, "cm.dxf"))
        circ_cm = res_cm.primitives[0]
        assert isinstance(circ_cm, ExtractedCirclePrimitive)
        self._assert_vec3_close(circ_cm.center_xyz, (2.5, 1.0, 0.0))
        self.assertAlmostEqual(circ_cm.radius, 0.5, delta=TOL)

        # 3. Imperial inches & unitless remain in drawing_units unless confirmed override is supplied
        for insunits_val, fname in ((1, "inches.dxf"), (0, "unitless.dxf")):
            doc_unconf = self.ezdxf.new("R2018")
            doc_unconf.header["$INSUNITS"] = insunits_val
            doc_unconf.layers.add("A-WALL")
            doc_unconf.modelspace().add_line((0.0, 0.0, 0.0), (120.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
            rep_unconf = self._inspect_doc(doc_unconf, fname)

            res_unscaled = extract_dxf_geometry_from_document(doc_unconf, rep_unconf)
            self.assertEqual(res_unscaled.status, "ok_with_warnings")
            self.assertFalse(res_unscaled.units.units_confirmed)
            self.assertFalse(res_unscaled.units.scale_applied)
            self.assertEqual(res_unscaled.units.coordinate_unit, "drawing_units")
            self.assertIn("DXF_EXTRACTION_UNCONFIRMED_UNITS", [w.code for w in res_unscaled.warnings])
            p_raw = res_unscaled.primitives[0]
            assert isinstance(p_raw, ExtractedLinePrimitive)
            self._assert_vec3_close(p_raw.end_xyz, (120.0, 0.0, 0.0))

            res_override = extract_dxf_geometry_from_document(
                doc_unconf,
                rep_unconf,
                config=DxfGeometryExtractionConfig(
                    confirmed_unit_override="inches",
                    unit_override_source="studio_confirmation",
                ),
            )
            self.assertEqual(res_override.status, "ok")
            self.assertTrue(res_override.units.units_confirmed)
            self.assertTrue(res_override.units.scale_applied)
            self.assertEqual(res_override.units.coordinate_unit, "meters")
            self.assertEqual(res_override.units.unit_override_source, "studio_confirmation")
            self.assertIn("DXF_EXTRACTION_UNIT_OVERRIDE_APPLIED", [i.code for i in res_override.infos])
            p_meters = res_override.primitives[0]
            assert isinstance(p_meters, ExtractedLinePrimitive)
            self._assert_vec3_close(p_meters.end_xyz, (120.0 * 0.0254, 0.0, 0.0))

    def test_non_uniform_scaling_promotes_arc_and_circle_to_ellipse(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-ARCH")
        msp = doc.modelspace()
        msp.add_arc((0.0, 0.0, 0.0), radius=2.0, start_angle=0.0, end_angle=90.0, dxfattribs={"layer": "A-ARCH"})
        msp.add_circle((1.0, 1.0, 0.0), radius=1.0, dxfattribs={"layer": "A-ARCH"})

        inspection = self._inspect_doc(doc, "nonuniform.dxf")
        m_nonuniform = build_insert_matrix44(xscale=3.0, yscale=1.0, zscale=1.0, rotation_deg=90.0)
        res = extract_dxf_geometry_from_document(doc, inspection, transform_matrix=m_nonuniform)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 2)
        self.assertEqual(res.statistics.counts_by_primitive_kind, {"ellipse": 2})
        self.assertEqual(res.statistics.counts_by_source_entity_type, {"ARC": 1, "CIRCLE": 1})

        warn_codes = [w.code for w in res.warnings]
        self.assertEqual(warn_codes.count("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED"), 2)

        arc_ell, circ_ell = res.primitives
        assert isinstance(arc_ell, ExtractedEllipsePrimitive)
        assert isinstance(circ_ell, ExtractedEllipsePrimitive)
        self.assertFalse(arc_ell.is_full_ellipse)
        self._assert_vec3_close(arc_ell.start_xyz or (0, 0, 0), (0.0, 6.0, 0.0))
        self._assert_vec3_close(arc_ell.end_xyz or (0, 0, 0), (-2.0, 0.0, 0.0))
        self.assertIn("DXF_EXTRACTION_NON_UNIFORM_SCALE_CONVERTED", arc_ell.provenance.diagnostic_codes)

        self.assertTrue(circ_ell.is_full_ellipse)
        self._assert_vec3_close(circ_ell.center_xyz, (-1.0, 3.0, 0.0))
        self.assertAlmostEqual(circ_ell.ratio, 1.0 / 3.0, delta=TOL)

    def test_invalid_non_finite_and_degenerate_entities_handled_safely(self) -> None:
        rep = _make_inspection_report()
        bad_entities = [
            _DummyEntity("LINE", handle="10", layer="A-WALL", start=(float("nan"), 0.0, 0.0), end=(1.0, 0.0, 0.0)),
            _DummyEntity("POINT", handle="11", layer="A-WALL", location=(1.0, float("inf"), 0.0)),
            _DummyEntity("ARC", handle="12", layer="A-WALL", center=(0.0, 0.0, 0.0), radius=0.0, start_angle=0.0, end_angle=90.0),
            _DummyEntity("CIRCLE", handle="13", layer="A-WALL", center=(0.0, 0.0, 0.0), radius=-2.0),
            _DummyEntity("ELLIPSE", handle="14", layer="A-WALL", center=(0.0, 0.0, 0.0), major_axis=(0.0, 0.0, 0.0), ratio=0.5),
            _DummyEntity("ELLIPSE", handle="15", layer="A-WALL", center=(0.0, 0.0, 0.0), major_axis=(1.0, 0.0, 0.0), ratio=1.5),
            _DummyEntity("LINE", handle="16", layer="A-WALL", start=(0.0, 0.0, 0.0), end=(2.0, 0.0, 0.0)),
        ]
        res = extract_dxf_geometry_from_document(_DummyDoc(bad_entities), rep)
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok_with_warnings")
        self.assertEqual(len(res.primitives), 1)
        self.assertEqual(res.primitives[0].provenance.entity_handle, "16")
        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_MALFORMED_ENTITY", warn_codes)
        self.assertIn("DXF_EXTRACTION_DEGENERATE_GEOMETRY", warn_codes)

    def test_determinism_ordering_empty_modelspace_and_immutability(self) -> None:
        # Empty modelspace
        empty_doc = self.ezdxf.new("R2018")
        empty_doc.header["$INSUNITS"] = 6
        empty_doc.header["$MEASUREMENT"] = 1
        res_empty = extract_dxf_geometry_from_document(empty_doc, self._inspect_doc(empty_doc, "empty.dxf"))
        self.assertTrue(res_empty.ok)
        self.assertEqual(res_empty.status, "ok_with_warnings")
        self.assertEqual(res_empty.primitives, ())
        self.assertIn("DXF_EXTRACTION_NO_PRIMITIVES_EXTRACTED", [w.code for w in res_empty.warnings])

        # Ordering, repeat determinism, and input immutability
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 4
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        msp = doc.modelspace()
        e_pt = msp.add_point((100.0, 200.0, 300.0), dxfattribs={"layer": "A-WALL"})
        e_line = msp.add_line((0.0, 0.0, 0.0), (1000.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
        e_arc = msp.add_arc((500.0, 500.0, 0.0), radius=250.0, start_angle=0.0, end_angle=180.0, dxfattribs={"layer": "A-WALL"})

        before_pt = tuple(e_pt.dxf.location)
        before_line_end = tuple(e_line.dxf.end)
        before_arc_r = float(e_arc.dxf.radius)

        rep = self._inspect_doc(doc, "det.dxf")
        res1 = extract_dxf_geometry_from_document(doc, rep)
        res2 = extract_dxf_geometry_from_document(doc, rep)
        self.assertEqual(res1.canonical_json(), res2.canonical_json())
        self.assertEqual([p.kind for p in res1.primitives], ["point", "line", "arc"])

        # Original entities must not be scaled or mutated
        self.assertEqual(tuple(e_pt.dxf.location), before_pt)
        self.assertEqual(tuple(e_line.dxf.end), before_line_end)
        self.assertEqual(float(e_arc.dxf.radius), before_arc_r)

    def test_unsupported_deferred_aggregation_and_resource_limits(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("A-WALL")
        blk = doc.blocks.new("DOOR_BLK")
        blk.add_line((0, 0), (0.9, 0))
        msp = doc.modelspace()

        msp.add_line((0.0, 0.0, 0.0), (5.0, 0.0, 0.0), dxfattribs={"layer": "A-WALL"})
        msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], dxfattribs={"layer": "A-WALL"})
        msp.add_blockref("DOOR_BLK", (1.0, 0.0), dxfattribs={"layer": "A-WALL"})
        msp.add_spline([(0, 0, 0), (1, 1, 0), (2, 0, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_solid([(0, 2, 0), (1, 2, 0), (0, 3, 0), (1, 3, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_text("LIVING", dxfattribs={"layer": "A-WALL"})
        for i in range(6):
            msp.add_3dface([(i, 0, 0), (i + 1, 0, 0), (i + 1, 1, 0), (i, 1, 0)], dxfattribs={"layer": "A-WALL"})
        msp.add_image(
            image_def=doc.add_image_def(filename="ref.png", size_in_pixel=(100, 100)),
            insert=(0, 0),
            size_in_units=(1, 1),
            dxfattribs={"layer": "A-WALL"},
        )

        rep = self._inspect_doc(doc, "mixed_entities.dxf")
        cfg = DxfGeometryExtractionConfig(
            max_sample_handles_per_diagnostic=3,
            max_unsupported_entity_records=5,
        )
        res = extract_dxf_geometry_from_document(doc, rep, config=cfg)
        self.assertEqual(res.status, "ok_with_warnings")
        # Direct LINE + LWPOLYLINE (Batch 3) + expanded DOOR_BLK LINE (Batch 4) all extract.
        self.assertEqual(len(res.primitives), 3)
        self.assertEqual([p.kind for p in res.primitives], ["line", "polyline", "line"])
        self.assertEqual(res.primitives[2].provenance.root_block_name, "DOOR_BLK")
        self.assertEqual(res.statistics.skipped_annotation_counts, {"TEXT": 1})
        self.assertEqual(res.statistics.suspicious_entity_counts, {"IMAGE": 1})
        self.assertEqual(
            res.statistics.unextracted_geometry_counts,
            {"3DFACE": 6, "SOLID": 1, "SPLINE": 1},
        )
        self.assertLessEqual(len(res.unsupported_entities), 5)

        face_warn = [
            w for w in res.warnings
            if w.code == "DXF_EXTRACTION_UNSUPPORTED_ENTITIES" and w.details.get("entity_type") == "3DFACE"
        ]
        self.assertEqual(len(face_warn), 1)
        self.assertEqual(face_warn[0].details["count"], 6)
        self.assertEqual(len(face_warn[0].details["sample_handles"]), 3)
        self.assertTrue(face_warn[0].details["truncated"])

        warn_codes = {w.code for w in res.warnings}
        self.assertIn("DXF_EXTRACTION_DEFERRED_ENTITIES", warn_codes)
        self.assertIn("DXF_EXTRACTION_SUSPICIOUS_ENTITIES_SKIPPED", warn_codes)
        self.assertIn("DXF_EXTRACTION_ANNOTATION_ENTITIES_SKIPPED", [i.code for i in res.infos])

        # Entity cap failure fails closed with primitives=()
        res_cap = extract_dxf_geometry_from_document(
            doc,
            rep,
            config=DxfGeometryExtractionConfig(max_expanded_entities=3),
        )
        self.assertFalse(res_cap.ok)
        self.assertEqual(res_cap.primary_error_code, "DXF_EXTRACTION_RESOURCE_LIMIT_EXCEEDED")
        self.assertEqual(res_cap.primitives, ())

        # Timeout cap fails closed deterministically with primitives=()
        with patch("designoo_dxf.extractor.time.monotonic", side_effect=[100.0, 200.0]):
            res_timeout = extract_dxf_geometry_from_document(
                doc,
                rep,
                config=DxfGeometryExtractionConfig(max_processing_seconds=5.0),
            )
        self.assertFalse(res_timeout.ok)
        self.assertEqual(res_timeout.primary_error_code, "DXF_EXTRACTION_TIMEOUT")
        self.assertEqual(res_timeout.primitives, ())

    def test_visibility_provenance_entity_layers_and_nested_insert_end_to_end(self) -> None:
        doc = self.ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1

        doc.layers.add("A-ON")
        l_off = doc.layers.add("A-OFF")
        l_off.off()
        l_frz = doc.layers.add("A-FRZ")
        l_frz.freeze()
        l_lock = doc.layers.add("A-LOCK")
        l_lock.lock()

        blk_inner = doc.blocks.new("VIS_LEAF")
        l_blk_zero = blk_inner.add_line((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), dxfattribs={"layer": "0"})
        l_blk_on = blk_inner.add_line((0.0, 1.0, 0.0), (1.0, 1.0, 0.0), dxfattribs={"layer": "A-ON"})
        l_blk_inv = blk_inner.add_line((0.0, 2.0, 0.0), (1.0, 2.0, 0.0), dxfattribs={"layer": "A-ON", "invisible": 1})

        msp = doc.modelspace()
        d_on = msp.add_line((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), dxfattribs={"layer": "A-ON"})
        d_lock = msp.add_circle((0.0, 0.0, 0.0), radius=1.0, dxfattribs={"layer": "A-LOCK"})
        d_off = msp.add_arc((0.0, 0.0, 0.0), radius=1.0, start_angle=0.0, end_angle=90.0, dxfattribs={"layer": "A-OFF"})
        d_frz = msp.add_lwpolyline([(0.0, 0.0), (1.0, 0.0)], dxfattribs={"layer": "A-FRZ"})
        d_inv = msp.add_point((2.0, 2.0, 0.0), dxfattribs={"layer": "A-ON", "invisible": 1})

        ins_vis = msp.add_blockref("VIS_LEAF", (0.0, 0.0), dxfattribs={"layer": "A-ON"})
        ins_off = msp.add_blockref("VIS_LEAF", (5.0, 0.0), dxfattribs={"layer": "A-OFF"})
        ins_inv = msp.add_blockref("VIS_LEAF", (10.0, 0.0), dxfattribs={"layer": "A-ON", "invisible": 1})

        buf = io.StringIO()
        doc.write(buf)
        raw_bytes = buf.getvalue().encode("utf-8")
        res = extract_dxf_geometry(raw_bytes)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.primitives), 5 + 3 * 3)

        by_key = {
            (p.provenance.insert_handle_path, p.provenance.entity_handle): p.provenance.is_visible
            for p in res.primitives
        }
        self.assertTrue(by_key[((), d_on.dxf.handle)])
        self.assertTrue(by_key[((), d_lock.dxf.handle)])
        self.assertFalse(by_key[((), d_off.dxf.handle)])
        self.assertFalse(by_key[((), d_frz.dxf.handle)])
        self.assertFalse(by_key[((), d_inv.dxf.handle)])

        self.assertTrue(by_key[((ins_vis.dxf.handle,), l_blk_zero.dxf.handle)])
        self.assertTrue(by_key[((ins_vis.dxf.handle,), l_blk_on.dxf.handle)])
        self.assertFalse(by_key[((ins_vis.dxf.handle,), l_blk_inv.dxf.handle)])

        for ins in (ins_off, ins_inv):
            for child in (l_blk_zero, l_blk_on, l_blk_inv):
                self.assertFalse(by_key[((ins.dxf.handle,), child.dxf.handle)])


if __name__ == "__main__":
    unittest.main()

