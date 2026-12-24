"""在隔离的一次性容器验证 CAD 产物。宿主只传递字符串和接收测量值。

只允许已经检查的本地镜像。固定镜像原本的 /app、/contracts 及 /root 被空只读
tmpfs 覆盖。不挂宿主目录，不传递环境变量，不保留脚本、STEP 或模型输出。
"""

from __future__ import annotations

import inspect
import json
import math
import subprocess
import uuid

from cad_engine import quality, sandbox

# 本机 sonarcad-py:0.3.0 (Linux amd64，CadQuery 2.8.0，无 VOLUME)。
# 切换镜像前重新核对文件布局、环境、隐式挂载与隔离自检，不跟随可变标签。
IMAGE = "sha256:cf4702bc4d6657d6d3fcb08a91dc80560e51b52065bcd6ebc04f1bb1239a2533"
_HIDDEN = ("/app", "/contracts", "/root")

# 以下代码仅在容器内运行。固定的父进程测量文件，模型脚本只传给容器内的子进程。
_INSIDE = r'''
from __future__ import annotations
import json, math, os, stat, subprocess, sys
from pathlib import Path

def isolated():
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    mounts = {line.split()[1]: line.split()[2:4] for line in Path("/proc/mounts").read_text().splitlines()}
    hidden = ("/app", "/contracts", "/root")
    return (os.geteuid() == os.getegid() == 65534 and not int(status["CapEff"], 16)
            and int(status["NoNewPrivs"]) == 1 and int(status["Seccomp"]) == 2
            and os.listdir("/sys/class/net") == ["lo"] and not Path("/var/run/docker.sock").exists()
            and "ro" in mounts["/"][1].split(",") and mounts["/tmp"][0] == "tmpfs"
            and all(mounts[p][0] == "tmpfs" and "ro" in mounts[p][1].split(",")
                    and not os.access(p, os.R_OK) for p in hidden))

def measure():
    if not isolated():
        return {"error": "isolation"}
    payload = json.load(sys.stdin)
    script, out = Path("/tmp/generated.py"), Path("/tmp/output")
    script.write_text(payload["code"], encoding="utf-8")
    out.mkdir()
    with open("/tmp/child.log", "w+b") as log:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", payload["prelude"], str(script), str(out)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.DEVNULL,
        )
        log.seek(max(0, log.tell() - 16384))
        lines = log.read().decode("utf-8", errors="replace").splitlines()
    if proc.returncode:
        return {"error": "child"}
    marker = "__SANDBOX_RESULT__"
    line = next((s for s in reversed(lines) if s.startswith(marker)), None)
    if not line:
        return {"error": "child"}
    result = json.loads(line[len(marker):])
    if result.get("ok") is not True:
        return {"error": str(result.get("error", "")).partition(":")[0]}
    # 子进程返回的路径和成功标记都不能直接充当证据。只接受临时目录下的常规 STEP。
    path = Path(result["step_files"][0])
    if out.is_symlink() or path.parent != out or path.suffix != ".step":
        return {"error": "missing_step"}
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 64 * 1024 * 1024:
        return {"error": "missing_step"}
    import cadquery as cq
    shape = cq.importers.importStep(str(path)).val()
    if not shape.isValid() or not shape.Solids():
        return {"error": "invalid_geometry"}
    bb = shape.BoundingBox()
    bbox = [float(bb.xlen), float(bb.ylen), float(bb.zlen)]
    if not all(math.isfinite(v) and v > 0 for v in bbox):
        return {"error": "invalid_geometry"}
    connectivity = check_connectivity(path)
    return {"ok": True, "bbox": bbox, "solids": len(shape.Solids()),
            "connected": connectivity.get("connected"), "auto_exported": result.get("auto_exported") is True}

_MAX_PAIRWISE_SOLIDS = %d
%s
try:
    report = measure()
except Exception:
    report = {"error": "inspection"}
print(json.dumps(report, allow_nan=False), flush=True)
''' % (quality._MAX_PAIRWISE_SOLIDS, inspect.getsource(quality.check_connectivity))


def _command(name: str) -> list[str]:
    return [
        "docker", "run", "--pull=never", "--rm", "-i", "--name", name,
        "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--no-healthcheck", "--log-driver=none",
        "--pids-limit=64", "--cpus=1", "--memory=1g", "--memory-swap=1g",
        "--ulimit", "nofile=256:256", "--ulimit", "core=0:0", "--ulimit", "fsize=67108864:67108864",
        *(f"--tmpfs={p}:ro,noexec,nosuid,nodev,mode=000,size=4k" for p in _HIDDEN),
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,mode=1777,size=128m", "--workdir=/tmp",
        "--entrypoint=/usr/bin/env", IMAGE, "-i", "HOME=/tmp", "PATH=/usr/local/bin:/usr/bin:/bin",
        "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1", "/usr/local/bin/python", "-I", "-B", "-c", _INSIDE,
    ]


def _failure(reason: str) -> dict:
    return {"ok": False, "bbox": None, "within_tolerance": None, "error": reason[:300]}


def _result(raw: bytes, expected: list | None) -> dict:
    try:
        report = json.loads(raw.decode("utf-8").strip().splitlines()[-1])
        if report.get("ok") is not True:
            reason = report.get("error")
            # 不回显脚本、路径、异常原文、容器输出或其他不可信字符串。
            allowed = {
                "child", "isolation", "missing_step", "invalid_geometry", "inspection",
                "SyntaxError", "IndentationError", "NameError", "ValueError", "AttributeError",
                "TypeError", "RuntimeError", "ImportError", "ModuleNotFoundError", "KeyError",
                "IndexError", "Standard_Failure", "StdFail_NotDone",
            }
            return _failure(reason if reason in allowed else "step_failed")
        bbox = report["bbox"]
        if (not isinstance(bbox, list) or len(bbox) != 3
                or not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in bbox)
                or type(report["solids"]) is not int or report["solids"] < 1
                or type(report["connected"]) not in (bool, type(None))
                or type(report["auto_exported"]) is not bool):
            return _failure("invalid_measurement")
        within = None if expected is None else all(abs(x - y) <= 1 for x, y in zip(bbox, expected, strict=True))
        return {
            "ok": True, "bbox": [round(x, 4) for x in bbox], "within_tolerance": within,
            "solids": report["solids"], "connected": report["connected"], "auto_exported": report["auto_exported"],
        }
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError):
        return _failure("invalid_measurement")


def probe(code: str, expected_bbox_mm: list | None, *, timeout_s: float = 120) -> dict:
    """ok 仅表示可导出并重读有效非空实体。外包尺寸逐轴绝对误差 ≤1 mm，连通性另报。"""
    if not isinstance(code, str) or not code.strip() or len(code) > 200_000:
        return _failure("invalid_input")
    if expected_bbox_mm is not None and (
        not isinstance(expected_bbox_mm, list) or len(expected_bbox_mm) != 3
        or not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in expected_bbox_mm)
    ):
        return _failure("invalid_target")
    if not isinstance(timeout_s, (float, int)) or not math.isfinite(timeout_s) or timeout_s <= 0:
        return _failure("invalid_timeout")
    name = "sonarcad-eval-" + uuid.uuid4().hex
    data = json.dumps({"code": code, "prelude": sandbox._PRELUDE}).encode("ascii")
    try:
        proc = subprocess.run(_command(name), input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # Windows 杀掉 docker CLI 不保证容器停止。仅处理本次随机命名的临时容器。
        try:
            cleanup = subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=20)
            if cleanup.returncode:
                return _failure("timeout_cleanup_unconfirmed")
        except (OSError, subprocess.TimeoutExpired):
            return _failure("timeout_cleanup_unconfirmed")
        return _failure("timeout")
    except OSError:
        return _failure("docker_unavailable")
    if proc.returncode:
        return _failure(f"docker_exit_{proc.returncode}")
    return _result(proc.stdout, expected_bbox_mm)
