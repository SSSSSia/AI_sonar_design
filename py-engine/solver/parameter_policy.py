"""One policy for design inputs. Compute from each immutable revision, never trust a UI flag."""

from __future__ import annotations

import re
from typing import Any

CONFIRMED_REFS = {"IR1.objectives", "IR1", "E1/manual", "E1/geometry"}
LABELS = {
    "missing": "未核实",
    "reference": "文献待确认",
    "inferred": "推断待确认",
    "estimate": "估值待确认",
    "blocked": "上游待确认",
    "explicit": "需求指定",
    "confirmed": "人工确认",
    "formula": "公式推导",
    "standard": "标准约束",
}
READY = {"confirmed", "explicit", "formula", "standard"}


def state(row: dict[str, Any]) -> str:
    value = row.get("value")
    if value is None or (
        isinstance(value, str)
        and value.strip()
        in (
            "",
            "未明确",
            "未指定",
            "未给出",
            "未提供",
            "待定",
            "待确认",
            "未知",
            "不详",
            "—",
            "-",
        )
    ):
        return "missing"
    kind, ref = row.get("source_type"), row.get("source_ref")
    if kind == "case":
        return "reference"
    if ref == "IR1.inferred" or ("explicit" in row and row["explicit"] is not True):
        return "inferred"
    if kind in ("formula", "standard"):
        return kind
    if (kind is None and "dimension" in row) or (kind == "estimated" and ref in CONFIRMED_REFS):
        from solver.requirements import input_issue
        if input_issue(row):
            return "inferred"
    if kind in ("estimated", None) and ref in CONFIRMED_REFS:
        if ref.startswith("E1/") or str(row.get("derivation", "")).startswith(
            "设计人员确认"
        ):
            return "confirmed"
        return "explicit"
    # Solver literals and direct recipe calls predate IR2. IR2 schema always requires source_type.
    if kind is None and not ref:
        return "explicit"
    return "estimate"


def states(rows: list[dict]) -> list[str]:
    result = [state(p) for p in rows]
    if "formula" in result and any(s not in READY for s in result):
        # Re-derive blocked descendants even for saved revisions from before the policy.
        from solver.deps import downstream_order

        indexed = [dict(p, id=str(i)) for i, p in enumerate(rows)]
        pending = [str(i) for i, s in enumerate(result) if s not in READY]
        for idx in downstream_order(indexed, pending):
            result[int(idx)] = "blocked"
    return result


def execution_rows(rows: list[dict]) -> list[dict]:
    return [p for p, s in zip(rows, states(rows)) if s in READY]


def with_usage(ir2: dict) -> dict:
    """Persist a presentation hint for the current version. Consumers still recompute eligibility."""
    rows = ir2.get("parameters", [])
    return {
        **ir2,
        "parameters": [dict(p, usage_state=s) for p, s in zip(rows, states(rows))],
    }


def _layout_prefix(line: str, excluded: set[str]) -> str:
    """Recover only independent layout clauses before one excluded measurement.

    Never split an arbitrary condition or recover a suffix. The original document
    remains available to the reviewer, even when a line is unsafe for generation.
    """
    prefix, sep, last = line.rpartition("，")
    if not sep or not re.fullmatch(r"[\u4e00-\u9fff， ]+", prefix):
        return ""
    if re.search(
        r"若|如|当|时|仅|除|则|前提|取决|条件|按|据|但|或|可|须在"
        r"|不|无|非|未|禁|否|避免|暂|拟|待|预|建议|推测|示例|假|来源|样例|估计|历史|原方案"
        r"|引用|参照|论文|经验|例如|取自|摘自|尚|存疑",
        prefix,
    ):
        return ""
    if not all(
        re.search(r"采用|安装|设置|排列|布置|固定|满足|位于|保持|连接|密封|配置", part)
        for part in prefix.split("，")
    ):
        return ""
    last = last.strip()
    for name in excluded:
        if last.startswith(name):
            measurement = last[len(name):]
            if re.fullmatch(
                r"\s*(?:暂定|暂取|拟定|取值)?\s*[为取=:：]?\s*\d+(?:\.\d+)?\s*(?:mm|cm|m|毫米|厘米|米)。?",
                measurement,
            ):
                return prefix.rstrip() + "。"
    return ""


def _confirmed_layout(line: str, rows: list[dict]) -> bool:
    """只保留与当前明确登记的排/列/层数一致的独立布局句。禁止用相等数字推断别的量。"""
    # The two axes of an array must both agree with the approved parameters.
    grid = re.fullmatch(
        r"(?:[^。\d]*[阵板][^。\d]*)?按\s*([1-9]\d*)\s*行\s*[×xX]\s*([1-9]\d*)\s*列"
        r"(?:网格)?布置[^。\d]*。?", line)
    if grid and not re.search(r"禁止|不按|参考|文献|示例|旧|原方案|建议|若|未确认|不采用", line):
        return all(_confirmed_layout(f"阵列采用{n}{axis}布置", rows)
                   for n, axis in zip(grid.groups(), ("行", "列")))
    layout = re.fullmatch(
        r"(阵列|阵面|换能器|水听器|阵元)(?:采用|按|设置为)\s*([1-9]\d*)\s*(排|行|列|层)"
        r"(?:交错|平行|等距|对称|均匀|环形|矩形|直线)?(?:布置|排列|安装)。?", line)
    if not layout:
        return False
    subject, number, axis = layout.groups()
    names = {subject + axis + "数"}
    if subject in ("阵列", "阵面", "阵元"):
        names.add(axis + "数")
    counts = [p for p in rows if p.get("name") in names]
    if not counts:
        return False
    return all(
        state(p) in ("explicit", "confirmed") and p.get("unit") in (None, "", "-", "—", "无量纲", axis)
        and re.fullmatch(rf"{number}(?:\.0+)?\s*{axis}?", str(p.get("value")).strip())
        for p in counts
    )


def cad_input(ir2: dict) -> dict:
    """Prevent prose, template selection, repair and cache from reintroducing excluded values."""
    if any(r.get("reason") == "conflict" for r in ir2.get("parameter_reviews", [])):
        raise ValueError("方案存在参数冲突，请先在方案审阅中确认取值。")
    # Do not pass raw excerpts, clipping metadata or historical suggestions to CAD.
    ir2 = {k: v for k, v in ir2.items() if k not in {"memory_review", "task_memory", "context_usage"}}
    rows = ir2.get("parameters") or []
    ready = execution_rows(rows)
    # A fully explicit parameter table can still have stale numeric prose.
    # Always validate layout against this revision, including before the first edit.
    narrative = str(ir2.get("design_document", ""))
    if len(ready) == len(rows) and not any(state(p) == "confirmed" for p in ready):
        # Keep the reviewed narrative and section formatting used by generation
        # and repair. Strip the review appendix and stale row/column counts.
        text = re.split(r"(?m)^\s*## (?:检索摘录|修订记录)", narrative, maxsplit=1)[0]
        layout = re.compile(r"[0-9]+\s*(?:排|行|列|层)")
        lines = [line for line in text.splitlines(keepends=True)
                 if (not layout.search(line) and not re.search(r"(文献|参考|示例|旧值|旧长度|原方案).*\d", line))
                 or _confirmed_layout(line.strip(), rows)]
        return {**ir2, "design_document": "".join(lines)}
    ready_ids = {id(p) for p in ready}
    if not ready:
        raise ValueError("暂无可用于建模的参数，请在方案审阅中确认取值。")
    lines = [
        f"设备类型 {ir2.get('device_type') or '未指定'}",
        "建模仅使用下列已确定的参数，缺少必需尺寸时请停止。",
    ]
    # Keep non-numerical layout constraints when a draft mixes cases with active inputs.
    # Drop any lines about excluded fields, tables and the degraded retrieval appendix.
    excluded = {p["name"] for p in rows if id(p) not in ready_ids and p.get("name")}
    for raw in narrative.splitlines():
        line = raw.strip()
        if line.startswith(("## 检索摘录", "## 修订记录")):
            break
        if any(c.isnumeric() for c in line):
            if _confirmed_layout(line, rows) and not any(n in line for n in excluded):
                lines.append(line)
                continue
            line = _layout_prefix(line, excluded)
        if (
            line
            and not line.startswith(("#", ">", "|", "`"))
            and not any(c.isnumeric() for c in line)
            and not any(n in line for n in excluded)
            and not any(
                word in line
                for word in ("文献", "参考", "估算", "待确认", "推断", "案例")
            )
        ):
            lines.append(line)
    lines += [f"- {p['name']} = {p['value']} {p.get('unit', '')}" for p in ready]
    ready = [
        dict(p, derivation="本版人工确认值") if state(p) == "confirmed" else p
        for p in ready
    ]
    return {
        **ir2,
        "design_document": "\n".join(lines),
        "parameters": ready,
        "parameter_reviews": [],
    }
