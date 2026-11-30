SHELL := /bin/bash
KIND_CLUSTER := python-demo
KIND_NODE_IMAGE := kindest/node:v1.34.0
K8S_VERSION := v1.34
NAMESPACE := demo
# Image tag follows the current branch's deployment manifest (v1/v2/v3).
TAG ?= $(shell sed -n 's/.*image: python-app:\(.*\)/\1/p' manifests/deployment.yaml)

HELM_REPO_INDEX := prometheus-community grafana fluent
PROM_STACK_VERSION := 94.2.2
LOKI_VERSION := 7.7.0
FLUENT_BIT_VERSION := 0.58.4

.PHONY: help cluster monitoring build load deploy traffic stop-traffic test \
        grafana prometheus alertmanager rollback verify-branch clean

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
	kubectl wait --for=condition=Available deployment --all -n monitoring --timeout=600s

build: ## Build the image for the current branch tag ($(TAG))
	docker build -t python-app:$(TAG) .

load: ## Load the current image into kind
	kind load docker-image python-app:$(TAG) --name $(KIND_CLUSTER)

deploy: ## Apply namespace and application manifests (namespace first)
	kubectl apply -f manifests/namespace.yaml
	kubectl apply -f manifests/service.yaml -f manifests/deployment.yaml -f manifests/servicemonitor.yaml -f manifests/prometheusrule.yaml
	kubectl rollout status deployment/python-app -n $(NAMESPACE) --timeout=180s

traffic: ## Start the in-cluster traffic generator
	kubectl apply -f manifests/traffic.yaml
	kubectl rollout status deployment/traffic-generator -n $(NAMESPACE) --timeout=120s

stop-traffic: ## Stop the traffic generator
	kubectl delete -f manifests/traffic.yaml --ignore-not-found

test: ## Run local tests
	python3 -m pytest tests/ -q

grafana: ## Port-forward Grafana UI (admin password: see README)
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-grafana 3000:80

prometheus: ## Port-forward Prometheus UI
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-prometheus 9090:9090

alertmanager: ## Port-forward Alertmanager UI
	kubectl port-forward -n monitoring svc/kube-prometheus-stack-alertmanager 9093:9093

rollback: ## Roll back the application Deployment to the previous revision
	kubectl rollout undo deployment/python-app -n $(NAMESPACE)
	kubectl rollout status deployment/python-app -n $(NAMESPACE) --timeout=180s

verify-branch: ## Verify current branch ancestry and infra identity vs 01-basic
	git merge-base --is-ancestor 01-basic HEAD && echo "OK: 01-basic is an ancestor"
	git diff --stat 01-basic HEAD -- infra/

clean: ## Delete the demo cluster (scoped to $(KIND_CLUSTER) only!)
	kind delete cluster --name $(KIND_CLUSTER)
