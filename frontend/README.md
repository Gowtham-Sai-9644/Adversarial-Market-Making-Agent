# Frontend Dashboard

The live telemetry and replay UI is served directly as a zero-build static SPA from `src/api/static/index.html` via FastAPI (`src/api/app.py`).
No Node/npm build step is required, ensuring strict dependency pinning and deterministic container builds.
