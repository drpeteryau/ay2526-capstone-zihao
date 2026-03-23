#!/usr/bin/env bash
set -euo pipefail

NAMESPACE="${NAMESPACE:-ares}"
TARGET_URL="${TARGET_URL:-http://web:8000/}"
DURATION_SECONDS="${DURATION_SECONDS:-300}"
CONTEXT="${CONTEXT:-kind-ares-s1}"
CLUSTER="${CLUSTER:-}"

if ! command -v kubectl >/dev/null 2>&1; then
  echo "kubectl is required." >&2
  exit 1
fi

if [ -z "$CONTEXT" ] && [ -n "$CLUSTER" ]; then
  CONTEXT="kind-$CLUSTER"
fi

echo "Starting load generator in namespace: $NAMESPACE"
if [ -n "$CONTEXT" ]; then
  echo "Context: $CONTEXT"
fi
echo "Target URL: $TARGET_URL"
echo "Duration: ${DURATION_SECONDS}s"

if [ -n "$CONTEXT" ]; then
  kubectl --context "$CONTEXT" run loadgen \
    --rm -i --restart=Never \
    --image=busybox:1.36 \
    -n "$NAMESPACE" \
    -- /bin/sh -c "end=\$((\$(date +%s)+$DURATION_SECONDS)); while [ \$(date +%s) -lt \$end ]; do wget -q -O- $TARGET_URL >/dev/null; done"
else
  kubectl run loadgen \
    --rm -i --restart=Never \
    --image=busybox:1.36 \
    -n "$NAMESPACE" \
    -- /bin/sh -c "end=\$((\$(date +%s)+$DURATION_SECONDS)); while [ \$(date +%s) -lt \$end ]; do wget -q -O- $TARGET_URL >/dev/null; done"
fi

echo "Load generation complete."
