from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from designoo_dxf import (  # noqa: E402
    DXF_INGESTION_ERROR_CODES,
    DXF_INGESTION_WARNING_CODES,
    DxfIngestionError,
    DxfInput,
    DxfInspectionConfig,
    inspect_dxf,
    inspect_dxf_or_raise,
)
from designoo_dxf.input_guard import preflight_dxf_bytes  # noqa: E402

HAS_EZDXF = importlib.util.find_spec("ezdxf") is not None


def _minimal_ascii_dxf_bytes(
    *,
    acadver: str = "AC1032",
    insunits: int | None = 6,
    measurement: int | None = 1,
    include_eof: bool = True,
    extra_entities_block: str = "",
) -> bytes:
    header_pairs = [
        "  0",
        "SECTION",
        "  2",
        "HEADER",
        "  9",
        "$ACADVER",
        "  1",
        acadver,
    ]
    if insunits is not None:
        header_pairs.extend(["  9", "$INSUNITS", " 70", f"{insunits}"])
    if measurement is not None:
        header_pairs.extend(["  9", "$MEASUREMENT", " 70", f"{measurement}"])
    header_pairs.extend(["  0", "ENDSEC"])

    entities_pairs = ["  0", "SECTION", "  2", "ENTITIES"]
    if extra_entities_block:
        entities_pairs.append(extra_entities_block.strip("\n"))
    entities_pairs.extend(["  0", "ENDSEC"])
    if include_eof:
        entities_pairs.extend(["  0", "EOF"])

    return ("\n".join(header_pairs + entities_pairs) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Lightweight in-memory stub strictly for testing designoo_dxf adapter error
# handling, limits, and deterministic sorting when ezdxf wheel is absent.
# Real ezdxf parsing is verified separately in TestDxfInspectionWithEzdxf.
# ---------------------------------------------------------------------------
class _StubDxfObj:
    def __init__(self, **kwargs: object) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _StubLayer:
    def __init__(self, name: str, *, on: bool = True, frozen: bool = False, locked: bool = False, color: int = 7) -> None:
        self.dxf = _StubDxfObj(name=name, color=color)
        self._on = on
        self._frozen = frozen
        self._locked = locked

    def is_on(self) -> bool:
        return self._on

    def is_frozen(self) -> bool:
        return self._frozen

    def is_locked(self) -> bool:
        return self._locked


class _StubEntity:
    def __init__(self, etype: str) -> None:
        self._etype = etype

    def dxftype(self) -> str:
        return self._etype


class _StubBlock:
    def __init__(
        self,
        name: str,
        entities: list[_StubEntity],
        *,
        is_anonymous: bool = False,
        is_layout: bool = False,
        is_xref: bool = False,
    ) -> None:
        self.name = name
        self._entities = entities
        self.is_anonymous = is_anonymous
        self.is_any_layout = is_layout
        self.is_xref = is_xref

    def __iter__(self):
        return iter(self._entities)

    def __len__(self) -> int:
        return len(self._entities)


class _StubLayout:
    def __init__(self, name: str, entities: list[_StubEntity], *, is_modelspace: bool = False) -> None:
        self.name = name
        self._entities = entities
        self.is_modelspace = is_modelspace

    def __iter__(self):
        return iter(self._entities)

    def __len__(self) -> int:
        return len(self._entities)


@dataclass
class _StubDoc:
    dxfversion: str
    header: dict[str, object]
    layers: list[_StubLayer]
    blocks: list[_StubBlock]
    _msp: list[_StubEntity]
    layouts: list[_StubLayout]

    def modelspace(self) -> list[_StubEntity]:
        return self._msp


class _StubEzdxfModule:
    def __init__(self, doc_or_exc: object) -> None:
        self._doc_or_exc = doc_or_exc

    def read(self, _stream: io.StringIO) -> object:
        if isinstance(self._doc_or_exc, Exception):
            raise self._doc_or_exc
        return self._doc_or_exc


class TestDxfInputBoundaryStdlib(unittest.TestCase):
    """Stdlib-only tests for untrusted input validation, preflight, security, and error taxonomy."""

    def test_empty_inputs_rejected(self) -> None:
        for src in (b"", bytearray(), io.BytesIO(b""), DxfInput(b"", "empty.dxf")):
            report = inspect_dxf(src)
            self.assertFalse(report.ok)
            self.assertEqual(report.status, "rejected")
            self.assertEqual(report.primary_error_code, "DXF_EMPTY_FILE")
            self.assertIn("DXF_EMPTY_FILE", DXF_INGESTION_ERROR_CODES)

    def test_oversized_bytes_and_stream_rejected(self) -> None:
        cfg = DxfInspectionConfig(max_file_size_bytes=128)
        payload = _minimal_ascii_dxf_bytes()
        self.assertGreater(len(payload), 128)

        rep_bytes = inspect_dxf(payload, config=cfg)
        self.assertEqual(rep_bytes.primary_error_code, "DXF_FILE_TOO_LARGE")

        rep_stream = inspect_dxf(DxfInput(io.BytesIO(payload), "big.dxf"), config=cfg)
        self.assertEqual(rep_stream.primary_error_code, "DXF_FILE_TOO_LARGE")

    def test_unsafe_filenames_and_path_inputs_rejected_without_leakage(self) -> None:
        sample = _minimal_ascii_dxf_bytes()
        unsafe_names = [
            "../secret.dxf",
            "sub/plan.dxf",
            "sub\\plan.dxf",
            "C:plan.dxf",
            ".hidden.dxf",
            "bad\x00name.dxf",
            " leading_space.dxf",
            "",
        ]
        for bad_name in unsafe_names:
            report = inspect_dxf(DxfInput(sample, bad_name))
            self.assertEqual(report.primary_error_code, "DXF_UNSAFE_FILENAME")
            self.assertIsNone(report.original_filename)
            self.assertNotIn("/secret", report.canonical_json())

        # Raw string/Path inputs are rejected directly (never opened as host files)
        for bad_src in ("/etc/passwd", Path("/etc/passwd"), 12345):
            report = inspect_dxf(bad_src)
            self.assertEqual(report.primary_error_code, "DXF_INVALID_INPUT_TYPE")

    def test_non_dxf_binary_dwg_markup_and_binary_dxf_distinguished(self) -> None:
        non_dxf_samples = [
            b"PK\x03\x04dummy-zip-payload",
            b"%PDF-1.7\n...",
            b"\x89PNG\r\n\x1a\n...",
            b"AC1032\x00\x00\x00\x00dwg-header",
            b"<html><body>not dxf</body></html>",
            b'{"json": true}',
            bytes([0x81, 0x8D, 0x90, 0xFF, 0xFE]) * 4,
            b"0\nSECTION\n\x00\n0\nEOF\n",
        ]
        for raw in non_dxf_samples:
            report = inspect_dxf(raw)
            self.assertEqual(report.primary_error_code, "DXF_INVALID_FORMAT", f"Failed on {raw[:16]!r}")
            self.assertIsNotNone(report.file_sha256)

        bin_dxf = b"AutoCAD Binary DXF\r\n\x1a\x00binary-body"
        bin_rep = inspect_dxf(bin_dxf)
        self.assertEqual(bin_rep.primary_error_code, "DXF_UNSUPPORTED_BINARY_FORMAT")
        self.assertEqual(bin_rep.dxf_format, "binary")

    def test_truncated_and_bad_version_dxf_rejected(self) -> None:
        truncated = _minimal_ascii_dxf_bytes(include_eof=False)
        rep_trunc = inspect_dxf(truncated)
        self.assertEqual(rep_trunc.primary_error_code, "DXF_TRUNCATED_FILE")

        unsupported_ver = _minimal_ascii_dxf_bytes(acadver="AC1006")
        rep_ver = inspect_dxf(unsupported_ver)
        self.assertEqual(rep_ver.primary_error_code, "DXF_UNSUPPORTED_VERSION")

        malformed_ver = _minimal_ascii_dxf_bytes(acadver="NOT_A_VER")
        rep_bad_ver = inspect_dxf(malformed_ver)
        self.assertEqual(rep_bad_ver.primary_error_code, "DXF_UNSUPPORTED_VERSION")

    def test_missing_ezdxf_fails_cleanly_without_crash(self) -> None:
        if HAS_EZDXF:
            self.skipTest("ezdxf is installed; missing-dependency check runs when absent")
        raw = _minimal_ascii_dxf_bytes(acadver="AC1032", insunits=6)
        buf = bytearray(raw)
        report = inspect_dxf(DxfInput(buf, "studio.dxf"))
        self.assertEqual(bytes(buf), raw)  # zero input mutation
        self.assertFalse(report.ok)
        self.assertEqual(report.primary_error_code, "DXF_PARSER_UNAVAILABLE")
        self.assertEqual(report.version.acadver, "AC1032")
        self.assertEqual(report.units.detected_unit_label, "m")
        with self.assertRaises(DxfIngestionError) as ctx:
            inspect_dxf_or_raise(raw)
        self.assertEqual(ctx.exception.report.primary_error_code, "DXF_PARSER_UNAVAILABLE")

    def test_adapter_limits_sorting_warnings_and_exception_sanitization(self) -> None:
        raw = _minimal_ascii_dxf_bytes(acadver="AC1014", insunits=4, measurement=0)

        class DXFStructureError(Exception):
            pass

        rep_struct = inspect_dxf(
            raw,
            ezdxf_module=_StubEzdxfModule(DXFStructureError("/tmp/internal_secret_path/corrupt")),
        )
        self.assertEqual(rep_struct.primary_error_code, "DXF_INVALID_FORMAT")
        self.assertNotIn("/tmp/internal_secret_path", rep_struct.canonical_json())

        rep_unexpected = inspect_dxf(
            raw,
            ezdxf_module=_StubEzdxfModule(RuntimeError("C:\\secret\\traceback_leak")),
        )
        self.assertEqual(rep_unexpected.primary_error_code, "DXF_INSPECTION_ERROR")
        self.assertNotIn("traceback_leak", rep_unexpected.canonical_json())

        # Deterministic sorting, resource caps, XREF & measurement conflict warnings
        stub_doc = _StubDoc(
            dxfversion="AC1014",
            header={"$ACADVER": "AC1014", "$INSUNITS": 4, "$MEASUREMENT": 0},
            layers=[
                _StubLayer("Z_MISC", on=False, frozen=True, locked=True, color=5),
                _StubLayer("0", on=True, color=7),
            ],
            blocks=[
                _StubBlock("XREF_SITE", [], is_xref=True),
                _StubBlock("DOOR_B", [_StubEntity("LINE"), _StubEntity("ARC")]),
                _StubBlock("*Model_Space", [_StubEntity("LINE")], is_layout=True, is_anonymous=True),
            ],
            _msp=[
                _StubEntity("OLE2FRAME"),
                _StubEntity("3DFACE"),
                _StubEntity("LINE"),
            ],
            layouts=[
                _StubLayout("Model", [_StubEntity("LINE")], is_modelspace=True),
                _StubLayout("Layout1", [_StubEntity("TEXT")], is_modelspace=False),
            ],
        )
        rep = inspect_dxf(DxfInput(raw, "legacy_conflict.dxf"), ezdxf_module=_StubEzdxfModule(stub_doc))
        self.assertTrue(rep.ok)
        self.assertEqual(rep.status, "ok_with_warnings")
        self.assertEqual([l.name for l in rep.layers], ["0", "Z_MISC"])
        self.assertEqual([b.name for b in rep.blocks], ["*Model_Space", "DOOR_B", "XREF_SITE"])
        self.assertEqual(rep.modelspace_entity_count, 3)
        self.assertEqual(rep.total_inspected_entities, 6)  # 3 msp + 2 block + 1 paperspace (layout block not double-counted)
        self.assertEqual(rep.paperspace.layout_count, 1)
        self.assertEqual(rep.paperspace.total_entity_count, 1)

        warn_codes = [w.code for w in rep.warnings]
        for expected_code in (
            "DXF_LEGACY_VERSION",
            "DXF_MEASUREMENT_UNITS_CONFLICT",
            "DXF_NO_ARCHITECTURAL_LAYER_HINTS",
            "DXF_UNSUPPORTED_ENTITIES",
            "DXF_SUSPICIOUS_ENTITIES",
            "DXF_EXTERNAL_XREF_DETECTED",
        ):
            self.assertIn(expected_code, warn_codes)
            self.assertIn(expected_code, DXF_INGESTION_WARNING_CODES)

        # Deterministic repeat inspection
        rep_repeat = inspect_dxf(DxfInput(raw, "legacy_conflict.dxf"), ezdxf_module=_StubEzdxfModule(stub_doc))
        self.assertEqual(rep.canonical_json(), rep_repeat.canonical_json())

        # Resource cap enforcement
        cap_ent = inspect_dxf(
            raw,
            config=DxfInspectionConfig(max_entities=2),
            ezdxf_module=_StubEzdxfModule(stub_doc),
        )
        self.assertEqual(cap_ent.primary_error_code, "DXF_RESOURCE_LIMIT_EXCEEDED")

        cap_layers = inspect_dxf(
            raw,
            config=DxfInspectionConfig(max_layers=1),
            ezdxf_module=_StubEzdxfModule(stub_doc),
        )
        self.assertEqual(cap_layers.primary_error_code, "DXF_RESOURCE_LIMIT_EXCEEDED")

        cap_blocks = inspect_dxf(
            raw,
            config=DxfInspectionConfig(max_blocks=2),
            ezdxf_module=_StubEzdxfModule(stub_doc),
        )
        self.assertEqual(cap_blocks.primary_error_code, "DXF_RESOURCE_LIMIT_EXCEEDED")

    def test_leading_blank_lines_and_legacy_codepage_preflight(self) -> None:
        cfg = DxfInspectionConfig()

        # 1. Leading blank lines must not desynchronize DXF group-code pair alignment
        raw_with_leading_blanks = b"\r\n\n  \n" + _minimal_ascii_dxf_bytes(
            acadver="AC1009", insunits=None, measurement=1
        )
        pre_blanks = preflight_dxf_bytes(raw_with_leading_blanks, cfg)
        self.assertEqual(pre_blanks.header_acadver, "AC1009")
        self.assertEqual(pre_blanks.header_measurement, 1)
        self.assertTrue(pre_blanks.decoded_text is not None and pre_blanks.decoded_text.lstrip(" ").startswith("0\nSECTION"))

        # 2. Legacy $DWGCODEPAGE=ANSI_1256 containing byte 0x81 (invalid in CP1252, valid CP1256 Persian/Urdu Peh) + Arabic
        dxf_1256 = (
            "  0\nSECTION\n  2\nHEADER\n"
            "  9\n$ACADVER\n  1\nAC1015\n"
            "  9\n$DWGCODEPAGE\n  3\nANSI_1256\n"
            "  9\n$INSUNITS\n 70\n4\n"
            "  0\nENDSEC\n"
            "  0\nSECTION\n  2\nTABLES\n"
            "  0\nLAYER\n  2\nWALL_\u067e_\u062c\u062f\u0627\u0631\n"
            "  0\nENDSEC\n  0\nEOF\n"
        ).encode("cp1256")
        pre_1256 = preflight_dxf_bytes(dxf_1256, cfg)
        self.assertEqual(pre_1256.header_acadver, "AC1015")
        self.assertEqual(pre_1256.header_insunits, 4)
        self.assertEqual(pre_1256.header_dwgcodepage, "ANSI_1256")
        self.assertIn("WALL_\u067e_\u062c\u062f\u0627\u0631", pre_1256.decoded_text or "")

        # 3. Legacy $DWGCODEPAGE=ANSI_1251 containing Cyrillic layer name bytes (and avoiding UTF-8 mis-guess on 0xD0 0x90)
        cyrillic_layer = "\u0421\u0422\u0415\u041d\u0410"  # СТЕНА
        ambig_cp1251 = "\u0420\u0452"  # 0xD0 0x90 in cp1251 (valid UTF-8 sequence if mis-guessed!)
        dxf_1251 = (
            "  0\r\nSECTION\r\n  2\r\nHEADER\r\n"
            "  9\r\n$ACADVER\r\n  1\r\nAC1015\r\n"
            "  9\r\n$DWGCODEPAGE\r\n  3\r\nANSI_1251\r\n"
            "  0\r\nENDSEC\r\n  0\r\nSECTION\r\n  2\r\nTABLES\r\n"
            f"  0\r\nLAYER\r\n  2\r\n{cyrillic_layer}_{ambig_cp1251}\r\n"
            "  0\r\nENDSEC\r\n  0\r\nEOF\r\n"
        ).encode("cp1251")
        pre_1251 = preflight_dxf_bytes(dxf_1251, cfg)
        self.assertEqual(pre_1251.header_dwgcodepage, "ANSI_1251")
        self.assertIn(f"{cyrillic_layer}_{ambig_cp1251}", pre_1251.decoded_text or "")

        # 4. Legacy $DWGCODEPAGE=ANSI_932 (CP932 Shift-JIS Japanese)
        jp_layer = "A-WALL-\u58c1"  # 壁
        dxf_932 = (
            "  0\nSECTION\n  2\nHEADER\n"
            "  9\n$ACADVER\n  1\nAC1015\n"
            "  9\n$DWGCODEPAGE\n  3\nANSI_932\n"
            "  0\nENDSEC\n  0\nSECTION\n  2\nTABLES\n"
            f"  0\nLAYER\n  2\n{jp_layer}\n"
            "  0\nENDSEC\n  0\nEOF\n"
        ).encode("cp932")
        pre_932 = preflight_dxf_bytes(dxf_932, cfg)
        self.assertEqual(pre_932.header_dwgcodepage, "ANSI_932")
        self.assertIn(jp_layer, pre_932.decoded_text or "")

        # 5. Deterministic rejection of invalid encodings (R2018 invalid UTF-8, invalid CP1251 0x98, unsupported non-ASCII codepage)
        bad_r2018 = (
            b"  0\nSECTION\n  2\nHEADER\n"
            b"  9\n$ACADVER\n  1\nAC1032\n"
            b"  9\n$DWGCODEPAGE\n  3\nANSI_1252\n"
            b"  0\nENDSEC\n  0\nSECTION\n  2\nTABLES\n"
            b"  0\nLAYER\n  2\nA-WALL-\xd1\xd2\xc5\xcd\xc0\n"
            b"  0\nENDSEC\n  0\nEOF\n"
        )
        rep_bad_r2018 = inspect_dxf(bad_r2018)
        self.assertEqual(rep_bad_r2018.primary_error_code, "DXF_INVALID_FORMAT")

        bad_cp1251 = (
            b"  0\nSECTION\n  2\nHEADER\n"
            b"  9\n$ACADVER\n  1\nAC1015\n"
            b"  9\n$DWGCODEPAGE\n  3\nANSI_1251\n"
            b"  0\nENDSEC\n  0\nSECTION\n  2\nTABLES\n"
            b"  0\nLAYER\n  2\nBAD_\x98\n"
            b"  0\nENDSEC\n  0\nEOF\n"
        )
        rep_bad_1251 = inspect_dxf(bad_cp1251)
        self.assertEqual(rep_bad_1251.primary_error_code, "DXF_INVALID_FORMAT")

        bad_unsupported_cp = (
            b"  0\nSECTION\n  2\nHEADER\n"
            b"  9\n$ACADVER\n  1\nAC1015\n"
            b"  9\n$DWGCODEPAGE\n  3\nMACINTOSH\n"
            b"  0\nENDSEC\n  0\nSECTION\n  2\nTABLES\n"
            b"  0\nLAYER\n  2\nBAD_\x80\n"
            b"  0\nENDSEC\n  0\nEOF\n"
        )
        rep_bad_cp = inspect_dxf(bad_unsupported_cp)
        self.assertEqual(rep_bad_cp.primary_error_code, "DXF_INVALID_FORMAT")

    def test_callable_and_property_layout_flags_handled_safely(self) -> None:
        raw = _minimal_ascii_dxf_bytes(acadver="AC1032", insunits=6, measurement=1)

        class _CallableLayout:
            def __init__(self, name: str, entities: list[_StubEntity], is_msp: bool) -> None:
                self.name = name
                self._entities = entities
                self._is_msp = is_msp

            def is_modelspace(self) -> bool:
                return self._is_msp

            def __iter__(self):
                return iter(self._entities)

        doc = _StubDoc(
            dxfversion="AC1032",
            header={"$ACADVER": "AC1032", "$INSUNITS": 6, "$MEASUREMENT": 1},
            layers=[_StubLayer("WALLS", on=True)],
            blocks=[_StubBlock("*Paper_Space", [_StubEntity("TEXT")], is_layout=True, is_anonymous=True)],
            _msp=[_StubEntity("LINE")],
            layouts=[
                _CallableLayout("Model", [_StubEntity("LINE")], is_msp=True),
                _CallableLayout("Sheet1", [_StubEntity("TEXT"), _StubEntity("MTEXT")], is_msp=False),
            ],
        )
        rep = inspect_dxf(raw, ezdxf_module=_StubEzdxfModule(doc))
        self.assertTrue(rep.ok)
        self.assertEqual(rep.modelspace_entity_count, 1)
        self.assertEqual(rep.paperspace.layout_count, 1)
        self.assertEqual(rep.paperspace.layout_names, ("Sheet1",))
        self.assertEqual(rep.paperspace.total_entity_count, 2)
        self.assertEqual(rep.total_inspected_entities, 3)


@unittest.skipUnless(HAS_EZDXF, "Requires runtime dependency 'ezdxf' (not installed in container)")
class TestDxfInspectionWithEzdxf(unittest.TestCase):
    """Real ezdxf-generated minimal fixture tests for P2.1 DXF ingestion and inspection."""

    @staticmethod
    def _doc_to_bytes(doc: object) -> bytes:
        buf = io.StringIO()
        doc.write(buf)  # type: ignore[attr-defined]
        return buf.getvalue().encode("utf-8")

    def test_valid_minimal_metric_and_imperial_dxfs(self) -> None:
        import ezdxf  # type: ignore[import-not-found]

        for version, insunits, meas, exp_label, exp_status, exp_scale, exp_confirm in (
            ("R2018", 6, 1, "m", "known_metric", 1.0, False),
            ("R2010", 4, 1, "mm", "known_metric", 0.001, False),
            ("R2018", 5, 1, "cm", "known_metric", 0.01, False),
            ("R2018", 1, 0, "inches", "known_imperial", 0.0254, True),
            ("R2018", 2, 0, "feet", "known_imperial", 0.3048, True),
        ):
            doc = ezdxf.new(version)
            doc.header["$INSUNITS"] = insunits
            doc.header["$MEASUREMENT"] = meas
            doc.layers.add("A-WALL", color=3)
            msp = doc.modelspace()
            msp.add_line((0, 0), (5, 0), dxfattribs={"layer": "A-WALL"})
            raw = self._doc_to_bytes(doc)

            rep = inspect_dxf(DxfInput(raw, f"plan_{exp_label}.dxf"))
            self.assertTrue(rep.ok)
            self.assertEqual(rep.status, "ok")
            self.assertEqual(rep.units.detected_unit_label, exp_label)
            self.assertEqual(rep.units.unit_status, exp_status)
            self.assertEqual(rep.units.scale_factor_to_meters, exp_scale)
            self.assertEqual(rep.units.unit_confirmation_required, exp_confirm)
            self.assertEqual(rep.modelspace_entity_counts_by_type, {"LINE": 1})

    def test_unitless_missing_and_unsupported_units_explicitly_reported(self) -> None:
        import ezdxf  # type: ignore[import-not-found]

        # Unitless ($INSUNITS=0)
        d0 = ezdxf.new("R2018")
        d0.header["$INSUNITS"] = 0
        d0.layers.add("WALLS")
        d0.modelspace().add_line((0, 0), (1, 0), dxfattribs={"layer": "WALLS"})
        rep0 = inspect_dxf(self._doc_to_bytes(d0))
        self.assertEqual(rep0.status, "ok_with_warnings")
        self.assertEqual(rep0.units.unit_status, "unitless")
        self.assertTrue(rep0.units.unit_confirmation_required)
        self.assertIn("DXF_UNITLESS", [w.code for w in rep0.warnings])

        # Unsupported ($INSUNITS=14 decimeters)
        d14 = ezdxf.new("R2018")
        d14.header["$INSUNITS"] = 14
        d14.layers.add("WALLS")
        d14.modelspace().add_line((0, 0), (1, 0), dxfattribs={"layer": "WALLS"})
        rep14 = inspect_dxf(self._doc_to_bytes(d14))
        self.assertEqual(rep14.units.detected_unit_label, "unsupported")
        self.assertIn("DXF_UNSUPPORTED_UNITS", [w.code for w in rep14.warnings])

        # Missing $INSUNITS (R12 legacy)
        d12 = ezdxf.new("R12")
        d12.layers.add("WALLS")
        d12.modelspace().add_line((0, 0), (1, 0), dxfattribs={"layer": "WALLS"})
        rep12 = inspect_dxf(self._doc_to_bytes(d12))
        self.assertEqual(rep12.units.detected_unit_label, "missing")
        self.assertIn("DXF_MISSING_UNITS", [w.code for w in rep12.warnings])
        self.assertIn("DXF_LEGACY_VERSION", [w.code for w in rep12.warnings])

    def test_layers_blocks_multiple_entities_empty_and_unsupported_entities(self) -> None:
        import ezdxf  # type: ignore[import-not-found]

        doc = ezdxf.new("R2018")
        doc.header["$INSUNITS"] = 6
        doc.header["$MEASUREMENT"] = 1
        doc.layers.add("Z_DOORS", color=2)
        doc.layers.add("A_WALLS", color=1)
        blk = doc.blocks.new(name="DOOR_90")
        blk.add_line((0, 0), (0.9, 0))
        blk.add_arc((0, 0), radius=0.9, start_angle=0, end_angle=90)
        msp = doc.modelspace()
        msp.add_line((0, 0), (4, 0), dxfattribs={"layer": "A_WALLS"})
        msp.add_lwpolyline([(0, 0), (4, 0), (4, 3), (0, 3)], close=True, dxfattribs={"layer": "A_WALLS"})
        msp.add_circle((2, 1.5), radius=0.25, dxfattribs={"layer": "A_WALLS"})
        msp.add_blockref("DOOR_90", (1.0, 0.0), dxfattribs={"layer": "Z_DOORS"})
        msp.add_3dface([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], dxfattribs={"layer": "A_WALLS"})

        raw = self._doc_to_bytes(doc)
        rep1 = inspect_dxf(DxfInput(raw, "multi.dxf"))
        rep2 = inspect_dxf(DxfInput(raw, "multi.dxf"))
        self.assertEqual(rep1.canonical_json(), rep2.canonical_json())
        self.assertEqual(rep1.layers, tuple(sorted(rep1.layers, key=lambda l: l.name)))
        self.assertEqual(
            rep1.modelspace_entity_counts_by_type,
            {"3DFACE": 1, "CIRCLE": 1, "INSERT": 1, "LINE": 1, "LWPOLYLINE": 1},
        )
        self.assertIn("DXF_UNSUPPORTED_ENTITIES", [w.code for w in rep1.warnings])
        self.assertIn("DXF_BLOCKS_PRESENT", [i.code for i in rep1.infos])

        # Empty modelspace
        empty_doc = ezdxf.new("R2018")
        empty_doc.header["$INSUNITS"] = 6
        empty_doc.header["$MEASUREMENT"] = 1
        rep_empty = inspect_dxf(self._doc_to_bytes(empty_doc))
        self.assertIn("DXF_EMPTY_DRAWING", [w.code for w in rep_empty.warnings])

        # Missing architectural layer hints
        no_arch = ezdxf.new("R2018")
        no_arch.header["$INSUNITS"] = 6
        no_arch.header["$MEASUREMENT"] = 1
        no_arch.layers.add("MISC_GRID")
        no_arch.modelspace().add_line((0, 0), (5, 0), dxfattribs={"layer": "MISC_GRID"})
        rep_no_arch = inspect_dxf(self._doc_to_bytes(no_arch))
        self.assertIn("DXF_NO_ARCHITECTURAL_LAYER_HINTS", [w.code for w in rep_no_arch.warnings])

        # Legacy R2000 CP1251 encoding via real ezdxf (must set doc.encoding so write() keeps $DWGCODEPAGE=ANSI_1251)
        doc_cp = ezdxf.new("R2000")
        doc_cp.header["$INSUNITS"] = 4
        doc_cp.header["$MEASUREMENT"] = 1
        doc_cp.encoding = "cp1251"
        cyr_layer = "A-WALL-\u0421\u0422\u0415\u041d\u0410"  # A-WALL-СТЕНА
        doc_cp.layers.add(cyr_layer)
        doc_cp.modelspace().add_line((0, 0), (3000, 0), dxfattribs={"layer": cyr_layer})
        cp_buf = io.StringIO()
        doc_cp.write(cp_buf)
        raw_cp1251 = cp_buf.getvalue().encode("cp1251")
        self.assertIn(b"ANSI_1251", raw_cp1251)
        rep_cp = inspect_dxf(DxfInput(raw_cp1251, "legacy_1251.dxf"))
        self.assertTrue(rep_cp.ok)
        layer_names_cp = [l.name for l in rep_cp.layers]
        self.assertIn(cyr_layer, layer_names_cp)
        self.assertNotIn("A-WALL-\u00d1\u00d2\u00c5\u00cd\u00c0", layer_names_cp)

    def test_utf8_and_legacy_codepage_layers_real_ezdxf(self) -> None:
        import ezdxf  # type: ignore[import-not-found]

        # 1. R2018 UTF-8 DXF with non-ASCII layers (Arabic, Cyrillic, Japanese, accented Latin)
        doc_u8 = ezdxf.new("R2018")
        doc_u8.header["$INSUNITS"] = 6
        doc_u8.header["$MEASUREMENT"] = 1
        u8_layers = (
            "A-WALL-\u062c\u062f\u0627\u0631",  # Arabic
            "A-WALL-\u0421\u0422\u0415\u041d\u0410",  # Cyrillic
            "A-WALL-\u58c1",  # Japanese
            "A-WALL-caf\u00e9",  # Accented Latin
        )
        for lname in u8_layers:
            doc_u8.layers.add(lname)
            doc_u8.modelspace().add_line((0, 0), (4, 0), dxfattribs={"layer": lname})
        rep_u8 = inspect_dxf(DxfInput(self._doc_to_bytes(doc_u8), "utf8_layers.dxf"))
        self.assertTrue(rep_u8.ok)
        rep_u8_names = [l.name for l in rep_u8.layers]
        for lname in u8_layers:
            self.assertIn(lname, rep_u8_names)

        # 2. Legacy R2000 codepages (CP1251 Russian, CP1256 Arabic, CP932 Japanese)
        legacy_cases = (
            ("cp1251", b"ANSI_1251", "A-WALL-\u0421\u0422\u0415\u041d\u0410"),
            ("cp1256", b"ANSI_1256", "A-WALL-\u062c\u062f\u0627\u0631"),
            ("cp932", b"ANSI_932", "A-WALL-\u58c1"),
        )
        for codec, expected_tag, layer_name in legacy_cases:
            d = ezdxf.new("R2000")
            d.header["$INSUNITS"] = 4
            d.header["$MEASUREMENT"] = 1
            d.encoding = codec
            d.layers.add(layer_name)
            d.modelspace().add_line((0, 0), (2500, 0), dxfattribs={"layer": layer_name})
            buf = io.StringIO()
            d.write(buf)
            raw = buf.getvalue().encode(codec)
            self.assertIn(expected_tag, raw)
            rep = inspect_dxf(DxfInput(raw, f"legacy_{codec}.dxf"))
            self.assertTrue(rep.ok)
            self.assertIn(layer_name, [l.name for l in rep.layers])

        # 3. Deterministic rejection on corrupted UTF-8 bytes in R2018 DXF
        valid_u8_bytes = self._doc_to_bytes(doc_u8)
        corrupted_u8 = valid_u8_bytes.replace(
            "A-WALL-caf\u00e9".encode("utf-8"),
            b"A-WALL-\xff\xfe\xfd",
        )
        rep_bad = inspect_dxf(DxfInput(corrupted_u8, "corrupted_utf8.dxf"))
        self.assertFalse(rep_bad.ok)
        self.assertEqual(rep_bad.primary_error_code, "DXF_INVALID_FORMAT")


if __name__ == "__main__":
    unittest.main()
