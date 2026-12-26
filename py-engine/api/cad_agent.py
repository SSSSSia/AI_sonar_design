"""CAD 交互微调 API（T8.3，PHASE-008，ADR-004）。

FreeCAD 插件与前端的会话面：插件经 gateway JWT 登录后长轮询工具调用/回传结果/
上传定稿产物；前端创建微调会话、看轮次与版本时间线。端点契约见 PHASE-008 §2.4。

诚实语义（A-16）：迟到回传拒收 409、非 awaiting_upload 拒绝上传 409、
LLM/插件失败透因到 round.error，不伪造成功。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from api.authz import require_user, require_writer
from cad_agent import service
from storage import cad_revision, ir_store, tune_store

logger = logging.getLogger("sonarcad.cad_agent.api")

router = APIRouter(prefix="/cad-agent", tags=["cad-agent"])

_LONGPOLL_CAP_S = 25  # 低于网关默认读超时，插件按返回即发起下一轮


def _read_model_files(step: UploadFile, fcstd: UploadFile | None) -> tuple[bytes, bytes | None]:
    """Bound the combined in-memory upload before allocating a revision or CAD job."""
    from cad_engine.execution import MAX_RESULT
    def read(file: UploadFile, remaining: int) -> bytes:
        if file.size is not None and file.size > remaining:
            raise HTTPException(413, "STEP 与 FCStd 文件总大小不能超过 128 MiB")
        data = file.file.read(remaining + 1)
        if len(data) > remaining:
            raise HTTPException(413, "STEP 与 FCStd 文件总大小不能超过 128 MiB")
        return data

    model = read(step, MAX_RESULT)
    if not model:
        raise HTTPException(400, "step_file 为空")
    return model, read(fcstd, MAX_RESULT - len(model)) if fcstd is not None else None


def _tune_or_404(tune_id: str) -> dict[str, Any]:
    tune = tune_store.get_tune_session(tune_id)
    if tune is None:
        raise HTTPException(status_code=404, detail=f"微调会话不存在: {tune_id}")
    return tune


def _handle_conflict(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except cad_revision.Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ----------------------------------------------------------------------
# 微调会话
# ----------------------------------------------------------------------
@router.post("/sessions/{sid}/tune")
def create_tune(sid: str, user: str = Depends(require_writer)) -> dict[str, Any]:
    """创建微调会话（A3 之后、审阅关②之前；同会话已有 active 会话→409 返回既有 id）。"""
    service.ensure_healed()
    row = _handle_conflict(cad_revision.begin_tune, sid, user)
    return _with_rounds(row)


@router.get("/sessions/{sid}/tune")
def list_tunes(sid: str, user: str = Depends(require_user)) -> dict[str, Any]:
    service.ensure_healed()
    return {"sessions": [_with_rounds(r) for r in tune_store.list_tune_sessions(sid)]}


@router.get("/tune/{tune_id}")
def get_tune(tune_id: str, user: str = Depends(require_user)) -> dict[str, Any]:
    service.ensure_healed()
    return _with_rounds(_tune_or_404(tune_id))


def _with_rounds(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "rounds": tune_store.list_rounds(row["id"])}


# ----------------------------------------------------------------------
# 模型上下文（插件拉取）
# ----------------------------------------------------------------------
@router.get("/tune/{tune_id}/context")
def get_context(tune_id: str, version: Optional[int] = Query(default=None),
                user: str = Depends(require_user)) -> dict[str, Any]:
    tune = _tune_or_404(tune_id)
    sid = str(tune["design_session_id"])
    v = version or ir_store.get_latest_version(sid, "IR3")
    if v <= 0:
        raise HTTPException(status_code=404, detail="IR3 尚未生成，无产物可拉取")
    ir3 = ir_store.get_snapshot(sid, "IR3", v)
    if not ir3 or not ir3.get("step_file"):
        raise HTTPException(status_code=404, detail=f"IR3 v{v} 不存在或无 STEP 产物")
    ref = ir3["step_file"]
    from storage.object_store import _get_client

    from app_config import MINIO_ACCESS_KEY, MINIO_PRESIGN_PUBLIC_ENDPOINT, MINIO_SECRET_KEY

    if MINIO_PRESIGN_PUBLIC_ENDPOINT:
        # 容器化：内部 endpoint（minio:9000）签出的 URL 宿主/插件不可达，且签名含 host
        # 不可事后替换（SignatureDoesNotMatch）——用公开端点独立 client 现签（T10.5）
        from urllib.parse import urlparse

        from minio import Minio

        pu = urlparse(MINIO_PRESIGN_PUBLIC_ENDPOINT)
        secure = pu.scheme == "https"
        endpoint = f"{pu.hostname}:{pu.port or (443 if secure else 9000)}"
        # region 显式固定（MinIO 默认 us-east-1）：免 presign 前置 bucket-location 网络查询
        # （公开端点在容器内不可达，查询必挂）
        public_client = Minio(endpoint, access_key=MINIO_ACCESS_KEY,
                              secret_key=MINIO_SECRET_KEY, secure=secure, region="us-east-1")
        url = public_client.presigned_get_object(ref["bucket"], ref["object_key"],
                                                 expires=timedelta(minutes=15))
    else:
        url = _get_client().presigned_get_object(ref["bucket"], ref["object_key"],
                                                 expires=timedelta(minutes=15))
    from cad_agent.service import _geometry_summary_text

    return {
        "tune_id": tune_id,
        "version": v,
        "step_url": url,
        "sha256": ref.get("sha256"),
        "filename": ref["object_key"].split("/")[-1] or f"ir3_v{v}.step",
        "geometry_summary": _geometry_summary_text(ir3.get("geometry_summary")),
        "tune_status": tune["status"],
    }


# ----------------------------------------------------------------------
# 对话轮次
# ----------------------------------------------------------------------
class MessageBody(BaseModel):
    expected_ir3_version: int = Field(strict=True, gt=0)
    text: str
    selection: dict[str, Any] | None = None


@router.post("/tune/{tune_id}/messages")
def post_message(tune_id: str, body: MessageBody, user: str = Depends(require_writer)) -> dict[str, Any]:
    """设计人员输入 → 创建轮次并后台起 Runner；立即返回 round_no（面板轮询 /rounds/{n}）。"""
    service.ensure_healed()
    tune = _tune_or_404(tune_id)
    if tune["status"] != "active":
        raise HTTPException(status_code=409, detail=f"微调会话已结束（{tune['status']}），不可继续对话")
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="消息内容不能为空")
    rnd = _handle_conflict(cad_revision.create_round, tune, body.expected_ir3_version,
                           body.text.strip(), user, body.selection)
    service.spawn_round(tune, rnd)
    return rnd


@router.get("/tune/{tune_id}/rounds/{round_no}")
def get_round(tune_id: str, round_no: int, user: str = Depends(require_user)) -> dict[str, Any]:
    rnd = tune_store.get_round(tune_id, round_no)
    if rnd is None:
        raise HTTPException(status_code=404, detail=f"轮次 r{round_no} 不存在")
    return rnd


# ----------------------------------------------------------------------
# 工具调用长轮询（插件侧）
# ----------------------------------------------------------------------
@router.get("/tune/{tune_id}/tool-calls")
async def poll_tool_calls(tune_id: str, cursor: int = Query(default=0, ge=0),
                          wait: int = Query(default=15, ge=0, le=_LONGPOLL_CAP_S),
                          user: str = Depends(require_writer)) -> dict[str, Any]:
    """长轮询：cursor 之后 pending 的工具调用；wait 秒内无新调用返回空数组。

    T9.1 async 化：原同步实现每连接占用线程池线程最长 25s（wait 上限），
    插件并发轮询会耗尽默认 40 线程池导致全站「连接建立但无响应」；
    现挂起在事件循环上，仅每 0.5s 借线程做一次快查。
    """
    await asyncio.to_thread(_tune_or_404, tune_id)
    deadline = time.time() + wait
    while True:
        calls = await asyncio.to_thread(tune_store.poll_tool_calls, tune_id, after_id=cursor)
        if calls:
            return {"calls": calls, "cursor": calls[-1]["call_id"]}
        if time.time() >= deadline:
            return {"calls": [], "cursor": cursor}
        await asyncio.sleep(0.5)


class ToolResultBody(BaseModel):
    ok: bool = False
    stdout: str | None = None
    quality: dict[str, Any] | None = None
    doc_summary: str | None = None
    error: str | None = None


@router.post("/tune/{tune_id}/tool-calls/{call_id}/result")
def complete_tool_call(tune_id: str, call_id: int, body: ToolResultBody,
                       user: str = Depends(require_writer)) -> dict[str, Any]:
    _tune_or_404(tune_id)
    if not cad_revision.tool_in_tune(tune_id, call_id):
        raise HTTPException(status_code=404, detail=f"工具调用 {call_id} 不存在")
    done = tune_store.complete_tool_call(call_id, body.model_dump())
    if done is None:
        raise HTTPException(status_code=409, detail=f"工具调用 {call_id} 已完成或已超时——迟到回传被拒收")
    return {"call_id": call_id, "status": "done"}


# ----------------------------------------------------------------------
# 定稿上传 / 结束
# ----------------------------------------------------------------------
@router.post("/tune/{tune_id}/versions")
def upload_version(tune_id: str,
                   round_no: int = Form(...),
                   step_file: UploadFile = File(...),
                   fcstd_file: Optional[UploadFile] = File(default=None),
                   script: str = Form(default=""),
                   user: str = Depends(require_writer)) -> dict[str, Any]:
    """轮次收敛后插件上传产物：STEP 必带，FCStd 可选（平台持久化=保存机制补全）。

    服务端实测几何并追加 IR3 版本；前端三维预览经 ir_updated 自动刷新。
    """
    tune = _tune_or_404(tune_id)
    if tune["status"] != "active":
        raise HTTPException(status_code=409, detail=f"微调会话已结束（{tune['status']}），不可上传")
    step_bytes, fcstd_bytes = _read_model_files(step_file, fcstd_file)
    try:
        return service.finalize_version(tune, round_no, step_bytes, fcstd_bytes, script or None)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class FinalizeBody(BaseModel):
    note: str | None = None


@router.post("/tune/{tune_id}/versions/manual")
def upload_manual_version(tune_id: str,
                          expected_ir3_version: int = Form(..., gt=0),
                          step_file: UploadFile = File(...),
                          fcstd_file: Optional[UploadFile] = File(default=None),
                          user: str = Depends(require_writer)) -> dict[str, Any]:
    """设计师在 FreeCAD 视口手动调整后直接上传：新建 manual 轮次承接（复用版本链与留痕）。"""
    tune = _tune_or_404(tune_id)
    if tune["status"] != "active":
        raise HTTPException(status_code=409, detail=f"微调会话已结束（{tune['status']}），不可上传")
    step_bytes, fcstd_bytes = _read_model_files(step_file, fcstd_file)
    rnd = _handle_conflict(cad_revision.create_round, tune, expected_ir3_version,
                           "设计师手动上传 FreeCAD 模型", user, script=service.MANUAL_UPLOAD_SCRIPT)
    try:
        return service.finalize_version(tune, rnd["round_no"], step_bytes, fcstd_bytes,
                                        service.MANUAL_UPLOAD_SCRIPT)
    except Exception as exc:
        cad_revision.fail_manual(rnd["id"])
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise


@router.post("/tune/{tune_id}/finalize")
def finalize_tune(tune_id: str, body: FinalizeBody | None = None,
                  user: str = Depends(require_writer)) -> dict[str, Any]:
    """定稿：审阅关②可审最新版本。"""
    tune = _tune_or_404(tune_id)
    if tune["status"] != "active":
        raise HTTPException(status_code=409, detail=f"微调会话当前为 {tune['status']}，不可定稿")
    note = body.note if body else None
    row = _handle_conflict(cad_revision.finish_tune, tune, "finalized", note)
    _notify_cad(tune, "finalized")
    return _after_tune(tune, row)


@router.post("/tune/{tune_id}/close")
def close_tune(tune_id: str, user: str = Depends(require_writer)) -> dict[str, Any]:
    """放弃微调（已产生版本如实保留留痕）。"""
    tune = _tune_or_404(tune_id)
    if tune["status"] != "active":
        raise HTTPException(status_code=409, detail=f"微调会话当前为 {tune['status']}，不可放弃")
    row = _handle_conflict(cad_revision.finish_tune, tune, "abandoned")
    _notify_cad(tune, "closed")
    return _after_tune(tune, row)


def _after_tune(tune: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """微调状态已经落库。只有报告缺失/失效时才需要重派校验，失败可单独重试。"""
    sid = str(tune["design_session_id"])
    try:
        if ir_store.get_latest_snapshot(sid, "IR4") is None:
            return {**row, **_start_revalidation(sid)}
    except Exception:
        logger.warning("微调已结束，自动复验未派发 session=%s", sid, exc_info=True)
        return {**row, "redispatched": False, "note": "微调已结束，请检查会话状态并重新校验"}
    return row


class RetryModelBody(BaseModel):
    expected_ir2_version: int = Field(strict=True, gt=0)


@router.post("/sessions/{sid}/retry-model")
def retry_model(sid: str, body: RetryModelBody, user: str = Depends(require_writer)) -> dict[str, Any]:
    _handle_conflict(cad_revision.retry_model, sid, body.expected_ir2_version)
    return {"a3_queued": True, "ir2_version": body.expected_ir2_version}


@router.post("/sessions/{sid}/revalidate")
def revalidate(sid: str, user: str = Depends(require_writer)) -> dict[str, Any]:
    return _start_revalidation(sid)


def _start_revalidation(sid: str) -> dict[str, Any]:
    session = _session_or_404(sid)
    if session["pipeline_status"] != "paused" or session["current_stage"] != "gate2":
        raise HTTPException(status_code=409, detail="仅审阅关②暂停时可重新校验")
    if tune_store.get_active_tune_session(sid):
        raise HTTPException(status_code=409, detail="请先结束 CAD 微调")
    _handle_conflict(cad_revision.revalidate, sid)
    return {"redispatched": True, "note": "已提交重新校验，完成后回到审阅关②"}


def _notify_cad(tune: dict[str, Any], state: str) -> None:
    service._notify_tune(str(tune["design_session_id"]), tune["id"], state)


# ----------------------------------------------------------------------
# E1 参数变更提案（T11.3，P2-1）：diff → 人工确认 → IR2 回写 → gate2 复审
# ----------------------------------------------------------------------
@router.get("/sessions/{sid}/param-proposals")
def list_param_proposals(sid: str, status: Optional[str] = Query(default=None),
                         user: str = Depends(require_user)) -> dict[str, Any]:
    """会话的参数变更提案列表（E1）。status 过滤：proposed|applied|ignored。"""
    from storage import proposal_store

    try:
        rows = proposal_store.list_for_session(sid, status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"proposals": rows}


class CadBaseline(BaseModel):
    expected_ir2_version: int = Field(strict=True, gt=0)
    expected_ir3_version: int = Field(strict=True, gt=0)


class ConfirmProposalsBody(CadBaseline):
    # 只能应用实际展示并确认过的提案，空列表不得隐式包含随后到达的提案。
    proposal_ids: list[str] = Field(min_length=1)


@router.post("/sessions/{sid}/param-proposals/confirm")
def confirm_param_proposals(sid: str, body: ConfirmProposalsBody,
                            user: str = Depends(require_writer)) -> dict[str, Any]:
    """按用户查看的 IR2 / IR3 版本确认实测提案，一次提交整批记录和复验消息。"""
    from storage import proposal_store
    from cad_agent.param_proposals import apply_proposals, cascade_dependents, merge_by_param
    from solver.parameter_policy import state
    from solver.units import canonical_unit, parameter_quantity

    wanted = set(body.proposal_ids)
    rows = [r for r in proposal_store.list_for_session(sid, "proposed") if str(r["id"]) in wanted]
    if len(rows) != len(wanted):
        raise HTTPException(status_code=409, detail="提案已处理或不存在，请刷新后核对当前结果。")
    rows, superseded_rows = merge_by_param(rows)
    applied_ids = [str(r["id"]) for r in rows]
    superseded_ids = [str(r["id"]) for r in superseded_rows]
    ir2 = ir_store.get_latest_snapshot(sid, "IR2")
    if ir2 is None:
        raise HTTPException(status_code=404, detail="IR2 快照缺失，无法回写")
    inputs = {p["id"]: p for p in ir2.get("parameters", []) if state(p) in ("explicit", "confirmed")}
    for row in rows:
        p = inputs.get(row["param_id"])
        if p is None or int(row["ir3_version"]) != body.expected_ir3_version:
            raise HTTPException(status_code=409, detail="提案并非当前模型的有效输入，请刷新核对。")
        try:
            old = parameter_quantity(p)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail="无法核对原登记值，请检查参数单位。") from exc
        if (old.unit != canonical_unit(row["unit"]) or not math.isclose(old.value, float(row["old_value"]))
                or not math.isfinite(row["new_value"]) or row["new_value"] <= 0):
            raise HTTPException(status_code=409, detail="实测提案与当前登记的取值或单位不匹配。")
        row["reason"] = f"反向提案确认（r{row['round_no']} 微调）"
    round_no = max(int(r["round_no"]) for r in rows)  # 修订段标注最新轮次
    try:
        new_ir2 = apply_proposals(ir2, rows, round_no)
        cascaded = cascade_dependents(new_ir2, [str(r["param_id"]) for r in rows],
                                      f"微调 r{round_no} 回写")  # T14.7 依赖重算
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"回写失败：{exc}") from exc
    from ir_contract import validate_ir

    try:
        new_ir2 = validate_ir("IR2", new_ir2)
    except Exception as exc:  # IrContractError 等
        raise HTTPException(status_code=500, detail=f"回写后 IR2 未过契约校验: {exc}") from exc

    ir2_version, invalidated = _handle_conflict(
        cad_revision.commit_parameters, sid, body.expected_ir2_version, body.expected_ir3_version,
        new_ir2, user, rows, superseded=superseded_rows)
    logger.info("E1 回写完成 session=%s: IR2 v%s, 失效=%s, 提案 %d 条（取代 %d 条）, 重派 A4",
                sid, ir2_version, invalidated, len(applied_ids), len(superseded_ids))
    return {"applied": len(applied_ids), "ir2_version": ir2_version,
            "invalidated": invalidated, "redispatched": True,
            "superseded": superseded_ids, "cascaded": cascaded,
            **({"note": f"{len(superseded_ids)} 条旧轮次提案被最新提案取代，未应用"}
               if superseded_ids else {})}


@router.post("/param-proposals/{proposal_id}/ignore")
def ignore_param_proposal(proposal_id: str, user: str = Depends(require_writer)) -> dict[str, Any]:
    """忽略提案（不回写）。"""
    from storage import proposal_store

    row = proposal_store.get(proposal_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"提案不存在: {proposal_id}")
    if row["status"] != "proposed":
        raise HTTPException(status_code=409, detail=f"提案已处理（{row['status']}）")
    if not proposal_store.mark([proposal_id], "ignored", user):
        raise HTTPException(status_code=409, detail="提案已处理，请刷新。")
    return {"id": proposal_id, "status": "ignored"}


def _session_or_404(sid: str) -> dict[str, Any]:
    row = ir_store.get_session(sid)
    if row is None:
        raise HTTPException(status_code=404, detail=f"设计会话不存在: {sid}")
    return row


class ParamUpdateBody(CadBaseline):
    value: float = Field(strict=True)
    reason: Optional[str] = None


@router.post("/sessions/{sid}/parameters/{pid}/update")
def update_parameter(sid: str, pid: str, body: ParamUpdateBody,
                     user: str = Depends(require_writer)) -> dict[str, Any]:
    """每次人工改参独立发起一次建模，事务内校验基线并排入可靠队列。"""
    from storage import param_update_store
    from cad_agent.param_proposals import apply_forward_update, cascade_dependents

    session = _session_or_404(sid)
    if not (session.get("pipeline_status") == "paused" and session.get("current_stage") == "gate2"):
        raise HTTPException(
            status_code=409,
            detail=f"会话状态为 {session.get('pipeline_status')}@{session.get('current_stage')}："
                   "正向参数更新仅可在审阅关②暂停态发起（gate1 前改需求走 IR1 修订，"
                   "已完成会话走审阅关驳回返工）")
    if not math.isfinite(body.value) or body.value <= 0:
        raise HTTPException(status_code=400, detail="参数值必须为正数")

    ir2 = ir_store.get_latest_snapshot(sid, "IR2")
    if ir2 is None:
        raise HTTPException(status_code=404, detail="IR2 快照缺失")
    param = next((p for p in ir2.get("parameters") or [] if str(p.get("id")) == str(pid)), None)
    if param is None:
        raise HTTPException(status_code=404, detail=f"参数不存在: {pid}")

    from solver.parameter_policy import state
    if state(param) not in ("explicit", "confirmed"):
        raise HTTPException(status_code=409, detail="仅可修改已确认的输入值。请先回到方案审阅，确认取值并重算。")
    depth = param_update_store.next_depth_or_raise()

    from solver import units
    try:
        old = units.parameter_quantity(param)
        old_value = old.value
        new_ir2 = apply_forward_update(ir2, pid, body.value, body.reason)
        updated = next(p for p in new_ir2["parameters"] if p["id"] == pid)
        if state(updated) != "confirmed":
            raise ValueError("新值的单位或计数不符合该参数的要求。")
        cascaded = cascade_dependents(new_ir2, [str(pid)], f"E1 正向更新（{pid}）")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"参数更新失败：{exc}") from exc
    from ir_contract import validate_ir

    try:
        new_ir2 = validate_ir("IR2", new_ir2)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"更新后 IR2 未过契约校验: {exc}") from exc

    change = dict(param_id=pid, old_value=old_value, new_value=body.value,
                  unit=old.unit or str(param.get("unit") or ""), reason=body.reason)
    ir2_version, invalidated = _handle_conflict(
        cad_revision.commit_parameters, sid, body.expected_ir2_version, body.expected_ir3_version,
        new_ir2, user, [change])
    logger.info("E1 正向更新 session=%s %s: %s→%s（depth=%s, IR2 v%s, 依赖重算 %d 项），已重派 A3",
                sid, pid, old_value, body.value, depth, ir2_version, len(cascaded))
    return {"ir2_version": ir2_version, "param_id": pid, "old_value": old_value,
            "new_value": body.value, "invalidated": invalidated, "depth": depth,
            "a3_redispatched": True, "cascaded": cascaded,
            "note": "A3 将按新参数重新建模并重算 A4，完成后自动回到审阅关②复审"}
