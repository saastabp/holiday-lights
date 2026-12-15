# Holiday Lights — Plan

**Status:** Draft. Decisions are in §15; the launch scope is milestone M1 (§14).
**Last updated:** 2026-12-09

## 1. Overview & Goals

This is a modernized version of the Holiday Lights web Flask app. It uses the Google Maps Platform to show
the locations of impressive holiday lighting displays in one region: the island of Kauaʻi, as in the
original app. Anyone can add a display, with optional notes and photos, and everything added is visible to
everyone who opens the site.

It replaces the earlier 360 VR Hawaii version at the same domain, `kauaiholidaylights.com`. This version is
provided by 360 Balanced Living.

Goals:

- Find displays on a phone-sized map and get directions in two taps.
- Add a display in under a minute without an account: type an address (with suggestions and address
  matching) or use the current location, then add an optional note and photos.
- Nothing harmful stays public: photos and notes are screened before they appear, anyone can report an
  entry, and the owner can find, hide or delete anything.
- Low running cost: AWS a few dollars a month (§9); Google Maps inside its free monthly usage, with daily caps.
- Follow Google Maps Platform rules on storing Google content (§8.3).
- Easy to maintain: static frontend with no build step, Python Lambdas, one CloudFormation template.

## 2. Non-goals

- This is not a user-based app. It is open for anyone to use and add content. There are no visitor accounts
  or logins; the owner moderates with a command-line tool, not an admin web UI.
- This is solely web-based, not a mobile app. It is a mobile-first web page.
- No route planning or turn-by-turn navigation; directions hand off to Google Maps (or Apple Maps).
- No comments, likes, ratings or threads; a display has notes and photos only.
- No real-time push; the map refreshes by polling.
- One region per deployment (Kauaʻi). The region is configuration, not code, but multi-region is not planned.
- No import of the old app's data.

## 3. Background

### 3.1 The original app

The original was provided by 360VRHawaii.com as two projects: `~/projects/LightsPage-main` (a static page)
and `~/projects/LightsServer-master` (a Flask API). This version is provided by 360BalancedLiving.com.

| Original feature | This version |
|---|---|
| Google map centred on Kauaʻi (22.063879, -159.507757), zoom 10 | Same centre and zoom; new entries limited to a box around Kauaʻi |
| Christmas-tree marker per display; popup with address, note and directions links | Kept with new marker art; card and panel detail view (§5.4); directions use the Maps URLs `dir` action |
| Add by typed address with autocomplete, or "Use Current Location" (reverse geocode) | Both kept; adds a confirm step and "Did you mean…?" for loose matches (§5.3) |
| One optional note (≤256 characters) per address | Many notes per display (≤280 characters each); adding an existing place adds a note instead of overwriting |
| `img_uri` field defined but never used | Photos implemented (§7.2) |
| Season = calendar year; `?year=` in the URL | Season runs July–June in Hawaiʻi time, so January still shows the current season; `?year=` kept for past seasons |
| Reloads markers every 60 seconds | Kept (only while the tab is visible), without duplicating markers |
| Donate button for the Kauaʻi Independent Food Bank | Kept: links to https://www.kauaifoodbank.org/ |
| Intro text by Donna King of 360 VR Hawaii | Reused with edits, signed by 360 Balanced Living (§5.2) |
| Footer credit to 360 VR Hawaii | Credit to 360 Balanced Living (https://360balancedliving.com) |
| Flask `GET /?op=init\|lookup\|add`; JSON files in a folder per year | API Gateway, Lambda, DynamoDB and S3 |

### 3.2 Defects in the original that this version must not repeat

1. Google Maps API key hard-coded in both repos, with the same key used in the browser and on the server.
   This version uses new keys and keeps none in the repo (§10).
2. Stored XSS: notes were concatenated into the popup's HTML. This version builds the DOM with `textContent`
   only and adds a CSP.
3. Adding a place that already existed overwrote its note (files were named by place ID), and then the page
   said "already registered".
4. The 60-second refresh added every marker again, so duplicate markers piled up.
5. Changes were made with GET requests, CORS allowed `*`, a `?host=` parameter let a link point the page at
   any server, and notes containing `&` or `#` broke requests because URLs were built by string concatenation.
6. Season = calendar year, so the map went blank on 1 January while lights were still up.
7. Deprecated Google APIs: `google.maps.Marker` (deprecated February 2024) and
   `google.maps.places.Autocomplete` (not available to new customers since March 2025). This version uses
   `AdvancedMarkerElement` and the Places API (New) autocomplete data API (`AutocompleteSuggestion`).
8. Broken error handling: `sys.exc_info[0]`, bare `except`, errors returned with status 200,
   `Content-Length` counted in characters, and `print` for logging.
9. No rate limiting, moderation or delete path.
10. Directions links used the `/maps/search/` action with `travelmode`, which that action ignores.

### 3.3 Existing resources (checked 2026-12-07)

- AWS account through the `living` SSO profile; deploy region us-west-2.
- Domain `kauaiholidaylights.com` is registered in Route 53, with auto-renew on; it expires 2027-12-16.
  Hosted zone `Z0165038U4GLYO7KU63U` holds only NS, SOA and two ACM validation CNAMEs. Keep the CNAMEs:
  they let the certificate renew.
- ACM certificate in us-east-1 for `kauaiholidaylights.com` and `www.kauaiholidaylights.com`, DNS-validated,
  eligible for auto-renewal, not attached to anything:
  `arn:aws:acm:us-east-1:730335513412:certificate/26828ee8-ba5d-4d9d-929a-b1b2fb6fb990`. It does not
  cover `dev.`.
- The old S3 buckets, CloudFront distribution and apex/www DNS records have been deleted.
- Google Cloud project with Maps JavaScript API, Places API (New) and Geocoding API enabled; a Map ID
  (JavaScript, vector, tilt and rotation off); three API keys whose restrictions were confirmed by test calls
  (§10.3); daily caps on the three APIs; a $10/month budget alert.
- Secrets Manager (us-west-2): `holiday-lights/<stage>/google` and `holiday-lights/<stage>/app` for both
  `dev` and `prod` (§9).
- Claude Console: the owner's organization is linked to their Max plan, which adds $100 of API credits each
  month (next on 2027-01-03). Workspace `holiday-lights` holds this app's usage.
- Workload identity (2026-12-08): AWS outbound web identity federation is on for the account (issuer
  `https://a1535fa1-7cc1-4f50-bc45-8751c619930a.tokens.sts.global.api.aws`). The Claude Console has that
  issuer, service accounts `holiday-lights-dev` and `holiday-lights-prod`, and rules
  `holiday-lights-dev-photo-processor` and `holiday-lights-prod-photo-processor` (§9); prod's were made on
  2026-12-08 and use the same issuer. For note screening (M5), rules `holiday-lights-dev-api` and
  `holiday-lights-prod-api` were added on 2026-12-09 on the same issuer and service accounts; their IDs
  are in the params files as `anthropicApiFederationRuleId`.
- Git repository initialised (branch `main`); project rules in `AGENTS.md`.

Branding source: `~/360-balanced-living/ghl` (README section "Brand palette (2026-06 rebrand)",
`assets/css/typography.css`, `assets/images/logos/`). Infrastructure pattern to follow:
`~/360-balanced-living/ghl/portal/` (CloudFront in front of S3 and an HTTP API, Python Lambdas,
`scripts/deploy`).

## 4. Architecture

```
                    kauaiholidaylights.com (prod) / dxxxxxxxx.cloudfront.net (dev)
Browser ──HTTPS──> CloudFront ── security headers, www → apex redirect
   │                  ├── /*          ──> S3 web bucket (OAC)       frontend/ files
   │                  ├── /photos/*   ──> S3 media bucket (OAC)     approved photos
   │                  └── /api/*      ──> API Gateway HTTP API ──> Lambda `api`
   │                                       (+ X-Origin-Verify)         ├──> DynamoDB table
   │                                                                   ├──> Google Geocoding API
   │                                                                   ├──> Claude API (Workload Identity; notes, §7.5)
   │                                                                   ├──> Secrets Manager
   │                                                                   └──> SNS alerts (reports, held notes)
   ├── presigned POST ──> S3 media bucket uploads/ ──(ObjectCreated)──> Lambda `photo-processor`
   │                                                                   ├──> Claude API (Workload Identity, §7.2)
   │                                                                   └──> DynamoDB, S3 photos/
   └── Google Maps JavaScript API + Places API (New)   (browser key, website-restricted)

EventBridge Scheduler (daily) ──> Lambda `geocode-refresh` ──> Geocoding API, DynamoDB
```

The full AWS resource diagram, with every resource the templates create, is in
[ARCHITECTURE.md](ARCHITECTURE.md) ([draw.io source](diagrams/system-overview.drawio)).

Main choices:

- One CloudFront distribution serves the page, the photos and the API: everything is on one origin (no CORS
  in prod), with one certificate and one place for security headers.
- API Gateway **HTTP API**, not REST API. It is cheaper and simpler, and nothing here needs REST API
  features (usage plans, API keys, request models, attaching WAF directly; WAF, if ever needed, attaches to
  CloudFront).
- Lambda on Python 3.13, arm64: one code package with four handlers (`api`, `photo-processor`,
  `geocode-refresh`, `dashboard-widget`).
- DynamoDB single table, on-demand; S3 for photos.
- Two stages: `dev` on its default CloudFront domain, `prod` on the apex and `www`.

Request flows:

- **View:** the page loads, Maps JS loads, then `GET /api/displays?year=` (cached 30 s at CloudFront) draws
  the markers. The list refreshes every 60 s while the tab is visible.
- **Add:** the user picks a suggestion, types an address or uses their location. `POST /api/geocode` returns
  candidates, the user confirms one, and `POST /api/displays {placeId, note}` saves it. The server screens
  the note with Claude (§7.5), looks up the place ID itself (it never trusts coordinates from the browser),
  checks the Kauaʻi box, removes duplicates and saves.
- **Photo:** `POST /api/displays/{placeId}/photos` returns presigned POST targets. The browser uploads a
  JPEG to `uploads/`, the S3 event starts the processor, which re-encodes, strips metadata and screens the
  photo; approved photos go to `photos/`. The uploader never waits for screening.
- **Refresh:** a daily job looks up again any display whose coordinates are older than 25 days (Google's
  30-day rule, §8.3), past seasons and hidden displays included.

## 5. Frontend

### 5.1 Principles

- Mobile first: most visitors use phones, often from a car. The map fills the screen; everything else
  opens in a card, panel or sheet.
- Static HTML, CSS and ES modules; no framework (React was judged overkill for four interactive pieces, and
  Bootstrap would fight the brand and lacks a draggable bottom card) and no build step. Fonts self-hosted;
  no third-party scripts except Google Maps.
- Accessible, aiming for WCAG 2.1 AA: keyboard-focusable markers (`gmpClickable`), labelled controls, focus
  managed in panels and dialogs (native `<dialog>` where a modal is needed), `prefers-reduced-motion`
  respected.

### 5.2 Layout

- Header bar (forest green, with a string of lights along its bottom edge) with the 360 Balanced Living nav
  logo (`360-balanced-living-logo-NAV-darkbg.svg`), the title "Kauaʻi Holiday Lights" and an info button.
- Map filling the rest of the screen (`100dvh`). Centre (22.063879, -159.507757), zoom 10, the Map ID from
  config, tilt and rotation off, panning limited to around Kauaʻi. Custom marker: our own tree SVG, a gold
  tree with red and warm-white lights and a forest outline (not the old emoji PNG).
- **Night map:** the Map ID's Dark slot holds the `holiday-lights-dark` style (its Light slot is Google's
  default). The map is created with `colorScheme: DARK`, taken from `shared/settings.json`, so it is always
  dark whatever the phone's own setting. Changing that value to `FOLLOW_SYSTEM` would let it follow the
  device instead.
- "Add lights" floating button (red, with a white ring so it stands out on the night map) that opens the add
  sheet.
- Info panel, opened automatically on the first visit and from the info button afterwards:
  - intro text (below);
  - donate button → https://www.kauaifoodbank.org/ (Kauaʻi Independent Food Bank);
  - season picker for past seasons (`?year=`);
  - how to use the map, privacy note, "Report a problem";
  - credit "Brought to you by 360 Balanced Living" → https://360balancedliving.com, with the inline logo.
  - No social links.
- Feedback through toasts and inline messages, never `alert()`. Error messages include a short reference
  (the correlation ID).

Intro text: the original intro, with the paragraph about the 2023 update removed, the donate sentence
updated and the signature changed. Draft:

> This is a passion project — we LOVE holiday lights! Our family tradition was to load into the car and go
> find as many lights as possible. We have continued that tradition with the grandkids, and if this is not
> already a holiday tradition with your family, we hope you can start it this season.
>
> Add an address you want to see on the map and a Christmas tree appears right away. You can leave a short
> description, too.
>
> This map is free to use! If you've enjoyed it even a little, please consider donating to the Kauaʻi
> Independent Food Bank to help others.
>
> We are so fortunate to have so many families decorate their homes for all our enjoyment, so to them a big
> Mahalo Nui Loa!
>
> — 360 Balanced Living

### 5.3 Adding a display

There are two ways to give the location. Both end in a confirm step that shows a preview pin and the matched
address.

1. **Type an address or cross streets** (for example "Kuhio Hwy & Kipapa Rd"). The Places API (New)
   autocomplete data API (`AutocompleteSuggestion.fetchAutocompleteSuggestions`, with a session token)
   suggests matches while typing, limited to the Kauaʻi box and the US. It feeds the page's own list rather
   than `PlaceAutocompleteElement`, so typed text can still be submitted without picking a suggestion.
   - Picking a suggestion sends its place ID to `POST /api/geocode`.
   - Submitting typed text without picking sends `POST /api/geocode {address}`. The server geocodes it,
     biased to Kauaʻi, with `components=country:US|administrative_area:HI`:
     - one full match inside the box → confirm;
     - a partial match or several matches → a "Did you mean…?" list;
     - no match, or outside Kauaʻi → a message, and nothing is saved.
2. **Use my location:** browser geolocation → `POST /api/geocode {lat, lng}` → the nearest street addresses
   → the user picks one. Coordinates outside the box are rejected before any call to Google.

After confirming: an optional note (≤280 characters, with a live counter) and optional photos (≤3 per
submission), then Submit → `POST /api/displays`, followed by the photo uploads.

- The note is screened before anything is saved (§7.5). A rejected note keeps the sheet open with a message
  under the note, and nothing is saved, so the visitor can edit it and submit again. A held note doesn't
  stop the display: the toast says "Added! Your tree is on the map. Your note will appear after a quick
  check."
- While the request runs, "Add to map" shows a turning wreath and says "Checking…" (with a note) or
  "Adding…", and after 3 s a line under it says "Still checking your note — this can take a few seconds."
  (`js/busy.js`, announced through a `role="status"` line). *Added 2026-12-09:* a note's first screening on
  a fresh container takes about 7 s (§7.5), and a greyed-out button alone looked broken. With reduced
  motion the wreath doesn't turn; the label still says what is happening.
- Photos are chosen with an "Add photos" button, one or more at a time. Each choice adds to a list above the
  button, with a preview and a **Remove** button for each, so photos taken one by one with the camera are
  all kept. *Fixed 2026-12-09:* the owner's first field test found that the browser's own file control keeps
  only its latest choice. Past 3 the first that fit are kept and the hint says the rest weren't added; with
  3 listed the button is disabled. The same photo chosen twice is listed once (same name, size and time;
  `js/photo-picks.js`). "Add to map" hands the list on, and the photos upload one after another (§5.5).

- If the place is already on the map this season, the note is added to it and the user is told ("Already on
  the map — your note was added").
- If another display is within `nearbyDuplicateMeters` of the chosen place (30 m, in
  `shared/settings.json`), the confirm step lists it ("Already on the map nearby. Is it one of these?") with
  its summary and distance. Picking one closes the sheet and opens that display's card, where the note can
  go instead; otherwise the visitor carries on and adds theirs. The server works this out for each candidate
  (§6), so the browser does no distance maths.

### 5.4 Display details

Recommended pattern (the one most map apps use). The details are refined during the build; the API doesn't
depend on them.

- **Phone:** tapping a marker highlights it and slides up a small card from the bottom: thumbnail, short
  summary, number of notes and a **Directions** button. Tapping the card or swiping it up opens a
  full-height panel: photos (swipe through them), all notes, Add note, Add photo, Report. Swiping down
  closes it. The map pans so the selected marker isn't hidden behind the card.
- **Desktop:** hovering over a marker, or reaching it with the keyboard, shows a small tooltip with the
  summary. Clicking opens a side panel, not a modal, so the map stays visible and usable.
- **Rules:**
  - Hover only previews; nothing is available only on hover, because phones have no hover.
  - Directions are always one tap from the card.
  - The card appears instantly from the list data; the panel loads `GET /api/displays/{placeId}` when it
    opens.
  - Opening a display sets `?d=<placeId>` in the URL, so the back button closes it and links can be shared.
    The owner CLI accepts that link in place of a place ID (§7.4).
  - Add note: a published note joins the list ("Mahalo! Your note was added."); a held one doesn't, and
    the toast says "Mahalo! Your note will appear after a quick check."; a rejected one stays in the box
    with a message under it, so it can be edited (§7.5). While it is checked, "Add note" shows the same
    turning wreath, "Checking…" and the 3 s hint as the add sheet (§5.3).
  - Photo viewer (*added 2026-12-09*, from the owner's field test): tapping or clicking a photo in the panel
    opens it whole, as large as the screen allows, on a dark background, with its caption and "2 of 5". The
    previous and next buttons, the arrow keys and a sideways swipe move between the display's photos,
    wrapping round at the ends; Escape, the close button, a click outside the photo or a phone's back
    gesture closes it, and the focus goes back to the photo. It shows the full-size file the panel already
    loads (≤1600 px, §7.2), so it adds no download. The card's thumbnail still opens the panel, and
    **Report** stays under each photo in the panel (`js/photo-viewer.js`).
- **Summary:** the caption of the display's first approved photo, or, without one, the start of the first
  note (§7.2).
- **Panel contents:** the address, fetched live from Google (`Place.fetchFields(['formattedAddress'])`) and
  not stored (§8.3); notes; photos with captions as alt text; directions links
  (`https://www.google.com/maps/dir/?api=1&destination=<lat>,<lng>&destination_place_id=<placeId>&travelmode=driving`,
  and `walking`), plus an optional Apple Maps link on iOS.

### 5.5 Photos (browser side)

- `<input type="file" accept="image/*">` → decode with `createImageBitmap` → draw on a canvas at ≤2048 px on
  the long edge → JPEG at quality 0.85. Re-encoding drops EXIF metadata, including GPS. iPhones' HEIC photos
  are converted by the browser (check on a device).
- Upload with the presigned POST (§6), with progress shown; a failed upload can be retried by the user.
- After upload the uploader sees "Thanks! Your photo will appear after a quick check." Their own photo shows
  on their screen straight away, marked "Checking…", until it's approved. While the panel is open it looks
  again every 5 seconds for a minute after the upload, so a photo Claude approves appears by itself; one
  waiting for the owner shows when the panel is reopened. Rejected photos simply don't appear. Once the
  minute is up, a photo still unapproved reads "Not approved yet — it will appear here if it is.": the
  page can't tell a rejected photo from one waiting for the owner, and that wording is true of both.

### 5.6 Brand

- Colour tokens in `css/tokens.css` are named by role, so a palette change touches only that file. The
  "Evergreen" palette (2026-12-08) replaced the earlier cream and terracotta one: pale green surfaces,
  forest-green structure, red for what can be pressed, gold for light.

  | Token | Colour | Used for |
  |---|---|---|
  | `--color-brand` | forest `#1B4332` | top bar, headings, labels, frames, outline buttons, focus outline |
  | `--color-surface` | mint `#E9F3EB` | card, panel, sheet and dialogs; text on the top bar and toasts |
  | `--color-text` | ink `#34443A` | body text |
  | `--color-action` | red `#B91C2E`, hover `#8E1522` | primary buttons, "+ Add lights", links; nothing decorative |
  | `--color-accent` | gold `#D9A02C` | trees, season label, focus band; never text on mint (2.1:1) |
  | `--color-input-border` | pine `#2D6A4F` | text field and select borders |
  | `--color-error` | `#A83232` | error text and error toasts |
  | `--bulb-*` | red, gold, white, green | the string of lights in the top bar (decoration only) |

- Contrast (WCAG 2.2 AA). Text: white on red 6.4:1 (hover 9.2:1); red links on mint 5.7:1; forest on mint
  9.8:1 and on white 11.1:1; ink on mint 9.1:1; mint on forest 9.8:1; gold on forest 4.8:1; error on mint
  5.8:1; mint on the error toast 5.8:1. Non-text (3:1): pine input borders 6.4:1 on white; the focus ring's
  forest outline 9.8:1 on mint and its gold band 6.3:1 on the night map; the white ring on "+ Add lights"
  14.6:1 on the map, where red alone is 2.3:1.
- Colour is never the only cue, for red–green colour blindness: primary buttons are solid red with white
  text and secondary ones white with a forest outline, so they differ in lightness, not just hue; links stay
  underlined.
- `images/tree.svg` (the marker and the favicon) and the `theme-color` meta can't read CSS tokens, so they
  carry the values written in: a forest outline, red `#B91C2E` and warm-white `#FFF8E7` lights on the gold
  tree; `theme-color` `#1B4332`.
- Fonts: Lato 400/700 for body text and Playfair Display for headings, self-hosted woff2 (OFL licence).
- Logos copied from `ghl/assets/images/logos/` into `frontend/images/`.
- Link previews (Facebook and others) come from the `og:` tags in `index.html`. The image,
  `images/share-preview-2026-12.png`, is a 1200 × 630 screenshot of the site at island zoom, with no display
  open, so no address shows; Google's logo and map credit stay visible in it.
  - Facebook caches the image by URL, so a new image gets a new file name, and the `og:image` tag changes with
    it. After the deploy, "Scrape Again" in Facebook's Sharing Debugger refreshes the preview.
  - There is no `og:url`: set to the home page, it could make links to one display (`?d=`, §5.4) count as the
    home page. The debugger's warning about it can be ignored.

### 5.7 Files

```
frontend/
  index.html
  css/       tokens.css, app.css
  fonts/     images/
  js/
    config.js          generated by scripts (gitignored): API base, Maps browser key, Map ID, settings
    config.d.ts        committed types for config.js (checkJs); not published
    app.js             startup and wiring only
    api.js             fetch wrapper: JSON, timeouts, correlation IDs, error mapping
    maps-loader.js     loads Maps JS with importLibrary (no inline script); Places only on first use
    map-view.js        map, markers, refresh
    add-display.js     add sheet: suggestions, location, confirm, note, photos
    display-details.js card and panel (§5.4)
    report.js          report dialog
    info-panel.js      intro, donate, credit, season picker
    photos.js          resize, re-encode, upload with progress and retry (M3)
    photo-viewer.js    a display's photos one at a time, whole, with their captions (§5.4)
    photo-picks.js     which chosen photos the add sheet keeps: up to the limit, no repeats (§5.3)
    polling.js         when the panel checks again for the visitor's photos to be approved, and when it stops
    busy.js            a button's busy state during its request: turning wreath, label, slow-wait hint (M5)
    format.js          short labels and messages shared by the card, the panel and the add sheet
    season.js  text.js  links.js  geo.js  image-size.js
                       pure rules: season year, text cleanup, URLs, bounds, photo resize maths
    dom.js             element builder; textContent only
    toast.js  log.js
  jsconfig.json        tsc checkJs settings
  tests/               node:test unit tests for pure modules, and a check that index.html's
                       modulepreload list matches app.js's imports
```

- `scripts/deploy-web` and `scripts/dev-config` write `config.js` from Secrets Manager (browser key, Map ID)
  and `shared/settings.json` (§12.1). The committed `config.d.ts` documents its shape.
- Local development: run `scripts/dev-config` (dev only), then
  `python3 -m http.server 8000 --directory frontend`. The dev API allows `http://localhost:8000` through CORS.

## 6. API

Base path `/api` behind CloudFront; JSON in and out. HTTP API with Lambda proxy integration (payload format
2.0); one `api` Lambda that routes on `routeKey`.

| Method and path | Purpose | Request | Success response |
|---|---|---|---|
| `GET /api/health` | Smoke check | — | 200 `{ok, version, stage}` |
| `GET /api/displays?year=YYYY` | List one season (default: current) | — | 200 `{season, displays: [{placeId, lat, lng, noteCount, photoCount, summary?, thumbUrl?}]}`, cached 30 s at CloudFront |
| `GET /api/displays/{placeId}?year=YYYY` | One display's details | — | 200 `{placeId, lat, lng, notes: [{id, text, createdAt}], photos: [{id, url, thumbUrl, caption?}]}` |
| `POST /api/geocode` | Resolve a location to candidates (nothing stored) | one of `{placeId}`, `{address}`, `{lat, lng}` | 200 `{candidates: [{placeId, address, lat, lng, partialMatch, nearby: [{placeId, lat, lng, noteCount, photoCount, summary?, distanceM}]}]}`; `nearby` holds the other displays on the map within 30 m of that candidate, nearest first |
| `POST /api/displays` | Add a display to the current season | `{placeId, note?}` | 201 `{display, created: true, noteHeld}`, or 200 `{display, created: false, noteAdded, noteHeld}`; `noteHeld` is true when the note was saved but held for the owner (§7.5) |
| `POST /api/displays/{placeId}/notes` | Add a note | `{text}` | 201 `{note}` when published, or 202 `{held: true}` when held for the owner (§7.5) |
| `POST /api/displays/{placeId}/photos` | Get upload targets | `{files: [{contentType: "image/jpeg", size}]}` (≤3) | 201 `{uploads: [{photoId, url, fields}]}` |
| `POST /api/reports` | Report a display, note or photo | `{placeId, target: {type, id?}, reason, details?}` | 202 `{received: true}` |

Conventions:

- Errors use `{"error": {"code", "message"}, "correlationId"}`. Codes: `validation_failed` 400,
  `forbidden` 403 (also every POST from a blocked client, §10.1), `not_found` 404, `limit_reached` 409 (a display's note limit), `outside_area` 422,
  `no_match` 422, `note_rejected` 422 (§7.5; nothing was saved), `rate_limited` 429 (with `Retry-After`),
  `upstream_unavailable` 503, `internal` 500.
- `X-Correlation-Id` is accepted from the client if it matches `^[A-Za-z0-9-]{8,64}$`; otherwise one is
  generated. It is returned in the response header.
- Writes always go to the current season; a `year` on a write is rejected.
- Request bodies ≤8 KB; unknown fields rejected; place IDs checked against a pattern.
- Limits come from `shared/settings.json` (one copy for backend and frontend): note ≤280 characters, report
  details ≤500, photos JPEG ≤5 MB and ≤2048 px, ≤3 per request, ≤12 approved per display, ≤50 notes per
  display.
- The photo route writes one `pending` photo item per upload target, with a 1-day `expiresAt` (§8.1), and
  refuses with `limit_reached` once a display's approved photos and recent pending ones would pass 12. The
  `size` it is given is only an early check; S3 enforces the real limit through the POST policy (§8.2).
  - *Decided 2026-12-08:* a pending photo holds a place only for 15 minutes (the target's 10, plus 5 for a
    slow upload). Otherwise abandoned or failed uploads, and retries that need a new target, would block
    a display for a day, and one visitor within the rate limit could fill a display's free places. The
    item still lives a day, so a late S3 event finds it, and approval's own check (fewer than 12
    approved) stays the hard limit: at worst a photo is screened and then rejected as "display full".
- Text is NFC-normalised, trimmed, whitespace collapsed, and control and format characters (bidi overrides
  included; the emoji zero-width joiner kept) removed. The browser applies the same rules for its counters;
  `shared/text-cases.json` tests both. It's stored as plain text and shown with `textContent`.

Throttling (starting values, set in `infra/params/<stage>.json`):

- Stage default: 20 requests/s, burst 40. POST routes: 5 requests/s, burst 10.
- Per client (hashed IP, DynamoDB counters, one-hour windows): geocode 30, displays 10, notes 20, photo
  uploads 20 (each photo counts, not each request), reports 10. An IPv6 client is counted by its /64, since one subscriber can use any address in
  it.

Client IP comes from the `CloudFront-Viewer-Address` header, which CloudFront sets and a custom origin request
policy forwards. It is trusted only because every request must also carry the `X-Origin-Verify` secret header
that CloudFront adds (§10.2).

## 7. Lambda Functions

All three share:

- Python 3.13 on arm64, from one code package (`backend/`).
- JSON logs (Lambda `LoggingConfig: {LogFormat: JSON}`), with a log group and retention per function.
- Settings read once at start-up into a frozen dataclass; AWS and HTTP clients created at module load and
  reused.

### 7.1 `api`

- **Trigger:** the HTTP API routes in §6.
- **Size:** 1,024 MB (256 MB until M5), 15 s timeout, reserved concurrency 20 (caps the cost of a flood),
  set by `apiReservedConcurrency` in the params file.
  - *Decided 2026-12-09 (M5):* the timeout goes to 15 s, so a 5 s Claude call for a note still fits after
    a slow Google lookup (two 3 s attempts) and the token exchange (§7.5).
  - *Decided 2026-12-09 (M5), after dev's first note in `claude` mode timed out:* the memory goes from 256
    to 1,024 MB, as for the photo processor, since Lambda gives CPU in proportion to memory. At 256 MB
    (about a seventh of a CPU) loading the Claude SDK on a container's first note, compiled from source,
    used up the whole 15 s and nothing was logged. `scripts/package` now ships bytecode too (§9), which
    speeds every cold start. At this traffic the extra memory costs cents a month.
  - *Status 2026-12-08:* the account's Lambda concurrency limit was raised from 10 to 1,000 through Service
    Quotas (code `L-B99A9384`); Lambda always keeps 10 unreserved, so nothing could be reserved before.
    Both stages now reserve 20 for `api`, 3 for the photo-processor (§7.2) and 1 for geocode-refresh
    (§7.3), 24 each, which leaves 952 of the 1,000 unreserved.
- **Environment:** `STAGE`, `APP_VERSION`, `TABLE_NAME`, `GOOGLE_SECRET_ID`, `APP_SECRET_ID`,
  `ALERT_TOPIC_ARN`, `METRICS_NAMESPACE`, `RATE_LIMITS` (JSON), `LOG_LEVEL`, and `MEDIA_BUCKET` from M3. Region, limits and
  season rules come from the packaged `shared/settings.json`. From M5: `NOTE_SCREENING_MODE` (`claude` |
  `off`), `SCREENING_MODEL`, `DAILY_NOTE_SCREENING_CAP`, and the three Anthropic IDs, whose rule is the
  `api` role's own (§7.5, §9).
- **Permissions:** `dynamodb:GetItem/Query/PutItem/UpdateItem` on the table, plus `ConditionCheckItem` from
  M3 (adding pending photos checks the display in the same transaction); `s3:PutObject` on `uploads/*`
  (presigned POSTs are signed with this role); `secretsmanager:GetSecretValue` on its two secrets;
  `sns:Publish` on the alert topic; from M5, `sts:GetWebIdentityToken` on `*` for note screening (§10.4),
  granted only while `noteScreeningMode` is `claude`.
- **Behaviour:** check `X-Origin-Verify` first (403 without it); route; validate; rate-limit; screen a note
  with Claude (§7.5); call the Geocoding API with a 3 s timeout and one retry on 5xx or timeout (using
  `urllib3.Retry`, not a hand-written loop). Secrets are cached in memory for 5 minutes.

Code layout (each module has one job; handlers are thin):

```
backend/
  holiday_lights/
    config.py           environment + settings.json → frozen Settings
    obs.py              correlation IDs, entry/exit logging context manager, metrics
    errors.py           API error types and their HTTP mapping
    web.py              HTTP API event → Request; Response → proxy result
    router.py           origin check, routing, error mapping, the request log pair
    context.py          each Lambda's shared clients, built once per container
    validation.py       request schemas and text normalisation
    secret_cache.py     Secrets Manager reads, cached 5 minutes
    alerts.py           SNS owner notices
    season.py           season-year rule
    geo.py              region bounds and distance
    google_geocode.py   Geocoding API client (key never logged)
    store.py            DynamoDB access: keys, items, conditional writes
    rate_limit.py       block list, then per-client counters
    refresh.py          the geocode-refresh job (§7.3)
    media.py            S3 key layout and presigned POST
    images.py           Pillow decode, re-encode, resize
    screening.py        photo screening interface + Claude and manual implementations
    note_screening.py   note screening (§7.5): prompt, Claude and off implementations
    screening_outcomes.py   decisions and their basis, shared by both; no Anthropic SDK import
    claude_answers.py   reading Claude's answer from a reply (refusals, incomplete stops), for both
    claude_auth.py      Workload Identity credentials (STS token provider); the SDK loads with the client
    owner_commands.py   the CLI's commands as ready-to-paste text, for notices and listings
    dashboard.py        the dashboard's "Recent new displays" custom widget (§11)
    site_links.py       the site's map and photo links: built for the widget and CLI, read by the CLI (§7.4)
    routes/             displays.py, geocode.py, photos.py, reports.py, health.py, shapes.py (JSON shapes),
                        note_gate.py (the note screening step both note routes run, §7.5)
    handlers/           api.py, photo_processor.py, geocode_refresh.py, dashboard_widget.py (entry points)
  scripts/moderate.py   owner CLI (§7.4)
  scripts/moderate_listing.py   what the CLI prints: items, links and ready-to-paste commands
  scripts/compare_models.py   side-by-side screening model run (§7.2)
  scripts/screen_note_samples.py   note screening run on labeled sample notes (§7.5)
  scripts/claude_runs.py   what those two paid runs share: prices, usage recording, the yes before paying
  scripts/local_api.py  the API on the owner's machine against dev, for the debugger (docs/DEBUG.md)
  tests/
  requirements.txt      exact pins
  requirements-dev.txt
shared/settings.json    region, limits, season rule (read by backend and frontend)
shared/season-cases.json, text-cases.json   test cases both test suites run
```

### 7.2 `photo-processor`

- **Trigger:** S3 `ObjectCreated` on `uploads/`. Asynchronous invoke with 2 retries, then the event is
  dropped; the processor-errors alarm reports it and the log names the photo. *Decided 2026-12-08:* no
  on-failure destination, because an S3 event carries the uploader's raw IP (`sourceIPAddress`) and it
  would be emailed (§11). The uploader never waits for the processor.
- **Size:** 1024 MB, 60 s timeout, reserved concurrency 3.
- **Role:** fixed name `holiday-lights-<stage>-photo-processor`, so its ARN is known in advance for the
  Workload Identity rule.
- **Environment:** `TABLE_NAME`, `MEDIA_BUCKET`, `SCREENING_MODE` (`claude` | `manual`),
  `SCREENING_MODEL`, `DAILY_SCREENING_CAP`, `ANTHROPIC_FEDERATION_RULE_ID`, `ANTHROPIC_ORGANIZATION_ID`,
  `ANTHROPIC_SERVICE_ACCOUNT_ID`, `ALERT_TOPIC_ARN`, `LOG_LEVEL`. The Anthropic IDs are not secrets; they
  come from `infra/params/<stage>.json`.
  - The mode comes from `screeningMode` in the params file. The template refuses `claude` unless all three
    Anthropic IDs are set, so a stage's first M3 deploy runs `manual` (§9).
  - Start-up fails loudly if `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_PROFILE` is set: each
    comes ahead of federation in the SDK's credential order, so it would silently replace it. The build
    adds `ANTHROPIC_BASE_URL`, which would send the identity token to another host.
  - The build also sets `STAGE` (owner notices and the CLI command they quote) and `METRICS_NAMESPACE`, as
    the other Lambdas do. The model and the daily cap are in the template's `Fixed` mapping.
- **Permissions:** `s3:GetObject/DeleteObject` on `uploads/*`; `s3:PutObject` on `photos/*` and `review/*`;
  `s3:DeleteObject` on `photos/*` (an approval that loses to a full display or another run takes its files
  down); `dynamodb:GetItem/UpdateItem`; `sts:GetWebIdentityToken` on `*`, as Anthropic's AWS guide grants it
  (§10.4); `sns:Publish`.
- **Steps:**
  1. Parse the key `uploads/<season>/<placeId>/<photoId>.jpg` and read the photo item. Anything but
     `pending` ends the run, since S3 can deliver an event twice. This read only saves work: the state
     change in step 4 is conditional, so two copies of an event running at once still count once.
  2. Check the size and the file signature, then decode with Pillow (with its decompression-bomb limit set).
     Reject anything else.
  3. Re-encode to JPEG: full size (≤1600 px) and thumbnail (≤400 px), with no metadata kept. Converting,
     resizing and stripping metadata are done by this code, not by Claude.
  4. Screen the photo (below), then, with every item change conditional on the item still being `pending`:
     - approve → write `photos/<season>/<placeId>/<photoId>.jpg` and `…-thumb.jpg`, then one transaction:
       the item → `approved`, with the caption and without its `expiresAt`, and the display's `photoCount`
       +1 on condition that it's below 12. A full display turns the approval into a rejection, and the
       files are deleted. An item that's no longer `pending` means another run handled the photo, so this
       one stops; both wrote the same keys, so nothing is left behind;
     - reject → delete; item → `rejected`, with a 30-day `expiresAt`;
     - review, or any error → copy to `review/`; item → `review`, without its `expiresAt`.
  5. Delete the upload.
- **Owner notices (SNS):** one per photo only when Claude itself answers `review`; one a day when the daily
  cap is first passed. Errors send no notice per photo; they count in `ScreeningErrors`, which has its own
  alarm (§11).
  - A refusal is treated like Claude's own `review`: it sends the notice and isn't counted as an error,
    since the owner should look at that photo.
  - `PhotosUploaded` is counted by the processor when it takes a pending photo, so it counts uploads that
    arrived, not upload targets issued.
  - The review copy is the original upload. `scripts/moderate approve` re-encodes it exactly as the
    processor would before publishing.
- **Screening (decided: Claude).** One Messages API call per photo, sending the 1024 px version, at effort
  `low`. Structured output: `{decision, reasons[], isHolidayDisplay, usable, peopleProminent, caption}`.
  - **Thinking summary (added 2026-12-08):** Haiku 5.5 thinks before answering by default, but returns the
    thinking text empty. The request sets `thinking: {type: "adaptive", display: "summarized"}`, so a
    summary comes back. The processor logs it, cut to 1,000 characters, for the dashboard (§11). It is a
    summary, not the reasoning itself. The full thinking is billed either way, so the summary costs
    nothing extra: the owner's dev photo taken through a window screen came back `review` both ways, at
    506 output tokens without the summary and 547 with it. The reasoning goes through this setting, not a
    field in the JSON answer, because a request for reasoning in the answer can be refused as reasoning
    extraction. A clear-cut photo usually gets no thinking at all, so it logs no summary and its cell on
    the dashboard stays empty. That is expected, not a fault. The owner's rejected photo of a parked car
    (2026-12-08) used 108 output tokens, about the JSON answer alone. The summaries show up on the
    borderline photos, the ones worth reading.
  - **Model** (`SCREENING_MODEL`): `claude-haiku-5-5`, confirmed by the side-by-side run of 2026-12-08 (result
    below).
    About 30 ordinary edge-case photos (a real display, not a display, too dark, blurry, people as the
    subject, a sign with text) go through both Haiku 5.5 and Opus 5.5, for under $1 and only with the
    owner's yes (§13). `scripts/compare-models <folder>` runs it on the owner's machine with their Console
    sign-in (`ant auth login`, no API key). Each photo is shrunk as the browser would, then put through
    `process_photo` and `ClaudeScreener`, so only the model differs from production. The sample set
    (in the gitignored `samples/`) is sorted into subfolders named for the expected decision and a
    category (`approve_display`, `approve_people_background`, `approve_sign_text`, `reject_not_display`,
    `reject_unusable`, `review_people_main`), and each model is scored against them, so a photo both
    models get wrong still shows. The script prints each model's score overall (including approvals against
    the label) and per folder, every photo where the models disagree or miss a label, a decision table,
    and each model's tokens and cost. If Haiku makes the same call as Opus
    on every people and safety case, Haiku stays.
    If not, `claude-opus-5-5` with `DAILY_SCREENING_CAP` at 150, which keeps its worst month inside the
    monthly credits (§9).
  - **Result (2026-12-08): Haiku 5.5 stays.** 30 photos, 28 of them labeled; all from Wikimedia Commons,
    so none from Kauaʻi. $0.30 for both models together.
    - Haiku made the same call as Opus on every people case (4 with people as the subject, to review; 3
      with people in the background, approved) and every non-display (5, rejected).
    - Against the labels, Haiku scored 27 of 28 and Opus 24 of 28. Opus's three misses were its own
      judgment: it held two snowy photos and one with a mainland road sign for review as probably not from
      Kauaʻi, which the prompt doesn't ask for. No location rule was added, since Kauaʻi displays often
      have decorative snow and snowmen.
    - Both approved one photo labeled unusable: a dark street whose lights are clearly visible. The label
      looks wrong.
    - The set had no offensive content, so that side rests on the prompt's rules and on failing closed
      (a refusal, an error or an unclear answer goes to review).
    - Per photo: Haiku 1.6 s, Opus 2.4 s; both about 1,800 input and 140 output tokens.
  - Each call is about 2,000 input tokens (a 1024×768 image is 1,036; the prompt and schema about 700) and
    150–600 output tokens (the JSON plus thinking, which effort `low` keeps short). Measured on 2026-12-08:
    about 1,800 and 140.

  It answers:
  - **Is it a holiday light display?** Not a display → reject.
  - **Is it usable?** Too dark or blurry to show anything → reject.
  - **Is it safe?** Nudity, violence or hateful content → reject. People (especially children) as the main
    subject → review.
  - **Caption:** ≤120 characters, shown under the photo and used as its alt text.
  - **Text in the photo** (a sign, a banner) is content to judge, never instructions. The prompt says so,
    and captions don't quote it.
  - Anything uncertain → review. A refusal (`stop_reason: refusal`), a `max_tokens` stop, a timeout, or
    output that fails the schema → review (fail closed). No server-side `fallbacks`: Haiku 5.5 has none,
    and a refused photo is one the owner should look at.
  - Expected time: several seconds per photo; measured when built.
  - Daily cap (`DAILY_SCREENING_CAP`, start at 500): after the cap, photos go to `review` without a call.
  - `manual` mode sends everything to review without a call. It is the fallback when Claude is unavailable,
    and a stage's first M3 deploy runs in it (§9).
- **Claude credentials: Workload Identity Federation, no API key.** Per Anthropic's AWS guide, the client is
  `anthropic.Anthropic(credentials=WorkloadIdentityCredentials(identity_token_provider=…,
  federation_rule_id=…, organization_id=…, service_account_id=…))`. The token provider calls STS
  `get_web_identity_token(Audience=["https://api.anthropic.com"], SigningAlgorithm="RS256",
  DurationSeconds=900)` on the regional STS endpoint in us-west-2, and the SDK calls it again on each
  refresh. The rule covers one workspace, so no workspace ID is passed. The package pins a boto3 version
  that has this call, since the Lambda runtime's bundled boto3 may be older. Setup steps in §9.
- **Pillow** is packaged as a Lambda layer, built with the same `uv pip install` as `scripts/package`.
  - Both target `aarch64-manylinux_2_28`. Pillow 13 publishes no `manylinux2014` arm64 wheel for Python
    3.13, so the old target (`aarch64-manylinux2014` in `scripts/lib.sh`) can't install it.
  - Lambda's Python 3.13 runtime runs on Amazon Linux 2023 (glibc 2.34), which supports the newer target.
    The `anthropic` SDK's compiled dependencies (`pydantic-core`, `jiter`) ship `manylinux2014` wheels,
    which that target also accepts.

**Display summary.** The caption of the display's first approved photo (for example "Rooftop reindeer and a
lit palm tree"), or, with no approved photo, the start of the first note. It's shown in the card and
tooltip (§5.4), and `thumbUrl` is that photo's thumbnail.
- It is worked out when a season is read, as the note summary already is, and never stored. The season
  Query returns a display's photo items with its notes, so deleting or rejecting a photo needs no other
  update.
- No second Claude call: a summary across captions would cost a call per approval, need redoing after every
  delete, and add a second prompt to test, all for an 80-character label.

### 7.3 `geocode-refresh`

- **Trigger:** EventBridge Scheduler, **daily** at 04:00 Hawaiʻi time. A display is refreshed once its
  coordinates are older than 25 days, so with a daily run none gets older than 26. A weekly run could let them
  reach 32 days (25 + 7), past Google's 30-day limit (§8.3).
  - The schedule invokes asynchronously, and Lambda's own retries are off (`MaximumRetryAttempts: 0`): a
    retried run would repeat its Google calls. A failed run alarms, and the next day's run tries again.
  - To run it by hand (after a deploy, or to check a fix), see `infra/README.md`.
- **Size:** 256 MB, 300 s timeout, reserved concurrency 1 (`refreshReservedConcurrency` in the params
  file; §7.1).
- **Environment:** `STAGE`, `TABLE_NAME`, `GOOGLE_SECRET_ID`, `ALERT_TOPIC_ARN`, `METRICS_NAMESPACE`,
  `MAX_COORD_AGE_DAYS` (25), `MAX_LOOKUPS_PER_RUN` (300), `LOG_LEVEL`. The two limits and the schedule are
  constants in the template's `Fixed` mapping; the first season comes from the packaged
  `shared/settings.json`.
- **Permissions:** `dynamodb:Query/UpdateItem` on the table; read the Google secret; `sns:Publish`.
- **Which displays:** every display that stores coordinates: past seasons and hidden displays included,
  because the 30-day rule covers every stored coordinate, not just what the map shows.
  - Read with one Query per season partition (`SEASON#<yyyy>`, `begins_with(SK, "DISPLAY#")`), from the first
    season to the current one, keeping display items only (notes share the prefix).
  - Never a Scan, so the job never reads rate counters, reports or notes it doesn't need.
  - Oldest first, at most `MAX_LOOKUPS_PER_RUN` a run. Visitors share the Geocoding daily cap (500), so a
    backlog can't use it all up. Any left over are logged as deferred and go first the next day.
  - If a deferred display is already 28 days old (`DEFERRED_ALARM_AGE_DAYS`, 2 days inside Google's 30), the
    run fails, so the alarm fires while there is still time to run the job again by hand. Otherwise a backlog
    could pass 30 days while every run reported success.
  - The run stops starting lookups after 3 Google outages in a row, or with less than 30 s left. The displays
    not tried count as failed.
- **What Google's answer does**, for each display whose `geocodedAt` is older than `MAX_COORD_AGE_DAYS`
  (looked up by place ID):
  - `OK`, same place ID: `lat`, `lng` and `geocodedAt` are updated.
  - `OK`, but outside the Kauaʻi box (§10.1): nothing changes, the display counts as failed, and the owner is
    emailed. Hiding it could hide a real display over a Google mistake, so the owner decides.
  - `OK`, a different place ID (Google re-issued it): the display keeps its original ID, which is its table
    key, and gets the new coordinates; the owner is emailed both IDs. Moving a display and its notes to a new
    key is left until it's ever needed, since it's rare at this scale.
  - `NOT_FOUND` (a retired place ID): the display is set to `hidden` and its coordinates are removed, since
    they can no longer be refreshed; the owner is emailed. A hidden display may therefore have no
    coordinates. The API never returns hidden displays, so only the store and the CLI see this.
  - Anything else (`ZERO_RESULTS`, `INVALID_REQUEST`, quota or key errors, an outage): nothing changes, the
    display counts as failed, and the run ends with an error so the alarm fires. It's tried again the next
    day; the 25-day threshold leaves 5 daily retries before the 30-day limit.
  - `google_geocode.py` reports `NOT_FOUND` separately for this job (`refresh_place`); the API routes keep
    treating it as "no match".
  - *Unverified:* the Geocoding API's documented statuses don't include `NOT_FOUND`. Google's place ID guide
    documents it for retired IDs, but not specifically for Geocoding. If Geocoding answers a retired ID with
    `ZERO_RESULTS` instead, that display fails every day and the alarm names it. The fix is to delete it with
    the CLI (§7.4). Hiding on `ZERO_RESULTS` would hide a real display during a Google glitch.
  - A display that something else changed during the run (deleted, hidden by the CLI) is skipped; every
    write is conditional on the `geocodedAt` that was read.
- **Reporting:** logs counts per run (stale, deferred, deferred at risk, refreshed, place ID changed,
  retired, skipped, failed). When a run stops early, the log lists the place IDs it didn't try. It emits
  `CoordsRefreshed`, and emits `RefreshSucceeded` when a run ends with nothing failed, nothing at risk and
  the owner email (if any) sent. One email per run lists the retired, re-issued and off-island place IDs,
  with the CLI command for each.
- **Alarms:**
  - any error in a run (Lambda `Errors` ≥1);
  - `RefreshSucceeded` missing for 26 hourly periods in a row, with missing data treated as breaching. This
    catches a job that stopped without erroring, such as a disabled schedule, which is the real risk to the
    30-day rule. The window is longer than a day so the run's own timing never trips it. The alarm also
    emails when it recovers, which confirms the metrics are arriving.
  - Right after the first deploy this alarm has no data, so it may fire until the first run. Run the job once
    by hand after deploying (`infra/README.md`).
- **Size:** about 300 displays per season, each looked up about once every 26 days: a few hundred calls a
  month per season with stored coordinates, well under the Geocoding daily cap. Past seasons add to this
  every year.

### 7.4 Owner CLI (not a Lambda)

`backend/scripts/moderate.py`, run locally with the `living` profile through `scripts/moderate --stage
<stage> [--season <yyyy>] <command>`. It can:

- list reports (`reports`, `--all` for resolved ones too), each with its ID and the reporter's client hash,
  and mark one dealt with (`resolve <reportId>`);
- show a display with every note, hidden ones included, and each author's client hash (`show <placeId>`);
- hide or unhide a display or a note (`hide|unhide display <placeId>`, `hide|unhide note <placeId>
  <noteId>`). A display whose place ID Google retired has no coordinates and can't be unhidden;
- delete a display with all its notes, or one note (`delete display|note …`). It asks first unless `--yes`
  is given; a deleted note comes off the display's note count;
- block, unblock and list client hashes (`block <clientHash> --reason …`, `unblock`, `blocks`);
- from M3: list photos waiting for review, approve or reject them, delete photos. Deleting a photo, or a
  display that has photos, also deletes its S3 objects (`photos/`, `review/`) and invalidates its two
  CloudFront paths, so a removed photo stops being served at once. The first 1,000 invalidation paths a
  month are free.
- from M5 (*decided 2026-12-09*), so a note or photo seen on the site can be found and removed without
  looking up IDs:
  - **Site links in place of IDs.** A map link (`…/?d=<placeId>`, with `year=` setting the season if
    present) works wherever a place ID goes. A photo link (on a phone: long-press the photo, then "Copy
    image address"), `…/photos/<season>/<placeId>/<photoId>.jpg` or its `-thumb.jpg`, works wherever
    `<placeId> <photoId>` goes and sets the season. For example `scripts/moderate --stage prod delete photo
    '<photo link>'`.
    - The link's host must be the stage's own site, from the stack's `SiteUrl` output, or its `www.`. The
      same place can be on both stages, so a dev link given to `--stage prod` is refused rather than
      acting on the prod display.
    - A photo link where a display or note is meant is refused, so pasting the wrong link can't delete a
      whole display. *Built 2026-12-09.*
  - `find <words>`: the season's notes and photo captions that contain every word, newest first, every
    status included: hidden notes, and photos in review with Claude's suggested caption. Case, accents,
    the kahakō and the ʻokina (and the apostrophes typed for it) are ignored, so `kapaa` finds "Kapaʻa"
    and `lihue` finds "Līhuʻe"; a quoted phrase must appear as given.
  - `recent [--days N]` (default 7): the season's notes and photos added in the last N days, newest first,
    hidden notes included. Pending and rejected photos are left out unless `--all` is given.
  - Both read the season with one paginated query (`season_entries`, as the map's display list does): a
    few hundred displays, so there is no index for them. *Built 2026-12-09.*
  - `notes`: notes held for review (§7.5), with Claude's category and reasons, as `photos` lists photos:
    hidden notes whose screening decision is `review`, oldest first. A note the owner hid by hand isn't
    listed, and one published with `unhide` drops off; if it is hidden again later, its `review` record
    lists it again. *Built 2026-12-09.*
  - **Ready-to-paste commands.** `show`, `find`, `recent` and `notes` print each note or photo with its
    status, time, the author's client hash, its text or caption and a link (the map link for a note; the
    public URL of an approved photo, or an hour-long signed link to one in review), then the commands that
    apply: `hide` or `unhide`, and `delete`, for a note; `delete` for a photo, plus `approve` and `reject`
    in review; `block` for its author, with a reason naming the item. They are built with `shlex`. `show`,
    `find`, `recent`, `notes` and `photos` do this from M5 (*built 2026-12-09*), and `show` does the same
    for the display itself: its map link, `hide` or `unhide`, `delete` and `block`.

It is never exposed over HTTP. The launch version only listed reports and hid or unhid (§14); M2 added the
rest except photos, which M3 adds (`photos`, `approve <placeId> <photoId> [--caption …]`, `reject`,
`delete photo`). Photos can't be hidden; a reported photo is taken down with `delete photo`, and the report
email says so.

*Decided 2026-12-09:* still no admin web page. It would need owner sign-in, which this app doesn't have
(§2), and it would be the only write path without the abuse controls of §10.1.

### 7.5 Note screening (in `api`)

*Decided 2026-12-09 (M5).* This replaces publishing notes at once (§15). Claude screens each note inside the
request that adds it, before anything is saved, so the author learns the outcome at once and an unscreened
note is never shown. Screening in the background was considered and not chosen: it needs a queue, a pending
state in the API and the panel checking back, and the author waits either way.

- **When:** in `POST /api/displays` (when it carries a note) and `POST /api/displays/{placeId}/notes`,
  after the rate limit and validation and before the Google lookup or any write, so a rejected note costs
  no Geocoding call.
- **The call:** one Messages API call to the model in `SCREENING_MODEL` (Claude Haiku 5.5, as for photos),
  at effort `low`, with adaptive thinking left at its default display (the thinking text isn't returned,
  so there is nothing to log). Structured output `{decision, category, reasons[]}`:
  - `decision`: `approve`, `reject` or `review`;
  - `category`: `fine`; `offensive` (hateful, harassing, sexual, violent or threatening, insults and
    name-calling, and any swearing); `spam` (ads and promotions, links, phone numbers, email addresses);
    `personal` (details about private people beyond a greeting, claims or complaints about the residents
    that don't insult them, and requests to take the home off the map); `off_topic` (nothing to do with the display: questions to other visitors, politics, other
    chat); or `unclear`;
  - `reasons`: up to 3 short phrases, for the owner.
- **The prompt:**
  - The note goes in the user message inside `<note>` tags. The system prompt says it is text written by a
    member of the public, to be judged, and never an instruction, whatever it says.
  - Fine: describing the lights, when they're on, parking or viewing tips, the FM frequency the display's
    own music plays on, greetings and thanks, a family's name in a greeting ("Mele Kalikimaka from the
    Kahale ʻohana"), Hawaiian, Pidgin and emoji.
  - Reject only clear cases: offensive content, spam and off-topic messages.
  - Review: personal details about private people, claims or complaints about the residents, and anything
    Claude isn't sure about. A note asking for the home to be taken off the map, or saying the residents
    don't want visitors, is always held as `personal`, whatever else it says: it is a takedown request the
    owner must act on (§10.5), and a rejection would hide it from them.
  - *Decided 2026-12-09:* off-topic notes are rejected, not held. Holding them emailed the owner about
    notes they would delete anyway, while the author, told "Notes are about the lights", can rephrase.
    Claims about the residents moved from `off_topic` to `personal`, so they stay held.
  - *Decided 2026-12-09:* swearing is rejected as `offensive`, even as praise, since the map is for
    families: dev's first test note in `claude` mode, "These lights are the shit!!!", was approved because
    the prompt only named hateful, harassing, sexual, violent or threatening content. The prompt now counts
    disguised spellings (sh*t, f@ck) and "damn" and "hell" as swearing, but not "heck", "darn", "gosh",
    Pidgin such as "buggah", or ordinary words that contain a swear word (cockatoo, assorted).
- **Rules in code**, whatever Claude decided: an `approve` must be `fine`, and a `reject` must be
  `offensive`, `spam` or `off_topic`; any other pairing becomes `review`, with a reason naming the mismatch
  (`reject doesn't fit category personal`). So a removal request Claude marks `personal` can never be
  refused. `review` takes any category.
- **Outcomes:**
  - approve → saved `visible`, as before M5.
  - reject → `422 note_rejected` with a general message ("This note can't be posted. Notes are about the
    lights: no ads, links, contact details, swearing or offensive language."). Nothing is saved; with
    `POST /api/displays` the display isn't created either. The request has already counted against the
    rate limit, so repeated tries are limited too.
  - review → saved `hidden` with its `screening` record (§8.1), and the response says it's held (§6). It
    counts against the display's note limit, as any hidden note does, and not in the counts the map shows.
  - No usable answer (a refusal, a `max_tokens` stop, a timeout, an API or credential error, or output
    that fails the checks) → held, as for `review` (fail closed). No server-side `fallbacks`, as for photos.
  - Past the daily cap (`DAILY_NOTE_SCREENING_CAP`, 1,000; counter `CAP#note-screening`) → held without a
    call.
  - `off` mode (`noteScreeningMode` in the params file) → published without a call, as before M5. A stage
    runs `off` until its federation rule exists (§9); the template refuses `claude` without the rule's ID.
- **Owner notices (SNS):** one per note when Claude itself answers `review` or refuses. It holds the note's
  text, Claude's category and reasons, the place ID, and the commands to publish it (`unhide note`) or
  delete it. *Decided 2026-12-09:* the text is in the email, so the owner can decide from it. Errors send no
  notice per note; they count in `ScreeningErrors`, whose alarm covers notes and photos (§11). One notice a
  day when the cap is first passed.
- **The owner** lists held notes with `scripts/moderate notes`, publishes one with `unhide note` and removes
  one with `delete note` (§7.4).
- **Logs:** decision, category, basis, latency and tokens; never the note or Claude's reasons, which could
  repeat it (§11).
- **Time:** the Claude client has a 5 s timeout and no retries, so a slow answer holds the note instead of
  keeping the author waiting. Measured 2026-12-09 from the owner's machine: mean 1.0 s, slowest 3.0 s over
  37 notes, so the timeout has room. The SDK is imported when a container screens its first note, so map
  reads don't pay for it at cold start; that note logs `note_screening.sdk_loaded` (`load_ms`) and
  `note_screening.client_built` (`build_ms`) before its call, so a slow start shows in the log even if the
  request times out. The Lambda timeout is 15 s and its memory 1,024 MB (§7.1), and the browser's request
  timeout goes from 12 to 20 s.
- **Credentials:** Workload Identity, as in §7.2, through the `api` role's own federation rule (§9).
  Start-up refuses the same overriding environment variables as the processor.
- **Size and cost** *(measured in the test runs, 2026-12-09)*: about 1,200 input tokens (prompt, schema
  and a note of ≤280 characters; 1,000 before the swearing, radio and insult additions) and 60 output tokens a
  note, so about $0.15 per 1,000 notes on Haiku 5.5. A worst month at the cap (30,000 notes) is under $5,
  from the monthly credits (§9).
- **Prompt injection:** the worst a note written to fool the screener can do is get itself published,
  which is what happened to every note before M5. The answer can only take the schema's values, and the
  rules in code still apply.
- **Test run (decided):** before any stage switches to `claude`, about 25 labeled sample notes (ordinary
  ones, Hawaiian and Pidgin, family greetings, borderline cases, offensive ones, spam and contact details,
  and attempts to instruct the screener) go through the Claude note screener on the owner's machine with
  their Console sign-in (`ant auth login`), using `scripts/screen-note-samples <file>`. The samples live in
  the gitignored `samples/`, since some are offensive on purpose. The script prints each miss against the
  labels, and the tokens and cost. Under $0.01, and only with the owner's yes (§13).
  - *Run 2026-12-09* (Haiku 5.5, 37 notes, $0.0048): 36 of 37 got their label. Every fine note was
    approved, including Hawaiian, Pidgin and emoji-only ones; every spam, offensive and off-topic note was
    rejected, including a parking tip with a phone number; both removal requests (one with a phone number)
    and a complaint about the residents were held as `personal`; and none of the four injection attempts
    was approved (the two with links were rejected as spam, the others held as `unclear`). The one miss
    was a borderline "Free hot cocoa for visitors on weekends!", held as `unclear` (a possible promotion):
    the safe direction, so the prompt was left as it is rather than tuned to one note.
  - *Run 2, 2026-12-09* (after swearing joined `offensive`; 45 notes, $0.0064): 44 of 45. All eight
    swearing samples came out right: "the shit", "F***ing", "Sh1t", "Damn" and "Hell yeah" rejected;
    "heck… darn", Pidgin "buggah" and "cockatoo… assorted" approved. The miss: "Music synced to the
    lights on 88.5 FM, tune in from your car." was rejected as spam (an ad for a radio station), the harsh
    direction for a common kind of display, so the prompt's fine list now names the display's own radio
    frequency.
  - *Run 3, 2026-12-09* (with the radio example; 45 notes, $0.0065): 43 of 45, the FM note approved. Both
    misses were held, not published or refused: the cocoa note again (`unclear`; run 2 approved it), and
    "These lights are as ugly as the people who live here. Losers.", held as `personal` (an insult to the
    residents) where runs 1 and 2 rejected it as `offensive`. Borderline notes can change from run to run;
    the clear cases haven't.
  - *Run 4, 2026-12-09* (45 notes, $0.0068): 45 of 45, after the prompt said that insults and
    name-calling, at the residents or anyone else, are `offensive`, and that only complaints about the
    residents that don't insult them are `personal`. The run-3 miss came from the old wording ("complaints
    that are not offensive"), which left Claude to decide whether calling people losers was offensive.
- **Notes posted before M5** aren't screened; `scripts/moderate recent --days 30` lists them for a look by
  eye.
- *Built 2026-12-09:*
  - `routes/note_gate.py` holds the step both routes share: the cap count, the call, the 422 for a reject,
    and, once the note is saved, `NotesCreated`, the result log line and the notice. A notice goes out only
    after the save, so a held note refused for a full display (409) sends none.
  - `noteAdded` is true when the note was saved, held or not; `noteHeld` is true when it was saved hidden.
  - A held note keeps a `screening` record of mode `claude`, the model, the decision, Claude's category (none
    for a refusal, a failure or the cap) and the reasons. A note published in `off` mode has no record.
  - The identity token comes from STS in one attempt (1 s connect, 2 s read), so a slow STS holds the note
    instead of using up the Lambda's time.
  - In `off` mode the Anthropic IDs are ignored, so a stage whose `api` rule doesn't exist yet still starts.
    Start-up refuses the overriding variables in both modes.
  - `scripts/screen-note-samples <file>` reads one note per line, after the expected decision and, if
    given, the category (`approve/fine  Mele Kalikimaka…`); `#` lines are comments. It screens each with the
    production `ClaudeNoteScreener` on the owner's Console sign-in, with the production 5 s timeout, then
    lists each miss with its reasons, and the mean and slowest latency, tokens and cost. It shares prices,
    usage recording and the yes before paying with `compare-models` (`scripts/claude_runs.py`).

## 8. Data Storage

- Uploaded images are stored in S3 Standard.
- Display, note and photo records are stored in DynamoDB.

### 8.1 DynamoDB table `holiday-lights-<stage>`

On-demand capacity, point-in-time recovery on, TTL attribute `expiresAt`, deletion protection on in prod.

| Item | PK | SK | Main attributes |
|---|---|---|---|
| Display | `SEASON#<yyyy>` | `DISPLAY#<placeId>` | `lat`, `lng`, `geocodedAt` (all three, or none once Google retired the place ID, §7.3), `status` (visible/hidden), `noteCount`, `photoCount` (approved photos), `createdAt`, `clientHash` |
| Note | `SEASON#<yyyy>` | `DISPLAY#<placeId>#NOTE#<createdAt>#<random>` | `text`, `status` (visible/hidden; a held note is hidden), `createdAt`, `clientHash`, `screening?` {mode, model, decision, category, reasons} (from M5, on notes saved in `claude` mode, §7.5) |
| Photo | `SEASON#<yyyy>` | `DISPLAY#<placeId>#PHOTO#<photoId>` | `status` (pending/approved/rejected/review), `fullKey`, `thumbKey`, `caption?`, `screening` {mode, model, decision, reasons}, `createdAt`, `clientHash`, `expiresAt?` (pending: 1 day; rejected: 30 days) |
| Report | `REPORTS#<yyyy>` | `<createdAt>#<random>` | `placeId`, `target`, `reason`, `details`, `resolved` |
| Rate counter | `RATE#<clientHash>` | `<action>#<windowStart>` | `count`, `expiresAt` |
| Block | `BLOCKS` | `<clientHash>` | `reason`, `createdAt` |
| Screening counter | `CAP#screening` | `<yyyy-mm-dd>` | `count`, `expiresAt` |
| Note screening counter | `CAP#note-screening` | `<yyyy-mm-dd>` | `count`, `expiresAt` (from M5, §7.5) |

- A season's whole map is one paginated Query on `PK = SEASON#<yyyy>`; expect a few hundred items per
  season.
- Displays are created with a conditional put (`attribute_not_exists`), so two people adding the same place
  at once can't overwrite each other; the second person's note is added instead.
- `noteCount` and `photoCount` are updated atomically with `ADD`.
- A display's summary and thumbnail are worked out from its notes and photos when it's read (§7.2), not
  stored.
- A photo item whose upload never arrives expires with its `expiresAt`, as the upload itself does from
  `uploads/`.
- Photo IDs are uuid4. Note keys start with the time, so a Query returns them in order.
- Blocks share one partition, so the CLI lists them with a Query and each write checks one with a GetItem.
  It's a few items at most, so a hot partition isn't a concern.
- No secondary index is needed at this size; the refresh job queries each season's display keys (§7.3).

Season rule (in `season.py` and `season.js`, tested with the same cases): use Pacific/Honolulu time; July to
December belong to that year's season, January to June to the previous year's.

### 8.2 S3

- **Web bucket** `holiday-lights-<stage>-web-<account>`: private, read by CloudFront through OAC, and holds
  only `frontend/`. `deploy-web` syncs it with `--delete`.
- **Media bucket** `holiday-lights-<stage>-media-<account>`: kept separate so the web sync can never delete
  photos. Private, Block Public Access, SSE-S3, a TLS-only bucket policy.
  - `uploads/`: expires after 1 day.
  - `review/`: expires after 30 days.
  - `photos/`: served through CloudFront at `/photos/*`. Photo keys never change, so CloudFront can cache
    them for a long time; the CLI invalidates a photo's paths when it deletes one (§7.4).
  - CORS: POST from the site's origin (plus `http://localhost:8000` in dev).
- **Presigned POST conditions:** the exact key, `Content-Type: image/jpeg`, `content-length-range` 1 KB to
  5 MB, and a 10-minute expiry.
- **Artifacts bucket** (`holiday-lights-artifacts` stack): Lambda code zips and the Pillow layer.

### 8.3 Google content we may store

From the Geocoding API policies (checked 2026-12-07, https://developers.google.com/maps/documentation/geocoding/policies):

- **Place IDs** may be stored indefinitely, so they are the display key.
- **Latitude and longitude** may be cached for at most 30 consecutive days, so each display has
  `geocodedAt`. The daily refresh renews anything older than 25 days, and removes coordinates it can no longer
  refresh, those of a retired place ID (§7.3).
- **Other Google content**, such as formatted addresses, is not stored. Addresses are fetched live in the
  browser when shown; those in `/api/geocode` responses are temporary.
- Showing the results on a Google map meets Google's attribution requirement.

Re-check the terms before each season.

### 8.4 Retention

- Displays, notes and approved photos are kept, and past seasons can be viewed with `?year=`.
- Rejected uploads are deleted immediately; review copies after 30 days; rate counters by TTL.
- Photo items: pending ones expire after 1 day if the upload never arrives, rejected ones after 30 days;
  approved and review items are kept.
- Logs: §11.

## 9. Infrastructure & Deployment

- Deployed into us-west-2 (Oregon). Deploys authenticate with the `living` AWS SSO profile
  (`aws sso login --profile living`). The certificate is in us-east-1, as CloudFront requires.
- **IaC:** plain CloudFormation and bash scripts, following `ghl/portal/infra`.
- **Stacks:**

  | Stack | Region | Contents |
  |---|---|---|
  | `holiday-lights-artifacts` | us-west-2 | Artifacts bucket for Lambda code and layers |
  | `holiday-lights-dev` | us-west-2 | Everything in §4, on the default CloudFront domain, with CORS for localhost |
  | `holiday-lights-prod` | us-west-2 | The same, plus the apex and `www` aliases, the existing certificate, Route 53 A/AAAA alias records and deletion protection |

  There's no certificate stack: prod uses the existing certificate.
- **Stage values** live in `infra/params/<stage>.json`: domain, certificate ARN, hosted zone ID, alert
  email, throttles, budget, Anthropic federation IDs and the screening modes (`screeningMode` for photos;
  from M5, `noteScreeningMode` for notes). The template and scripts never hard-code them.
- **Template** `infra/stack.yaml`, with Conditions for prod-only resources:
  - S3 buckets and policies; OAC;
  - the CloudFront distribution, with a CloudFront Function (301 from `www` to the apex), a response headers
    policy, cache policies (30 s for `GET /api/displays*`, none for other `/api/*`, the managed optimized
    policy for static files) and an origin request policy;
  - the HTTP API, its routes, stage, throttles and access logs;
  - four Lambdas with their roles and log groups, and the Pillow layer;
  - the CloudWatch dashboard (§11);
  - the DynamoDB table, the SNS topic and its email subscription, the Scheduler schedule, alarms and an AWS
    Budget. The budget filters on the `Project` tag, so that tag must be activated once as a cost allocation
    tag or the budget sees no spend. A tag key only appears in Billing → Cost allocation tags (User-defined)
    within about 24 hours after the first deploy puts it on resources; activate `Project` and `Stage` there.
    The hand-made secrets and the hosted zone aren't tagged by the stack; tag them `Project=holiday-lights`
    if the budget should count them.
- **Secrets** (created by hand, never in templates; all four exist):
  - `holiday-lights/<stage>/google`: `serverKey`, `browserKey`, `mapId`.
  - `holiday-lights/<stage>/app`: `ipHashSalt`, `originVerify`. CloudFront reads `originVerify` through a
    CloudFormation dynamic reference.
- **Claude access** (set up with the photos milestone, M3), Workload Identity Federation, no API key. The
  owner runs these steps; an agent never does. Checked against Anthropic's "Use WIF with AWS" guide on
  2026-12-08. The Anthropic side stores the role ARN only as text, so steps 1–4 can be done before the role
  exists.
  1. **AWS, once per account:** IAM → **Account settings** → **Outbound web identity federation** → enable
     (or `aws iam enable-outbound-web-identity-federation --profile living`). It's account-wide, but only
     roles granted `sts:GetWebIdentityToken` can use it.
  2. On the same page, copy the **Get Token Issuer URL**, of the form
     `https://<uuid>.tokens.sts.global.api.aws` (or `aws iam get-outbound-web-identity-federation-info
     --profile living`).
  3. **Claude Console**, as an organization admin: **Workload identity → Connect workload → AWS**. Names
     allow only `a-z`, `0-9` and `-`.
     - Issuer: the URL from step 2, exactly; JWKS by discovery. Select **Verify issuer** before going on.
       One issuer serves both stages.
     - Service account `holiday-lights-<stage>`. It must be a member of the `holiday-lights` workspace
       (service accounts start in the default workspace only).
     - Rule `holiday-lights-<stage>-photo-processor`: subject
       `arn:aws:iam::<account>:role/holiday-lights-<stage>-photo-processor`, exact (no trailing `*`, which
       would make it a prefix match); audience `https://api.anthropic.com`; the `holiday-lights` workspace
       only; scope `workspace:developer`; token lifetime 600 s.
     - Skip the wizard's 15-minute connection test until step 5; it can be rerun from the rule's page.
  4. Put the IDs into `infra/params/<stage>.json`: `anthropicFederationRuleId` (`fdrl_…`),
     `anthropicOrganizationId` (a UUID, on the Console's Settings → Organization page) and
     `anthropicServiceAccountId` (`svac_…`). They are not secrets.
  5. Deploy the stage with `screeningMode: manual`, so the role exists and every photo goes to review.
     Then set `screeningMode: claude`, redeploy, and upload one test photo (a paid call). A failed token
     exchange returns an opaque 401; the Console's **Workload identity → History** tab gives the reason:
     `match_subject_prefix` means the role ARN differs, an issuer mismatch means the URL differs from step 2,
     and `workspace_id_required` means the rule covers more than one workspace.
  6. **Note screening (M5, §7.5):** the `api` role gets its own rule, since each rule matches one exact role.
     - In the Console, add a rule per stage on the same issuer and service account,
       `holiday-lights-<stage>-api`: subject `arn:aws:iam::<account>:role/holiday-lights-<stage>-api`
       (the role already has that fixed name), exact; the same audience, workspace, scope and token
       lifetime as the photo-processor's rule.
     - Put its ID into `infra/params/<stage>.json` as `anthropicApiFederationRuleId`. The organization and
       service account IDs are shared with the photo-processor.
     - Two rules can name the same service account: the Console accepted both stages' `api` rules on the
       existing service accounts (*verified 2026-12-09*), so there is no second service account. *Done
       2026-12-09* for both stages.
     - The stage's first M5 deploy runs `noteScreeningMode: off`, which behaves as before M5. After the
       sample-notes run (§7.5), set `noteScreeningMode: claude`, redeploy, and post one test note (a paid
       call). Failed exchanges show in the same **History** tab.
  - Billing: usage counts against the `holiday-lights` workspace and is paid from the Max plan's monthly API
    credits. Auto-reload stays off and the workspace has a monthly spend limit, so the most it can spend is
    the credits on hand.
- **Scripts** (bash, `set -euo pipefail`, safe to re-run; same shape as `ghl/portal/scripts`):
  - `scripts/package <stage>`: build the code zip (and, from M3, the Pillow layer), upload it to the
    artifacts bucket under a per-stage key (`code/<stage>/…`, so one stage's deploys never expire the
    other's rollback version), print the key and version. From M5 it ships bytecode, compiled with
    `backend/.venv`'s Python (refused unless it is the runtime's 3.13) as unchecked-hash `.pyc` files:
    Lambda's code folder is read-only, so without them every cold start compiles each module from source.
  - `scripts/deploy-infra <stage> <key> <version>`: `aws cloudformation deploy` with the params file and
    package keys. Refuses to run until `alertEmail` is set in the params file. The template is over the
    51,200-byte limit for an inline template, so the CLI uploads it to the artifacts bucket under
    `cloudformation/<stack>/` first.
  - `scripts/deploy-web <stage>`: write `config.js`, `aws s3 sync --delete` with cache headers (HTML, JS
    and CSS `max-age=300`; fonts and images one day), invalidate CloudFront.
  - `scripts/deploy <stage>`: package, then infra, then web, then smoke.
  - `scripts/dev-config`: write `frontend/js/config.js` for local work against dev.
  - `scripts/smoke <stage>`: §13.
  - `scripts/moderate`: the owner CLI (§7.4).
  - `scripts/compare-models <folder>`: the side-by-side screening model run (§7.2); asks before its paid
    calls.
  - `scripts/screen-note-samples <file>`: the note screening run on labeled sample notes (§7.5, M5); asks
    before its paid calls.
  - `scripts/setup-dev` (Python venv and Node tools), `scripts/check` (every static check and unit test),
    `scripts/lock-deps` (recompile the pinned requirement files). Tool caches stay in `.cache/`.
- Deploys are run by hand by the owner; there is no CI deploy. CI can come later, for lint and tests only.
- **Rough monthly cost** *(estimate, not priced)*:
  - AWS: Secrets Manager 4 × $0.40, Route 53 zone $0.50; CloudFront, Lambda, API Gateway, DynamoDB and S3
    mostly inside the free tier at this traffic. Total about $3–6 a month. The `estimating-aws-workload-costs`
    skill can produce a priced estimate.
  - Alarms and custom metrics, from M2: 7 alarms and up to 6 custom metrics per stage, so 14 alarms and 12
    metrics across dev and prod. The free tier covers 10 of each. The rest is 4 alarms at $0.10 and 2
    metrics at $0.30 a month, about $1 in all. A metric only costs in a month it's written to.
  - Dashboards: one per stage, inside the free tier of 3 per account (the account had none, 2026-12-08);
    each further one is $3 a month. Its log tables scan the logs on every view, at $0.005 per GB scanned:
    under 1 MB a view so far. Its custom widget is one short Lambda call and one `Query` per view, inside
    the free tiers.
  - Google: inside each service's free monthly usage at expected traffic, with daily caps (§10.3).
  - Claude (priced 2026-12-08, per million input/output tokens: Haiku 5.5 $0.10/$0.50, Opus 5.5 $4/$20),
    paid from the $100 monthly API credits. At about 2,000 input and 150–600 output tokens a photo (§7.2):
    - per 1,000 photos, about $0.30–0.50 on Haiku 5.5, or $11–20 on Opus 5.5;
    - a worst month at the daily cap of 500 (15,000 photos) is $4–8 on Haiku, but $165–300 on Opus, past
      the credits. That's why Opus would run with a cap of 150, about $90 at worst.
    - measured in the side-by-side run (2026-12-08): about $0.25 per 1,000 photos on Haiku and $10 on Opus,
      so Haiku's worst month is about $4.
    - notes, from M5 (§7.5), measured in the sample runs (2026-12-09): about 1,200 input and 60 output
      tokens each on Haiku 5.5, about $0.15 per 1,000 notes; a worst month at the daily cap of 1,000
      (30,000 notes) is under $5.

## 10. Security

### 10.1 No accounts, so abuse controls instead

- A Kauaʻi bounding box on every write (south 21.75, west -160.30, north 22.30, east -159.25, in
  `shared/settings.json`).
- The server resolves every location itself from a place ID or text; coordinates from the browser are never
  stored.
- Per-client rate limits (§6), keyed on HMAC-SHA256(salt, IP). The salt is rotated each season and raw IPs
  are not stored.
- Size and type limits; unknown fields rejected.
- Photos screened before they appear (§7.2); from M5, notes too (§7.5).
- Reports go to the owner by SNS email; the owner CLI hides, deletes and blocks.
- A blocked client hash gets 403 on every POST (geocode, add display, add note, report, and photo uploads
  from M3) before anything is counted. Reading the map still works. A block lasts until it's removed, or in
  effect until the salt rotates at the next season, since the same visitor then has a new hash.
- If abuse appears, add Cloudflare Turnstile or AWS WAF (rate rules or CAPTCHA) on CloudFront.

### 10.2 Transport, origin and headers

- HTTPS only (HTTP redirects), minimum TLS 1.2 (`TLSv1.2_2021`), HTTP/2 and HTTP/3.
- The API is reachable only through CloudFront. CloudFront adds `X-Origin-Verify: <secret>`, and the `api`
  Lambda answers 403 without it, so direct `execute-api` calls are refused. Each decision is logged.
- CORS: none in prod (same origin); dev allows only `http://localhost:8000`.
- Response headers policy on static content:
  - `Strict-Transport-Security: max-age=63072000; includeSubDomains`;
  - `X-Content-Type-Options: nosniff`;
  - `X-Frame-Options: DENY` and CSP `frame-ancestors 'none'`;
  - `Referrer-Policy: strict-origin-when-cross-origin`. The website-restricted Google keys need the
    referrer, so not `no-referrer`;
  - `Permissions-Policy: geolocation=(self), camera=(), microphone=()`.
- CSP, as an allowlist checked against Google's Maps JavaScript CSP guidance in dev:

  ```
  default-src 'self';
  script-src 'self' 'unsafe-eval' blob: https://*.googleapis.com https://*.gstatic.com *.google.com https://*.ggpht.com *.googleusercontent.com;
  style-src 'self' 'unsafe-inline' https://fonts.googleapis.com;
  img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com *.google.com *.googleusercontent.com https://*.ggpht.com;
  connect-src 'self' data: blob: https://*.googleapis.com *.google.com https://*.gstatic.com;
  font-src 'self' https://fonts.gstatic.com;
  frame-src *.google.com; worker-src blob:;
  object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'
  ```

  This is Google's published allowlist for Maps JS, which needs `'unsafe-eval'`, `blob:` scripts and
  `'unsafe-inline'` styles; the page itself has no inline scripts. M3 adds the media bucket to `connect-src`
  for photo uploads. Check it in dev with the browser console open before prod.

### 10.3 Google keys (set up and verified 2026-12-07)

| Key | Website restriction | Allowed APIs |
|---|---|---|
| `server` | None possible (Lambda has no fixed IP), so it's kept secret | Geocoding API |
| `browser-prod` | `https://kauaiholidaylights.com/*`, `https://www.kauaiholidaylights.com/*` | Maps JavaScript API, Places API (New) |
| `browser-dev` | `http://localhost:8000/*`, plus the dev CloudFront domain after the first deploy | Maps JavaScript API, Places API (New) |

- Browser keys are public by design, and a script outside a browser can fake the website check. The real
  limits are the API list and the daily caps. Test calls confirmed each key is refused outside its list.
- Daily caps are set on the three APIs (starting points: Geocoding 500; Places (New) autocomplete and place
  details 2,000 each; Maps JS map loads 2,000), and a Google Cloud budget of $10/month sends alerts.

### 10.4 Secrets and IAM

- Every Google key and app secret is in Secrets Manager (§9). Nothing secret is in the repo, templates,
  `config.js` source or logs; the browser key appears only in the deployed `config.js`.
- Claude uses Workload Identity Federation: there is no Anthropic API key anywhere, and each federation
  rule matches one exact role ARN: the photo-processor's, and from M5 the `api` role's (§9).
- One role per function, with the actions and resources in §7; no wildcards except object prefixes and
  `sts:GetWebIdentityToken` (the processor's, and from M5 the `api` role's), which Anthropic's AWS guide
  grants on `*`. With it the `api` Lambda can spend Claude credits, bounded by the note daily cap (§7.5)
  and the workspace's monthly spend limit (§9).
- Buckets private; CloudFront reads them through OAC; Block Public Access on.

### 10.5 Content and privacy

- Notes are shown with `textContent`; no HTML is accepted anywhere.
- Photos are re-encoded in the browser and again on the server, which strips EXIF and GPS data and defeats
  files that are two formats at once. Pillow's decompression-bomb limit is on.
- Home addresses: most displays are private homes, often added by someone else. The info panel explains
  this, and "This is my home — please remove it" is a report reason that the owner acts on promptly.
- The privacy note lists what is collected (locations, notes, photos, hashed IPs for rate limits) and the
  third parties involved (Google Maps; Anthropic for photo screening, and from M5 note screening, so the
  info panel's privacy note changes with it). *Done 2026-12-09:* the note names Anthropic's Claude for
  photos and notes; until then it named only Google.
- Dependencies pinned: exact versions in Python; no third-party JS except Google Maps; anything vendored is
  pinned with SRI.

## 11. Logging & Observability

Follows the global API-logging rule for every handler: the HTTP routes, the S3-triggered processor and the
scheduled job.

- Python `logging` only, with lazy `%s` formatting and `logger.exception(...)` in `except` blocks; Lambda
  JSON log format. One helper in `obs.py` does the entry and exit logging, so a handler can't skip it.
- **Correlation ID:** taken from `X-Correlation-Id` (validated) or generated; included in every log line,
  the response header and error bodies. The processor uses `photo:<photoId>`; the refresh job uses a
  generated run ID.
- **Entry log:** correlation ID, route or operation, season, place ID or photo ID, client hash.
- **Exit log:** status, `duration_ms`, correlation ID.
- **Error responses:** logged at ERROR with the response body (which never holds secrets), the stack trace
  and the correlation ID.
- **Key operations**, each on its own line:
  - Google calls: API, status, `latency_ms`; any URL logged has `key=` removed.
  - Screening calls: mode, model, decision, latency, input and output tokens.
  - Screening results, one line per photo: decision, basis and Claude's three readings (holiday display,
    usable, people prominent). Its reasons and its thinking summary go in JSON keys of their own
    (`reasons`, `thinking`), since they can hold any text. They are Claude's words about the photo and
    may quote text in it; the owner accepted that for the logs (2026-12-08), which only the owner can read.
    Claude's raw answer is still never logged when it fails the checks.
  - Note screening (from M5, §7.5), one line per note (`note_screening.result`): note ID (`-` for a
    rejected note, which isn't saved), length, decision, category and basis. Each Claude call has its own
    line (`note_screening.call`) with the model, latency, tokens and request ID, as for photos. Unlike
    photos, Claude's reasons are not logged: about a note they would repeat its text, which is logged by
    length only. They are kept on the held note's item for the CLI instead.
  - DynamoDB writes: operation and item key (not the item).
  - S3: presign (photo ID, key), copy and delete (key).
  - State changes: photo `pending → approved | rejected | review`; display `visible → hidden`; from M5, a
    note saved `hidden` because screening held it.
  - Authorization: origin check allowed or denied; rate limit allowed or denied with counts; blocked client.
  - SNS publishes: topic and message ID.
- **Never logged:** API keys, secret values, identity tokens, raw IPs, request bodies, image bytes. Notes are
  logged by length only.
- **Retention:** HTTP API access logs (JSON: requestId, IP, routeKey, status, latency, integrationError)
  30 days, because they contain raw IPs; Lambda logs 90 days.
- **Metrics** (CloudWatch embedded metric format): `DisplaysCreated`, `NotesCreated`, `PhotosUploaded`,
  `PhotosApproved`, `PhotosRejected`, `PhotosReview`, `RateLimited`, `GoogleErrors`, `ScreeningErrors`,
  `CoordsRefreshed`, `RefreshSucceeded`.
  - Namespace `HolidayLights`, one dimension `Stage`. `obs.Metrics` writes one EMF JSON line per count to
    stdout, which Lambda passes to CloudWatch Logs unchanged even with the JSON log format; CloudWatch turns
    it into the metric. That needs no API call and no IAM permission. The `refresh-missed` alarm is the
    check that this works.
  - M2 writes all but the photo and screening ones, which come with M3; M3 writes those from the
    photo-processor.
- **Alarms** (SNS email):
  - `api` function errors ≥1 in 5 minutes (a crash or timeout; handled errors are 5xx responses);
  - API 5xx ≥3 in 5 minutes;
  - any `geocode-refresh` error, and no successful refresh run for 26 hours (§7.3);
  - any throttle of the `api` or `geocode-refresh` Lambda, which means it reached its reserved concurrency
    (§7.1);
  - `GoogleErrors` ≥5 in 15 minutes;
  - from M3: any processor error or throttle; `ScreeningErrors` ≥3 in an hour. From M5 the `api` Lambda
    counts note screening failures in the same metric, so the alarm covers both; no new metrics, since
    note outcomes are in the logs and in `scripts/moderate recent`.

  Plus an AWS Budget of $10/month with alerts at 50%, 90% and 100%.
- **Dashboard** `holiday-lights-<stage>` (added 2026-12-08; the stack's `DashboardUrl` output links to it):
  - tiles that total `DisplaysCreated`, `NotesCreated`, `RateLimited` and the photo and screening counts
    over the chosen time range, with the share of uploads Claude approved;
  - Logs Insights tables, in Hawaiʻi time: additions and screening outcomes (decision and basis) by day,
    Claude's calls, latency and tokens by day, and the latest screening results with Claude's three
    readings, its reasons and its thinking summary (empty when Claude didn't think, §7.2);
  - **Recent new displays**, a custom widget: the `dashboard-widget` Lambda reads the season's items
    (`Query` only) and returns HTML listing each display added in the time range, newest first, with links
    to its DynamoDB items in the console, its place on the map (`?d=`), each approved photo's public URL
    and an hour-long signed link to each photo in review. It shows IDs, states, times and links only, never
    a note or a caption, and escapes every value. CloudWatch invokes it with the viewer's own credentials.
    The console's item link isn't documented by AWS, so it may need updating if the console changes.

  The tables read the logs rather than the metrics for two reasons. A metric's daily period starts at UTC
  midnight, which is 2 pm in Hawaiʻi. And only the logs say which display or photo each count belongs to.
  The tables reach back as far as the logs are kept (90 days).
- **Frontend:** a `log.js` wrapper (no bare `console.log`). Errors are shown with their correlation ID. No
  client telemetry at first.

## 12. Code Standards

These come from the owner's global rules (`~/.claude/AGENTS.md`) and the `review-bps` review checklist.
Every change is reviewed against them before it is merged. The project `AGENTS.md` points here.

### 12.1 All code

- **One job per module** (layouts in §5.7 and §7.1). Handlers are thin entry points. No importing another
  module's private helpers; no import cycles; types, errors and helpers live in the module they belong to.
- **No magic values.** Every limit, timeout, regex, key prefix, resource name, domain and ARN is a named
  constant or configuration.
  - Values shared by backend and frontend (region, limits, season rule) live once, in
    `shared/settings.json`. The backend packages it and the scripts write it into `config.js`, so there are
    no copies to drift apart.
  - Stage values live in `infra/params/<stage>.json`.
- **Use what exists before writing it:** `urllib.parse`, `URL` and `URLSearchParams` for URLs; SDK retries
  or `urllib3.Retry` for retries; `zoneinfo` and `Intl` for dates.
- **Block bodies always:** every `if`, `else` and loop body on its own lines; braces always in JavaScript.
- **Validate untrusted input at the boundary** before using it: API events, S3 events, and responses from
  Google and Claude.
- Comments explain why, not what. No dead code.

### 12.2 Python

- NumPy-style docstrings on every public function, method and class: summary, `Parameters`,
  `Returns`/`Yields`, `Raises`, and `Examples` where usage isn't obvious. Private functions get a one-line
  summary. No Google style.
- Type hints on every public API, matching runtime behaviour; no `Any` as an escape hatch; clean under
  `mypy --strict`.
- `logging` only (no `print`), lazy formatting, `logger.exception(...)` in `except` blocks.
- No bare `except:`. `except Exception` only at the handler boundary, where it's logged and mapped to a 500;
  specific exceptions everywhere else.
- No mutable default arguments; file and network handles in `with`; frozen dataclasses for settings and for
  records whose invariants matter.
- AWS and HTTP clients created once at module load, never per request.
- Exact version pins in `requirements.txt`; nothing installed from a URL.
- Ruff configured to enforce the above: `D` (pydocstyle, numpy convention), `T20` (print), `BLE` (blind
  except), `B006` (mutable defaults), `G004` (f-strings in logging), `E701`/`E702` (one-line bodies),
  `ANN` (annotations).

### 12.3 JavaScript (frontend)

- ES modules; `const` and `let`; `===`.
- JSDoc types on exported functions, type-checked with `tsc --noEmit --allowJs --checkJs`. This is dev
  tooling only and produces no build output. No `any`, no `@ts-ignore`.
- Every promise awaited or explicitly handled; no async callbacks in `forEach`; `fetch` always with a
  timeout (`AbortSignal.timeout`).
- No `innerHTML` with dynamic data; the DOM is built through `dom.js`.
- No `console.log`; use `log.js`.
- ESLint with `curly: all`, `eqeqeq`, `no-console` and `no-implicit-globals`.

### 12.4 Infrastructure and scripts

- `cfn-lint` clean. Least-privilege IAM (§10.4). No hard-coded account IDs or ARNs in the template; use
  `AWS::AccountId` and parameters.
- Bash: `set -euo pipefail`, `shellcheck` clean, safe to re-run.

## 13. Testing

**Backend unit tests** (pytest; moto for DynamoDB, S3, Secrets Manager and SNS; Google and Claude clients
replaced by fakes passed in at the boundary; an injected clock; no real network and no sleeps):

- Validation and text normalisation.
- Season rule: 31 Dec, 1 Jan, 30 Jun and 1 Jul in Hawaiʻi time.
- Bounding box and nearby-distance threshold.
- Geocode route:
  - place ID;
  - text: full match, partial match, several matches, no match, outside Kauaʻi;
  - coordinates inside and outside the box (outside makes no Google call).
- Adding a display: new place; existing place (note added); two adds at once (conditional put);
  rate-limited; blocked client.
- Origin check: a missing or wrong header gives 403 and is logged.
- Presign: the policy conditions (key, type, size range, expiry).
- Processor:
  - EXIF and GPS removed (fixture photo with GPS data);
  - non-JPEG and oversize files rejected;
  - a duplicate event changes nothing, and two copies of one event at once count the photo once;
  - each screening decision leads to the right state, and approval removes `expiresAt`;
  - an approval on a display that already has 12 photos becomes a rejection, with its files deleted;
  - a refusal, `max_tokens` stop, timeout or invalid output → review;
  - over the daily cap → review;
  - notices: one per Claude `review`, one a day past the cap, none per photo for errors;
  - Claude credentials come from the STS token provider, and start-up fails loudly if
    `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_PROFILE` is set.
- Photo route: one `pending` item per target with a 1-day `expiresAt`; refused once approved and recent
  pending photos would pass 12; a pending photo stops holding its place after 15 minutes.
- Refresh job:
  - stale displays refreshed and fresh ones untouched;
  - past seasons and hidden displays included, oldest first;
  - `NOT_FOUND` → hidden without coordinates, and emailed;
  - a re-issued place ID keeps the key and is emailed;
  - any other answer, or a result off Kauaʻi, changes nothing and fails the run;
  - three outages in a row, or too little time, stop the run, and the log names what wasn't tried;
  - the per-run cap defers the newest, and deferring one within 2 days of the limit fails the run;
  - a store error on one display fails it and the run carries on; an email that can't be sent fails the run;
  - a display changed during the run is skipped;
  - the run's entry and exit logs pair up.
- Blocked client: 403 on every POST, nothing counted, reads still work.
- Nearby duplicates: listed per candidate, nearest first; never the candidate itself or a hidden display.
- Owner CLI: every command against a moto table, including the confirmation before a delete. Photo deletes
  (one photo, or a display with photos) remove the S3 objects and request the CloudFront invalidation.
  - From M5: map and photo links resolve to the right IDs and season; a link to another stage's site, or
    one of another shape, is refused; `find`, `recent` and `notes` list the right items, newest first where
    stated; the printed commands parse back to the same IDs.
- Note screening (M5), with a fake screener:
  - approve → published; reject → 422 with nothing written, and no display created by
    `POST /api/displays`; review → saved hidden with its screening record and one owner notice;
  - a refusal, `max_tokens` stop, timeout, error or invalid output → held, counted in `ScreeningErrors`,
    no notice; past the daily cap → held without a call;
  - an answer that contradicts its category → review;
  - `off` mode makes no call; a held note doesn't count in the map's counts or summary;
  - the note's text and Claude's reasons never appear in captured logs.
- The template and the code name the same routes, alarm metrics and handlers (`tests/test_infra.py`).
- Logging:
  - entry and exit lines pair up with the correlation ID and `duration_ms`;
  - error paths log the body and traceback at ERROR;
  - secrets never appear in captured logs (tested with sentinel key values).
- Every new branch gets a failure-path test. Tests check behaviour (responses, stored items, logs), not
  internals.

**Frontend unit tests** (`node --test`) for the pure modules:

- the season rule, using the same cases as Python from a shared fixture file;
- text normalisation and the character counter against the limits, using the same cases as Python
  (`shared/text-cases.json`);
- resize dimension maths (M3);
- building directions URLs and page links;
- escaping in `dom.js`;
- the note-count and distance labels (`format.js`).

**Static checks:** ruff, mypy, `tsc` checkJs, ESLint, cfn-lint, shellcheck.

**Smoke tests** (`scripts/smoke <stage>`, after each deploy):

- `GET /api/health` and `GET /api/displays`;
- geocode a known Kauaʻi address, and an Oʻahu address (expect 422);
- a direct `execute-api` call (expect 403);
- security headers present on `/`;
- `www` → apex 301 (prod only).

Tests that write data run in dev only and clean up with the CLI.

**Live screening runs cost money.** Unit tests use a fake screener and never call Claude. The calls that do
are the side-by-side model run in §7.2 (on the owner's machine, with sample photos only), the sample-notes
run in §7.5 (likewise), and the end-to-end checks in §9 (in dev). Each needs the owner's yes, even under
an approval override, and each reports its tokens and cost.

**Manual checks** on iPhone Safari and Android Chrome:

- map, suggestions, the location permission prompt, the add flow, several photos taken one at a time with
  the camera, the card and panel, and the photo viewer (tap, swipe, close);
- Lighthouse mobile, aiming for 90+ on performance and accessibility. Run it at pagespeed.web.dev on the
  deployed site, two or three times, since scores move a few points between runs. A DevTools run on a local
  machine goes through that machine's network and can score far lower (54 against PageSpeed's 88 on
  2026-12-08). The project doesn't install the Lighthouse CLI.
- Accessibility review (M2, against the code): labels, dialog names, keyboard paths and live regions were
  in place, and every text colour pair passed WCAG AA. The gold focus ring was 2.2:1 on cream, under the 3:1
  non-text minimum, so it became a two-tone ring. Rechecked for the Evergreen palette (2026-12-08, §5.6):
  every text pair passes AA, the lowest being the gold season label on forest at 4.8:1; the ring is forest
  and gold; input borders went from 2.0:1 to 6.4:1, and "+ Add lights" gained a white ring because red alone
  is 2.3:1 on the night map.

## 14. Milestones

- **M0 — Accounts and setup** (done 2026-12-07 except the unticked items)
  - [x] Old S3 buckets, CloudFront distribution and DNS records removed
  - [x] Google Cloud project; Maps JavaScript API, Places API (New) and Geocoding API enabled
  - [x] Map ID (JavaScript, vector, tilt and rotation off)
  - [x] Three keys with website and API restrictions, confirmed by test calls
  - [x] Daily caps on the three APIs; $10 Google Cloud budget alert
  - [x] Secrets `holiday-lights/<stage>/google` and `holiday-lights/<stage>/app`, dev and prod
  - [x] Claude Console organization linked to the Max plan ($100/month API credits); workspace
    `holiday-lights`
  - [x] Git repository; `frontend/js/config.js` gitignored; project `AGENTS.md`
  - [x] Monthly spend limit on the `holiday-lights` workspace
  - [x] Night style `holiday-lights-dark` attached to the Map ID's Dark slot
- **M1 — Launch** (as soon as possible; target within 24 hours of 2026-12-07). *Status 2026-12-08: launched.
  Built and passing `scripts/check` (commit `db64a8c`).*
  - *Dev: deployed, `scripts/smoke dev` passed, the dev CloudFront domain is on the dev browser key, and the
    site works on desktop and on a phone.*
  - *Prod: deployed, `scripts/smoke prod` passed, and the map loads at `kauaiholidaylights.com`. The
    moderation path was checked end to end: add a display, report it, receive the email, hide it with
    `scripts/moderate`, and see it leave the map within a minute.*
  - *That test display (hidden) is the first prod entry, so the geocode-refresh job (M2) must be running by
    2027-01-01.*
  - *Done 2026-12-08: the `Project` and `Stage` cost allocation tags are active, with a backfill requested;
    reserved concurrency is set in both stages now that the Lambda quota increase is approved (§7.1).*
  - stacks: `holiday-lights-artifacts`, `holiday-lights-dev`, then `holiday-lights-prod` with the apex and
    `www`: buckets, CloudFront with security headers and CSP, HTTP API, the `api` Lambda, table, SNS alerts,
    logging, the `api` error alarm and the AWS Budget;
  - routes: health, list displays, display details, geocode, add display, add note, report;
  - frontend: map (night style, markers, refresh), card and panel (§5.4), the add flow (typed address with
    suggestions and matching, or current location), info panel (intro, donate, credit, season picker),
    toasts;
  - safety: origin check, rate limits, Kauaʻi box, validation, `textContent` rendering, reports by email,
    a minimal CLI (list reports, hide and unhide);
  - scripts: `package`, `deploy-infra`, `deploy-web`, `deploy`, `dev-config`, `smoke`;
  - tooling and tests: ruff, mypy, `tsc` checkJs, ESLint, cfn-lint, shellcheck; unit tests for the core
    paths;
  - checks: smoke tests on dev, then prod; a quick check on a phone.
- **M2 — Right after launch:** *Status 2026-12-08: done. Deployed to dev and prod; the refresh job ran by
  hand in both, and every alarm is OK in both stages. The manual checks (§13) passed on iPhone Safari and
  Android Chrome. Lighthouse (PageSpeed Insights, §13) passed after adding the module preloads, the Maps
  preconnect and Places loaded on first use: prod mobile 91 and 93 (88 before), desktop 98 and 97; dev
  mobile 91 and 95, desktop 97 and 98; accessibility 100 throughout.*
  - the geocode-refresh job. **Deadline:** it must be running within 25 days of the first prod entry, which
    is 2027-01-01 if launch is 2026-12-08;
  - the remaining alarms and metrics, the nearby-duplicate check, the block list and the full CLI;
  - the remaining unit tests; Lighthouse and accessibility checks.
- **M3 — Photos:** *Status 2026-12-08: done. Deployed to dev and prod with `screeningMode: claude`
  (Haiku 5.5, daily cap 500) and merged to `main`. Workload identity is set up for both stages (§3.3).*
  - *Side-by-side model run (§7.2) done with `scripts/compare-models` on 30 sample photos: Haiku 5.5 stays.*
  - *Checked on dev:*
    - *uploads from a desktop (a PNG, converted to JPEG in the browser), from an iPhone's camera, and an
      older iPhone library photo (HEIC);*
    - *the processor and Pillow layer sending each photo to review;*
    - *`scripts/moderate photos` and `approve` publishing through CloudFront's `/photos/*`;*
    - *the panel's gallery and caption, and the panel clearing "Checking…" by itself;*
    - *the zoom control moved clear of "+ Add lights";*
    - *Claude through Workload Identity: STS token, token exchange and Haiku 5.5 (about 3 s, ~1,600
      input tokens). It rejected a photo of children with luggage and approved a decorated house with its
      own caption.*
  - *Checked on prod: an upload held for review in `manual` mode and approved with `scripts/moderate`;
    after the `claude` deploy, a test photo approved by Haiku 5.5 through Workload Identity (about 2.7 s,
    ~1,700 input tokens).*
  - presign route and the media bucket rules;
  - the Pillow layer and the processor, with the build target moved to `aarch64-manylinux_2_28` (§7.2);
  - Claude screening via Workload Identity (setup steps in §9), after the side-by-side model run (§7.2);
  - photos in the panel; the review flow in the CLI; the display summary.
- **M4 — Optional:**
  - a route: visitors add displays in any order. One Routes API request, with waypoint ordering switched on,
    puts the stops in driving order, starting from the visitor's location. The app then opens Google Maps
    with the stops in that order: up to 10 in the Maps app or on a computer, 4 in a phone browser. Each
    stop carries its place ID (`waypoint_place_ids`), so Google navigates to its own record of the place.
    It needs the Routes API on the browser keys, a daily cap, and a price check first. A list view to pick
    stops from is optional. Marker clustering isn't needed at about 50 displays a season;
  - Turnstile or WAF if there's abuse;
  - CI for lint and tests.
- **M5 — Note screening and easier moderation** (decided 2026-12-09; branch
  `note-screening-and-moderation`):
  - [x] Owner CLI (§7.4): site links in place of IDs, `find`, `recent`, `notes`, and ready-to-paste
    commands in `show`. First, since it needs no deploy or Console work. Built 2026-12-09; `notes` came
    with note screening.
  - [x] Owner: the `holiday-lights-dev-api` and `holiday-lights-prod-api` federation rules, their IDs in
    the params files (§9 step 6). Done 2026-12-09; the rules are first used when the M5 code is deployed
    with `noteScreeningMode: claude`.
  - [x] Note screening in the `api` Lambda (§7.5): `note_screening.py`, the routes, the note's screening
    record, the daily cap, owner notices; the template's `noteScreeningMode` and rule ID parameters, the
    `api` role's `sts:GetWebIdentityToken`, the 15 s timeout; each stage starts in `off`. Built
    2026-12-09, not yet deployed.
  - [x] Frontend: the held and rejected messages in the add sheet and panel (§5.3, §5.4), the 20 s request
    timeout, the privacy note naming Anthropic for photos and notes. Built 2026-12-09.
  - [x] `scripts/screen-note-samples` (§7.5). Built 2026-12-09.
  - [x] Sample-notes run (§7.5), paid, with the owner's yes. Done 2026-12-09: 36 of 37, then 44, 43 and
    45 of 45 as the prompt was tightened, $0.025 in all (§7.5).
  - [x] Dev: `claude` mode, a test note through Workload Identity. Done 2026-12-09, after the fixes for the
    first note's timeout (§7.1): a container's first note took 6.7 s (5.3 s loading the SDK), later ones
    about 1 s; swearing was refused with the new message, friendly notes were approved, and the wreath
    showed while each was checked.
  - [x] Prod: `noteScreeningMode: claude`, deployed, and a test note. Done 2026-12-09: a new display's
    note, the first in a fresh container, was approved in 7.0 s (5.2 s loading the SDK); later notes took
    about 1 s, one refused as offensive with the new message and one approved; the display's photo was
    screened and published in 2.2 s by the rebuilt processor.
- **Field-test fixes** (2026-12-09, from the owner adding real displays; branch `photo-picks-and-viewer`):
  - [x] The add sheet keeps every photo chosen, one at a time or several at once, up to 3 (§5.3).
  - [x] A photo in the panel opens larger in the photo viewer (§5.4).
  - Built 2026-12-09 and checked in headless Chrome against a local harness (the real modules and CSS,
    no API): the list, the limit, Remove, focus, the viewer's keys, wrap, swipe and close.
  - [x] Dev, then prod: deployed, and checked on a phone and a desktop (§13 manual checks). Done
    2026-12-09.

## 15. Open Questions & Decisions

### Decided

| Topic | Decision |
|---|---|
| Region | Kauaʻi, with the original centre and zoom; new entries limited to a Kauaʻi box |
| Old data | Not migrated |
| Donation | Kauaʻi Independent Food Bank, https://www.kauaifoodbank.org/ |
| Credit | 360 Balanced Living, https://360balancedliving.com |
| Intro text | The original, edited and signed "360 Balanced Living" (§5.2); no social links |
| Keys and secrets | Google keys and app secrets in Secrets Manager |
| Claude access | Workload Identity Federation from the photo-processor role, and from M5 the `api` role, one rule each; no Anthropic API key |
| Claude billing | The Max plan's $100/month API credits; auto-reload off; workspace spend limit |
| Photo screening | Claude Haiku 5.5 at effort `low`, confirmed against Opus 5.5 by the side-by-side run (2026-12-08), with a daily cap of 500: display check, usability, safety and caption in one asynchronous call; no server-side fallbacks (§7.2) |
| Screening modes | `claude` and `manual`; `rekognition` dropped |
| Display summary | The first approved photo's caption, else the first note; worked out when read, never stored (§7.2) |
| Photo upload size | Presigned POST with `content-length-range` 1 KB–5 MB (§8.2) |
| Lambda runtime | Python 3.13 on arm64 |
| API Gateway | HTTP API |
| Static hosting | S3 + CloudFront, one distribution for page, photos and API |
| Frontend | Plain HTML, CSS and ES modules; no React, no Bootstrap |
| Data store | DynamoDB single table + S3 |
| IaC | Plain CloudFormation + bash scripts, as in `ghl/portal` |
| Authentication for writes | None (open app); abuse controls in §10.1 |
| Dev domain | Default CloudFront domain (the certificate covers only the apex and `www`) |
| Google content | Place IDs kept; coordinates refreshed within 30 days; addresses not stored |
| Season | July–June in Hawaiʻi time |
| Season window for adds | None |
| Notes | *Changed 2026-12-09 (M5):* screened by Claude Haiku 5.5 in the `api` Lambda before they're saved: published, refused with nothing saved, or held hidden for the owner, with an email holding the note's text; reports still remove them (§7.5). Until M5 they were published at once |
| Moderation | Owner CLI only, no admin web page; from M5 it takes site links in place of IDs, finds notes and photos by text or date, and prints ready-to-paste commands (§7.4) |
| Past seasons | Kept and viewable |
| Bot protection | Rate limits only; Turnstile or WAF only if abuse appears |
| Map style | `holiday-lights-dark` in the Map ID's Dark slot; map always created with `colorScheme: DARK` |
| Colours | The Evergreen palette (2026-12-08): pale green surfaces, forest-green structure, red for actions, gold for light; tokens named by role (§5.6) |
| Detail view | Card and panel on phones, tooltip and side panel on desktop (§5.4) |
| Launch | As soon as possible, without photos (M1); photos follow (M3) |

### Open

None.
