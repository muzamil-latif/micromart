#!/usr/bin/env bash
# Exposes the Envoy Gateway (Gateway API) on http://localhost:8080
set -euo pipefail

SVC="$(kubectl -n envoy-gateway-system get svc \
  -l gateway.envoyproxy.io/owning-gateway-namespace=micromart,gateway.envoyproxy.io/owning-gateway-name=micromart-gateway \
  -o jsonpath='{.items[0].metadata.name}')"

echo "Forwarding svc/${SVC} to http://localhost:8080 (Ctrl+C to stop)"
exec kubectl -n envoy-gateway-system port-forward "svc/${SVC}" 8080:80
