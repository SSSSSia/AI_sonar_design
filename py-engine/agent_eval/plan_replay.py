"""Paired A2 replay against the archived A1 evidence. No new retrieval or CAD calls."""
from __future__ import annotations

import json
import os
from pathlib import Path

from agents.a2_scheme.agent import A2Agent
from . import live, report, replay
from .metrics import regression


def _save_once(path, data):
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path.exists():
        if path.read_text("utf8") != text:
            raise ValueError(f"禁止覆盖 {path.name}，请使用新目录")
        return
    temp = path.with_suffix(".tmp")
    temp.write_text(text, encoding="utf8")
    temp.replace(path)


def main():
    os.environ["SONAR_CONTEXT_TOKENS"] = "32768"
    os.environ.pop("SONAR_TOKENIZER_JSON", None)
    root = live.OUT
    original = live.ROOT / "output/agent-paired"
    if root == original.resolve():
        raise ValueError("请用 --run agent-paired-版本名，不能复用原始目录")
    base = report.read(report.ARCHIVE)
    report.audit(base)
    run = live.fingerprint()
    for k in ("revision","inputs","model","digest","options","limits"):
        if run[k] != base["run"][k]:
            raise ValueError(f"与原运行条件不同 {k}")
    names = list(live.dataset())
    run["mode"] = "A1 frozen, A2 live"
    run["files"].update({path:live.sha((live.ROOT/path).read_bytes()) for path in
                         ("contracts/ir/ir2.schema.json","py-engine/agent_eval/plan_replay.py",
                          "py-engine/agent_eval/report.py","py-engine/agent_eval/metrics.py",
                          "py-engine/agent_eval/judge.py","py-engine/agent_eval/replay.py")})
    prev = {k:base["outputs"]["after"][k] for k in names}
    previous = {}
    for k in names:
        raw = (original / f"{k}-after.json").read_bytes()
        if live.sha(raw) != prev[k]["raw_sha256"]:
            raise ValueError(f"历史输入变动 {k}")
        previous[k] = json.loads(raw)
    run["fixed"] = {k:prev[k]["raw_sha256"] for k in names}
    root.mkdir(parents=True,exist_ok=True)
    _save_once(root / "run.json",run)
    missing = [k for k in names if not (root/f"{k}-after.json").exists()]
    if missing:
        with live.serve() as client:
            for k in missing:
                print("复用 A1，实测 A2", k, flush=True)
                item = previous[k]
                model = live.Local(client)
                model.calls.append(item["calls"][0])
                result = A2Agent(model).run(item["ir1"])
                if any(call["error"] for call in model.calls):
                    raise RuntimeError("模型请求失败")
                _save_once(root/f"{k}-after.json",dict(item,calls=model.calls,ir2=result))
    result = summarize(root,base,previous,run,prev)
    _save_once(root / "result.json", result)
    report.show(result)
    losses = regression({"spec":result["spec"],"outputs":{"after":prev}},result)
    if losses:
        raise SystemExit("已记录退化，请复核 " + "、".join(losses))


def summarize(root,base,previous,run,prev):
    spec = {k:base["spec"][k] for k in prev}
    outputs = {"before":prev,"after":{}}
    for name in prev:
        path = root/f"{name}-after.json"
        data = report.read(path)
        if (any(data[k] != previous[name][k] for k in ("case","version","ir1","queries"))
                or data["calls"][0] != previous[name]["calls"][0]):
            raise ValueError("A1 输入不一致")
        clean = report.plan_record(data, path, spec[name])
        reviews = data["ir2"].get("parameter_reviews", [])
        clean.update(conflict_reviews=sum(r["reason"]=="conflict" for r in reviews),
                     formula_reviews=sum(r["is_formula_input"] for r in reviews))
        outputs["after"][name] = clean
    data = dict(spec=spec,briefs=base["briefs"],run=run,outputs=outputs,controlled=replay.run())
    data["scores"] = report.evaluate(dict(spec=spec,outputs=outputs))
    for name in prev:
        if data["scores"]["before"][name] != base["scores"]["after"][name]:
            raise ValueError("旧版复算不一致")
    report.audit(data)
    return data
