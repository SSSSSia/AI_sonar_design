"""Do not turn an inferred value, a bound or a missing unit into a design input."""

import re

from solver import formulas, units


_LENGTH = re.compile(r"长度|总长|段长|弦长|翼展|翼厚|半径|直径|外径|内径|宽度|高度|壁厚|厚度|深度|间距|距离|"
                     r"length|radius|diameter|width|height|thickness|depth|spacing", re.I)
_FREQUENCY = re.compile(r"频率|频段|带宽|frequency|bandwidth", re.I)
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?")
_COUNT = re.compile(r"([1-9]\d{0,14})(?:\.0+)?\s*(?:个|只|枚)?\s*(?:(?:水听器|换能器)?阵元)?")
_UNCERTAIN = re.compile(r"禁止|不得|不采用|不用|不要|不选|不应|不允许|排除|严禁|不使用|"
                        r"不适用|不建议|不超过|不得少于|至少|最多|上限|下限|大于|小于|最大|最小|"
                        r"约|左右|[<>≤≥≈~～]|(?:\bnot\b|\bnever\b|\bavoid\b)", re.I)


def restricted(text: str, start: int, end: int) -> bool:
    """Keep local negation visible even if a model quotes only the measurement."""
    left = re.split(r"[\n。；;,，!?！？]", text[:start])[-1]
    right = re.split(r"[\n。；;,，!?！？]", text[end:])[0]
    return bool(_UNCERTAIN.search(left + text[start:end]) or
                re.match(r"\s*(?:禁止|不得|不适用|不可|不允许|不采用|不使用|除外|以上|以下|左右|至|[-～~±–—])", right))


def _expected(name: str) -> str | None:
    key = formulas.parameter_key(name)
    for spec in formulas.REGISTRY.values():
        if key in spec.symbols:
            return units.unit_kind(spec.symbol_unit(key)) or "count"
    if _FREQUENCY.search(name):
        return "frequency"
    if _LENGTH.search(name):
        return "length"
    return None


def input_issue(row: dict) -> str:
    """Validate numeric inputs at the agent boundary, keeping legacy scalar math APIs intact."""
    name = str(row.get("dimension") or row.get("name") or "").strip()
    kind = _expected(name)
    value = str(row.get("value", "")).strip()
    if not kind:
        return ""
    if _UNCERTAIN.search(value):
        return "含否定、约数或边界条件，请填写实际采用值"
    if kind == "count":
        return "" if (_COUNT.fullmatch(value) and (row.get("unit") or "-") in
                      ("-", "—", "个", "只", "枚", "阵元", "无量纲")) else "请填写确定的正整数"
    if not _NUMBER.match(value):
        return "请填写单个数值及单位"
    try:
        quantity = units.parameter_quantity(row)
    except units.UnresolvableQuantity:
        return "数值或单位无法识别"
    if quantity.kind != kind:
        return "请补全或校对单位"
    if kind != "level" and quantity.value <= 0:
        return "请填写正值"
    return ""


_GLOBAL_LENGTH = re.compile(
    r"(?:^|[，,。；;\n])\s*(?:(?:以下|所有|全部)?(?:尺寸|长度|尺寸参数)?)"
    r"(?:全部|统一|均|都)?以\s*(mm|cm|dm|m|毫米|厘米|分米|米)\s*为单位(?=[。；;，,：:\n]|$)", re.I)
_DIMENSION_SUFFIX = re.compile(r"外半径|内半径|半径|直径|长度|宽度|高度|厚度|段长|翼厚|翼展|弦长")


def _shared_length(row: dict, source: str) -> dict | None:
    """Accept bare dimensions only after one unambiguous, explicit unit declaration."""
    name = row["dimension"].strip()
    if _expected(name) != "length":
        return None
    declarations = list(_GLOBAL_LENGTH.finditer(source))
    if len(declarations) != 1 or re.search(r"单位改|改用|另以|单位\s*[:：]|除外", source):
        return None
    declaration = declarations[0]
    unit = units.canonical_unit(declaration[1])
    raw = str(row["value"]).strip()
    num = _NUMBER.match(raw)
    if not num or units.canonical_unit(raw[num.end():].strip() or unit) != unit:
        return None
    tail = source[declaration.end():]
    # For a coordinated list like “拖曳环外半径 40、内半径 25、宽度 15”
    # only inherit a noun actually present at the head of that same list.
    for group in re.split(r"[，,。；;：:\n]", tail):
        parts = group.strip().split("、")
        head = re.fullmatch(r"([\u4e00-\u9fff]+?)(?:" + _DIMENSION_SUFFIX.pattern +
                            r")\s*\d+(?:\.\d+)?", parts[0].strip())
        for i, part in enumerate(parts):
            item = part.strip()
            if i and head and name.startswith(head[1]) and not _UNCERTAIN.search(head[1]):
                if item.startswith(name[len(head[1]):]):
                    item = head[1] + item
            if re.fullmatch(re.escape(name) + r"\s*(?:为|取|=|设为)?\s*" + re.escape(num[0]), item):
                return {**row, "value": f"{num[0]} {unit}"}
    return None


def _grounded(row: dict, source: str) -> bool:
    name = row["dimension"].strip()
    value = str(row["value"]).strip()
    if name == "原始需求":
        return value == source.strip()
    kind = _expected(name)
    # Non-numeric design descriptions do not enter the formula evaluator.
    if not kind and not _NUMBER.search(value):
        return True
    key = formulas.parameter_key(name)
    aliases = {name, *(alias for alias, symbol in formulas.SYMBOL_ALIASES.items() if symbol == key)}
    names = "|".join(map(re.escape, sorted(aliases, key=len, reverse=True)))
    prefix = rf"(?:{names})\s*(?:(?:设置为|设为|取值为|取|采用|要求|为|是|is|[:：=])\s*)?"
    if kind == "count":
        n = _COUNT.fullmatch(value)[1]
        expr = rf"(?:{prefix}{n}(?:\.0+)?(?!\.\d|[\da-zA-Z])|(?<![.\d]){n}\s*(?:个|只|枚)?\s*(?:水听器|换能器)?阵元)"
    else:
        literal = r"\s*".join(re.escape(v) for v in value.split())
        if kind:
            num = _NUMBER.match(value)
            unit = value[num.end():].strip()
            unit_options = {unit, units.canonical_unit(unit)}
            literal = re.escape(num[0]) + r"\s*(?:" + "|".join(map(re.escape, unit_options)) + ")"
        expr = prefix + literal + r"(?![\da-zA-Z/²³]|\.\d)"
    return any(not restricted(source, m.start(), m.end()) for m in re.finditer(expr, source, re.I))


def checked_objectives(rows: list[dict], source: str | None = None) -> tuple[list[dict], list[str]]:
    """Only model outputs need textual grounding. Manual entries still require unambiguous units."""
    checked, pending = [], []
    for row in rows:
        if row.get("explicit") is True:
            shared = _shared_length(row, source) if source else None
            if shared:
                row = shared
            reason = input_issue(row)
            if not reason and source is not None and not shared and not _grounded(row, source):
                reason = "未在需求原文核对到相同的明确取值"
            if reason:
                pending.append(f"{row['dimension']}待核对：{reason}")
                row = {**row, "explicit": False}
        checked.append(row)
    return checked, pending
