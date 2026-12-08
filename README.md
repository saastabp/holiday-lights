# Kauaʻi Holiday Lights

A public, no-login map of holiday light displays on Kauaʻi at `kauaiholidaylights.com`, provided by
360 Balanced Living. Static frontend + CloudFront + API Gateway HTTP API + a Python Lambda + DynamoDB,
deployed with CloudFormation.

The plan, and the source of truth for every decision, is [docs/PLAN.md](docs/PLAN.md). Project rules for
contributors and agents are in [AGENTS.md](AGENTS.md).

## Layout

```
frontend/   Static site: index.html, css/, js/ (ES modules, no build step), tests/ (node:test)
backend/    The api Lambda (holiday_lights/), the owner CLI (scripts/moderate.py) and pytest tests
infra/      CloudFormation: artifacts.yaml, stack.yaml, params/<stage>.json
shared/     settings.json (region, limits, season rule) and test cases both test suites run
scripts/    setup-dev, check, package, deploy-infra, deploy-web, deploy, dev-config, smoke, moderate
docs/       PLAN.md
```

## First-time setup

```bash
scripts/setup-dev      # Python 3.13 venv in backend/.venv and Node tools; caches stay in .cache/
scripts/check          # ruff, mypy, pytest, cfn-lint, shellcheck, ESLint, tsc (checkJs), node --test
```

## Running the frontend locally

ES modules don't load from `file://`, so serve the folder over HTTP. `scripts/dev-config` writes the
gitignored `frontend/js/config.js` for the dev stack (API base, Maps browser key, Map ID, settings):

```bash
aws sso login --profile living
scripts/dev-config
python3 -m http.server 8000 --directory frontend
```

Then open <http://localhost:8000>. The dev API allows that origin through CORS.

## Deploying

Deploys are run by the owner, never by an agent or CI. Each step is safe to re-run.

```bash
aws sso login --profile living
scripts/deploy dev     # package → deploy-infra → deploy-web → smoke
scripts/deploy prod
```

Before the first deploy, set `alertEmail` in `infra/params/<stage>.json`, and confirm the SNS subscription
email that follows.

## Moderation

```bash
scripts/moderate --stage prod reports
scripts/moderate --stage prod hide display <placeId>
scripts/moderate --stage prod hide note <placeId> <noteId>
scripts/moderate --stage prod unhide display <placeId>
```
