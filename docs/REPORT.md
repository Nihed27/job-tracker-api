# DevOps Project Report: Job Tracker API

**Authors:** Emna Brahmi, Nihed Missar | **Course:** DevOps, Ecole Nationale d'Ingénieurs de Carthage, 2026–2027 | **Repository:** https://github.com/Nihed27/job-tracker-api | **Date:** 31 December 2026

## 1. Architecture

Job Tracker is a REST API written with FastAPI. It stores internship applications and their status. The data is in Redis, not in the API process, so the API is stateless and can run with several replicas.

The code has two modules: `main.py` for the routes and `telemetry.py` for logs, metrics and traces. FastAPI generates the OpenAPI documentation of the routes ([01](evidence/01-api-docs.png)).

## 2. Tools

| Need | Tool | Reason |
| --- | --- | --- |
| API | FastAPI | Short code, input validation, OpenAPI file used by the DAST scan |
| CI/CD | GitHub Actions | Integrated with pull requests |
| Containers | Docker, Compose | Same environment everywhere |
| Orchestration | Kubernetes with kind | Real cluster on a laptop and in the pipeline |
| Image registry | GitHub Container Registry | No extra secret to manage |

## 3. CI/CD

Each pull request runs lint, tests and SAST, then builds the image, deploys it to a temporary kind cluster, and runs a smoke test and a DAST scan. After a merge into `main`, the same image is published with two tags: `latest` and the commit SHA. The image is public on GitHub Container Registry and can be pulled without logging in: `docker pull ghcr.io/nihed27/job-tracker-api:latest`. Its page lists the tag `latest` on the last commit of `main` and one tag per commit ([13](evidence/13-docker-image-public.png)). The last run on `main` is green, with its five jobs and the `sast-report` and `dast-report` artifacts ([09](evidence/09-pipeline-green.png)). The work was split into 8 merged pull requests, each one approved by the other author ([10](evidence/10-pull-requests-reviews.png)).

## 4. Observability

- Metrics: request count and duration, collected by Prometheus and displayed in Grafana ([02](evidence/02-metrics.png), [03](evidence/03-grafana-dashboard.png)).
- Logs: JSON, one line per request, with a `trace_id` ([04](evidence/04-logs-json.png)).
- Traces: OpenTelemetry, displayed in Jaeger ([05](evidence/05-jaeger-trace.png)).

With normal traffic, the error rate was 0% and the response time was about 2.5 ms (p50) and 5 ms (p95, p99). The `trace_id` links a log line to its trace: the log line of `GET /stats` with the ID `b2176a99…` and the Jaeger trace with the same ID show the same request, with its Redis `HVALS` span.

We tested it by stopping Redis (`docker compose stop redis`) while traffic was running:

- **API:** `/stats` and `/ready` returned 503, while `/health` stayed at 200. The container is not restarted for nothing, it is only marked as not ready.
- **Logs:** `ERROR` lines `redis error` ("Error -5 connecting to redis:6379"), then the request line with `status: 503` and a duration of about 4,000 ms ([06c](evidence/06c-logs-redis-down.png)).
- **Grafana:** the 5xx error rate went from 0% to 100%. The traffic fell, and p95 and p99 rose to about 5 s ([06b](evidence/06b-grafana-redis-down.png)).
- **Alert:** `HighErrorRate` was `pending` after about 35 seconds, then `firing` one minute later (`for: 1m`), with "Current error rate: 100.0%" ([06a](evidence/06a-prometheus-alert-firing.png)).
- **Jaeger:** the trace of `GET /stats` shows a 503, a duration of 4.0 s and the `HVALS` span marked as an error ([06d](evidence/06d-jaeger-redis-down.png)).

After `docker compose start redis`, `/ready` answered again and the data was still there, thanks to the Redis volume.

## 5. Security

- Bandit (SAST) scans the Python code: no issue found in 147 lines of code ([11](evidence/11-bandit-report.png), [report](evidence/scans/bandit.html)).
- Gitleaks looks for secrets in the Git history: 19 commits scanned, no leak found ([11b](evidence/11b-sast-log.png)).
- OWASP ZAP (DAST) scans the deployed API: the first scan gave **119 PASS, 1 WARN, 0 FAIL** ([12a](evidence/12a-zap-before.png), [report](evidence/scans/zap-before.html)). The warning was "Cross-Origin-Resource-Policy Header Missing or Invalid" on 5 URLs. Without this header, another website can load the API responses in its own pages. The risk was low for a JSON API without cookies, but the fix was simple. We decided to add `Cross-Origin-Resource-Policy: same-origin` in the middleware, with a test on four paths, including a 404 page. The next scan gave **120 PASS, 0 WARN, 0 FAIL** ([12b](evidence/12b-zap-after.png), [report](evidence/scans/zap-after.html)).
- The ZAP version is fixed (2.17.1) instead of `stable`, so the results can be reproduced.
- The container runs without root. On Kubernetes, it also has a read-only file system and no Linux capability.

## 6. Kubernetes

The API has 2 replicas and uses a rolling update with `maxUnavailable: 0`, so the old pods stay until the new ones are ready. `/health` is the liveness probe. `/ready` also checks Redis: if Redis is down, the pod receives no traffic but is not restarted for nothing. Redis keeps its data on a persistent volume and has its own liveness probe.

On kind, `kubectl -n job-tracker get all` shows 2 API pods, 1 Redis pod and the services ([07](evidence/07-kubectl-get-all.png)). We deleted both API pods: Kubernetes created two new pods at once (`0/1` while the readiness probe waited for them), and both were `1/1` after 22 seconds. The data was still there, because it is in Redis ([08](evidence/08-k8s-self-healing.png)).

## 7. Lessons learned

- **Code review finds real bugs.** In the first API pull request, the review found a concurrency problem. `PATCH` read the application and then wrote it back, so a `DELETE` between the two steps made the deleted application come back. It was fixed with a Redis transaction (`WATCH`/`MULTI`), which starts again if the data changed, and a test that reproduces the case.
- **Test on another machine.** The kind configuration used port 8080. On one of our laptops, this port was already used by another program (an Oracle listener), so `kind create cluster` failed. We changed the port to 18080 in the kind configuration, the pipeline and the README. A configuration that works on one computer is not always portable.
- **A green pipeline is not enough.** With `-I`, ZAP warnings do not fail the pipeline, so we had to read the report. The missing header was fixed in a small pull request, and the next scan confirmed the result: 119 PASS / 1 WARN, then 120 PASS / 0 WARN.
- **What we would improve:** when Redis is down, each request waits about 4 seconds before it fails. We measured that this time comes from the DNS lookup of the name `redis`: once the container is stopped, the lookup alone takes 4.0 s before it fails ("No address associated with hostname"), so the 2-second Redis timeout does not apply and a shorter timeout would not help. The API should fail faster, for example by not calling Redis again for a few seconds after an error. We would also add Alertmanager, so that alerts send a notification instead of only showing in Prometheus, add authentication, and pin the GitHub Actions to a commit SHA.
