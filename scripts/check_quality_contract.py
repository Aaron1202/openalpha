#!/usr/bin/env python3
"""Provider 来源等级静态契约检查。

扫描 providers/ 下所有 provider 实现：
1. 每个具体 provider 类必须声明 quality 类属性，且只能是 primary / secondary；
2. 每处 Evidence(...) 调用必须显式传 quality，且不得为 unverified。

无第三方依赖，CI 与本地均可直接运行。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ALLOWED = {"primary", "secondary"}
ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_DIR = ROOT / "src" / "openalpha" / "providers"


def _class_quality(node: ast.ClassDef) -> ast.expr | None:
    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "quality":
                    return stmt.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "quality"
        ):
            return stmt.value
    return None


def _is_protocol(node: ast.ClassDef) -> bool:
    return any("Protocol" in ast.unparse(base) for base in node.bases)


def check_file(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    problems: list[str] = []
    try:
        relative = path.relative_to(ROOT)
    except ValueError:
        relative = path

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name.endswith("Provider"):
            if _is_protocol(node):
                continue
            value = _class_quality(node)
            if value is None:
                problems.append(f"{relative}:{node.lineno} {node.name} 未声明 quality 契约")
            elif not (isinstance(value, ast.Constant) and value.value in ALLOWED):
                problems.append(
                    f"{relative}:{node.lineno} {node.name} 的 quality 必须为 primary/secondary"
                )

        if isinstance(node, ast.Call):
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name != "Evidence":
                continue
            keywords = {kw.arg: kw.value for kw in node.keywords}
            if "quality" not in keywords:
                problems.append(f"{relative}:{node.lineno} Evidence 未显式声明 quality")
            else:
                value = keywords["quality"]
                if isinstance(value, ast.Constant) and value.value not in ALLOWED:
                    problems.append(
                        f"{relative}:{node.lineno} provider 不得产出 unverified 证据"
                    )
    return problems


def main() -> int:
    problems: list[str] = []
    for path in sorted(PROVIDERS_DIR.glob("*.py")):
        problems.extend(check_file(path))
    if problems:
        print("来源等级契约检查未通过：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("来源等级契约检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
