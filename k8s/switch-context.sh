#!/usr/bin/env bash
set -euo pipefail

CLUSTER_PREFIX="${CLUSTER_PREFIX:-ares}"

usage() {
  echo "Usage: $0 <1-5 | s1-s5 | cluster-name>" >&2
  echo "Examples:" >&2
  echo "  $0 1" >&2
  echo "  $0 s3" >&2
  echo "  $0 ${CLUSTER_PREFIX}-s2" >&2
}

if ! command -v kubectl >/dev/null 2>&1; then
  echo "kubectl is required." >&2
  exit 1
fi

if [ "${1:-}" = "" ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
  usage
  exit 1
fi

arg="$1"
cluster=""

case "$arg" in
  1|2|3|4|5)
    cluster="${CLUSTER_PREFIX}-s${arg}"
    ;;
  s1|s2|s3|s4|s5)
    cluster="${CLUSTER_PREFIX}-${arg}"
    ;;
  *)
    cluster="$arg"
    ;;
esac

context="kind-${cluster}"

if ! kubectl config get-contexts -o name | grep -qx "$context"; then
  echo "Context not found: $context" >&2
  exit 1
fi

kubectl config use-context "$context" >/dev/null
echo "Switched to $context"
