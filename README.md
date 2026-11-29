# MicroMart

A small e-commerce backend built as **six FastAPI microservices**, used as a hands-on DevOps project: containerized, tested end to end in CI, published to GitHub Container Registry, and deployable to Kubernetes with Kustomize and the Gateway API.

![ci-cd](https://github.com/muzamil-latif/micromart/actions/workflows/ci-cd.yml/badge.svg)

## Architecture

```mermaid
flowchart LR
  C([Client]) --> GW[Gateway API<br/>Envoy Gateway]

  GW --> AUTH[auth-service :8001]
  GW --> CAT[catalog-service :8002]
  GW --> CART[cart-service :8003]
  GW --> ORD[order-service :8004]
  GW --> PAY[payment-service :8005]
  GW --> NOTIF[notification-service :8006]

  CART -->|prices, stock| CAT
  ORD -->|read cart| CART
  ORD -->|charge| PAY
  ORD -->|update stock| CAT
  ORD -->|order.placed| MQ{{RabbitMQ}}
  MQ --> NOTIF

  AUTH --> PG[(PostgreSQL)]
  CAT --> PG
  ORD --> PG
  PAY --> PG
  CAT --> R[(Redis)]
  CART --> R
```

### What happens when an order is placed

```mermaid
sequenceDiagram
  participant U as Client
  participant O as order-service
  participant C as cart-service
  participant P as payment-service
  participant K as catalog-service
  participant Q as RabbitMQ
  participant N as notification-service
  U->>O: POST /orders
  O->>C: GET /cart/{user}
  O->>O: save order as pending
  O->>P: POST /payments/charge
  P-->>O: success (payment_ref) or 402 decline
  O->>O: mark paid (or failed)
  O->>C: DELETE /cart/{user}/clear
  O->>K: PUT /products/{id}/stock
  O->>Q: publish order.placed
  Q->>N: deliver event
  N->>N: send confirmation (logged)
  O-->>U: 201 order
```

## Services

| Service | Port | Responsibility | Data store |
| --- | --- | --- | --- |
| `auth-service` | 8001 | Registration, login, JWT issuing and verification (bcrypt password hashing) | PostgreSQL |
| `catalog-service` | 8002 | Products and stock, with a 60 s Redis read-through cache | PostgreSQL + Redis |
| `cart-service` | 8003 | Per-user carts with live prices from the catalog | Redis |
| `order-service` | 8004 | Order placement workflow, publishes `order.placed` events | PostgreSQL + RabbitMQ |
| `payment-service` | 8005 | Simulated payment gateway, idempotent per order | PostgreSQL |
| `notification-service` | 8006 | Consumes `order.placed` events and sends confirmations (logged) | RabbitMQ |

Every service exposes `/health` (liveness), `/ready` (readiness, checks its dependencies) and `/metrics` (Prometheus), plus interactive API docs at `/docs`.

## Quick start

### Docker Compose

Requires Docker with the Compose plugin.

```bash
make up      # creates .env from .env.example, builds and starts everything
make test    # end-to-end test: register, browse, cart, order, pay, notify
make down    # stop and delete volumes
```

Try it by hand:

```bash
curl -s localhost:8002/products | head -c 300          # demo products are seeded
curl -s -X POST localhost:8001/register -H 'content-type: application/json' \
  -d '{"name":"Ada","email":"ada@example.com","password":"correct-horse-battery"}'
curl -s -X POST localhost:8003/cart/ada/add -H 'content-type: application/json' \
  -d '{"product_id":1,"quantity":2}'
curl -s -X POST localhost:8004/orders -H 'content-type: application/json' \
  -d '{"user_id":"ada","payment_method":"tok_visa"}'
docker compose logs notification-service | tail -3      # the confirmation
```

RabbitMQ management UI: http://localhost:15672 (user `micromart`, password from `.env`).

### Kubernetes (local, kind)

Requires Docker, kind, kubectl, helm and openssl.

```bash
make kind-up        # cluster + metrics-server + Envoy Gateway + secrets + MicroMart
make k8s-forward    # second terminal: Gateway on http://localhost:8080
make k8s-test       # the same end-to-end test, now through the Gateway
make kind-down
```

Through the Gateway, each service lives under a path prefix: `/auth/...`, `/catalog/...`, `/cart/...`, `/order/...`, `/payment/...`, `/notification/...`. For example `curl localhost:8080/catalog/products`.

`kind-up` builds the images locally by default. Set `USE_LOCAL_IMAGES=false` to pull the images published by the CI pipeline instead.

## CI/CD

`.github/workflows/ci-cd.yml`:

| Job | What it does | When |
| --- | --- | --- |
| `lint` | `ruff` over all services and tests | every push and PR |
| `e2e` | Builds all images, starts the whole stack with Docker Compose, runs the end-to-end test, checks the notification service consumed the event | every push and PR |
| `k8s-validate` | Renders the Kustomize overlay and validates every resource, including Gateway API objects, with `kubeconform` | every push and PR |
| `publish` | Builds each image (matrix of six), runs a Trivy vulnerability scan (report-only), pushes to GHCR tagged with the commit SHA and `latest` | push to `main` |
| `update-manifests` | Pins the new commit SHA in `k8s/overlays/dev`, so Git always describes what should run (GitOps) | push to `main` |

Dependabot keeps GitHub Actions, Python dependencies and base images up to date.

> The first successful run creates the container packages. If `USE_LOCAL_IMAGES=false` cannot pull them, set each package to **Public** under your GitHub profile, Packages.

## Kubernetes design

Manifests use **Kustomize**: `k8s/base` holds the workloads and `k8s/overlays/dev` selects the image tags.

| Concern | Implementation |
| --- | --- |
| Health | Startup, readiness (`/ready`) and liveness (`/health`) probes on every service |
| Resources | CPU and memory requests and limits on every container |
| Hardening | Non-root user, `readOnlyRootFilesystem`, all capabilities dropped, `RuntimeDefault` seccomp, no privilege escalation |
| Availability | 2 replicas for stateless services, PodDisruptionBudgets, HorizontalPodAutoscalers (2 to 5 pods at 70% CPU) for catalog, cart and order |
| Network | Default-deny ingress `NetworkPolicy`, then only same-namespace, the gateway and monitoring are allowed in (enforced when the cluster CNI supports it) |
| Routing | **Gateway API** (`Gateway` + `HTTPRoute` with prefix rewrite), implemented by Envoy Gateway |
| Secrets | Never stored in Git. `scripts/create-secrets.sh` generates random values into a `micromart-secrets` Secret |
| Data | PostgreSQL on a PersistentVolumeClaim (`Recreate` strategy, since the volume is ReadWriteOnce) |
| GitOps | `argocd/application.yaml` is ready for Argo CD to sync `k8s/overlays/dev` |

### Why Gateway API and not Ingress NGINX

The Kubernetes project retired Ingress NGINX in March 2026: no more releases or security fixes. This project routes with the Gateway API, the recommended replacement, which is also controller-independent. Envoy Gateway is used here, and only `k8s/gateway/gatewayclass.yaml` and the install step are tied to it.

## Security notes

- No credentials in the repository: `.env` is git-ignored, and Kubernetes secrets are generated at deploy time.
- Containers run as a non-root user and ports are bound to `127.0.0.1` in Compose.
- Dependencies are pinned. Trivy findings are printed in CI; turning that step into a hard gate is on the roadmap.
- Passwords are hashed with bcrypt (off the event loop); JWTs are signed with a secret supplied by the environment.

## Observability

- Prometheus metrics on `/metrics` for every service (request count, latency, in-flight requests). Pods carry `prometheus.io/*` scrape annotations.
- Readiness and liveness endpoints are used by Docker, Compose and Kubernetes.
- The notification service logs every consumed event.

## Known limitations

- Only `auth-service` verifies tokens. Other services do not yet require authentication (a gateway-level JWT check is planned).
- The order flow is not a full saga: if a step after payment fails, it is logged instead of compensated. A transactional outbox would make event publishing reliable.
- Payment is simulated (configurable decline rate), and stock updates are last-write-wins.
- PostgreSQL, Redis and RabbitMQ run as single replicas, which suits a demo cluster and not production.

## Roadmap

- [ ] JWT verification at the gateway
- [ ] Prometheus and Grafana dashboards with SLO alerts
- [ ] Argo CD sync of `k8s/overlays/dev`
- [ ] Hard-fail vulnerability scan and image signing with Cosign
- [ ] External Secrets instead of the generated Secret
- [ ] Distributed tracing with OpenTelemetry
- [ ] Transactional outbox for order events

## Project layout

```text
.
├── services/                 six FastAPI services, each with Dockerfile, requirements and README
├── tests/e2e/                end-to-end test of the whole purchase flow
├── k8s/
│   ├── base/                 Deployments, Services, HPA, PDB, NetworkPolicies, Gateway, HTTPRoute
│   ├── overlays/dev/         image names and tags (updated by CI)
│   └── gateway/              GatewayClass for Envoy Gateway
├── argocd/                   Argo CD Application
├── scripts/                  kind-up, secrets, gateway port-forward
├── docker-compose.yml        local full stack
├── Makefile                  make help
└── .github/workflows/        ci-cd pipeline
```

## Author

Muzamil Latif. DevOps and cloud learning project.
