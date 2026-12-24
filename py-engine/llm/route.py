"""Process-level route. Opting in never mutates the provider registry."""
import os

PINNED = "siliconflow-8b"
ENDPOINT = "https://api.siliconflow.cn/v1"
CHAT_MODEL = "Qwen/Qwen3-8B"
EMBED_MODEL = "BAAI/bge-m3"


def pinned() -> bool:
    mode = os.environ.get("SONAR_MODEL_ROUTE", "").strip().lower() or "default"
    if mode not in {"default", PINNED}:
        raise RuntimeError("SONAR_MODEL_ROUTE 只能为 default 或 siliconflow-8b，请确认后重启。")
    return mode == PINNED


def cloud_embeddings() -> bool:
    return pinned() and os.environ.get("SONAR_CLOUD_EMBEDDINGS") == "1"


def cloud_key() -> str:
    key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if not key or not key.isascii() or any(not (32 < ord(ch) < 127) for ch in key):
        raise RuntimeError("当前进程缺少有效的 SILICONFLOW_API_KEY，未切换至其他供应商。")
    return key
