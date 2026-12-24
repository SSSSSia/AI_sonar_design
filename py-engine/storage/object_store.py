"""MinIO 对象存储封装（T1.5，D-10）。

桶：step-models（STEP 产物）/ cad-scripts（生成脚本）/ kb-docs（知识库原文件，T3.1）。
IR 中只存引用 {bucket, object_key[, sha256]}（P3 §8.3：不直接传递大对象）；
T14.5 起 artifact 上传附带内容 SHA-256——历史产物不可覆盖、可独立核对（审查问题 4a）。
"""

from __future__ import annotations

import hashlib
import io
import logging
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from minio import Minio

from app_config import (
    BUCKET_CAD_SCRIPTS,
    BUCKET_CAD_TUNES,
    BUCKET_KB_DOCS,
    BUCKET_KNOWLEDGE_DUMPS,
    BUCKET_REF_SCRIPTS,
    BUCKET_SESSION_ATTACHMENTS,
    BUCKET_STEP_MODELS,
    MINIO_ACCESS_KEY,
    MINIO_ENDPOINT,
    MINIO_SECRET_KEY,
)

logger = logging.getLogger("sonarcad.objectstore")

_client: Minio | None = None
_buckets_ready = False


def _get_client() -> Minio:
    global _client
    if _client is None:
        _client = Minio(
            MINIO_ENDPOINT,
            access_key=MINIO_ACCESS_KEY,
            secret_key=MINIO_SECRET_KEY,
            secure=False,
        )
    return _client


def _ensure_buckets() -> None:
    global _buckets_ready
    if _buckets_ready:
        return
    c = _get_client()
    for bucket in (BUCKET_STEP_MODELS, BUCKET_CAD_SCRIPTS, BUCKET_KB_DOCS, BUCKET_CAD_TUNES, BUCKET_KNOWLEDGE_DUMPS, BUCKET_REF_SCRIPTS, BUCKET_SESSION_ATTACHMENTS):
        if not c.bucket_exists(bucket):
            c.make_bucket(bucket)
            logger.info("MinIO 桶已创建: %s", bucket)
    _buckets_ready = True


def upload_artifact(local_path: Path, bucket: str, object_key: str) -> dict[str, str]:
    """上传文件，返回 IR 文件引用 {bucket, object_key, sha256}（T14.5 增内容哈希）。"""
    _ensure_buckets()
    c = _get_client()
    c.fput_object(bucket, object_key, str(local_path))
    sha = hashlib.sha256(local_path.read_bytes()).hexdigest()
    logger.info("产物已上传 %s/%s (%s 字节, sha256=%s)",
                bucket, object_key, local_path.stat().st_size, sha[:12])
    return {"bucket": bucket, "object_key": object_key, "sha256": sha}


def upload_bytes(data: bytes, bucket: str, object_key: str, content_type: str = "application/octet-stream") -> dict[str, str]:
    """上传字节内容（T3.1 KB 文档原文件）。返回引用附内容哈希（T14.5）。"""
    _ensure_buckets()
    c = _get_client()
    c.put_object(bucket, object_key, io.BytesIO(data), length=len(data), content_type=content_type)
    return {"bucket": bucket, "object_key": object_key, "sha256": hashlib.sha256(data).hexdigest()}


def upload_text(text: str, bucket: str, object_key: str) -> dict[str, str]:
    return upload_bytes(text.encode("utf-8"), bucket, object_key, content_type="text/plain")


def download_text(bucket: str, object_key: str) -> str:
    """读取对象正文文本（T16.1 范例 DB 源/管理查看）。失败抛异常由调用方降级（A-14）。"""
    _ensure_buckets()
    resp = _get_client().get_object(bucket, object_key)
    try:
        return resp.read().decode("utf-8")
    finally:
        resp.close()
        resp.release_conn()


def download_bytes(bucket: str, object_key: str) -> bytes:
    """读取对象原始字节（T17.6 范例三视图 PNG 查看）。失败抛异常由调用方降级。"""
    _ensure_buckets()
    resp = _get_client().get_object(bucket, object_key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


def remove_object(bucket: str, object_key: str) -> None:
    """删除对象（T3.1 文档删除同步清理，§6 ⑦）。对象不存在时静默（幂等）。"""
    _ensure_buckets()
    _get_client().remove_object(bucket, object_key)


class A3Artifacts:
    """本次 A3 调用独占的两个对象。只记录实际发起过 PUT 的键，绝不按前缀清理。"""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.attempted: list[tuple[str, str]] = []
        self.step = None
        self.script_sha = None
        self.retained = False

    def upload(self, step_file: Path, script: str):
        if self.attempted:
            raise RuntimeError("同一次 A3 只能上传一对产物")
        prefix = f"{self.session_id}/a3/{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex}"
        # 先登记再请求。对象已写入但 ACK 丢失时，失败分支也能精确补偿。
        self.attempted.append((BUCKET_STEP_MODELS, f"{prefix}/sonar_model.step"))
        step = upload_artifact(step_file, *self.attempted[-1])
        self.attempted.append((BUCKET_CAD_SCRIPTS, f"{prefix}/generated_script.py"))
        source = upload_text(script, *self.attempted[-1])
        self.step, self.script_sha = dict(step), source.get("sha256")
        return step, source

    def verify(self, ir3: dict) -> None:
        script = ir3.get("cadquery_script")
        if (not self.step or ir3.get("step_file") != self.step or not isinstance(script, str)
                or hashlib.sha256(script.encode("utf-8")).hexdigest() != self.script_sha):
            raise RuntimeError("IR3 与本次上传的 STEP 或脚本不一致，已停止保存")

    def discard(self) -> None:
        if self.retained:
            return
        for bucket, key in reversed(self.attempted):
            try:
                remove_object(bucket, key)
            except Exception as exc:
                # 保留原始故障。键来自服务端，供运维对账；不打印异常正文或认证信息。
                logger.error("A3 补偿未确认，请核查 %s/%s (%s)", bucket, key, type(exc).__name__)


_active_a3: ContextVar[A3Artifacts | None] = ContextVar("active_a3", default=None)


@contextmanager
def a3_artifacts(session_id: str):
    """将工具写入与本次任务绑定。快照已提交或结果未知时由调用方显式保留。"""
    batch = A3Artifacts(session_id)
    token = _active_a3.set(batch)
    try:
        yield batch
    finally:
        _active_a3.reset(token)
        batch.discard()


def upload_a3_pair(session_id: str, step_file: Path, script: str) -> tuple[dict, dict]:
    batch = _active_a3.get()
    if batch is not None:
        if session_id != batch.session_id:
            raise RuntimeError("A3 上传会话与当前任务不一致")
        return batch.upload(step_file, script)
    # 单独运行 Agent 时没有 worker 的数据库提交点，双写成功后即交还调用方。
    with a3_artifacts(session_id) as standalone:
        pair = standalone.upload(step_file, script)
        standalone.retained = True
        return pair
