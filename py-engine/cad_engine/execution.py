"""Per-run limits and host-side output validation for the CadQuery worker."""

import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
from uuid import uuid4


MAX_CONSOLE = 512 * 1024
MAX_RESULT = 128 * 1024 * 1024
MAX_FILES = 16


class ExecutionError(Exception):
    pass


def _container_command(script: Path, output: Path, prelude: str, name: str) -> list[str]:
    image = os.getenv("SONAR_CAD_IMAGE", "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,254}", image):
        raise ExecutionError("未配置有效的 SONAR_CAD_IMAGE，拒绝在宿主机执行")
    docker = shutil.which("docker")
    if not docker:
        raise ExecutionError("未安装 Docker CLI，隔离执行不可用")
    if any(ch in str(script.parent) for ch in (",", '"', "\n", "\r")):
        raise ExecutionError("临时目录不适合容器挂载")
    uid = getattr(os, "getuid", lambda: 65534)() or 65534
    gid = getattr(os, "getgid", lambda: 65534)() or 65534
    # Only mount a read-only script and an empty output directory, never the app,
    # the Docker socket, the user home or the parent of an execution directory.
    if os.name == "posix":
        script.chmod(0o444)
        if os.getuid() == 0:
            os.chown(output, uid, gid)
    return [
        docker, "run", "--rm", "--pull=never", "--no-healthcheck", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user", f"{uid}:{gid}", "--pids-limit=64", "--cpus=2", "--memory=2g",
        "--memory-swap=2g", "--ulimit", f"fsize={MAX_RESULT}:{MAX_RESULT}",
        "--ulimit", "nofile=256:256", "--ulimit", "core=0:0", "--log-driver=none",
        # The existing Python worker image includes application code. Hide both
        # trees from generated scripts when reusing its CadQuery installation.
        "--tmpfs", "/app:ro,nosuid,nodev,noexec,size=64k,mode=0555",
        "--tmpfs", "/contracts:ro,nosuid,nodev,noexec,size=64k,mode=0555",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777",
        "--env", "HOME=/tmp", "--env", "OMP_NUM_THREADS=2", "--env", "OPENBLAS_NUM_THREADS=2",
        "--mount", f"type=bind,source={script},target=/input.py,readonly",
        "--mount", f"type=bind,source={output},target=/out",
        "--workdir", "/tmp", "--entrypoint", "python3", image, "-I", "-B", "-c", prelude,
        "/input.py", "/out",
    ]


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _check_output(output: Path) -> None:
    if _is_link(output.lstat()) or output.resolve(strict=True) != output:
        raise ExecutionError("CAD 输出目录需要是原始目录")
    total = 0
    with os.scandir(output) as files:
        for i, f in enumerate(files):
            try:
                # DirEntry.stat() reports st_nlink=0 on Windows. Query the file itself.
                st = os.stat(f.path, follow_symlinks=False)
            except FileNotFoundError:
                continue  # A transient file is not accepted as a result.
            if _is_link(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ExecutionError("CAD 输出必须为独立普通文件")
            total += st.st_size
            if i >= MAX_FILES or total > MAX_RESULT:
                raise ExecutionError("CAD 文件数量或输出大小超过限制")


def validated_steps(mode: str, output: Path, reported: object) -> list[Path]:
    """Treat every path printed by the runner as untrusted, including absolute paths."""
    _check_output(output)
    if not isinstance(reported, list) or not 1 <= len(reported) <= MAX_FILES:
        raise ExecutionError("未返回有效的 STEP 文件清单")
    files = []
    for path in reported:
        if not isinstance(path, str) or not path or "\x00" in path:
            raise ExecutionError("无效的 STEP 路径")
        raw = PurePosixPath(path) if mode == "container" else Path(path)
        expected = PurePosixPath("/out") if mode == "container" else output
        if (raw.parent != expected or raw.suffix.lower() != ".step" or
                any(ch in raw.name for ch in ("/", "\\", ":"))):
            raise ExecutionError("STEP 路径不在本次输出目录下")
        local = output / raw.name
        st = local.lstat()
        if (local.resolve(strict=True) != local or _is_link(st) or not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1 or not 0 < st.st_size <= MAX_RESULT or local in files):
            raise ExecutionError("STEP 文件为空、重复或不是普通文件")
        files.append(local)
    return files


def _stop(proc: subprocess.Popen, container: str | None, argv: list[str], env: dict) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.poll() is None:
            taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
            subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"], timeout=3,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if proc.poll() is None:
            proc.kill()
        if container:
            # Killing the CLI does not guarantee that its container has stopped.
            try:
                subprocess.run([argv[0], "rm", "-f", container], timeout=5, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                pass


def execute(mode: str, script: Path, output: Path, python: str, prelude: str, env: dict,
            timeout: float) -> str:
    if not 0 < timeout <= 300:
        raise ExecutionError("CAD 执行时限无效")
    name = None
    if mode == "container":
        name = "sonarcad-" + uuid4().hex
        argv = _container_command(script, output, prelude, name)
    elif mode == "trusted-local":
        argv = [python, "-I", "-B", "-c", prelude, str(script), str(output)]
    else:
        raise ExecutionError("未识别的 SONAR_CAD_SANDBOX，拒绝执行")

    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(argv, cwd=script.parent, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=os.name == "posix",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    captured = bytearray()
    overflow = threading.Event()
    done = threading.Event()

    def read_console():
        try:
            with proc.stdout as stream:
                while data := stream.read1(8192):
                    if len(captured) + len(data) > MAX_CONSOLE:
                        overflow.set()
                        break
                    captured.extend(data)
        finally:
            done.set()

    # A pipe is portable to Windows. Never collect unbounded stdout/stderr via communicate().
    reader = threading.Thread(target=read_console, daemon=True)
    reader.start()
    try:
        while proc.poll() is None or not done.is_set():
            if overflow.is_set() or time.monotonic() >= deadline:
                break
            _check_output(output)
            time.sleep(0.05)
        if overflow.is_set():
            raise ExecutionError("CAD 脚本的控制台输出超过限制")
        if not done.is_set() or proc.poll() is None:
            raise ExecutionError(f"CAD 执行超时（>{timeout}s）")
    except BaseException:
        _stop(proc, name, argv, env)
        reader.join(timeout=1)
        raise
    if proc.returncode:
        if name:
            raise ExecutionError(f"CAD 容器执行失败（退出码 {proc.returncode}），未切换至宿主执行")
        tail = captured.decode("utf-8", errors="replace").strip().splitlines()
        raise ExecutionError(tail[-1][:500] if tail else f"CAD 子进程退出码 {proc.returncode}")
    return captured.decode("utf-8", errors="replace")
