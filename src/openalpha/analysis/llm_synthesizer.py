"""LLM 综合器插件：用模型归纳证据，但只允许引用已有证据 ID。

Agent 仍会在综合后调用 audit()，所以本模块不负责放行结论，只负责生成候选结论。
"""

from __future__ import annotations

import json
import re
from typing import Callable

from ..models import Evidence, Finding

LLM = Callable[[str], str]

PROMPT_TEMPLATE = """你是投研报告的综合器。只能使用下面提供的证据，禁止引入外部知识或编造数字。

问题：{question}

证据列表（每条都有 id）：
{evidence_block}

请输出一个 JSON 数组，每个元素形如：
{{"statement": "结论文本", "evidence_ids": ["证据id"]}}

要求：
1. 每条结论必须至少引用一个存在的证据 id。
2. 结论中出现的数字必须来自被引用的证据。
3. 不要输出 JSON 以外的任何文字、解释或 Markdown 代码块标记。
4. 若无可靠结论，输出 []。
"""


class LLMSynthesizer:
    """把 LLM callable 包装成 ResearchAgent 可注入的 synthesizer。"""

    def __init__(self, llm: LLM, *, max_findings: int = 20) -> None:
        if not callable(llm):
            raise ValueError("llm 必须是一个接收 prompt 并返回字符串的可调用对象")
        self.llm = llm
        self.max_findings = max_findings

    def _build_prompt(self, question: str, evidence: list[Evidence]) -> str:
        lines = [
            f"- id={item.id} | {item.statement} | 来源={item.source} | "
            f"时点={item.as_of or '缺失'} | 等级={item.quality}"
            for item in evidence
        ]
        return PROMPT_TEMPLATE.format(
            question=question, evidence_block="\n".join(lines)
        )

    @staticmethod
    def _parse(raw: str) -> list[dict[str, object]]:
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if match is None:
            raise ValueError("LLM 输出中没有 JSON 数组")
        payload = json.loads(match.group(0))
        if not isinstance(payload, list):
            raise ValueError("LLM 输出顶层必须是数组")
        return [item for item in payload if isinstance(item, dict)]

    def __call__(
        self,
        question: str,
        evidence: list[Evidence],
        gaps: list[str] | None = None,
    ) -> tuple[list[Finding], list[str]]:
        result_gaps = list(gaps or [])
        if not evidence:
            result_gaps.append("当前数据源未覆盖该问题，LLM 综合器未收到证据。")
            return [], result_gaps

        try:
            claims = self._parse(self.llm(self._build_prompt(question, evidence)))
        except (ValueError, json.JSONDecodeError, TypeError) as exc:
            result_gaps.append(f"LLM 输出解析失败，未生成结论：{exc}")
            return [], result_gaps

        by_id = {item.id: item for item in evidence}
        findings: list[Finding] = []
        for claim in claims:
            statement = str(claim.get("statement", "")).strip()
            if not statement:
                continue
            raw_ids = claim.get("evidence_ids", [])
            ids = raw_ids if isinstance(raw_ids, list) else []
            linked = [by_id[i] for i in ids if isinstance(i, str) and i in by_id]
            if not linked:
                result_gaps.append(
                    f"LLM 结论因缺少有效证据被丢弃：{statement[:60]}"
                )
                continue
            findings.append(Finding(statement=statement, evidence=linked))
            if len(findings) >= self.max_findings:
                break
        return findings, result_gaps
