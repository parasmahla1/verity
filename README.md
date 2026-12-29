# Verity

**Answers you can verify.**

Verity is a document intelligence platform in development for researchers and teams working with shared collections. It aims to help them ask questions, compare sources, and trace each answer back to the source evidence.

A fluent answer can still omit conflicting evidence or cite a passage that fails to support its claim. Verity's planned retrieval and evaluation pipeline will make it possible to measure those failures and abstain explicitly when the evidence is insufficient.

## Current status

| Available now | Planned |
| --- | --- |
| Next.js homepage with a live FastAPI connectivity indicator | Authenticated workspaces, tenant isolation, and role-based access |
| Versioned API, OpenAPI docs, request IDs, and dependency readiness checks | Asynchronous ingestion, structure-aware chunking, and embeddings |
| PostgreSQL with a pgvector migration, Redis, and a private MinIO bucket | Hybrid retrieval, Reciprocal Rank Fusion, and cross-encoder reranking |
| Celery diagnostic task, backend tests, frontend validation, and CI | Cross-document comparison, claim-level grounding, precise citations, PDF highlighting, and abstention |
| Compose startup and infrastructure smoke checks | Retrieval observability, latency measurements, and RAG benchmarks |

## Architecture and stack

Verity uses a modular FastAPI monolith and a separately running Celery worker that shares the backend package and dependencies. Next.js uses server-side HTTP calls to reach the API. PostgreSQL stores durable application state, Redis serves as the Celery broker and diagnostic result store, and MinIO provides local S3-compatible storage.

| Area | Stack |
| --- | --- |
| Web | Next.js App Router, React, strict TypeScript, Tailwind CSS, shadcn/ui, pnpm |
| API | Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, Psycopg, Alembic, uv |
| Infrastructure | PostgreSQL with pgvector, Redis, Celery, MinIO, Docker Compose |
| Validation | Pytest, Ruff, ESLint, Prettier, TypeScript, GitHub Actions |

- [apps/web](apps/web) contains the homepage, UI components, and typed server-side JSON client.
- [backend](backend) contains the API, configuration, persistence, storage integration, worker, Alembic migrations, and Python tests.
- [infrastructure/docker](infrastructure/docker) contains the MinIO build and Compose smoke test.
- [docs/architecture.md](docs/architecture.md) records service responsibilities and planned data flows.
- [evaluation/README.md](evaluation/README.md) describes candidate experiments and metrics.
- [.github/workflows/ci.yml](.github/workflows/ci.yml) runs locked backend and frontend validation.

## Run locally

Install Docker Engine or Docker Desktop with Compose v2.31 or newer, and GNU Make. The full stack builds with Docker and uses development-only credentials from the example environment file. The first run downloads images and builds the pinned MinIO community release from upstream source.

```bash
make setup
make dev
make migrate
```

| Service | Host URL |
| --- | --- |
| Web | http://localhost:3000 |
| API docs | http://localhost:8000/docs |
| Liveness | http://localhost:8000/api/v1/health/live |
| Readiness | http://localhost:8000/api/v1/health/ready |
| PostgreSQL | 127.0.0.1:5432 |
| Redis | 127.0.0.1:6379 |
| MinIO API and console | http://localhost:9000 and http://localhost:9001 |

The ports bind to loopback. MinIO's console uses the local credentials in `.env`. Compose waits for the stateful services and bucket initializer before checking API readiness. API and web source changes reload in development. Run `docker compose restart worker` after Python task changes.

Run `make migrate` after startup and after adding a migration. The command applies Alembic migrations using the running API container's configuration. Readiness checks connectivity and bucket access. The smoke test also queries pgvector and checks the MinIO bucket policy.

## Environment configuration

`make setup` copies [.env.example](.env.example) to `.env` when the file is absent. The example documents ports, application metadata, CORS origins, logging, database pooling, Celery limits, and S3 settings. Edit the file before starting services if a published port conflicts. Add the corresponding frontend origins to `CORS_ALLOWED_ORIGINS` when using browser requests from a different port.

Compose injects service DNS names and allowlisted environment settings into containers. The native API and worker read root `.env` and accept process environment overrides. Use URL-safe PostgreSQL credentials for the default DSN interpolation. The browser receives the backend status text. Next.js reads `VERITY_API_BASE_URL` on the server, using `http://backend:8000` in Compose and `http://127.0.0.1:8000` for a standalone web process.

When connecting the backend to AWS S3, provide the region and bucket and omit the custom endpoint. Omit both explicit S3 keys to use the AWS SDK credential chain. Provision the bucket separately and grant the runtime identity access to it.

## Run the applications independently

Install Python 3.12, uv 0.14, and Node.js 24. Enable pnpm through Corepack with `corepack enable pnpm`, or install the version pinned in `package.json` with `npm install --global pnpm@10.34.10`. Run `make setup` and `make install`. For a native API and worker with Compose-managed infrastructure, start only their dependencies.

```bash
docker compose up -d --build --wait postgres redis minio
docker compose run --rm --build --no-deps bucket-init
cd backend
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:create_app --factory --reload --port 8000 --no-access-log
```

Run these commands from separate shells in `backend` to start the worker and verify it.

```bash
uv run --locked celery -A app.workers.celery_app:celery_app worker --loglevel=INFO
uv run --locked python -m app.workers.diagnostic
```

Start the web app independently from the repository root. Set `VERITY_API_BASE_URL` in the command environment or `apps/web/.env.local` if the backend uses a different address.

```bash
pnpm --filter @verity/web dev
```

## Commands and testing

| Command | Purpose |
| --- | --- |
| `make setup` | Create the local environment file if needed |
| `make install` | Install locked host dependencies for both applications |
| `make dev` | Build and start the Compose stack, then wait for health checks |
| `make down` | Stop and remove the Compose services |
| `make logs` | Follow service logs |
| `make migrate` | Run Alembic upgrades inside the API container |
| `make worker-check` | Enqueue the diagnostic and verify its result |
| `make smoke` | Start the stack, apply migrations, and check live services and web-to-API connectivity |
| `make test` | Run Pytest, TypeScript validation, and a production Next.js build |
| `make lint` | Run Ruff, ESLint, and formatting checks |
| `make format` | Apply Ruff fixes and format Python and web sources |

`make lint` and `make test` run with the locked host dependencies. Backend unit tests replace infrastructure probes, so those commands can run without Compose. The smoke test requires Docker and leaves the stack running for inspection.

**Destructive local reset.** From the repository root, `docker compose down --volumes` deletes the local PostgreSQL and MinIO data. After a deliberate reset, use `make dev` and `make migrate` to initialize a fresh environment.
