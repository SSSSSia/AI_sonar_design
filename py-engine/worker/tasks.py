"""任务定义（T1.2 worker 骨架 / T1.3 起 A1–A3 固定管线任务注册处）。

- sonarcad.echo：T1.2 全链路验证载体（保留作联通性调试）。
- sonarcad.a1：A1 需求解析——读 IR0 快照 → A1Agent → IR1 快照（A-04/A-12）→ 会话 COMPLETE。
  （T1.4/T1.5 的 a2/a3 任务按同模式追加；固定管线由编排层驱动，A-01）

失败路径：回话 FAIL + 异常上抛（如实，A-16）；重试上限 A-13。
"""

from __future__ import annotations

import functools
import logging
import time

import httpx
from celery import shared_task
from celery.exceptions import Reject

from app_config import SERVICE_AUTH_HEADERS, TASK_MAX_RETRIES, WORKFLOW_BASE_URL
from worker.celery_app import celery_app

logger = logging.getLogger("sonarcad.worker")


def _fire_session_event(session_id: str, event: str) -> None:
    """回调 workflow 推进会话状态（内网直连 + 服务信任头）。失败仅记录：状态可由重试/对账收敛。"""
    try:
        resp = httpx.post(
            f"{WORKFLOW_BASE_URL}/api/v1/workflow/sessions/{session_id}/events",
            headers=SERVICE_AUTH_HEADERS,
            json={"event": event},
            timeout=15,
        )
        logger.info("session %s event %s -> %s", session_id, event, resp.status_code)
    except Exception as exc:
        logger.error("session %s event %s 回调失败: %s", session_id, event, exc)


def _record_trace(session_id: str, steps_builder) -> None:
    """溯源链写入（T2.4）降级策略：IR 快照（含四件套 trace_id）是权威出处，快照落库成功后
    链路表写入失败只记日志、不拖垮管线——trace API 无行即 404 如实，链路可由快照重建。
    """
    try:
        from storage import trace_store

        trace_store.record_steps(steps_builder())
    except Exception:
        logger.exception("session %s 溯源链写入失败（快照为权威出处，链路降级）", session_id)


def _notify_ir_updated(session_id: str, ir_type: str, version: int) -> None:
    """T4.1：快照落库后向 notify 发布 ir_updated（WS 推送为增强，失败仅记日志不拖垮管线）。"""
    try:
        from datetime import datetime, timezone

        from app_config import NOTIFY_BASE_URL

        httpx.post(
            f"{NOTIFY_BASE_URL}/internal/sessions/{session_id}/messages",
            headers=SERVICE_AUTH_HEADERS,
            json={
                "type": "ir_updated",
                "session_id": session_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "payload": {"ir_type": ir_type, "ir_version": str(version)},
            },
            timeout=3,
        )
    except Exception as exc:
        logger.warning("session %s ir_updated 发布失败（不影响管线）: %s", session_id, exc)


def _publish_log(session_id: str, level: str, message: str) -> None:
    """worker 关键步日志：落库留存（V11 session_logs，总览「全部日志」回看）+ notify 实时推送。

    发布失败仅记本地日志、不拖垮管线；权威记录仍是 IR 快照与溯源链（A-12）。
    """
    # 落库留存（V11 session_logs）：刷新/换机后总览「全部日志」仍可回看；
    # 遥测性质——失败仅记本地日志，不拖垮管线（与实时推送同语义）
    try:
        from storage import log_store

        log_store.append(session_id, level, message)
    except Exception as exc:
        logger.warning("session %s log 落库失败（不影响管线）: %s", session_id, exc)
    try:
        from datetime import datetime, timezone

        from app_config import NOTIFY_BASE_URL

        httpx.post(
            f"{NOTIFY_BASE_URL}/internal/sessions/{session_id}/messages",
            headers=SERVICE_AUTH_HEADERS,
            json={
                "type": "log",
                "session_id": session_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "payload": {"level": level, "text": message},  # 契约字段名：contracts/ws ws-message.schema.json
            },
            timeout=3,
        )
    except Exception as exc:
        logger.warning("session %s log 发布失败（不影响管线）: %s", session_id, exc)


def _a2_trace(ir2: dict, session_id: str) -> list[dict]:
    from storage import ir_store, trace_steps

    return trace_steps.build_a2_steps(ir2, ir_store.get_latest_snapshot_id(session_id, "IR2"), session_id)


# ---- 阶段耗时埋点（T10.1a 指标 + T10.3 stage_duration 双通道，PHASE-010）----
def _record_stage(session_id: str, stage: str, duration_s: float, ok: bool) -> None:
    """阶段收尾统一打点：Prometheus 直方图/计数 + session_logs kind='stage_duration' 行。

    只落库不推 WS（阶段耗时非运营事件，刷屏无益）；落库/打点失败均不拖垮管线（遥测纪律）。
    重试场景每条尝试各记一行——如实反映（A-16）。
    """
    try:
        from observability import metrics

        metrics.observe_agent_task(stage, duration_s, ok)
    except Exception:
        logger.debug("stage 指标打点失败", exc_info=True)
    try:
        from storage import log_store

        log_store.append(
            session_id, "info",
            f"[计时] {stage} 阶段耗时 {duration_s:.1f}s（{'成功' if ok else '失败'}）",
            kind="stage_duration",
        )
    except Exception as exc:
        logger.warning("session %s stage_duration 落库失败（不影响管线）: %s", session_id, exc)


def _agent_stage(stage: str):
    """Agent 任务阶段计时装饰器：包住任务体（含内部 try/except 转换），成功/失败都计时。"""

    def deco(func):
        @functools.wraps(func)
        def wrapper(self, session_id: str, *args, **kwargs):
            t0 = time.perf_counter()
            ok = False
            try:
                result = func(self, session_id, *args, **kwargs)
                ok = True
                return result
            finally:
                _record_stage(session_id, stage, time.perf_counter() - t0, ok)

        return wrapper

    return deco


def _a3_trace(ir3: dict, ir2: dict | None, session_id: str) -> list[dict]:
    from storage import ir_store, trace_steps

    return trace_steps.build_a3_steps(ir3, ir2, ir_store.get_latest_snapshot_id(session_id, "IR3"), session_id)


def _a4_trace(ir4: dict, ir2: dict | None, session_id: str) -> list[dict]:
    from storage import ir_store, trace_steps

    return trace_steps.build_a4_steps(ir4, ir2, ir_store.get_latest_snapshot_id(session_id, "IR4"), session_id)


def _a5_trace(ir5: dict, session_id: str) -> list[dict]:
    from storage import ir_store, trace_steps

    return trace_steps.build_a5_steps(ir5, ir_store.get_latest_snapshot_id(session_id, "IR5"), session_id)


@shared_task(bind=True, name="sonarcad.echo", max_retries=TASK_MAX_RETRIES)
def echo_task(self, session_id: str, payload: str = "") -> dict:
    """骨架验证任务：原样回显 payload，成功驱动会话 COMPLETE，失败 FAIL。"""
    try:
        result = {"session_id": session_id, "echo": payload, "worker": self.request.hostname}
        _fire_session_event(session_id, "COMPLETE")
        return result
    except Exception as exc:
        logger.exception("echo 任务失败 session=%s", session_id)
        _fire_session_event(session_id, "FAIL")
        raise


@shared_task(bind=True, name="sonarcad.a1", max_retries=TASK_MAX_RETRIES)
@_agent_stage("A1")
def a1_task(self, session_id: str) -> dict:
    """A1 需求解析：IR0 → IR1。重试语义：LLM/检索瞬时故障可重试（上限 A-13）。

    PHASE-006 会话选库：kb_ids 非空 → 定向检索；空 → Agent 库路由自主圈定（依据留痕 IR1.kb_selection）。
    """
    try:
        from agents.a1_requirement.agent import A1Agent
        from ir_contract import IrContractError
        from knowledge.service import get_knowledge_service
        from llm.adapter import llm_adapter
        from storage import ir_store, session_meta

        # 任务开始即标记阶段（运行中/失败归位正确，RETRY 按此重派）
        ir_store.update_stage(session_id, "A1")

        ir0 = ir_store.get_latest_snapshot(session_id, "IR0")
        if ir0 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR0 快照，无法执行 A1")
        kb_ids = session_meta.get_kb_ids(session_id)
        svc = get_knowledge_service()
        # T14.8（审查问题 9c）：auto 模式选库**先于检索**——用 IR0 需求文本逐库探测
        # 圈定范围，A1 检索在选定范围内进行；留痕即本次真正使用的范围（此前检索后才
        # route_bases 纯留痕，路由结果不约束检索，范围审计语义失真）。
        auto_selection: dict | None = None
        if not kb_ids:
            try:
                auto_selection = svc.route_bases(_probe_queries(ir0))
                picked = [b["kb_id"] for b in auto_selection.get("bases", []) if b.get("selected")]
                kb_ids = picked or None  # 全部零命中兜底=全部库（fallback_all 已在留痕标注）
            except Exception as exc:
                logger.warning("session %s 库路由失败（退化为无范围检索，留痕缺失如实）: %s",
                               session_id, exc)
        if kb_ids:
            _publish_log(session_id, "info", f"A1 开始：读取 IR0，检索知识库范围（{len(kb_ids)} 个）并解析需求")
        else:
            _publish_log(session_id, "info", "A1 开始：读取 IR0，无可用知识库范围，无范围检索并解析需求")

        agent = A1Agent(llm=llm_adapter, kb_batch=svc.query_batch)
        try:
            ir1 = agent.run(ir0, kb_ids=kb_ids)
        except IrContractError as exc:
            # 契约失败不重试（重试也是同样输出）——如实失败
            raise RuntimeError(f"A1 输出未过 IR1 契约: {exc}") from exc

        # 库选择留痕（A-02/A-16）：manual 用会话选定；auto 用检索前路由结果（与真实
        # 使用范围一致）；auto 路由失败 → 留痕缺失如实（不伪造）
        if auto_selection is not None:
            ir1["kb_selection"] = auto_selection
        elif kb_ids:
            ir1["kb_selection"] = {
                "mode": "manual",
                "bases": [{"kb_id": k, "kb_name": _kb_name(k), "hits": -1, "selected": True}
                          for k in kb_ids],
            }

        version = ir_store.save_snapshot(session_id, "IR1", ir1, created_by="A1")
        ir_store.update_stage(session_id, "A1")
        _notify_ir_updated(session_id, "IR1", version)
        _publish_log(session_id, "ok", f"A1 完成：IR1 v{version}（{len(ir1.get('sub_queries', []))} 条子查询）")
        _fire_session_event(session_id, "STAGE_DONE")
        return {"session_id": session_id, "ir": "IR1", "version": version}
    except Exception as exc:
        logger.exception("a1 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A1 失败：{exc}")
        _fire_session_event(session_id, "FAIL")
        raise


def _kb_name(kb_id: str) -> str:
    """库名（留痕展示用）；查不到返回短 id，不阻塞管线。"""
    try:
        from storage import kb_store

        base = kb_store.get_base(kb_id)
        return base["name"] if base else kb_id[:8]
    except Exception:
        return kb_id[:8]


def _probe_queries(ir0: dict) -> list[str]:
    """auto 选库探测查询（T14.8）：IR0 原始需求文本切段——检索发生在 A1 之前，
    此时还没有 sub_queries，用需求原文逐段探测（每段独立计 hit，合并圈定范围）。"""
    raw = str((ir0 or {}).get("raw_text") or "")
    segments = [s.strip() for s in raw.replace("。", "\n").replace("；", "\n").split("\n")]
    return [s for s in segments if len(s) >= 6][:5] or ([raw.strip()] if raw.strip() else [])


@shared_task(bind=True, name="sonarcad.a2", max_retries=TASK_MAX_RETRIES)
@_agent_stage("A2")
def a2_task(self, session_id: str) -> dict:
    """A2 方案生成：IR1 → IR2。公式参数由 solver 计算（A-07），LLM 仅文档组织。"""
    try:
        from agents.a2_scheme.agent import A2Agent
        from ir_contract import IrContractError
        from llm.adapter import llm_adapter
        from storage import ir_store

        # 任务开始即标记阶段（运行中/失败归位正确，RETRY 按此重派）
        ir_store.update_stage(session_id, "A2")

        ir1 = ir_store.get_latest_snapshot(session_id, "IR1")
        if ir1 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR1 快照，无法执行 A2")
        _publish_log(session_id, "info", "A2 开始：由 IR1 生成参数方案（公式参数走 solver 计算）")

        ir2 = A2Agent(llm=llm_adapter).run(ir1)
        # A-06 补强断言：契约校验外再确认四件套非空（防御未来 schema 放松）
        for p in ir2["parameters"]:
            if not all(str(p.get(k, "")).strip() for k in ("source_type", "source_ref", "derivation", "trace_id")):
                raise RuntimeError(f"参数 {p.get('id')} 四件套不完整")

        version = ir_store.save_snapshot(session_id, "IR2", ir2, created_by="A2")
        _record_trace(session_id, lambda: _a2_trace(ir2, session_id))
        ir_store.update_stage(session_id, "A2")
        _notify_ir_updated(session_id, "IR2", version)
        _publish_log(session_id, "ok", f"A2 完成：IR2 v{version}（{len(ir2['parameters'])} 参数，四件套齐全）")
        _fire_session_event(session_id, "STAGE_DONE")
        return {"session_id": session_id, "ir": "IR2", "version": version}
    except Exception as exc:
        logger.exception("a2 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A2 失败：{exc}")
        _fire_session_event(session_id, "FAIL")
        raise


@shared_task(bind=True, name="sonarcad.a3", max_retries=0)
@_agent_stage("A3")
def a3_task(self, session_id: str) -> dict:
    """A3 CAD 建模：IR2 → IR3（沙箱出 STEP 落 MinIO）。

    重试为 0：修复循环已在任务内部有界收敛（A-13），任务级重试只会重复同样的 LLM 输出；
    失败如实 FAIL（审阅关驳回回环由 workflow 裁决驱动，T2.2）。
    阶段 2 编排：完成后发 STAGE_DONE，由 workflow 派发 A4（A3 不再直接终止管线）。
    """
    try:
        from agents.a3_cad.agent import A3Agent
        from app_config import CAD_EXECUTE_TIMEOUT_S, CAD_FIX_MAX_ROUNDS
        from llm.adapter import llm_adapter
        from storage import ir_store

        # 任务开始即标记阶段（运行中/失败归位正确，RETRY 按此重派）
        ir_store.update_stage(session_id, "A3")

        ir2 = ir_store.get_latest_snapshot(session_id, "IR2")
        if ir2 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR2 快照，无法执行 A3")
        # T19.6（ADR-019 决策 5）：重派采样序号=既有 IR3 快照数（含已失效）——首派 0
        # （键材料不变），gate 驳回/RETRY 重派≥1（换键必 miss→换新采样，缓存回声根治）
        attempt = ir_store.count_snapshots(session_id, "IR3")
        _publish_log(session_id, "info",
                     f"A3 开始（attempt={attempt}）：生成 CadQuery 脚本并在沙箱执行（失败自动进入修复循环）")

        ir3 = A3Agent(
            llm=llm_adapter,
            fix_max_rounds=CAD_FIX_MAX_ROUNDS,
            execute_timeout_s=CAD_EXECUTE_TIMEOUT_S,
        ).run(session_id, ir2, attempt=attempt)

        version = ir_store.save_snapshot(session_id, "IR3", ir3, created_by="A3")
        _record_trace(session_id, lambda: _a3_trace(ir3, ir2, session_id))
        ir_store.update_stage(session_id, "A3")
        _notify_ir_updated(session_id, "IR3", version)
        step = ir3.get("step_file") or {}
        _publish_log(session_id, "ok", f"A3 完成：IR3 v{version}（STEP 已落 MinIO：{step.get('object_key', '—')}）")
        _fire_session_event(session_id, "STAGE_DONE")
        return {"session_id": session_id, "ir": "IR3", "version": version}
    except Exception as exc:
        logger.exception("a3 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A3 失败：{exc}")
        _fire_session_event(session_id, "FAIL")
        raise


@shared_task(bind=True, name="sonarcad.a4", max_retries=TASK_MAX_RETRIES)
@_agent_stage("A4")
def a4_task(self, session_id: str) -> dict:
    """A4 合规校验：IR2 + IR3 → IR4（纯确定性，无 LLM；A-09 只出报告不改参数）。

    编排接线（T2.2）：A4 完成由 workflow 在 STAGE_DONE 分支暂停 gate2 人工裁决。
    """
    try:
        from agents.a4_validation.agent import A4Agent
        from ir_contract import IrContractError
        from storage import ir_store

        # 任务开始即标记阶段（运行中/失败归位正确，RETRY 按此重派）
        ir_store.update_stage(session_id, "A4")

        ir2 = ir_store.get_latest_snapshot(session_id, "IR2")
        ir3 = ir_store.get_latest_snapshot(session_id, "IR3")
        if ir2 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR2 快照，无法执行 A4")
        if ir3 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR3 快照，无法执行 A4")

        try:
            ir4 = A4Agent().run(ir2, ir3)
        except IrContractError as exc:
            raise RuntimeError(f"A4 输出未过 IR4 契约: {exc}") from exc

        version = ir_store.save_snapshot(session_id, "IR4", ir4, created_by="A4")
        _record_trace(session_id, lambda: _a4_trace(ir4, ir2, session_id))
        ir_store.update_stage(session_id, "A4")
        _notify_ir_updated(session_id, "IR4", version)
        issues = ir4.get("issues") or []
        n_err = sum(1 for i in issues if i.get("severity") == "error")
        n_warn = sum(1 for i in issues if i.get("severity") == "warning")
        level = "error" if ir4.get("overall") == "fail" else "ok"
        _publish_log(session_id, level, f"A4 完成：IR4 v{version}（overall={ir4.get('overall', '—')}，error={n_err} warning={n_warn}）")
        _fire_session_event(session_id, "STAGE_DONE")
        return {"session_id": session_id, "ir": "IR4", "version": version}
    except Exception as exc:
        logger.exception("a4 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A4 失败：{exc}")
        _fire_session_event(session_id, "FAIL")
        raise


@shared_task(bind=True, name="sonarcad.a5", max_retries=0)
@_agent_stage("A5")
def a5_task(self, session_id: str) -> dict:
    """A5 知识沉淀：IR1 + IR2 + IR4 → IR5（pending 候选，A-10 绝不直接写图谱）。

    链尾任务：完成后发 COMPLETE 终止管线（gate2 批准后由 workflow 派发，T2.2）。
    知识回写走 /knowledge/writeback（人工确认后），不在本任务内。
    重试为 0：候选生成失败多为输入快照缺失，重试无意义。
    """
    try:
        from agents.a5_knowledge.agent import A5Agent
        from ir_contract import IrContractError
        from knowledge.service import get_knowledge_service
        from llm.adapter import llm_adapter
        from storage import ir_store
        from storage.neo4j_store import Neo4jStore

        # 任务开始即标记阶段（运行中/失败归位正确，RETRY 按此重派）
        ir_store.update_stage(session_id, "A5")

        ir1 = ir_store.get_latest_snapshot(session_id, "IR1")
        ir2 = ir_store.get_latest_snapshot(session_id, "IR2")
        ir4 = ir_store.get_latest_snapshot(session_id, "IR4")
        if ir2 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR2 快照，无法执行 A5")
        if ir4 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR4 快照，无法执行 A5")

        graph = Neo4jStore()
        if not graph.available():
            logger.warning("A5：Neo4j 不可达，知识去重仅 KB 文本级（如实降级）")
            _publish_log(session_id, "warn", "A5：Neo4j 不可达，知识去重降级为 KB 文本级比对")
            graph = None
        else:
            _publish_log(session_id, "info", "A5 开始：从 IR1/IR2/IR4 提炼知识候选（pending，不入图）")

        try:
            # T14.8（审查问题 10）：候选绑定来源版本（旧报告对应的参数不能借新报告入库）
            source_refs = {
                "ir2_version": ir_store.get_latest_version(session_id, "IR2"),
                "ir4_version": ir_store.get_latest_version(session_id, "IR4"),
            }
            ir5 = A5Agent(
                llm=llm_adapter, kb=get_knowledge_service(), graph=graph,
            ).run(ir1, ir2, ir4, source_refs=source_refs)
        except IrContractError as exc:
            raise RuntimeError(f"A5 输出未过 IR5 契约: {exc}") from exc

        version = ir_store.save_snapshot(session_id, "IR5", ir5, created_by="A5")
        _record_trace(session_id, lambda: _a5_trace(ir5, session_id))
        ir_store.update_stage(session_id, "A5")
        _notify_ir_updated(session_id, "IR5", version)
        _publish_log(session_id, "ok", f"A5 完成：IR5 v{version}（{len(ir5['candidates'])} 条候选待人工确认）")
        _fire_session_event(session_id, "COMPLETE")
        return {
            "session_id": session_id, "ir": "IR5", "version": version,
            "candidates": len(ir5["candidates"]),
        }
    except Exception as exc:
        logger.exception("a5 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A5 失败：{exc}")
        _fire_session_event(session_id, "FAIL")
        raise


@shared_task(bind=True, name="sonarcad.kb_extract", max_retries=0)
def kb_extract_task(self, doc_id: str, entity_types: list[str] | None = None) -> dict:
    """KB 本体抽取异步任务（T3.2，§6 ④）：大文档逐 chunk 并行 LLM 抽取。

    重试为 0：单 chunk 失败已在任务内如实跳过，整体重试只会重复同样输出；
    结果（pending 状态）落 kb_extractions，人工确认后才入图。
    """
    from kb.extractor import extract_from_chunks
    from llm.adapter import llm_adapter
    from storage import kb_store

    doc = kb_store.get_document(doc_id)
    if doc is None:
        raise RuntimeError(f"KB 文档不存在: {doc_id}")
    chunks = kb_store.get_chunks(doc_id)
    if not chunks:
        raise RuntimeError(f"KB 文档无 chunks: {doc_id}")

    import app_config

    items = extract_from_chunks(
        chunks, llm_adapter, entity_types, max_workers=app_config.KB_EXTRACT_WORKERS,
    )
    n = kb_store.replace_extractions(doc_id, items)
    logger.info("kb_extract 完成 doc=%s: %d 条抽取（pending）", doc_id, n)
    return {"doc_id": doc_id, "extractions": n}


@shared_task(bind=True, name="sonarcad.ref_validate", max_retries=0)
def ref_validate_task(self, record_id: str) -> dict:
    """范例上传自动验证（T19.5，ADR-019 决策 4）：script=沙箱重放+连通必检+几何实测；
    recipe=参数族抽样验证（sample_validate_source）。报告写 ref_scripts.validation jsonb
    （running→passed/failed），人工 confirm 时作为入库裁决证据（A-11 不变——验证不达标
    不拦截 confirm，只让证据在人工面前）。
    重试为 0：验证失败如实写 failed 报告（A-16），重试只会重复同样输出。"""
    from cad_engine import quality, recipe, sandbox
    from storage import object_store, ref_store

    row = ref_store.get_row(record_id)
    if row is None:
        raise RuntimeError(f"范例登记不存在: {record_id}")
    kind = str(row.get("kind") or "script")
    try:
        content = object_store.download_text(row["bucket"], row["object_key"])
        if kind == "recipe":
            report = recipe.sample_validate_source(content, origin=str(row["ref_id"]))
            report.update({"kind": "recipe",
                           "status": "passed" if report.get("all_pass") else "failed"})
        else:
            replay = sandbox.run_in_subprocess(content, time_limit_s=120)
            entry: dict[str, Any] = {"kind": "script",
                                     "sandbox_ok": bool(replay.get("ok")),
                                     "auto_exported": bool(replay.get("auto_exported"))}
            if replay.get("ok") and replay.get("step_files"):
                conn = quality.check_connectivity(replay["step_files"][0])
                meas = quality.measure_step(replay["step_files"][0])
                entry["connectivity"] = {k: conn.get(k) for k in
                                         ("solids", "valid", "components", "connected",
                                          "min_pair_overlap_ratio")}
                entry["measure"] = {k: meas.get(k) for k in
                                    ("overall_bbox_mm", "overall_volume_mm3", "part_count")}
                entry["pass"] = bool(conn.get("connected") is True and conn.get("valid"))
            else:
                entry["pass"] = False
                entry["error"] = str(replay.get("error") or "未产出 STEP")[:200]
            report = {**entry, "status": "passed" if entry.get("pass") else "failed"}
    except Exception as exc:  # noqa: BLE001 - 验证器自身异常如实落 failed 报告（A-16）
        report = {"status": "failed", "kind": kind, "error": f"{type(exc).__name__}: {exc}"[:200]}
    updated = ref_store.set_validation(record_id, report) or {}
    logger.info("ref_validate 完成 %s: status=%s", record_id, report.get("status"))
    return {"record_id": record_id, "status": report.get("status"),
            "validation": updated.get("validation")}


@shared_task(bind=True, name="sonarcad.kb_build", max_retries=TASK_MAX_RETRIES)
def kb_build_task(self, doc_ids: list[str] | None = None) -> dict:
    """KB 索引异步构建（T3.2，§6 ⑤）：向量层/图谱层/语料层逐层如实构建。

    增量语义：doc_ids 缺省只处理未 indexed 文档（§6 ⑥）。
    与设计会话解耦——不发会话事件；进度经任务状态 + kb_documents.status/build_detail 可查。
    """
    from kb import index_build

    result = index_build.build_documents(doc_ids)
    logger.info("kb_build 完成: total=%s indexed=%s", result["total"], result["indexed"])
    return result


@shared_task(bind=True, name="sonarcad.always_fail", max_retries=0)
def always_fail_task(self, session_id: str = "") -> dict:
    """死信队列验证任务：必然失败、不重试，Reject(requeue=False) 进入 sonarcad.dlq（A-13 验收用）。

    业务任务的重试上限耗尽后也应走同样路径：进死信隔离，人工排查可重放，不静默丢弃。
    """
    _fire_session_event(session_id, "FAIL")
    raise Reject(requeue=False)
