"""Build paired artifacts from saved calls, or re-score a sanitized archive without inference."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
import sys

from .metrics import fields, phrases, regression, score

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "docs" / "reviews" / "agent-eval-results.json"
SIDES = ("before", "after")


def read(path):
    return json.loads(path.read_text("utf8"))


def evaluate(payload):
    env = ROOT / "output" / "agent-eval-env"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        raise RuntimeError("缺少独立评分环境，请按 Agent业务效果评测.md 安装。")
    proc = subprocess.run(
        [str(python), "-B", "-X", "utf8", str(Path(__file__).with_name("judge.py"))],
        input=json.dumps(payload, allow_nan=False), stdout=subprocess.PIPE, check=True,
        encoding="utf-8", env=dict(os.environ, LOGFIRE_SEND_TO_LOGFIRE="false"))
    return json.loads(proc.stdout)


def audit(data):
    spec, rows = data["spec"], data["outputs"]
    if "repairs" in data:
        observed = {(r["case"], r["side"]) for r in data["repairs"]}
        failed = {(k, s) for s in SIDES for k, x in rows[s].items()
                  if "geometry" in x and not x["geometry"]["ok"]}
        if observed != failed or len(observed) != len(data["repairs"]):
            raise ValueError("首修记录有遗漏或重复")
        for item in data["repairs"]:
            before = rows[item["side"]][item["case"]]["geometry"]
            if item["initial_error"] != before["error"] or item["reason"] not in ("stop", "length"):
                raise ValueError("首修错误类别或停止状态异常")
    if len(data["controlled"]["rows"]) != 8 or not all(r["after"]["ok"] for r in data["controlled"]["rows"]):
        raise ValueError("受控回放出现退化，请检查 replay")
    required = 5 if data["run"].get("mode") == "A1 frozen, A2 live" else 8
    if len(spec) != required or sum(len(v.get("fields", {})) for v in spec.values()) != 27:
        raise ValueError("缺少业务任务或已修改输入，请单列协议")
    for side in SIDES:
        if rows[side].keys() != spec.keys():
            raise ValueError("缺少成对结果")
        for name, row in rows[side].items():
            if not row["calls"] or not all(c["input"] + c["max_tokens"] <= data["run"]["options"]["num_ctx"]
                                           for c in row["calls"]):
                raise ValueError(f"{name} {side} 缺调用记录或窗口不足")
            expected = ["cad"] if spec[name]["stage"] == "A3" else ["planning", "extract", "document"]
            phases = [c["phase"] for c in row["calls"]]
            if phases != expected and not (len(expected) == 3 and phases == expected[:2] and not row["generated"]):
                raise ValueError(f"{name} {side} 阶段错位")
            if any(c["reason"] not in ("length", "stop") for c in row["calls"]):
                raise ValueError(f"{name} {side} 异常终止")
            if score(spec[name], row) != data["scores"][side][name]:
                raise ValueError(f"{name} {side} 评分不一致")


def _cad(call, target):
    from cad_engine.reference import strip_markdown
    from .step_probe import probe
    out = probe(strip_markdown(call["answer"]), target)
    if out.get("error", "").startswith(("docker", "isolation", "timeout_cleanup", "invalid_target", "invalid_measurement")):
        raise RuntimeError(f'隔离测量不可用，不能计入失败 {out["error"]}')
    return out


def _record(data, path):
    from .live import sha
    clean = {"raw_sha256":sha(path.read_bytes()), "calls":[
        {k:c[k] for k in ("phase", "input", "output", "reason", "max_tokens")} for c in data["calls"]]}
    return clean


def plan_record(data, path, spec):
    clean = _record(data, path)
    a, b = data["ir1"], data["ir2"]
    generated = clean["calls"][-1]["phase"] == "document" and "降级模式" not in b["design_document"][:60]
    text = b["design_document"] if generated else ""
    # Descriptive checks below do not change the original score.
    pattern = r"\[manual#sec\d+\]"
    refs = set(re.findall(pattern, text))
    visible = set(re.findall(pattern, "\n".join(
        m["content"] for m in data["calls"][-1]["messages"])))
    clean.update(unique_refs=len(refs), refs_in_prompt=len(refs & visible), device=a.get("device_type"), title=text.strip().split("\n")[0][:85],
                 direct_notes=len(b.get("task_memory", {}).get("notes", [])),
                 queries=len(data["queries"]), generated=generated,
                 retrieved=len(a["retrieved_context"]), pending=len(b.get("parameter_reviews", [])),
                 params=[{k:p.get(k) for k in ("name", "value", "unit", "source_type")}
                         for p in b["parameters"]],
                 phrases=phrases(text, spec["rules"]))
    return clean


def build():
    from . import cad, live, replay, step_probe
    root = live.OUT
    meta = read(root / "run.json")
    if meta != live.fingerprint():
        raise ValueError("当前实现或口径与运行记录不一致")
    plan = live.dataset()
    # Save the literal text of the two acceptance cases, including the local-only T19.7 driver.
    sources = {k:v[0] for k,v in plan.items()}
    shapes = cad.frozen_cases()
    aliases = read(Path(__file__).with_name("rubric.json"))["aliases"]
    specs = {name: dict(stage="A1+A2", fields=expected, rules=rules,
                        aliases={k:aliases.get(k, []) for k in expected})
             for name, (_, expected, rules) in plan.items()}
    specs.update({name:dict(stage="A3", bbox=item.get("expected_bbox_mm")) for name,item in shapes.items()})
    outputs = {key:{} for key in SIDES}
    for name, side in live.jobs():
        path = root / f"{name}-{side}.json"
        data = read(path)
        if data["case"] != name or data["version"] != side or any(c["error"] for c in data["calls"]):
            raise ValueError(f"{name}/{side} 样例错位或调用异常")
        if name in plan:
            clean = plan_record(data,path,specs[name])
        else:
            clean = _record(data,path)
            print(f"测量 {name} {side}", flush=True)
            clean["geometry"] = _cad(data["calls"][0], specs[name]["bbox"])
        outputs[side][name] = clean
    meta["image"] = step_probe.IMAGE
    meta["scoring"] = {name:live.sha(Path(__file__).with_name(name).read_bytes())
                       for name in ("judge.py", "metrics.py", "replay.py", "report.py", "step_probe.py")}
    meta["scoring"].update({path:live.sha((ROOT / path).read_bytes()) for path in
                            ("py-engine/cad_engine/sandbox.py", "py-engine/cad_engine/quality.py",
                             "py-engine/cad_engine/reference.py")})
    result = dict(briefs=sources, spec=specs, outputs=outputs, run=meta, controlled=replay.run(), prompts=cad.run())
    result["scores"] = evaluate(result)
    audit(result)
    return result


def show(data):
    specs = data["spec"]
    print(data["scores"]["framework"])
    if "repairs" in data:
        for side in SIDES:
            jobs = [r for r in data["repairs"] if r["side"] == side]
            print(side, "首修成功", sum(r["geometry"]["ok"] for r in jobs), "/", len(jobs))
    for key in specs:
        print(key)
        for side in SIDES:
            row = data["outputs"][side][key]
            points = data["scores"][side][key]
            print(" ",side, points, row.get("geometry", ""))
            if "params" in row:
                spec = specs[key]
                print("   ", {k:v for k,v in fields(row["params"], spec["fields"], spec["aliases"]).items()
                              if v != "ok"}, "待核",row["pending"],"召回条目",row["retrieved"])
    for side in SIDES:
        for stage in ("A1+A2", "A3"):
            group = [data["scores"][side][k] for k, v in specs.items() if v["stage"] == stage]
            if group:
                print(side, stage, {k:sum(row.get(k, 0) for row in group) for k in group[0]})
    print("受控用例", {s:sum(r[s]["ok"] for r in data["controlled"]["rows"]) for s in SIDES})


def verify_sources(data):
    # Source artifacts are optional for a portable score-only replay. Never silently mix runs.
    from hashlib import sha256
    source = ROOT / "output" / "agent-paired"
    if not source.exists():
        print("本地原始回执不在场，只核对脱敏快照")
        return
    hashes = {f"{name}-{side}.json":row["raw_sha256"]
              for side, group in data["outputs"].items() for name, row in group.items()}
    hashes.update({f"repair-{r['case']}-{r['side']}.json":r["raw_sha256"] for r in data.get("repairs", [])})
    for filename, digest in hashes.items():
        if sha256((source / filename).read_bytes()).hexdigest() != digest:
            raise ValueError(f"原始回执不一致 {filename}")
    print(f"核对 {len(hashes)} 份原始输出摘要")


def save_once(path, payload):
    """同版重算只接受相同记录，不覆盖已保存的成功或退化结果。"""
    if path.exists():
        if read(path) != payload:
            raise FileExistsError(f"{path} 已有不同内容，请改用新版本名")
        return
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with path.open("x", encoding="utf8") as target:
        target.write(text)


def main(action):
    if action == "score":
        data = build()
        from . import live
        path = live.OUT / "result.json"
        save_once(path, data)
        print("本轮结果", path)
        show(data)
        if ARCHIVE.exists():
            ref = read(ARCHIVE)
            audit(ref)
            if (ref["briefs"] != data["briefs"] or
                    any(ref["run"][key] != data["run"][key] for key in
                        ("revision", "inputs", "model", "digest", "options", "limits", "image"))):
                raise SystemExit("样例、模型或运行环境已改变，结果已保存，请单列对照")
            changes = regression(ref, data)
            if changes:
                raise SystemExit("需要复核的丢项 " + "、".join(changes))
    elif action == "verify":
        data = read(ARCHIVE)
        audit(data)
        if evaluate({"spec":data["spec"], "outputs":data["outputs"]}) != data["scores"]:
            raise SystemExit("Pydantic Evals 复算不一致")
        verify_sources(data)
        show(data)
    else:
        raise ValueError(action)
