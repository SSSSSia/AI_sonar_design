"""py-engine 全局配置（T1.2）。

所有连接参数来自 .env（宪法 §10：密钥不入库不入码）。
"""

from __future__ import annotations

import os


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


# ---- 消息队列 / 结果后端（D-06）----
CELERY_BROKER_URL = _env("CELERY_BROKER_URL", "amqp://guest:guest@localhost:5672//")
SONAR_LITE = _env("SONAR_LITE") == "1"

# ---- 平台层回调（worker → workflow 状态推进）----
WORKFLOW_BASE_URL = _env("WORKFLOW_BASE_URL", "http://127.0.0.1:8080")
# ---- WS 推送（T4.1，worker → notify；失败仅记日志）----
NOTIFY_BASE_URL = _env("NOTIFY_BASE_URL", "http://127.0.0.1:8080")
# Only the unified Java backend can issue the worker identity after checking this credential.
SERVICE_AUTH_HEADERS = {"X-Internal-Token": _env("SONAR_INTERNAL_TOKEN")}

# ---- 业务库（LLM 供应商热切换配置，D-12）----
DATABASE_URL = _env(
    "DATABASE_URL",
    "postgresql+psycopg://"
    f"{_env('POSTGRES_USER', 'sonarcad')}:{_env('POSTGRES_PASSWORD', '')}"
    f"@{_env('POSTGRES_HOST', 'localhost')}:{_env('POSTGRES_PORT', '5432')}"
    f"/{_env('POSTGRES_DB', 'sonarcad')}",
)


def _postgres_result_backend(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if scheme not in {"postgresql", "postgresql+psycopg"} or not rest:
        raise ValueError("SONAR_LITE=1 要求使用 PostgreSQL DATABASE_URL")
    return "db+postgresql+psycopg://" + rest


CELERY_RESULT_BACKEND = (
    _postgres_result_backend(DATABASE_URL) if SONAR_LITE
    else _env("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")
)

# ---- LLM 环境兜底供应商（业务库无 enabled 行时使用；私有化 vLLM 时改指向内网）----
LLM_BASE_URL = _env("LLM_BASE_URL")
LLM_API_KEY = _env("LLM_API_KEY")
LLM_MODEL = _env("LLM_MODEL")

# 供应商配置热加载 TTL（秒）：DB 改动后最多该时长内生效
PROVIDER_CACHE_TTL_S = int(_env("PROVIDER_CACHE_TTL_S", "30"))
# LLM 单次调用超时（秒）：公网供应商排队/长生成可能远超 60s
LLM_TIMEOUT_S = int(_env("LLM_TIMEOUT_S", "300"))
# Celery 任务时限（秒）：A2 两次 LLM 调用、A3 最多 4 次（生成+3 轮修复），需覆盖最坏情况
TASK_SOFT_TIME_LIMIT_S = int(_env("TASK_SOFT_TIME_LIMIT_S", "1800"))
TASK_HARD_TIME_LIMIT_S = int(_env("TASK_HARD_TIME_LIMIT_S", "2400"))

# 重试上限（A-13 有界终止）：全栈共享，禁止死循环
TASK_MAX_RETRIES = int(_env("TASK_MAX_RETRIES", "3"))
LLM_MAX_RETRIES = int(_env("LLM_MAX_RETRIES", "2"))

# ---- 知识库（T1.6，A-14 三级降级检索）----
KNOWLEDGE_KB_DIR = _env("KNOWLEDGE_KB_DIR", os.path.join(os.path.dirname(__file__), "knowledge", "kb"))

# ---- MinIO 对象存储（T1.5，D-10：step-models / cad-scripts 分桶）----
MINIO_ENDPOINT = _env("MINIO_ENDPOINT", f"localhost:{_env('MINIO_API_PORT', '19000')}")
MINIO_ACCESS_KEY = _env("MINIO_ROOT_USER", "sonarcad")
MINIO_SECRET_KEY = _env("MINIO_ROOT_PASSWORD", "")
# presigned URL 对外端点（T10.5 容器化适配）：容器内签名 host=minio:9000 宿主/插件不可达，
# 配置后把签名 URL 里的内部 endpoint 文本替换为该公开地址（宿主映射端口）
MINIO_PRESIGN_PUBLIC_ENDPOINT = _env("MINIO_PRESIGN_PUBLIC_ENDPOINT")
BUCKET_STEP_MODELS = "step-models"
BUCKET_CAD_SCRIPTS = "cad-scripts"
BUCKET_REF_SCRIPTS = "ref-scripts"                        # 参考范例脚本实体桶（T16.1 B1，ADR-015）
BUCKET_SESSION_ATTACHMENTS = "session-attachments"        # 会话参考图片附件桶（T18.5，ADR-017）

# CAD 沙箱（A-13 有界）
CAD_EXECUTE_TIMEOUT_S = int(_env("CAD_EXECUTE_TIMEOUT_S", "300"))
CAD_FIX_MAX_ROUNDS = int(_env("CAD_FIX_MAX_ROUNDS", "3"))

# ---- 几何特征真实化（T7.2/T7.3，PHASE-007）----
# STEP 几何提取子进程超时；0 = 跳过提取（geometry_summary 如实标 disabled，管线继续）
CAD_INSPECT_TIMEOUT_S = int(_env("CAD_INSPECT_TIMEOUT_S", "60"))
# 长度类参数自动联动的粗匹配容差（参数值 vs 分段 bbox 维度相对偏差，百分比）
CAD_GEO_LINK_TOL_PCT = float(_env("CAD_GEO_LINK_TOL_PCT", "20"))
# A4 数值复核容差（linked 参数 vs 实测 bbox 维度相对偏差，百分比；对齐 mockup 06「2.1% 超容差」口径）
CAD_GEO_NUM_TOL_PCT = float(_env("CAD_GEO_NUM_TOL_PCT", "2"))
# A4 语义检查器默认容差（T15.3，按声明映射核对长度/孔径等尺寸语义；注册表可按 dim_type 覆盖）
SEMANTIC_TOL_PCT = float(_env("SEMANTIC_TOL_PCT", "2"))
# 无声明模型（旧 STEP/legacy）几何候选身份映射开关（T15.4，ADR-014 §6）：默认开启，
# 置 "0" 恢复 T15.2 口径（无声明→省略 param_mapping=legacy 位置身份）。进程级 env，切换需重启 worker
A3_LEGACY_MAPPING = _env("A3_LEGACY_MAPPING", "1").strip().lower() not in ("0", "false", "no")

# ---- 参考范例库（T16.0 A0-1/A0-2，PHASE-016）----
# 外置参考目录：空=受控包内 cad_engine/ref_code/ 回退。切换属配置变更需重启 worker
# （运行契约见 PHASE-016 §3 A0-1；容器模式用卷挂载+env，内容更新免重建镜像）
REF_CODE_DIR = _env("REF_CODE_DIR")
# 范例检索数据源（T16.1 B1，ADR-015）：file=catalog.yaml 文件源（默认，回退口径）| db=ref_scripts 表
# （经管理 API 启停/确认，检索只读 active 行）。切换属配置变更需重启 worker；DB 不可用诚实降级
# （reason=db_unavailable）不注入，绝不静默回退文件源（A-14/A-16）
REF_SOURCE = _env("REF_SOURCE", "file").strip().lower()
# 弱匹配（纯关键词达阈值、标题未命中）是否允许注入：默认关（止血保守防错域；B2 实验后再评估）
REF_MATCH_ALLOW_WEAK = _env("REF_MATCH_ALLOW_WEAK", "0").lower() in ("1", "true", "yes")
# 匹配入选阈值（标题信号与关键词各 0.5 加权；达阈值但标题未命中=weak_keyword）
REF_MATCH_MIN_SCORE = float(_env("REF_MATCH_MIN_SCORE", "0.05"))
# 范例库向量检索（T17.4，ADR-016 §4）：confirm 时 embed 入 pgvector ref_scripts_vec 集合，
# select_reference 词法分+向量分 RRF 合成排序（type_matched 权威优先不变，向量只扩召回不改判分）。
# **默认关**——参考域错域静默注入是历史原罪（A0-2 止血对象），生产启用留 T16.2 B2 选例实验
# 评审决定（与 REF_SOURCE=db 默认 file 同构）；关闭=检索行为与纯词法逐字节一致
REF_VECTOR_ENABLED = _env("REF_VECTOR_ENABLED", "0").lower() in ("1", "true", "yes")
KB_REF_VECTOR_COLLECTION = _env("KB_REF_VECTOR_COLLECTION", "ref_scripts_vec")
# 范例库视觉通道（T17.5，ADR-016 §5，caption-then-embed）：confirm 时沙箱重放出 STEP→三视图
# PNG→MinIO→VLM 中文 caption（人工可核对，存 vec_store.text 字段）→embedding 入 ref_visuals 集合；
# 图片查询 API（POST /kb/references/search-by-image）。**默认关**（同上参考域纪律）；
# caption 每范例一次+查询一次量级（成本可控）
REF_VISUAL_ENABLED = _env("REF_VISUAL_ENABLED", "0").lower() in ("1", "true", "yes")
KB_REF_VISUAL_COLLECTION = _env("KB_REF_VISUAL_COLLECTION", "ref_visuals")
# 视觉 LLM（T17.5 落地=T18.1 提前交付，ADR-016 §5/§6）：独立客户端照 kb/ocr.py 先例直调
# OpenAI 兼容 chat/completions（image_url base64）——不动 LlmAdapter 主链（缓存键/流式解析/
# 脱敏的纯文本假设）。SiliconFlow 可切 zai-org/GLM-4.5V / Qwen/Qwen2.5-VL-32B-Instruct
LLM_VISION_MODEL = _env("LLM_VISION_MODEL", "Qwen/Qwen3-VL-32B-Instruct")  # 2026-11-26 实测：
# 本账号 GLM-4.5V/Qwen2.5-VL/PaddleOCR-VL 全 403 Model disabled，Qwen3-VL-32B 唯一可用
LLM_VISION_TIMEOUT_S = int(_env("LLM_VISION_TIMEOUT_S", "120"))
# CAD 视觉校验旁路（T18.2，PHASE-018；ADR-017）：开启时 A3 Step4 落盘后渲染三视图→
# VLM 结构化判词→IR3 vision_check 字段。定位=gate2 人工裁决的**参考信号**：warning 级，
# 不进 A4/CSR 分母（A-07）、不进修复重试计数（A-13）。**默认关**——判词非确定性且检出
# 质量待 T18.3 盲测 gate 判据（三错例≥2 检出+正确例不误判）；关闭=A3 产物与旧形态
# 逐字节一致（IR3 不含 vision_check 字段，回滚保证）。进程级 env，切换需重启 worker
CAD_VISION_CHECK = _env("CAD_VISION_CHECK", "0").lower() in ("1", "true", "yes")

# ---- CAD 交互微调（T8.1，PHASE-008，ADR-004）----
BUCKET_CAD_TUNES = "cad-tunes"                            # 微调每轮产物（STEP/FCStd/脚本/截图）
# 工具调用等待插件回传的超时：超时标 timeout 并注入修复提示（主线程执行无法强制超时的服务端兜底）
CAD_TUNE_TOOL_TIMEOUT_S = int(_env("CAD_TUNE_TOOL_TIMEOUT_S", "180"))
# AgentLoop 后台线程池（D8-6：工具等待是 DB 轮询非 CPU 密集，不任务化；量大迁 celery）
CAD_TUNE_MAX_WORKERS = int(_env("CAD_TUNE_MAX_WORKERS", "2"))
# 单轮上下文 token 预算（迁移自 CadAgent token_budget 默认值）
CAD_TUNE_MAX_CONTEXT_TOKENS = int(_env("CAD_TUNE_MAX_CONTEXT_TOKENS", "24000"))
# 单轮 AgentLoop 最大工具调用次数（A-13 有界终止）
CAD_TUNE_MAX_ITERATIONS = int(_env("CAD_TUNE_MAX_ITERATIONS", "8"))

# ---- Neo4j 图谱（T2.3 A5 知识回写；compose 覆盖端口见 HANDOFF：BOLT 默认 7687，本机 17687）----
NEO4J_URI = _env("NEO4J_URI", f"bolt://localhost:{_env('NEO4J_BOLT_PORT', '7687')}")
_neo4j_auth = _env("NEO4J_AUTH")
NEO4J_USER = _env("NEO4J_USER") or (_neo4j_auth.split("/", 1)[0] if "/" in _neo4j_auth else "neo4j")
NEO4J_PASSWORD = _env("NEO4J_PASSWORD") or (_neo4j_auth.split("/", 1)[1] if "/" in _neo4j_auth else "")
# 连接/查询超时（秒）：不可达时快速失败、如实上报（A-16）
NEO4J_TIMEOUT_S = int(_env("NEO4J_TIMEOUT_S", "5"))

# ---- 知识文档管线（T3.1–T3.3，宪法 §6）----
BUCKET_KB_DOCS = "kb-docs"                                # 知识库原文件桶
BUCKET_KNOWLEDGE_DUMPS = "knowledge-dumps"                # 知识图谱 GraphML 快照等治理产物（T11.7，P2-3 承接）
KB_UPLOAD_MAX_BYTES = int(_env("KB_UPLOAD_MAX_BYTES", str(50 * 1024 * 1024)))  # 上传大小上限（§10.4）
KB_CHUNK_SIZE = int(_env("KB_CHUNK_SIZE", "800"))         # 分块目标字符数（章节优先）
KB_CHUNK_OVERLAP = int(_env("KB_CHUNK_OVERLAP", "150"))   # 分块重叠字符数（§6 ③ 可调）
KB_EMBED_MODEL = _env("KB_EMBED_MODEL", "BAAI/bge-m3")    # 向量模型（settings.yaml 同款）
KB_EMBED_DIM = int(_env("KB_EMBED_DIM", "1024"))          # bge-m3 维度
KB_MILVUS_COLLECTION = _env("KB_MILVUS_COLLECTION", "kb_chunks")  # 向量集合名（pgvector vec_store.collection 判别列，ADR-020）
# 检索 KB 扩展级开关（graph=自建 Neo4j 实体层 / vector=pgvector）：A-14 三级降级的完整形态
KB_RETRIEVAL_LEVELS = _env("KB_RETRIEVAL_LEVELS", "1")
# BM25 稀疏路开关（T17.2，ADR-016 §2）：bm25+vector 双路 RRF 融合（kb/bm25.py）；关闭=融合层
# 不尝试不降级不记，检索链行为与 T17.1 前逐字节一致（回滚保证）；缓存键随之切换（融合指纹）
KB_BM25_ENABLED = _env("KB_BM25_ENABLED", "1")
# LLM 抽取并行度（大文档异步抽取任务用；对供应商限流友好）
KB_EXTRACT_WORKERS = int(_env("KB_EXTRACT_WORKERS", "4"))

# ---- API 稳定性（T9.1，PHASE-009：2026-09-19 挂死实发的防御性配置）----
# 同步 def 路由跑 AnyIO 默认线程池（原 40 线程）：长轮询/慢端点并发下耗尽即「连接建立但无响应」
API_THREAD_POOL_SIZE = int(_env("API_THREAD_POOL_SIZE", "120"))
# 事件循环心跳：后台协程每 1s 打点，healthz 发现滞后超过该秒数判定 loop 被阻塞 → 503（容器探针联动重启）
API_HEARTBEAT_STALE_S = float(_env("API_HEARTBEAT_STALE_S", "5"))
# uvicorn keep-alive 超时（秒）：慢客户端空闲连接尽早回收，防单 worker 连接被占满
UVICORN_TIMEOUT_KEEP_ALIVE_S = int(_env("UVICORN_TIMEOUT_KEEP_ALIVE_S", "30"))

# ---- L1 多层缓存（T9.6，PHASE-009 §2.6）----
# Redis 连接串（复用 Celery result backend 同实例）；不可用时缓存静默旁路
REDIS_URL = "" if SONAR_LITE else _env("REDIS_URL", CELERY_RESULT_BACKEND)
# LLM 调用缓存开关（默认开；调试/对词时可关）
LLM_CACHE_ENABLED = _env("LLM_CACHE_ENABLED", "1").lower() in ("1", "true", "yes")

# ---- 可观测性（T10.1a，PHASE-010）----
# worker 进程独立 /metrics 端口（API 进程的 /metrics 挂在 8090 同端口；两进程各自暴露本进程计数）
METRICS_PORT = int(_env("METRICS_PORT", "9101"))

# ---- OCR 插件（D-14 落地）：扫描页 → PaddleOCR-VL-1.5（SiliconFlow）----
KB_OCR_ENABLED = _env("KB_OCR_ENABLED", "1").lower() in ("1", "true", "yes")
KB_OCR_MODEL = _env("KB_OCR_MODEL", "PaddlePaddle/PaddleOCR-VL-1.5")
KB_OCR_MAX_PAGES = int(_env("KB_OCR_MAX_PAGES", "20"))      # 单文档 OCR 页数上限（成本护栏，超出如实 pending）
KB_OCR_TIMEOUT_S = int(_env("KB_OCR_TIMEOUT_S", "60"))      # 单页识别超时
KB_OCR_RENDER_SCALE = float(_env("KB_OCR_RENDER_SCALE", "2.0"))  # pdfium 渲染倍率（清晰度/体积权衡）
