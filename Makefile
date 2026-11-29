.DEFAULT_GOAL := help
.PHONY: help env up down logs test lint k8s-validate kind-up kind-down k8s-forward k8s-test

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

env: ## Create .env from .env.example (keeps an existing .env)
	@test -f .env || (cp .env.example .env && echo "created .env: edit the secrets before sharing this machine")

up: env ## Build and start the whole stack with Docker Compose
	docker compose up -d --build --wait

down: ## Stop the stack and delete its volumes
	docker compose down -v

logs: ## Follow logs from all services
	docker compose logs -f

test: ## Run the end-to-end test against the running compose stack
	pip install -q -r tests/e2e/requirements.txt
	pytest tests/e2e -v

lint: ## Lint the Python code with ruff
	ruff check .

k8s-validate: ## Render the Kustomize overlay and validate it with kubeconform
	kubectl kustomize k8s/overlays/dev | kubeconform -strict -summary -ignore-missing-schemas

kind-up: ## Create a local kind cluster and deploy MicroMart to it
	./scripts/kind-up.sh

kind-down: ## Delete the local kind cluster
	kind delete cluster --name micromart

k8s-forward: ## Expose the Gateway on http://localhost:8080 (run in a second terminal)
	./scripts/port-forward-gateway.sh

k8s-test: ## Run the end-to-end test through the Kubernetes Gateway
	pip install -q -r tests/e2e/requirements.txt
	GATEWAY_URL=http://localhost:8080 pytest tests/e2e -v
