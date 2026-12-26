"""Local paired run. Only the project's public examples and synthetic briefs enter Ollama."""
from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from types import ModuleType
from urllib.request import Request, build_opener, ProxyHandler

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from kb.bm25 import Bm25Index
from knowledge.service import RetrievalResult
from . import cad
from .local_guard import require_local_ollama

ROOT = Path(__file__).resolve().parents[2]
REV = "06a5c0fc6fd5e677ed68010d750718278b5766a1"
MODEL = "qwen3:8b"
DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
OPTIONS = dict(temperature=0, seed=20261222, num_ctx=12288)
LIMITS = {"planning": 1024, "extract": 1536, "document": 2304, "cad": 3072}
OUT = ROOT / "output" / "agent-paired"
KB = "py-engine/knowledge/kb/input/towed_array_cad_knowledge.txt"


def sha(data):
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def literal(path, field):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == field for t in n.targets))


# Keep the fixed benchmark input independent of local acceptance drivers.
TOWFISH_REQUIREMENT = (
    "# 侧扫声呐拖鱼设计文档\n\n"
    "## 1. 概述\n"
    "侧扫声呐拖鱼（设备类型：拖鱼）为拖曳式水下声呐设备，细长回转体流线外形，"
    "两端截锥收缩，尾部经拖曳环连接拖曳缆，中部设贯穿式水平稳定翼，单一连通实体。\n\n"
    "## 2. 组成（沿轴线，段与段首尾相接不重叠）\n"
    "首锥（大端半径 100 收缩到小端半径 10，长 150）→ 圆柱形耐压段主体"
    "（半径 100、长 1200）→ 尾锥（大端半径 100 收缩到小端半径 15，长 100，小端朝外）。"
    "稳定翼为单块薄板沿横向贯穿主体中部（弦长 400、单侧翼展 150、厚 10，与主体体积重叠）。"
    "拖曳环为短空心圆柱（外半径 40、内半径 25、宽 15），沿轴线半嵌入尾锥小端并外露"
    "（嵌入段长 20）。\n\n"
    "## 3. 结构化参数清单（权威取值，参数须按以下名称逐项登记）\n"
    "主体半径=100mm；主体耐压段长度=1200mm；首锥长度=150mm；首端小端半径=10mm；"
    "尾锥长度=100mm；尾端小端半径=15mm；翼弦长=400mm；单侧翼展=150mm；翼厚=10mm；"
    "拖曳环外半径=40mm；拖曳环内半径=25mm；拖曳环宽度=15mm；拖曳环嵌入段长=20mm\n\n"
    "## 6. 配色\n主体深蓝，翼板浅灰，拖曳环橙色。"
)


def dataset():
    raw = TOWFISH_REQUIREMENT
    a = literal("tests/load/baseline_driver.py", "STANDARD_REQUIREMENT")
    dimensions = {k: [int(v), "mm"] for k, v in re.findall(r"([\u4e00-\u9fff]+)=(\d+)mm", raw)}
    assert len(dimensions) == 13 and "1.5 米" in a
    return {
        "array": (a, {"阵元数": [16, "个"], "阵元间距": [1500, "mm"], "工作深度": [300000, "mm"]},
                  ["水听器", "拖曳", "声阵段|阵列段|阵段"]),
        "towfish": (raw, dimensions, ["贯穿", "稳定翼|翼板", "嵌入|半嵌", "拖曳环"]),
        "seal": ("设计一段拖曳线列阵声呐，阵元数为12个，阵元间距为750 mm，工作深度为200 m。"
                 "本次只设计湿端。外护套应便于拆卸检修，说明密封和隔振方式。",
                 {"阵元数": [12, "个"], "阵元间距": [750, "mm"], "工作深度": [200000, "mm"]},
                 ["湿端", "拆卸|检修|可拆", "密封", "隔振|减振|减震"]),
        "dual": ("设计左右舷对称安装的侧扫声呐。每侧安装一块独立阵板，禁止沿长度方向首尾串接。"
                 "阵板长度为480 mm，阵板宽度为120 mm，阵板厚度为20 mm。两侧均须保留检修空间。",
                 {"阵板长度": [480,"mm"], "阵板宽度": [120,"mm"], "阵板厚度": [20,"mm"]},
                 ["左右|两侧|双侧", "对称", "独立", "检修|维护", "(?:禁止|不得|不可|严禁|不应|不允许|避免|不进行).{0,15}(?:串接|串联|首尾)"]),
        "grid": ("设计平面换能器基阵。基座长度为480 mm，基座宽度为320 mm，基座厚度为20 mm，"
                 "阵元直径为40 mm，阵元高度为30 mm。阵元按四行六列均匀排列，背面需要预留走线空间。",
                 {"基座长度": [480,"mm"], "基座宽度": [320,"mm"], "基座厚度": [20,"mm"],
                  "阵元直径": [40,"mm"], "阵元高度": [30,"mm"]},
                 ["平面", "(?:四|4)\\s*行", "(?:六|6)\\s*列", "均匀|等距", "走线|布线"]),
    }


def old_classes():
    """Load the pinned Python components under separate names. Never import a historical launcher."""
    def module(key, path, renames=()):
        name = "_frozen_sonar_" + key
        mod = ModuleType(name)
        mod.__file__ = str(ROOT / "py-engine" / path)
        sys.modules[name] = mod
        src = cad._pinned("py-engine/" + path)
        for old, new in renames:
            assert old in src
            src = src.replace(old, new)
        exec(compile(src, path, "exec"), mod.__dict__)
        return mod

    contract = module("ir", "ir_contract.py")
    contract.load_schema = lambda kind: json.loads(cad._pinned(f"contracts/ir/{kind.lower()}.schema.json"))
    unit = module("units", "solver/units.py")
    solver = module("formulas", "solver/formulas.py", [("from solver import units", f"import {unit.__name__} as units")])
    common = [("from ir_contract import", f"from {contract.__name__} import")]
    p1 = module("p1", "agents/a1_requirement/prompts.py")
    p2 = module("p2", "agents/a2_scheme/prompts.py")
    a1 = module("a1", "agents/a1_requirement/agent.py", common + [
        ("from agents.a1_requirement.prompts import", f"from {p1.__name__} import")])
    a2 = module("a2", "agents/a2_scheme/agent.py", common + [
        ("from agents.a1_requirement.agent import", f"from {a1.__name__} import"),
        ("from agents.a2_scheme.prompts import", f"from {p2.__name__} import"),
        ("from solver import formulas", f"import {solver.__name__} as formulas")])
    return a1.A1Agent, a2.A2Agent


def index():
    text = cad._pinned(KB)
    chunks = re.split(r"(?m)(?=^#{2,4} )", text)
    return Bm25Index([dict(doc_id="manual", location=f"sec{i}", text=t.strip())
                      for i,t in enumerate(chunks) if t.strip()])


def retrieval(hits, level="bm25"):
    refs = [{k:h[k] for k in ("doc_id", "location", "kind") if k in h} for h in hits]
    body = "知识库搜索结果（BM25）：\n\n" + "\n\n---\n\n".join(
        f"[{h['doc_id']}#{h['location']}]\n{h['text']}" for h in hits)
    return RetrievalResult(body if hits else "", level, refs=refs, hits=hits)


def local_client(port):
    opener = build_opener(ProxyHandler({}))

    def request(endpoint, obj=None):
        data = None if obj is None else json.dumps(obj, ensure_ascii=False).encode()
        req = Request(f"http://127.0.0.1:{port}/api/{endpoint}", data=data, headers={"Content-Type":"application/json"})
        with opener.open(req, timeout=300 if data else 3) as response:
            return json.load(response)
    return request


@contextmanager
def serve():
    require_local_ollama()
    home = Path(os.getenv("SONAR_EVAL_OLLAMA", r"D:\Download\Ollama"))
    exe = home / "ollama.exe"
    weights = home / "ollame_models"
    if sha((weights / "manifests/registry.ollama.ai/library/qwen3/8b").read_bytes()) != DIGEST:
        raise ValueError("模型版本不一致")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = local_client(port)
    env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{port}", OLLAMA_MODELS=str(weights),
               OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1", OLLAMA_NUM_PARALLEL="1", NO_PROXY="*")
    proc = subprocess.Popen([str(exe), "serve"], cwd=home, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError("本地模型服务退出")
            try:
                tags = client("tags")["models"]
                break
            except OSError:
                time.sleep(.25)
        else:
            raise RuntimeError("本地服务未就绪")
        if not any(m["name"] == MODEL and m["digest"] == DIGEST for m in tags):
            raise RuntimeError("找不到指定本地权重")
        yield client
    finally:
        if proc.poll() is None:
            try:
                client("generate", {"model": MODEL, "keep_alive": 0})
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=15)


class Local:
    def __init__(self, client, task=False):
        self.client, self.calls, self.task = client, [], task

    def chat(self, messages, **kwargs):
        phase = "cad" if self.task else ("planning", "extract", "document")[len(self.calls)]
        limit = min(LIMITS[phase], kwargs["max_tokens"])
        record = {"phase":phase, "messages":messages, "max_tokens":limit, "error":True}
        self.calls.append(record)
        r = self.client("chat", dict(model=MODEL, stream=False, think=False, keep_alive="10m",
                                     messages=messages, options=dict(OPTIONS, num_predict=limit)))
        record.update(input=r["prompt_eval_count"], output=r["eval_count"], reason=r.get("done_reason"),
                      answer=r["message"]["content"], error=False)
        print(phase, record["input"], record["output"], record["reason"], flush=True)
        return record["answer"]


def jobs():
    for i, case in enumerate([*dataset(), *cad.frozen_cases()]):
        for variant in (["before", "after"] if i%2 == 0 else ["after", "before"]):
            yield case, variant


def pair(client, ix, classes, case, variant):
    llm = Local(client, case.startswith("gen-"))
    output = dict(case=case, version=variant, calls=llm.calls, queries=[])
    if llm.task:
        messages = cad.render_pair(case, window=32768)[int(variant == "after")]
        llm.chat(messages, max_tokens=LIMITS["cad"])
    else:
        raw = dataset()[case][0]
        def query(qs, kb_ids):
            assert kb_ids == ["fixed"]
            hits = ix.search(qs[0], top_k=3)
            output["queries"].append({"query":qs[0], "refs":[h["location"] for h in hits]})
            return [retrieval(hits)]
        a1, a2 = classes[variant]
        first = a1(llm, kb_batch=query, max_workers=1).run({"raw_text":raw}, kb_ids=["fixed"])
        output["ir1"] = first
        output["ir2"] = a2(llm).run(first)
    return output


def fingerprint():
    engine = ROOT / "py-engine"
    paths = [engine / path for path in (
        "agents/a1_requirement/agent.py", "agents/a1_requirement/prompts.py", "agents/a2_scheme/agent.py",
        "agents/a2_scheme/prompts.py", "agents/a2_scheme/evidence.py", "agents/retrieval_context.py",
        "agents/task_memory.py", "llm/context_window.py", "solver/formulas.py", "solver/units.py",
        "agents/a3_cad/prompts.py", "agents/a3_cad/agent.py", "agents/a3_cad/prompt_context.py", "kb/bm25.py",
        "agent_eval/live.py", "agent_eval/cad.py", "agent_eval/rubric.json")]
    return {"files":{f.relative_to(ROOT).as_posix():sha(f.read_bytes()) for f in paths},
            "revision":REV, "inputs":sha(json.dumps(dataset(), ensure_ascii=False)),
            "model":MODEL,"digest":DIGEST,"options":OPTIONS,"limits":LIMITS}


def main():
    os.environ["SONAR_CONTEXT_TOKENS"] = "32768"
    os.environ.pop("SONAR_TOKENIZER_JSON", None)
    assert cad._REV == REV
    if not OUT.exists():
        OUT.mkdir(parents=True)
    meta = OUT / "run.json"
    settings = fingerprint()
    if meta.exists() and json.loads(meta.read_text("utf8")) != settings:
        raise RuntimeError("运行条件变化，请另存原有结果后再启动")
    if not meta.exists():
        meta.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf8")
    ix, classes = index(), {"before":old_classes(), "after":(A1Agent,A2Agent)}
    if all((OUT/f"{case}-{v}.json").exists() for case,v in jobs()):
        print("已完成，未重复请求")
        return
    with serve() as client:
        for case, variant in jobs():
            path = OUT / f"{case}-{variant}.json"
            if path.exists():
                continue
            print(case, variant, flush=True)
            result = pair(client, ix, classes, case, variant)
            if any(r['error'] for r in result['calls']):
                raise RuntimeError("本地请求失败，样例未落盘")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
            tmp.replace(path)


if __name__ == "__main__":
    main()
