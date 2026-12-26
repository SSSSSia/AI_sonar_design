"""工作流派发的 A1–A5 绑定输入版本。已提交的结果用 STAGE_DONE 通知，禁止再次计算。"""

from __future__ import annotations

import functools
import logging
import time

import httpx
from celery import shared_task
from celery.exceptions import Reject

from app_config import SERVICE_AUTH_HEADERS, TASK_MAX_RETRIES, WORKFLOW_BASE_URL
from worker.celery_app import celery_app
from observability import agent_trace
from storage import rework, stage_delivery

logger = logging.getLogger("sonarcad.worker")


def _callback_failure(resp: httpx.Response, *, notify: bool = False) -> str | None:
    """workflow 的成功码为整数 0；notify 的内部发布接口单独使用 accepted。"""
    if not 200 <= resp.status_code < 300:
        return f"HTTP {resp.status_code}"
    try:
        body = resp.json()
    except ValueError:
        return "响应不是 JSON"
    if not isinstance(body, dict):
        return "响应格式异常"
    if notify:
        return None if body.get("accepted") is True else "通知未确认接收"
    code = body.get("code")
    if type(code) is not int:  # false 不得当作整数 0 接受
        return "缺少有效业务码"
    return None if code == 0 else f"业务码 {code}"


def _fire_session_event(session_id: str, event: str, *, stage: str | None = None,
                        version: int | None = None, input_id: str | None = None) -> bool:
    """只有建连失败时可短暂重试。STAGE_DONE 可能派发下一个任务，不能重复提交。

    计算结果与状态推进分别留痕。响应缺失时不抛入任务的 FAIL 分支，以免覆盖已推进的状态。
    """
    payload = {"event": event}
    if event == "STAGE_DONE":
        if stage not in ("A1", "A2", "A3", "A4", "A5") or type(version) is not int or version < 1:
            logger.error("session %s 完成事件缺少有效阶段或产物版本，未发送", session_id)
            return False
        payload.update(stage=stage, version=version)
    elif event == "FAIL":
        if stage not in ("A1", "A2", "A3", "A4", "A5") or not input_id:
            logger.error("session %s 缺少失败阶段的输入版本，未发送", session_id)
            return False
        payload.update(stage=stage, input_id=input_id)
    for attempt in range(3):
        try:
            resp = httpx.post(
                f"{WORKFLOW_BASE_URL}/api/v1/workflow/sessions/{session_id}/events",
                headers=SERVICE_AUTH_HEADERS,
                json=payload,
                timeout=httpx.Timeout(15, connect=3),
            )
            reason = _callback_failure(resp)
            if reason is None:
                logger.info("session %s event %s 已确认（第 %d 次）", session_id, event, attempt + 1)
                return True
            break
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            reason = f"未建立连接，{type(exc).__name__}"
            if attempt < 2:
                logger.warning("session %s event %s %s，准备重连", session_id, event, reason)
                time.sleep(0.5 * (attempt + 1))
        except Exception as exc:
            # 写入、读取、响应解析失败时不可确认服务端是否已派发。避免记录响应正文或鉴权头。
            reason = type(exc).__name__
            break
    if event == "STAGE_DONE":
        message = (f"{stage} v{version} 结果已保存，工作流回调未确认（{reason}）。"
                   "请刷新会话。如仍停在本阶段，请核对版本并使用恢复进度，避免重复计算。")
    else:
        message = (f"工作流回调 {event} 未确认（{reason}）。请刷新查看当前阶段和最新产物，"
                   "若流程未推进，请核对工作流服务日志，避免重复提交。")
    logger.error("session %s %s", session_id, message)
    _publish_log(session_id, "error", message)
    return False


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

        resp = httpx.post(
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
        if reason := _callback_failure(resp, notify=True):
            logger.warning("session %s ir_updated 通知未确认：%s", session_id, reason)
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

        resp = httpx.post(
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
        if reason := _callback_failure(resp, notify=True):
            logger.warning("session %s log 通知未确认：%s", session_id, reason)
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
        @agent_trace.traced("stage." + stage)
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


class CallbackUnconfirmed(RuntimeError):
    """产物已保存，工作流暂未确认推进。不能上报计算失败或重新执行模型。"""


def _complete(sid: str, stage: str, version: int) -> None:
    if not _fire_session_event(sid, "STAGE_DONE", stage=stage, version=version):
        raise CallbackUnconfirmed(f"{stage} v{version} 快照已保存，等待工作流对账")


def _report_failure(job, exc: Exception) -> None:
    send_failure = job.fail()
    logger.exception("%s 任务失败 session=%s", job.stage, job.sid)
    _publish_log(job.sid, "error", f"{job.stage} 失败：{exc}")
    if send_failure:
        _fire_session_event(job.sid, "FAIL", stage=job.stage, input_id=job.input_id)
    else:
        _publish_log(job.sid, "warn", "复验未完成，已返回审阅关②，可核对参数后重试。")


def _review_bound(stage: str):
    """首派按输入、返工按裁决绑定。消息 ID 与 workflow_outbox.id 对应。"""
    def decorate(fn):
        @functools.wraps(fn)
        def invoke(self, session_id: str, review_id: str | None = None,
                   input_id: str | None = None, ir2_id: str | None = None):
            task_id = getattr(self.request, "id", None)
            outcome = "failed"
            logger.info("task_id=%s session=%s stage=%s input_id=%s review=%s",
                        task_id, session_id, stage, input_id, review_id)
            try:
                if review_id is not None:
                    if not isinstance(review_id, str) or not review_id.strip():
                        raise ValueError("返工裁决号不能为空")
                    if stage not in ("A1", "A2", "A3") or input_id is not None or ir2_id is not None:
                        raise ValueError("无效的返工消息")
                    job = rework.Rework(session_id, stage, review_id)
                    with rework.claim(job) as (data, revision):
                        _publish_log(session_id, "info", f"{stage} 使用返工裁决 {review_id[:8]}，请复核新产物")
                        result = fn(self, session_id, job=job, data=data, revision=revision)
                elif stage == "A3":
                    result = fn(self, session_id, input_id=input_id)
                else:
                    with stage_delivery.claim(session_id, stage, input_id, ir2_id) as job:
                        if job.existing_version is not None:
                            _complete(session_id, stage, job.existing_version)
                            outcome = "reconciled"
                            return {"session_id": session_id, "skipped": True,
                                    "reconciled": True, "version": job.existing_version}
                        data = job.inputs["IR" + str(int(stage[1]) - 1)]
                        result = fn(self, session_id, job=job, data=data)
                outcome = "skipped" if result.get("skipped") else "completed"
                return result
            except rework.Superseded:
                outcome = "skipped"
                return {"session_id": session_id, "skipped": True, "review_id": review_id}
            except CallbackUnconfirmed:
                outcome = "callback_unconfirmed"
                raise
            finally:
                logger.info("task_id=%s session=%s stage=%s outcome=%s", task_id, session_id, stage, outcome)
        return invoke
    return decorate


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
    """调试队列仅回显，不能改变设计会话状态。"""
    return {"session_id": session_id, "echo": payload, "worker": self.request.hostname}


@shared_task(bind=True, name="sonarcad.a1", max_retries=TASK_MAX_RETRIES)
@_review_bound("A1")
@_agent_stage("A1")
def a1_task(self, session_id: str, *, job, data, revision="") -> dict:
    """A1 需求解析：IR0 → IR1。重试语义：LLM/检索瞬时故障可重试（上限 A-13）。

    PHASE-006 会话选库：kb_ids 非空 → 定向检索；空 → Agent 库路由自主圈定（依据留痕 IR1.kb_selection）。
    """
    try:
        from agents.a1_requirement.agent import A1Agent
        from ir_contract import IrContractError
        from knowledge.service import get_knowledge_service
        from llm.adapter import llm_adapter
        from storage import ir_store, session_meta

        if data is None:
            raise RuntimeError(f"session {session_id} 缺少 IR0 快照，无法执行 A1")
        ir0 = ir_store.effective_ir0_for_retrieval(session_id, data)
        kb_ids = session_meta.get_kb_ids(session_id, strict=True)
        svc = get_knowledge_service()
        # T14.8（审查问题 9c）：auto 模式选库**先于检索**——用 IR0 需求文本逐库探测
        # 圈定范围，A1 检索在选定范围内进行；留痕即本次真正使用的范围（此前检索后才
        # route_bases 纯留痕，路由结果不约束检索，范围审计语义失真）。
        auto_selection: dict | None = None
        if not kb_ids:
            try:
                probes = _probe_queries(ir0)
                if revision:
                    focus = " ".join(revision.split())[:180]
                    probes = list(dict.fromkeys([focus, *probes]))[:5]
                auto_selection = svc.route_bases(probes)
                picked = [b["kb_id"] for b in auto_selection.get("bases", []) if b.get("selected")]
                kb_ids = picked or None  # 全部零命中兜底=全部库（fallback_all 已在留痕标注）
            except Exception as exc:
                raise RuntimeError("知识库路由失败，未扩大检索范围，请重试") from exc
        if kb_ids:
            _publish_log(session_id, "info", f"A1 开始：读取 IR0，检索知识库范围（{len(kb_ids)} 个）并解析需求")
        else:
            _publish_log(session_id, "info", "A1 开始：读取 IR0，无可用知识库范围，无范围检索并解析需求")

        agent = A1Agent(llm=llm_adapter, kb_batch=svc.query_batch)
        try:
            ir1 = agent.run(ir0, kb_ids=kb_ids, revision=revision)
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

        from services import design_memory
        ir1 = design_memory.record_selection(ir0, ir1)
        version = job.save(ir1)
        # 产物落库后前端可能先完成对账，不能再把 current_stage 写回刚结束的阶段。
        _notify_ir_updated(session_id, "IR1", version)
        trace = ir1.get("retrieval_trace", [])
        pending = sum(t["decision"] == "review" for t in trace)
        extra = sum(max(0, len(t["attempts"]) - 1) for t in trace)
        if trace:
            _publish_log(session_id, "warn" if pending else "info",
                         f"检索补查 {extra} 次，{pending} 项未定位原文，请在方案审阅时核对。")
        _publish_log(session_id, "ok", f"A1 完成：IR1 v{version}（{len(ir1.get('sub_queries', []))} 条子查询）")
    except rework.Superseded:
        raise
    except Exception as exc:
        _report_failure(job, exc)
        raise
    _complete(session_id, "A1", version)
    return {"session_id": session_id, "ir": "IR1", "version": version}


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
@_review_bound("A2")
@_agent_stage("A2")
def a2_task(self, session_id: str, *, job, data, revision="") -> dict:
    """A2 方案生成：IR1 → IR2。公式参数由 solver 计算（A-07），LLM 仅文档组织。"""
    try:
        from agents.a2_scheme.agent import A2Agent
        from llm.adapter import llm_adapter

        ir1 = data
        if ir1 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR1 快照，无法执行 A2")
        _publish_log(session_id, "info", "A2 开始：由 IR1 生成参数方案（公式参数走 solver 计算）")

        ir2 = A2Agent(llm=llm_adapter).run(ir1, revision=revision)
        # A-06 补强断言：契约校验外再确认四件套非空（防御未来 schema 放松）
        for p in ir2["parameters"]:
            if not all(str(p.get(k, "")).strip() for k in ("source_type", "source_ref", "derivation", "trace_id")):
                raise RuntimeError(f"参数 {p.get('id')} 四件套不完整")

        from services import design_memory
        ir2 = design_memory.compare(ir1, ir2)
        version = job.save(ir2)
        _record_trace(session_id, lambda: _a2_trace(ir2, session_id))
        _notify_ir_updated(session_id, "IR2", version)
        if ir2.get("task_memory", {}).get("context_gaps"):
            _publish_log(session_id, "warn", "部分尺寸原文未完整进入取值核验，请查看审阅页的漏核提醒。")
        if ir2.get("parameter_reviews"):
            _publish_log(session_id, "warn", f"有 {len(ir2['parameter_reviews'])} 项参数待核对，请查看方案审阅。")
        _publish_log(session_id, "ok", f"A2 完成：IR2 v{version}（{len(ir2['parameters'])} 参数，四件套齐全）")
    except rework.Superseded:
        raise
    except Exception as exc:
        _report_failure(job, exc)
        raise
    _complete(session_id, "A2", version)
    return {"session_id": session_id, "ir": "IR2", "version": version}


@shared_task(bind=True, name="sonarcad.a3", max_retries=0)
@_review_bound("A3")
def a3_task(self, session_id: str, *, job=None, data=None, revision="", input_id=None) -> dict:
    """A3 内部修复有界。首派与返工都先核对所属输入，已完成的消息不重新生成。"""
    from storage import a3_delivery

    if job is not None:
        return _run_a3(self, session_id, job, data, revision)
    try:
        with a3_delivery.claim_initial(session_id, input_id) as (initial, ir2):
            return _run_a3(self, session_id, initial, ir2, "")
    except rework.Superseded:
        logger.info("忽略已过期、重复或执行中的 A3 首派 session=%s", session_id)
        return {"session_id": session_id, "skipped": True}


@_agent_stage("A3")
def _run_a3(self, session_id, job, ir2, revision):
    from storage import a3_delivery, ir_store, object_store

    try:
        from agents.a3_cad.agent import A3Agent
        from app_config import CAD_EXECUTE_TIMEOUT_S, CAD_FIX_MAX_ROUNDS
        from llm.adapter import llm_adapter

        if ir2 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR2 快照，无法执行 A3")
        if any(row.get("reason") == "conflict" for row in ir2.get("parameter_reviews") or []):
            raise RuntimeError("方案有未解决的参数冲突，不能开始建模")
        # 保留所有历史采样（含已失效），仅复核通过的消息进入模型。
        attempt = ir_store.count_snapshots(session_id, "IR3")
        _publish_log(session_id, "info",
                     f"A3 开始（attempt={attempt}）：生成 CadQuery 脚本并在沙箱执行（配方失败停止，脚本失败尝试修复）")

        with object_store.a3_artifacts(session_id) as objects:
            ir3 = A3Agent(
                llm=llm_adapter,
                fix_max_rounds=CAD_FIX_MAX_ROUNDS,
                execute_timeout_s=CAD_EXECUTE_TIMEOUT_S,
            ).run(session_id, ir2, attempt=attempt, revision=revision)
            version = a3_delivery.commit(job, ir3, objects)
    except rework.Superseded:
        raise
    except a3_delivery.CommitUnknown as exc:
        _publish_log(session_id, "error", str(exc))
        raise
    except Exception as exc:
        if isinstance(job, a3_delivery.Initial):
            send_failure = job.fail()
        elif not job.current():
            raise rework.Superseded from exc
        else:
            send_failure = True
        logger.exception("a3 任务失败 session=%s", session_id)
        _publish_log(session_id, "error", f"A3 失败：{exc}")
        if send_failure:
            _fire_session_event(session_id, "FAIL", stage="A3", input_id=job.input_id)
        else:
            _publish_log(session_id, "warn", "正向更新建模未完成，已返回审阅关②，可核对参数后重试。")
        raise

    # 结果提交后不再进入失败补偿。回调丢失时沿用 workflow 对账，不重算或误发 FAIL。
    _record_trace(session_id, lambda: _a3_trace(ir3, ir2, session_id))
    _notify_ir_updated(session_id, "IR3", version)
    step = ir3["step_file"]
    _publish_log(session_id, "ok", f"A3 完成：IR3 v{version}（STEP 已落 MinIO：{step['object_key']}）")
    _complete(session_id, "A3", version)
    return {"session_id": session_id, "ir": "IR3", "version": version}


@shared_task(bind=True, name="sonarcad.a4", max_retries=TASK_MAX_RETRIES)
@_review_bound("A4")
@_agent_stage("A4")
def a4_task(self, session_id: str, *, job, data) -> dict:
    """A4 合规校验：IR2 + IR3 → IR4（纯确定性，无 LLM；A-09 只出报告不改参数）。

    编排接线（T2.2）：A4 完成由 workflow 在 STAGE_DONE 分支暂停 gate2 人工裁决。
    """
    try:
        from agents.a4_validation.agent import A4Agent
        from ir_contract import IrContractError
        ir2, ir3 = job.inputs["IR2"], data
        if ir2 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR2 快照，无法执行 A4")
        if ir3 is None:
            raise RuntimeError(f"session {session_id} 缺少 IR3 快照，无法执行 A4")

        try:
            ir4 = A4Agent().run(ir2, ir3)
        except IrContractError as exc:
            raise RuntimeError(f"A4 输出未过 IR4 契约: {exc}") from exc

        version = job.save(ir4)
        _record_trace(session_id, lambda: _a4_trace(ir4, ir2, session_id))
        _notify_ir_updated(session_id, "IR4", version)
        issues = ir4.get("issues") or []
        n_err = sum(1 for i in issues if i.get("severity") == "error")
        n_warn = sum(1 for i in issues if i.get("severity") == "warning")
        level = "error" if ir4.get("overall") == "fail" else "ok"
        _publish_log(session_id, level, f"A4 完成：IR4 v{version}（overall={ir4.get('overall', '—')}，error={n_err} warning={n_warn}）")
    except rework.Superseded:
        raise
    except Exception as exc:
        _report_failure(job, exc)
        raise
    _complete(session_id, "A4", version)
    return {"session_id": session_id, "ir": "IR4", "version": version}


@shared_task(bind=True, name="sonarcad.a5", max_retries=0)
@_review_bound("A5")
@_agent_stage("A5")
def a5_task(self, session_id: str, *, job, data) -> dict:
    """A5 知识沉淀：IR1 + IR2 + IR4 → IR5（pending 候选，A-10 绝不直接写图谱）。

    链尾任务：完成后与其他阶段一样发带版本的 STAGE_DONE，支持按已保存产物恢复。
    知识回写走 /knowledge/writeback（人工确认后），不在本任务内。
    重试为 0：候选生成失败多为输入快照缺失，重试无意义。
    """
    try:
        from agents.a5_knowledge.agent import A5Agent
        from ir_contract import IrContractError
        from knowledge.service import get_knowledge_service
        from llm.adapter import llm_adapter
        from storage.neo4j_store import Neo4jStore

        ir1, ir2, ir4 = job.inputs["IR1"], job.inputs["IR2"], data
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
                "ir2_version": job.versions["IR2"],
                "ir4_version": job.versions["IR4"],
            }
            ir5 = A5Agent(
                llm=llm_adapter, kb=get_knowledge_service(), graph=graph,
            ).run(ir1, ir2, ir4, source_refs=source_refs)
        except IrContractError as exc:
            raise RuntimeError(f"A5 输出未过 IR5 契约: {exc}") from exc

        version = job.save(ir5)
        _record_trace(session_id, lambda: _a5_trace(ir5, session_id))
        _notify_ir_updated(session_id, "IR5", version)
        _publish_log(session_id, "ok", f"A5 完成：IR5 v{version}（{len(ir5['candidates'])} 条候选待人工确认）")
    except rework.Superseded:
        raise
    except Exception as exc:
        _report_failure(job, exc)
        raise
    _complete(session_id, "A5", version)
    return {
        "session_id": session_id, "ir": "IR5", "version": version,
        "candidates": len(ir5["candidates"]),
    }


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
