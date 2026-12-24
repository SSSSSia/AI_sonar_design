"""Read back the actual STEP before publishing. Import OCCT in a separate process only."""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys

_MARKER = "SONAR_STEP_CHECK="
_FAILURES = {
    "unreadable": "STEP 文件无法重新导入，请输出有效的 STEP 文件。",
    "empty": "STEP 中没有三维实体，请导出闭合实体，不能只导出曲面、线或草图。",
    "invalid": "STEP 含无效或未闭合的实体，请检查布尔运算、放样和截面。",
    "degenerate": "STEP 含零体积或退化实体，请检查单位、壁厚和挤出长度。",
}


def _measure(path: str) -> dict:
    import cadquery as cq

    try:
        solids = cq.importers.importStep(path).solids().vals()
    except Exception:
        return {"failure": "unreadable"}
    if not solids:
        return {"failure": "empty"}
    volume = 0.
    bounds = None
    for solid in solids:
        shells = solid.Shells()
        if not shells or not solid.isValid() or not all(shell.wrapped.Closed() for shell in shells):
            return {"failure": "invalid"}
        v = solid.Volume()
        if not math.isfinite(v) or v <= 0.:
            return {"failure": "degenerate"}
        volume += v
        box = solid.BoundingBox()
        bounds = box if bounds is None else bounds.add(box)
    spans = [bounds.xlen, bounds.ylen, bounds.zlen]
    if not all(math.isfinite(x) and x > 0 for x in spans + [volume]):
        return {"failure": "degenerate"}
    return {"solid_count": len(solids), "volume_mm3": volume, "bbox_mm": spans}


# Only these explicit assembly extents specify an axis. A local hull pressure section,
# cable path, diameter or operating depth cannot be identified from an overall box.
_AXES = {"X向总长": 0, "Y向总长": 1, "Z向总长": 2,
         "X轴总长": 0, "Y轴总长": 1, "Z轴总长": 2}


def _dimension_error(spans: list[float], parameters: list[dict], device_type: str) -> str:
    from app_config import CAD_GEO_NUM_TOL_PCT
    from solver import units

    for row in parameters:
        name = str(row.get("name") or "").strip().upper()
        axis = _AXES.get(name)
        # A straight towfish cannot be longer than the diagonal of its bounding box,
        # even if rotated or very wide. This necessary condition is not a length match.
        if axis is None and not ("拖鱼" in device_type and name in {"总长", "总长度", "拖鱼总长"}):
            continue
        try:
            q = units.parameter_quantity(row)
            if q.kind != "length":
                continue
            mm = units.convert(q.value, q.unit, "mm")
        except units.UnresolvableQuantity:
            continue
        if not math.isfinite(mm) or mm <= 0:
            continue
        tolerance = max(1e-5, mm * CAD_GEO_NUM_TOL_PCT / 100)
        if axis is None:
            diag = math.hypot(*spans)
            if diag < mm - tolerance:
                return (f"拖鱼总长要求 {mm:g} mm，STEP 实体包围盒对角线仅 {diag:g} mm，"
                        "无法容纳该直线长度，请检查长度单位与遗漏部件。")
        elif abs(spans[axis] - mm) > tolerance:
            return (f"{name}要求 {mm:g} mm，STEP 实测 {spans[axis]:g} mm，"
                    f"允许偏差 {tolerance:g} mm，请检查单位和轴向布局。")
    return ""


def inspect_step(path: str | Path, parameters: list[dict], device_type: str = "",
                 timeout_s: int = 60) -> dict:
    """Only a verified artifact can proceed. Operational faults must not spend LLM retries."""
    from cad_engine.sandbox import _execution_env

    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, env=_execution_env(),
                              timeout=timeout_s, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "retryable": False, "error": f"STEP 实体验收超时（{timeout_s}s），请检查文件与执行环境。"}
    except OSError:
        return {"ok": False, "retryable": False, "error": "STEP 实体验收进程启动失败。"}
    # OCCT diagnostics can precede the marker. Never send raw diagnostics, local
    # paths or STEP metadata to a model.
    if not proc.returncode:
        try:
            data = json.loads(proc.stdout.rsplit(_MARKER, 1)[1].splitlines()[0])
            if "failure" in data:
                return {"ok": False, "retryable": True, "error": _FAILURES[data["failure"]]}
            spans = data["bbox_mm"]
            if (len(spans) == 3 and isinstance(data["solid_count"], int) and data["solid_count"] > 0
                    and all(math.isfinite(x) and x > 0 for x in [*spans, data["volume_mm3"]])):
                error = _dimension_error(spans, parameters, device_type)
                return {"ok": not error, "retryable": bool(error), "error": error, **data}
        except (IndexError, KeyError, TypeError, ValueError):
            pass
    return {"ok": False, "retryable": False, "error": "STEP 实体验收未完成，请检查 CadQuery 环境和导出文件。"}


if __name__ == "__main__":
    print(_MARKER + json.dumps(_measure(sys.argv[1]), allow_nan=False))
