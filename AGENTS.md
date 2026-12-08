# Holiday Lights — project rules

Kauaʻi Holiday Lights: a public, no-login map of holiday light displays at `kauaiholidaylights.com`,
provided by 360 Balanced Living. Static frontend + API Gateway HTTP API + Python Lambdas + DynamoDB + S3,
deployed with CloudFormation.

**The plan is the source of truth: [docs/PLAN.md](docs/PLAN.md).** Read it before changing anything.
Where this file and the owner's global rules (`~/.claude/AGENTS.md`) differ, the global rules win.

## Before writing code

- Follow **§12 Code Standards** (NumPy docstrings, type hints, no magic values, one job per module, block
  bodies on their own lines, no `print`/`console.log`).
- Follow **§11 Logging & Observability** for every handler (entry/exit logs with correlation ID and
  `duration_ms`, error logging with stack trace, key-operation logs, nothing secret in logs).
- Shared values (region, limits, season rule) live once in `shared/settings.json`; stage values in
  `infra/params/<stage>.json`. Don't copy them into code.
- Review every change against the `review-bps` checklist before it's considered done.

## Invariants that must not break

- **Google content (§8.3):** store place IDs only; coordinates carry `geocodedAt` and are refreshed within
  30 days; never store formatted addresses.
- **No secrets in the repo, templates, logs or test fixtures.** Keys live in Secrets Manager
  (`holiday-lights/<stage>/google`, `holiday-lights/<stage>/app`). `frontend/js/config.js` is generated and
  gitignored. Claude is reached through Workload Identity Federation; there is no Anthropic API key.
- **User text is never HTML:** render with `textContent` only.
- **The server resolves every location itself** from a place ID or text; never store client coordinates.
- **The API only answers requests that came through CloudFront** (`X-Origin-Verify`).
- **Web and media buckets stay separate**, so `deploy-web`'s `--delete` can never touch photos.

## Environment

- AWS profile `living` (`aws sso login --profile living`), region us-west-2; the CloudFront certificate is
  in us-east-1.
- Stages: `dev` (default CloudFront domain) and `prod` (`kauaiholidaylights.com`, `www` redirects).
- Deploys and pushes are run by the owner, never by an agent. Scripts print what to run.

## Layout

See [README.md](README.md) and PLAN.md §5.7 (frontend) and §7.1 (backend).
