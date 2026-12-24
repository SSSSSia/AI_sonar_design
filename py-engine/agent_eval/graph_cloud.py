"""Opt-in A2 evaluation on the five bundled manual examples only.

The default action is offline. This module never runs a model server, starts
Docker, contacts a database or reads session-scoped retrieval data.
"""
import argparse
import csv
import json
import os
from pathlib import Path

from .graph_report import DOC, ROOT, STEM, digest, read

ENDPOINT = "https://api.siliconflow.cn/v1/chat/completions"
MODEL = "Qwen/Qwen3-8B"
CASES = ("array", "towfish", "seal", "dual", "grid")
OUT = ROOT / "output/agent-graphrag"
RESULTS = OUT / "siliconflow-qwen3-8b"


def inputs():
    with (DOC / f"{STEM}.csv").open(encoding="utf-8-sig", newline="") as stream:
        expected = {r["任务"]: r["回件SHA256"] for r in csv.DictReader(stream)
                    if r["版本"] == "sources"}
    items = {}
    for key in CASES:
        path = OUT / f"{key}-sources.json"
        if digest(path) != expected[key]:
            raise ValueError("来源文件已变化，停止评测")
        ir1 = read(path)["ir1"]
        if (ir1.get("kb_selection") or not ir1["retrieved_context"]
                or any(d.get("kb_id") or d["doc_id"] != "towed_array_cad_knowledge.txt"
                       for d in ir1["retrieved_context"])):
            raise ValueError("仅允许已登记的内置手册样例")
        items[key] = (ir1, expected[key])
    return items


class Session:
    def __init__(self, client, token):
        self.client = client
        self.token = token
        self.calls = []
        self.failed = False

    def chat(self, messages, **kwargs):
        from llm.sanitize import sanitize_text
        if self.failed or len(self.calls) >= 2:
            raise RuntimeError("当前用例调用已停止")
        self.failed = True
        safe = [dict(role=m["role"], content=sanitize_text(m["content"])[0]) for m in messages]
        phase, limit = (("extract", 1536), ("document", 2304))[len(self.calls)]
        payload = dict(model=MODEL, messages=safe, stream=False, enable_thinking=False,
                       max_tokens=min(kwargs["max_tokens"], limit), temperature=0)
        try:
            response = self.client.post(ENDPOINT, headers={"Authorization": "Bearer " + self.token},
                                        json=payload)
            response.raise_for_status()
            data = response.json()
            choice = data["choices"][0]
            answer = choice["message"]["content"]
            if (data.get("model", MODEL) != MODEL or choice["finish_reason"] != "stop"
                    or not answer.strip() or self.token in answer):
                raise ValueError("invalid response")
            usage = data.get("usage") or {}
            self.calls.append(dict(phase=phase, prompt_tokens=usage.get("prompt_tokens"),
                                   completion_tokens=usage.get("completion_tokens"), answer=answer))
        except Exception:
            raise RuntimeError("云端请求失败或响应不完整，已停止，未切换供应商") from None
        self.failed = False
        return answer


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send-manual", action="store_true",
                        help="仅将五条固定示例及其内置手册上下文传给硅基流动，最多十次请求")
    args = parser.parse_args()
    items = inputs()
    if not args.send_manual:
        print(f"Offline check: {len(items)} bundled manual cases, {MODEL}, no requests.")
        return
    token = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if not token:
        raise SystemExit("请先在当前进程环境配置 SILICONFLOW_API_KEY。未发出请求。")
    from agents.a2_scheme.agent import A2Agent
    from .metrics import fields, phrases
    import httpx
    specs = read(DOC / "agent-paired-scope.json")["spec"]
    RESULTS.mkdir(exist_ok=True)
    os.environ["SONAR_CONTEXT_TOKENS"] = "32768"
    os.environ.pop("SONAR_TOKENIZER_JSON", None)
    with httpx.Client(timeout=120, follow_redirects=False, trust_env=False) as client:
        for key, (ir1, sha) in items.items():
            target = RESULTS / f"{key}.json"
            if target.exists():
                saved = read(target)
                if saved["input_sha256"] != sha or saved["model"] != MODEL:
                    raise SystemExit("已有回件不匹配，未覆盖")
            else:
                model = Session(client, token)
                ir2 = A2Agent(model).run(ir1)
                if model.failed or len(model.calls) != 2 or "降级模式" in ir2["design_document"][:60]:
                    raise SystemExit(f"{key} 未获得完整结果，未计分，未切换模型")
                spec = specs[key]
                scores = dict(fields=sum(x == "ok" for x in fields(
                    ir2["parameters"], spec["fields"], spec["aliases"]).values()),
                    phrases=sum(bool(x) for x in phrases(model.calls[-1]["answer"], spec["rules"])),
                    cases=sum(p["source_type"] == "case" for p in ir2["parameters"]))
                saved = dict(model=MODEL, input_sha256=sha, ir2=ir2, calls=model.calls, scores=scores)
                with target.open("x", encoding="utf8") as f:
                    json.dump(saved, f, ensure_ascii=False, indent=2)
            print(key, saved["scores"])


if __name__ == "__main__":
    run()
