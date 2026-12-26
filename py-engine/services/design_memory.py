"""An approved project reference can guide retrieval, never supply a design value."""
from collections import Counter
from decimal import Decimal
import math
import re

from observability import agent_trace
from ir_contract import validate_ir
from solver import formulas, units

_KEYS = {
    "spacing": ("阵元间距", "d", {"mm", "cm", "m"}),
    "count": ("阵元数", "n", {"-"}),
    "speed": ("声速", "c", {"m/s"}),
    "hull_length": ("主体耐压段长度", "主体耐压段长度", {"mm", "cm", "m"}),
    "hull_radius": ("主体半径", "主体半径", {"mm", "cm", "m"}),
}


def _refs(snapshot: dict) -> list[dict]:
    refs = snapshot.get("memory_refs") or []
    seen = set()
    for item in refs:
        key = item["key"]
        if key not in _KEYS or key in seen:
            raise ValueError("未知或重复的项目记忆")
        seen.add(key)
        name, _, allowed = _KEYS[key]
        v = item["value"]
        if (item["name"] != name or item["unit"] not in allowed or not isinstance(v, str)
                or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", v) or float(v) <= 0
                or (key == "count" and "." in v)):
            raise ValueError("项目记忆名称、单位或数值异常")
        if key.startswith("hull_") and "拖鱼" not in item.get("conditions", {}).get("device_type", ""):
            raise ValueError("主体尺寸记忆需要已审批的拖鱼来源")
    return refs


# Only compare exact, explicit inputs. Ambiguous ranges, inferences and absent units
# cannot establish that the old operating conditions still apply.
_CONDITIONS = {
    "frequency_hz": ({"工作频率", "中心频率", "频率", "frequency", "working_frequency", "center_frequency"},
                     {"hz": 0, "khz": 3, "mhz": 6}),
    "sound_speed_mps": ({"声速", "sound_speed"}, {"m/s": 0}),
    "depth_m": ({"工作深度", "设计深度", "working_depth", "design_depth"}, {"m": 0, "cm": -2, "mm": -3}),
}


def _condition_value(row: dict, shifts: dict) -> str | None:
    if (row.get("source_ref") not in {"IR1.objectives", "E1/manual", "E1/geometry"}
            or row.get("explicit", True) is not True or row.get("source_type") != "estimated"):
        return None
    raw = str(row.get("value", "")).strip()
    unit = str(row.get("unit", "")).strip().lower()
    if unit not in shifts or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", raw):
        return None
    digits = Decimal(raw).as_tuple()
    x = Decimal((digits.sign, digits.digits, digits.exponent + shifts[unit]))
    if x <= 0:
        return None
    value = format(x, "f")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value if re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", value) else None


def _scope_check(ref: dict, ir2: dict) -> dict:
    previous = ref["conditions"]
    observed = {}
    device = str(ir2.get("device_type") or "").strip()
    if (re.fullmatch(r"[\w ./·()（）-]{1,64}", device) and any(c.isalnum() for c in device)):
        observed["device_type"] = device
    ids = Counter(row['id'] for row in ir2['parameters'] if row.get('id'))
    missing = []
    for field, (aliases, shifts) in _CONDITIONS.items():
        if field == "sound_speed_mps" and ref["key"] == "speed":
            continue
        def matches(row):
            return row["name"].strip().lower() in aliases
        rows = [p for p in ir2["parameters"] if matches(p)]
        pending = any(matches(p) for p in ir2.get("parameter_reviews", []))
        unique = len(rows) == 1 and ids[rows[0].get('id')] <= 1
        raw = _condition_value(rows[0], shifts) if unique and not pending else None
        if raw:
            observed[field] = raw
        elif rows or pending:
            missing.append(field)
    # A condition supplied on only one side also blocks the shortcut.
    required = {"device_type", *previous, *observed}
    if ref["key"] in {"spacing", "count"}:
        required.add("frequency_hz")
    # Device name alone does not establish pressure hull applicability.
    # Missing depth never hides a reference, it only disables the shortcut.
    if ref["key"] in {"hull_length", "hull_radius", "speed"}:
        required.add("depth_m")
    changed = []
    for key in sorted(required):
        if key not in previous or key not in observed:
            if key not in missing:
                missing.append(key)
        elif key == "device_type":
            if previous[key].casefold() != observed[key].casefold():
                changed.append(key)
        elif Decimal(previous[key]) != Decimal(observed[key]):
            changed.append(key)
    state = "changed" if changed else "unknown" if missing else "matched"
    return dict(state=state, observed=observed, changed=changed, missing=missing)


def lookup_focus(ir0: dict, plan: dict | None = None) -> str:
    # Do not spend a query on an incompatible device or an explicit current input.
    plan = plan or {}
    explicit = {formulas.parameter_key(row["dimension"]) for row in plan.get("objectives", [])
                if row.get("explicit") is True and row.get("value") not in (None, "")}
    device = str(plan.get("device_type") or "").strip().casefold()
    names = []
    for ref in _refs(ir0):
        old_device = ref.get("conditions", {}).get("device_type", "").casefold()
        name, symbol, _ = _KEYS[ref["key"]]
        if symbol in explicit or (old_device and device and old_device != device):
            continue
        if ref["key"].startswith("hull_") and "拖鱼" not in device:
            continue
        names.append(name)
    if not names:
        return ""
    # 可加入本次明示的单一工况，不能把历史条件作为新任务的查询约束。
    targets = []
    for field, (aliases, shifts) in _CONDITIONS.items():
        rows = [row for row in plan.get("objectives", [])
                if row["dimension"].strip().lower() in aliases and row.get("explicit") is True]
        if len(rows) != 1:
            continue
        hit = re.fullmatch(r"\s*([0-9]{1,16}(?:\.[0-9]{1,16})?)\s*([A-Za-z/]{1,4})\s*",
                           str(rows[0].get("value") or ""))
        if hit and hit[2].lower() in shifts and Decimal(hit[1]) > 0:
            label = {"frequency_hz": "频率", "sound_speed_mps": "声速", "depth_m": "深度"}[field]
            targets.append(f"{label} {hit[1]} {hit[2]}")
    return " ".join(["、".join(names) + "的适用条件与设计依据", *targets])


def record_selection(ir0: dict, ir1: dict) -> dict:
    refs = _refs(ir0)
    if not refs:
        return ir1
    validate_ir("IR0", {k: v for k, v in ir0.items() if k != "_user_revision"})
    return validate_ir("IR1", {**ir1, "memory_refs": refs})


def _symbol(row: dict) -> str:
    return formulas.parameter_key(row["name"])


def _review(ref: dict, ir2: dict) -> dict:
    if "conditions" in ref:
        ref = {**ref, "scope_check": _scope_check(ref, ir2)}
    symbol = _KEYS[ref["key"]][1]
    rows = [r for r in ir2["parameters"] if _symbol(r) == symbol]
    if len(rows) > 1 or any(_symbol(r) == symbol for r in ir2.get("parameter_reviews", [])):
        return {**ref, "status": "pending"}
    # No temperature, salinity or medium in today's condition contract. A previous
    # sound speed can be compared but must never be offered as a reusable default.
    allow_suggestion = ref["key"] != "speed" and ref.get("scope_check", {}).get("state") == "matched"
    if not rows:
        return {**ref, "status": "suggest" if allow_suggestion else "pending"}
    row = rows[0]
    current = {k: "" if row.get(k) is None else str(row[k])
               for k in ("name", "value", "unit", "source_ref")}
    if row.get("value") is None or not current["value"].strip():
        status = "pending"
    elif current["source_ref"] in {"IR1.objectives", "E1/manual", "E1/geometry"}:
        status = "current"
    elif row["source_type"] in ("case", "formula", "standard"):
        try:
            new, old = units.parameter_quantity(row), units.parameter_quantity(ref)
            converted = units.convert(old.value, old.unit, new.unit)
            status = "matches" if math.isclose(new.value, converted) else "different"
        except units.UnresolvableQuantity:
            status = "pending"
    else:
        status = "suggest" if allow_suggestion else "pending"
    return {**ref, "status": status, "current": current}


@agent_trace.traced("memory.compare")
def compare(ir1: dict, ir2: dict) -> dict:
    refs = _refs(ir1)
    if not refs:
        return ir2
    items = [_review(r, ir2) for r in refs]
    agent_trace.counts(references=len(items), pending=sum(i["status"] == "pending" for i in items),
                       suggestions=sum(i["status"] == "suggest" for i in items))
    return validate_ir("IR2", {**ir2, "memory_review": items})


def refresh_review(ir2: dict) -> dict:
    """Re-evaluate the session's own references after a CAD edit. Never reload live memory."""
    old = ir2.get("memory_review")
    if not old:
        return ir2
    refs = [{k: v for k, v in item.items() if k not in ("current", "status", "scope_check")} for item in old]
    return compare({"memory_refs": refs}, ir2)
