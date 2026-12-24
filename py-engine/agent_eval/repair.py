"""Single extra attempt on each failed STEP. Model sees the same error taxonomy on both versions."""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

from cad_engine import validators
from cad_engine.reference import strip_markdown
from . import cad, live, report


def retry_messages(case, before, generation, reason):
    """Replay A3.run up to the second request without using any storage service."""
    agent = cad._agent_class(before)
    scope = agent.run.__globals__
    scope["strip_markdown"] = strip_markdown
    scope["sandbox"] = SimpleNamespace(run_in_subprocess=lambda *_:dict(ok=False, error=reason))
    cache = SimpleNamespace(codegen_cache_key=lambda *a, **kw:"offline", get_json=lambda *_:None)
    modules = {"storage":SimpleNamespace(cache=cache), "llm.adapter":SimpleNamespace(
        active_provider=lambda: SimpleNamespace(base_url="", model="offline"))}
    with patch.dict(sys.modules, modules), patch.object(cad, "_FAILED_SCRIPT", generation["answer"]):
        first, second = cad._capture(agent, cad.frozen_cases()[case], "")
    if generation["messages"] != first.messages:
        raise RuntimeError("首轮消息不同，请检查版本")
    return second.messages


def run():
    root = live.OUT
    initial = report.read(root / "result.json")
    report.audit(initial)
    if report.read(root / "run.json") != live.fingerprint():
        raise ValueError("首轮模型或输入已变")
    attempted, outcomes = [], []
    for case, side in live.jobs():
        if case not in cad.frozen_cases():
            continue
        first = initial["outputs"][side][case]
        if first["geometry"]["ok"]:
            continue
        raw = root / f"{case}-{side}.json"
        if live.sha(raw.read_bytes()) != first["raw_sha256"]:
            raise ValueError("首轮记录变动")
        reason = first["geometry"]["error"]
        original = report.read(raw)["calls"][0]
        messages = retry_messages(case, side=="before", original, reason)
        attempted.append((case, side, reason, messages, root/f"repair-{case}-{side}.json"))
    if any(not j[-1].exists() for j in attempted):
        with live.serve() as client:
            for case, side, _, messages, path in attempted:
                if path.exists():
                    continue
                print("首修", case, side, flush=True)
                model = live.Local(client, task=True)
                model.chat(messages, max_tokens=live.LIMITS["cad"])
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(model.calls[0], ensure_ascii=False), "utf8")
                tmp.replace(path)
    for case, side, reason, messages, path in attempted:
        call = report.read(path)
        if call["messages"] != messages or call["error"] or call["input"] + call["max_tokens"] > live.OPTIONS["num_ctx"]:
            raise ValueError("修复输入不可比")
        checked = validators.auto_fix_patterns(strip_markdown(call["answer"]))
        geometry = report._cad({"answer":checked}, initial["spec"][case]["bbox"])
        row = dict(case=case, side=side, initial_error=reason, geometry=geometry,
                   unchanged=checked == strip_markdown(report.read(root/f"{case}-{side}.json")["calls"][0]["answer"]),
                   input=call["input"], output=call["output"], reason=call["reason"],
                   raw_sha256=live.sha(path.read_bytes()))
        outcomes.append(row)
        print(row, flush=True)
    path = root / "repairs.json"
    report.save_once(path, outcomes)
