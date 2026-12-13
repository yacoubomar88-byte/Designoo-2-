from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

import tests._helpers as helpers  # noqa: F401
from designoo_contracts.canonical import canonicalize_jcs, sha256_hex
from designoo_contracts.parity import run_full_parity_suite
from designoo_contracts.parity.harness import _invoke_ts_eval
from designoo_contracts.validation.schema_validator import get_repo_root


class TestCrossLanguageParity(unittest.TestCase):
    def test_typescript_python_full_parity(self) -> None:
        report = run_full_parity_suite()
        self.assertGreater(report.total_checks, 100)
        self.assertTrue(
            report.ok,
            f"TS <-> Python parity mismatches ({len(report.mismatches)}):\n"
            + "\n".join(report.mismatches[:15]),
        )
        self.assertEqual(report.passed_checks, report.total_checks)

    def test_ts_eval_utf8_roundtrip_arabic_latin_astral(self) -> None:
        payload_val = {
            "ar": "\u062c\u062f\u0627\u0631 \u063a\u0631\u0641\u0629",
            "latin": "caf\u00e9-\u2603",
            "astral": "\U0001f600\U0001f3e0",
        }
        ts_out = _invoke_ts_eval(
            [{"id": "u1", "op": "jcs", "payload": {"value": payload_val}}],
            get_repo_root(),
        )
        expected_canon = canonicalize_jcs(payload_val)
        self.assertEqual(ts_out["u1"]["canonical"], expected_canon)
        self.assertEqual(ts_out["u1"]["sha256"], sha256_hex(expected_canon))

    def test_ts_eval_rejects_invalid_utf8_stdout_strictly(self) -> None:
        fake_proc = subprocess.CompletedProcess(
            args=["tsx"],
            returncode=0,
            stdout=b'{"bad": "\xff\xfe"}',
            stderr=b"",
        )
        with patch("designoo_contracts.parity.harness.subprocess.run", return_value=fake_proc):
            with self.assertRaises(RuntimeError) as ctx:
                _invoke_ts_eval([{"id": "x", "op": "constants", "payload": {}}], get_repo_root())
        self.assertIn("invalid UTF-8", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
