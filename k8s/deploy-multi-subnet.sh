#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-}"
MANIFEST_PATH="${MANIFEST_PATH:-$ROOT_DIR/k8s/ares-autoscale.yaml}"
IMAGE_NAME="${IMAGE_NAME:-ares:local}"
CLUSTER_PREFIX="${CLUSTER_PREFIX:-ares}"
NAMESPACE="ares"
ENABLE_METRICS_SERVER="${ENABLE_METRICS_SERVER:-true}"
METRICS_SERVER_MANIFEST="${METRICS_SERVER_MANIFEST:-https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml}"
ENABLE_DASHBOARD="${ENABLE_DASHBOARD:-true}"
DASHBOARD_MANIFEST="${DASHBOARD_MANIFEST:-https://raw.githubusercontent.com/kubernetes/dashboard/v2.7.0/aio/deploy/recommended.yaml}"
PORT_FORWARD_BASE="${PORT_FORWARD_BASE:-8443}"
ENABLE_PORT_FORWARD="${ENABLE_PORT_FORWARD:-true}"
ENABLE_WEB_PORT_FORWARD="${ENABLE_WEB_PORT_FORWARD:-true}"
WEB_PORT_FORWARD_BASE="${WEB_PORT_FORWARD_BASE:-8001}"

now_seconds() {
  python3 -c 'import time; print(f"{time.time():.6f}")'
}

elapsed_seconds() {
  python3 -c 'import sys; print(f"{float(sys.argv[2]) - float(sys.argv[1]):.2f}")' "$1" "$2"
}

SCRIPT_START="$(now_seconds)"
BUILD_SECONDS="0.00"
CLUSTER_SETUP_SECONDS="0.00"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required." >&2
  exit 1
fi

if ! command -v kind >/dev/null 2>&1; then
  echo "kind is required for multi-subnet clusters." >&2
  exit 1
fi

if ! command -v kubectl >/dev/null 2>&1; then
  echo "kubectl is required." >&2
  exit 1
fi

if [ -z "$ENV_FILE" ]; then
  if [ -f "$ROOT_DIR/my.env" ]; then
    ENV_FILE="$ROOT_DIR/my.env"
  else
    ENV_FILE="$ROOT_DIR/.env"
  fi
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing env file: $ENV_FILE" >&2
  exit 1
fi

if [ ! -f "$MANIFEST_PATH" ]; then
  echo "Missing manifest: $MANIFEST_PATH" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

SUBNET_1_CIDR="${SUBNET_1_CIDR:-10.50.1.0/24}"
SUBNET_2_CIDR="${SUBNET_2_CIDR:-10.50.2.0/24}"
SUBNET_3_CIDR="${SUBNET_3_CIDR:-10.50.3.0/24}"
SUBNET_4_CIDR="${SUBNET_4_CIDR:-10.50.4.0/24}"
SUBNET_5_CIDR="${SUBNET_5_CIDR:-10.50.5.0/24}"

SUBNETS=("$SUBNET_1_CIDR" "$SUBNET_2_CIDR" "$SUBNET_3_CIDR" "$SUBNET_4_CIDR" "$SUBNET_5_CIDR")
NETWORKS=("${CLUSTER_PREFIX}-subnet1" "${CLUSTER_PREFIX}-subnet2" "${CLUSTER_PREFIX}-subnet3" "${CLUSTER_PREFIX}-subnet4" "${CLUSTER_PREFIX}-subnet5")
CLUSTERS=("${CLUSTER_PREFIX}-s1" "${CLUSTER_PREFIX}-s2" "${CLUSTER_PREFIX}-s3" "${CLUSTER_PREFIX}-s4" "${CLUSTER_PREFIX}-s5")
TOKENS=("" "" "" "" "")
CONTEXTS=("" "" "" "" "")
PORTS=("" "" "" "" "")
WEB_PORTS=("" "" "" "" "")
CLUSTER_TIMINGS=("" "" "" "" "")

get_dashboard_token() {
  local ns="kubernetes-dashboard"
  local secret_name="admin-user-token"
  local token=""
  local attempts=0

  kubectl -n "$ns" apply -f - <<'EOF' >/dev/null
apiVersion: v1
kind: Secret
metadata:
  name: admin-user-token
  namespace: kubernetes-dashboard
  annotations:
    kubernetes.io/service-account.name: admin-user
type: kubernetes.io/service-account-token
EOF

  while [ "$attempts" -lt 30 ]; do
    token="$(kubectl -n "$ns" get secret "$secret_name" -o jsonpath='{.data.token}' 2>/dev/null | base64 -d || true)"
    if [ -n "$token" ]; then
      printf '%s' "$token"
      return 0
    fi
    attempts=$((attempts + 1))
    sleep 1
  done

  return 1
}

echo "Building image: $IMAGE_NAME"
phase_start="$(now_seconds)"
docker build -t "$IMAGE_NAME" "$ROOT_DIR"
phase_end="$(now_seconds)"
BUILD_SECONDS="$(elapsed_seconds "$phase_start" "$phase_end")"

for i in "${!CLUSTERS[@]}"; do
  cluster_start="$(now_seconds)"
  network="${NETWORKS[$i]}"
  cluster="${CLUSTERS[$i]}"
  subnet="${SUBNETS[$i]}"
  pod_subnet="10.240.$((i + 1)).0/16"
  service_subnet="10.241.$((i + 1)).0/16"

  if ! docker network inspect "$network" >/dev/null 2>&1; then
    echo "Creating docker network $network ($subnet)..."
    docker network create --subnet "$subnet" "$network"
  fi

  if ! kind get clusters | grep -qx "$cluster"; then
    config_file="$(mktemp)"
    cat >"$config_file" <<EOF
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking:
  podSubnet: "$pod_subnet"
  serviceSubnet: "$service_subnet"
nodes:
  - role: control-plane
EOF
    echo "Creating cluster $cluster on $network..."
    KIND_EXPERIMENTAL_DOCKER_NETWORK="$network" kind create cluster --name "$cluster" --config "$config_file"
    rm -f "$config_file"
  else
    echo "Cluster $cluster already exists; skipping create."
  fi

  echo "Loading image into cluster $cluster..."
  kind load docker-image "$IMAGE_NAME" --name "$cluster"

  kubectl config use-context "kind-$cluster" >/dev/null
  if [ "$ENABLE_METRICS_SERVER" = "true" ]; then
    echo "Ensuring metrics-server is installed in $cluster..."
    kubectl apply -f "$METRICS_SERVER_MANIFEST"
    kubectl -n kube-system patch deployment metrics-server --type='json' -p='[
      {"op":"add","path":"/spec/template/spec/containers/0/args","value":["--cert-dir=/tmp","--secure-port=4443","--kubelet-insecure-tls","--kubelet-preferred-address-types=InternalIP,ExternalIP,Hostname"]},
      {"op":"replace","path":"/spec/template/spec/containers/0/args","value":["--cert-dir=/tmp","--secure-port=4443","--kubelet-insecure-tls","--kubelet-preferred-address-types=InternalIP,ExternalIP,Hostname"]},
      {"op":"add","path":"/spec/template/spec/containers/0/readinessProbe/httpGet/port","value":4443},
      {"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe/httpGet/port","value":4443},
      {"op":"add","path":"/spec/template/spec/containers/0/livenessProbe/httpGet/port","value":4443},
      {"op":"replace","path":"/spec/template/spec/containers/0/livenessProbe/httpGet/port","value":4443}
    ]' >/dev/null
    kubectl -n kube-system patch service metrics-server --type='json' -p='[
      {"op":"add","path":"/spec/ports/0/targetPort","value":4443},
      {"op":"replace","path":"/spec/ports/0/targetPort","value":4443}
    ]' >/dev/null
  fi
  if [ "$ENABLE_DASHBOARD" = "true" ]; then
    echo "Ensuring kubernetes dashboard is installed in $cluster..."
    kubectl apply -f "$DASHBOARD_MANIFEST"
    kubectl apply -f - <<'EOF'
apiVersion: v1
kind: ServiceAccount
metadata:
  name: admin-user
  namespace: kubernetes-dashboard
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: admin-user
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: cluster-admin
subjects:
  - kind: ServiceAccount
    name: admin-user
    namespace: kubernetes-dashboard
EOF
    token="$(get_dashboard_token || true)"
  fi
  kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
  kubectl delete secret ares-env -n "$NAMESPACE" --ignore-not-found
  kubectl create secret generic ares-env --from-env-file="$ENV_FILE" -n "$NAMESPACE"
  kubectl apply -f "$MANIFEST_PATH"

  CONTEXTS[$i]="kind-$cluster"
  TOKENS[$i]="${token:-}"
  PORTS[$i]=$((PORT_FORWARD_BASE + i))
  WEB_PORTS[$i]=$((WEB_PORT_FORWARD_BASE + i))

  echo "Health checks for $cluster..."
  kubectl -n "$NAMESPACE" rollout status deploy/mariadb --timeout=120s
  kubectl -n "$NAMESPACE" rollout status deploy/rabbitmq --timeout=120s
  kubectl -n "$NAMESPACE" rollout status deploy/web --timeout=300s
  kubectl -n "$NAMESPACE" rollout status deploy/celery --timeout=120s
  echo "Waiting for rabbitmq app in $cluster..."
  for attempt in $(seq 1 30); do
    if kubectl -n "$NAMESPACE" exec deploy/rabbitmq -- rabbitmq-diagnostics -q ping >/dev/null 2>&1; then
      kubectl -n "$NAMESPACE" exec deploy/rabbitmq -- rabbitmqctl start_app >/dev/null 2>&1 || true
      if kubectl -n "$NAMESPACE" exec deploy/rabbitmq -- rabbitmqctl list_queues >/dev/null 2>&1; then
        break
      fi
    fi
    sleep 2
  done
  kubectl -n "$NAMESPACE" exec deploy/web -- python manage.py shell -c "from django.conf import settings; print(settings.CELERY_BROKER_URL)" >/dev/null
  cluster_end="$(now_seconds)"
  CLUSTER_TIMINGS[$i]="$(elapsed_seconds "$cluster_start" "$cluster_end")"
done

echo "Done."
SCRIPT_END="$(now_seconds)"
TOTAL_SECONDS="$(elapsed_seconds "$SCRIPT_START" "$SCRIPT_END")"
CLUSTER_SETUP_SECONDS="$(python3 -c 'import sys; print(f"{float(sys.argv[1]) - float(sys.argv[2]):.2f}")' "$TOTAL_SECONDS" "$BUILD_SECONDS")"
echo "Timing summary:"
echo "  build_seconds=$BUILD_SECONDS"
echo "  cluster_setup_seconds=$CLUSTER_SETUP_SECONDS"
echo "  total_seconds=$TOTAL_SECONDS"
for i in "${!CLUSTERS[@]}"; do
  echo "  ${CLUSTERS[$i]}_seconds=${CLUSTER_TIMINGS[$i]}"
done

if [ "$ENABLE_DASHBOARD" = "true" ]; then
  echo "Dashboard access:"
  for i in "${!CLUSTERS[@]}"; do
    context="${CONTEXTS[$i]}"
    port=$((PORT_FORWARD_BASE + i))
    token="${TOKENS[$i]}"
    if [ "$ENABLE_PORT_FORWARD" = "true" ]; then
      log_file="/tmp/${context}-dashboard-port-forward.log"
      kubectl --context "$context" -n kubernetes-dashboard port-forward svc/kubernetes-dashboard "${port}:443" >"$log_file" 2>&1 &
      echo "    Port-forward started (pid $!)"
      echo "    Log: $log_file"
    fi
    echo "  Context: $context"
    echo "    URL: https://localhost:${port}/"
    if [ -n "$token" ]; then
      echo "    Token: $token"
    else
      echo "    Token: <not ready>"
    fi
  done
fi

if [ "$ENABLE_WEB_PORT_FORWARD" = "true" ]; then
  echo "Web access:"
  for i in "${!CLUSTERS[@]}"; do
    context="${CONTEXTS[$i]}"
    port=$((WEB_PORT_FORWARD_BASE + i))
    log_file="/tmp/${context}-web-port-forward.log"
    kubectl --context "$context" -n "$NAMESPACE" port-forward svc/web "${port}:8000" >"$log_file" 2>&1 &
    echo "  Context: $context"
    echo "    Port-forward started (pid $!)"
    echo "    Log: $log_file"
    echo "    URL: http://localhost:${port}/"
  done
fi
