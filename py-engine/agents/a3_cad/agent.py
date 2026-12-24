"""A3 CAD 建模 Agent（T1.5，IR2 → IR3）。

模块边界（宪法 §3.1 / A-08）：范例匹配 → 生成 CadQuery 脚本 → 静态校验 → 沙箱执行出 STEP；
**严格继承 IR2 参数值，不擅自改数**——发现矛盾抛错（阶段 2 升级为回环 A2）。

内脏迁移（ADR-001）：
- 参考范例双信号匹配（code_search ★ + codegen_stage 评分逻辑）
- 多层校验链 + sin² 自动修复（codegen_stage ★★）
- 执行 + 修复循环（executor_stage ★★；执行方式改子进程沙箱，宪法 §10.3）
- 生成/修复提示词（prompts.py ★；T16.0 A0-5 起拆分通用/领域段，按匹配领域注入）

A-13：修复循环上限 CAD_FIX_MAX_ROUNDS（可配），超限如实失败，绝不出假产物。
T7.3（PHASE-007）：沙箱成功后以 subprocess 调 cad_engine/geometry_inspect.py 提取实测
几何（OCCT 镶嵌禁止进入本进程），features 由真实分段构造替代占位镜像；提取失败/禁用
降级为 features=[] + geometry_summary 如实标注，管线继续（A-14/A-16）。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agents.a3_cad.geometry_link import link_params
from observability import agent_trace
from agents.a3_cad.step_feedback import inspect_step
from agents.a3_cad.identity import (
    build_candidate_mapping,
    build_param_mapping,
    parse_display_transforms,
    parse_object_declarations,
)
from agents.a3_cad.prompt_context import (
    OUTPUT_TOKENS,
    GenerationPrompt,
    compact_prompt,
    generation_prompt,
    output_limit,
    params_block,
    task_block,
)
from agents.a3_cad.prompts import PROMPT_VERSION, build_fix_prompt, build_system_prompt
from llm.context_window import require_fit
import app_config as _cfg
from app_config import A3_LEGACY_MAPPING, CAD_GEO_LINK_TOL_PCT, CAD_INSPECT_TIMEOUT_S, REF_CODE_DIR
from cad_engine import recipe, sandbox, validators
from .towfish_dimensions import apply_dimensions, declared_dimensions, identify_faces
from cad_engine.reference import CodeSearchService, strip_markdown
from cad_engine.vision_check import run_vision_check
from ir_contract import validate_ir
from storage import object_store

logger = logging.getLogger("sonarcad.a3")

GEOMETRY_INSPECT_CLI = Path(__file__).resolve().parents[2] / "cad_engine" / "geometry_inspect.py"


@agent_trace.traced("cad.upload")
def _upload_artifacts(session_id: str, step_file: Path, script: str) -> tuple[dict[str, str], dict[str, str]]:
    """产物按次版本化落桶（T14.5，审查问题 4a）：{sid}/a3/{token}/ 前缀每次生成
    唯一——旧产物不被覆盖（A-12），引用附 sha256，历史 IR3 快照各自可复现。"""
    return object_store.upload_a3_pair(session_id, step_file, script)


def _metrics():
    """指标模块（缺失时返回 None，打点调用静默跳过——指标故障不阻断建模主链路）。"""
    try:
        from observability import metrics

        return metrics
    except Exception:  # noqa: BLE001
        return None


@agent_trace.traced("cad.inspect")
def _checked_step(*args, **kwargs):
    outcome = inspect_step(*args, **kwargs)
    agent_trace.counts(accepted=bool(outcome["ok"]), retryable=bool(outcome.get("retryable")))
    return outcome


class A3Agent:
    def __init__(self, llm: Any = None, fix_max_rounds: int = 3, execute_timeout_s: int = 300):
        self._llm = llm
        self._fix_max_rounds = fix_max_rounds
        self._timeout_s = execute_timeout_s
        self._ref_service = CodeSearchService(REF_CODE_DIR or None)

    # ------------------------------------------------------------------
    @agent_trace.traced("a3.model")
    def run(self, session_id: str, ir2: dict[str, Any], attempt: int = 0,
            revision: str | None = None) -> dict[str, Any]:
        """IR2 → IR3。产物落 MinIO（step-models / cad-scripts 分桶，object_key 按会话组织）。

        attempt 为逻辑采样序号。首派无意见时兼容旧键，同一次返工重放复用结果。
        revision 仅用于脚本生成和修复，不能修改已确认的 IR2 或覆盖确定性配方。"""
        from solver.parameter_policy import cad_input
        ir2 = cad_input(ir2)
        design_doc = ir2["design_document"]
        if design_doc.startswith("> ⚠ 降级模式："):
            # A2 降级时把原始检索包留给人工复核。不得据此匹配模板或作为建模说明回灌。
            design_doc = design_doc.partition("\n\n## 检索摘录\n\n")[0]
        revision = (revision or "").strip()

        # Step 1: 参考范例 + 代码生成（L1 codegen 缓存，T9.6 键=IR2 参数指纹；T16.0 A0-3 起
        # 键另含生成配置指纹（范例/提示词/领域规则版本），值=JSON envelope 可追溯旧生成配置；
        # 沙箱执行/几何实测链路照跑，IR3 真实性不受缓存影响；修复循环 _fix 不查缓存。
        # T16.4 deposit 教训：仅「首轮生成且沙箱一次通过」的脚本写缓存——失败/修复产物
        # 不缓存（旧语义非空即写，坏脚本进缓存致 gate 驳回 rework 同键命中无法换新采样）。
        # T19.4（ADR-019 决策 3）：IR2 权威 device_type → 元数据精确选例优先（未识别=None
        # →词法/融合路径逐字节回滚）；device_type 与 ref 检索的先后关系不变（键材料前置）
        dt = str(ir2.get("device_type") or "").strip() or None
        if ir2.get("cad_plan"):
            ref_code, match_info = self._ref_service.resolve_plan(ir2)
        else:
            ref_code, match_info = self._ref_service.select_reference(design_doc, device_type=dt)
        is_recipe = (match_info or {}).get("kind") == "recipe"
        if is_recipe and revision:
            raise RuntimeError(
                "参数化配方不能按文字意见修改。请返回方案审阅，先调整参数或更换建模策略，再重新生成。"
            )
        if not is_recipe and self._llm is None:
            raise RuntimeError("当前建模策略需要模型供应商，请先配置服务或选用匹配的参数化配方")
        if match_info:
            # score 缺省合法（exact_type 无相似度打分，A-16 不造值——T19.7 真链抓获）
            logger.info(
                "A3 参考范例: %s (grade=%s score=%s)",
                match_info["file"], match_info["grade"], match_info.get("score"),
            )
        else:
            logger.info("A3 未使用参考范例（reason=%s，无领域范例模式）", self._ref_service.last_reason)
        # A0-5 领域策略边界：领域随 catalog 条目声明（domain 字段），未匹配=无领域规则
        domain: str | None = (match_info or {}).get("domain") or None
        from storage import cache

        _m = _metrics()
        t_gen = time.perf_counter()
        try:
            from llm.adapter import active_provider

            p = active_provider()
            provider_tag = f"{p.base_url}|{p.model}"
        except Exception:  # noqa: BLE001 - 无供应商（单测/降级）时退化指纹
            provider_tag = ""
        ref_fingerprint = (
            ":".join(str(match_info.get(k, "")) for k in
                     ("catalog_version", "sha256", "kind", "ref_id", "grade", "domain"))
            if match_info else self._ref_service.last_reason
        )
        # 窗口大小和本地分词配置可改变实际注入的范例。缓存须区分整份、摘录、摘要和撤下。
        prepared = None
        if ref_code and not is_recipe:
            prepared = generation_prompt(design_doc, ir2.get("parameters", []), ref_code, domain, revision)
            ref_fingerprint = f"{ref_fingerprint or ''}:{prepared.reference_mode}"
            logger.info("A3 参考范例注入方式=%s，原文字符数=%d", prepared.reference_mode, len(ref_code))
        # 窗口变化时，受限输出生成的脚本不可挤占完整输出的缓存。
        if not is_recipe:
            cap = prepared.max_tokens if prepared else output_limit()
            if cap != OUTPUT_TOKENS:
                ref_fingerprint = f"{ref_fingerprint or ''}:max_tokens={cap}"
        # 首派保留原键。返工时隔离会话和批注，并将外层键（含 attempt）传给模型层。
        scope = cache.fingerprint("a3-rework-v1", session_id, revision) if attempt or revision else None
        cache_key = cache.codegen_cache_key(
            ir2, provider_tag, ref_fingerprint, PROMPT_VERSION, validators.DOMAIN_RULES_VERSION,
            attempt=attempt, scope=scope,
        )
        cached = cache.get_json("codegen", cache_key)
        _gen_fresh = False
        if isinstance(cached, dict) and cached.get("script"):
            # 缓存命中可追溯旧生成配置（A0-3 验收）：来源以 envelope 内 gen_meta 为准，
            # 不归因到当前刚检索的候选
            gen_meta: dict[str, Any] = cached.get("gen_meta") or {}
            logger.info(
                "A3 codegen 缓存命中（IR2+生成配置指纹一致），旧生成配置: ref=%s prompt=v%s rules=v%s source=%s",
                (gen_meta.get("ref") or {}).get("file"), gen_meta.get("prompt_version"),
                gen_meta.get("rules_version"), gen_meta.get("generation_source"),
            )
            script = cached["script"]
        else:
            _gen_fresh = True  # 未命中分支：本轮生成是新采样（沙箱一次通过后才写缓存，见 Step 3 后）
            if match_info and match_info.get("kind") == "recipe":
                # kind=recipe 命中（T19.2，ADR-019 决策 1）：参数覆盖校验→拼接式单文件
                # 确定性执行——零 LLM 生成，几何 by construction；validate/sandbox/fix/
                # 缓存语义照旧（Step 2/3 不区分来源）
                script, gen_meta = self._build_from_recipe(ref_code, match_info, ir2, domain)
            else:
                sampling = {"cache_scope": cache_key, "revision": revision} if scope else {}
                if prepared:
                    sampling["prepared"] = prepared
                script = self._generate(design_doc, ir2.get("parameters", []), ref_code, domain, **sampling)
                mode = prepared.reference_mode if prepared else "none"
                gen_meta = {
                    "ref": match_info if mode not in ("omitted", "none") else None,
                    "reference_mode": mode,
                    "ref_reason": self._ref_service.last_reason,
                    "generation_source": "fresh_llm",
                    "domain": domain,
                    "prompt_version": PROMPT_VERSION,
                    "rules_version": validators.DOMAIN_RULES_VERSION,
                    "provider_tag": provider_tag,
                    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
        if _m:
            _m.observe_a3_codegen(time.perf_counter() - t_gen)

        # Step 2: 静态校验链（★★迁移；未过但代码非空不丢弃，交执行修复循环；
        # A0-5：领域诊断/自动修复仅对声明领域执行，语法/完整性/配色修复恒执行）
        script, static_ok, errors, warnings = validators.validate_chain(script, domain=domain)
        for w in warnings:
            logger.warning("A3 模式诊断: %s", w)
        if not script.strip():
            raise RuntimeError(f"CadQuery 代码生成为空: {'; '.join(errors)}")

        # Step 3: script faults and measured geometry faults share a single repair budget.
        # Cached scripts are executed and measured again. Never edit a deterministic recipe.
        fix_round = 0
        while True:
            t_sbx = time.perf_counter()
            result = sandbox.run_in_subprocess(script, self._timeout_s)
            if _m:
                _m.observe_a3_sandbox(time.perf_counter() - t_sbx, result["ok"])
            stage = "沙箱错误"
            if result["ok"]:
                stage = "STEP 实测不符"
                result_files = result.get("step_files")
                if not result_files:
                    raise RuntimeError("沙箱缺少 STEP 产物，无法验收。")
                step_file = result_files[0]
                result = _checked_step(step_file, ir2.get("parameters", []), dt or "",
                                      timeout_s=max(1, min(self._timeout_s, 60)))
                if result["ok"]:
                    break
                if not result["retryable"]:
                    raise RuntimeError(result["error"])
            if is_recipe or fix_round >= self._fix_max_rounds:
                break
            fix_round += 1
            logger.warning("A3 %s（第 %s/%s 轮修复）: %s", stage, fix_round,
                           self._fix_max_rounds, result["error"])
            feedback = stage + "（JSON 字符串）\n" + json.dumps(result["error"], ensure_ascii=False)
            feedback += "\n\n" + task_block(design_doc, ir2.get("parameters", []), revision)
            script = self._fix(script, feedback, domain)
            script = validators.auto_fix_patterns(script, domain)
        if _m:
            _m.observe_fix_rounds(fix_round)
        if not result["ok"]:
            raise RuntimeError(
                f"CadQuery 执行在 {fix_round} 轮修复后仍失败: {result['error']}"
            )
        # 缓存写入（T16.4 deposit 实战教训）：仅「首轮生成且沙箱一次通过」的脚本进缓存——
        # 失败/修复产物不缓存（旧语义非空即写，导致 gate 驳回→rework 同 IR2 指纹同键命中
        # 同一坏脚本，循环无法换新采样）。命中端语义不变：命中后 validate/sandbox 照跑。
        if _gen_fresh and fix_round == 0 and script.strip():
            cache.set_json(cache_key, {"script": script, "gen_meta": gen_meta}, cache.TTL_CODEGEN_S)

        # Step 4: 产物落 MinIO（D-10；IR 只存引用）。T14.5（审查问题 4a）：路径按次
        # 版本化——历史产物不被后续生成覆盖（A-12），引用带 sha256 供独立下载核对；
        # 旧 IR3 快照引用各自的对象，任意历史版本可完整复现。
        step_ref, script_ref = _upload_artifacts(session_id, step_file, script)
        # T18.2（ADR-017）：视觉校验旁路（CAD_VISION_CHECK 默认关）——Step4 落盘后的
        # 可选步骤，best-effort 永不抛（判词是 gate2 参考信号，失败如实 skipped 不阻断）；
        # 关闭→None→IR3 不含 vision_check 字段（旧形态逐字节一致，回滚保证）。
        vision_check = None
        if _cfg.CAD_VISION_CHECK:
            vision_check = run_vision_check(session_id, str(step_file))
        return self._build_ir3(script, step_ref, script_ref, ir2, step_file, fix_round, gen_meta,
                               vision_check=vision_check, step_check=result)

    # ------------------------------------------------------------------
    def _build_from_recipe(self, recipe_source: str, match_info: dict[str, Any],
                           ir2: dict[str, Any],
                           domain: str | None) -> tuple[str, dict[str, Any]]:
        """kind=recipe 条目 → 确定性构建脚本（T19.2，ADR-019 决策 1）。

        select_reference 返回的 ref_code 即配方源文本（db/file 双源同快照，A0-1）；
        参数覆盖校验缺参即 raise（缺失清单全文，绝不猜值 A-08/A-16）——gate1 覆盖核对
        （T19.3）就位前此处是诚实兜底；gen_meta 省略 prompt/rules/provider 字段（无
        prompt/LLM 参与，A-16 不造值）。"""
        schema, _samples = recipe.parse_recipe(
            recipe_source, origin=str(match_info.get("ref_id") or "recipe"))
        bound, missing, id_map = recipe.check_coverage_full(schema, ir2.get("parameters") or [])
        if missing:
            raise RuntimeError(
                f"配方参数覆盖不足（缺参不猜值，A-08/A-16）——配方 {match_info.get('ref_id')} 缺失: "
                + "; ".join(missing)
            )
        # T19.7b：会话绑定 @obj 声明（声明制身份映射取代 legacy 近似——合并几何如实
        # unmatched→unverified，不造 legacy 伪差 error）
        decls = recipe.emit_object_declarations(schema, id_map)
        script = recipe.build_runner_source(recipe_source, bound, decls=decls)
        gen_meta = {
            "ref": match_info,
            "ref_reason": self._ref_service.last_reason,
            "generation_source": "deterministic_recipe",
            "domain": domain,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        return script, gen_meta

    # ------------------------------------------------------------------
    def _inspect_step(self, step_local_path: str) -> dict[str, Any] | None:
        """subprocess 调 geometry_inspect.py 提取实测几何（OCCT 镶嵌禁止进入 agent 进程）。

        返回 None = 提取被禁用（CAD_INSPECT_TIMEOUT_S=0）；失败/超时返回 {"ok": False,
        "error": ...}（A-16 如实），绝不抛异常、绝不阻断管线。
        """
        timeout = CAD_INSPECT_TIMEOUT_S
        if timeout <= 0 or not step_local_path:
            return None
        out_path = f"{step_local_path}.inspect.json"
        cmd = [sys.executable, str(GEOMETRY_INSPECT_CLI), str(step_local_path), out_path]
        _m = _metrics()
        t_ins = time.perf_counter()
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"geometry inspect timeout after {timeout}s"}
        except OSError as exc:
            return {"ok": False, "error": f"geometry inspect spawn failed: {exc}"}
        finally:
            if _m:
                _m.observe_geometry_inspect(time.perf_counter() - t_ins)
        try:
            result = json.loads(Path(out_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"geometry inspect output unreadable: {exc}"}
        finally:
            try:
                os.remove(out_path)
            except OSError:
                pass
        return result

    # ------------------------------------------------------------------
    def _build_ir3(
        self,
        script: str,
        step_ref: dict[str, str],
        script_ref: dict[str, str],
        ir2: dict[str, Any],
        step_local_path: str,
        fix_round: int,
        gen_meta: dict[str, Any] | None = None,
        vision_check: dict[str, Any] | None = None,
        step_check: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """IR3 组装（T7.3 重写）：features 由 STEP 实测分段构造，长度类参数自动联动
        （geometry_link.link_params），未联动如实 null——不再按参数 id 批量造占位镜像
        （A-16）。提取失败/禁用降级 features=[] + geometry_summary 如实标注，管线继续。
        T16.0 A0-4：gen_meta（生成配置，含参考来源/缓存命中）组装为 reference_used 契约字段。
        T15.1：脚本 @display 声明解析为 display_transforms（物理/显示分离，ADR-014 §3）。
        T18.2：vision_check 视觉校验旁路判词（ADR-017，加法演进）——None（flag 关）省略字段。
        """
        params: list[dict[str, Any]] = ir2.get("parameters", [])
        inspect = self._inspect_step(step_local_path)

        features: list[dict[str, Any]] = []
        summary: dict[str, Any]
        param_mapping: dict[str, Any] | None = None
        if inspect is None:
            summary = {
                "source": "extraction_failed",
                "detail": "跳过：几何提取已禁用（CAD_INSPECT_TIMEOUT_S=0）",
            }
        elif not inspect.get("ok"):
            detail = str(inspect.get("error") or "unknown error")[:500]
            logger.warning("A3 几何提取失败（降级继续）: %s", detail)
            summary = {"source": "extraction_failed", "detail": detail}
        else:
            parts: list[dict[str, Any]] = inspect.get("parts", [])
            links = link_params(params, parts, CAD_GEO_LINK_TOL_PCT)
            for part in parts:
                geometry: dict[str, Any] = {
                    "bbox_mm": part["bbox_mm"],
                    "volume_mm3": part["volume_mm3"],
                    "center_mm": part["center_mm"],
                }
                linked = links.get(part["index"])
                if linked:
                    geometry["linked_dim"] = linked["dim"]
                features.append({
                    "feature_id": f"F-{part['index']:03d}",
                    "segment": f"SEG-{part['index']:02d}",
                    "geometry": geometry,
                    "linked_param_id": linked["param_id"] if linked else None,
                })
            overall = inspect.get("overall", {})
            meta = inspect.get("meta", {})
            summary = {
                "source": "extracted",
                "bbox_mm": overall.get("bbox_mm"),
                "volume_mm3": overall.get("volume_mm3"),
                "part_count": overall.get("part_count"),
                "detail": f"{meta.get('segmentation', '?')} · {meta.get('extractor', '?')}",
            }
            # T15.2（B-2，ADR-014 §2）：脚本 @obj 声明 → 声明制身份映射（声明+几何互证）。
            # 仅实测成功时构建（无测量即无互证）。
            # T15.4（B-3，ADR-014 §6）：无声明（旧 STEP/legacy）→ 几何候选身份映射（开关
            # A3_LEGACY_MAPPING，默认开；置 0 恢复 T15.2 口径=省略字段）。无结构锚时 verified
            # 仅限唯一最优候选，并列/被占用如实 ambiguous/unmatched（歧义可见，A-16）。
            decls = parse_object_declarations(script)
            ref = (gen_meta or {}).get("ref") or {}
            # 管理页可自定义 ref_id，按导出器相同的来源与文件名识别历史配方。
            towfish = ((gen_meta or {}).get("generation_source") == "deterministic_recipe"
                       and ref.get("file") == "towfish_recipe.py")
            if towfish and (decls or A3_LEGACY_MAPPING):
                # 该配方熔合成一个实体。保留 @obj 身份，避免把网格片段误认成设计部件。
                cylinders = inspect.get("axial_cylinders", [])
                planes = inspect.get("plane_bounds", [])
                discs = inspect.get("axial_discs", [])
                if decls:
                    param_mapping = declared_dimensions(params, features, decls, cylinders, planes, discs)
                else:
                    param_mapping = apply_dimensions(
                        params, features, build_candidate_mapping(params, parts, CAD_GEO_LINK_TOL_PCT),
                        cylinders, planes, discs)
                summary["detail"] += (" · 按 STEP 圆柱面和端面复核，熔合后的拖曳环宽度与嵌入段长需人工确认"
                                      if identify_faces(cylinders) else " · 主体与拖曳环圆柱面无法唯一识别，请人工复核")
            elif decls:
                param_mapping = build_param_mapping(decls, parts, params, CAD_GEO_LINK_TOL_PCT)
                if param_mapping:
                    n_ok = sum(1 for o in param_mapping["objects"] if o["status"] == "verified")
                    logger.info(
                        "A3 对象映射: %d 声明 → verified=%d ambiguous=%d unmatched=%d",
                        len(param_mapping["objects"]), n_ok,
                        sum(1 for o in param_mapping["objects"] if o["status"] == "ambiguous"),
                        sum(1 for o in param_mapping["objects"] if o["status"] == "unmatched"),
                    )
            elif A3_LEGACY_MAPPING:
                param_mapping = build_candidate_mapping(params, parts, CAD_GEO_LINK_TOL_PCT)
                if param_mapping:
                    n_ok = sum(1 for o in param_mapping["objects"] if o["status"] == "verified")
                    logger.info(
                        "A3 legacy 候选映射（无声明）: %d 参数 → verified=%d ambiguous=%d unmatched=%d",
                        len(param_mapping["objects"]), n_ok,
                        sum(1 for o in param_mapping["objects"] if o["status"] == "ambiguous"),
                        sum(1 for o in param_mapping["objects"] if o["status"] == "unmatched"),
                    )

        if step_check and step_check.get("solid_count"):
            summary["detail"] += (f" · STEP 回读通过，{step_check['solid_count']} 个有效实体，"
                                  f"修复 {fix_round} 轮")
        ir3_payload: dict[str, Any] = {
            "cadquery_script": script,
            "step_file": step_ref,
            "features": features,
            "geometry_summary": summary,
            "reference_used": self._reference_used_payload(gen_meta or {}),
        }
        # T15.1（B-1，ADR-014 §3）：脚本 @display 声明 → display_transforms（物理/显示
        # 分离显性化，禁止静默缩小工程振幅）；在最终脚本上解析（修复循环可能改写），
        # 无声明→省略字段（旧形态，A-16 不造空契约）。
        transforms = parse_display_transforms(script)
        if transforms:
            ir3_payload["display_transforms"] = transforms
        # T15.2（B-2，ADR-014 §2）：声明制参数→对象映射（加法演进，旧快照可读）
        if param_mapping:
            ir3_payload["param_mapping"] = param_mapping
        # T18.2（ADR-017）：视觉校验旁路判词（加法演进，旧快照可读）——flag 关/None→
        # 省略字段（旧形态逐字节，A-16 不造空契约）；skipped 形态也如实落契约。
        if vision_check:
            ir3_payload["vision_check"] = vision_check
        ir3 = validate_ir("IR3", ir3_payload)
        # 来源信息 reference_used 自 T16.0 A0-4 起进 IR3 契约（溯源，加法演进旧快照可读）；
        # 其余执行元数据（修复轮数/脚本引用）仍只进日志，不进契约（A-04：快照与 schema 严格一致）
        logger.info(
            "A3 完成：fix_rounds=%s script_ref=%s features=%s geo=%s",
            fix_round, script_ref, len(features), summary.get("source"),
        )
        return ir3

    # ------------------------------------------------------------------
    @staticmethod
    def _reference_used_payload(gen_meta: dict[str, Any]) -> dict[str, Any]:
        """A0-4 来源契约（ir3.schema.json `reference_used`，加法演进旧快照可读）。

        字段对应脚本**实际生成所用**参考：缓存命中取 envelope 内旧生成配置
        （gen_meta.ref），不归因当前刚检索的候选（A0-3 验收）；未注入如实记录
        reason（A-14），无分数不造值（A-16）。
        """
        ref = gen_meta.get("ref") if isinstance(gen_meta, dict) else None
        if isinstance(ref, dict) and ref.get("file"):
            payload: dict[str, Any] = {
                "used": True,
                "ref_id": str(ref.get("ref_id", "")),
                "file": str(ref.get("file", "")),
                "sha256": str(ref.get("sha256", "")),
                "match_grade": str(ref.get("grade", "")),
                "generation_source": str(gen_meta.get("generation_source") or "fresh_llm"),
            }
            if ref.get("catalog_version"):
                payload["catalog_version"] = str(ref["catalog_version"])
            if ref.get("score") is not None:
                payload["score"] = float(ref["score"])
            if gen_meta.get("prompt_version"):
                payload["prompt_version"] = str(gen_meta["prompt_version"])
            if gen_meta.get("rules_version"):
                payload["rules_version"] = str(gen_meta["rules_version"])
            return payload
        payload = {"used": False}
        reason = gen_meta.get("ref_reason") if isinstance(gen_meta, dict) else None
        if reason:
            payload["reason"] = str(reason)
        return payload

    # ------------------------------------------------------------------
    _params_block = staticmethod(params_block)  # 兼容直接调用旧入口

    def _generate(self, design_doc: str, params: list[dict[str, Any]], ref_code: str,
                  domain: str | None = None, *, cache_scope: str | None = None,
                  revision: str = "", prepared: GenerationPrompt | None = None) -> str:
        request = prepared or generation_prompt(design_doc, params, ref_code, domain, revision)
        require_fit(request.messages, request.max_tokens)
        raw = self._llm.chat(
            request.messages,
            cache_scope=cache_scope,
            max_tokens=request.max_tokens,
            temperature=0.2,
            timeout_s=900,
        )
        return strip_markdown(raw)

    @agent_trace.traced("cad.repair")
    def _fix(self, code: str, error_message: str, domain: str | None = None) -> str:
        cap = output_limit()
        compact = compact_prompt(cap)
        messages = [
            {"role": "system", "content": build_system_prompt(domain, compact=compact)},
            {"role": "user", "content": build_fix_prompt(domain, compact=compact) % (error_message, code)},
        ]
        require_fit(messages, cap)
        raw = self._llm.chat(
            messages,
            use_cache=False,  # 同一脚本重复报错时，不能继续复用已验证失败的修复结果。
            max_tokens=cap,
            temperature=0.2,
            timeout_s=900,
        )
        return strip_markdown(raw)
