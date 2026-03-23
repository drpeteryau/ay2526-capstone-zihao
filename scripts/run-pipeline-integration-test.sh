#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"
VENV_DIR="${VENV_DIR:-$ROOT_DIR/venv}"
DB_NAME="${DB_NAME:-ares}"
DB_USER="${DB_USER:-ares_user}"
DB_PASSWORD="${DB_PASSWORD:-ares_pass}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
USE_ROOT_DB="${USE_ROOT_DB:-}"
WORKER_DB_NAME="${WORKER_DB_NAME:-}"
CELERY_BROKER_URL="${CELERY_BROKER_URL:-amqp://guest:guest@127.0.0.1:5672//}"
INTEGRATION_PROJECT_SLUG_PATH="${INTEGRATION_PROJECT_SLUG_PATH:-/tmp/ares-integration-project-slug}"
INTEGRATION_TIMINGS_PATH="${INTEGRATION_TIMINGS_PATH:-/tmp/ares-integration-timings.txt}"
RUN_TEST_PATH="${RUN_TEST_PATH:-core.tests.test_pipeline_integration}"
ANSIBLE_PLAYBOOK_FILE="${ANSIBLE_PLAYBOOK_FILE:-generic_baseline_py_docker.yml}"
CELERY_LOGLEVEL="${CELERY_LOGLEVEL:-info}"
WORKER_LOG="${WORKER_LOG:-/tmp/ares-integration-celery.log}"

PYTHON_BIN="$VENV_DIR/bin/python"
CELERY_BIN="$VENV_DIR/bin/celery"

if [ ! -f "$ROOT_DIR/manage.py" ]; then
  echo "manage.py not found in $ROOT_DIR" >&2
  exit 1
fi

if [ ! -x "$PYTHON_BIN" ]; then
  echo "Python executable not found in virtual environment: $PYTHON_BIN" >&2
  exit 1
fi

if [ ! -x "$CELERY_BIN" ]; then
  echo "Celery executable not found in virtual environment: $CELERY_BIN" >&2
  exit 1
fi

cd "$ROOT_DIR"

if [ -f "$ENV_FILE" ]; then
  while IFS= read -r line; do
    case "$line" in
      ""|\#*) continue ;;
    esac
    key="${line%%=*}"
    value="${line#*=}"
    if [[ "$value" == \"*\" && "$value" == *\" ]]; then
      value="${value:1:-1}"
    elif [[ "$value" == \'*\' && "$value" == *\' ]]; then
      value="${value:1:-1}"
    fi
    if [ -z "${!key:-}" ]; then
      export "$key=$value"
    fi
  done < "$ENV_FILE"
fi

if [ "$USE_ROOT_DB" = "1" ]; then
  DB_USER="root"
  if [ -z "$DB_PASSWORD" ] && [ -n "${MYSQL_ROOT_PASSWORD:-}" ]; then
    DB_PASSWORD="$MYSQL_ROOT_PASSWORD"
  fi
fi

if [ -z "$WORKER_DB_NAME" ]; then
  WORKER_DB_NAME="test_${DB_NAME}"
fi

echo "Running migrations against DB_NAME=${WORKER_DB_NAME}..."
DB_NAME="$WORKER_DB_NAME" \
DB_USER="$DB_USER" \
DB_PASSWORD="$DB_PASSWORD" \
DB_HOST="$DB_HOST" \
DB_PORT="$DB_PORT" \
CELERY_BROKER_URL="$CELERY_BROKER_URL" \
"$PYTHON_BIN" manage.py migrate

echo "Starting Celery worker (DB_NAME=${WORKER_DB_NAME})..."
DB_NAME="$WORKER_DB_NAME" \
DB_USER="$DB_USER" \
DB_PASSWORD="$DB_PASSWORD" \
DB_HOST="$DB_HOST" \
DB_PORT="$DB_PORT" \
CELERY_BROKER_URL="$CELERY_BROKER_URL" \
"$CELERY_BIN" -A ares worker -l "$CELERY_LOGLEVEL" >"$WORKER_LOG" 2>&1 &
WORKER_PID=$!

cleanup() {
  if kill -0 "$WORKER_PID" >/dev/null 2>&1; then
    echo "Stopping Celery worker (pid $WORKER_PID)..."
    kill "$WORKER_PID" >/dev/null 2>&1 || true
    wait "$WORKER_PID" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

sleep 3

echo "Running integration test..."
rm -f "$INTEGRATION_TIMINGS_PATH"
set +e
RUN_PIPELINE_INTEGRATION=1 \
ANSIBLE_PLAYBOOK_FILE="$ANSIBLE_PLAYBOOK_FILE" \
INTEGRATION_PROJECT_SLUG_PATH="$INTEGRATION_PROJECT_SLUG_PATH" \
INTEGRATION_TIMINGS_PATH="$INTEGRATION_TIMINGS_PATH" \
DB_NAME="$DB_NAME" \
DB_USER="$DB_USER" \
DB_PASSWORD="$DB_PASSWORD" \
DB_HOST="$DB_HOST" \
DB_PORT="$DB_PORT" \
CELERY_BROKER_URL="$CELERY_BROKER_URL" \
"$PYTHON_BIN" manage.py test "$RUN_TEST_PATH" --keepdb
TEST_STATUS=$?
set -e

if [ "$TEST_STATUS" -ne 0 ]; then
  exit "$TEST_STATUS"
fi

if [ -f "$INTEGRATION_TIMINGS_PATH" ]; then
  echo "Integration timings:"
  cat "$INTEGRATION_TIMINGS_PATH"
else
  echo "Timing output file was not created: $INTEGRATION_TIMINGS_PATH" >&2
fi

echo "Done. Worker log: $WORKER_LOG"
