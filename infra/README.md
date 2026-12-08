# Infrastructure

Plain CloudFormation, deployed by the scripts in `scripts/` (PLAN §9). Deploys are run by the owner.

- `artifacts.yaml` → stack `holiday-lights-artifacts`: the versioned bucket for Lambda code zips. Each stage
  uploads to its own key (`code/<stage>/holiday-lights.zip`).
- `stack.yaml` → stacks `holiday-lights-dev` and `holiday-lights-prod`: web bucket, CloudFront (security
  headers, CSP, `www` redirect in prod), HTTP API, the `api` Lambda, the daily `geocode-refresh` Lambda and
  its schedule, DynamoDB table, SNS alerts, alarms and, in prod, the AWS Budget. Values that are the same in
  every stage (the metrics namespace, the refresh schedule and limits) are in its `Fixed` mapping.
- `params/<stage>.json`: every value that differs by stage. `scripts/deploy-infra` passes each one as a
  parameter; the template has no stage defaults.

## Before the first deploy

- Set `alertEmail` in both params files; confirm the SNS subscription email after the deploy.
- Check the account's Lambda concurrency limit
  (`aws lambda get-account-settings --query 'AccountLimit.ConcurrentExecutions'`). Lambda always keeps 10
  unreserved, so with a limit of 10 set `apiReservedConcurrency` and `refreshReservedConcurrency` to `0`
  (reserve nothing) until a Service Quotas increase is approved; then set 20 and 1 and redeploy. Both params
  files are at `0` for now.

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

## Alarms

All email the alert topic. Per stage:

| Alarm | Fires when |
|---|---|
| `api-function-errors` | the `api` Lambda crashed or timed out |
| `api-5xx` | 3 or more 5xx responses in 5 minutes |
| `api-throttles` | the `api` Lambda was throttled (account concurrency limit) |
| `google-errors` | 5 or more Geocoding failures in 15 minutes |
| `refresh-errors` | a refresh run failed, left stale coordinates, or left displays over the per-run cap within 2 days of Google's 30-day limit; the log names the place IDs |
| `refresh-throttles` | the refresh Lambda was throttled |
| `refresh-missed` | no successful refresh run for 26 hours (also emails when it recovers) |

## Checking

`scripts/check` runs cfn-lint on both templates. `scripts/smoke <stage>` checks a deployed stage.
