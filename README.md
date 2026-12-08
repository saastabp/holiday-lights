# Holiday Lights

A static web page (HTML + JavaScript) that calls AWS Lambda functions through API Gateway.

The design and implementation plan lives in [docs/PLAN.md](docs/PLAN.md).

## Layout

```
frontend/   Static site: index.html, css/, js/ (ES modules, no build step)
  js/config.js   API base URL
  js/api.js      fetch wrapper used to call the API
  js/app.js      page startup
backend/    Lambda function code (see backend/README.md)
infra/      API Gateway + Lambda infrastructure as code (see infra/README.md)
docs/       Plans and design docs
```

## Running the frontend locally

ES modules don't load from `file://`, so serve the folder over HTTP:

```bash
python3 -m http.server 8000 --directory frontend
```

Then open <http://localhost:8000>. Set the API base URL in `frontend/js/config.js`.
