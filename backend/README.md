# Backend

The `api` Lambda (Python 3.13, arm64) behind the HTTP API, the daily `geocode-refresh` Lambda, and the
owner's moderation CLI. Design: PLAN §6, §7 and §12.

- `holiday_lights/handlers/`: the Lambda entry points. Each builds its shared context once per container
  (`context.py`). `api.py` hands each event to `router.py`; `geocode_refresh.py` runs `refresh.py`.
- `holiday_lights/router.py`: correlation ID, the entry/exit log pair, the `X-Origin-Verify` check, routing
  and error mapping.
- `holiday_lights/routes/`: one module per resource (health, displays, geocode, reports), plus `shapes.py`
  for the JSON forms they share.
- `holiday_lights/refresh.py`: the geocode-refresh job (PLAN §7.3).
- The other modules each do one job (config, validation, store, block list and rate limits, Google client,
  secrets, alerts, logging and metrics); see the layout in PLAN §7.1.
- `scripts/moderate.py`: the owner CLI, run through `scripts/moderate` at the repository root;
  `scripts/moderate_listing.py` formats what it prints about displays, notes and photos.

## Working on it

```bash
scripts/setup-dev   # once: backend/.venv with requirements-dev.txt
scripts/check       # everything, or just the backend:
cd backend && .venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/python -m pytest
```

Tests run against moto (DynamoDB, Secrets Manager, SNS, SQS) and a fake geocoder; they never call AWS or
Google. `tests/test_infra.py` checks that `infra/stack.yaml` and the code name the same routes, alarm metrics
and handlers.

## Dependencies

`requirements.in` (runtime) and `requirements-dev.in` (tools) are the inputs; `scripts/lock-deps` compiles
the exact pins in `requirements.txt` and `requirements-dev.txt`. Only `requirements.txt` goes into the
Lambda zip (`scripts/package`), together with a copy of `shared/settings.json`.
