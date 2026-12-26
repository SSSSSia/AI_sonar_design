"""Windows host-mode launcher. Preserve existing containers and unowned processes."""
import argparse
import base64
import ctypes
from concurrent.futures import ThreadPoolExecutor
import json
import os
import msvcrt
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import zipfile
from urllib.parse import quote, unquote, urlsplit
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / 'py-engine'
sys.path.insert(0, str(PY))
from llm import route
JAVA = ROOT / 'java-platform'
SERVICES = ('app',)
LEGACY = ('gateway', 'auth', 'workflow', 'biz', 'notify')
APPS = (*SERVICES, 'api', 'worker', 'vite')
BASE = ('postgres', 'minio', 'rabbitmq', 'neo4j') + (() if os.getenv('SONAR_LITE') == '1' else ('redis',))
REGISTRY = ROOT / 'output/dev-stack.json'
PS = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command']
HTTP = build_opener(ProxyHandler({}))


def child_env(name=None):
    # Restrict this opt-in key to API/worker. No Docker, Vite or Java child needs it.
    env = dict(os.environ)
    if name not in ("app", "api", "worker"):
        env.pop("SONAR_INTERNAL_TOKEN", None)
    if name in ("app", "api", "worker"):
        env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', WORKFLOW_BASE_URL="http://127.0.0.1:8080", NOTIFY_BASE_URL="http://127.0.0.1:8080",
                   SONAR_APP_PORT="8080", PY_ENGINE_BASE_URL="http://127.0.0.1:8090")
    if name not in ("api", "worker") or not route.pinned():
        env.pop("SILICONFLOW_API_KEY", None)
    if name == "worker" and route.pinned():
        # The desktop worker runs solo. Leave the foreground API responsive.
        env.setdefault("SILICONFLOW_WORKER_INTERVAL_S", "75")
    return env


def run(args, timeout=15):
    return subprocess.run(args, cwd=ROOT, timeout=timeout, capture_output=True, env=child_env(),
                          text=True, encoding='utf-8', errors='replace')


def docker_up():
    try:
        return run(['docker', 'info', '--format', '{{.ServerVersion}}'], 8).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def guard_ollama():
    """Fail closed before attempting to bring up Docker on the demo host."""
    try:
        found = powershell("""
$running = @(Get-Process | Where-Object { $_.ProcessName -like 'ollama*' })
if ($running.Count) { 'busy' } else { 'clear' }
""")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("无法确认 Ollama 状态，已取消本次启动。请检查系统进程。") from exc
    if found not in {"busy", "clear"}:
        raise RuntimeError("无法确认 Ollama 状态，已取消本次启动。")
    if found == "busy" or listening(11434):
        raise RuntimeError("检测到本机 Ollama 或 11434 端口占用，未继续启动。请先确认本地推理已退出。")


def route_stamp():
    model = route.PINNED + ("+bge" if route.cloud_embeddings() else "") if route.pinned() else "default"
    return model + ('+pg' if os.getenv('SONAR_LITE') == '1' else '')


def preflight(*, check_only=False):
    guard_ollama()
    print("[通过] 当前未检测到本机 Ollama。运行期间请保持退出。")
    # MEMORYSTATUSEX is two DWORDs followed by seven DWORDLONGs.
    mem = (ctypes.c_uint64 * 8)()
    mem[0] = ctypes.sizeof(mem)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(mem):
        print(f"[资源] 可用内存 {mem[2]/2**30:.1f} / {mem[1]/2**30:.1f} GiB，设计任务单进程串行消费")
    if route.pinned():
        if not check_only:
            route.cloud_key()
        if route.cloud_embeddings() and (os.environ.get("KB_EMBED_MODEL", route.EMBED_MODEL) != route.EMBED_MODEL
                or os.environ.get("KB_EMBED_DIM", "1024") != "1024"):
            raise RuntimeError("云向量配置须为 BAAI/bge-m3、1024 维，请核对原知识库索引。")
        embed = route.EMBED_MODEL if route.cloud_embeddings() else "禁用，保留关键词检索"
        print(f"[配置] 新业务进程固定硅基流动 {route.CHAT_MODEL}，向量 {embed}。"
              "不切换供应商，禁用全局 SDK、视觉、OCR 和外部重排。")
    else:
        print("[配置] 使用原有业务库供应商优先级，空库时回退环境配置。")
    print("[说明] 尚未测试模型、余额和服务可用性。")


def model_label(value):
    value = str(value or "").strip()
    if (not re.fullmatch(r"[a-zA-Z0-9._:/+-]{1,90}", value)
            or re.search(r"(?i)(?:sk-|pk-|token|secret|password|key|[a-z0-9]{30})", value)):
        return "未设置或已隐藏"
    return value


def describe_default_provider():
    """Read only model metadata. Do not request keys, hosts or issue inference calls."""
    if route.pinned():
        return
    try:
        import app_config
        import psycopg
        with psycopg.connect(app_config.DATABASE_URL.replace("+psycopg", ""),
                             connect_timeout=3, options="-c statement_timeout=3000") as conn:
            conn.read_only = True
            row = conn.execute("SELECT model FROM llm_providers WHERE enabled ORDER BY priority DESC LIMIT 1").fetchone()
        source = "数据库首选" if row else "环境兜底"
        model = model_label(row[0] if row else app_config.LLM_MODEL)
        print(f"[路由] {source} {model}，向量 {model_label(app_config.KB_EMBED_MODEL)}。"
              "显示本次配置，不代表旧进程已热更新。")
    except Exception:
        print("[提示] 无法只读确认数据库首选模型，未发起模型请求。")


def ensure_engine():
    if docker_up():
        return
    print('[启动] 等待 Docker Desktop Linux 引擎就绪，最多 180 秒')
    start = run(PS + [r"""
$ErrorActionPreference='Stop'
if (!(Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
  $exe = @($env:DOCKER_DESKTOP_EXE, 'D:\Download\Docker Desktop\Docker Desktop.exe',
           "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe") |
    Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
  if (!$exe) {exit 1}
  Start-Process -FilePath $exe -WindowStyle Hidden
}
"""])
    if start.returncode:
        raise RuntimeError('无法启动 Docker Desktop，请检查 DOCKER_DESKTOP_EXE 路径')
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        time.sleep(3)
        if docker_up():
            return
    raise RuntimeError('Docker 引擎超时，请检查 Docker Desktop 和 docker info')


def base_status():
    result = run(['docker', 'ps', '-a', '--filter', 'label=com.docker.compose.project=sonarcad',
                  '--format', '{{.Names}} {{.State}} {{.HealthStatus}}'])
    if result.returncode:
        raise RuntimeError('读取 sonarcad 容器状态失败')
    return {s[0].removeprefix('sonar-'): s[1:] for s in map(str.split, result.stdout.splitlines()) if s}


def ensure_base():
    state = base_status()
    missing = [name for name in BASE if name not in state]
    if missing:
        print('[启动] 补齐 Compose 依赖，保留已有容器')
        profile = ['--profile', 'cache'] if 'redis' in BASE else []
        result = run(['docker', 'compose', '-f', 'deploy/docker-compose.yml', *profile,
                      'up', '-d', '--no-recreate', *BASE], 360)
        if result.returncode:
            raise RuntimeError('底座拉起失败，请检查 deploy/docker-compose.yml、.env 和 Docker 镜像')
    else:
        stopped = ['sonar-' + s for s in BASE if state[s][0] in {'exited', 'created'}]
        if stopped:
            print('[启动]', ', '.join(stopped))
            if run(['docker', 'start', *stopped], 180).returncode:
                raise RuntimeError('启动容器失败，请检查 docker ps -a')
    previous = None
    deadline = time.monotonic() + 240
    while True:
        state = base_status()
        pending = {s: ' '.join(state.get(s, ['missing'])) for s in BASE if state.get(s) != ['running', 'healthy']}
        if not pending:
            print(f'[通过] 底座 {len(BASE)}/{len(BASE)} healthy')
            return
        if previous != pending:
            print('[等待]', pending)
            previous = pending
        if time.monotonic() > deadline:
            raise RuntimeError('底座未就绪，请查看以上服务 docker logs sonar-<服务名>')
        time.sleep(4)


def listening(port):
    for host in ('127.0.0.1', '::1'):
        try:
            with socket.create_connection((host, port), timeout=0.35):
                return True
        except OSError:
            pass
    return False


def pdf_container(port):
    # Never attach to another project's converter or a wildcard host port.
    result = run(['docker', 'container', 'inspect', 'sonarcad-gotenberg',
                  '--format', '{{index .Config.Labels "com.docker.compose.project"}} '
                  '{{index .Config.Labels "com.docker.compose.service"}} '
                  '{{.State.Status}} {{json .HostConfig.PortBindings}}'], 5)
    if result.returncode:
        return 'missing'
    project, service, state, ports = result.stdout.strip().split(maxsplit=3)
    local = {'3000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]}
    if (project, service) != ('sonarcad', 'gotenberg') or json.loads(ports) != local:
        raise ValueError('not an owned loopback converter')
    return state


def configure_pdf(start=True):
    """Optional local Word → PDF, never pull an image or override a configured endpoint."""
    if os.getenv('SONAR_DISABLE_PDF') == '1':
        os.environ['DOCGEN_PDF_ENDPOINT'] = ''
        print('[PDF] 按配置仅启用 Word 导出')
        return
    if os.environ.get('DOCGEN_PDF_ENDPOINT', '').strip():
        print('[PDF] 使用已配置的转换服务')
        return
    try:
        port = int(os.environ.get('GOTENBERG_PORT') or 3010)
        if not 0 < port < 65536:
            raise ValueError('invalid port')
        endpoint = f'http://127.0.0.1:{port}'
        state = pdf_container(port)
        if state != 'running':
            if not start or state not in ('missing', 'exited', 'created') or listening(port):
                raise RuntimeError('converter unavailable')
            result = run(['docker', 'compose', '-f', 'deploy/docker-compose.yml', '--profile', 'pdf',
                          'up', '-d', '--no-deps', '--no-recreate', '--pull', 'never', '--no-build',
                          'gotenberg'], 15)
            if result.returncode or pdf_container(port) != 'running':
                raise RuntimeError('converter could not start')
        # The container can be running before its HTTP server is ready.
        for attempt in range(8 if start else 1):
            try:
                with HTTP.open(endpoint + '/health', timeout=1) as response:
                    if json.load(response).get('status') == 'up':
                        os.environ['DOCGEN_PDF_ENDPOINT'] = endpoint
                        print(f'[PDF] 本机转换器就绪 {endpoint}')
                        return
            except OSError:
                pass
            if start:
                time.sleep(0.5)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        pass
    print('[可选] PDF 转换器不可用，请检查本地 Gotenberg 镜像与回环端口。可继续导出 Word。')


def read_registry():
    return json.loads(REGISTRY.read_text(encoding='utf-8')) if REGISTRY.exists() else {}


def write_registry(data):
    REGISTRY.parent.mkdir(exist_ok=True)
    if REGISTRY.resolve().parent != ROOT / 'output':
        raise RuntimeError('进程登记路径异常')
    tmp = REGISTRY.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(REGISTRY)


def powershell(code):
    result = run(PS + ["[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                       "$ErrorActionPreference='Stop'; " + code])
    if result.returncode:
        raise RuntimeError('进程信息检查失败，未接管其他服务')
    return result.stdout.strip()


def process_records():
    rows = powershell("""$procs = @(Get-CimInstance Win32_Process -Filter "Name='java.exe' OR Name='python.exe' OR Name='node.exe'" |
      Where-Object { $_.CommandLine -match 'SNAPSHOT\\.jar|app-runtime\\.jar|worker\\.celery_app|uvicorn api\\.main:app|[\\\\/]vite[\\\\/]bin[\\\\/]vite' } |
      ForEach-Object { @{pid=$_.ProcessId; created=$_.CreationDate.ToUniversalTime().Ticks.ToString(); cmd=$_.CommandLine} })
      ConvertTo-Json -InputObject $procs -Compress""")
    return {r['pid']: r for r in json.loads(rows)}


def matches(name, cmd):
    if name in SERVICES + LEGACY:
        return str(runtime_jar() if name=='app' else jar_path(name)) in cmd and ' -jar ' in cmd
    return {'api': '-m uvicorn api.main:app --host 127.0.0.1 --port 8090',
            'vite': 'node_modules/vite/bin/vite.js --strictPort',
            'worker': '-m celery -A worker.celery_app worker --pool=solo'}[name] in cmd


def stop_apps(names, dry_run=False):
    owned = read_registry()
    live = process_records()
    for name in names:
        saved = owned.get(name)
        if not saved:
            print('[跳过] 未由脚本启动', name)
            continue
        proc = live.get(saved['pid'])
        if not proc or proc != saved or not matches(name, proc['cmd']):
            print('[跳过] 原进程已退出或标识已变', name)
            owned.pop(name)
            continue
        pid = int(proc['pid'])
        if dry_run:
            print('[预览] 可停止', name, pid)
            continue
        # Recheck creation time on the live process handle (CIM truncates 100ns ticks).
        powershell(f"""$p=Get-Process -Id {pid}; $null=$p.Handle
          if ([math]::Abs($p.StartTime.ToUniversalTime().Ticks - [long]{int(proc['created'])}) -gt 9) {{exit 2}}
          Stop-Process -InputObject $p -ErrorAction Stop
          if (!$p.WaitForExit(10000)) {{exit 3}}""")
        print('[停止]', name, pid)
        owned.pop(name)
    if not dry_run:
        write_registry(owned)


def jar_path(name):
    return JAVA / name / 'target' / f'{name}-0.1.0-SNAPSHOT.jar'


def runtime_jar():
    # Windows keeps a live JAR locked. Keep the build target free for the next release.
    return REGISTRY.parent / "app-runtime.jar"


def java_exe():
    # Oracle javapath is a launcher shim that opens another console and PID.
    cmd = run(['java', '-XshowSettings:properties', '-version'])
    match = re.search(r'^\s*java.home\s*=\s*(.+)$', cmd.stderr, re.MULTILINE)
    if not match:
        raise RuntimeError('无法确定 JDK 路径，请检查 java -version')
    return str(Path(match.group(1).strip()) / 'bin/java.exe')


def spawn(name, log, wd, args):
    logs = ROOT / "output" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / log
    with path.open('ab') as out:
        proc = subprocess.Popen(args, cwd=wd, env=child_env(name), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    print(f'[启动] {name} PID={proc.pid}，日志 {path.relative_to(ROOT)}')
    return proc


def worker_status():
    # Queue consumers count even while a solo worker is busy. No task is dispatched.
    broker = urlsplit(os.environ['CELERY_BROKER_URL'])
    vhost = quote(unquote(broker.path[1:]) or '/', safe='')
    port = int(os.environ.get('RABBITMQ_MGMT_PORT', '15672'))
    auth = unquote(broker.username or '') + ':' + unquote(broker.password or '')
    # The queues endpoint caches counts after worker exit. Read live consumers instead.
    url = f'http://127.0.0.1:{port}/api/consumers/{vhost}'
    req = Request(url, headers={'Authorization': 'Basic ' + base64.b64encode(auth.encode()).decode()})
    with HTTP.open(req, timeout=5) as data:
        queues = {c['queue']['name'] for c in json.load(data) if c.get('active', True)}
    active = ['sonarcad.' + name in queues for name in ('a1', 'a2', 'a3', 'a4', 'a5', 'echo', 'kb')]
    return 'ok' if all(active) else ('partial' if any(active) else 'absent')


def check_existing_route(owned, live, worker):
    """A running worker may still be using the prior provider after a mode change."""
    for name, running in (("api", listening(8090)), ("worker", worker != "absent")):
        registered = owned.get(name, {})
        valid = live.get(registered.get("pid")) == registered and bool(registered)
        if not running and not any(matches(name, p["cmd"]) for p in live.values()):
            continue
        previous = owned.get("_routes", {}).get(name) if valid else None
        if (previous or "default") != route_stamp():
            raise RuntimeError(f"无法复用 {name} 的旧模型路由。请确认无任务后执行 "
                               "scripts\\stop-all.cmd api worker，再按当前终端配置启动。")


def check_release_jars():
    # Host mode starts prebuilt JARs. Refuse a partial upgrade before starting services.
    required = (
        'db/migration/V26__workflow_outbox.sql', 'db/migration/V27__project_visibility_and_cleanup.sql',
        'com/sonarcad/app/SonarApplication.class', 'com/sonarcad/app/edge/EdgeAccessFilter.class',
        'com/sonarcad/workflow/mq/OutboxDispatcher.class',
        'com/sonarcad/notify/ws/SessionWebSocketHandler.class',
    )
    try:
        with zipfile.ZipFile(jar_path("app")) as jar:
            for entry in required:
                jar.getinfo('BOOT-INF/classes/' + entry)
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as exc:
        raise RuntimeError('app 包缺失或版本过旧，请在根目录执行 mvn -f java-platform/app/pom.xml package -DskipTests') from exc


def wait_for_app(proc=None, timeout=120):
    deadline = time.monotonic() + timeout
    while True:
        if proc is not None and proc.poll() is not None:
            break
        if probe('app') == 'ok':
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(2)
    raise RuntimeError('app 启动或数据库迁移未就绪，未启动其余服务，请检查 output/logs/logs-java-app.log')


def ensure_apps():
    check_release_jars()
    owned = read_registry()
    live = process_records()
    try:
        worker = worker_status()
    except Exception as exc:
        raise RuntimeError("无法读取 RabbitMQ 管理接口，请检查 .env 对应的用户与端口") from exc
    check_existing_route(owned, live, worker)
    started = {}
    try:
        import shutil
        if len(os.getenv("SONAR_INTERNAL_TOKEN", "").strip()) < 32:
            raise RuntimeError("请在本机 .env 配置至少 32 位的随机 SONAR_INTERNAL_TOKEN 供内部回调")
        if any(matches(name, p["cmd"]) for name in LEGACY for p in live.values()):
            raise RuntimeError("发现旧版 Java 服务，请确认无任务后通过 stop-all.cmd 停止本项目旧版")
        if listening(8080):
            if not any(matches("app", p["cmd"]) for p in live.values()):
                raise RuntimeError("8080 已被其他服务占用，不复用未知服务")
        else:
            runtime = runtime_jar()
            if runtime.resolve().parent != ROOT / "output" or runtime.is_symlink():
                raise RuntimeError("运行目录异常")
            shutil.copyfile(jar_path('app'), runtime)
            started['app'] = spawn('app', 'logs-java-app.log', JAVA,
                                    [java_exe(), '-Dserver.address=127.0.0.1', '-jar', str(runtime)])
        wait_for_app(started.get('app'))
        if not listening(8090):
            started['api'] = spawn('api', 'logs-py-api.log', PY, [sys.executable, '-m', 'uvicorn', 'api.main:app',
                   '--host', '127.0.0.1', '--port', '8090', '--timeout-keep-alive',
                   os.environ.get('UVICORN_TIMEOUT_KEEP_ALIVE_S', '30')])
        if not listening(5173):
            vite = ROOT / 'frontend/node_modules/vite/bin/vite.js'
            if not vite.is_file():
                raise RuntimeError('未安装前端依赖，请先在 frontend 执行 npm ci')
            started['vite'] = spawn('vite', 'logs-vite.log', ROOT / 'frontend',
                                    ['node', 'node_modules/vite/bin/vite.js', '--strictPort'])
        if worker == 'absent' and not any(matches('worker', p['cmd']) for p in live.values()):
            started['worker'] = spawn('worker', 'logs-py-worker.log', PY, [sys.executable, '-m', 'celery',
                     '-A', 'worker.celery_app', 'worker', '--pool=solo', '-l', 'info'])
    finally:
        if started:
            records = process_records()
            for name, proc in started.items():
                entry = records.get(proc.pid)
                if entry and matches(name, entry['cmd']):
                    owned[name] = entry
                    if name in ("api", "worker"):
                        owned.setdefault("_routes", {})[name] = route_stamp()
                else:
                    print(f'[警告] {name} 进程未登记，请检查日志')
            write_registry(owned)


def probe(name):
    try:
        if name == 'worker':
            return worker_status()
        if name == 'vite':
            with HTTP.open('http://localhost:5173/', timeout=5) as r:
                return 'ok' if b'Sonar-CAD' in r.read(4096) else 'wrong application'
        if name == 'api':
            with HTTP.open('http://127.0.0.1:8090/healthz', timeout=9) as r:
                body = json.load(r)
                if body.get('service') != 'py-engine':
                    return 'wrong application'
                return 'ok' if body.get('status') == body.get('broker') == 'ok' else 'degraded'
        port = 8080 + SERVICES.index(name)
        with HTTP.open(f'http://127.0.0.1:{port}/actuator/health', timeout=6) as r:
            return 'ok' if json.load(r).get('status') == 'UP' else 'DOWN'
    except Exception as exc:
        return type(exc).__name__


def check_apps(wait):
    deadline = time.monotonic() + wait
    previous = None
    with ThreadPoolExecutor(max_workers=len(APPS)) as executor:
        while True:
            results = dict(zip(APPS, executor.map(probe, APPS)))
            if previous != results:
                print('[自检]', '  '.join(f'{k}={v}' for k,v in results.items()))
                previous = results
            if all(v == 'ok' for v in results.values()):
                print('[通过] 本地服务及队列已就绪 http://localhost:5173 （未调用模型或提交设计任务）')
                return
            if time.monotonic() >= deadline:
                raise RuntimeError('服务未就绪，请检查 output/logs 下对应的应用、Python 或前端日志')
            time.sleep(4)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--check', action='store_true')
    group.add_argument('--preflight', action='store_true', help='仅查进程、资源和模型路由设置')
    group.add_argument('--stop', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('names', nargs='*')
    opts = parser.parse_args()
    if opts.check or opts.preflight:
        dispatch(opts, parser)
        return
    # Serialize starts/stops, including an accidental second double-click.
    REGISTRY.parent.mkdir(exist_ok=True)
    if REGISTRY.parent.resolve() != ROOT / 'output':
        raise RuntimeError('进程登记路径异常')
    with REGISTRY.with_suffix('.lock').open('a+b') as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError('已有启动或停止操作正在执行') from exc
        dispatch(opts, parser)


def dispatch(opts, parser):
    if opts.stop:
        if any(n not in APPS + LEGACY for n in opts.names):
            parser.error('可选服务 ' + ', '.join(APPS))
        return stop_apps(opts.names or (*APPS, *(n for n in LEGACY if n in read_registry())), opts.dry_run)
    if opts.dry_run or opts.names:
        parser.error('服务名和 --dry-run 仅与 --stop 一起使用')
    if not opts.check and route.pinned() and not os.environ.get("SILICONFLOW_API_KEY") and sys.stdin.isatty():
        import getpass
        os.environ["SILICONFLOW_API_KEY"] = getpass.getpass("SiliconFlow API Key (不显示，不保存): ")
    preflight(check_only=opts.check)
    if opts.preflight:
        return
    if opts.check:
        if not docker_up():
            raise RuntimeError('Docker 引擎不可用')
        state = base_status()
        if not all(state.get(s) == ['running', 'healthy'] for s in BASE):
            raise RuntimeError('底座未就绪 ' + str({s: state.get(s) for s in BASE}))
        print(f'[通过] 底座 {len(BASE)}/{len(BASE)} healthy')
    else:
        ensure_engine()
        ensure_base()
    if not opts.check:
        guard_ollama()  # startup of the Docker engine can take several minutes
    describe_default_provider()
    configure_pdf(start=not opts.check)
    if not opts.check:
        guard_ollama()
        ensure_apps()
    else:
        check_existing_route(read_registry(), process_records(), worker_status())
    check_apps(0 if opts.check else 150)


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as exc:
        sys.exit(f'[未通过] {exc}')
    except Exception as exc:
        sys.exit(f'[未通过] {type(exc).__name__}，请检查 Docker、RabbitMQ 管理接口、.env 和依赖')
