"""估算一次文本 chat 的窗口占用。可选本地分词器，禁止联网下载或执行模型代码。"""

from __future__ import annotations

import os
from functools import lru_cache

DEFAULT_WINDOW = 32_768
CHAT_RESERVE = 512  # 未使用服务端 chat template，额外预留对话包装空间。


@lru_cache(maxsize=1)
def _load(path: str):
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(path)
    # 模型配置可能默认截断或补齐，计数时二者都会导致错误预算。
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


def window() -> int:
    limit = int(os.getenv("SONAR_CONTEXT_TOKENS") or DEFAULT_WINDOW)
    if limit <= 0:
        raise ValueError("SONAR_CONTEXT_TOKENS 必须为正数")
    return limit


def input_cost(messages: list[dict]) -> int:
    """只接收系统/用户等纯文本消息。无本地分词器时用 UTF-8 字节数保守估算。"""
    path = os.getenv("SONAR_TOKENIZER_JSON", "").strip()
    encoder = _load(path) if path else None
    total = CHAT_RESERVE
    for msg in messages:
        if set(msg) != {"role", "content"} or not isinstance(msg["content"], str):
            raise ValueError("只支持纯文本 role/content 消息")
        total += 8
        for text in (msg["role"], msg["content"]):
            total += (len(encoder.encode(text, add_special_tokens=False).ids)
                      if encoder else len(text.encode("utf-8")))
    return total


def fits(messages: list[dict], max_tokens: int) -> bool:
    return input_cost(messages) + max_tokens <= window()


def require_fit(messages: list[dict], max_tokens: int) -> None:
    cost = input_cost(messages)
    limit = window()
    if cost + max_tokens > limit:
        raise ValueError(f"上下文预算不足，输入估算 {cost}，预留输出 {max_tokens}，窗口 {limit}")
