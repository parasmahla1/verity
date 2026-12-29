# Engineering instructions

- Inspect the existing implementation before changing it. Preserve established architecture unless a justified improvement is needed.
- Keep implementations modular and readable. Use existing code where it fits and avoid unnecessary dependencies and abstractions.
- Implement core retrieval and evaluation logic directly. Keep orchestration frameworks at the integration boundary.
- Treat uploaded documents and extracted content as untrusted. Enforce tenant isolation on all workspace operations, including queries and worker jobs.
- Keep secrets and API credentials out of source control. Report test outcomes and experimental results accurately.
- Write tests alongside new functionality. Apply schema changes through Alembic migrations.
- Update documentation when behavior or setup changes. Run applicable validation before handing off work.
- Stay within scope. Never silently remove functionality to resolve a failing test.
- Create Git commits only when explicitly requested.
