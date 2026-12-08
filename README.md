# Kauaʻi Holiday Lights

A public, no-login map of holiday light displays on Kauaʻi at `kauaiholidaylights.com`, provided by
360 Balanced Living. Static frontend + CloudFront + API Gateway HTTP API + Python Lambdas + DynamoDB + S3,
deployed with CloudFormation. Photos are screened by Claude through Workload Identity Federation (no API
key).

The plan, and the source of truth for every decision, is [docs/PLAN.md](docs/PLAN.md). Project rules for
contributors and agents are in [AGENTS.md](AGENTS.md).

## Layout

```
frontend/   Static site: index.html, css/, js/ (ES modules, no build step), tests/ (node:test)
backend/    The api, photo-processor and geocode-refresh Lambdas (holiday_lights/), the owner CLI
            (scripts/moderate.py), tests; requirements-layer.txt is the processor's Pillow layer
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

After the deploy that adds the geocode-refresh job (M2), run it once by hand; see `infra/README.md`. A
stage's first photos deploy (M3) runs screening in `manual` mode; `infra/README.md` says how to switch it
to Claude.

## Moderation

Reports arrive by email. Commands use the current season unless `--season <yyyy>` is given.

```bash
scripts/moderate --stage prod reports                  # open reports, with IDs and reporter hashes
scripts/moderate --stage prod resolve <reportId>       # mark one dealt with
scripts/moderate --stage prod show <placeId>           # a display, its notes and photos, with author hashes
scripts/moderate --stage prod hide display <placeId>   # or unhide; for a note: hide note <placeId> <noteId>
scripts/moderate --stage prod photos                   # waiting for review: 1-hour view links, approve/reject lines
scripts/moderate --stage prod approve <placeId> <photoId> [--caption "…"]   # publish (re-encoded)
scripts/moderate --stage prod reject <placeId> <photoId>
scripts/moderate --stage prod delete note <placeId> <noteId>   # asks first; --yes to skip
scripts/moderate --stage prod delete photo <placeId> <photoId> # files too; clears CloudFront's copies
scripts/moderate --stage prod delete display <placeId>         # with all its notes and photos
scripts/moderate --stage prod block <clientHash> --reason "spam notes"   # refuse its writes
scripts/moderate --stage prod blocks                   # list; unblock <clientHash> to undo
```
