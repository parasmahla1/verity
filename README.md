# Verity

**Answers you can verify.**

Verity is a document intelligence platform for researchers and teams working with shared collections. Its goal is to help them ask questions, compare sources, and trace answers back to supporting evidence.

A fluent answer can still omit conflicting evidence or cite a passage that fails to support its claim. Verity's design emphasizes measuring those failures and abstaining when the evidence is insufficient.

## Architecture and stack

Verity uses a modular FastAPI monolith and a separately running Celery worker that shares the backend package and dependencies. Next.js uses server-side HTTP calls to reach the API. PostgreSQL stores durable application state, Redis serves as the Celery broker and diagnostic result store, and MinIO provides local S3-compatible storage.

| Area | Stack |
| --- | --- |
| Web | Next.js App Router, React, strict TypeScript, Tailwind CSS, shadcn/ui, Clerk, TanStack Query, pnpm |
| API | Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, Psycopg, Alembic, uv |
| Infrastructure | PostgreSQL with pgvector, Redis, Celery, MinIO, Docker Compose |
| Validation | Pytest, Ruff, ESLint, Prettier, TypeScript, GitHub Actions |

- [apps/web](apps/web) contains the homepage, Clerk account screens, workspace dashboard, member and invitation screens, and typed API client.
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

## Enable local authentication

1. Create a Clerk development application with email sign-in or sign-up and email verification enabled.
2. From the application's API keys page, copy its publishable key and a secret key into the ignored root `.env` as `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY`. Put the Clerk Frontend API HTTPS origin in `CLERK_ISSUER` using the same instance.
3. Set `VERITY_APP_URL` to the exact browser origin, typically `http://localhost:3000`. Use that origin in the browser. Add any other trusted session origins to `CLERK_AUTHORIZED_PARTIES` as a JSON array. Leave `CLERK_AUDIENCE` empty for standard Clerk sessions.
4. Run `make dev` and `make migrate`, then open `/sign-up` or `/sign-in`. After authentication, the dashboard lets you create or switch workspaces.

For standalone Next.js development, also put the Clerk publishable and secret keys and `VERITY_APP_URL` in ignored `apps/web/.env.local` or the web server process environment. The native API uses root `.env`. Keep the secret key in server configuration. Public health endpoints and the landing page are available when Clerk is unconfigured. [Clerk Next.js setup](https://clerk.com/docs/nextjs/getting-started/quickstart) · [Verity authorization and API reference](docs/authorization.md)

## Manage PDFs

After signing in, open a workspace's **Documents** page. Owners and editors can upload, rename, reprocess, or delete PDFs. Viewers can browse and download them and inspect processing status. Processing details show PDF parsing and provide a paginated chunk inspector. Workspaces must be cleared of document records before deletion. The default upload limit is 25 MiB. [Document API and storage lifecycle](docs/documents.md) · [Ingestion, parser setup, and recovery](docs/ingestion.md) · [Chunking and inspection](docs/chunking.md) · [Local embeddings and indexing](docs/embeddings.md) · [Semantic retrieval](docs/retrieval.md)

## Research with indexed documents

Select an inline citation to open the source PDF next to the conversation. The document library also offers a private PDF preview. [Citation localisation](docs/citations.md) · [PDF viewer](docs/pdf-viewer.md)

Run `make setup-embedding-model` and configure `GEMINI_API_KEY` in the ignored root `.env` for answer generation. Open **Research** in a workspace after documents finish indexing. **Search options** lets you choose semantic, keyword, hybrid, or hybrid plus reranking. The reranked profile uses the optional local model installed by `make setup-reranker-model`. Submitting a question sends selected excerpts to the configured Gemini provider. [Retrieval API](docs/retrieval.md) · [Hybrid search](docs/hybrid-retrieval.md) · [Local reranking](docs/reranking.md) · [Generation and data handling](docs/generation.md)

Install the optional verifier with `make setup-verifier-model`, then choose **Evidence verification** in **Search options**. Strict mode checks atomic claims locally, publishes supported assertions with citations, and abstains or qualifies the answer when evidence is insufficient or conflicting. [Grounding and model setup](docs/grounding-verification.md) · [Abstention policy](docs/abstention.md)

## Run the applications independently

Install Python 3.12, uv 0.14, and Node.js 24. Enable pnpm through Corepack with `corepack enable pnpm`, or install the version pinned in `package.json` with `npm install --global pnpm@10.34.10`. Run `make setup` and `make install`. For a native API and worker with Compose-managed infrastructure, start only their dependencies.

```bash
docker compose up -d --build --wait postgres redis minio
docker compose run --rm --build --no-deps bucket-init
cd backend
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:create_app --factory --reload --port 8000 --no-access-log
```

Run these commands from separate shells in `backend` to start the parsing worker, start the dispatcher, and verify worker connectivity. Use the local embedding guide to provision the model and start the dedicated worker. [Embedding setup](docs/embeddings.md)

```bash
uv run --locked celery -A app.workers.celery_app:celery_app worker -Q celery --loglevel=INFO
uv run --locked python -m app.services.ingestion.dispatch --watch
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
| `make test` | Run Pytest, frontend unit tests, TypeScript validation, and a production Next.js build |
| `make lint` | Run Ruff, ESLint, and formatting checks |
| `make format` | Apply Ruff fixes and format Python and web sources |

`make lint` and `make test` run with the locked host dependencies. Backend unit tests run with mocked provider and dependency responses. Set `VERITY_TEST_DATABASE_URL` to enable PostgreSQL integration tests. Use a dedicated test-only PostgreSQL instance with pgvector and a role that can create and drop the uniquely named test database. GitHub Actions provisions an isolated pgvector service for these tests.

```bash
VERITY_TEST_DATABASE_URL='postgresql+psycopg://verity_test:local-test-password@127.0.0.1:55432/verity_test' \
  uv run --project backend --locked pytest backend -m integration
pnpm --filter @verity/web test
```

The smoke test requires Docker and leaves the stack running for inspection. [Live Clerk verification checklist](docs/authorization.md#live-clerk-verification)

**Destructive local reset.** From the repository root, `docker compose down --volumes` deletes the local PostgreSQL and MinIO data. After a deliberate reset, use `make dev` and `make migrate` to initialize a fresh environment.
