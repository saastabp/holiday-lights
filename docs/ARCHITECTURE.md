# Kauaʻi Holiday Lights — Architecture

How the pieces fit: a static frontend and a JSON API behind one CloudFront distribution, four Python
Lambdas, one DynamoDB table, two S3 buckets, and the outside services they call (Google Maps Platform and
the Claude API).

This is the map, not the rulebook. **[PLAN.md](PLAN.md) is the source of truth**, and each section below
links to the part of it that decides the details. Where this page and the templates or code disagree, the
templates and code are right.

Related: [PLAN.md](PLAN.md) · [README.md](../README.md) (setup, deploying, moderation) ·
[infra/README.md](../infra/README.md) (stack parameters, secrets, switching screening) ·
[diagrams/](diagrams/README.md).

**Contents:** [1. AWS resources](#1-aws-resources) · [2. Request paths](#2-request-paths) ·
[3. Components](#3-components) · [4. Trust boundaries](#4-trust-boundaries) ·
[5. Stages](#5-stages) · [6. Observability and cost](#6-observability-and-cost) ·
[7. Deploying and operating](#7-deploying-and-operating)

---

## 1. AWS resources

![AWS resources, prod](diagrams/system-overview.png)

Source: [`diagrams/system-overview.drawio`](diagrams/system-overview.drawio) ([SVG](diagrams/system-overview.svg)).
Solid edges are requests and data, dashed edges are async calls, schedules and credential reads, and red
dashed edges are failure paths.

## 2. Request paths

Everything the public touches comes through one CloudFront distribution, so the page, the photos and the
API share one origin, one certificate and one set of security headers (PLAN §4).

| Path | Route | Details |
|---|---|---|
| **View** | Browser → CloudFront → S3 web bucket; then `GET /api/displays` → API Gateway → `api` Lambda → DynamoDB. The list is cached 30 s at CloudFront. | PLAN §4, §6 |
| **Map** | The browser loads the Google Maps JavaScript API and Places Autocomplete directly, with a website-restricted browser key. | PLAN §5.2, §10.3 |
| **Add a display** | `POST /api/geocode`, then `POST /api/displays`. If the display carries a note, the `api` Lambda screens it with Claude first. It then looks up the place itself through the Geocoding API (server key), checks it is on Kauaʻi, removes duplicates and saves. | PLAN §5.3, §7.1, §7.5 |
| **Note** | `POST /api/displays/{placeId}/notes`. The `api` Lambda screens the note with Claude before anything is saved. An approved note is published, and a rejected one is refused with a message. A note Claude holds is saved hidden and emailed to the owner; one it can't screen (an error, a timeout or the daily cap) is saved hidden too. | PLAN §5.4, §7.5 |
| **Photo** | `POST /api/displays/{placeId}/photos` returns presigned POST targets. The browser uploads a JPEG straight to the media bucket's `uploads/`. The S3 event starts `photo-processor`, which re-encodes it, strips metadata, screens it with Claude and publishes it to `photos/` or holds it in `review/`. CloudFront serves `/photos/*`. | PLAN §5.5, §7.2 |
| **Report** | `POST /api/reports` saves the report and emails the owner through SNS. | PLAN §6, §7.1 |
| **Refresh** | EventBridge Scheduler runs `geocode-refresh` daily at 04:00 HST. It geocodes again any display whose coordinates are older than 25 days. | PLAN §7.3, §8.3 |

## 3. Components

| Component | Job | PLAN |
|---|---|---|
| CloudFront + CloudFront Function | One origin for the site, photos and API; security headers; `www` → apex redirect (prod) | §4, §10.2 |
| S3 web bucket | `frontend/` files, read through Origin Access Control only | §8.2, §9 |
| S3 media bucket | `uploads/` (short-lived), `review/` (held for the owner, expires), `photos/` (published) | §7.2, §8.2 |
| API Gateway HTTP API | Eight explicit routes with stage throttles; proxies to the `api` Lambda | §6 |
| Lambda `api` | Every route: validation, rate limits, geocoding, note screening with Claude (Haiku 5.5), presigning uploads, reports | §7.1, §7.5 |
| Lambda `photo-processor` | Pillow re-encode, Claude screening (Haiku 5.5), publish or hold | §7.2 |
| Lambda `geocode-refresh` | Daily coordinate refresh, so stored coordinates are never older than 30 days | §7.3 |
| Lambda `dashboard-widget` | The dashboard's "Recent new displays" custom widget: reads the table, returns HTML with links | §11 |
| DynamoDB table | Displays, notes, photos, reports, rate counters, blocks and the daily photo and note screening counts, in a single on-demand table with point-in-time recovery | §8.1 |
| Secrets Manager | `holiday-lights/<stage>/google` (server key) and `holiday-lights/<stage>/app` (`originVerify`, `ipHashSalt`) | §9, §10.4 |
| AWS STS | Signed identity tokens for the processor's and `api` roles (Workload Identity Federation to Anthropic) | §3.3, §7.2, §7.5, §9 |
| CloudWatch, SNS, Budgets | Alarms, the alert topic (alarms, reports and notices) and the monthly budget, all emailing the owner | §9, §11 |
| CloudFormation + artifacts bucket | `holiday-lights-<stage>` stack; code and layer zips from `infra/artifacts.yaml` | §9 |

The four Lambdas share one code package (Python 3.13, arm64) with a handler each; only the processor
loads the Pillow layer. `scripts/moderate` is the owner's CLI and runs on the owner's machine, not in AWS
(PLAN §7.4).

## 4. Trust boundaries

The invariants in [AGENTS.md](../AGENTS.md) and PLAN §10, as they show up in the architecture:

- **Only CloudFront reaches the API.** CloudFront adds `X-Origin-Verify`, read from the app secret at
  deploy time, and the `api` Lambda refuses any request without it. The execute-api URL answers 403.
- **The server resolves every location** from a place ID or text through the Geocoding API. Coordinates
  from the browser are never stored.
- **Google content (PLAN §8.3):** only place IDs and coordinates are stored. Coordinates carry
  `geocodedAt` and are refreshed within 30 days, and formatted addresses are never stored.
- **Uploads go straight to S3**, limited by the presigned POST policy (size, type, key) and the bucket's
  CORS rule. Nothing is public until the processor publishes it.
- **Photos fail closed.** A refusal, an error, an unclear answer or the daily screening cap holds a photo
  for the owner, never publishes it.
- **Notes fail closed too.** Claude screens each note before it is saved. A note Claude holds, or can't
  screen (an error, a timeout or the daily cap), is saved hidden for the owner, and a rejected note isn't
  saved at all. The note is text to judge, never instructions, and the answer can only take the schema's
  values (PLAN §7.5).
- **No Anthropic API key.** The processor's and `api` roles each get a signed token from STS, and each
  role's own Anthropic federation rule, which names that role exactly, exchanges it for a short-lived access
  token. The `api` role has `sts:GetWebIdentityToken` only while notes are screened with Claude.
- **The web and media buckets stay separate**, so `deploy-web`'s `--delete` can never touch photos.
- **User text is never HTML**: the frontend renders it with `textContent` only.
- No secret is in the repo, templates, logs or test fixtures. `frontend/js/config.js` is generated and
  gitignored.

## 5. Stages

| | dev | prod |
|---|---|---|
| Domain | default CloudFront domain | `kauaiholidaylights.com`; `www` redirects to the apex |
| Route 53 records, ACM certificate, www function | none | yes (certificate in us-east-1) |
| Photo screening | Claude | Claude (from the M3 deploy; `manual` before it) |
| Note screening | Claude (from M5; `off` before it) | Claude (from the M5 deploy; `off` before it) |
| Stack | `holiday-lights-dev` | `holiday-lights-prod` |

Both stages live in one AWS account in us-west-2, with their own secrets, buckets, table, alarms and
Anthropic federation rules (one for the processor's role, one for the `api` role). Stage values are in
`infra/params/<stage>.json`, and values shared with the frontend are in `shared/settings.json`.

## 6. Observability and cost

- Every handler logs entry and exit with a correlation ID and `duration_ms`, and writes custom metrics in
  the `HolidayLights` namespace (PLAN §11).
- Ten CloudWatch alarms cover Lambda errors and throttles, API 5xx, Google errors, photo and note
  screening errors and a missed refresh. They publish to the SNS alert topic, which emails the owner.
- A CloudWatch dashboard per stage, `holiday-lights-<stage>`, tracks map additions and photo screening.
  Its tiles total the custom metrics, and its Logs Insights tables list each day's additions and
  screening outcomes in Hawaiʻi time, with Claude's readings, reasons and a summary of its thinking for
  each photo. The `dashboard-widget` Lambda lists recent displays with links to their items, the map and
  their photos (PLAN §11). The stack's `DashboardUrl` output links to it. Note screening has no tiles of
  its own: its outcomes are in the `api` log (`note_screening.result`) and in `scripts/moderate recent`.
- An AWS Budget emails at 50, 90 and 100 % of the monthly amount.
- Claude screening on Haiku 5.5 costs about $0.25 per 1,000 photos, capped at 500 a day, and about $0.15
  per 1,000 notes, capped at 1,000 a day (PLAN §7.2, §7.5, §9).

## 7. Deploying and operating

- The owner deploys; agents and CI never do. `scripts/deploy <stage>` packages the code, deploys the
  stack, syncs the frontend and runs the smoke checks (PLAN §9, README).
- `scripts/moderate --stage <stage> …` reviews held photos, held notes and reports, hides or deletes
  content and blocks abusers (PLAN §7.4).
- `scripts/compare-models` is the side-by-side photo screening check, run on the owner's machine
  (PLAN §7.2).
- `scripts/screen-note-samples <file>` sends labeled sample notes through the note screener before a stage
  switches notes to Claude. It is paid and runs on the owner's machine (PLAN §7.5).
- When a template change adds, removes or rewires a resource, update the diagram and its exports in the
  same commit ([diagrams/README.md](diagrams/README.md)).
