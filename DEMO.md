# Presenter runbook — Deploy Python App in Kubernetes

Everything above the line is done **before** the talk (cluster, monitoring,
Grafana datasource, imported dashboard, images preloaded). At demo start,
namespace `demo` and the app must not exist:

```bash
make clean-app    # deletes demo + storage, keeps monitoring (before the talk, if rehearsing)
```

## 1. Containerization & Kubernetes deployment (~14 min, branch 01-basic)

```bash
git checkout 01-basic
cat Dockerfile                      # walk through: slim image, non-root, 1 worker
docker build -t carmelor/python-ct-app:01-basic .   # explicit Docker command for the first build
docker run --rm -p 8000:8000 carmelor/python-ct-app:01-basic &   # optional: run locally, curl /healthz
kubectl apply -f manifests/namespace.yaml      # explicit kubectl commands first
kubectl apply -f infra/postgres.yaml          # PostgreSQL in namespace storage
kubectl rollout status deployment/postgres -n storage
kubectl apply -f manifests/service.yaml -f manifests/deployment.yaml
kubectl rollout status deployment/python-app -n demo
kubectl get pods -n demo -o wide    # or K9s: explore the cluster; note the
                                    # migrations init container in each Pod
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

Leave the traffic generator running: the *Open database connections* panel
climbs to 7 per Pod, then plateaus — the registry reuses its connections.

## 3. Troubleshooting & recovery (~5 min, branch 02 → 03-fix)

The design limitation has existed since branch 01: the connection registry
holds up to 7 connections per Pod and never releases them. At 3-4 replicas
everything looks healthy — it only bites when scaling up. The traffic
generator (28 concurrent workers, ~45 req/s, 500 ms simulated query delay)
is calibrated so 4 replicas have headroom but the 5th Pod degrades.

```bash
# still on 02-observability, traffic generator running (4 replicas: stable)
# Scale ONE replica at a time past 3: each Pod fills its registry (7
# connections) with traffic, and ~32 slots are usable. 4 x 7 = 28 fits.
kubectl scale deployment python-app --replicas=4 -n demo
kubectl rollout status deployment/python-app -n demo && sleep 10   # 4th Pod fills its 7
kubectl scale deployment python-app --replicas=5 -n demo
kubectl rollout status deployment/python-app -n demo   # completes: probes stay green
kubectl get pods -n demo                               # 5/5 Ready — but...
kubectl run curl -n demo --rm -i --restart=Never --image=curlimages/curl:8.11.1 -- \
  sh -c 'for i in $(seq 1 10); do curl -s -o /dev/null -w "%{http_code} " http://python-app.demo.svc.cluster.local:8000/orders; done; echo'
# a fraction of requests return 503: they hit the 5th Pod, which only got
# ~4 of the 32 usable connections (4 x 7 = 28 are held by the old Pods),
# so its requests queue and time out after DB_ACQUIRE_TIMEOUT (1 s)
```

Partial degradation: the old Pods keep serving; only traffic landing on
the 5th Pod queues. Probes stay green — the failure surfaces as 503 on
business requests, where `PythonAppHighErrorRate` can see it.

Confirm in PostgreSQL (the money shot):

```bash
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SELECT count(*) AS total, max_connections FROM pg_stat_activity, LATERAL (SELECT setting::int AS max_connections FROM pg_settings WHERE name='max_connections') s GROUP BY max_connections"
# ~32 connections, max 35 (32 usable after the superuser reserve)
```

In Grafana: *Database connections* plateaus at ~32; *Requests waiting for a
connection* climbs on the new Pod; *Connection acquire latency p95* rises
towards the 1 s timeout; *Connection errors* (rejected creations) and
*acquire timeouts* start counting; the HTTP 5xx rate jumps on one Pod —
`PythonAppHighErrorRate` fires.

Diagnose in Loki (`Explore`):

```logql
{namespace="demo", app="python-app"} | json | level = "error" or level = "warning"
```

→ structured `database_connection_error` events with
`FATAL: sorry, too many clients already`, `connection_fallback` (the 5th
Pod reusing its few working connections), and `connection_acquire_timeout`
(requests that queued too long).

The fix: reuse idle connections before creating new ones, and a per-Pod
budget of 6 connections so any number of replicas fits the 32 usable slots
(5 x 6 = 30):

```bash
git checkout 03-fix
git diff 02-observability -- app/registry.py     # reuse-first + budget fix
make build                                     # carmelor/python-ct-app:03-fix
make push
make deploy
kubectl rollout status deployment/python-app -n demo
```

After the rollout the old Pods (and their 7-connection registries)
disappear; every Pod holds at most 6 connections (~30 total), nothing is
rejected, the waiting queue drains, the 503 rate drops and the alert
resolves once the 1m rate window drains (~60-90s) plus `for: 30s`.
Note for the audience: the bug was invisible on branch 01 — without metrics
and logs, connection exhaustion surfaces only as unexplained user-facing
errors.

## 4. Validate failure and recovery under load

Same workload, both phases (optional, if time allows):

```bash
# while degraded (02): ~1/5 of requests 503, the rest 200
kubectl run curl -n demo --rm -i --restart=Never --image=curlimages/curl:8.11.1 -- \
  sh -c 'ok=0; bad=0; for i in $(seq 1 50); do code=$(curl -s -o /dev/null -w "%{http_code}" http://python-app.demo.svc.cluster.local:8000/orders); [ "$code" = 200 ] && ok=$((ok+1)) || bad=$((bad+1)); done; echo "200=$ok 5xx=$bad"'
# after the 03-fix rollout: 50/50 return 200
```

## Timing

Intro 1' → part 1 14' → part 2 6' → part 3 6' → takeaways 1' → buffer 3'.
