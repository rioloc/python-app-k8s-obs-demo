SHELL := /bin/bash
KIND_CLUSTER := python-demo
KIND_NODE_IMAGE := kindest/node:v1.34.0
K8S_VERSION := v1.34
NAMESPACE := demo
# Image: public Docker Hub repository, one tag per branch (branch slashes
# become dashes: fix/connection-leak -> fix-connection-leak).
IMAGE := carmelor/python-ct-app
TAG ?= $(subst /,-,$(shell git branch --show-current))
# Prefer the local virtualenv when present, otherwise system python3.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

HELM_REPO_INDEX := prometheus-community grafana fluent
PROM_STACK_VERSION := 94.2.2
LOKI_VERSION := 7.7.0
FLUENT_BIT_VERSION := 0.58.4
PG_EXPORTER_VERSION := 8.3.0

.PHONY: help cluster monitoring build push deploy traffic slow-traffic stop-traffic stop-slow-traffic test \
        grafana prometheus alertmanager dashboards rollback verify-branch clean \
        high-traffic

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

cluster: ## Create the named kind cluster
	kind get clusters | grep -qx $(KIND_CLUSTER) && echo "cluster $(KIND_CLUSTER) already exists" || \
	  kind create cluster --config infra/kind/cluster.yaml --image $(KIND_NODE_IMAGE)
	kubectl config use-context kind-$(KIND_CLUSTER)

monitoring: ## Install the three pinned Helm charts into namespace monitoring
	helm repo update
	kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -
	helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
	  --version $(PROM_STACK_VERSION) -n monitoring -f infra/monitoring/prometheus-stack-values.yaml --wait
	helm upgrade --install loki grafana/loki \
	  --version $(LOKI_VERSION) -n monitoring -f infra/monitoring/loki-values.yaml --wait
	helm upgrade --install fluent-bit fluent/fluent-bit \
	  --version $(FLUENT_BIT_VERSION) -n monitoring -f infra/monitoring/fluent-bit-values.yaml --wait
	helm upgrade --install postgres-exporter prometheus-community/prometheus-postgres-exporter \
	  --version $(PG_EXPORTER_VERSION) -n monitoring -f infra/monitoring/postgres-exporter-values.yaml --wait
	kubectl wait --for=condition=Available deployment --all -n monitoring --timeout=600s

build: ## Build the image for the current branch ($(IMAGE):$(TAG))
	docker build -t $(IMAGE):$(TAG) .

push: ## Push the current image to Docker Hub
	docker push $(IMAGE):$(TAG)

deploy: ## Apply storage (PostgreSQL) and application manifests
	kubectl apply -f infra/postgres.yaml
	kubectl wait --for=condition=Available deployment/postgres -n storage --timeout=180s
	kubectl apply -f manifests/namespace.yaml
	# app-labeled manifests only (skips traffic.yaml)
	kubectl apply -f manifests/ -l app=python-app
	kubectl rollout status deployment/python-app -n $(NAMESPACE) --timeout=180s

stop-traffic: ## Stop the traffic generator
	kubectl delete -f manifests/traffic-generator/traffic-generator.yaml --ignore-not-found

stop-slow-traffic: stop-traffic ## Alias of stop-traffic

slow-traffic: stop-traffic ## Start the slow baseline traffic (2 users, think 10-15s, no failures)
	kubectl apply -f manifests/traffic-generator/traffic-generator.yaml
	kubectl patch cm traffic-generator-config -n $(NAMESPACE) -p '{"data":{"THINK_MIN":"10","THINK_MAX":"15"}}'
	kubectl scale deployment/traffic-generator -n $(NAMESPACE) --replicas=2
	kubectl rollout status deployment/traffic-generator -n $(NAMESPACE) --timeout=120s

traffic: stop-traffic ## Start the medium traffic (4 users, think 10-15s, no failures; 2x slow)
	kubectl apply -f manifests/traffic-generator/traffic-generator.yaml
	kubectl patch cm traffic-generator-config -n $(NAMESPACE) -p '{"data":{"THINK_MIN":"10","THINK_MAX":"15"}}'
	kubectl scale deployment/traffic-generator -n $(NAMESPACE) --replicas=4
	kubectl rollout status deployment/traffic-generator -n $(NAMESPACE) --timeout=120s

high-traffic: stop-traffic ## Start the fast traffic (2 users, think 0.5-1s, moderate intermittent 500s)
	kubectl apply -f manifests/traffic-generator/traffic-generator.yaml
	kubectl patch cm traffic-generator-config -n $(NAMESPACE) -p '{"data":{"THINK_MIN":"0.5","THINK_MAX":"1"}}'
	kubectl scale deployment/traffic-generator -n $(NAMESPACE) --replicas=2
	kubectl rollout status deployment/traffic-generator -n $(NAMESPACE) --timeout=120s


test: ## Run local tests (starts a disposable PostgreSQL container)
	docker rm -f python-app-test-pg >/dev/null 2>&1 || true
	docker run --rm -d --name python-app-test-pg -p 55432:5432 \
	  -e POSTGRES_USER=orders -e POSTGRES_PASSWORD=orders -e POSTGRES_DB=orders postgres:17.5-alpine
	sleep 4
	until docker exec python-app-test-pg pg_isready -U orders -d orders >/dev/null 2>&1; do sleep 1; done
	docker exec -i python-app-test-pg psql -U orders -d orders -v ON_ERROR_STOP=1 < migrations/001_init.sql >/dev/null
	PGHOST=localhost PGPORT=55432 PGDATABASE=orders PGUSER=orders PGPASSWORD=orders \
	  $(PYTHON) -m pytest tests/ -q; RC=$$?; docker rm -f python-app-test-pg >/dev/null; exit $$RC

grafana: ## Port-forward Grafana UI (admin password: see README)
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-grafana 3000:80

dashboards: ## Upload dashboards to Grafana API (assumes 'make grafana' is running on :3000)
	PASSWORD=$$(kubectl get secret -n monitoring kube-prometheus-stack-grafana -o jsonpath='{.data.admin-password}' | base64 -d); \
	for f in infra/monitoring/grafana/dashboards/*.json; do \
	  jq '{"dashboard": ., "overwrite": true}' "$$f" | \
	  curl -sS -u admin:"$$PASSWORD" -H 'Content-Type: application/json' \
	    -d @- http://localhost:3000/api/dashboards/db | jq -e '.id // .uid' && echo "uploaded: $$f"; \
	 done

prometheus: ## Port-forward Prometheus UI
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-prometheus 9090:9090

alertmanager: ## Port-forward Alertmanager UI
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-alertmanager 9093:9093

rollback: ## Roll back the application Deployment to the previous revision
	kubectl rollout undo deployment/python-app -n $(NAMESPACE)
	kubectl rollout status deployment/python-app -n $(NAMESPACE) --timeout=180s

verify-branch: ## Verify the fix branch differs from main only by the leak fix
	git diff --stat main HEAD
	git diff main HEAD -- app/

clean-app: ## Delete ONLY the demo and storage namespaces (app + DB; monitoring stays)
	kubectl delete namespace demo storage --ignore-not-found --wait
	echo "monitoring namespace untouched; run 'make deploy' to restart app + DB"

clean: ## Delete the demo cluster (scoped to $(KIND_CLUSTER) only!)
	kind delete cluster --name $(KIND_CLUSTER)
