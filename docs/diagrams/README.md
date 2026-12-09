# Architecture diagrams

A hand-authored [draw.io](https://www.drawio.com) diagram of the **production** stage, with PNG and SVG
exports. It holds no account ID, secret or key value; resource names follow the templates.

| Source | Exports | Shows |
|---|---|---|
| [`system-overview.drawio`](system-overview.drawio) | [PNG](system-overview.png) · [SVG](system-overview.svg) | Every deployed AWS resource and outside service, and how requests, photos, schedules, credentials and alerts move between them |

The prose behind it is in [ARCHITECTURE.md](../ARCHITECTURE.md), and the decisions are in
[PLAN.md](../PLAN.md). Where the diagram and the templates (`infra/stack.yaml`, `infra/artifacts.yaml`)
disagree, the templates are right.

Icons are the AWS Architecture Icons in draw.io's built-in `mxgraph.aws4` library. Open the source in
[app.diagrams.net](https://app.diagrams.net), draw.io Desktop, or the VS Code *Draw.io Integration*
extension.

## Reading the edges

| Style | Meaning |
|---|---|
| Solid black | Request or data path |
| Dashed black | Async, scheduled, configuration or credential read |
| Dashed red | Failure path (alarms) |

## Dev differs

The diagram shows prod. Dev has **no Route 53 records, certificate or www-redirect function**: it is served
on its default CloudFront domain. Everything else is the same shape, including Claude screening.

## Keeping it current

The diagram does not regenerate itself. A template change that adds, removes or rewires a resource
updates the matching cells in the same commit, and the exports, which are regenerated from the source and
never edited by hand.

## Exporting

From this directory, with draw.io Desktop on `PATH` as `drawio`:

```bash
drawio --user-data-dir="$(mktemp -d)" --no-sandbox -x -f png -s 1 -o system-overview.png system-overview.drawio
drawio --user-data-dir="$(mktemp -d)" --no-sandbox -x -f svg       -o system-overview.svg system-overview.drawio
```

- **Never pass `-e`.** It embeds the full diagram XML in the export. The exports are the rendered picture
  only; the `.drawio` file is the source.
- **`--user-data-dir`** with a fresh directory avoids draw.io's single-instance lock. Without it, the
  second export can hang with no output.
