"""离线截取 A3.run 实际发出的生成和首修请求。只回放提示，不运行 CAD 脚本。"""

from __future__ import annotations

import ast
import json
import logging
import re
import subprocess
import sys
import time
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agents.a3_cad import prompt_context, prompts
from cad_engine import validators
from llm import context_window
from observability import agent_trace

_ROOT = Path(__file__).resolve().parents[2]
_REV = "06a5c0fc6fd5e677ed68010d750718278b5766a1"
_AGENT = "py-engine/agents/a3_cad/agent.py"
_TEMPLATE = "py-engine/cad_engine/ref_code/towed_array_system_twin.py"
_DATASET = "scripts/eval_refsel_dataset.json"
_FAILED_SCRIPT = 'import cadquery as cq\npart = cq.Workplane("XY").circle(missing_radius)'
_ERROR = "NameError: name 'missing_radius' is not defined"


@lru_cache(maxsize=4)
def _pinned(path: str) -> str:
    result = subprocess.run(
        ["git", "show", f"{_REV}:{path}"], cwd=_ROOT, capture_output=True,
        encoding="utf-8", timeout=15,
    )
    if result.returncode:
        raise RuntimeError(f"无法读取 A3 固定基线 {_REV}:{path}，请检查本地提交历史")
    return result.stdout


def frozen_cases() -> dict[str, dict]:
    """T16.2 的三道建模题。每次返回新对象，避免一侧修改影响另一侧。"""
    return {item["id"]: item for item in json.loads(_pinned(_DATASET))["gen_docs"]}


def _agent_class(before: bool):
    # 只加载受控仓库中的 A3 类及其提示依赖。跳过入口模块顶层的服务、存储和凭据配置。
    # 保留 run 内部分支和参数传递，尤其是当前版在调用 _fix 之前组装的任务正文。
    source = _pinned(_AGENT) if before else (_ROOT / _AGENT).read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "A3Agent")
    namespace = {
        "__name__": "offline_a3", "agent_trace": agent_trace,
        "json": json, "time": time, "logger": logging.Logger("offline_a3", logging.ERROR),
        "_metrics": lambda: None, "REF_CODE_DIR": None, "CodeSearchService": lambda _: None,
        "validators": validators, "strip_markdown": str.strip,
        "sandbox": SimpleNamespace(run_in_subprocess=lambda *_: {"ok": False, "error": _ERROR}),
    }
    if before:
        exec(_pinned("py-engine/agents/a3_cad/prompts.py"), namespace)
    else:
        for name in ("PROMPT_VERSION", "build_system_prompt", "build_fix_prompt"):
            namespace[name] = getattr(prompts, name)
        for name in ("OUTPUT_TOKENS", "compact_prompt", "generation_prompt", "output_limit",
                     "task_block", "params_block"):
            namespace[name] = getattr(prompt_context, name)
        namespace["require_fit"] = context_window.require_fit
    exec(compile(ast.Module(body=[cls], type_ignores=[]), _AGENT, "exec"), namespace)
    return namespace["A3Agent"]


@dataclass
class _Request:
    messages: list[dict]
    reserve: int
    cost: int


class _Captured(Exception):
    """在首修请求发出前结束回放，不伪造成功产物。"""


def _capture(agent_class, item: dict, template: str) -> list[_Request]:
    sent = []

    def chat(messages, *, max_tokens, **_):
        sent.append(_Request(deepcopy(messages), max_tokens, context_window.input_cost(messages)))
        if len(sent) == 2:
            raise _Captured
        return _FAILED_SCRIPT

    match = {
        "file": Path(_TEMPLATE).name, "kind": "script", "domain": "towed_array",
        "ref_id": "towed_array_system_twin", "grade": "exact_type",
        "catalog_version": "offline", "sha256": "offline",
    } if template else None
    agent = agent_class(llm=SimpleNamespace(chat=chat))
    agent._ref_service = SimpleNamespace(
        select_reference=lambda *a, **kw: (template, match), last_reason="no_catalog",
    )
    ir2 = {"design_document": item["doc"], "parameters": deepcopy(item["params"])}
    try:
        agent.run("offline", ir2)
    except _Captured:
        return sent
    raise RuntimeError("未捕获完整的 A3 首轮与首修请求")


def _pair(case: str, window: int):
    item = frozen_cases()[case.removesuffix("-ref")]
    template = _pinned(_TEMPLATE) if case.endswith("-ref") else ""
    if template and item["expected_ref_id"] != Path(_TEMPLATE).stem:
        raise ValueError("固定拖曳阵模板只用于 gen-tow-ref")
    # run 中的两处延迟导入也用替身，不连接供应商、缓存或对象存储。
    cache = SimpleNamespace(codegen_cache_key=lambda *a, **kw: "offline", get_json=lambda *_: None)
    provider = SimpleNamespace(active_provider=lambda: SimpleNamespace(base_url="", model="offline"))
    modules = {"storage": SimpleNamespace(cache=cache), "llm.adapter": provider}
    env = SimpleNamespace(getenv={"SONAR_CONTEXT_TOKENS": str(window)}.get)
    with patch.dict(sys.modules, modules), patch.object(context_window, "os", env):
        before = _capture(_agent_class(True), item, template)
        after = _capture(_agent_class(False), item, template)
    return item, before, after


def render_pair(case: str, *, window: int = 32768) -> tuple[list[dict], list[dict]]:
    """返回相同题目的两版首轮消息。gen-son、gen-tda、gen-tow 无范例，gen-tow-ref 有。"""
    _, before, after = _pair(case, window)
    return before[0].messages, after[0].messages


def _score(request: _Request, item: dict, window: int) -> dict:
    user = "\n".join(m["content"] for m in request.messages if m["role"] == "user")
    tables = []
    for block in re.findall(r"```json\n(.*?)\n```", user, re.DOTALL):
        try:
            value = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(value, list):
            tables.append(value)
    # 逐行严格对照整个参数对象，含单位、推导等附加字段。正文里碰巧出现同一个数值不算。
    found = sum(any(row in table for table in tables) for row in item["params"])
    return {
        "完整参数行": found,
        "正文完整": int(item["doc"] in user),
        "输入估算": request.cost,
        "窗口余量": window - request.cost - request.reserve,
    }


def run() -> dict:
    rows = []
    scenes = [(case, 32768) for case in frozen_cases()] + [("gen-tow-ref", 32768), ("gen-tow-ref", 8192)]
    for case, window in scenes:
        item, before, after = _pair(case, window)
        for phase, old, new in zip(("gen", "fix"), before, after, strict=True):
            name = phase + case[3:] + ("-8k" if window == 8192 else "")
            rows.append({
                "case": name,
                "before": _score(old, item, window), "after": _score(new, item, window),
                "notes": (f"共 {len(item['params'])} 行，窗口 {window}，"
                          f"预留输出 {old.reserve} → {new.reserve}"),
            })
    return {
        "baseline": f"Git {_REV[:7]} 的 A3Agent.run 与 prompts.py 对照当前工作树",
        "scope": (
            "T16.2 三题各测无范例，拖曳阵另加同一工程模板（ref）。gen 是首轮，fix 是固定报错后首修。"
            "只检查请求中的整行参数与完整正文。输入按 UTF-8 字节加包装保守估算，余量扣除预留输出，"
            "负值表示估算超窗。未调用模型，未测 CAD 成品或修复成功率。"
        ),
        "revision": _REV, "dataset": _DATASET, "template": _TEMPLATE, "rows": rows,
    }
