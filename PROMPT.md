# Agent prompt — Deploy Python App in Kubernetes

## Mission

Implement a complete, reproducible Git repository for a 30-minute technical meetup talk titled **Deploy Python App in Kubernetes**. The talk is developer-oriented, mostly live demonstration, with minimal slides. All repository documentation, source comments and identifiers should be in English.

Build the repository, not just a proposal or a collection of snippets. Work in the current repository, inspect existing files first, preserve unrelated work, and do not push to a remote unless explicitly authorized. Create real Git commits and branches if the environment permits; report any limitation instead of claiming success.

## 1. Git history and branches

Create three cumulative branches in this exact order:

```text
01-basic
    └── 02-observability
            └── 03-failure
```

- `01-basic`: working FastAPI application, Dockerfile, Kubernetes manifests, kind configuration and complete monitoring infrastructure configuration (but no custom application instrumentation).
- `02-observability`: branch from the final commit of `01-basic`. Add structured logging, Prometheus metrics, ServiceMonitor and PrometheusRule.
- `03-failure`: branch from the final commit of `02-observability`. Introduce a small, realistic application bug while preserving the existing instrumentation.

Use image tags `python-app:v1`, `python-app:v2`, and `python-app:v3` respectively. Keep the same Kubernetes Deployment, Service, labels and namespace across versions. The rollback from v3 must restore v2. Keep the infrastructure unchanged across all three branches. Do not squash away the branch boundaries. Verify ancestry with `git merge-base --is-ancestor` and document the diffs.

## 2. Suggested repository layout

```text
.
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── logging_config.py       # added in 02
│   └── metrics.py              # added in 02
├── tests/
├── infra/
│   ├── kind/
│   │   └── cluster.yaml
│   └── monitoring/
│       ├── prometheus-stack-values.yaml
│       ├── loki-values.yaml
│       ├── fluent-bit-values.yaml
│       └── grafana/
│           └── dashboards/
│               └── python-app.json
├── manifests/
│   ├── namespace.yaml
│   ├── deployment.yaml
│   ├── service.yaml
│   ├── servicemonitor.yaml    # added in 02
│   └── prometheusrule.yaml    # added in 02
├── scripts/
│   └── traffic.sh
├── Dockerfile
├── .dockerignore
├── .gitignore
├── requirements.txt
├── Makefile
└── README.md
```

This layout is a guideline; keep it simple. The dashboard JSON may refer to the metric names planned for branch 02 even though they do not exist in branch 01. Document this explicitly.

## 3. Branch 01 — Containerization & Kubernetes Deployment

### Application

Implement a small stateless FastAPI service, simulating order processing. Prefer a deterministic in-memory example with no external database, credentials, or network dependencies. Suggested endpoints:

- `GET /`: return application information including hostname, useful for demonstrating multiple replicas.
- `GET /orders`: return a small sample of orders.
- `POST /orders`: simulate order processing, with simple validated input and an order identifier. This is the endpoint used for traffic generation and failure injection.
- `GET /healthz`: liveness endpoint.
- `GET /readyz`: readiness endpoint.

Keep the code readable on a projector and explain that the health checks are intentionally minimal for a stateless demo. Do not introduce structlog, prometheus_client or `/metrics` yet. Ordinary Uvicorn logs are acceptable.

### Docker

Use a small supported Python slim image, pinned Python version and reproducible dependency versions. Provide a clear Dockerfile with dependency installation, copying application code and Uvicorn startup on `0.0.0.0:8000`. Prefer a non-root runtime user if it does not obscure the example. Use one Uvicorn worker per Pod. Provide `.dockerignore` and local run instructions. No external registry is necessary: load local images into kind.

### kind

Provide `infra/kind/cluster.yaml` with one control-plane node and two worker nodes. Use a named cluster (e.g. `python-demo`) and a pinned compatible kind node image. Ensure commands use the intended Kubernetes context, not an arbitrary existing cluster. The cluster and monitoring stack must already be running before the presentation; only application deployment is live.

### Kubernetes manifests

Use plain YAML manifests for namespace `demo`, Deployment `python-app`, and a ClusterIP Service. Configure consistent selectors, a named HTTP port, reasonable resource requests/limits, liveness `/healthz`, readiness `/readyz`, and rolling updates. Start with one replica; scale to three live using `kubectl scale deployment python-app --replicas=3 -n demo`.

All application resources must be created through manifests (`kubectl apply`), not imperative `kubectl create` commands. Apply namespace first. Preserve CLI scaling on subsequent rollouts: preferably omit `spec.replicas` from the Deployment manifest from the beginning (default is one), or use an explicitly tested alternative that does not reset the replica count. Apply updated manifests for v2/v3 rather than relying solely on `kubectl set image`. Use distinct image tags and an appropriate pull policy for locally loaded images.

For showing traffic distribution, do not rely on `kubectl port-forward service/...` to load balance across Pods: it selects a backing Pod. Use a small in-cluster traffic client calling the Service DNS name, or a documented host-access mechanism that actually traverses the Service. Keep the traffic generator separate from the application and provide start/stop instructions. If it creates Kubernetes resources, use manifests. Provide a simple way to view hostname responses from multiple Pods.

## 4. Monitoring infrastructure — present in all branches

Install into namespace `monitoring` using three Helm charts:

1. `prometheus-community/kube-prometheus-stack`: Prometheus Operator, Prometheus, Alertmanager, Grafana, kube-state-metrics, node exporter and relevant CRDs.
2. Grafana Loki: simple single-binary deployment appropriate for a local kind cluster, with replication factor one and local storage. Avoid distributed/object-storage dependencies and production-scale defaults. Configure authentication/tenant handling consistently with Fluent Bit and Grafana. Use the supported official chart and repository for the chosen version.
3. Fluent Bit: DaemonSet (not a sidecar), one Pod per eligible node, collecting Kubernetes container logs from node files, parsing CRI, enriching with Kubernetes metadata, and forwarding to Loki using the native Loki output.

Pin all chart versions and verify compatibility with the chosen Kubernetes version. Consult the actual documentation/values schemas for those pinned versions; do not invent Helm values. Keep resource consumption reasonable for a laptop running three kind nodes. Disable irrelevant noisy default alerts or unavailable control-plane scrape targets where appropriate, without removing components needed for the demo. Avoid unnecessary operators, ingress controllers, cloud services, tracing, Terraform, Grafonnet and extra logging agents.

### Prometheus discovery and alerting

Configure Prometheus Operator selectors so the application ServiceMonitor and PrometheusRule in namespace `demo` are discovered. Prefer explicit matching labels and selectors over broad unrestricted discovery if practical. Ensure the named Service port matches ServiceMonitor configuration. Scrape individual Pod endpoints, not just the load-balanced Service address. Verify targets for all three replicas.

Use short but reasonable scrape/evaluation intervals (e.g. 5 seconds for the demo target and 5–10 seconds for rule evaluation) and a short alert `for` duration. Ensure Alertmanager actually receives firing alerts. No external email/Slack notification is required. Document expected detection and recovery delay, including the effect of rolling query windows.

### Fluent Bit and Loki

Collect stdout/stderr without changing application Pods or adding a log sidecar. Retain the structured JSON payload in a format queryable by LogQL `| json`. Verify actual emitted Loki labels and agree on stable low-cardinality labels such as `namespace`, `app` and optionally `pod`. Avoid request IDs, order IDs or exception messages as indexed Loki labels. Filter to demo logs if needed to reduce noise. Plain logs in branch 01 may also be collected; branch 02 adds structured logs, not the logging pipeline itself.

### Grafana

Provide one versioned, importable dashboard JSON at `infra/monitoring/grafana/dashboards/python-app.json`. **Import manually before the presentation.** Do not add a dashboard provisioning sidecar, ConfigMap generator or Kustomize for this dashboard. Disable chart dashboard sidecar/default dashboards if appropriate to keep the setup simple; do not break datasource configuration. Configure the Prometheus datasource via chart defaults or explicit values, and document manual addition of the Loki datasource if necessary. Use stable datasource UIDs or Grafana import inputs, and test that the JSON can be imported and its datasource references resolved.

Dashboard title: **Python Application Overview**. Include:

- Request rate (requests/second).
- HTTP 5xx error rate (percentage).
- Request latency p95 (clearly labeled units).
- Ready versus desired replicas (kube-state-metrics).
- Requests per Pod.
- Application logs from Loki, with an error-focused query or panel.

Use actual metric and label names produced by the application and scrape configuration. Exclude health checks and `/metrics` from business traffic panels. Handle idle/zero traffic without misleading values. Keep panels readable on a projector and choose a short default time range/refresh interval. Document import steps and example PromQL/LogQL queries.

## 5. Branch 02 — Application Observability

Keep API behavior unchanged. Introduce:

- `structlog`: configure JSONRenderer and useful processors (timestamp, log level, exception handling). Write structured logs to stdout. Include event, level, timestamp, request ID, method/route, status, duration, hostname and relevant order fields where appropriate. Avoid secrets and sensitive payloads. Ensure error logs include enough context to identify the failure in branch 03.
- `prometheus_client`: instrument request count, HTTP status and latency (Histogram); expose `/metrics` with the correct Prometheus content type. Use bounded route templates and status labels; never use order ID, request ID or raw unbounded URLs as metric labels. Ensure handled and unhandled errors are counted correctly. Exclude `/healthz`, `/readyz` and `/metrics` from business metrics, or clearly filter them in queries.
- Add `ServiceMonitor` and `PrometheusRule` manifests. Use a meaningful HTTP 5xx ratio alert (e.g. above 10% over a short window, with a minimum traffic guard). Ensure the healthy version does not fire the alert under normal demo traffic.
- Update the Deployment image tag to `v2`, leaving selectors and replica behavior unchanged.

Show a concise diff against `01-basic`; keep the implementation readable and avoid unnecessary frameworks or abstraction. Add tests for log format and metric exposition, including error paths where practical.

## 6. Branch 03 — Troubleshooting & Recovery

Introduce a tiny, realistic and deterministic regression in the business logic. For example, a payment or order validation regression that causes approximately 25% of requests to return HTTP 500 for a predictable subset of generated order IDs. Prefer deterministic input-based failure to random errors or reliance on an external service. The traffic script must reliably trigger the bug.

Requirements:

- Existing branch 02 instrumentation detects the issue without new metrics/logging infrastructure.
- Error logs expose the cause through structured fields or exception information.
- Pods remain Running and Ready; both health probes continue to succeed.
- Error rate is clearly visible on Grafana; Alertmanager receives the alert.
- Keep the functional diff from branch 02 to a few lines where practical; update image tag to `v3` and adapt tests/documentation to make the intentional regression explicit, rather than silently accepting unrelated failures.
- Verify `kubectl rollout undo deployment/python-app -n demo` restores v2 and preserves three replicas. Document waiting for rollout completion, the error-rate window to clear and alert resolution. Do not reapply the v3 manifest after rollback; explain that declarative source must be reconciled in a real GitOps workflow.

## 7. Makefile and documentation

Provide a simple Makefile with documented targets, e.g.:

```text
make cluster        # create the named kind cluster
make monitoring     # install three pinned Helm charts, wait for readiness
make build          # build branch-specific image tag
make load           # load image into kind
make deploy         # apply namespace and application manifests in correct order
make traffic        # start traffic (document foreground/background behavior)
make stop-traffic   # stop traffic safely
make test           # local tests
```

Add useful access/port-forward commands for Grafana, Prometheus and Alertmanager (port-forward is fine for these UIs). Ensure deployment waits for readiness, monitoring waits for CRDs/components, and scripts fail clearly on errors. Keep credentials local/demo-only; document retrieving chart-generated credentials. Avoid committing secrets. Any destructive cleanup target must be explicit, scoped to the named demo cluster, and never touch other clusters.

The README must include prerequisites (Docker, kind, kubectl, Helm, Git, Python and optional K9s), version compatibility, setup from a fresh clone, manual dashboard import, branch switching, commands for each stage, troubleshooting and cleanup. Explain how to prebuild/preload all three images before the event as a fallback. Document optional Git worktrees, but keep the primary workflow simple.

Include a concise presenter runbook (`DEMO.md` or README section) with exact commands in execution order and expected results. The cluster, monitoring stack, Grafana datasource and imported dashboard must be ready before the talk. No installation of monitoring components live. Namespace `demo` and app should not exist at the beginning of the demo.

## 8. Live presentation sequence (30 minutes)

| Section | Time | Demonstration |
|---|---:|---|
| Introduction | 1 min | Slides |
| Containerization & Kubernetes Deployment | 14 min | Branch 01: Python, Dockerfile/build/run, Kubernetes architecture (slides), kubectl/K9s cluster exploration, manifests, probe code, scaling via CLI |
| Application Observability | 6 min | Branch 02: diff, rollout, structured logs in Grafana/Loki, `/metrics`, ServiceMonitor and Grafana metrics |
| Troubleshooting & Recovery | 5 min | Branch 03: rollout, HTTP 500s, alert, LogQL diagnosis, rollback, recovery |
| Key Takeaways | 1 min | Slides |
| Buffer | 3 min | Demo delays |

Use explicit Docker and kubectl commands for the first deployment; use Makefile shortcuts for repetitive operations later. Do not implement autoscaling, tracing or extra features just for completeness. Optional self-healing demonstration only if time permits. Prefer a rehearsed, fast path over elaborate automation.

## 9. Acceptance criteria and validation

- All three real Git branches exist and ancestry is correct; infrastructure files are identical across them.
- Branch 01 runs locally and on kind, exposes health endpoints, and scales from one to three Ready Pods via CLI. No custom instrumentation exists yet.
- Branch 02 preserves all three replicas during rollout; logs are valid structured JSON, visible in Loki, and Prometheus scrapes all three Pod targets. Dashboard shows actual request, error, latency and replica data under traffic.
- Branch 03 produces the expected HTTP 500 ratio without failing health checks; Prometheus alert fires and is visible in Alertmanager; Loki logs identify the cause.
- Rollback restores v2, error rate returns to normal and alert resolves after the configured windows.
- Dashboard JSON is valid and manually importable; no custom dashboard sidecar is required.
- All manifests, chart versions and configurations are versioned. Fresh setup instructions are accurate. No hidden manual infrastructure steps except documented datasource/dashboard UI setup.
- Run available unit/integration tests, validate manifests and Helm templates, and, if Docker/kind are available, execute the end-to-end sequence. Do not claim a live test passed if it could not be run. Record failures, limitations and exact commands needed to reproduce verification.

## 10. Final agent response

Return a concise implementation summary, branch names and commit SHAs, repository structure, setup commands, live demo commands, test results and any remaining blockers. Keep the repository in a clearly documented branch (prefer `01-basic` for rehearsal start). Do not create slides: this task is the complete demo repository only.
