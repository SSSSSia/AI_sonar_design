"""A3 输入组织。优先保留本次完整设计，只有参考范例可按预算降级。"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from typing import Any

from llm.context_window import fits, window

from .prompts import DOMAIN_REF_PATTERNS, build_system_prompt

OUTPUT_TOKENS = 8192
# 大型系统范例常含整套部件和大量常量。限制它在提示中的比重，再做整次请求的窗口检查。
REFERENCE_CHARS = 3200
_MAX_PARSE_CHARS = 200_000
_CAD_METHODS = frozenset(
    "Workplane Assembly circle rect box polyline spline close lineTo threePointArc "
    "extrude revolve loft sweep cut union intersect faces workplane hole pushPoints "
    "translate rotate mirror polarArray add".split()
)


def output_limit() -> int:
    """默认 32K 窗口仍用 8192。小窗口为输入至少留出 2/3，实际发送上限与预算相同。"""
    return max(1, min(OUTPUT_TOKENS, window() // 3))


def compact_prompt(max_tokens: int) -> bool:
    # 可供输入的空间不足 8K 时，收起系统提示中的长操作示例。
    return max_tokens < 4096


@dataclass(frozen=True)
class GenerationPrompt:
    messages: list[dict[str, str]]
    reference_mode: str
    max_tokens: int


def params_block(params: list[dict[str, Any]]) -> str:
    if not params:
        return ""
    # 去掉 JSON 缩进，保留所有行、全部字段和原单位，包括 derivation / trace_id。
    snapshot = json.dumps(params, ensure_ascii=False, separators=(",", ":"), default=str)
    return (
        "\n\n## 结构化参数表（IR2，建模取数的唯一权威事实源）\n"
        "按 id、value、unit 取值。仅用 derivation 追溯依据，不以其他文字覆盖表值。\n"
        f"```json\n{snapshot}\n```"
    )


def task_block(design_doc: str, params: list[dict[str, Any]], revision: str) -> str:
    """生成与每轮修复重用同一设计快照，正文中的布局关系不能由尺寸表代替。"""
    text = "## 本次设计正文（IR2）\n" + design_doc
    if revision:
        text += "\n\n## 本次 CAD 审阅意见（JSON 字符串）\n" + json.dumps(revision, ensure_ascii=False)
    return text + params_block(params)


def _calls(node: ast.AST) -> set[str]:
    return {
        n.func.attr for n in ast.walk(node)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr in _CAD_METHODS
    }


def _examples(source: str):
    """先考虑完整短范例，再选完整的参数化表达式，最后只列实际出现的 API。"""
    if len(source) <= REFERENCE_CHARS:
        yield "full", "完整短范例", source
    if len(source) > _MAX_PARSE_CHARS:
        return
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return  # 无可靠语句边界的长代码整份撤下，绝不发送半截源码
    methods = _calls(tree)
    if not methods:
        return
    seen, lines = set(), []
    remaining = REFERENCE_CHARS
    for stmt in ast.walk(tree):
        if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Call):
            continue
        calls = _calls(stmt)
        if not calls - seen:
            continue
        # 不带范例配置、安装偏移、导出路径、部件标签或注释。保留原点、单位轴和工作平面。
        if any(isinstance(n, ast.Constant) and n.value not in (0, 1, "XY", "XZ", "YZ", ">Z", "<Z")
               for n in ast.walk(stmt)):
            continue
        try:
            line = ast.unparse(stmt)
        except RecursionError:
            continue
        if len(line) + 1 <= remaining:
            lines.append(line)
            seen.update(calls)
            remaining -= len(line) + 1
    if lines:
        yield "excerpts", "独立语句示例（省略定义，不能直接运行）", "\n".join(lines)
    yield "methods", "出现过的 API（按需选用）", "、".join(sorted(methods))


def generation_prompt(design_doc: str, params: list[dict[str, Any]], ref_code: str,
                      domain: str | None, revision: str) -> GenerationPrompt:
    max_tokens = output_limit()
    system = build_system_prompt(domain, compact=compact_prompt(max_tokens))
    task = task_block(design_doc, params, revision)
    task += "\n\n按本次目标、布局和确认值生成完整脚本，仅返回 Python 代码。"

    def messages(prefix: str = "") -> list[dict[str, str]]:
        return [{"role": "system", "content": system}, {"role": "user", "content": prefix + task}]

    if ref_code:
        patterns = DOMAIN_REF_PATTERNS.get(domain or "", "")
        for mode, label, example in _examples(ref_code):
            prefix = (
                f"## 参考范例 · {label}\n仅参考建模手法，禁止沿用部件和参数。{patterns}\n"
                + (example if mode == "methods" else f"```python\n{example}\n```") + "\n\n"
            )
            candidate = messages(prefix)
            if fits(candidate, max_tokens):
                return GenerationPrompt(candidate, mode, max_tokens)
    # 必要输入即使超限也不截断。最终在调用模型之前统一 require_fit。
    return GenerationPrompt(messages(), "omitted" if ref_code else "none", max_tokens)
