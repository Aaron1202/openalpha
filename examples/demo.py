"""离线演示：无需任何 API key，也不会产出虚构市场数据。

运行：PYTHONPATH=src python3 examples/demo.py
"""

from pathlib import Path

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.analysis import render_markdown

ROOT = Path(__file__).resolve().parents[1]

report = ResearchAgent(
    create_default_registry(notes_root=str(ROOT / "data" / "notes"))
).run(
    "按给定输入计算估值指标，并说明数据缺口",
    numbers={"pe": {"price": 10, "eps": 0.5}},
    as_of="2026-11-27",
    ticker="DEMO",
    note_keywords=["来源", "时点"],
)

print(render_markdown(report))
