#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
IMAGE_NAME="${IMAGE_NAME:-ares:local}"
MANIFEST_PATH="${MANIFEST_PATH:-$ROOT_DIR/k8s/ares-single.yaml}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"
NAMESPACE="${NAMESPACE:-ares}"
CLUSTER_NAME="${CLUSTER_NAME:-kind}"
CREATE_CLUSTER="${CREATE_CLUSTER:-true}"

now_seconds() {
  python3 -c 'import time; print(f"{time.time():.6f}")'
}

elapsed_seconds() {
  python3 -c 'import sys; print(f"{float(sys.argv[2]) - float(sys.argv[1]):.2f}")' "$1" "$2"
}

SCRIPT_START="$(now_seconds)"
BUILD_SECONDS="0.00"
LOAD_SECONDS="0.00"
APPLY_SECONDS="0.00"
READY_SECONDS="0.00"

if ! command -v kubectl >/dev/null 2>&1; then
  echo "kubectl is required." >&2
  exit 1
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing env file: $ENV_FILE" >&2
  exit 1
fi

if [ ! -f "$MANIFEST_PATH" ]; then
  echo "Missing manifest: $MANIFEST_PATH" >&2
  exit 1
fi

echo "Building image: $IMAGE_NAME"
phase_start="$(now_seconds)"
docker build -t "$IMAGE_NAME" "$ROOT_DIR"
phase_end="$(now_seconds)"
BUILD_SECONDS="$(elapsed_seconds "$phase_start" "$phase_end")"

if command -v kind >/dev/null 2>&1; then
  phase_start="$(now_seconds)"
  if [ "$CREATE_CLUSTER" = "true" ]; then
    if ! command -v docker >/dev/null 2>&1; then
      echo "docker is required to create a kind cluster." >&2
      exit 1
    fi
    if ! kind get clusters | grep -qx "$CLUSTER_NAME"; then
      echo "Creating kind cluster: $CLUSTER_NAME"
      kind create cluster --name "$CLUSTER_NAME"
    fi
  fi
  echo "Loading image into kind: $IMAGE_NAME"
  kind load docker-image "$IMAGE_NAME" --name "$CLUSTER_NAME"
  phase_end="$(now_seconds)"
  LOAD_SECONDS="$(elapsed_seconds "$phase_start" "$phase_end")"
else
  echo "kind not found; skipping image load."
fi

phase_start="$(now_seconds)"
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
kubectl delete secret ares-env -n "$NAMESPACE" --ignore-not-found
kubectl create secret generic ares-env --from-env-file="$ENV_FILE" -n "$NAMESPACE"
kubectl apply -f "$MANIFEST_PATH"
phase_end="$(now_seconds)"
APPLY_SECONDS="$(elapsed_seconds "$phase_start" "$phase_end")"

phase_start="$(now_seconds)"
echo "Waiting for workloads in namespace $NAMESPACE..."
kubectl -n "$NAMESPACE" rollout status deploy/mariadb --timeout=120s
kubectl -n "$NAMESPACE" rollout status deploy/rabbitmq --timeout=120s
kubectl -n "$NAMESPACE" rollout status deploy/web --timeout=300s
kubectl -n "$NAMESPACE" rollout status deploy/celery --timeout=120s
phase_end="$(now_seconds)"
READY_SECONDS="$(elapsed_seconds "$phase_start" "$phase_end")"
SCRIPT_END="$(now_seconds)"
TOTAL_SECONDS="$(elapsed_seconds "$SCRIPT_START" "$SCRIPT_END")"

echo "Done. Example access:"
echo "  kubectl port-forward -n $NAMESPACE svc/web 8000:8000"
echo "Timing summary:"
echo "  build_seconds=$BUILD_SECONDS"
echo "  image_load_seconds=$LOAD_SECONDS"
echo "  apply_seconds=$APPLY_SECONDS"
echo "  readiness_seconds=$READY_SECONDS"
echo "  total_seconds=$TOTAL_SECONDS"
