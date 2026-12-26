# -*- coding: utf-8 -*-
"""CadQuery 执行器。trusted-local 只适用于受信演示，拥有当前用户的文件和网络权限。

生产设置 SONAR_CAD_SANDBOX=container，SONAR_CAD_IMAGE 指向预装 python3 和
CadQuery 的本机 Linux 镜像。启动失败一律拒绝，不会切换至宿主解释器。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

from cad_engine.execution import ExecutionError, execute, validated_steps

logger = logging.getLogger("sonarcad.sandbox")

DEFAULT_TIME_LIMIT_S = 300  # 单次执行上限（A-13；可在 sandbox 运行配置调整）


_PRELUDE = r'''
import json, math, os, sys, time

def _child_main(script_path, output_dir):
    results = {"ok": False, "step_files": [], "error": ""}
    os.makedirs(output_dir, exist_ok=True)
    pre = {str(p): p.stat().st_mtime for p in Path(output_dir).glob("*.step")}

    import cadquery as cq
    namespace = {
        "cq": cq,
        "__builtins__": __builtins__,
        "math": math,
        "os": os,
        "cos": lambda d: math.cos(math.radians(d)),
        "sin": lambda d: math.sin(math.radians(d)),
        "pi": math.pi,
        "radians": math.radians,
        "sqrt": math.sqrt,
        "Color": cq.Color,
        "OUTPUT_DIR": output_dir,
    }
    try:
        code = Path(script_path).read_text(encoding="utf-8")
        exec(compile(code, script_path, "exec"), namespace)

        post = {str(p): p.stat().st_mtime for p in Path(output_dir).glob("*.step")}
        changed = [f for f, mt in post.items() if f not in pre or mt != pre[f]]
        changed.sort(key=lambda f: os.path.getmtime(f), reverse=True)
        if not changed and post:
            changed = sorted(post, key=lambda f: os.path.getmtime(f), reverse=True)[:1]

        if changed:
            results["ok"] = True
            results["step_files"] = changed
        else:
            # 后处理：脚本未导出 STEP 时尝试自动导出（迁移自旧 executor 的补救逻辑）
            export_obj = namespace.get("assy") if namespace.get("assy") is not None else namespace.get("result")
            if export_obj is not None:
                step_file = os.path.join(output_dir, "sonar_model.step")
                if isinstance(export_obj, cq.Assembly):
                    export_obj.save(step_file, "STEP")
                else:
                    assy = cq.Assembly()
                    assy.add(export_obj, name="sonar_model")
                    assy.save(step_file, "STEP")
                results["ok"] = True
                results["step_files"] = [step_file]
                results["auto_exported"] = True
            else:
                results["error"] = "执行完成但未生成 STEP（缺少 assy.save 导出或 assy/result 变量）"
    except Exception as e:
        results["error"] = f"{type(e).__name__}: {e}"
    print("\n__SANDBOX_RESULT__" + json.dumps(results, ensure_ascii=True))


if __name__ == "__main__":
    from pathlib import Path
    _child_main(sys.argv[1], sys.argv[2])
'''


def _execution_env() -> dict[str, str]:
    # Child code does not need cloud tokens, application credentials or DB URLs.
    keep = {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "PATH",
        "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TMP", "TEMP", "TMPDIR",
        "LANG", "LC_ALL", "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONUTF8", "PYTHONIOENCODING",
        "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def run_in_subprocess(code: str, time_limit_s: int = DEFAULT_TIME_LIMIT_S) -> dict:
    """运行受信本地示例或隔离容器。输出只接受本次目录内的普通 STEP 文件。

    返回 {"ok": bool, "step_files": [Path...], "error": str, "workdir": Path, "auto_exported": bool}。
    超时/崩溃如实返回 error（A-13/A-16），不抛出——由调用方决定修复或失败。
    """
    workdir = Path(tempfile.mkdtemp(prefix="sonarcad_sandbox_")).resolve()
    script_path = workdir / "generated_script.py"
    output_dir = workdir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        script_path.write_text(code, encoding="utf-8")
        mode = os.getenv("SONAR_CAD_SANDBOX", "trusted-local").strip().lower()
        console = execute(mode, script_path, output_dir, sys.executable, _PRELUDE, _execution_env(),
                          min(time_limit_s, DEFAULT_TIME_LIMIT_S))
        marker = "__SANDBOX_RESULT__"
        lines = [line[len(marker):] for line in console.splitlines() if line.startswith(marker)]
        if len(lines) != 1:
            raise ExecutionError("CAD 执行器返回的结果缺失或重复")
        result = json.loads(lines[0])
        if not isinstance(result, dict) or result.get("ok") is not True:
            msg = result.get("error") if isinstance(result, dict) else None
            raise ExecutionError(str(msg or "CAD 脚本未成功执行")[:500])
        files = validated_steps(mode, output_dir, result.get("step_files"))
        return {"ok": True, "step_files": files, "error": "", "workdir": workdir,
                "auto_exported": result.get("auto_exported") is True}
    except (ExecutionError, OSError, ValueError, RecursionError) as exc:
        error = str(exc) if isinstance(exc, ExecutionError) else "CAD 执行器启动失败或结果格式异常"
        return {"ok": False, "step_files": [], "error": error, "workdir": workdir,
                "auto_exported": False}
