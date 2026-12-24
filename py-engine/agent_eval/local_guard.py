"""Start a private Windows Ollama evaluator only with explicit consent and no Docker."""
from __future__ import annotations

import csv
import io
import os
import subprocess
from sys import platform


class LocalOllamaBlocked(RuntimeError):
    """Local inference was refused before touching the model service."""


def require_local_ollama():
    if os.environ.get("SONAR_EVAL_ALLOW_LOCAL_OLLAMA") != "1":
        raise LocalOllamaBlocked(
            "评测默认禁用本地 Ollama。优先使用云端评测。确需本机运行时，"
            "请先退出 Docker，再为本次进程设置 SONAR_EVAL_ALLOW_LOCAL_OLLAMA=1。"
        )
    if platform != "win32":
        raise LocalOllamaBlocked("此本地评测入口仅支持 Windows。")

    try:
        tasklist = os.path.join(os.environ["SystemRoot"], "System32", "tasklist.exe")
        result = subprocess.run(
            [tasklist, "/FO", "CSV", "/NH"], check=True, capture_output=True, text=True,
            timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        rows = list(csv.reader(io.StringIO(result.stdout), strict=True))
        if result.stderr or not rows or any(
            len(row) != 5 or not row[0].strip() or not row[1].isdigit() for row in rows
        ):
            raise ValueError("invalid tasklist response")
    except (KeyError, OSError, ValueError, csv.Error, subprocess.SubprocessError) as exc:
        raise LocalOllamaBlocked("无法确认 Windows 上的 Docker 运行状态，已阻止本地 Ollama 评测。") from exc

    for row in rows:
        name = row[0].strip().casefold()
        if name.startswith(("com.docker.", "docker desktop")) or name in {
            "docker.exe", "dockerd.exe", "docker-proxy.exe", "docker-compose.exe", "dockercli.exe",
        }:
            raise LocalOllamaBlocked("检测到 Docker 正在运行，已阻止本地 Ollama 评测。请使用云端评测。")
