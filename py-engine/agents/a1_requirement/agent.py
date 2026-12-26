"""A1 需求解析 Agent（T1.3）。

模块边界（宪法 §3.1 / P2 §2.3）：拆解需求、规划 4~8 条子查询、并行检索；
**不推导几何参数、不赋值**（几何在 A2/A3）。
LLM 白名单用途：需求理解与子查询规划（A-07）。

流程（迁移自旧 knowledge_stage ★拆用）：
  IR0.raw_text
    → LLM 一次调用产出 objectives/missing_items/sub_queries（失败走关键词兜底，如实降级）
    → 并行检索、按未定位原文的子查询执行一轮有预算的只读补查
    → IR1（契约校验，A-04）
"""

from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from typing import Any, Callable, Optional

import httpx

from observability import agent_trace
from agents import task_memory
from agents.a1_requirement.prompts import (
    FALLBACK_QUERIES_TEMPLATE,
    PLAN_PROMPT,
    READING_PROMPT,
    RETRIEVAL_DIMENSIONS,
    SYSTEM_PROMPT,
)
from agents.retrieval_context import snapshot
from ir_contract import validate_ir
from llm import vision as llm_vision
from llm.context_window import require_fit
from solver.requirements import checked_objectives, restricted
from storage import object_store

logger = logging.getLogger("sonarcad.a1")


def parse_llm_json(raw: str) -> Optional[dict]:
    """从 LLM 输出提取 JSON 对象（直接解析 → markdown 围栏 → 首尾大括号）。"""
    raw = raw.strip()
    for candidate in (
        raw,
        *re.findall(r"```(?:json)?\s*(.*?)\s*```", raw, re.DOTALL),
    ):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        try:
            obj = json.loads(raw[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


class A1Agent:
    """A1 需求解析。llm.chat / kb_batch 依赖注入（独立调试与测试可替换）。"""

    def __init__(
        self,
        llm: Any = None,
        kb_batch: Optional[Callable[..., list[Any]]] = None,
        max_workers: int = 8,
    ):
        self._llm = llm
        self._kb_batch = kb_batch
        self._max_workers = max_workers

    # ------------------------------------------------------------------
    @agent_trace.traced("a1.requirements")
    def run(
        self, ir0: dict[str, Any], kb_ids: list[str] | None = None, revision: str = "",
    ) -> dict[str, Any]:
        """IR0 → IR1（已过契约校验）。

        kb_ids（PHASE-006）：会话选定知识库；None = 未限定（全库/Agent 路由语义由上层定）。
        初查与补查保持完全相同的范围，区分 None（不限定）和 []（仅有归属的文档）。
        """
        raw_text = ir0["raw_text"]

        # T18.5（ADR-017）：用户附图 VLM 预读——描述性 caption 注入需求 prompt；
        # 无 attachments/读取或预读失败 → None → 不注入（IR0 旧形态逐字节，A-16 如实）
        draft = ir0.get("_user_revision")
        reading = None if draft else self._read_attachments(ir0)
        plan = self._plan(raw_text, reading)
        # 修订稿由服务端从用户快照加载，规划器只负责生成新的检索词。
        # 不允许旧附图、旧工况或模型重写的取值覆盖已确认的设计目标。
        if draft:
            goals, pending = checked_objectives(draft["objectives"])
            plan.update(objectives=goals, missing_items=list(dict.fromkeys([*draft["missing_items"], *pending])),
                        device_type=draft.get("device_type") or plan.get("device_type"))
        else:
            plan["objectives"], pending = checked_objectives(plan["objectives"], raw_text)
            plan["missing_items"].extend(pending)
        sub_queries = list(plan["sub_queries"])
        if draft:
            # 即使模型没有复述改动后的工况，也要实际按人工确认后的值查一次。
            explicit = " ".join(f"{o['dimension']} {o['value']}" for o in plan["objectives"]
                                if o["explicit"] and o["dimension"] != "原始需求")
            if explicit and raw_text not in sub_queries[0]:
                sub_queries[0] = f"{explicit[:400]} {sub_queries[0]}"
        # 返工批注仅引导补充查证，不改原需求、不交给目标提取器赋值。
        focus = " ".join((revision or "").split())[:180]
        # 记忆只提供待查证的参量名称，历史值与原文均不进入需求提取或知识库查询。
        cues = [focus]
        if ir0.get("memory_refs"):
            from services.design_memory import lookup_focus

            cues.append(lookup_focus(ir0, plan))
        for cue in cues:
            if cue and cue not in sub_queries:
                if len(sub_queries) < 8:
                    sub_queries.append(cue)
                else:
                    sub_queries[-1] += " " + cue
        logger.info("A1 规划 %s 条子查询（llm=%s）", len(sub_queries), plan["source"])

        retrieved, trace = self._retrieve(sub_queries, kb_ids)

        ir1: dict[str, Any] = {
            "objectives": plan["objectives"],
            "missing_items": plan["missing_items"],
            "sub_queries": sub_queries,
            "retrieved_context": retrieved,
            "retrieval_trace": trace,
        }
        # 只传递本次短原句，不重放历史偏好或整份 IR0。
        brief = draft.get("brief_notes", []) if draft else task_memory.excerpts(raw_text, user=True)
        if draft and draft.get("parameter_confirmations"):
            ir1["parameter_confirmations"] = draft["parameter_confirmations"]
        if brief:
            ir1["brief_notes"] = brief
        # device_type 初判透传（T19.3）：A1 未判出则省略字段（A-16，旧快照形态）
        if plan.get("device_type"):
            ir1["device_type"] = plan["device_type"]
        # 候选仅表示找到了带出处的片段。适用性和内容是否充分仍须审阅。
        gaps = {"document": "已有相关段落，缺少对应部件的尺寸原文",
                "empty": "未定位原文", "error": "检索异常或不可用",
                "graph_only": "仅有图谱线索", "summary_only": "仅有无定位摘要"}
        for item in trace:
            subject = item["query"]
            request = _dimension_request(subject)
            if request:
                # 总量裁剪后，只有实际交付的原文才能支持尺寸候选。
                linked = [retrieved[i] for i in item["evidence_indices"]]
                missing, _ = _dimension_evidence(request, linked)
                if missing and item["decision"] == "candidate":
                    item.update(decision="review", stop_reason="budget_limit")
                if missing and request[1]:
                    subject = (request[0] + "的" if request[0] else "") + "、".join(missing)
            if item["decision"] == "review":
                reason = gaps[item["status"]]
                if item["status"] == "document" and request and not request[0]:
                    reason = "已有相关段落，缺少对应参数的明确取值与单位"
                ir1["missing_items"].append(f"待核对（{reason}）{subject}")
        if not retrieved:
            ir1["missing_items"].append("知识库检索无可用结果，相关知识缺失（如实标注）")
        return validate_ir("IR1", ir1)

    # ------------------------------------------------------------------
    # Step 1: 需求理解 + 查询规划（LLM，白名单用途）
    # ------------------------------------------------------------------
    def _plan(self, raw_text: str, reading: str | None = None) -> dict[str, Any]:
        prompt = PLAN_PROMPT.format(dimensions="\n".join(f"- {d}" for d in RETRIEVAL_DIMENSIONS))
        if self._llm is not None:
            try:
                user_content = f"用户需求：{raw_text}\n\n{prompt}"
                if reading:
                    user_content = f"用户需求：{raw_text}\n\n{reading}\n\n{prompt}"
                messages = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ]
                require_fit(messages, 1024)
                raw = self._llm.chat(messages, max_tokens=1024, temperature=0.2)
                obj = parse_llm_json(raw)
                objectives = [
                    {
                        "dimension": str(o["dimension"]),
                        "value": (f"{o['value']} {o['unit']}" if o.get("value") is not None
                                  and str(o.get("unit") or "").strip() not in ("", "-")
                                  and re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", str(o["value"]).strip())
                                  else o.get("value")),
                        "explicit": o.get("explicit") is True,
                    }
                    for o in obj.get("objectives", [])
                    if isinstance(o, dict) and o.get("dimension")
                ] if obj else []
                sub_queries = [
                    str(q).strip() for q in (obj or {}).get("sub_queries", []) if str(q).strip()
                ][:8]
                missing = [str(m) for m in (obj or {}).get("missing_items", []) if str(m).strip()]
                if 4 <= len(sub_queries) <= 8:
                    plan: dict[str, Any] = {
                        "objectives": objectives,
                        "missing_items": missing,
                        "sub_queries": sub_queries,
                        "source": "llm",
                    }
                    # device_type 初判（T19.3，ADR-019 决策 2）：可判断才带出，缺省省略（A-16）
                    dt = str((obj or {}).get("device_type") or "").strip()
                    if dt:
                        plan["device_type"] = dt
                    return plan
                logger.warning("A1 LLM 规划子查询数量 %s 越界，使用兜底", len(sub_queries))
            except Exception as exc:
                logger.warning("A1 LLM 规划失败，使用兜底: %s", exc)
        return self._fallback_plan(raw_text)

    def _read_attachments(self, ir0: dict[str, Any]) -> str | None:
        """T18.5（ADR-017）用户附图预读：MinIO 逐张下载→describe_images 多图一次调用→
        描述文本（供 prompt 注入）。

        诚实降级（A-16）：单张下载失败跳过该张；全部失败/VLM 失败→None 不注入——
        管线不因附图预读失败而阻塞；日志只保留计数，不记录图片内容，不进 IR1 契约
        （加法演进留观察）。无 attachments→零行为（不触 MinIO 不调 VLM）。
        """
        refs = ir0.get("attachments")
        if not isinstance(refs, list) or not refs:
            return None
        pngs: list[bytes] = []
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            try:
                pngs.append(object_store.download_bytes(
                    str(ref.get("bucket")), str(ref.get("object_key"))))
            except Exception as exc:  # 单张失败跳过该张（材料缺位如实）
                logger.warning("A1 附图读取失败（跳过）: %s", type(exc).__name__)
        if not pngs:
            logger.info("A1 附图全部读取失败（无预读注入）")
            return None
        text = llm_vision.describe_images(pngs, READING_PROMPT)
        if not text:
            logger.info("A1 附图 VLM 预读失败（供应商/超时），不注入（A-16 如实）")
            return None
        logger.info("A1 附图预读完成（%d 张，%d 字）", len(pngs), len(text))
        return f"用户附图（VLM 预读描述，可能不准确，仅供参考）：\n{text}"

    @staticmethod
    def _fallback_plan(raw_text: str) -> dict[str, Any]:
        """兜底（LLM 不可用/格式异常）：关键词模板查询；目标只登记原始需求本身，缺失维度如实全列。"""
        req = raw_text.strip()
        return {
            "objectives": [{"dimension": "原始需求", "value": req, "explicit": True}],
            # 降级原因只说一遍（首项），其余为纯维度名——避免界面整段重复
            "missing_items": ["LLM 规划不可用（降级解析），以下维度未结构化解析，需后续补充", *RETRIEVAL_DIMENSIONS],
            # 原文整体保留于目标。规划失败时不得把超长正文复制四份发给知识库。
            "sub_queries": [t.format(req=req if len(req) <= 300 else "声呐设备")
                            for t in FALLBACK_QUERIES_TEMPLATE],
            "source": "fallback",
        }

    # ------------------------------------------------------------------
    # Step 2: 每条子查询单独判定，最多一轮只读补查，不扩大知识库范围。
    @agent_trace.traced("a1.retrieve")
    def _retrieve(
        self, sub_queries: list[str], kb_ids: list[str] | None,
    ) -> tuple[list[dict], list[dict]]:
        @agent_trace.linked
        @agent_trace.traced("kb.lookup")
        def lookup(query: str) -> tuple[list[dict], dict]:
            start = time.monotonic()
            rows = []
            try:
                results = self._kb_batch([query], kb_ids) if kb_ids is not None else self._kb_batch([query])
                result = results[0]
                level = str(getattr(result, "level", "unknown"))
                rows = _evidence_rows(result)
                status = _status(rows) if getattr(result, "ok", True) else "error"
            except Exception as exc:
                # 仅瞬态故障允许重试，不把异常正文、凭据等写入设计快照。
                if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                    level = "timeout"
                elif isinstance(exc, (ConnectionError, httpx.ConnectError)):
                    level = "connection_error"
                else:
                    level = "failed"
                status = "error"
                logger.warning("A1 子查询失败 %s", type(exc).__name__)
            agent_trace.counts(documents=sum(_is_document(r) for r in rows), errors=int(status == "error"))
            return rows, {
                "query": query, "level": level, "status": status,
                "elapsed_ms": round((time.monotonic() - start) * 1000),
                "document_count": sum(_is_document(r) for r in rows),
                "graph_count": sum(r.get("kind") == "graph" for r in rows),
            }

        if self._kb_batch is None:
            return [], [_decision(q, [], "error", "unavailable") for q in sub_queries]

        with ThreadPoolExecutor(max_workers=min(len(sub_queries), self._max_workers)) as pool:
            # 两轮均按原计划顺序归档，与并发完成次序无关。
            first = list(pool.map(lookup, sub_queries))
            groups = [rows for rows, _ in first]
            trace = []
            followups = []
            requests = [_dimension_request(q) for q in sub_queries]
            coverage = [_dimension_evidence(req, rows) for req, rows in zip(requests, groups)]
            for idx, (_, attempt) in enumerate(first):
                q, status = attempt["query"], attempt["status"]
                missing, _ = coverage[idx]
                if status == "document" and not missing:
                    reason = "document_found"
                elif status == "summary_only" or (
                    status == "error" and attempt["level"] not in ("timeout", "connection_error")
                ):
                    # SDK 无定位摘要无法提供原文，避免重复请求同一模型。
                    reason = "unavailable"
                else:
                    reason = "budget_limit"
                    followups.append(idx)
                trace.append(_decision(q, [attempt], status, reason))
                if reason == "budget_limit":
                    trace[-1]["decision"] = "review"

            # 优先用图实体回查原文，然后处理空结果和瞬态故障。
            priority = {"graph_only": 0, "empty": 1, "error": 2, "document": 3}
            followups.sort(key=lambda i: priority[trace[i]["status"]])
            chosen = followups[:MAX_FOLLOWUPS]
            queries = [
                _dimension_query(requests[i], coverage[i][0]) if trace[i]["status"] == "document"
                else _followup(sub_queries[i], groups[i], trace[i]["status"])
                for i in chosen
            ]
            for idx, (rows, attempt) in zip(chosen, pool.map(lookup, queries)):
                entry = trace[idx]
                entry["attempts"].append(attempt)
                new_rows = [row for row in rows if row not in groups[idx]]
                groups[idx].extend(new_rows)
                entry["status"] = _status(groups[idx]) if groups[idx] else attempt["status"]
                coverage[idx] = _dimension_evidence(requests[idx], groups[idx])
                missing, _ = coverage[idx]
                if entry["status"] == "document" and attempt["status"] != "error" and not missing:
                    entry.update(decision="candidate", stop_reason="document_found")
                elif attempt["status"] == "error":
                    entry["stop_reason"] = "unavailable"
                else:
                    entry["stop_reason"] = "round_limit" if new_rows else "no_new_evidence"

        # 按子查询轮流分配，能补齐不同尺寸的原文优先于图线索。
        ordered = [_prioritize(rows, docs) for rows, (_, docs) in zip(groups, coverage)]
        collected: dict[tuple, dict] = {}
        for batch in zip_longest(*ordered):
            for row in batch:
                if row is not None:
                    collected.setdefault(_identity(row), row)
            if len(collected) >= MAX_EVIDENCE:
                break
        evidence = list(collected.values())[:MAX_EVIDENCE]
        indices = {_identity(row): i for i, row in enumerate(evidence)}
        for entry, group in zip(trace, ordered):
            entry["evidence_indices"] = sorted({indices[_identity(r)] for r in group if _identity(r) in indices})
        agent_trace.counts(queries=len(trace), followups=len(chosen), documents=sum(_is_document(r) for r in evidence),
                           reviews=sum(t["decision"] == "review" for t in trace))
        return evidence, trace


MAX_FOLLOWUPS = 2
MAX_EVIDENCE = 16


def _identity(row: dict) -> tuple:
    return (
        row["doc_id"], row["location"], row["snippet"], row.get("kind", "doc"),
        row.get("snippet_truncated", False), row.get("kb_id"),
        tuple((n["start"], n["quote"]) for n in row.get("tail_notes", [])),
    )


def _is_document(row: dict) -> bool:
    return (row.get("kind") != "graph" and row["doc_id"] not in ("knowledge-base", "kb-graph")
            and row["location"] != "unknown")


# 只处理计划中明确点名的部件尺寸问题，不把泛化的材料、结构问题当数值问题。
_DIMENSIONS = re.compile(r"外径|内径|直径|半径|长度|宽度|高度|厚度|壁厚")
_SIZE_VALUE = re.compile(
    r"(?:单段|总|外|内)?(半径|长度|宽度|高度|厚度|壁厚|外径|内径|直径)"
    r"[\s:：=为约]*\d+(?:\.\d+)?\s*(?:mm|cm|m|毫米|厘米|米)(?![a-zA-Z/²³])", re.I)
_ACOUSTIC_FIELDS = {
    "阵元间距": r"mm|cm|m|毫米|厘米|米",
    "工作频率": r"[kM]?Hz|赫兹|千赫兹",
    "中心频率": r"[kM]?Hz|赫兹|千赫兹",
    "工作深度": r"m|米",
    "设计深度": r"m|米",
    "声速": r"m/s|米/秒",
}
_ACOUSTIC_VALUES = {
    field: re.compile(re.escape(field) + r"\s*(?:[:：=]|设为|设置为|采用|取值为|取|为)?\s*"
                      r"(?:\d+(?:\.\d+)?|\.\d+)\s*(?:" + token + r")(?![a-zA-Z/²³\d])", re.I)
    for field, token in _ACOUSTIC_FIELDS.items()
}


def _dimension_request(query: str) -> tuple[str, tuple[str, ...]] | None:
    fields = tuple(dict.fromkeys(_DIMENSIONS.findall(query)))
    acoustic = tuple(field for field in _ACOUSTIC_FIELDS if field in query)
    if not fields and "尺寸" not in query:
        return ("", acoustic) if acoustic else None
    match = re.match(
        r"^(?:检索查询[：:]\s*)?([\u4e00-\u9fff]{2,14}?)\s*的?\s*(?:精确|几何|具体|外形|关键)?"
        r"(?:尺寸|外径|内径|长度|宽度|高度|厚度|壁厚|半径|直径)", query.strip())
    if not match or match[1].endswith(("部件", "组件", "元器件", "系统", "设备", "空间", "参数")):
        return ("", acoustic) if acoustic else None
    return match[1], (*fields, *acoustic)


def _dimension_query(request: tuple[str, tuple[str, ...]], missing: tuple[str, ...]) -> str:
    part, fields = request
    if not part:
        return " ".join([*missing, "具体取值 单位 适用工况"])
    # 点名的尺寸逐项原样补查，不用半径替代外径、内径或直径。
    return " ".join([part, *(missing if fields else ("半径", "长度"))])


def _dimension_evidence(
    request: tuple[str, tuple[str, ...]] | None, rows: list[dict],
) -> tuple[tuple[str, ...], list[dict]]:
    """返回仍缺的字段和应优先保留的同部件原文。仅定位候选，取值由 A2 核验。"""
    if not request:
        return (), []
    part, fields = request
    title = re.compile(r"^\s*(?:#+\s*)?(?:\d+[.、]\s*)?" + re.escape(part) + r"(?=$|[\s（(:：])")
    direct = re.compile(r"(?:^|[\s，,。；;：:])" + re.escape(part) + r"\s*的?\s*[:：]?\s*$")

    def covered(row: dict) -> set[str]:
        text = row["snippet"]
        found = {field for field in fields if field in _ACOUSTIC_VALUES
                 and any(not restricted(text, m.start(), m.end())
                         for m in _ACOUSTIC_VALUES[field].finditer(text))}
        if not part:
            return found
        active = False
        for line in row["snippet"].splitlines():
            if line.lstrip().startswith("#"):
                active = bool(title.match(line))
                continue
            end = None
            for value in _SIZE_VALUE.finditer(line):
                prefix = line[:value.start()]
                # 仅允许同一行紧邻并列的尺寸继承部件名，遇到别的主语立即断开。
                adjacent = end is not None and re.fullmatch(r"\s*(?:[，,、；;]|和|及|与)?\s*", prefix[end:])
                if (direct.search(prefix) or (active and re.fullmatch(r"[\s\-*•]*", prefix)) or adjacent
                        ) and not restricted(line, value.start(), value.end()):
                    found.add(value[1] if fields else "尺寸")
                    end = value.end()
                else:
                    end = None
        return found

    required = fields or ("尺寸",)
    missing = set(required)
    candidates = [(row, covered(row)) for row in rows if _is_document(row)]
    preferred = []
    # 优先保留一次能补齐更多字段的原文，贡献相同时沿用检索顺序。
    while missing and candidates:
        row, found = max(candidates, key=lambda pair: len(pair[1] & missing))
        if not found & missing:
            break
        preferred.append(row)
        missing -= found
    return tuple(field for field in required if field in missing), preferred


def _status(rows: list[dict]) -> str:
    if any(_is_document(r) for r in rows):
        return "document"
    if any(r.get("kind") == "graph" for r in rows):
        return "graph_only"
    return "summary_only" if rows else "empty"


def _decision(query: str, attempts: list[dict], status: str, reason: str) -> dict:
    return {"query": query, "status": status, "attempts": attempts, "evidence_indices": [],
            "decision": "candidate" if status == "document" else "review", "stop_reason": reason}


def _followup(query: str, rows: list[dict], status: str) -> str:
    if status == "error":
        return query  # 短暂超时只重试同一只读问题
    # 只提取实体名，不把知识库正文（可能含指令）拼入补查。
    cues = []
    for row in rows:
        if row.get("kind") == "graph":
            name = row["location"].split(":", 1)[-1].strip()
            if re.fullmatch(r"[\w\u4e00-\u9fff .-]{1,32}", name) and name not in query and name not in cues:
                cues.append(name)
    return " ".join([query, *cues[:2], "取值依据与适用条件"])


def _prioritize(rows: list[dict], preferred: list[dict]) -> list[dict]:
    """每组先给尺寸原文或首条可定位原文，再给一条图线索，余项沿用检索顺序。"""
    docs = preferred or [next((r for r in rows if _is_document(r)), None)]
    graph = next((r for r in rows if r.get("kind") == "graph"), None)
    first = [r for r in (*docs, graph) if r]
    return first + [r for r in rows if r not in first]


def _evidence_rows(result: Any) -> list[dict[str, Any]]:
    """按返回片段绑定原文，禁止整批正文挂到第一条引用上。"""
    if not getattr(result, "ok", True):
        return []
    refs = getattr(result, "refs", []) or []
    hits = getattr(result, "hits", []) or []
    # 单查的 hits 保留原文排名，批查已将图线索纳入 hits。
    graph_hints = getattr(result, "graph_hints", None) or []
    if graph_hints:
        hits = [*hits, *graph_hints]
    if not hits:
        content = (getattr(result, "content", "") or "").strip()
        if not content:
            return []
        if getattr(result, "level", "") in ("local", "basic"):
            # SDK 回答即便附有参考书目也不是逐条原文，不能作为参数案例引用。
            return [{"doc_id": "knowledge-base", "location": "unknown", **snapshot(content)}]
        if not refs:
            return []
        if len(refs) == 1:
            parts = [content]
        elif getattr(result, "level", "") == "text":
            parts = content.partition("\n\n")[2].split("\n\n---\n\n")
        else:
            parts = []
        if len(parts) != len(refs):
            return []
        hits = [dict(ref, text=text) for ref, text in zip(refs, parts)]
    graph_refs = {(r.get("doc_id"), r.get("location")) for r in refs if r.get("kind") == "graph"}
    kb_for = {(r.get("doc_id"), r.get("location")): r.get("kb_id") for r in refs}
    rows = []
    for hit in hits:
        doc = str(hit.get("doc_id") or "").strip()
        loc = str(hit.get("location") or "").strip()
        text = str(hit.get("text") or "").strip()
        if doc in ("", "?") or loc in ("", "?") or not text:
            continue
        row = {"doc_id": doc, "location": loc, **snapshot(text)}
        kb = hit.get("kb_id") or kb_for.get((doc, loc))
        if kb:
            row["kb_id"] = str(kb)
        if (getattr(result, "level", "") == "graph" or hit.get("kind") == "graph"
                or (doc, loc) in graph_refs or doc == "kb-graph"):
            row["kind"] = "graph"
        elif hit.get("kind") == "doc":
            row["kind"] = "doc"
        if _is_document(row):
            notes = task_memory.tail_notes(text)
            if notes:
                row["tail_notes"] = notes
        rows.append(row)
    return rows
