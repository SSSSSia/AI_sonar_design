#!/usr/bin/env bash
# Windows Git Bash entry. Run scripts/start-all.cmd from PowerShell.
set -o pipefail
cd "$(dirname "$0")/.." || exit 1
if [ "$1" != "--stop" ]; then
  if [ ! -f .env ]; then echo "缺少项目 .env，请参考 .env.example" >&2; exit 1; fi
  # 现有 .env 采用 Bash 插值，用同一环境启动 Compose 和宿主机进程。
  # These three values must come from the invoking process, never from a project file.
  _route="${SONAR_MODEL_ROUTE-}"
  _embed="${SONAR_CLOUD_EMBEDDINGS-}"
  _cloud_key="${SILICONFLOW_API_KEY-}"
  set -a
  source <(sed 's/\r$//' .env) || exit 1
  set +a
  export SONAR_MODEL_ROUTE="$_route" SONAR_CLOUD_EMBEDDINGS="$_embed" SILICONFLOW_API_KEY="$_cloud_key"
  unset _route _embed _cloud_key
  export COMPOSE_DISABLE_ENV_FILE=1
fi
exec python -B -X utf8 scripts/start_stack.py "$@"
