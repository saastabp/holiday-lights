# Infrastructure

Plain CloudFormation, deployed by the scripts in `scripts/` (PLAN §9). Deploys are run by the owner.

- `artifacts.yaml` → stack `holiday-lights-artifacts`: the versioned bucket for Lambda code zips and the
  Pillow layer. Each stage uploads to its own keys (`code/<stage>/holiday-lights.zip`,
  `layers/<stage>/pillow.zip`). `scripts/package` uploads the layer only when
  `backend/requirements-layer.txt` (or the build target) changes, so an unchanged layer isn't republished.
  `scripts/deploy-infra` also uploads `stack.yaml` here (`cloudformation/<stack>/`), because the template
  is over the 51,200-byte limit for one sent inline.
- `stack.yaml` → stacks `holiday-lights-dev` and `holiday-lights-prod`: web bucket, media bucket (uploads,
  review copies and approved photos), CloudFront (the site, `/photos/*` and `/api/*`; security headers,
  CSP, `www` redirect in prod), HTTP API, the `api` Lambda, the `photo-processor` Lambda with its Pillow
  layer, the daily `geocode-refresh` Lambda and its schedule, DynamoDB table, SNS alerts, alarms, the
  CloudWatch dashboard (output `DashboardUrl`) with the `dashboard-widget` Lambda behind its "Recent new
  displays" table and, in prod, the AWS Budget. Values that are the same in
  every stage (the metrics namespace, the refresh schedule and limits, the screening model and daily cap,
  the media expiry days, the dashboard's Hawaiʻi time offset) are in its `Fixed` mapping.
- `params/<stage>.json`: every value that differs by stage. `scripts/deploy-infra` passes each one as a
  parameter; the template has no stage defaults.

The media bucket's name, `holiday-lights-<stage>-media-<account>`, is also written out with `!Sub` where a
reference would make a dependency cycle (the CSP, the `/photos/*` origin, the processor's role and
environment). Keep those in step if the name ever changes.

## Before the first deploy

- Set `alertEmail` in both params files; confirm the SNS subscription email after the deploy.
- Check the account's Lambda concurrency limit
  (`aws lambda get-account-settings --query 'AccountLimit.ConcurrentExecutions'`). Lambda always keeps 10
  unreserved, so with a limit of 10 set `apiReservedConcurrency`, `refreshReservedConcurrency` and
  `processorReservedConcurrency` to `0` (reserve nothing) until a Service Quotas increase is approved; then
  set 20, 1 and 3 and redeploy. Both params files are at 20, 1 and 3; the account's limit in us-west-2 was
  raised to 1,000 on 2026-12-08.

## After the first deploy

- Within about 24 hours, `Project` and `Stage` appear under Billing → Cost allocation tags → User-defined.
  Activate both; until `Project` is active the budget sees no spend. Tags can't be added on that screen,
  only switched on once resources carry them.
- The hand-made secrets and the hosted zone aren't tagged by the stack. Tag them `Project=holiday-lights`
  if the budget should count them.
- Add the dev CloudFront domain to the dev browser key's website restrictions.

## After deploying the geocode-refresh job (M2)

Run it once by hand, for each stage, right after the deploy that adds it:

```bash
AWS_MAX_ATTEMPTS=1 aws lambda invoke --profile living --region us-west-2 --cli-read-timeout 330 \
  --function-name holiday-lights-<stage>-geocode-refresh /dev/stdout
```

- `AWS_MAX_ATTEMPTS=1` and the read timeout (longer than the job's 300 s) matter. The CLI otherwise gives up
  waiting after 60 s and retries, which starts a second run alongside the first and repeats its Google calls.
- It prints the run's counts, for example `{"stale": 0, "deferred": 0, "refreshed": 0, …}`. A
  `FunctionError` in the reply means the run failed; its log group,
  `/aws/lambda/holiday-lights-<stage>-geocode-refresh`, names the place IDs.
- Within a few minutes CloudWatch → Metrics → `HolidayLights` should show `RefreshSucceeded` for the stage.
  That confirms the metrics arrive. Until a first run, the `refresh-missed` alarm has no data and may email
  an ALARM. Once a run succeeds it emails OK.
- The same command is the way to re-run the job after fixing whatever an alarm reported. Runs are safe to
  repeat: only coordinates older than 25 days are looked up. If the log says `refresh.deferred_at_risk`,
  more displays were stale than one run takes (300). Run it again by hand until the count is 0.

## Photos and Claude screening (M3)

- A stage's first M3 deploy runs with `screeningMode: manual`: every photo goes to the review queue
  (`scripts/moderate --stage <stage> photos`) and no Claude call is made. The template refuses `claude`
  until `anthropicFederationRuleId`, `anthropicOrganizationId` and `anthropicServiceAccountId` are all set.
- The Anthropic federation rule must name the role `holiday-lights-<stage>-photo-processor` exactly; the
  stack prints it as the `PhotoProcessorRoleArn` output. Setup steps are in PLAN §9.
- To switch a stage to Claude, set `screeningMode: claude` in its params file and redeploy, then upload one
  test photo. That is a paid call, so only with the owner's yes. A failed token exchange shows in the
  processor's log (`/aws/lambda/holiday-lights-<stage>-photo-processor`) as `screening.call_failed`, the
  photo goes to review, and `ScreeningErrors` counts it.
- A photo the processor can't even hold for review is retried twice by Lambda, then the event is dropped.
  The `processor-errors` alarm emails, and the processor's log names the photo. The event isn't sent
  anywhere, because it holds the uploader's raw IP. Its pending item and upload expire within a day.

## Notes and Claude screening (M5)

- The `api` Lambda screens each note before it is saved (PLAN §7.5). Each stage's first M5 deploy runs
  with `noteScreeningMode: off`, which publishes notes without a call, as before M5. The template refuses
  `claude` until `anthropicApiFederationRuleId`, `anthropicOrganizationId` and `anthropicServiceAccountId`
  are all set; the `api` role gets `sts:GetWebIdentityToken` only in `claude` mode.
- The `api` role has its own federation rule, naming `holiday-lights-<stage>-api` exactly (PLAN §9, step 6);
  the organization and service account are the photo-processor's.
- Before switching a stage, run the sample notes on your machine (`scripts/screen-note-samples`, see the
  repository README); it is paid, so only with the owner's yes.
- To switch a stage, set `noteScreeningMode: claude` in its params file and redeploy, then post one test note
  (a paid call). A failed token exchange shows in the api log (`/aws/lambda/holiday-lights-<stage>-api`) as
  `note_screening.call_failed`; the note is held, and `ScreeningErrors` counts it. The Console's
  **Workload identity → History** tab gives the reason.
- The `api` Lambda's timeout is 15 s, so a 5 s Claude call fits after a slow Google lookup; the browser
  waits 20 s.

## Alarms

All email the alert topic. Per stage:

| Alarm | Fires when |
|---|---|
| `api-function-errors` | the `api` Lambda crashed or timed out |
| `api-5xx` | 3 or more 5xx responses in 5 minutes |
| `api-throttles` | the `api` Lambda was throttled (it reached its reserved concurrency of 20) |
| `google-errors` | 5 or more Geocoding failures in 15 minutes |
| `refresh-errors` | a refresh run failed, left stale coordinates, or left displays over the per-run cap within 2 days of Google's 30-day limit; the log names the place IDs |
| `refresh-throttles` | the refresh Lambda was throttled |
| `refresh-missed` | no successful refresh run for 26 hours (also emails when it recovers) |
| `processor-errors` | the `photo-processor` crashed, timed out, or couldn't hold a photo for review |
| `processor-throttles` | the `photo-processor` was throttled; Lambda keeps retrying the upload events |
| `screening-errors` | 3 or more photo or note screening failures in an hour (Claude unreachable, federation denied, bad output); those photos wait in the review queue and those notes are held (`scripts/moderate photos` and `notes`) |

The processor also emails directly: once per photo that Claude itself held back for review, and once a day
when the daily screening cap is first passed. The `api` Lambda does the same for notes: once per note
Claude held (the email holds the note's text, Claude's category and reasons, and the commands to publish or
delete it), and once a day when the note screening cap (1,000) is first passed.

## Checking

`scripts/check` runs cfn-lint on both templates. `scripts/smoke <stage>` checks a deployed stage.
