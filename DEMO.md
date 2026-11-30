# Presenter runbook — Deploy Python App in Kubernetes

Everything above the line is done **before** the talk (cluster, monitoring,
Grafana datasource, imported dashboard, images preloaded). At demo start,
namespace `demo` and the app must not exist:

```bash
kubectl delete namespace demo --ignore-not-found   # before the talk, if rehearsing
```

## 1. Containerization & Kubernetes deployment (~14 min, branch 01-basic)

```bash
git checkout 01-basic
cat Dockerfile                      # walk through: slim image, non-root, 1 worker
docker build -t carmelor/python-ct-app:01-basic .   # explicit Docker command for the first build
docker run --rm -p 8000:8000 carmelor/python-ct-app:01-basic &   # optional: run locally, curl /healthz
kubectl apply -f manifests/namespace.yaml      # explicit kubectl commands first
kubectl apply -f manifests/postgres.yaml       # PostgreSQL in namespace storage
kubectl rollout status deployment/postgres -n storage
kubectl create configmap python-app-migrations --from-file=migrations/ -n demo \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f manifests/service.yaml -f manifests/deployment.yaml
kubectl rollout status deployment/python-app -n demo
kubectl get pods -n demo -o wide    # or K9s: explore the cluster; note the
                                    # migrations sidecar in each python-app Pod
kubectl scale deployment python-app --replicas=3 -n demo
kubectl get pods -n demo -w         # watch new replicas become Ready
kubectl apply -f manifests/traffic.yaml          # reads every 3s, one order every 5s
kubectl logs -n demo deploy/traffic-generator --tail 10   # one created order per line
# pagination: kubectl run curl -n demo --rm -it --image=curlimages/curl:8.11.1 --restart=Never -- \
#   curl 'http://python-app.demo.svc.cluster.local:8000/orders?offset=40&limit=10'
```

## 2. Application observability (~6 min, branch 02-observability)

```bash
git checkout 02-observability
git diff 01-basic -- app/ manifests/          # show the concise diff
make build                                    # carmelor/python-ct-app:02-observability
make push
make deploy                                   # rolling update, all 3 replicas stay available
kubectl rollout status deployment/python-app -n demo
kubectl port-forward -n demo svc/python-app 8000:8000 &
curl localhost:8000/metrics                   # raw Prometheus exposition
```

In Grafana (dashboard "Python Application Overview"): request rate, p95
latency, requests per Pod. In Loki (`Explore`): `{namespace="demo"} | json`.

## 3. Troubleshooting & recovery (~5 min, branch 02 → 03-fix)

The problem is hidden at 3 replicas and has existed since branch 01: PgBouncer
was sized for the current replica count. Observability is what exposes it.

```bash
# still on 02-observability: scale up and watch it break
kubectl scale deployment python-app --replicas=5 -n demo
kubectl get pods -n demo            # all 5 Ready — the failure is sneakier
kubectl logs -n demo <new-pod> -c python-app | tail    # 500s: PoolTimeout
```

In Grafana (Python Application Overview): *Order creation error rate* climbs —
the two new Pods cannot open their connection pool, so every request they
serve fails. `PythonAppHighErrorRate` fires (~30-45s: rule evaluation every
5s + for: 30s + 1m rate window). Diagnose:

```bash
kubectl logs -n storage deploy/pgbouncer   # no more connections allowed (max_client_conn)
kubectl get deploy pgbouncer -n storage -o yaml | grep -A2 MAX_CLIENT_CONN   # 10
```

Each app Pod holds 2 pooled client connections; 5 Pods need 10+ slots and
`max_client_conn` is 10. The fix is one line of configuration:

```bash
git checkout 03-fix
git diff 02-observability -- manifests/pgbouncer.yaml   # max_client_conn 10 -> 100
make build                                               # carmelor/python-ct-app:03-fix
make push
make deploy
kubectl rollout status deployment/python-app -n demo    # 5/5 Ready, 500s gone
```

The 1-minute rate window needs ~60-90s to drain; the alert resolves after
that plus the `for` period. Note for the audience: the bug was invisible on
branch 01 — without metrics and alerts, the 5xx spike would only surface as
user complaints.

## Timing

Intro 1' → part 1 14' → part 2 6' → part 3 5' → takeaways 1' → buffer 3'.
