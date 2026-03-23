#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

IMAGE_NAME="${IMAGE_NAME:-ares:local}"
CLUSTER_PREFIX="${CLUSTER_PREFIX:-ares}"
REMOVE_IMAGE="${REMOVE_IMAGE:-true}"

NETWORKS=("${CLUSTER_PREFIX}-subnet1" "${CLUSTER_PREFIX}-subnet2" "${CLUSTER_PREFIX}-subnet3" "${CLUSTER_PREFIX}-subnet4" "${CLUSTER_PREFIX}-subnet5")
CLUSTERS=("${CLUSTER_PREFIX}-s1" "${CLUSTER_PREFIX}-s2" "${CLUSTER_PREFIX}-s3" "${CLUSTER_PREFIX}-s4" "${CLUSTER_PREFIX}-s5")

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required." >&2
  exit 1
fi

if ! command -v kind >/dev/null 2>&1; then
  echo "kind is required for multi-subnet teardown." >&2
  exit 1
fi

stop_port_forwards() {
  local context="$1"
  local patterns=(
    "kubectl --context ${context} -n kubernetes-dashboard port-forward"
    "kubectl --context ${context} -n ares port-forward svc/web"
  )

  for pattern in "${patterns[@]}"; do
    if pgrep -f "$pattern" >/dev/null 2>&1; then
      echo "Stopping port-forward(s) for ${context}..."
      while read -r pid; do
        if [ -n "$pid" ]; then
          kill "$pid" >/dev/null 2>&1 || true
        fi
      done < <(pgrep -f "$pattern" || true)
    fi
  done

  rm -f "/tmp/${context}-dashboard-port-forward.log" "/tmp/${context}-web-port-forward.log"
}

echo "Tearing down multi-subnet clusters..."
for cluster in "${CLUSTERS[@]}"; do
  context="kind-${cluster}"
  stop_port_forwards "$context"
  if kind get clusters | grep -qx "$cluster"; then
    echo "Deleting kind cluster ${cluster}..."
    kind delete cluster --name "$cluster"
    echo "Removing kind volumes for ${cluster}..."
    while read -r volume; do
      if [ -n "$volume" ]; then
        docker volume rm -f "$volume" >/dev/null 2>&1 || true
      fi
    done < <(docker volume ls -q --filter "label=io.x-k8s.kind.cluster=${cluster}" || true)
  else
    echo "Cluster ${cluster} not found; skipping."
  fi
done

echo "Removing docker networks..."
for network in "${NETWORKS[@]}"; do
  if docker network inspect "$network" >/dev/null 2>&1; then
    echo "Removing network ${network}..."
    docker network rm "$network" >/dev/null 2>&1 || true
  else
    echo "Network ${network} not found; skipping."
  fi
done

if [ "$REMOVE_IMAGE" = "true" ]; then
  if docker image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
    echo "Removing image ${IMAGE_NAME}..."
    docker image rm -f "$IMAGE_NAME"
  else
    echo "Image ${IMAGE_NAME} not found; skipping."
  fi
else
  echo "REMOVE_IMAGE=false; skipping image removal."
fi

echo "Teardown complete."
