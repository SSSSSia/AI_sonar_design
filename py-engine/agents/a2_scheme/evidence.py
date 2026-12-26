"""核对 A2 提取值，按参数别名归组，分离可采用值和需审阅的候选。"""

from __future__ import annotations

import math
import re
from typing import Any

from solver import formulas, units
from solver.parameter_policy import state


def key(name: str) -> str:
    return formulas.parameter_key(name)


_BARE_SIZE = {"长", "宽", "高", "厚", "长度", "宽度", "高度", "厚度", "半径", "直径", "内径", "外径", "壁厚", "总长"}
_PART = r"[\u4e00-\u9fff]{2,14}"
_SIZE = r"(?P<value>\d{1,7}(?:\.\d{1,6})?)[ \t]*(?P<unit>mm|cm|m|毫米|厘米|米)"
_SECTION = re.compile(r"^#{2,6}\s+(?:\d+[.、]\s*)?(" + _PART + r")(?:\s*[（(][a-zA-Z -]+[)）])?$")
_FIELD = re.compile(r"^[-*]\s*(长度|宽度|高度|厚度|半径|直径|内径|外径|壁厚)\s*[:：]\s*" + _SIZE + "$")
_EXAMPLE = re.compile(r"(?:^|[。；])\s*以(" + _PART + r")为例[：:]([^。；\n]+)")
_INLINE = re.compile(r"(" + _PART + r")(长|宽|高|厚)度?\s*[:：]?\s*" + _SIZE + "$")
_LIMIT = re.compile(r"最大|最小|允许|约|上限|下限|至少|最多|不超过|不适用|不得|禁止|建议|改装")


def _section_values(text: str):
    # 限于紧随部件标题的连续尺寸列表。遇其他层级、说明文字、代码即结束。
    header, lines = None, []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        section = _SECTION.fullmatch(stripped)
        if section:
            header, lines = section[1], [line]
        elif header and (field := _FIELD.fullmatch(stripped)):
            lines.append(line)
            yield header, field[1], field, "".join(lines).strip()
        else:
            header = None


def _example_values(text: str, device: str, brief: str):
    for example in _EXAMPLE.finditer(text):
        subject = example[1]
        if not subject.endswith(device) or (subject != device and subject not in brief):
            continue
        if _LIMIT.search(subject) or re.search(r"不适用|禁止|不得|改装", example[0]):
            continue
        for token in re.split(r"[，、,]", example[2]):
            if field := _INLINE.fullmatch(token.strip()):
                yield field[1], field[2] + "度", field, example[0].strip()


def scoped_dimensions(ir1: dict, documents: list[dict]) -> list[dict]:
    """只补当前缺项。范围证据和数值证据均须在送入模型的同文档原文中。"""
    device = str(ir1.get("device_type") or "").strip()
    if len(device) < 2 or device in {"未知", "待定", "其他"}:
        return []
    brief = "\n".join(str(n.get("quote", "")) for n in ir1.get("brief_notes", []))
    missing = [str(q).replace("的", "") for q in ir1.get("missing_items", [])]
    locked = {str(o.get("dimension", "")).replace("的", "") for o in ir1.get("objectives", [])
              if o.get("explicit", True) and o.get("value") is not None}
    docs = [r for r in documents if not r.get("snippet_truncated") and r.get("kind", "doc") == "doc"
            and r.get("doc_id") and r.get("location")]
    titles = {}
    for row in docs:
        for title in re.findall(r"^# [ \t]*([^\r\n]+)", row["snippet"], re.M):
            titles.setdefault((row.get("kb_id"), row["doc_id"]), set()).add(title.strip())
    out = []
    for row in docs:
        text = row["snippet"]
        if "```" in text or "~~~" in text:
            continue
        pairs = list(_example_values(text, device, brief))
        names = titles.get((row.get("kb_id"), row["doc_id"]), set())
        if len(names) == 1 and re.match(re.escape(device) + r"(?:\s|$)", next(iter(names))):
            pairs.extend(_section_values(text))
        for part, field, match, quote in pairs:
            name = part + field
            if name in locked or _LIMIT.search(part) or float(match["value"]) <= 0:
                continue
            if not any(re.fullmatch(re.escape(part) + r"(?:(?:长度|宽度|高度|厚度|半径|直径|内径|外径|壁厚)[和、及与])*"
                                    + re.escape(field) + r"(?:[和、及与].*)?", q) for q in missing):
                continue
            ref = f"{row['doc_id']}#{row['location']}"
            out.append(dict(name=name, value=match["value"], unit=match["unit"], source_type="case",
                            source_ref=ref, derivation="文献候选，需核对适用条件：" + quote,
                            confidence="medium", unverified=False, evidence_ref=ref, quote=quote))
    return out


def _binding(item: dict) -> re.Pattern | None:
    """只接受紧邻的名称和单值，避免跨过另一个物理量或把上限当取值。"""
    name = str(item["name"]).strip()
    raw = str(item["value"]).strip()
    number = re.fullmatch(r"([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([^\d\s]*)", raw)
    if not name or not number or name in _BARE_SIZE:
        return None
    value, suffix = number.groups()
    unit = str(item.get("unit") or "").strip()
    if unit in ("-", "—", "无量纲", "无"):
        unit = ""
    if suffix and unit and units.canonical_unit(suffix) != units.canonical_unit(unit):
        return None
    unit = suffix or unit
    symbol = key(name)
    for spec in formulas.REGISTRY.values():
        if symbol in spec.symbols:
            if spec.symbol_unit(symbol) and not unit:
                return None
            try:
                units.parameter_value(item, spec.symbol_unit(symbol))
            except units.UnresolvableQuantity:
                return None
            break
    value_pattern = re.escape(value)
    if isinstance(item["value"], int) or (isinstance(item["value"], float) and value.endswith(".0")):
        value_pattern = re.escape(str(int(item["value"]))) + r"(?:\.0+)?"
    # 无单位时不得把“20 mm”的 20 当成裸数后按公式单位 m 代入。
    guard = "" if unit else r"(?!\s*(?:[a-z%°]|厘米|毫米|米|分贝|节))"
    return re.compile(
        r"(?<!最大)(?<!最小)(?<!允许)(?<!上限)(?<!下限)" + re.escape(name) + r"\s*(?:(?:设置为|设为|采用|取值为|取|为|等于|是|is|[:：=])\s*)?"
        + value_pattern + (r"\s*" + re.escape(unit) if unit else "")
        + r"(?![\da-z/]|\.\d|\s*(?:[-~～至±–—]|\bto\b|以上|以下))" + guard,
        re.I,
    )


def _in_quote(binding: re.Pattern, snippet: str, quote: str) -> bool:
    """在原片段上保留单位、范围检查，同时只接受同一引文范围内的匹配。"""
    from solver.requirements import restricted
    start = snippet.find(quote) if quote else 0
    while start >= 0:
        for match in binding.finditer(snippet, start):
            if quote and match.end() > start + len(quote):
                break
            if not restricted(snippet, match.start(), match.end()):
                return True
        if not quote:
            break
        start = snippet.find(quote, start + 1)
    return False


def _evidence(item: dict, contexts: list[dict]) -> tuple[bool, str, str]:
    """只保留能在检索片段中回切的引文。出处可定位不等于值已核实。"""
    ref = str(item.get("source_ref") or "").strip().strip("[]")
    quote = str(item.get("quote") or "").strip()
    binding = _binding(item)
    matches: dict[str, str] = {}
    located = ""
    for context in contexts:
        doc, loc = context.get("doc_id"), context.get("location")
        if not doc or not loc or doc in ("?", "knowledge-base", "kb-graph") or loc in ("?", "unknown"):
            continue
        if context.get("kind") == "graph":
            continue
        source = f"{doc}#{loc}"
        if ref and source != ref:
            continue
        snippet = context.get("snippet") or ""
        if quote and quote not in snippet:
            continue
        if ref:
            located = quote or snippet
        # 回到原文匹配，避免截掉单位、区间上界等限定词的局部引文通过。
        if binding and _in_quote(binding, snippet, quote):
            matches[source] = quote or snippet
    if len(matches) == 1:
        source, text = next(iter(matches.items()))
        return True, source, text
    return False, ref if located else "", located


def candidate(item: dict, contexts: list[dict]) -> dict[str, Any]:
    retrieved = item.get("source") == "retrieved"
    verified, ref, quote = _evidence(item, contexts) if retrieved else (False, "", "")
    rationale = str(item.get("rationale") or "").strip()
    return {
        "name": str(item["name"]).strip(), "value": item["value"],
        "unit": str(item.get("unit") or "-").strip() or "-",
        "source_type": "case" if verified else "estimated",
        "source_ref": ref if verified else "A2/llm-proposal",
        "derivation": ("文献候选，需核对适用条件：" + quote if verified else
                       "模型估算，待人工确认：" + rationale),
        "confidence": "medium",
        # 仅用于组内核对和审阅清单，不写入 IR2.parameters。
        "unverified": retrieved and not verified, "evidence_ref": ref, "quote": quote,
    }


def _equivalent(a: dict, b: dict) -> bool:
    try:
        left, right = units.parameter_quantity(a), units.parameter_quantity(b)
        return math.isclose(left.value, units.convert(right.value, right.unit, left.unit))
    except units.UnresolvableQuantity:
        return str(a["value"]) == str(b["value"]) and a.get("unit") == b.get("unit")


def _count_objective(row: dict) -> dict:
    """首个 IR 仍保留原始措辞，仅将确指阵元个数的完整短语送入数值求解。"""
    if (not row.get("explicit", True) or key(row["dimension"]) != "n"
            or str(row.get("unit") or "").strip() not in ("", "-", "个", "只", "枚")):
        return row
    match = re.fullmatch(r"\s*([1-9][0-9]{0,14})\s*(?:个|只|枚)?\s*(?:水听器|换能器)?阵元\s*",
                         str(row["value"]))
    if not match:
        return row
    return {**row, "dimension": "阵元数", "value": f"{match[1]} 个"}


def objectives(items: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    """同一物理量的两条显式要求冲突时，必须由设计者在需求页消歧。"""
    groups: dict[str, list[dict]] = {}
    for row in items:
        if (row.get("value") is not None and str(row.get("value")).strip()
                and str(row.get("dimension") or "").strip()):
            groups.setdefault(key(row["dimension"]), []).append(row)
    selected, reviews = {}, []
    for symbol, rows in groups.items():
        locked = [r for r in rows if r.get("explicit", True)]
        comparable = [_count_objective(r) for r in locked]
        if not locked or all(_equivalent(comparable[0], row) for row in comparable[1:]):
            selected[symbol] = (comparable or rows)[0]
            continue
        reviews.append({
            "name": locked[0]["dimension"], "reason": "conflict",
            "candidates": [{"name": row["dimension"], "value": str(row["value"]),
                            "unit": row.get("unit") or "-", "source_ref": "IR1.objectives", "quote": ""}
                           for row in locked],
        })
    return selected, reviews


def resolve(selected: dict[str, dict], candidates: list[dict]) -> tuple[list[dict], list[dict]]:
    """显式要求优先于案例，已核案例优先于推断。同级不同值不按提取次序取舍。"""
    groups: dict[str, list[dict]] = {}
    for row in candidates:
        groups.setdefault(key(row["name"]), []).append(row)

    adopted, reviews = [], []
    for symbol, rows in groups.items():
        objective = selected.get(symbol)
        if objective and objective.get("explicit", True):
            continue
        cases = [row for row in rows if row["source_type"] == "case"]
        pending = [row for row in rows if row["unverified"]]
        if objective and not cases and not pending:
            continue
        selected.pop(symbol, None)
        choices = sorted(cases or pending or rows,
                         key=lambda r: (r["name"], r["evidence_ref"], r["unit"], str(r["value"])))
        first = choices[0]
        unverified = bool(pending and not cases)
        if not unverified and all(_equivalent(first, other) for other in choices[1:]):
            adopted.append(first)
            continue
        reviews.append({
            "name": first["name"], "reason": "unverified" if unverified else "conflict",
            "candidates": [
                {"name": row["name"], "value": str(row["value"]), "unit": row["unit"],
                 "source_ref": row["evidence_ref"] or ("" if unverified else row["source_ref"]),
                 "quote": row["quote"]}
                for row in choices
            ],
        })
        if unverified:
            # 保留原有估算项的位置供审阅，禁止把未核提取值作为数值输入。
            detail = ("缺少设计条件，请明确取值后重新生成方案" if all(state(r) == "missing" for r in choices)
                      else "文献候选值尚未核实，待人工确认")
            adopted.append({**first, "value": None, "derivation": detail})
    return adopted, reviews
