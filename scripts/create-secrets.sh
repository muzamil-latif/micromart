#!/usr/bin/env bash
# Creates the micromart-secrets Secret with random values. Safe to re-run:
# an existing Secret is never overwritten. No secret value is stored in Git.
set -euo pipefail

NS="${NAMESPACE:-micromart}"

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -

if kubectl -n "$NS" get secret micromart-secrets >/dev/null 2>&1; then
  echo "Secret micromart-secrets already exists in namespace $NS (left unchanged)"
  exit 0
fi

kubectl -n "$NS" create secret generic micromart-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  --from-literal=RABBITMQ_PASSWORD="$(openssl rand -hex 16)" \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)"
echo "Created secret micromart-secrets in namespace $NS"
