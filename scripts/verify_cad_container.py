"""Offline smoke test for a host worker using a local Docker Linux engine.

    python scripts/verify_cad_container.py --image sonarcad-py:0.3.0

No model, database, server, build or pull. Runs one disposable job at a time.
Uses the host worker's CadQuery installation to re-open a known test specimen.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py-engine"))
from cad_engine import execution, sandbox
from agents.a3_cad.step_feedback import inspect_step


PROBE = """
from pathlib import Path
import resource, socket
def field(name):
    return next(line.split(':', 1)[1].strip() for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith(name + ':'))
def limit(name):
    return Path('/sys/fs/cgroup', name).read_text().strip()
def ro(path):
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
checks = dict(
    uid=os.geteuid(), interfaces=sorted(name for _, name in socket.if_nameindex()),
    caps=int(field('CapEff'), 16), no_new_privs=int(field('NoNewPrivs')),
    image_readonly=ro('/'), script_readonly=ro('/input.py'), can_write_output=not ro('/out'),
    empty_app=not os.listdir('/app') and not os.listdir('/contracts'),
    no_socket=not Path('/var/run/docker.sock').exists(),
    no_inherited_env=not any(k in os.environ for k in ('SONAR_CANARY','DATABASE_URL','OPENAI_API_KEY')),
    pids=int(limit('pids.max')), memory=int(limit('memory.max')), cpu=limit('cpu.max'),
    fsize=resource.getrlimit(resource.RLIMIT_FSIZE)[0],
    cadquery=cq.__version__,
)
Path(OUTPUT_DIR, 'report.json').write_text(__import__('json').dumps(checks))
result=cq.Workplane('XY').box(2,3,4)
"""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise RuntimeError(reason)


def verify_limits(checks: dict) -> None:
    for key in ("image_readonly", "script_readonly", "can_write_output", "empty_app",
                "no_socket", "no_inherited_env"):
        require(checks[key], key)
    require(checks["uid"] != 0 and checks["caps"] == 0 and checks["no_new_privs"] == 1,
            "container privilege boundary")
    require(checks["interfaces"] == ["lo"], "container has a non-loopback interface")
    quota, period = map(int, checks["cpu"].split())
    require(0 < quota <= 2 * period, "CPU quota")
    require(0 < checks["pids"] <= 64 and 0 < checks["memory"] <= 2 * 1024**3,
            "PID or memory quota")
    require(checks["fsize"] == execution.MAX_RESULT, "file size limit")


def docker(*args: str) -> str:
    result = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=15, encoding="utf-8", errors="replace",
                            env=sandbox._execution_env())
    require(result.returncode == 0, "Docker check failed: " + result.stderr.strip()[-300:])
    return result.stdout.strip()


def verify(image: str) -> None:
    os.environ.update(SONAR_CAD_SANDBOX="container", SONAR_CANARY="should-not-cross")
    engine = docker("info", "--format", "{{.OSType}} {{.CgroupVersion}}")
    require(engine == "linux 2", "this verification requires a Linux engine and cgroup v2")
    image_id = docker("image", "inspect", "--format", "{{.Id}}", image)
    require(image_id.startswith("sha256:"), "no local image")
    print(json.dumps({"engine": engine, "image": image, "id": image_id}), flush=True)
    os.environ["SONAR_CAD_IMAGE"] = image_id
    started = time.monotonic()

    def run(label: str, code: str, *, error: str = "", timeout: int = 300):
        begin = time.monotonic()
        identifier = uuid4()
        name = "sonarcad-" + identifier.hex
        print(json.dumps({"starting": label, "container": name}), flush=True)
        # Use a known random name to check for orphan containers after *each*
        # run, including the case where the CLI was killed on timeout.
        with patch.object(execution, "uuid4", return_value=identifier):
            job = sandbox.run_in_subprocess(code, time_limit_s=timeout)
        elapsed = round(time.monotonic() - begin, 2)
        try:
            for _ in range(10):
                if not docker("ps", "-aq", "--filter", "name=" + name):
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError(f"container remained after {label}: {name}")
            if error:
                require(not job["ok"] and not job["step_files"] and error in job["error"],
                        f"{label}: unexpected result: {job['error']}")
            else:
                require(job["ok"] and len(job["step_files"]) == 1, job["error"])
                path = job["step_files"][0]
                checks = json.loads((path.parent / "report.json").read_text())
                verify_limits(checks)
                step = inspect_step(path, [])
                require(step["ok"] and step["solid_count"] == 1
                        and math.isclose(step["volume_mm3"], 24.0, abs_tol=1e-5)
                        and all(math.isclose(v, x, abs_tol=1e-5) for v, x in zip(step["bbox_mm"], (2, 3, 4))),
                        "STEP readback failed: " + step["error"])
                print(json.dumps(dict(checks, step=step, step_bytes=path.stat().st_size)), flush=True)
            print(json.dumps({"case": label, "result": "pass", "elapsed_s": elapsed}), flush=True)
        finally:
            workdir = job["workdir"].resolve(strict=True)
            require(workdir.parent == Path(tempfile.gettempdir()).resolve()
                    and workdir == job["workdir"] and workdir.name.startswith("sonarcad_sandbox_"),
                    "unexpected job directory, refusing cleanup")
            shutil.rmtree(workdir)

    run("isolated_step", PROBE)
    run("console_limit", "print('a'*600000,flush=True)", error="控制台输出")
    run("timeout", "import time;time.sleep(60)", error="执行超时", timeout=4)
    os.environ["SONAR_CAD_IMAGE"] = "sonarcad-absent:" + uuid4().hex
    run("missing_image", "result=cq.Workplane('XY').box(1,1,1)", error="未切换至宿主执行", timeout=15)
    print(json.dumps({"result": "pass", "elapsed_s": round(time.monotonic() - started, 2)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default=os.getenv("SONAR_CAD_IMAGE", "sonarcad-py:0.3.0"))
    args = parser.parse_args()
    try:
        verify(args.image)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"FAIL: {exc}")
