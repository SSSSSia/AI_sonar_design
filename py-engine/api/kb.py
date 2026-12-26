"""知识库治理 API（T3.1–T3.4，宪法 §6）。

路由前缀 /kb（经 gateway /api/v1/kb/** 转发）。端点分组：
- T3.1 文档：POST /documents（上传+同步解析）、GET 列表/详情、DELETE（同步清理 §6 ⑦）
- T3.2 管线：chunk / extract / extractions 预览与裁决 / build 异步任务
- T3.3 资产：formulas / constraints / standards 三库 CRUD+启停、llm-providers 管理
- T3.4 图谱：GET /graph、GET /graph/neighborhood
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, ConfigDict

from api.authz import require_user, require_writer, require_admin
from kb import parsers
from storage import kb_cleanup, kb_store

logger = logging.getLogger("sonarcad.kb")

router = APIRouter(prefix="/kb", dependencies=[Depends(require_user)])


# ----------------------------------------------------------------------
# T9.6：L1 缓存命中率（阶段 10 告警预留数据源；本进程=API 视角，worker 计数独立）
# ----------------------------------------------------------------------
@router.get("/cache/status")
def kb_cache_status() -> dict[str, Any]:
    from storage import cache

    return {"service": "py-engine", "cache": cache.stats()}


# ----------------------------------------------------------------------
# T3.1 文档上传与解析
# ----------------------------------------------------------------------
@router.post("/documents")
def upload_document(
    file: UploadFile = File(...),
    base_id: str | None = None,
    uploaded_by: str = Depends(require_admin),
) -> dict:
    """上传即建档（§6 ①）→ MinIO 原文件桶 → 同步解析（带位置信息，§6 ②）。

    base_id 提供时上传后自动加入该库（库视图内上传）；不提供 = 仅入文档池（未归库，不参与检索）。
    解析失败：doc 状态=failed + error 如实记录，不中断服务（其他文档不受影响）。
    """
    from app_config import BUCKET_KB_DOCS, KB_UPLOAD_MAX_BYTES
    from storage import kb_scope, object_store

    if base_id is not None and kb_store.get_base(base_id) is None:
        raise HTTPException(status_code=404, detail=f"目标知识库不存在: {base_id}")

    filename = (file.filename or "unnamed").replace("\\", "/").rsplit("/", 1)[-1]
    try:
        fmt = parsers.detect_format(filename)
    except parsers.UnsupportedFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    data = file.file.read()
    if len(data) > KB_UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"文件超过大小上限 {KB_UPLOAD_MAX_BYTES} 字节")
    if not data:
        raise HTTPException(status_code=400, detail="空文件")

    doc = kb_store.create_document(
        filename=filename, fmt=fmt, size_bytes=len(data),
        bucket=BUCKET_KB_DOCS, object_key=f"{kb_store.new_doc_id()}/{filename}", uploaded_by=uploaded_by,
    )
    doc_id = doc["doc_id"]
    if base_id is not None:
        kb_store.add_docs_to_base(base_id, [doc_id], added_by=uploaded_by)
        kb_scope.invalidate()
    try:
        with kb_cleanup.exclusive(doc_id):
            if kb_store.get_document(doc_id) is None:
                raise HTTPException(status_code=409, detail="文档已删除，请重新上传")
            object_store.upload_bytes(
                data, BUCKET_KB_DOCS, doc["object_key"],
                content_type=file.content_type or "application/octet-stream",
            )
    except kb_cleanup.Busy as exc:
        raise HTTPException(status_code=409, detail="文档正在处理，请刷新") from exc
    except HTTPException:
        raise
    except Exception as exc:
        kb_store.update_document(doc_id, status="failed", error="原件存储失败，请删除后重新上传")
        raise HTTPException(status_code=503, detail="原件存储失败，请删除后重新上传") from exc

    try:
        import app_config
        from kb.ocr import OCR_MAX_PAGES, make_page_ocr

        parsed = parsers.parse_document(
            filename, data,
            ocr_page=make_page_ocr(),            # OCR 插件（D-14 落地）：未启用/无供应商时为 None
            ocr_max_pages=OCR_MAX_PAGES,         # 页数预算护栏，超出如实 pending
        )
        kb_store.update_document(
            doc_id,
            status="parsed",
            parsed_units=[{"location": u.location, "text": u.text} for u in parsed.units],
            page_count=parsed.page_count or None,
            section_count=parsed.section_count or None,
            ocr_pending=parsed.ocr_pending,
        )
    except Exception as exc:
        logger.exception("KB 文档解析失败 doc_id=%s（不中断服务，§6 ①）", doc_id)
        kb_store.update_document(doc_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        return {"doc_id": doc_id, "filename": filename, "status": "failed",
                "error": f"{type(exc).__name__}: {exc}"}

    if parsed.ocr_pending:
        note = f"{parsed.ocr_pending} 页扫描件未识别（OCR 失败或超出单文档页数预算），已如实计数"
    elif parsed.ocr_pages:
        note = f"{parsed.ocr_pages} 页扫描件已经 PaddleOCR-VL 识别（D-14 插件）"
    else:
        note = None
    return {
        "doc_id": doc_id, "filename": filename, "format": fmt,
        "status": "parsed", "units": len(parsed.units),
        "page_count": parsed.page_count or None,
        "section_count": parsed.section_count or None,
        "ocr_pages": parsed.ocr_pages,
        "ocr_pending": parsed.ocr_pending,
        "note": note,
    }


@router.get("/documents")
def list_documents(base_id: str | None = None, unassigned: bool = False) -> dict:
    """文档列表（?base_id= 按归属过滤；?unassigned=true 只看未归库/文档池）。"""
    return {"documents": kb_store.list_documents(base_id=base_id, unassigned=unassigned)}


@router.get("/documents/{doc_id}")
def get_document(doc_id: str) -> dict:
    doc = kb_store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    return {"document": doc}


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: str, user: str = Depends(require_admin)) -> dict:
    """先提交档案删除和外部清单，再执行可恢复清理。"""
    from storage import kb_scope

    try:
        deleted = kb_store.delete_document(doc_id)
    except kb_cleanup.Busy as exc:
        raise HTTPException(status_code=409, detail="文档正在上传或构建索引，请稍后重试") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    kb_scope.invalidate()
    try:
        return {"deleted": True, **kb_cleanup.retry(doc_id)}
    except Exception as exc:
        logger.warning("文档已删除，清理状态待核对 doc_id=%s error=%s", doc_id, type(exc).__name__)
        return {"doc_id": doc_id, "deleted": True, "cleanup": {}, "remaining": None}


@router.get("/document-cleanups")
def document_cleanups(user: str = Depends(require_admin)) -> dict:
    return {"pending": kb_cleanup.pending()}


@router.post("/document-cleanups/{doc_id}/retry")
def retry_cleanup(doc_id: str, user: str = Depends(require_admin)) -> dict:
    try:
        return kb_cleanup.retry(doc_id)
    except kb_cleanup.Busy as exc:
        raise HTTPException(status_code=409, detail="正在清理此文档，请稍后刷新") from exc


# ----------------------------------------------------------------------
# PHASE-006 多库管理：库 CRUD + 归属操作（删库 = 解除归属，文档保留 D6-4）
# ----------------------------------------------------------------------
@router.get("/bases")
def list_bases() -> dict:
    return {"bases": kb_store.list_bases()}


class BaseCreate(BaseModel):
    name: str
    description: str | None = None
    initial_doc_ids: list[str] | None = None  # 新建库向导：从文档池/其他库勾选（多归属）


@router.post("/bases")
def create_base(req: BaseCreate, user: str = Depends(require_admin)) -> dict:
    name = (req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="知识库名称不能为空")
    if len(name) > 128:
        raise HTTPException(status_code=400, detail="知识库名称过长（≤128 字符）")
    from storage import kb_scope

    try:
        row = kb_store.create_base(name, (req.description or "").strip() or None, created_by=user)
    except Exception as exc:
        # name UNIQUE 冲突 → 409（区分其他 DB 错误）
        if "kb_bases_name_key" in str(exc) or "duplicate key" in str(exc).lower():
            raise HTTPException(status_code=409, detail=f"已存在同名知识库: {name}") from exc
        raise
    added = 0
    if req.initial_doc_ids:
        added = kb_store.add_docs_to_base(row["id"], req.initial_doc_ids, added_by=user)
        kb_scope.invalidate()
    return {"base": row, "initial_docs": added}


class BasePatch(BaseModel):
    name: str | None = None
    description: str | None = None


@router.patch("/bases/{base_id}")
def update_base(base_id: str, req: BasePatch, user: str = Depends(require_admin)) -> dict:
    if req.name is not None and not req.name.strip():
        raise HTTPException(status_code=400, detail="知识库名称不能为空")
    try:
        row = kb_store.update_base(base_id, {k: v for k, v in req.model_dump().items() if v is not None})
    except Exception as exc:
        if "kb_bases_name_key" in str(exc) or "duplicate key" in str(exc).lower():
            raise HTTPException(status_code=409, detail=f"已存在同名知识库: {req.name}") from exc
        raise
    if row is None:
        raise HTTPException(status_code=404, detail=f"知识库不存在: {base_id}")
    return {"base": row}


@router.delete("/bases/{base_id}")
def delete_base(base_id: str, user: str = Depends(require_admin)) -> dict:
    """删库 = 解除全部归属引用（文档与索引数据保留，D6-4）；默认库不可删。"""
    from storage import kb_scope

    base = kb_store.get_base(base_id)
    if base is None:
        raise HTTPException(status_code=404, detail=f"知识库不存在: {base_id}")
    if base["is_default"]:
        raise HTTPException(status_code=400, detail="默认知识库不可删除（系统保底库）")
    deleted, refs = kb_store.delete_base(base_id)
    kb_scope.invalidate()
    return {"id": base_id, "deleted": deleted, "name": base["name"], "unassigned_docs": refs}


class BaseDocsRequest(BaseModel):
    doc_ids: list[str]


@router.post("/bases/{base_id}/docs")
def add_base_docs(base_id: str, req: BaseDocsRequest, user: str = Depends(require_admin)) -> dict:
    if kb_store.get_base(base_id) is None:
        raise HTTPException(status_code=404, detail=f"知识库不存在: {base_id}")
    if not req.doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids 不能为空")
    from storage import kb_scope

    added = kb_store.add_docs_to_base(base_id, req.doc_ids, added_by=user)
    kb_scope.invalidate()
    return {"base_id": base_id, "added": added, "requested": len(req.doc_ids)}


@router.delete("/bases/{base_id}/docs")
def remove_base_docs(base_id: str, req: BaseDocsRequest, user: str = Depends(require_admin)) -> dict:
    if kb_store.get_base(base_id) is None:
        raise HTTPException(status_code=404, detail=f"知识库不存在: {base_id}")
    if not req.doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids 不能为空")
    from storage import kb_scope

    removed = kb_store.remove_docs_from_base(base_id, req.doc_ids)
    kb_scope.invalidate()
    return {"base_id": base_id, "removed": removed}


# ----------------------------------------------------------------------
# T3.2 管线：分块 / 抽取 / 构建
# ----------------------------------------------------------------------
class ChunkRequest(BaseModel):
    size: int | None = None      # 缺省 KB_CHUNK_SIZE
    overlap: int | None = None   # 缺省 KB_CHUNK_OVERLAP


@router.post("/documents/{doc_id}/chunk")
def chunk_document(doc_id: str, req: ChunkRequest | None = None,
                   user: str = Depends(require_admin)) -> dict:
    """解析单元 → 可配置分块（§6 ③，章节优先/重叠可调）→ kb_chunks。"""
    import app_config
    from kb.chunker import chunk_units
    from kb.parsers import ParsedUnit

    doc = kb_store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    units_raw = doc.get("parsed_units")
    if not units_raw:
        raise HTTPException(status_code=409, detail="文档无解析结果（先完成解析）")
    units = [ParsedUnit(location=u["location"], text=u["text"]) for u in units_raw]
    size = (req.size if req and req.size else app_config.KB_CHUNK_SIZE)
    overlap = (req.overlap if req and req.overlap is not None else app_config.KB_CHUNK_OVERLAP)
    chunks = chunk_units(units, size=size, overlap=overlap)
    n = kb_store.replace_chunks(doc_id, chunks)
    kb_store.update_document(doc_id, status="chunked")
    return {"doc_id": doc_id, "chunks": n, "size": size, "overlap": overlap}


class ExtractRequest(BaseModel):
    entity_types: list[str] | None = None  # 缺省读 kb/settings.yaml entity_types


@router.post("/documents/{doc_id}/extract")
def extract_document(doc_id: str, req: ExtractRequest | None = None,
                     user: str = Depends(require_admin)) -> dict:
    """LLM 本体抽取（§6 ④）——**异步任务**（大文档 chunk 多、LLM 耗时长，同步必超时）。

    返回 task_id；结果（pending）落 kb_extractions，经预览 API 人工确认后才入图。
    """
    from worker.tasks import kb_extract_task

    doc = kb_store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {doc_id}")
    if not kb_store.get_chunks(doc_id):
        raise HTTPException(status_code=409, detail="文档无 chunks（先调用分块接口）")
    task = kb_extract_task.delay(doc_id, req.entity_types if req else None)
    return {"doc_id": doc_id, "task_id": task.id, "state": task.state,
            "note": "抽取完成后经 GET /documents/{doc_id}/extractions 预览（pending）"}


@router.get("/extract/{task_id}")
def extract_status(task_id: str) -> dict:
    from worker.celery_app import celery_app

    result = celery_app.AsyncResult(task_id)
    payload: dict = {"task_id": task_id, "state": result.state}
    if result.successful():
        payload["result"] = result.result
    elif result.failed():
        payload["error"] = str(result.result)
    return payload


@router.get("/documents/{doc_id}/extractions")
def list_extractions(doc_id: str, status: str | None = None) -> dict:
    """抽取预览（§6 ④ 人工审）。"""
    if status and status not in ("pending", "confirmed", "rejected"):
        raise HTTPException(status_code=400, detail="status 只允许 pending|confirmed|rejected")
    return {"extractions": kb_store.get_extractions(doc_id, status)}


class ExtractionDecision(BaseModel):
    status: str  # confirmed | rejected


@router.patch("/extractions/{extraction_id}")
def decide_extraction(extraction_id: int, req: ExtractionDecision,
                      user: str = Depends(require_admin)) -> dict:
    """人工裁决抽取条目（§6 ④）：confirmed 才有资格进图谱层。"""
    try:
        row = kb_store.set_extraction_status(extraction_id, req.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail=f"抽取条目不存在: {extraction_id}")
    return {"id": extraction_id, "status": row["status"]}


class BuildRequest(BaseModel):
    doc_ids: list[str] | None = None  # 缺省=所有未 indexed 文档（增量语义，§6 ⑥）


@router.post("/build")
def trigger_build(req: BuildRequest | None = None, user: str = Depends(require_admin)) -> dict:
    """触发异步索引构建（§6 ⑤）：进度经任务状态 + 文档 build_detail 可查。"""
    from worker.tasks import kb_build_task

    if req and req.doc_ids == []:
        raise HTTPException(status_code=422, detail="请选择至少一份文档")
    task = kb_build_task.delay(req.doc_ids if req else None)
    return {"task_id": task.id, "state": task.state,
            "note": "构建三层（向量/图谱/语料）逐层如实记录，结果见 /kb/build/{task_id}"}


@router.get("/build/{task_id}")
def build_status(task_id: str) -> dict:
    from worker.celery_app import celery_app

    result = celery_app.AsyncResult(task_id)
    payload: dict = {"task_id": task_id, "state": result.state}
    if result.successful():
        payload["result"] = result.result
    elif result.failed():
        payload["error"] = str(result.result)
    return payload


# ----------------------------------------------------------------------
# T3.3 知识资产库：公式 / 约束 / 军标（录入/启停/可信度分层，§6 + 5.14）
# ----------------------------------------------------------------------
@router.get("/registry/{kind}")
def list_registry(kind: str) -> dict:
    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    from storage import registry_store

    return {"kind": kind, "rows": registry_store.list_rows(kind)}


class RegistryRow(BaseModel):
    fields: dict


@router.post("/registry/{kind}")
def create_registry_row(kind: str, req: RegistryRow,
                        user: str = Depends(require_admin)) -> dict:
    from solver import standards

    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    from storage import registry_store

    try:
        row = registry_store.create_row(kind, req.fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    standards.reset_cache()  # 军标库变更即时生效（A4 热路径缓存）
    return {"row": row}


@router.patch("/registry/{kind}/{row_id}")
def update_registry_row(kind: str, row_id: int, req: RegistryRow,
                        user: str = Depends(require_admin)) -> dict:
    from solver import standards

    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    from storage import registry_store

    try:
        row = registry_store.update_row(kind, row_id, req.fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail=f"条目不存在: {row_id}")
    standards.reset_cache()
    return {"row": row}


class BatchRows(BaseModel):
    rows: list[dict]


@router.post("/registry/{kind}/batch")
def batch_registry_rows(kind: str, req: BatchRows,
                        user: str = Depends(require_admin)) -> dict:
    """批量 upsert（T11.4 军标规模化录入）：按冲突键逐行 upsert，单行失败不回滚整批。
    上限 500 行/批（防误传全量轰炸；更大规模分批）。"""
    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    if not req.rows:
        raise HTTPException(status_code=400, detail="rows 不能为空")
    if len(req.rows) > 500:
        raise HTTPException(status_code=400, detail=f"单批上限 500 行（当前 {len(req.rows)}），请分批")
    from solver import standards
    from storage import registry_store

    result = registry_store.batch_upsert(kind, req.rows)
    standards.reset_cache()
    return result


def _parse_batch_file(filename: str, data: bytes) -> list[dict]:
    """xlsx/csv → 字段行（T11.4）。首行为列头（=字段白名单名）；csv 兼容 utf-8-sig/GBK
    （Windows Excel 导出常见）。enabled 布尔做中英文惯用形态归一。"""
    import csv as _csv
    import io as _io

    lower = (filename or "").lower()
    if lower.endswith(".xlsx"):
        import openpyxl

        wb = openpyxl.load_workbook(_io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
    elif lower.endswith(".csv"):
        text = None
        for enc in ("utf-8-sig", "gbk"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("CSV 编码无法识别（仅支持 UTF-8/GBK）")
        rows = list(_csv.reader(_io.StringIO(text)))
    else:
        raise ValueError("仅支持 .xlsx / .csv")
    rows = [r for r in rows if any(str(c).strip() for c in r if c is not None)]
    if len(rows) < 2:
        raise ValueError("文件至少需要表头行 + 1 行数据")
    headers = [str(c).strip() for c in rows[0]]
    truthy = {"true", "1", "是", "启用", "y", "yes"}
    falsy = {"false", "0", "否", "停用", "n", "no"}
    out: list[dict] = []
    for r in rows[1:]:
        fields: dict = {}
        for h, v in zip(headers, r):
            if v is None or str(v).strip() == "":
                continue
            v = str(v).strip()
            if h == "enabled":
                lv = v.lower()
                if lv in truthy:
                    v = True
                elif lv in falsy:
                    v = False
                else:
                    raise ValueError(f"enabled 值无法识别: {v}")
            fields[h] = v
        if fields:
            out.append(fields)
    return out


@router.post("/registry/{kind}/import")
def import_registry_rows(kind: str, file: UploadFile = File(...),
                         dry_run: bool = Query(default=False),
                         user: str = Depends(require_admin)) -> dict:
    """批量导入（T11.4）：上传 xlsx/csv，首行列头映射字段白名单。dry_run=true 只解析校验
    不入库（前端预览），确认后 dry_run=false 落库。真实 GJB 授权文本到位后经此入口规模化录入。"""
    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    # sync def + 同步读：批量落库是阻塞 IO，必须走线程池（T9.1 纪律——async 路由内禁同步阻塞）
    data = file.file.read()
    try:
        rows = _parse_batch_file(file.filename or "", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if len(rows) > 500:
        raise HTTPException(status_code=400, detail=f"单批上限 500 行（当前 {len(rows)}），请分批")
    if dry_run:
        # 预览：只做字段白名单过滤与 confidence 值校验，不触库
        from storage import registry_store as rs

        checked = []
        problems = []
        allowed = rs.WRITABLE[kind]
        for i, r in enumerate(rows, 2):  # Excel 行号：首行表头
            patch = {k: v for k, v in r.items() if k in allowed}
            if "confidence" in patch and patch["confidence"] not in ("high", "medium", "low"):
                problems.append({"row": i, "error": f"confidence 非法: {patch['confidence']}"})
            if not patch:
                problems.append({"row": i, "error": "无有效字段"})
            checked.append(patch)
        return {"rows": checked, "problems": problems, "dry_run": True}
    from solver import standards
    from storage import registry_store

    result = registry_store.batch_upsert(kind, rows)
    standards.reset_cache()
    result["dry_run"] = False
    return result


@router.delete("/registry/{kind}/{row_id}")
def delete_registry_row(kind: str, row_id: int, user: str = Depends(require_admin)) -> dict:
    from solver import standards

    if kind not in ("formulas", "constraints", "standards"):
        raise HTTPException(status_code=404, detail=f"未知资产库: {kind}")
    from storage import registry_store

    deleted = registry_store.delete_row(kind, row_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"条目不存在: {row_id}")
    standards.reset_cache()
    return {"deleted": True, "id": row_id}


# ----------------------------------------------------------------------
# T3.3 LLM 供应商管理（5.16，D-12 数据面；api_key 只写不读——序列化一律脱敏）
# ----------------------------------------------------------------------
@router.get("/llm-providers")
def list_llm_providers() -> dict:
    from storage import registry_store

    return {"providers": registry_store.list_providers()}  # 不含 api_key 字段


class ProviderCreate(BaseModel):
    name: str
    base_url: str
    api_key: str           # 只写不读
    model: str
    priority: int = 0
    timeout_s: int = 300
    enabled: bool = True


@router.post("/llm-providers")
def create_llm_provider(req: ProviderCreate, user: str = Depends(require_admin)) -> dict:
    from llm.adapter import reload_providers
    from storage import registry_store

    row = registry_store.create_provider(
        name=req.name, base_url=req.base_url, api_key=req.api_key, model=req.model,
        priority=req.priority, timeout_s=req.timeout_s, enabled=req.enabled,
    )
    reload_providers()  # D-12 热切换
    return {"provider": row, "reloaded": True}


class ProviderPatch(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    priority: int | None = None
    timeout_s: int | None = None
    enabled: bool | None = None


@router.patch("/llm-providers/{name}")
def update_llm_provider(name: str, req: ProviderPatch,
                        user: str = Depends(require_admin)) -> dict:
    from llm.adapter import reload_providers
    from storage import registry_store

    try:
        row = registry_store.update_provider(name, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail=f"供应商不存在: {name}")
    reload_providers()
    return {"provider": row, "reloaded": True}


@router.delete("/llm-providers/{name}")
def delete_llm_provider(name: str, user: str = Depends(require_admin)) -> dict:
    from llm.adapter import reload_providers
    from storage import registry_store

    deleted = registry_store.delete_provider(name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"供应商不存在: {name}")
    reload_providers()
    return {"deleted": True, "name": name, "reloaded": True}


# ----------------------------------------------------------------------
# U3.10 知识检索（前端知识库页「知识检索」Tab）：包装三级降级检索 service；
# 逐块命中带真实分数（仅向量级——余弦相似度/重排序分，A-16 不造分数），
# 降级轨迹如实返回（A-14）。
# ----------------------------------------------------------------------
class SearchBody(BaseModel):
    query: str
    kb_ids: list[str] | None = None


@router.post("/search")
def kb_search(body: SearchBody) -> dict[str, Any]:
    q = body.query.strip()
    if not q:
        raise HTTPException(status_code=422, detail="检索内容不能为空")
    if body.kb_ids is not None and not body.kb_ids:
        raise HTTPException(status_code=422, detail="kb_ids 为空数组时请传 null（=不限库）")
    from knowledge.service import get_knowledge_service

    t0 = time.perf_counter()
    r = get_knowledge_service().query(q, kb_ids=body.kb_ids)
    docs = {d["doc_id"]: d for d in kb_store.list_documents(limit=1000)}

    def doc_name(doc_id: str) -> str:
        d = docs.get(doc_id)
        return str((d or {}).get("filename") or doc_id)

    hits = [
        {
            "doc_id": h.get("doc_id") or "?",
            "doc_name": doc_name(h.get("doc_id") or "?"),
            "location": h.get("location") or "?",
            "text": h.get("text", ""),
            "score": h.get("score"),
            # T17.2（ADR-016 §2）：hybrid 级携带命中路名（如 ["bm25","vector"]）；
            # 单路级无此键 → None（诚实：非融合层级不造路名）
            "paths": h.get("paths"),
            # T17.3（ADR-016 §3）：融合混排中的图谱实体项 kind="graph"，chunk 项无此键
            "kind": h.get("kind"), "key": h.get("key"), "label": h.get("label"),
        }
        for h in (r.hits or [])[:10]
    ]
    # 非向量级无逐块数据：聚合内容整体作为单条命中（如实不带分数）
    if not hits and r.ok:
        hits = [{"doc_id": "", "doc_name": "聚合结果（本层级无逐块粒度）", "location": "", "text": r.content, "score": None}]
    return {
        "level": r.level,
        "ok": r.ok,
        "degraded_from": r.degraded_from,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "hits": hits,
        "refs": r.refs,
    }


# ----------------------------------------------------------------------
# T3.4 图谱可视化数据接口（力导向全图 + 邻域子图；节点带来源 doc 可反跳）
# ----------------------------------------------------------------------
def _graph_store():
    from storage.neo4j_store import Neo4jStore

    store = Neo4jStore()
    if not store.available():
        raise HTTPException(status_code=503, detail="Neo4j 不可达，图谱查询未执行（如实降级）")
    return store


@router.get("/graph")
def graph(limit: int = 300, q: str = "") -> dict:
    store = _graph_store()
    try:
        opts = {"query": q.strip()} if q.strip() else {}
        # 全图允许更多节点，名称检索及邻域查询仍保留各自的上限。
        return store.graph_sample(limit=min(max(limit, 1), 500 if opts else 1000), **opts)
    finally:
        if hasattr(store, "close"):
            store.close()


@router.get("/graph/neighborhood")
def graph_neighborhood(key: str, depth: int = 2, limit: int = 100, label: str | None = None) -> dict:
    store = _graph_store()
    try:
        opts = {"label": label} if label else {}
        return store.neighborhood(key=key, depth=depth, limit=min(max(limit, 1), 300), **opts)
    finally:
        if hasattr(store, "close"):
            store.close()


class EditNode(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(max_length=4000)
    revision: int = Field(ge=0)


@router.patch("/graph/nodes/{key}")
def edit_graph_node(key: str, body: EditNode, user: str = Depends(require_admin)) -> dict:
    from storage import cache

    store = _graph_store()
    try:
        try:
            node = store.edit_entity(key=key, actor=user, **body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if node is None:
            raise HTTPException(status_code=409, detail="节点已变更、停用或不存在，请刷新后重试")
        # Old embeddings were cleared atomically. Never treat a failed re-embed as an edit failure.
        cache.invalidate_kb()
        embedded = store.refresh_edited_embedding(node)
        invalidated = cache.invalidate_kb() >= 0
        return {"node": node, "embedded": embedded, "invalidated": invalidated}
    finally:
        store.close()


@router.get("/status")
def kb_status(user: str = Depends(require_user)) -> dict[str, Any]:
    """知识库现状诚实上报（网关可达版 /knowledge/status，T4.4 系统管理页用）。"""
    from knowledge.service import get_knowledge_service
    from storage import kb_store

    svc = get_knowledge_service()
    status: dict[str, Any] = {
        "kb_levels_enabled": svc.enable_kb_levels,
        "graphrag_sdk": svc.sdk is not None,
        "dynamic_corpus_chunks": len(svc._dynamic_sources),
    }
    status.update(kb_store.doc_stats())
    if svc.enable_kb_levels:
        try:
            from kb.vector_store import ChunkVectorStore

            status["vector_available"] = ChunkVectorStore().available()
        except Exception:
            status["vector_available"] = False
        try:
            from storage.neo4j_store import Neo4jStore

            status["neo4j_available"] = Neo4jStore().available()
        except Exception:
            status["neo4j_available"] = False
    return status


# ----------------------------------------------------------------------
# PHASE-006 T6.6 命中原文预览：审阅参数 source_ref(doc#loc) → 知识原文段落
# ----------------------------------------------------------------------
@router.get("/refs")
def resolve_ref(doc_id: str, location: str, user: str = Depends(require_user)) -> dict:
    """引用解析：返回 chunk 原文 + 文档名 + 所属库（审阅页「查看知识原文」用）。

    文档已物理删除 → 404 如实（出处三件套缺失时前端提示「出处文档已删除」）。
    """
    doc = kb_store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="出处文档已删除")
    chunks = kb_store.get_chunks(doc_id)
    matches = [c["text"] for c in chunks if c["location"] == location]
    if not matches:
        raise HTTPException(status_code=404, detail="原文位置未匹配，请核对文档和页段")
    text = "\n\n".join(matches)
    base_names = [t["base_name"] for t in kb_store._doc_base_tags([doc_id]) if t["doc_id"] == doc_id]
    return {
        "doc_id": doc_id,
        "filename": doc["filename"],
        "location": location,
        "text": text,
        "bases": base_names,
    }


@router.post("/graph/snapshot")
def snapshot_graph(user: str = Depends(require_admin)) -> dict:
    """GraphML 全图快照（T11.7，P2-3 承接）：Neo4j 在线导出 → MinIO knowledge-dumps 桶。

    定时化由 deploy/backup/backup.sh 调用本端点；备份是快照语义，deprecated 节点同样入图。"""
    from storage.neo4j_store import Neo4jStore, Neo4jStoreError
    from storage import object_store
    from app_config import BUCKET_KNOWLEDGE_DUMPS

    try:
        snap = Neo4jStore().graphml_snapshot()
    except Neo4jStoreError as exc:
        raise HTTPException(status_code=503, detail=f"GraphML 快照失败: {exc}") from exc
    ts = time.strftime("%Y%m%d-%H%M%S")
    object_key = f"graphml/knowledge_{ts}.graphml"
    ref = object_store.upload_bytes(snap["xml"].encode("utf-8"), BUCKET_KNOWLEDGE_DUMPS, object_key,
                                    content_type="application/xml")
    return {"bucket": ref["bucket"], "object_key": ref["object_key"],
            "nodes": snap["nodes"], "edges": snap["edges"]}
