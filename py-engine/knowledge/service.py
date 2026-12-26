# -*- coding: utf-8 -*-
"""
知识库检索服务（T1.6，迁移自旧仓库 graphrag_service/service.py ★直接迁移 + v2 适配）
=====================================================================================

对 Agent 暴露统一检索接口。v2 适配点：
1. **结构化结果**：返回 RetrievalResult（content + 命中层级 + 降级轨迹），
   降级事件对上游可见（A-14/A-16 诚实交代），Agent 不得把降级结果伪装成图谱命中；
2. **lazy import**：GraphRAG SDK（graphrag/litellm 重依赖）延迟加载，
   未安装时自动落到文本级，测试与轻量环境可跑；
3. **路径可配**：KB 目录走 app_config（KNOWLEDGE_KB_DIR，默认 py-engine/knowledge/kb）。

三级降级策略（A-14）：local（图谱检索）→ basic（语义向量）→ text（关键词），
任一级失败降级不报错中断。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("sonarcad.knowledge")

from llm import route
from app_config import KNOWLEDGE_KB_DIR
from knowledge.graphrag_sources import source_hits, source_stamp


@dataclass
class RetrievalResult:
    """统一检索结果。level ∈ {local, basic, text, unavailable}。

    refs = 来源引用列表 [{doc_id, location}]（E2 溯源最小单元，宪法 §6 ②）：
    - text 级：doc_id=来源文件名、location=段落序号（T3 分块管线上线后升级为页码/章节）
    - local/basic 级：只接受 GraphRAG Sources 中可逐字回切到索引的片段
    """

    content: str
    level: str
    degraded_from: list[str] = field(default_factory=list)
    refs: list[dict[str, str]] = field(default_factory=list)
    # U3.10 知识检索 Tab：向量层逐块命中 [{doc_id, location, text, score}]（score=pgvector
    # 真实距离，重排序开启时为重排序分）；SDK 原文保留顺序且不造分数。随 L1 缓存往返。
    hits: list[dict[str, Any]] = field(default_factory=list)
    # 单路+图的公开 hits 保留原文名次，批检索消费同次查询中的图实体（不解析展示文本）。
    graph_hints: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.level != "unavailable"

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "level": self.level,
            "degraded_from": self.degraded_from,
            "refs": self.refs,
            "hits": self.hits,
        }


def _load_sdk(kb_dir: Path):
    """lazy 加载 GraphRAG SDK；不可用返回 None（自然落到文本级）。"""
    try:
        from knowledge.sdk import GraphRAGSDK  # 延迟 import：graphrag 是重依赖

        return GraphRAGSDK(root_dir=str(kb_dir))
    except Exception as exc:
        logger.warning("GraphRAG SDK 不可用（未安装或初始化失败），检索将使用文本级: %s", exc)
        return None


class GraphRAGService:
    """知识库检索服务（同步接口；worker/A1 在同步上下文使用）。

    使用示例:
        svc = GraphRAGService()
        r = svc.query("拖曳线列阵声呐的系统组成")
        r.content / r.level / r.degraded_from

    A-14 三级降级（T3.2 补全，enable_kb_levels=True 时启用后两级）：
      local(SDK 图谱) → basic(SDK 向量) → graph(自建 Neo4j 实体层) → vector(pgvector) → text(关键词)
    测试场景可直接构造 GraphRAGService()（默认关 KB 扩展级，行为与阶段 1 一致）。
    """

    def __init__(self, kb_dir: Optional[str | Path] = None, enable_kb_levels: bool = False):
        self.kb_dir = Path(kb_dir or KNOWLEDGE_KB_DIR).resolve()
        # 全局 SDK 独立读取 settings.yaml，固定云路由下只允许业务图谱和文档检索。
        self.sdk = None if route.pinned() else _load_sdk(self.kb_dir)
        self.enable_kb_levels = enable_kb_levels
        # T17.2（ADR-016 §2）：BM25 稀疏路开关——关闭=检索链行为与融合前逐字节一致（回滚保证）
        import app_config as _cfg

        self.bm25_enabled = _cfg.KB_BM25_ENABLED.lower() in ("1", "true", "yes")

        # 文本级降级的语料：input 目录全部 txt（保留 (文件名, 段落) 结构供溯源）
        self.kb_text: Optional[str] = None
        self._paragraph_sources: list[tuple[str, int, str]] = []  # (doc_id, para_idx, text)
        input_dir = self.kb_dir / "input"
        if input_dir.is_dir():
            chunks: list[str] = []
            for t in sorted(input_dir.glob("*.txt")):
                for i, para in enumerate(
                        p.strip() for p in t.read_text(encoding="utf-8", errors="ignore").split("\n\n")
                ):
                    if para:
                        chunks.append(para)
                        self._paragraph_sources.append((t.name, i, para))
            if chunks:
                self.kb_text = "\n\n".join(chunks)

        # T3.2 动态语料（KB 管线 indexed 文档的 chunks）与 KB 扩展级可用性缓存
        self._dynamic_sources: list[tuple[str, str, str]] = []  # (doc_id, location, text)
        self._kb_probe_cache: dict[str, tuple[bool, float]] = {}  # name -> (available, ts)
        self._corpus_loaded_at: float = 0.0  # 动态语料懒加载时间戳（TTL 30s）

    # ------------------------------------------------------------------
    # PHASE-006 库范围解析（D6-2/D6-9）：kb_ids → 允许 doc 集合；None = 不过滤（图谱接口等全量场景）
    # ----------------------------------------------------------------------
    def _scope_doc_ids(self, kb_ids: Optional[list[str]]) -> Optional[list[str]]:
        if kb_ids is None:
            return None  # 调用方明确要全量（不经归属过滤）
        from storage import kb_scope

        return kb_scope.resolve_doc_ids(kb_ids or None)  # [] = "全部库"（有任一归属）

    # ------------------------------------------------------------------
    # T3.2 动态语料注册（kb_build 语料层调用 / 查询时按 TTL 懒加载）
    # ------------------------------------------------------------------
    def refresh_dynamic_corpus(self, sources: list[tuple[str, str, str]]) -> int:
        """用 KB 管线 indexed 文档的 chunks 替换动态语料（doc_id, location, text）。"""
        self._dynamic_sources = list(sources)
        import time

        self._corpus_loaded_at = time.time()
        logger.info("KB 动态语料已刷新: %d chunks", len(sources))
        return len(self._dynamic_sources)

    def _ensure_corpus(self) -> None:
        """跨进程一致性（T3.2）：kb_build 在 worker 进程写库，本进程按 TTL 懒加载。"""
        import time

        if self._corpus_loaded_at and time.time() - self._corpus_loaded_at < 30:
            return
        try:
            from storage import kb_store

            chunks = kb_store.all_indexed_chunks()
            self.refresh_dynamic_corpus(
                [(c["doc_id"], c["location"], c["text"]) for c in chunks]
            )
        except Exception as exc:
            logger.warning("KB 动态语料懒加载失败（沿用内存语料）: %s", exc)
            import time

            self._corpus_loaded_at = time.time()  # 失败也计时，避免每查询打库

    def _all_text_sources(self) -> list[tuple[str, int, str]]:
        """文本级检索的合并语料：静态 KB 段落 + 动态 chunks（doc_id 直接作键）。"""
        return self._paragraph_sources + [
            (doc_id, -1, text) for doc_id, _loc, text in self._dynamic_sources
        ]

    def _dynamic_locations(self) -> dict[str, str]:
        """动态 chunk 的 (doc_id, text) → location 映射（溯源引用用）。"""
        return {text: loc for doc_id, loc, text in self._dynamic_sources}

    # ------------------------------------------------------------------
    # 单条查询（三级降级；kb_ids = PHASE-006 会话选库范围，空列表 = 全部库，None = 不过滤）
    # ------------------------------------------------------------------
    def query(self, query: str, kb_ids: Optional[list[str]] = None) -> RetrievalResult:
        """L1 检索缓存（T9.6）：键 = sha256(query+kb_ids)，TTL 24h；KB 任何变更经
        kb_store 钩子清 cache:kb:*。降级级 text/unavailable 不缓存（劣化结果不粘住）。
        耗时打点（T10.1a，告警③数据源）：命中层级作标签。"""
        import time as _t

        from storage import cache

        # T17.2（ADR-016 §2）：缓存键融合指纹——BM25 开关+语料版本入键，融合结果与旧单路
        # 结果不混缓存；关闭态 fusion=None → 键与融合前逐字节一致（cache.py 条件分支）。
        fusion_fp = None
        if self.bm25_enabled:
            try:
                from kb.bm25 import get_bm25_retriever

                fusion_fp = f"bm25:1|fp:{get_bm25_retriever().fingerprint or 'na'}"
            except Exception:  # noqa: BLE001 - 指纹获取失败不影响检索主链
                fusion_fp = "bm25:1|fp:err"
        if kb_ids is None and getattr(self, "sdk", None) is not None:
            # 摘要旧缓存没有 Sources。全局索引重建后不能复用旧文献归属。
            fusion_fp = f"{fusion_fp}|sdk-sources:1|{source_stamp(self.kb_dir)}"
        if route.pinned():
            fusion_fp = f"{fusion_fp}|{route.PINNED}|embed:{int(route.cloud_embeddings())}"
        key = cache.kb_cache_key(query, kb_ids, fusion=fusion_fp)
        t0 = _t.perf_counter()
        cached = cache.get_json("kb", key)
        if (cached is not None and "graph_hints" not in cached
                and cached.get("level") in ("vector+graph", "bm25+graph")):
            cached = None  # 旧结构缺少可回切的图实体，重取一次
        if cached is not None:
            result = RetrievalResult(
                cached.get("content", ""), cached.get("level", "text"),
                cached.get("degraded_from", []), cached.get("refs", []),
                cached.get("hits", []), cached.get("graph_hints", []),
            )
        else:
            result = self._query_uncached(query, kb_ids)
            if result.level not in ("text", "unavailable"):
                cache.set_json(key, {**result.to_dict(), "graph_hints": result.graph_hints}, cache.TTL_KB_S)
        try:
            from observability.metrics import observe_kb_query

            observe_kb_query(_t.perf_counter() - t0, result.level)
        except Exception:
            pass  # 指标故障不影响检索主链路
        return result

    def _query_uncached(self, query: str, kb_ids: Optional[list[str]] = None) -> RetrievalResult:
        degraded: list[str] = []
        scoped = kb_ids is not None
        doc_scope = self._scope_doc_ids(kb_ids) if scoped else None
        if scoped and not doc_scope:
            # A case-only library may have no document chunks. Never pass an empty
            # document scope to the global vector search.
            if kb_ids and self.enable_kb_levels:
                graph = self._try_neo4j(query, doc_scope=[], kb_ids=kb_ids)
                if graph is not None:
                    return RetrievalResult(graph[0], "graph", degraded, graph[1], graph[2])
            # T14.8（审查问题 9a 边界残留）：范围解析为空集（选定库无归属文档）——
            # 与文本级同口径如实 unavailable；不得把空列表传给向量检索退化成全库
            # （vector_store 语义「空列表=不过滤」）。
            return RetrievalResult(
                "选定知识库范围内无可检索知识（未归库不参与检索）", "unavailable", degraded
            )
        if scoped and self.sdk is not None:
            # D6-5：SDK 是单一全局索引，无法按库范围过滤——定向检索如实跳过
            degraded.append("sdk_kb_scope_unsupported")

        if self.sdk is not None and not scoped:
            # 第一级 local：图谱检索（无库范围时维持原行为）
            result = self._try_sdk("query_local_sync", query)
            if result is not None:
                return self._sdk_result(result, "local")
            degraded.append("local")

            # 第二级 basic：语义向量
            result = self._try_sdk("query_basic_sync", query)
            if result is not None:
                return self._sdk_result(result, "basic")
            degraded.append("basic")

        if self.enable_kb_levels:
            self._ensure_corpus()  # 动态语料懒加载（跨进程一致性）
            # 第三级 graph：自建 Neo4j 实体层（T3.2；SDK 未装时的真实图谱级）
            graph_hit = self._try_neo4j(query, doc_scope=doc_scope, kb_ids=kb_ids if scoped else None)
            if graph_hit is None:
                degraded.append("graph")
            elif self.sdk is None and "graphrag_sdk_unavailable" not in degraded:
                degraded.append("graphrag_sdk_unavailable")

            # 第四级 bm25+vector：chunk 级双路召回 RRF 融合（T17.2，ADR-016 §2）。
            # ★ graph 命中不短路语义延续（2026-09-26 回归：图谱命中即返回会让 A2 拿不到
            #   文档原文段落）。level 统一规则 = base + ("+graph" if 图谱命中)——base=vector
            #   时恰得既有字符串 "vector+graph"（零特例）；新增枚举只增不改：
            #   hybrid / bm25 / hybrid+graph / bm25+graph。
            # ★ bm25 关闭或未命中 → 落单路 vector 语义（与融合前逐字节一致，回滚保证）；
            #   退化语料下 BM25 可能整体零命中（BM25Okapi 负 IDF 下限，T17.1 实发）——
            #   如实降级不造路（A-16）。
            bm25_hit: Optional[tuple[str, list[dict[str, str]], list[dict[str, Any]]]] = None
            if self.bm25_enabled:
                bm25_hit = self._try_bm25(query, doc_scope=doc_scope)
                if bm25_hit is None:
                    degraded.append("bm25")

            vector_hit = self._try_vector(query, doc_scope=doc_scope)
            if vector_hit is None:
                degraded.append("vector")

            def _append_graph_context(content: str) -> str:
                """图上下文块追加（ADR-016 §2 次序契约：文档正文在前图上下文在后；
                T17.3 实体项按语义/融合名次取 top5，空列表=内容零改动）。"""
                entities = graph_hit[2] if graph_hit is not None else []
                top = [h for h in entities if h.get("text")][:5]
                if not top:
                    return content
                return content + ("\n\n知识图谱上下文（实体+邻域）：\n\n"
                                  + "\n\n".join(h["text"] for h in top))

            base: Optional[tuple[str, list[dict[str, str]], list[dict[str, Any]]]] = None
            level_base = ""
            if bm25_hit is not None and vector_hit is not None:
                fused = _rrf_fuse(bm25_hit[2], vector_hit[2],
                                  graph_hit[2] if graph_hit is not None else [])
                from kb.rerank import get_reranker

                reranker = get_reranker()
                if reranker.available():
                    fused = reranker.apply(query, fused)
                # T17.3 分区呈现（ADR-016 §2）：chunk 项 top5 文档正文在前，实体项（kind=
                # "graph"）top5 图上下文在后；chunk 侧选择不受实体影响（T16 防饥饿锚）；
                # hits 保留全局 RRF 混排（诚实可见三路名次）。
                chunk_items = [h for h in fused if not h.get("kind")]
                entity_items = [h for h in fused if h.get("kind") == "graph"][:5]
                content = "知识库混合检索结果（BM25+pgvector RRF 融合）：\n\n" + "\n\n---\n\n".join(
                    f"[{h.get('doc_id', '?')}#{h.get('location', '?')}]\n{h.get('text', '')}"
                    for h in chunk_items[:5]
                )
                if entity_items:
                    content += ("\n\n知识图谱上下文（实体+邻域，按融合名次）：\n\n"
                                + "\n\n".join(h.get("text", "") for h in entity_items))
                refs = [
                    {"doc_id": h.get("doc_id") or "?", "location": h.get("location") or "?"}
                    for h in chunk_items[:5]
                ]
                base = (content, _refs_with_kb(refs), fused[:10])
                level_base = "hybrid"
            elif vector_hit is not None:
                base = (_append_graph_context(vector_hit[0]), vector_hit[1], vector_hit[2][:10])
                level_base = "vector"
            elif bm25_hit is not None:
                base = (_append_graph_context(bm25_hit[0]), bm25_hit[1], bm25_hit[2][:10])
                level_base = "bm25"

            if base is not None:
                content, refs, hits_out = base
                level = level_base + ("+graph" if graph_hit is not None else "")
                if graph_hit is not None:
                    refs = _merge_refs(refs, graph_hit[1])
                hints = graph_hit[2][:5] if graph_hit is not None and level_base != "hybrid" else []
                return RetrievalResult(content, level, degraded, refs, hits_out, hints)
            if graph_hit is not None:
                content, refs = graph_hit[0], graph_hit[1]
                return RetrievalResult(content, "graph", degraded, refs, graph_hit[2])

        # 兜底 text：关键词（语料按 doc 集合过滤；全空 = 范围内零语料，如实返回不可用）
        if scoped:
            filtered = [s for s in self._dynamic_sources if s[0] in set(doc_scope or [])]
            if not filtered:
                return RetrievalResult(
                    "选定知识库范围内无可检索知识（未归库不参与检索）", "unavailable", degraded
                )
            content, refs = self._search_text_scoped(query, doc_scope or [])
            if self.sdk is None and not degraded:
                degraded.append("graphrag_sdk_unavailable")  # 如实交代为何直接落在文本级
            return RetrievalResult(content, "text", degraded, _refs_with_kb(refs))

        if self.kb_text or self._dynamic_sources:
            if self.sdk is None and not degraded:
                degraded.append("graphrag_sdk_unavailable")  # 如实交代为何直接落在文本级
            content, refs = self._search_text(query)
            return RetrievalResult(content, "text", degraded, _refs_with_kb(refs))

        return RetrievalResult(
            "知识库不可用：GraphRAG SDK 未初始化且知识库文本未加载", "unavailable", degraded
        )

    # ------------------------------------------------------------------
    # T3.2 KB 扩展级（graph / vector），带 TTL 可用性探测
    # ------------------------------------------------------------------
    def _probe_ok(self, name: str, probe) -> bool:
        import time

        cached = self._kb_probe_cache.get(name)
        now = time.time()
        if cached and now - cached[1] < 30:
            return cached[0]
        try:
            ok = bool(probe())
        except Exception:
            ok = False
        self._kb_probe_cache[name] = (ok, now)
        return ok

    def _try_neo4j(self, query: str, doc_scope: Optional[list[str]] = None,
                   kb_ids: Optional[list[str]] = None,
                   ) -> Optional[tuple[str, list[dict[str, str]], list[dict[str, Any]]]]:
        """graph 路（T3.2 建立；T17.3 升级为语义优先，ADR-016 §3）。

        语义路：查询向量 → 实体向量索引 → 1 跳邻域扩展拼 context_block；embedding 供应商
        不可用/向量索引缺失/语义零命中 → 回退 CONTAINS 老查询（find_entities_matching 契约
        不变，A-14 如实日志）。3 元组契约（T17.3）：第三位 = entity_hits 排序列表
        （kind:"graph" 标记，score=语义相似度或回退 None）——第三路带名次进 RRF。
        无实体命中返回 None。"""
        from storage.neo4j_store import Neo4jStore

        if not self._probe_ok("neo4j", lambda: Neo4jStore().available()):
            return None
        store = Neo4jStore()
        rows: list[dict[str, Any]] = []
        semantic = False
        try:
            from kb.embeddings import embed_texts

            vectors = embed_texts([query])
            if vectors:
                # scoped 时传 doc/kb 集合过滤；未 scoped 传 None（全量）
                rows = store.find_entities_semantic(
                    vectors[0], limit=5,
                    doc_ids=doc_scope if doc_scope is not None else None,
                    kb_ids=kb_ids if kb_ids is not None else None,
                )
                semantic = bool(rows)
        except Exception as exc:
            logger.warning("图谱语义检索不可用，回退关键词路（A-14）: %s", exc)
        if not rows:
            rows = store.find_entities_matching(
                query, limit=5,
                doc_ids=doc_scope if doc_scope is not None else None,
                kb_ids=kb_ids,
            )
        if not rows:
            return None
        entity_hits: list[dict[str, Any]] = []
        contents: list[str] = []
        refs: list[dict[str, str]] = []
        for r in rows:
            label, name = r.get("label", "?"), r.get("name", "?")
            if semantic and r.get("context_block"):
                line = r["context_block"]
            else:
                line = f"[{label}] {name}" + (f"：{r['description']}" if r.get("description") else "")
            contents.append(line)
            ref = {"doc_id": r.get("source_doc") or "kb-graph",
                   "location": f"{label}:{name}",
                   "kind": "graph",
                   # 实体自身带归属库（A5 沉淀节点 kb_id 属性）——2026-09-24 修正：
                   # 此前丢弃该字段，_refs_with_kb 按 doc 归属查不到 → 前端全落「未标注来源库」
                   **({"kb_id": str(r["kb_id"])} if r.get("kb_id") else {})}
            refs.append(ref)
            entity_hits.append({
                "doc_id": ref["doc_id"],
                "location": ref["location"],
                "text": line,
                "score": r.get("score"),
                "kind": "graph",
                "key": r.get("key"),
                "label": label,
                "name": name,
                **({"kb_id": str(r["kb_id"])} if r.get("kb_id") else {}),
            })
        header = ("知识图谱检索结果（Neo4j 实体层·语义+邻域）：\n\n" if semantic
                  else "知识图谱检索结果（Neo4j 实体层）：\n\n")
        content = header + "\n\n".join(contents)
        return content, _refs_with_kb(refs), entity_hits

    def _try_vector(self, query: str, doc_scope: Optional[list[str]] = None) -> Optional[tuple[str, list[dict[str, str]], list[dict[str, Any]]]]:
        from kb.embeddings import embed_texts
        from kb.rerank import get_reranker
        from kb.vector_store import ChunkVectorStore

        vs = ChunkVectorStore()
        if not self._probe_ok("vector", vs.available):
            return None
        vectors = embed_texts([query])
        if not vectors:
            return None
        # T13.6 交叉编码器重排序（§7.4）：配置可用时先扩量召回（fetch_k）→ 重排 → 截断
        # （top_n）；未配置/失败维持向量原序 top5（A-14 如实降级，主链路不受影响）。
        reranker = get_reranker()
        rerank_on = reranker.available()
        hits = vs.search(vectors[0], top_k=reranker.fetch_k if rerank_on else 5,
                         doc_ids=doc_scope if doc_scope is not None else None)
        if not hits:
            return None
        if rerank_on:
            hits = reranker.apply(query, hits)
        content = "知识库向量检索结果（pgvector chunks）：\n\n" + "\n\n---\n\n".join(
            f"[{h.get('doc_id', '?')}#{h.get('location', '?')}]\n{h.get('text', '')}"
            for h in hits
        )
        refs = [
            {"doc_id": h.get("doc_id") or "?", "location": h.get("location") or "?"}
            for h in hits
        ]
        # U3.10：逐块命中（含真实距离/重排序分）。T17.2 起返回**全量候选**（融合需宽召回），
        # 调用方（kb_levels 块）截断 [:10]——单路 vector 语义最终输出不变。
        return content, _refs_with_kb(refs), hits

    def _try_bm25(self, query: str, doc_scope: Optional[list[str]] = None,
                  ) -> Optional[tuple[str, list[dict[str, str]], list[dict[str, Any]]]]:
        """BM25 稀疏路（T17.2，kb/bm25.py；镜像 _try_vector 3 元组契约）。

        rerank 配置可用时按 fetch_k 宽召回（与 vector 路对称，融合后统一重排）；
        语料空/加载失败/零命中 → None（调用方降级，A-14 如实；退化语料见 T17.1 实发）。"""
        from kb.bm25 import bm25_search
        from kb.rerank import get_reranker

        reranker = get_reranker()
        hits = bm25_search(query, top_k=reranker.fetch_k if reranker.available() else 5,
                           doc_ids=doc_scope if doc_scope is not None else None)
        if not hits:
            return None
        content = "知识库稀疏检索结果（BM25）：\n\n" + "\n\n---\n\n".join(
            f"[{h.get('doc_id', '?')}#{h.get('location', '?')}]\n{h.get('text', '')}"
            for h in hits
        )
        refs = [
            {"doc_id": h.get("doc_id") or "?", "location": h.get("location") or "?"}
            for h in hits
        ]
        return content, _refs_with_kb(refs), hits

    # ------------------------------------------------------------------
    # 批量查询（并发 + 逐条降级，A1 的 4~8 条子查询用）
    # ------------------------------------------------------------------
    def query_batch(self, queries: list[str], kb_ids: Optional[list[str]] = None) -> list[RetrievalResult]:
        try:
            from observability.metrics import observe_kb_query_batch

            observe_kb_query_batch(len(queries))
        except Exception:
            pass  # 指标故障不影响检索主链路（SDK 未 scoped 旁路路径不经过 query()，批规模在此兜底记录）
        scoped = kb_ids is not None
        if self.sdk is not None and not scoped:
            try:
                results = self.sdk.query_batch_sync_with_fallback(queries)
                out: list[RetrievalResult] = []
                for q, r in zip(queries, results):
                    if r.get("success"):
                        out.append(self._sdk_result(r, "basic" if r.get("level") == "basic" else "local"))
                    elif self.kb_text:
                        content, refs = self._search_text(q)
                        out.append(RetrievalResult(content, "text", ["local", "basic"], refs))
                    else:
                        out.append(RetrievalResult(f"查询失败: {r.get('error', '未知错误')}", "unavailable"))
                # A-16 口径说明：SDK 批量路径单条时延不可拆分，不逐条记直方图（避免均摊值
                # 污染 P95）；现部署 graphrag SDK 未装、会话均 scoped，实际检索时延全走
                # query() 逐条如实记录。批规模已由 observe_kb_query_batch 记录。
                return out
            except Exception as exc:
                logger.warning("批量查询异常，降级到逐条文本搜索: %s", exc)

        # 逐条 query（scoped 时走库范围过滤路径；未 scoped 且无 SDK 时行为不变）
        out = []
        for q in queries:
            result = self.query(q, kb_ids=kb_ids) if scoped else self.query(q)
            if result.graph_hints:
                # Agent 读取结构化命中，保留 kind=graph；不污染原文排名或缓存对象。
                result = replace(result, hits=[*result.hits, *result.graph_hints], graph_hints=[])
            out.append(result)
        return out

    # ------------------------------------------------------------------
    # PHASE-006 D6-3：Agent 库路由（会话不选库时自主圈定相关知识库，依据留痕 IR1.kb_selection）
    # ------------------------------------------------------------------
    def route_bases(self, queries: list[str]) -> dict[str, Any]:
        """最多五次有范围的联合检索，按来源统计库命中，最多三个优先库。

        向量近邻无绝对相关性保证。只统计与查询有词面交集的向量命中，
        不混用向量距离、交叉编码器得分和 RRF 的不同量纲。
        无路由依据时沿用全部已归库资料的显式兜底。
        """
        from storage import kb_store

        bases = kb_store.list_bases()
        by_id = {str(b["id"]): {"kb_id": str(b["id"]), "kb_name": b["name"], "hits": 0}
                 for b in bases}
        scope = list(by_id)
        probes = list(dict.fromkeys(q.strip() for q in (queries or []) if q.strip()))[:5]
        for probe in probes if scope else []:
            result = self.query(probe, kb_ids=scope)
            if not result.ok:
                continue
            by_source = {(h.get("doc_id"), h.get("location")): h for h in getattr(result, "hits", [])}
            words = _routing_terms(probe)
            for ref in result.refs:
                owner = str(ref.get("kb_id") or (scope[0] if len(scope) == 1 else ""))
                if owner not in by_id:
                    continue
                source = by_source.get((ref.get("doc_id"), ref.get("location")), {})
                level = getattr(result, "level", "").split("+")[0]
                if (level in {"vector", "hybrid"} and ref.get("kind") != "graph"
                        and "bm25" not in source.get("paths", [])
                        and not words.intersection(_routing_terms(source.get("text", "")))):
                    continue
                by_id[owner]["hits"] += 1
        rows = list(by_id.values())
        ranked = sorted((r for r in rows if r["hits"]), key=lambda r: -r["hits"])
        chosen = {r["kb_id"] for r in ranked[:3]}
        for row in rows:
            row["selected"] = not chosen or row["kb_id"] in chosen
        return {"mode": "auto", "bases": rows, **({} if chosen else {"fallback_all": True})}

    # ------------------------------------------------------------------
    # 索引构建（T3.2 全管线接管前的手工入口）
    # ------------------------------------------------------------------
    def build_index(self, verbose: bool = True) -> dict:
        if self.sdk is None:
            return {"success": False, "message": "GraphRAG SDK 未初始化"}
        return self.sdk.build_index_sync(verbose=verbose, is_update=False)

    # ------------------------------------------------------------------
    # 知识沉淀去重（T2.3）：候选名与既有语料的归一化匹配
    # ------------------------------------------------------------------
    def find_name_matches(self, name: str, limit: int = 3) -> list[dict[str, str]]:
        """在 KB 语料中查找与候选名匹配的段落（去重的文本级依据）。

        返回 [{doc_id, location, excerpt}]；空列表表示知识库中无同名知识。
        """
        normalized = _normalize_name(name)
        if not normalized:
            return []
        hits: list[dict[str, str]] = []
        for doc_id, para_idx, para in self._paragraph_sources:
            if normalized in _normalize_name(para):
                hits.append({
                    "doc_id": doc_id,
                    "location": f"段落{para_idx + 1}",
                    "excerpt": para[:120],
                })
                if len(hits) >= limit:
                    break
        return hits

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _sdk_result(self, result: dict, level: str) -> RetrievalResult:
        # SDK 回答仅供展示。A1 取值只消费有逐字索引依据的 hits。
        hits = source_hits(self.kb_dir, result.get("context"))
        refs = [{"doc_id": h["doc_id"], "location": h["location"]} for h in hits]
        return RetrievalResult(result.get("response", ""), level,
                               ["local"] if level == "basic" else [], refs, hits)

    def _try_sdk(self, method: str, query: str) -> Optional[dict]:
        try:
            result = getattr(self.sdk, method)(query)
            if result.get("success"):
                return result
            logger.warning("%s 失败: %s", method, result.get("error", ""))
        except Exception as exc:
            logger.warning("%s 异常: %s", method, exc)
        return None

    def _search_text(self, query: str) -> tuple[str, list[dict[str, str]]]:
        """第三级：按段落关键词匹配（迁移自旧 service._search_text）。

        语料 = 静态 KB 段落 + KB 管线动态 chunks（T3.2）。
        返回 (内容, 来源引用 [{doc_id, location}])——静态源 location 为段落序号，
        动态源 location 为解析页码/章节（T3 分块管线上线后已升级）。
        """
        all_sources = self._all_text_sources()
        if not all_sources:
            return "知识库文本不可用", []

        # 中英文混合：按空格 + 简单 2-gram 提关键词
        keywords = [kw.lower() for kw in query.split() if len(kw) > 1]
        if any("\u4e00" <= ch <= "\u9fff" for ch in query):
            keywords += [query[i : i + 2] for i in range(len(query) - 1)]

        scored: list[tuple[int, int, str, int, str]] = []  # (score, seq, doc_id, para_idx, para)
        dynamic_locs = self._dynamic_locations()
        for seq, (doc_id, para_idx, para) in enumerate(all_sources):
            para_lower = para.lower()
            score = sum(1 for kw in keywords if kw in para_lower)
            if score > 0:
                scored.append((score, seq, doc_id, para_idx, para))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        if not scored:
            overview = self.kb_text or "\n\n".join(p for _, _, _, _, p in all_sources[:20])
            return f"未找到精确匹配。知识库概览：\n\n{overview[:1500]}...", []

        top = scored[:5]
        content = (
            "知识库搜索结果（文本降级模式）：\n\n"
            + "\n\n---\n\n".join(para for _, _, _, _, para in top)
        )
        refs = []
        for _, _, doc_id, idx, para in top:
            location = dynamic_locs.get(para, f"段落{idx + 1}")
            refs.append({"doc_id": doc_id, "location": location})
        return content, refs

    def _search_text_scoped(self, query: str, doc_ids: list[str]) -> tuple[str, list[dict[str, str]]]:
        """文本级库范围版（PHASE-006 D6-2）：语料限定 doc_ids，检索逻辑同 _search_text。

        动态语料即 KB 管线 chunks（doc_id 为键），静态 kb_text 段落无 doc 归属、不参与范围检索。
        """
        allowed = set(doc_ids)
        sources = [(doc_id, -1, text) for doc_id, _loc, text in self._dynamic_sources
                   if doc_id in allowed]
        if not sources:
            return "选定知识库范围内无可检索知识", []
        keywords = [kw.lower() for kw in query.split() if len(kw) > 1]
        if any("\u4e00" <= ch <= "\u9fff" for ch in query):
            keywords += [query[i : i + 2] for i in range(len(query) - 1)]

        scored: list[tuple[int, int, str, str]] = []  # (score, seq, doc_id, para)
        dynamic_locs = self._dynamic_locations()
        for seq, (doc_id, _para_idx, para) in enumerate(sources):
            para_lower = para.lower()
            score = sum(1 for kw in keywords if kw in para_lower)
            if score > 0:
                scored.append((score, seq, doc_id, para))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        if not scored:
            overview = "\n\n".join(p for _, _, p in sources[:20])
            return f"选定知识库内未找到精确匹配。范围内知识概览：\n\n{overview[:1500]}...", []
        top = scored[:5]
        content = (
            "知识库搜索结果（文本降级模式，限定选定知识库范围）：\n\n"
            + "\n\n---\n\n".join(para for _, _, _, para in top)
        )
        refs = [
            {"doc_id": doc_id, "location": dynamic_locs.get(para, "")}
            for _, _, doc_id, para in top
        ]
        return content, refs


_service: Optional[GraphRAGService] = None


def _routing_terms(text: str) -> set[str]:
    """Chinese bigrams and English terms only. Numbers alone are not routing evidence."""
    terms = re.findall(r"(?=([\u4e00-\u9fff]{2}))|([a-z]{3,})", (text or "").casefold())
    return {a or b for a, b in terms} - {"设计", "需要", "要求", "一个", "使用", "采用"}


def _normalize_name(s: Any) -> str:
    """去重用归一化：去空白 + 小写（中英文通用）。"""
    return "".join(str(s or "").split()).lower()


def get_knowledge_service() -> GraphRAGService:
    """进程内单例（索引数据加载昂贵）。KB 扩展级（graph/vector）经配置启用（T3.2）。"""
    global _service
    if _service is None:
        import app_config

        _service = GraphRAGService(
            enable_kb_levels=app_config.KB_RETRIEVAL_LEVELS.lower() in ("1", "true", "yes"),
        )
    return _service


RRF_K = 60  # ADR-016 §2：标准 RRF 常数


def _rrf_fuse(bm25_hits: list[dict[str, Any]], vector_hits: list[dict[str, Any]],
              graph_hits: Optional[list[dict[str, Any]]] = None,
              k: int = RRF_K) -> list[dict[str, Any]]:
    """三路 RRF 融合（T17.2 bm25/vector 双路；T17.3 图路实体项入融合，ADR-016 §2/§3）：
    score(d)=Σ 1/(k+rank)（rank 从 1）。

    identity=(doc_id, location)；RRF 分**仅用于排序**（A-16 不造绝对相关度语义）；
    每条携带 paths（命中路名，尝试序）与 ranks（各路原始名次）——诚实透传。
    graph_hits 项带 kind:"graph"（分区呈现用，原样透传）。
    同路重复 identity 取首个名次（chunk 在单路内应唯一，防御性）。"""
    fused: dict[tuple[str, str], dict[str, Any]] = {}
    for path, hits in (("bm25", bm25_hits), ("vector", vector_hits), ("graph", graph_hits or [])):
        for rank, h in enumerate(hits, start=1):
            key = (str(h.get("doc_id") or ""), str(h.get("location") or ""))
            entry = fused.get(key)
            if entry is None:
                entry = {
                    "doc_id": h.get("doc_id") or "?",
                    "location": h.get("location") or "?",
                    "text": h.get("text") or "",
                    "score": 0.0,
                    "paths": [],
                    "ranks": {},
                }
                if h.get("kind"):
                    entry["kind"] = h["kind"]
                fused[key] = entry
            if path in entry["ranks"]:
                continue
            entry["paths"].append(path)
            entry["ranks"][path] = rank
            entry["score"] += 1.0 / (k + rank)
    return sorted(fused.values(), key=lambda e: e["score"], reverse=True)


def _merge_refs(doc_refs: list[dict[str, str]], graph_refs: list[dict[str, str]]) -> list[dict[str, str]]:
    """文档引用在前、图谱实体引用补充在后（按 doc_id+location 去重）。"""
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for r in [*doc_refs, *graph_refs]:
        key = (str(r.get("doc_id", "")), str(r.get("location", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _refs_with_kb(refs: list[dict[str, str]]) -> list[dict[str, str]]:
    """PHASE-006 D6-7：refs 补 kb_id（doc 首个归属库；悬空/未归库留空串，前端容错）。

    打库失败不阻塞检索（refs 原样返回，kb_id 缺失 = 前端显示"—"）。
    """
    if not refs:
        return refs
    try:
        from storage import kb_store

        doc_ids = list({r["doc_id"] for r in refs if r.get("doc_id")})
        tags: dict[str, str] = {}
        for doc_id in doc_ids:
            bases = kb_store.doc_base_ids(doc_id)
            if bases:
                tags[doc_id] = str(bases[0])  # psycopg uuid 列返回 UUID 对象，契约要 str
        # 已有 kb_id（图谱实体自带）不覆盖；只补缺失的（按 doc 归属）
        return [dict(r, kb_id=r.get("kb_id") or tags.get(r.get("doc_id", ""), "")) for r in refs]
    except Exception as exc:
        logger.warning("refs 补 kb_id 失败（原样返回）: %s", exc)
        return refs
