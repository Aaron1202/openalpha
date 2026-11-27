"""插件注册中心：工具、技能和数据源均可被社区扩展。"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any

from .skills.base import Skill
from .tools.base import Tool


class Registry:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}
        self.skills: dict[str, Skill] = {}

    def register_tool(self, tool: Tool) -> Tool:
        self.tools[tool.name] = tool
        return tool

    def get_tool(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def register_skill(self, skill: Skill) -> Skill:
        self.skills[skill.name] = skill
        return skill

    def load_entry_point_skills(self, group: str = "openalpha.skills") -> list[str]:
        """加载第三方包通过 entry point 发布的技能，返回加载失败列表。"""
        failures: list[str] = []
        try:
            eps = entry_points(group=group)
        except TypeError:  # 兼容极旧版本
            eps = entry_points().get(group, [])  # type: ignore[union-attr]
        for ep in eps:
            try:
                self.register_skill(ep.load()())
            except Exception as exc:  # 单个坏插件不应阻塞主流程
                failures.append(f"{ep.name}: {exc}")
        return failures

    def snapshot(self) -> dict[str, Any]:
        return {
            "tools": sorted(self.tools),
            "skills": sorted(self.skills),
        }
