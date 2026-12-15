# Debugging the backend in PyCharm

Run the API on your machine, send it requests from Postman, and stop at breakpoints in PyCharm. It uses the
dev stage's real table, bucket, topic, secrets and Google lookups.

> **Writes are real.** A display you add shows up on dev's map, and a report emails the owner.

## Set up once

1. **PyCharm:** the **Local API (dev)** configuration is in the Run/Debug menu. It's saved in
   `.idea/runConfigurations/` and uses `backend/.venv` (`scripts/setup-dev` creates it).
2. **Settings:** the configuration loads `~/.pyconfig/holiday-lights-dev.env`, which sets
   `AWS_PROFILE=living` and the dev `api` Lambda's settings. It holds names and IDs, no secrets; the code
   reads those from Secrets Manager.
3. **Postman:** choose **Import** and pick `docs/postman/holiday-lights-local.postman_collection.json`.

## Debug a request

1. Sign in: `aws sso login --profile living`
2. Set a breakpoint, for example in `add_display` in `backend/holiday_lights/routes/displays.py`.
3. Choose **Local API (dev)** and click **Debug**. Wait for `Serving the dev API on http://127.0.0.1:8001`.
4. Send a request from Postman.

Run **List displays** or **Geocode an address** first: each fills in the `placeId` that the other requests
use. A geocode always replaces it; the list fills it in only when it's empty.

Restart the configuration after you change code. There's no timeout, so you can stay at a breakpoint as long
as you like.

| Request | Start here | What it changes on dev |
|---|---|---|
| Health | `routes/health.py`, `health` | Nothing |
| List displays | `routes/displays.py`, `list_displays` | Nothing |
| Get one display | `routes/displays.py`, `get_display` | Nothing |
| Geocode an address | `routes/geocode.py`, `geocode` | Nothing but the rate limit count; one Google lookup |
| Add a display | `routes/displays.py`, `add_display` | Adds a display, and a note if you send one |
| Add a note | `routes/displays.py`, `add_note` | Adds a note |
| Request photo upload targets | `routes/photos.py`, `request_photo_uploads` | Adds a pending photo, which expires in a day |
| Report a display | `routes/reports.py`, `create_report` | Saves a report and emails the owner |

Every request goes through `handle_api_event` and `_dispatch` in `router.py`, so a breakpoint there catches
them all.

To clean up, delete the display with its notes and photos (it asks first):

```bash
scripts/moderate --stage dev delete display <placeId>
```

## How it differs from the deployed API

- `backend/scripts/local_api.py` stands in for CloudFront and API Gateway. It adds `X-Origin-Verify` and
  `CloudFront-Viewer-Address`, so you never need the secret in Postman. There's no cache or throttle.
- It starts only when `STAGE` is `dev`, because the `living` profile can also write to prod.
- **Permissions:** your profile is an administrator, so a permission missing from the Lambda's role doesn't
  show up here.
- **Notes are held.** Claude accepts only the Lambda's own role, so the screening call fails and the note is
  held for review. To debug a note being published, set `NOTE_SCREENING_MODE=off` in the env file.
- **Metrics** are printed as JSON lines and not sent to CloudWatch.

## The other Lambdas, and code this can't reach

Debug their tests: open the file, click the icon beside a test and choose **Debug**. Tests use a mock AWS and
never touch dev.

| Code | Tests in `backend/tests/` |
|---|---|
| Photo processor | `test_processor.py`, `test_screening.py` |
| Geocode refresh | `test_refresh.py` |
| Dashboard widget | `test_dashboard.py` |
| Note screening with an answer from Claude | `test_note_screening.py` |

A photo uploaded with a target from Postman is processed by the Lambda deployed on dev, not by your code.

## When something goes wrong

| What you see | Why, and what to do |
|---|---|
| `STAGE must be dev` | The env file wasn't loaded. Check its path in the configuration |
| `Settings: …` | A setting is missing from the env file. See below |
| `AWS: …` at startup, or requests start answering 500 | The sign-in has probably expired. Sign in again and restart |
| `Address already in use` | Another copy is running. Stop it |
| 429 `rate_limited` | Dev's hourly limits apply here too. Raise `RATE_LIMITS` in the env file |
| 403 `Forbidden.` | `originVerify` was changed while the server was running. Restart it |

Each response has an `x-correlation-id` header. The same ID is on that request's `request.start` and
`request.end` lines in PyCharm's console.

If a deploy adds or changes an `api` setting, print dev's current ones and update the env file. Keep its
`AWS_PROFILE`, both region lines, `PYTHONUNBUFFERED` and `APP_VERSION=local`:

```bash
aws lambda get-function-configuration --profile living --region us-west-2 \
  --function-name holiday-lights-dev-api --query Environment.Variables --output json |
  jq -r 'to_entries[] | "\(.key)=\(.value)"'
```
