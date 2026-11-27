"""三周期选股引擎、工具/技能、真实行情采集层与 Web API 的测试。"""

from __future__ import annotations

import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from openalpha import screener
from openalpha.agent import create_default_registry
from openalpha.feedback import FeedbackStore
from openalpha.models import SOURCE_QUALITY, Evidence
from openalpha.portfolio import PortfolioStore
from openalpha.providers import DataUnavailable
from openalpha.skills import StockScreenerSkill, register_builtin_skills
from openalpha.tools import CalculatorTool
from openalpha.tools.screener import ScreenerTool
from openalpha.web import WebApp


def make_bars(n: int = 250, drift: float = 0.002) -> list[dict]:
    out: list[dict] = []
    price = 100.0
    day = date(2025, 1, 1)
    for index in range(n):
        price *= 1 + drift + 0.003 * math.sin(index / 6)
        open_price = price * 0.999
        high = max(open_price, price) * 1.005
        low = min(open_price, price) * 0.995
        out.append(
            {
                "date": day.isoformat(),
                "open": round(open_price, 4),
                "close": round(price, 4),
                "high": round(high, 4),
                "low": round(low, 4),
                "volume": 1000 + index * 2,
                "amount": round(price * 1000, 2),
            }
        )
        day += timedelta(days=1)
    return out


def make_candidate(symbol: str = "AAA", n: int = 250, drift: float = 0.002, **extra):
    bars = make_bars(n, drift)
    candidate = {
        "symbol": symbol,
        "bars": bars,
        "source": "测试日 K 源",
        "as_of": bars[-1]["date"],
        "quality": "secondary",
    }
    candidate.update(extra)
    return candidate


FUNDAMENTALS = {
    "roe": {"value": 22, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
    "pe": {"value": 18, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
    "pb": {"value": 3.2, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
    "revenue_growth": {"value": 15, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
    "profit_growth": {"value": 20, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
}


class FakeKlineProvider:
    name = "fake_kline"
    source = "测试日 K 源"
    quality = "secondary"

    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()

    def fetch_series(self, ticker: str, limit: int = 250) -> list[dict]:
        if ticker in self.fail:
            raise DataUnavailable(f"数据源未覆盖 {ticker}")
        return make_bars(min(limit, 200))


class FakeQuoteProvider:
    name = "fake_quote"
    source = "测试快照源"
    quality = "secondary"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def fetch(self, ticker: str) -> list[Evidence]:
        if self.fail:
            raise DataUnavailable("快照接口超时")
        return [
            Evidence(
                statement=f"{ticker} 最新价 150.00",
                source=self.source,
                as_of="2026-11-27",
                metric="last_price",
                quality="secondary",
                value=150.0,
                unit="CNY",
            )
        ]


class ScreenerCoreTests(unittest.TestCase):
    def test_all_horizons_produce_schema_and_scores(self):
        for horizon, spec in screener.HORIZONS.items():
            with self.subTest(horizon=horizon):
                outcome = screener.run_screen(horizon, [make_candidate()], top_n=3)
                data = outcome.to_dict()
                self.assertEqual(data["schema_version"], "openalpha.screener/v1")
                self.assertEqual(data["label"], spec["label"])
                self.assertEqual(data["top_n"], 3)
                self.assertEqual(data["universe_size"], 1)
                self.assertEqual(data["scored_count"], 1)
                self.assertIsNotNone(data["candidates"][0]["score"])
                self.assertIn("不构成", data["disclaimer"])

    def test_uptrend_scores_higher_than_downtrend(self):
        outcome = screener.run_screen(
            "medium_long",
            [make_candidate("UP", drift=0.003), make_candidate("DOWN", drift=-0.003)],
        )
        scores = {item.symbol: item.score for item in outcome.candidates}
        self.assertGreater(scores["UP"], scores["DOWN"])
        self.assertEqual(outcome.candidates[0].symbol, "UP")

    def test_insufficient_bars_is_gap_and_no_score(self):
        outcome = screener.run_screen("short", [make_candidate(n=30)])
        item = outcome.candidates[0]
        self.assertEqual(item.status, "insufficient_data")
        self.assertIsNone(item.score)
        self.assertEqual(outcome.scored_count, 0)
        self.assertTrue(any("至少需要 65 条" in gap for gap in outcome.gaps))

    def test_missing_fundamentals_is_partial_confidence(self):
        outcome = screener.run_screen("medium_long", [make_candidate()])
        item = outcome.candidates[0]
        self.assertEqual(item.confidence, "partial")
        self.assertTrue(any("基本面" in gap for gap in outcome.gaps))
        fundamental = next(f for f in item.factors if f.key == "fundamentals")
        self.assertIsNone(fundamental.score)
        self.assertEqual(fundamental.display, "数据缺口")

    def test_fundamentals_with_provenance_yields_full_confidence(self):
        outcome = screener.run_screen(
            "medium_long", [make_candidate(fundamentals=FUNDAMENTALS)]
        )
        item = outcome.candidates[0]
        self.assertEqual(item.confidence, "full")
        fundamental = next(f for f in item.factors if f.key == "fundamentals")
        self.assertIsNotNone(fundamental.score)
        self.assertTrue(all(obs.quality in SOURCE_QUALITY for obs in fundamental.observations))

    def test_fundamentals_without_provenance_are_skipped(self):
        bad = {"roe": {"value": 22}, "pe": {"value": 18, "source": "年报"}}
        outcome = screener.run_screen(
            "medium_long", [make_candidate(fundamentals=bad)]
        )
        self.assertEqual(outcome.candidates[0].confidence, "partial")
        self.assertTrue(any("缺少合法出处" in gap for gap in outcome.gaps))

    def test_skipped_factors_renormalize_weights(self):
        outcome = screener.run_screen("medium_long", [make_candidate()])
        active = [f for f in outcome.candidates[0].factors if f.score is not None]
        self.assertAlmostEqual(sum(f.weight for f in active), 1.0, places=3)
        total = sum(f.weighted for f in active)
        self.assertAlmostEqual(total, outcome.candidates[0].score, places=1)

    def test_selected_only_marks_pass_candidates(self):
        outcome = screener.run_screen(
            "medium_long",
            [make_candidate("UP", drift=0.003), make_candidate("DOWN", drift=-0.003)],
            top_n=2,
        )
        up = next(item for item in outcome.candidates if item.symbol == "UP")
        down = next(item for item in outcome.candidates if item.symbol == "DOWN")
        self.assertEqual(up.status, "pass")
        self.assertEqual(down.status, "watch")
        self.assertTrue(up.selected)
        self.assertFalse(down.selected)
        self.assertEqual(outcome.selected_count, 1)

    def test_unknown_horizon_and_bad_inputs_rejected(self):
        with self.assertRaises(ValueError):
            screener.run_screen("intraday", [make_candidate()])
        with self.assertRaises(ValueError):
            screener.run_screen("short", [])
        with self.assertRaises(ValueError):
            screener.run_screen("short", [make_candidate()], top_n=0)
        with self.assertRaises(ValueError):
            screener.run_screen("short", [make_candidate()] * 51)

    def test_parse_bars_is_strict(self):
        with self.assertRaises(ValueError):
            screener.parse_bars([], "AAA")
        with self.assertRaises(ValueError):
            screener.parse_bars([{"date": "2026-01-01", "close": 0}], "AAA")
        reversed_bars = list(reversed(make_bars(30)))
        with self.assertRaises(ValueError):
            screener.parse_bars(reversed_bars, "AAA")

    def test_every_observation_has_provenance(self):
        outcome = screener.run_screen("short", [make_candidate()])
        observations = list(outcome.candidates[0].observations)
        for factor in outcome.candidates[0].factors:
            observations.extend(factor.observations)
        self.assertTrue(observations)
        for observation in observations:
            self.assertTrue(observation.source)
            self.assertTrue(observation.as_of)
            self.assertIn(observation.quality, SOURCE_QUALITY)

    def test_deterministic_output(self):
        candidates = [make_candidate("AAA"), make_candidate("BBB", drift=-0.001)]
        first = screener.run_screen("short", candidates).to_dict()
        second = screener.run_screen("short", candidates).to_dict()
        self.assertEqual(first, second)


class ScreenerToolSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = {
            "horizon": "short",
            "top_n": 2,
            "candidates": [make_candidate()],
        }

    def test_tool_emits_evidence_with_provenance(self):
        gaps: list[str] = []
        evidence = ScreenerTool().run(self.config, as_of="2026-11-27", gaps=gaps)
        self.assertTrue(any(item.metric.endswith(".score") for item in evidence))
        score = next(item for item in evidence if item.metric.endswith(".score"))
        self.assertEqual(score.quality, "unverified")
        # 评分结论的时点取数据时点（日 K 末日），而非调用方传入的报告时点
        self.assertEqual(score.as_of, make_bars()[-1]["date"])
        observation = next(item for item in evidence if item.metric.endswith(".rsi14"))
        self.assertEqual(observation.quality, "secondary")
        self.assertTrue(all(item.source for item in evidence))
        self.assertEqual(gaps, [])

    def test_tool_rejects_empty_candidate_universe(self):
        # 空候选在核心引擎直接拒绝；技能层会把它收敛为数据缺口
        with self.assertRaises(ValueError):
            ScreenerTool().run({"horizon": "short", "candidates": []})

    def test_skill_reads_numbers_screener(self):
        context = {
            "question": "选股",
            "numbers": {"screener": self.config},
            "as_of": "2026-11-27",
            "gaps": [],
        }
        evidence = StockScreenerSkill().run(context)
        self.assertTrue(evidence)
        self.assertTrue(any("规则评分" in item.statement for item in evidence))

    def test_skill_invalid_input_is_gap(self):
        context = {
            "numbers": {"screener": {"horizon": "bad", "candidates": [make_candidate()]}},
            "gaps": [],
        }
        self.assertEqual(StockScreenerSkill().run(context), [])
        self.assertTrue(any("输入不合法" in item for item in context["gaps"]))

    def test_calculator_ignores_screener_section(self):
        self.assertEqual(
            CalculatorTool().run(metrics={"screener": {"horizon": "short"}}), []
        )

    def test_registry_has_screener_tool_and_seven_skills(self):
        registry = create_default_registry()
        self.assertIn("screener", registry.tools)
        self.assertEqual(registry.skills, {})
        register_builtin_skills(registry)
        self.assertEqual(len(registry.skills), 7)
        self.assertIn("stock_screener", registry.skills)


class CollectTests(unittest.TestCase):
    def test_collect_builds_candidates_with_provenance(self):
        candidates, gaps, sources = screener.collect(
            "AAA,BBB",
            kline_provider=FakeKlineProvider(),
            quote_provider=FakeQuoteProvider(),
            kline_limit=150,
        )
        self.assertEqual(len(candidates), 2)
        self.assertEqual(gaps, [])
        self.assertEqual(len(sources), 2)
        self.assertEqual(candidates[0]["quality"], "secondary")
        self.assertEqual(candidates[0]["as_of"], candidates[0]["bars"][-1]["date"])
        self.assertIn("quote", candidates[0])

    def test_failed_kline_symbol_is_gap_only(self):
        candidates, gaps, _ = screener.collect(
            ["AAA", "BAD"],
            kline_provider=FakeKlineProvider(fail={"BAD"}),
            quote_provider=None,
            kline_limit=120,
        )
        self.assertEqual([item["symbol"] for item in candidates], ["AAA"])
        self.assertTrue(any("BAD" in gap and "取数失败" in gap for gap in gaps))

    def test_failed_quote_does_not_drop_candidate(self):
        candidates, gaps, sources = screener.collect(
            "AAA",
            kline_provider=FakeKlineProvider(),
            quote_provider=FakeQuoteProvider(fail=True),
            kline_limit=120,
        )
        self.assertEqual(len(candidates), 1)
        self.assertTrue(any("快照不可用" in gap for gap in gaps))
        self.assertEqual(len(sources), 1)  # 只有日 K，快照未成功不列数据源

    def test_normalize_symbols_dedups_and_validates(self):
        self.assertEqual(
            screener.normalize_symbols("600519, 000858，600519"), ["600519", "000858"]
        )
        with self.assertRaises(ValueError):
            screener.normalize_symbols("")
        with self.assertRaises(ValueError):
            screener.normalize_symbols([str(i) for i in range(51)])

    def test_collect_rejects_provider_without_quality_contract(self):
        class Bad:
            source = "无等级源"

            def fetch_series(self, ticker, limit=250):
                return make_bars(30)

        with self.assertRaises(ValueError):
            screener.collect("AAA", kline_provider=Bad())

    def test_collect_feeds_run_screen(self):
        candidates, gaps, sources = screener.collect(
            "AAA,BBB", kline_provider=FakeKlineProvider(), kline_limit=150
        )
        outcome = screener.run_screen("short", candidates, data_sources=sources)
        self.assertEqual(outcome.scored_count, 2)
        self.assertEqual(outcome.data_sources[0]["quality"], "secondary")


class WebScreenerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = WebApp(
            root=self.root,
            quote_provider=FakeQuoteProvider(),
            kline_provider=FakeKlineProvider(),
            feedback_store=FeedbackStore(self.root / "feedback.jsonl"),
            portfolio_store=PortfolioStore(self.root / "portfolios.json"),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_horizons_api(self):
        status, payload = self.app.api("GET", "/api/screener/horizons")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["horizons"]), 3)
        self.assertEqual(
            [item["key"] for item in payload["horizons"]],
            ["ultra_short", "short", "medium_long"],
        )
        self.assertTrue(all(len(item["factors"]) == 7 for item in payload["horizons"]))
        self.assertIn("不构成", payload["disclaimer"])

    def test_run_api(self):
        status, payload = self.app.api(
            "POST",
            "/api/screener/run",
            {
                "symbols": "AAA,BBB",
                "horizon": "medium_long",
                "limit": 2,
                "kline_limit": 150,
                "use_quote": False,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["schema_version"], "openalpha.screener/v1")
        self.assertEqual(payload["scored_count"], 2)
        self.assertEqual(payload["top_n"], 2)
        self.assertTrue(payload["disclaimer"])
        health = {item["name"]: item for item in self.app.health.snapshot()}
        self.assertEqual(health["screener_engine"]["status"], "ok")

    def test_run_api_with_fundamentals_json_string(self):
        status, payload = self.app.api(
            "POST",
            "/api/screener/run",
            {
                "symbols": "AAA",
                "horizon": "medium_long",
                "kline_limit": 150,
                "use_quote": False,
                "fundamentals": '{"AAA":{"roe":{"value":22,"source":"年报","as_of":"2025-12-31","quality":"primary"}}}',
            },
        )
        self.assertEqual(status, 200)
        item = payload["candidates"][0]
        self.assertIsNotNone(next(f for f in item["factors"] if f["key"] == "fundamentals")["score"])

    def test_run_api_rejects_bad_horizon_and_empty_symbols(self):
        status, payload = self.app.api(
            "POST", "/api/screener/run", {"symbols": "AAA", "horizon": "intraday"}
        )
        self.assertEqual(status, 400)
        self.assertIn("未知选股周期", payload["error"])
        status, payload = self.app.api(
            "POST", "/api/screener/run", {"symbols": [], "horizon": "short"}
        )
        self.assertEqual(status, 400)

    def test_static_assets_include_screener_page(self):
        status, html, _ = self.app.static("/")
        self.assertEqual(status, 200)
        for marker in (b'data-tab="screener"', b'id="tab-screener"', b'id="screener-form"'):
            self.assertIn(marker, html)
        status, script, _ = self.app.static("/static/app.js")
        self.assertEqual(status, 200)
        for marker in (b"renderScreener", b"loadScreenerHorizons", b"screen-detail"):
            self.assertIn(marker, script)
        status, css, _ = self.app.static("/static/style.css")
        self.assertEqual(status, 200)
        self.assertIn(b".screen-detail", css)

    def test_overview_capabilities_are_current(self):
        status, payload = self.app.api("GET", "/api/overview")
        self.assertEqual(status, 200)
        labels = payload["capabilities"]
        self.assertIn("七个内置分析技能（含三周期选股）", labels)
        self.assertTrue(any("三周期选股引擎" in item for item in labels))
        self.assertEqual(payload["counts"]["skills"], 7)
        self.assertEqual(payload["counts"]["horizons"], 3)


if __name__ == "__main__":
    unittest.main()
