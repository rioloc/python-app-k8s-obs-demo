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

The bug has existed since branch 01: the connection registry holds up to 7
connections per Pod and never releases them. At 3 replicas everything looks
healthy — it only bites when scaling up.

```bash
# still on 02-observability, traffic generator running (3 replicas: stable)
# Scale ONE replica at a time past 3: each Pod fills its registry (7
# connections) with traffic, and ~29 slots are usable. 4 x 7 = 28 fits;
# scaling several Pods at once would spread the remaining slots thin and
# break ALL the new Pods instead of just the last one.
kubectl scale deployment python-app --replicas=4 -n demo
kubectl rollout status deployment/python-app -n demo && sleep 10   # 4th Pod fills its 7
kubectl scale deployment python-app --replicas=5 -n demo
kubectl rollout status deployment/python-app -n demo   # completes: readyz is minimal
kubectl get pods -n demo                               # 5/5 Ready — but...
kubectl run curl -n demo --rm -i --restart=Never --image=curlimages/curl:8.11.1 -- \
  sh -c 'for i in $(seq 1 10); do curl -s -o /dev/null -w "%{http_code} " http://python-app.demo.svc.cluster.local:8000/orders; done; echo'
# ~20% of requests return 500: they hit the 5th Pod, which cannot open
# connections (4 x 7 = 28 of the ~29 usable slots are taken by the old Pods)
```

Confirm in PostgreSQL (the money shot):

```bash
kubectl exec -n storage deploy/postgres -- psql -U orders -d orders \
  -c "SELECT count(*) AS total, max_connections FROM pg_stat_activity, LATERAL (SELECT setting::int AS max_connections FROM pg_settings WHERE name='max_connections') s GROUP BY max_connections"
# ~32 connections, max 35 (32 usable after the superuser reserve)
```

In Grafana: *Open database connections* plateaus at 35, *Database connection
errors* starts counting on the new Pod, and the HTTP 5xx error rate jumps —
`PythonAppHighErrorRate` fires. Probes stay green: the failure only affects
business requests on the new replica.

Diagnose in Loki (`Explore`):

```logql
{namespace="demo", app="python-app"} | json | level = "error"
```

→ structured `database_connection_error` events with
`FATAL: sorry, too many clients already`.

The fix is a psycopg context manager (connections always closed):

```bash
git checkout 03-fix
git diff 02-observability -- app/main.py        # the context-manager fix
make build                                     # carmelor/python-ct-app:03-fix
make push
make deploy
kubectl rollout status deployment/python-app -n demo
```

After the rollout the old Pods (and their registry connections) disappear:
*Open database connections* stays near zero, the 5xx rate drops and the
alert resolves once the 1m rate window drains (~60-90s) plus `for: 30s`.
Note for the audience: the bug was invisible on branch 01 — without metrics
and logs, connection exhaustion surfaces only as unexplained user-facing
errors.

## Timing

Intro 1' → part 1 14' → part 2 6' → part 3 5' → takeaways 1' → buffer 3'.
