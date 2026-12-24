"""embedding 客户端（T3.2）：复用当前 LLM 供应商的 /embeddings 接口（BAAI/bge-m3，1024 维）。

不可用返回 None——调用方如实降级（向量层跳过、检索落文本级），绝不伪造向量（A-16）。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from llm import route
from app_config import KB_EMBED_DIM, KB_EMBED_MODEL, LLM_MAX_RETRIES

logger = logging.getLogger("sonarcad.kb.embed")


def embed_texts(texts: list[str], timeout_s: int = 60, batch_size: int = 32) -> list[list[float]] | None:
    """批量向量化（内部分批，避免大文档单请求超限）。失败/维度不符返回 None（降级）。"""
    if not texts:
        return []
    try:
        fixed = route.pinned()
        if fixed and not route.cloud_embeddings():
            logger.info("未开启云端向量请求，保留关键词检索")
            return None
        if fixed and (KB_EMBED_MODEL != route.EMBED_MODEL or KB_EMBED_DIM != 1024):
            logger.warning("云端向量配置不一致，跳过向量请求")
            return None
        from llm.adapter import active_provider

        provider = active_provider()
    except RuntimeError as exc:
        logger.warning("embedding 跳过：无可用供应商 %s", exc)
        return None
    if fixed:
        from llm.sanitize import sanitize_text
        texts = [sanitize_text(t)[0] for t in texts]
    url = provider.base_url.rstrip("/") + "/embeddings"
    headers = {"Authorization": f"Bearer {provider.api_key.get_secret_value()}"}

    def _call(batch: list[str]) -> list[list[float]] | None:
        for attempt in range(LLM_MAX_RETRIES + 1):
            try:
                resp = httpx.post(
                    url,
                    headers=headers,
                    json={"model": KB_EMBED_MODEL, "input": batch},
                    timeout=timeout_s, trust_env=not fixed,
                )
                if resp.status_code != 200:
                    logger.warning("embedding HTTP %s（第 %d 次）", resp.status_code, attempt + 1)
                    if 400 <= resp.status_code < 500 and resp.status_code != 429:
                        return None
                    continue
                data = sorted(resp.json()["data"], key=lambda d: d["index"])
                vectors = [d["embedding"] for d in data]
                if len(vectors) != len(batch):
                    logger.warning("embedding 返回数量不符 %d != %d", len(vectors), len(batch))
                    return None
                if (any(len(v) != KB_EMBED_DIM for v in vectors)
                        or [d["index"] for d in data] != list(range(len(batch)))):
                    logger.warning("embedding 维度或结果顺序不符")
                    return None
                return vectors
            except Exception as exc:
                logger.warning("embedding 异常（第 %d 次）: %s", attempt + 1, type(exc).__name__)
        return None

    out: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        part = _call(texts[i : i + batch_size])
        if part is None:
            return None
        out += part
    return out
