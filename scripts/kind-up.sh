#!/usr/bin/env bash
# Local Kubernetes deployment: kind cluster + metrics-server + Envoy Gateway (Gateway API)
# + MicroMart. Requires: docker, kind, kubectl, helm, openssl.
#
#   USE_LOCAL_IMAGES=true  (default) builds the images locally and loads them into kind
#   USE_LOCAL_IMAGES=false pulls the images published to GHCR by the CI pipeline
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER="${CLUSTER:-micromart}"
ENVOY_GATEWAY_VERSION="${ENVOY_GATEWAY_VERSION:-v1.4.2}"
USE_LOCAL_IMAGES="${USE_LOCAL_IMAGES:-true}"
SERVICES="auth catalog cart order payment notification"

for tool in docker kind kubectl helm openssl; do
  command -v "$tool" >/dev/null || { echo "Missing tool: $tool"; exit 1; }
done

echo "==> [1/6] kind cluster"
if kind get clusters | grep -qx "$CLUSTER"; then
  echo "cluster $CLUSTER already exists"
else
  kind create cluster --name "$CLUSTER"
fi

echo "==> [2/6] metrics-server (needed by the HorizontalPodAutoscalers)"
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system patch deployment metrics-server --type=json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]' \
  || true   # already patched on a re-run

echo "==> [3/6] Envoy Gateway ${ENVOY_GATEWAY_VERSION} (Gateway API controller)"
helm upgrade --install eg oci://docker.io/envoyproxy/gateway-helm \
  --version "$ENVOY_GATEWAY_VERSION" -n envoy-gateway-system --create-namespace
kubectl wait --timeout=5m -n envoy-gateway-system deployment/envoy-gateway --for=condition=Available
kubectl apply -f k8s/gateway/gatewayclass.yaml

echo "==> [4/6] Secrets"
./scripts/create-secrets.sh

echo "==> [5/6] Deploy MicroMart"
if [ "$USE_LOCAL_IMAGES" = "true" ]; then
  for svc in $SERVICES; do
    docker build -t "micromart-${svc}:local" "services/${svc}-service"
    kind load docker-image "micromart-${svc}:local" --name "$CLUSTER"
  done
  kubectl kustomize k8s/overlays/dev \
    | sed -E 's#ghcr.io/[a-z0-9-]+/(micromart-[a-z]+):[A-Za-z0-9._-]+#\1:local#g' \
    | kubectl apply -f -
else
  kubectl apply -k k8s/overlays/dev
fi

echo "==> [6/6] Waiting for workloads"
for d in postgres redis rabbitmq \
         auth-service catalog-service cart-service order-service payment-service notification-service; do
  kubectl -n micromart rollout status "deploy/$d" --timeout=300s
done

cat <<MSG

MicroMart is running.

  1. In another terminal:   make k8s-forward        (gateway on http://localhost:8080)
  2. Try it:                curl http://localhost:8080/catalog/products
  3. Full end-to-end test:  make k8s-test
  4. Tear down:             make kind-down
MSG
