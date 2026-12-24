# -*- coding: utf-8 -*-
"""参数化配方执行器（T19.1，PHASE-019，契约=ADR-019 决策 1）。

recipe = 带 PARAM_SCHEMA 的参数化构建模块（`build(params)`），领域约定固化在确定性代码里
而非 prompt 里——A3 命中 kind=recipe 条目时（T19.2 接线）走本模块执行：LLM 退场、几何
by construction、连通必检与沙箱/实测链路照跑（IR3 真实性契约不变）。

沙箱对齐：runner 尾段定义 `result` 变量即命中 cad_engine/sandbox.py 自动导出契约
（L63-77：非 Assembly 包成 Assembly save 为 sonar_model.step，auto_exported=True）；
拼接式单文件——沙箱单文件纪律不变（OCCT 镶嵌/构造不入本进程）。

缺参语义：check_coverage 返回人读缺失清单，绝不模糊匹配、绝不猜值（A-08/A-16）。
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

from cad_engine import quality, sandbox
from solver import units


def parse_recipe(source: str, origin: str = "<recipe>") -> tuple[dict[str, Any], list[dict]]:
    """解析配方源文本 →（PARAM_SCHEMA, SAMPLES）（T19.2：agent 拿到的是 db/file 双源
    同快照文本，需源级入口；load_recipe 复用本函数）。

    进程内 exec 仅取模块常量与函数定义（import 开销除外，无 OCCT 构造——构造只发生在
    沙箱子进程）；缺 PARAM_SCHEMA.required 或 build() 即 ValueError（A-16 不造空契约）。"""
    namespace: dict[str, Any] = {"__name__": "recipe_module"}
    exec(compile(source, origin, "exec"), namespace)  # noqa: S102 - 受信配方（入库须人工 confirm，A-11）
    schema = namespace.get("PARAM_SCHEMA")
    if not isinstance(schema, dict) or not schema.get("required"):
        raise ValueError("配方缺少 PARAM_SCHEMA.required 声明（A-16 不造空契约）")
    if not callable(namespace.get("build")):
        raise ValueError("配方缺少 build(params) 函数")
    samples = namespace.get("SAMPLES")
    if samples is not None and not isinstance(samples, list):
        raise ValueError("配方 SAMPLES 必须为 list[dict]")
    return schema, list(samples or [])


def load_recipe(path) -> tuple[str, dict[str, Any], list[dict]]:
    """读配方文件 →（源码, PARAM_SCHEMA, SAMPLES）。"""
    source = Path(path).read_text(encoding="utf-8")
    schema, samples = parse_recipe(source, origin=str(path))
    return source, schema, samples


def check_coverage(schema: dict[str, Any], ir2_params: list[dict] | None) -> tuple[dict[str, float], list[str]]:
    """IR2 参数 → 配方 schema 绑定（T19.2 A3 配方分支消费）；完整形态见 check_coverage_full。"""
    bound, missing, _id_map = check_coverage_full(schema, ir2_params)
    return bound, missing


def check_coverage_full(
    schema: dict[str, Any], ir2_params: list[dict] | None,
) -> tuple[dict[str, float], list[str], dict[str, str]]:
    """check_coverage 完整形态（T19.7b @obj 会话绑定）：额外返回 id_map
    {schema_id: ir2 参数 id}——声明制 @obj 行的会话参数 id 来源。"""
    # 对旧版含同名案例与显式需求的快照也采用需求优先。
    from solver.parameter_policy import execution_rows
    params = sorted(execution_rows(ir2_params or []), key=lambda p: p.get("source_ref") != "IR1.objectives")
    used: set[int] = set()
    bound: dict[str, float] = {}
    id_map: dict[str, str] = {}
    missing: list[str] = []
    required_ids = {str(e.get("id") or "").strip() for e in schema.get("required") or []}
    entries = list(schema.get("required") or []) + list(schema.get("optional") or [])
    for e in entries:
        eid = str(e.get("id") or "").strip()
        nm = str(e.get("name_match") or "").strip()
        label = nm or eid or "?"
        hit: int | None = None
        value = None
        hit_pid: str | None = None
        for i, p in enumerate(params):
            if i in used:
                continue
            if (nm and str(p.get("name") or "").strip() == nm) or (
                    eid and str(p.get("id") or "").strip() == eid):
                hit = i
                value = p.get("value")
                hit_pid = str(p.get("id") or "").strip()
                break
        if hit is None:
            if eid not in required_ids and e.get("default") is not None:
                bound[eid] = float(e["default"])  # optional 缺失取声明 default
                continue
            missing.append(f"{label}（{e.get('unit') or '?'}）")
            continue
        used.add(hit)
        try:
            converted = units.parameter_value(params[hit], str(e.get("unit") or ""))
            if ((e.get("min") is not None and converted < float(e["min"])) or
                    (e.get("max") is not None and converted > float(e["max"]))):
                missing.append(f"{label}（超出范围 {e.get('min', '−∞')} ~ {e.get('max', '+∞')} {e.get('unit', '')}）")
                continue
            bound[eid] = converted
            if hit_pid:
                id_map[eid] = hit_pid
        except units.UnresolvableQuantity as exc:
            missing.append(f"{label}（值不可数值化: {value}，{exc}）")
        except (TypeError, ValueError):
            missing.append(f"{label}（配方范围配置有误）")
    return bound, missing, id_map


def emit_object_declarations(schema: dict[str, Any], id_map: dict[str, str]) -> str | None:
    """按 schema.OBJECTS+会话参数 id 绑定生成 @obj 注释行（T19.7b，T15.2 声明制格式：
    ``# @obj <name> role=<role> params=<ir2id>:<dim>,...``）。

    对象的全部 params 均有会话 id 绑定才生成（部分绑定=不完整声明，整对象如实省略）；
    schema 无 OBJECTS → None（A-16 不造空声明）。dim 取各参数条目 dim 字段（缺省 other）。"""
    objs = schema.get("objects") or []
    if not objs:
        return None
    dim_by_id = {
        str(e.get("id") or "").strip(): str(e.get("dim") or "other")
        for e in list(schema.get("required") or []) + list(schema.get("optional") or [])
    }
    lines: list[str] = []
    for o in objs:
        pairs: list[str] = []
        complete = True
        for pid in o.get("params") or []:
            ir2_id = id_map.get(str(pid))
            if not ir2_id:
                complete = False
                break
            pairs.append(f"{ir2_id}:{dim_by_id.get(str(pid), 'other')}")
        if complete and pairs:
            lines.append(
                f"# @obj {o.get('name')} role={o.get('role')} params={','.join(pairs)}")
    return "\n".join(lines) if lines else None


def build_runner_source(recipe_source: str, params: dict, decls: str | None = None) -> str:
    """拼接式单文件：配方源码 +（可选）会话绑定 @obj 声明块 + base64 传参尾段。

    base64 规避引号/反斜杠转义面（json 文本不经任何字符串字面量嵌套）；尾段 `result`
    变量=沙箱自动导出契约（sandbox.py L63-77），零新机制。decls=T19.7b 声明制身份映射
    （parse_object_declarations 从注释行解析，参数 id 为会话实际 id）。"""
    payload = base64.b64encode(
        json.dumps(params, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).decode("ascii")
    body = recipe_source.rstrip() + "\n"
    if decls:
        body += (
            "\n# === object declarations（配方×会话参数绑定；T15.2 声明制，T19.7b）===\n"
            + decls + "\n"
        )
    runner = (
        "\n# === recipe runner（确定性执行；ADR-019 决策 1，T19.1）===\n"
        "import base64 as _base64\n"
        "import json as _json\n"
        f"_params = _json.loads(_base64.b64decode('{payload}').decode('utf-8'))\n"
        "result = build(_params)\n"
    )
    return body + runner


def _check_bbox(bbox_mm, expected: dict | None, tol: float) -> tuple[bool, str]:
    """实测 extents（geometry_inspect 契约 bbox_mm=[dx,dy,dz]）与配方声明比对（±容差）。
    未声明 expected_bbox_mm → 跳过比对（如实标注，不判通过也不判失败）。"""
    if not (isinstance(bbox_mm, (list, tuple)) and len(bbox_mm) == 3):
        return False, f"bbox 实测形态异常: {bbox_mm}"
    if not expected:
        return True, "未声明 expected_bbox_mm（跳过比对）"
    got = {"x": float(bbox_mm[0]), "y": float(bbox_mm[1]), "z": float(bbox_mm[2])}
    details: list[str] = []
    ok = True
    for axis in ("x", "y", "z"):
        exp = expected.get(axis)
        if exp is None:
            continue
        good = abs(got[axis] - float(exp)) <= abs(float(exp)) * tol
        details.append(f"{axis}: exp={exp} got={round(got[axis], 3)} {'OK' if good else 'MISMATCH'}")
        ok = ok and good
    return ok, "; ".join(details)


def sample_validate(recipe_path, time_limit_s: int = 180,
                    samples: list[dict] | None = None) -> dict[str, Any]:
    """按路径验证（本地 CLI 入口）；源级入口见 sample_validate_source（T19.5 上传工装复用）。"""
    source, _schema, module_samples = load_recipe(recipe_path)
    return sample_validate_source(source, origin=str(recipe_path), time_limit_s=time_limit_s,
                                  samples=samples if samples is not None else module_samples)


def sample_validate_source(source: str, origin: str = "<recipe>", time_limit_s: int = 180,
                           samples: list[dict] | None = None) -> dict[str, Any]:
    """ADR-019 §4 判据 1 执行体（源级）：逐采样组「沙箱执行+连通必检+几何实测+bbox 声明比对」。

    每组 pass = sandbox_ok ∧ connected=True ∧ valid ∧ solids=声明值 ∧ bbox ±容差；
    samples 缺省取配方内声明 SAMPLES（为空 → all_pass=False 如实，无可验证采样组不造通过）。"""
    schema, module_samples = parse_recipe(source, origin=origin)
    use_samples = samples if samples is not None else module_samples
    if not use_samples:
        return {"recipe": origin, "all_pass": False,
                "reason": "配方未声明 SAMPLES（无可验证采样组，不造通过）", "samples": []}
    out_samples: list[dict] = []
    for s in use_samples:
        name = str(s.get("name") or f"sample-{len(out_samples) + 1}")
        rec: dict[str, Any] = {"name": name}
        try:
            src = build_runner_source(source, dict(s.get("params") or {}))
        except Exception as exc:  # noqa: BLE001 - 采样组构造失败如实记录
            out_samples.append({**rec, "pass": False, "error": f"runner 构造失败: {exc}"})
            continue
        r = sandbox.run_in_subprocess(src, time_limit_s=time_limit_s)
        rec["sandbox_ok"] = bool(r.get("ok"))
        rec["auto_exported"] = bool(r.get("auto_exported"))
        if not r.get("ok") or not r.get("step_files"):
            rec["pass"] = False
            rec["error"] = str(r.get("error") or "未产出 STEP")[:200]
            out_samples.append(rec)
            continue
        rec["step_file"] = str(r["step_files"][0])
        conn = quality.check_connectivity(r["step_files"][0])
        rec["connectivity"] = {k: conn.get(k) for k in
                               ("solids", "valid", "components", "connected", "min_pair_overlap_ratio")}
        m = quality.measure_step(r["step_files"][0])
        rec["measure"] = {k: m.get(k) for k in ("overall_bbox_mm", "overall_volume_mm3", "part_count")}
        bbox_ok, bbox_detail = _check_bbox(
            m.get("overall_bbox_mm"), s.get("expected_bbox_mm"), float(s.get("tolerance", 0.01)))
        rec["bbox_check"] = {"pass": bbox_ok, "detail": bbox_detail}
        solids_ok = conn.get("solids") == int(s.get("expected_solids", 1))
        rec["pass"] = bool(conn.get("connected") is True and conn.get("valid")
                           and bbox_ok and solids_ok)
        if not solids_ok:
            rec["solids_check"] = {"pass": False,
                                   "expected": s.get("expected_solids", 1), "got": conn.get("solids")}
        out_samples.append(rec)
    return {
        "recipe": origin,
        "all_pass": all(bool(s.get("pass")) for s in out_samples),
        "validated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "samples": out_samples,
    }
