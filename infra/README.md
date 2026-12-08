# Infrastructure

Plain CloudFormation, deployed by the scripts in `scripts/` (PLAN §9). Deploys are run by the owner.

- `artifacts.yaml` → stack `holiday-lights-artifacts`: the versioned bucket for Lambda code zips. Each stage
  uploads to its own key (`code/<stage>/holiday-lights.zip`).
- `stack.yaml` → stacks `holiday-lights-dev` and `holiday-lights-prod`: web bucket, CloudFront (security
  headers, CSP, `www` redirect in prod), HTTP API, the `api` Lambda, DynamoDB table, SNS alerts, alarms and,
  in prod, the AWS Budget.
- `params/<stage>.json`: every value that differs by stage. `scripts/deploy-infra` passes each one as a
  parameter; the template has no stage defaults.

## Before the first deploy

- Set `alertEmail` in both params files; confirm the SNS subscription email after the deploy.
- Check the account's Lambda concurrency limit
  (`aws lambda get-account-settings --query 'AccountLimit.ConcurrentExecutions'`). Lambda always keeps 10
  unreserved, so with a limit of 10 set `apiReservedConcurrency` to `0` (reserve nothing) until a Service
  Quotas increase is approved; then set 20 and redeploy. Both params files are at `0` for now.

## After the first deploy

- Within about 24 hours, `Project` and `Stage` appear under Billing → Cost allocation tags → User-defined.
  Activate both; until `Project` is active the budget sees no spend. Tags can't be added on that screen,
  only switched on once resources carry them.
- The hand-made secrets and the hosted zone aren't tagged by the stack. Tag them `Project=holiday-lights`
  if the budget should count them.
- Add the dev CloudFront domain to the dev browser key's website restrictions.

## Checking

`scripts/check` runs cfn-lint on both templates. `scripts/smoke <stage>` checks a deployed stage.
