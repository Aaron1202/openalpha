import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.models import Evidence
from openalpha.providers.contract import validate_provider_quality

ROOT = Path(__file__).resolve().parent.parent


def evidence(quality: str) -> Evidence:
    return Evidence(statement="x", source="s", as_of="2026Q2", quality=quality)


class QualityContractTests(unittest.TestCase):
    def test_matching_declaration(self):
        provider = SimpleNamespace(name="p", quality="primary")
        self.assertEqual(validate_provider_quality(provider, [evidence("primary")]), [])

    def test_declaration_mismatch_is_flagged(self):
        provider = SimpleNamespace(name="p", quality="primary")
        issues = validate_provider_quality(provider, [evidence("secondary")])
        self.assertTrue(any("却为 secondary" in item for item in issues))

    def test_unverified_from_provider_is_flagged(self):
        provider = SimpleNamespace(name="p", quality="primary")
        issues = validate_provider_quality(provider, [evidence("unverified")])
        self.assertTrue(any("不得产出未核实数据" in item for item in issues))

    def test_missing_declaration_is_flagged(self):
        issues = validate_provider_quality(
            SimpleNamespace(name="p"), [evidence("primary")]
        )
        self.assertTrue(any("未声明 quality" in item for item in issues))

    def test_agent_records_contract_gap(self):
        class NoQualityProvider:
            name = "no-quality"

            def fetch(self, ticker):
                return [evidence("primary")]

        registry = create_default_registry(
            provider=NoQualityProvider(), notes_root="tests/no_notes"
        )
        report = ResearchAgent(registry).run("问题", ticker="TEST")
        self.assertTrue(any("未声明 quality" in gap for gap in report.gaps))

    def test_static_check_passes_on_repository(self):
        script = ROOT / "scripts" / "check_quality_contract.py"
        result = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_static_check_rejects_bad_provider(self):
        script = ROOT / "scripts" / "check_quality_contract.py"
        spec = importlib.util.spec_from_file_location("check_quality_contract", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad_provider.py"
            bad.write_text(
                'class BadProvider:\n'
                '    quality = "unverified"\n'
                '    def fetch(self, ticker):\n'
                "        return [Evidence(statement='x', source='s')]\n",
                encoding="utf-8",
            )
            problems = module.check_file(bad)
            self.assertTrue(
                any("quality 必须为 primary/secondary" in p for p in problems)
            )
            self.assertTrue(
                any("Evidence 未显式声明 quality" in p for p in problems)
            )


if __name__ == "__main__":
    unittest.main()
