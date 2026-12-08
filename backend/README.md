# Backend

The `api` Lambda (Python 3.13, arm64) behind the HTTP API, and the owner's moderation CLI. Design: PLAN §6,
§7 and §12.

- `holiday_lights/handlers/api.py`: the Lambda entry point. It builds the shared context once per container
  and hands each event to `router.py`.
- `holiday_lights/router.py`: correlation ID, the entry/exit log pair, the `X-Origin-Verify` check, routing
  and error mapping.
- `holiday_lights/routes/`: one module per resource (health, displays, geocode, reports).
- The other modules each do one job (config, validation, store, rate limits, Google client, secrets, alerts);
  see the layout in PLAN §7.1.
- `scripts/moderate.py`: the owner CLI, run through `scripts/moderate` at the repository root.

## Working on it

```bash
scripts/setup-dev   # once: backend/.venv with requirements-dev.txt
scripts/check       # everything, or just the backend:
cd backend && .venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/python -m pytest
```

Tests run against moto (DynamoDB, Secrets Manager, SNS) and a fake geocoder; they never call AWS or Google.

## Dependencies

`requirements.in` (runtime) and `requirements-dev.in` (tools) are the inputs; `scripts/lock-deps` compiles
the exact pins in `requirements.txt` and `requirements-dev.txt`. Only `requirements.txt` goes into the
Lambda zip (`scripts/package`), together with a copy of `shared/settings.json`.
