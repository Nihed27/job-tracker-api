# Job Tracker API

![CI/CD](https://github.com/Nihed27/job-tracker-api/actions/workflows/ci-cd.yml/badge.svg)

A small REST API to follow internship (PFE) applications: company, position and status.
It is the support for an end-to-end DevOps project: tests, CI/CD, containers, Kubernetes, observability and security scans.

## Architecture

```mermaid
flowchart LR
  U[User] --> S[Service / port]
  S --> A1[API replica 1]
  S --> A2[API replica 2]
  A1 --> R[(Redis)]
  A2 --> R
  P[Prometheus] -- scrapes /metrics --> A1
  G[Grafana] --> P
  A1 -- OTLP traces --> J[Jaeger]
```

The API keeps no data in memory, so several replicas can run at the same time.
Kubernetes runs the API (2 replicas) and Redis. Docker Compose runs one API with Redis, Prometheus, Grafana and Jaeger.

## Run everything with Docker Compose

Requirement: Docker.

```bash
docker compose up --build -d
```

| Service | URL |
| --- | --- |
| API (Swagger) | http://localhost:8000/docs |
| Metrics | http://localhost:8000/metrics |
| Prometheus | http://localhost:9090 |
| Grafana | http://localhost:3000/d/job-tracker |
| Jaeger | http://localhost:16686 |

Stop it with `docker compose down` (add `-v` to also delete the data).

## Run the API without Docker

Requirements: Python 3.13 and a Redis server on port 6379 (for example `docker run -d -p 6379:6379 redis:8-alpine`).

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Tests and checks (no Redis needed): `pytest --cov=app`, `ruff check .`, `bandit -r app`

## API

| Method | Path | Description |
| --- | --- | --- |
| POST | `/applications` | Create an application |
| GET | `/applications?status=sent` | List, with an optional filter |
| GET | `/applications/{id}` | Read one |
| PATCH | `/applications/{id}` | Change the status |
| DELETE | `/applications/{id}` | Delete |
| GET | `/stats` | Number of applications per status |
| GET | `/health`, `/ready`, `/metrics` | Probes and metrics |

Statuses: `draft`, `sent`, `interview`, `accepted`, `rejected`.

```bash
curl -X POST http://localhost:8000/applications \
  -H "Content-Type: application/json" \
  -d '{"company": "Example Corp", "position": "DevOps intern", "status": "sent"}'

curl -X PATCH http://localhost:8000/applications/1 \
  -H "Content-Type: application/json" -d '{"status": "interview"}'

curl http://localhost:8000/stats
```

On Windows PowerShell, `curl` is another command. Use the Swagger page (`/docs`) or:

```powershell
Invoke-RestMethod -Method Post http://localhost:8000/applications -ContentType "application/json" -Body '{"company": "Example Corp", "position": "DevOps intern", "status": "sent"}'
Invoke-RestMethod -Method Patch http://localhost:8000/applications/1 -ContentType "application/json" -Body '{"status": "interview"}'
Invoke-RestMethod http://localhost:8000/stats
```

## Docker image

```bash
docker pull ghcr.io/nihed27/job-tracker-api:latest
```

The image needs a Redis server, given by the `REDIS_URL` variable.

## Deploy on Kubernetes (kind)

Requirements: Docker, kind, kubectl.

```bash
kind create cluster --name devops --config k8s/kind-config.yaml
docker build -t job-tracker-api:local .
kind load docker-image job-tracker-api:local --name devops
kubectl apply -f k8s/manifests
kubectl -n job-tracker rollout status deployment/api
```

The API is then available on http://localhost:18080/docs. Delete the cluster with `kind delete cluster --name devops`.

## CI/CD pipeline

```mermaid
flowchart LR
  T[Lint and test] --> B[Build image]
  S[SAST: Bandit, Gitleaks] --> B
  B --> D[Deploy to kind + smoke test + DAST: ZAP]
  D -->|main only| P[Publish image on GHCR]
```

The tests must cover at least 90% of the code. The image is built once: the one that is tested is the one that is published.
The kind cluster of the pipeline is temporary and is deleted with the runner.

## Security

| Tool | Type | What it checks | Blocks the pipeline |
| --- | --- | --- | --- |
| Bandit | SAST | Python code | On any finding |
| Gitleaks | SAST | Secrets in the whole Git history | On any secret |
| OWASP ZAP | DAST | The API deployed on kind | On failures only, warnings must be read in the report |

The reports are attached to each pipeline run (`sast-report` and `dast-report`).
The container runs without root, with a read-only file system and no Linux capability on Kubernetes.

## Observability

- **Metrics**: `http_requests_total` (counter) and `http_request_duration_seconds` (histogram).
- **Logs**: one JSON line per request, with the `trace_id`.
- **Traces**: OpenTelemetry, one span per request and one per Redis command. The `X-Trace-Id` response header gives the ID to search in Jaeger.
- **Alerts**: `HighErrorRate` (more than 5% of 5xx) and `ApiDown`, visible in Prometheus.

## Known limits

No authentication, Redis has a single replica, and Prometheus, Grafana and Jaeger run only with Docker Compose. This is a learning project, not a production service.
