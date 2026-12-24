"""Business criteria independent of model, database and evaluation framework."""
from __future__ import annotations

import math
import re
import unicodedata

_SCALE = {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "m": 1000, "米": 1000}
_COUNT = {"个", "只", "枚", "件", "阵元", "个水听器阵元", "个阵元", "个水听器"}


def _text(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s))).lower()


def _name(s):
    return re.sub(r"[\[(](?:mm|m|cm|毫米|米|厘米|个)[\])]$", "", _text(s))


def quantity(row, unit):
    """Return mm or a dimensionless count. Never pick a number out of a range."""
    m = re.fullmatch(r"([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?)([a-z\u4e00-\u9fff]*)",
                     _text(row.get("value")))
    if m is None:
        return None
    value, suffix = float(m[1]), m[2]
    declared = _text(row.get("unit") or "")
    if declared == "-":
        declared = ""
    if not math.isfinite(value):
        return None
    if unit == "个":
        return value if all(not u or u in _COUNT for u in (suffix, declared)) else None
    if unit != "mm" or (suffix and declared and _SCALE.get(suffix) != _SCALE.get(declared)):
        return None
    factor = _SCALE.get(suffix or declared)
    return value * factor if factor else None


def fields(params, expected, aliases):
    checks = {}
    for key, (value, unit) in expected.items():
        names = {_name(x) for x in [key, *aliases.get(key, [])]}
        values = [quantity(row, unit) for row in params if _name(row["name"]) in names]
        state = "ok"
        if not values:
            state = "missing"
        elif len({v for v in values if v is not None}) > 1:
            state = "conflict"
        elif None in values:
            state = "unreadable"
        elif any(abs(v - value) > 1e-6 for v in values):
            state = "wrong"
        checks[key] = state
    return checks


def phrases(text, rules):
    # Keep evidence for each positive check without distributing model-written documents.
    return [m.group(0) if (m := re.search(pattern, text)) else None for pattern in rules]


def score(expected, output):
    if expected["stage"] == "A3":
        s = output["geometry"]
        metrics = {"step": s["ok"]}
        if expected["bbox"] is not None:
            metrics["bounds"] = s["ok"] and s["within_tolerance"] is True
    else:
        checks = fields(output["params"], expected["fields"], expected["aliases"])
        kept = sum(x == "ok" for x in checks.values())
        hits = sum(bool(txt and re.fullmatch(pattern, txt)) for pattern, txt in
                   zip(expected["rules"], output["phrases"], strict=True))
        metrics = dict(fields=kept, all_fields=kept == len(checks), conflicts=list(checks.values()).count("conflict"),
                       phrases=hits, all_phrases=hits == len(expected["rules"]),
                       document=output["generated"], queries=output["queries"])
    calls = output["calls"]
    return dict(metrics, model_calls=len(calls), tokens_in=sum(c["input"] for c in calls),
                tokens_out=sum(c["output"] for c in calls),
                truncated=sum(c["reason"] == "length" for c in calls))


def regression(reference, candidate):
    """Do not hide lost fields, evidence or previously successful CAD tasks in a mean."""
    lost = []
    if candidate["spec"] != reference["spec"]:
        raise ValueError("任务或计分口径已变，请单列新基线")
    for case, spec in reference["spec"].items():
        def passes(item):
            row = item["outputs"]["after"][case]
            marks = {k for k, val in score(spec, row).items() if val is True}
            if spec["stage"] != "A3":
                marks.update(k for k, state in fields(row["params"], spec["fields"], spec["aliases"]).items()
                             if state == "ok")
                marks.update(f"文字{i+1}" for i, text in enumerate(row["phrases"]) if text)
            if not any(c["reason"] == "length" for c in row["calls"]):
                marks.add("无截断")
            return marks
        lost.extend(f"{case}/{mark}" for mark in sorted(passes(reference) - passes(candidate)))
    return lost
