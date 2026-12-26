"""L1 多层缓存（T9.6，PHASE-009 §2.6）。

三层键与失效纪律：
- cache:llm:call:{sha256(model+messages+temperature等kwargs)}   TTL 7d   开关 LLM_CACHE_ENABLED（默认开）
  供应商配置变更时随 reload_providers 一并清空；
- cache:kb:query:{sha256(query+kb_ids)}                         TTL 24h  KB 任何变更必清 cache:kb:*
  （文档增删/抽取确认/索引重建/删库——kb_store 变更方法统一挂钩）；降级级 text/unavailable 不缓存，
  避免劣化结果被粘住；
- cache:codegen:{sha256(IR2 参数指纹+生成配置指纹)}               TTL 30d  参数方案或生成配置
  （参考范例/提示词/领域规则版本，T16.0 A0-3）变更自然 miss；值=JSON envelope（script+gen_meta，
  命中可追溯旧生成配置）；A3 修复循环（_fix）不查缓存，保证失败重试真实执行；
  仅「首轮生成且沙箱一次通过」的脚本写入——失败/修复产物不缓存（T16.4 deposit 教训：
  失败脚本进缓存致 gate 驳回 rework 同键命中坏脚本，循环无法换新采样）。

运行纪律：Redis 不可用一律静默旁路（缓存故障不阻断主链路，60s 后重试连接）；
命中/未命中计数线程安全，GET /api/v1/kb/status 暴露（阶段 10 告警数据源；
计数按进程独立——API 与 worker 是两个进程，/status 汇报的是 API 进程视角，如实标注）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any

from app_config import REDIS_URL, SONAR_LITE

logger = logging.getLogger("sonarcad.cache")

TTL_LLM_S = 7 * 86400
TTL_KB_S = 24 * 3600
TTL_CODEGEN_S = 30 * 86400

_RECONNECT_INTERVAL_S = 60.0
_state: dict[str, Any] = {"client": None, "failed_at": 0.0, "lock": threading.Lock()}
_counters: dict[str, list[int]] = {
    "llm": [0, 0], "kb": [0, 0], "codegen": [0, 0],
}
_counters_lock = threading.Lock()


def _get_client():
    """惰性 Redis 客户端；不可用时静默旁路（60s 后才重试，避免每次调用都吃连接超时）。"""
    if SONAR_LITE:
        return None
    now = time.time()
    if _state["client"] is None:
        if now - _state["failed_at"] < _RECONNECT_INTERVAL_S:
            return None
        with _state["lock"]:
            if _state["client"] is None:
                if time.time() - _state["failed_at"] < _RECONNECT_INTERVAL_S:
                    return None
                try:
                    import redis

                    client = redis.Redis.from_url(
                        REDIS_URL, socket_timeout=2, socket_connect_timeout=2,
                        decode_responses=True,
                    )
                    client.ping()
                    _state["client"] = client
                    logger.info("L1 缓存 Redis 已连接: %s", _mask(REDIS_URL))
                except Exception as exc:  # noqa: BLE001 - 缓存故障不阻断主链路
                    _state["failed_at"] = time.time()
                    logger.warning("L1 缓存 Redis 不可用，旁路（主链路不受影响）: %s", exc)
                    return None
    return _state["client"]


def _mask(url: str) -> str:
    if "://" in url and "@" in url:
        creds, _, host = url.rpartition("@")
        scheme, _, _ = creds.partition("://")
        return f"{scheme}://****@{host}"
    return url


def fingerprint(*parts: Any) -> str:
    """缓存键指纹：canonical JSON → sha256。"""
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _bump(layer: str, hit: bool) -> None:
    with _counters_lock:
        _counters[layer][0 if hit else 1] += 1
    # Prometheus 侧同步打点（T10.1a）：本进程计数，随 /metrics（API）或 :9101（worker）暴露
    try:
        from observability.metrics import observe_cache

        observe_cache(layer, hit)
    except Exception:
        pass  # 指标故障不影响缓存主链路


def get_str(layer: str, key: str) -> str | None:
    """命中返回缓存值；未命中/Redis 不可用返回 None（不可用时计数不动，避免污染命中率）。"""
    client = _get_client()
    if client is None:
        return None
    try:
        value = client.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("L1 缓存读取失败（旁路）: %s", exc)
        return None
    _bump(layer, value is not None)
    return value


def set_str(key: str, value: str, ttl_s: int) -> bool:
    client = _get_client()
    if client is None:
        return False
    try:
        client.setex(key, ttl_s, value)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("L1 缓存写入失败（旁路）: %s", exc)
        return False


def get_json(layer: str, key: str) -> Any | None:
    raw = get_str(layer, key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def set_json(key: str, value: Any, ttl_s: int) -> bool:
    return set_str(key, json.dumps(value, ensure_ascii=False, default=str), ttl_s)


# ---- 三层专用入口（键名约定集中于此） ----
def llm_cache_key(provider_tag: str, messages: list[dict[str, str]], kwargs: dict[str, Any],
                  *, scope: str | None = None) -> str:
    """provider_tag = "{base_url}|{model}"（T9.6 修订：不含供应商标识会让 mock/换供应商
    场景跨实例命中旧响应——e2e 不可重复的实测教训）。timeout_s 不参与（不影响生成语义）。"""
    semantic = {k: v for k, v in kwargs.items() if k != "timeout_s"}
    # 新采样作用域单独入键，不进入请求体。无作用域的旧调用保留原键。
    parts = [provider_tag, messages, semantic]
    if scope:
        parts.append(scope)
    return f"cache:llm:call:{fingerprint(*parts)}"


def kb_cache_key(query: str, kb_ids: list[str] | None, fusion: str | None = None) -> str:
    """T14.8（审查问题 9b）：范围语义入键——None=不过滤（unscoped，SDK 全局索引可达）
    与 []/库列表=scoped（仅归属文档）检索语义不同，此前 `kb_ids or []` 把两者合并成
    同一缓存键，TTL 内先入者污染另一语义（审查用例 15）。键内含排序后的范围集合。
    T17.2（ADR-016 §2）：fusion=融合配置指纹（BM25 开关+语料 fingerprint）——融合结果
    与旧单路结果不混缓存；None=键与融合前逐字节一致（关闭态回滚保证）。"""
    if kb_ids is None:
        scope = "unscoped"
    else:
        scope = f"scoped:{','.join(sorted(str(k) for k in kb_ids))}" or "scoped:all-owned"
    if fusion is None:
        # None 不入指纹材料（fingerprint(*parts) 的 canonical JSON 会序列化 None）——
        # 关闭态键与融合前逐字节一致
        return f"cache:kb:query:{fingerprint(query, scope)}"
    return f"cache:kb:query:{fingerprint(query, scope, fusion)}"


def codegen_cache_key(
    ir2: dict[str, Any],
    provider_tag: str = "",
    ref_fingerprint: str | None = None,
    prompt_version: str = "",
    rules_version: str = "",
    attempt: int = 0,
    *,
    scope: str | None = None,
) -> str:
    """IR2 参数指纹 + 生成配置指纹（T16.0 A0-3，PHASE-016）：design_document +
    parameters（A2 产物变动即 miss）+ 供应商标识（同 IR2 换供应商应 miss）+
    参考范例指纹（"{catalog_version}:{内容 sha256}"；None=未注入参考）+ 有效提示词
    版本 + 领域规则版本——同 IR2 换范例/提示词/规则必须 miss，参考更新对既有方案生效。
    attempt（T19.6，ADR-019 决策 5）：同会话重派采样序号（调用方传既有 IR3 快照数，含
    已失效）——attempt>0 才入指纹材料（首派 0 与旧键逐字节一致，关闭态回滚保证）；
    scope 隔离不同会话及不同返工意见。A3 将重采样的外层键传给内层模型缓存。"""
    parts: list[Any] = [
        ir2.get("design_document", ""), ir2.get("parameters", []),
        provider_tag, ref_fingerprint, prompt_version, rules_version,
    ]
    if attempt:
        parts.append(f"attempt:{int(attempt)}")
    if scope:
        parts.append(scope)
    key = fingerprint(*parts)
    return f"cache:codegen:{key}"


def invalidate_kb() -> int:
    """KB 任何变更必清 cache:kb:*（返回删除键数；Redis 不可用返回 -1 如实）。"""
    if SONAR_LITE:
        return 0
    client = _get_client()
    if client is None:
        return -1
    deleted = 0
    try:
        cursor = 0
        while True:
            cursor, keys = client.scan(cursor=cursor, match="cache:kb:*", count=500)
            if keys:
                deleted += client.delete(*keys)
            if cursor == 0:
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache:kb:* 清理失败: %s", exc)
        return -1
    if deleted:
        logger.info("KB 变更：已清空 cache:kb:* 共 %d 键", deleted)
    return deleted


def invalidate_llm() -> int:
    """供应商配置变更时清 cache:llm:call:*（reload_providers 钩子调用）。"""
    if SONAR_LITE:
        return 0
    client = _get_client()
    if client is None:
        return -1
    deleted = 0
    try:
        cursor = 0
        while True:
            cursor, keys = client.scan(cursor=cursor, match="cache:llm:call:*", count=500)
            if keys:
                deleted += client.delete(*keys)
            if cursor == 0:
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache:llm:call:* 清理失败: %s", exc)
        return -1
    return deleted


def stats() -> dict[str, Any]:
    """命中率计数（阶段 10 告警数据源；本进程视角）。先触发惰性连接（含 60s 退避），
    保证 redis_available 不因「尚无缓存操作」而失真。"""
    client = _get_client()
    with _counters_lock:
        layers = {
            name: {"hit": c[0], "miss": c[1]}
            for name, c in _counters.items()
        }
    for name, c in layers.items():
        total = c["hit"] + c["miss"]
        c["hit_rate"] = round(c["hit"] / total * 100, 2) if total else None  # A-16：无数据不造假
    return {"redis_available": client is not None, "redis_enabled": not SONAR_LITE, "layers": layers}


def reset_stats() -> None:
    """测试用：清零本进程计数。"""
    with _counters_lock:
        for c in _counters.values():
            c[0] = 0
            c[1] = 0
