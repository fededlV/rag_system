# Specification: `08-web-ui-chat`

- **Change ID:** `08-web-ui-chat`
- **Tier:** `Tier 3` (High-Risk Surfaces: `src/rag_system/api/**`, `src/rag_system/ingestion/metadata.py`, `.github/workflows/**`; domains: authentication and authorization, `RBAC`, `PII and compensation data`, `Untrusted content`, public API contracts, shared configuration schemas)
- **Surfaces:** `web/**`, `biome.json`, `.gitignore`, `Makefile`, `scripts/scan.sh`, `.github/workflows/ci.yml`, `configs/settings.yaml`, `.env.example`, `src/rag_system/config.py`, `src/rag_system/ingestion/metadata.py`, `src/rag_system/api/**`, `tests/**`, `docs/openapi.json`, `docs/ARCHITECTURE.md`, `docs/adr/0008-same-origin-web-ui-with-keys-in-memory.md`, `README.md`, `GLOSSARY.md`, `THIRD_PARTY_NOTICES.md`
- **Product Brief:** `docs/product-brief.md`, `docs/ARCHITECTURE.md` (sections 7, 11, and 12, Phase 8)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2027-01-02`
- **Review Gate:** `auto`
- **Review Effort:** `high`
- **Baseline Commit:** `e61b6f2`
- **Created:** `2027-01-02`

---

## 1. Objective

The system answers only through a terminal or an HTTP client, so a person cannot check an answer against its source at a glance or see role-based access at work.

**Outcome:** `rag serve` also serves a web chat in Spanish and English. A person adds one API key for each role, asks questions, sees the cited passages next to the answer, and switches between roles. The server still decides the role from the key. The metrics dashboard is a later change, `09-web-ui-metrics`.

## 2. Assumptions & Preconditions

Checked on 2027-01-02 against `main` (`e61b6f2`):

- `A1` **(The API does not identify a key):** only `POST /v1/query` is open to every role, and it can cost money. A client cannot learn the role of a key without asking a question.
- `A2` **(Citations have no access level):** the cached answers do not store it either. `ingestion/metadata.py` assigns the level from the top-level folder of `doc_id` alone.
- `A3` **(Scores are not shown):** RRF scores only order results, and BM25 scores depend on documents that the role cannot read (`ScoredChunk` in `domain/models.py`).
- `A4` **(No streaming):** the citations are checked after the generation ends, and an answer without a valid citation becomes an abstention. Streamed text could be withdrawn later.
- `A5` **(Questions are independent):** the API keeps no conversation, and no earlier message reaches the model.
- `A6` **(Toolchain):** a prototype with Node 22.23.4, React 19.3.1, Vite 8.4.6, TypeScript 7.1.2, Tailwind 4.3.5, Vitest 5.1.2, and Biome 2.6.12 installs with `--ignore-scripts`, type-checks, builds, and runs a component test. `npm audit` reports 0 vulnerabilities. Its JavaScript is 68 kB with gzip, before `react-markdown`. `openapi-typescript` 7.13.0 is deprecated and fails with TypeScript 7.
- `A7` **(Human decisions, 2027-01-02):** the user adds the keys in the UI, and they live only in the memory of the tab. Claude does the challenge, the build, and the audit.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: API additions

- **`S1.1` (`GET /v1/me`):**
  - **Given:** an active key of any role.
  - **When:** it calls `GET /v1/me`.
  - **Then:** the answer is `200` with exactly `key_id`, `client`, and `role`. Without a valid key it is `401`. The route uses the rate limit of the key, rejects query parameters with `422`, makes no paid call, and does not touch Qdrant. The route matrix test of `07-api-service` has an entry for it.
- **`S1.2` (access level of a citation):**
  - **Given:** an answer with citations, new or cached before this change.
  - **When:** `POST /v1/query` returns it.
  - **Then:** each citation also has `access_level` (`public`, `sales`, or `hr_confidential`). It comes from the same folder table that the ingestion uses, through one public function of `ingestion/metadata.py`; an unknown folder raises `CorpusError` in both uses and never gets a default level. In the API this is `500 internal_error`, also after a paid call, because the index should never hold such a document. The format of the cache and the output of `rag ask` do not change.
- **`S1.3` (contract):**
  - **Given:** the additions of `S1.1` and `S1.2`.
  - **When:** `make test` runs.
  - **Then:** `docs/openapi.json` matches the application, its version is `1.1.0`, and it has no removed or changed field, route, or code compared with the baseline commit, which the review checks in the diff of that file. The routes of `S2` are not in the schema.

### `S2`: Serving the interface

- **`S2.1` (setting):**
  - **Given:** `api.web_dir`, with the default `web/dist` and the override `RAG_API__WEB_DIR`.
  - **When:** the settings load.
  - **Then:** a missing or blank value raises `SettingsError`, as the other paths do.
- **`S2.2` (routes):**
  - **Given:** a build in `api.web_dir`.
  - **When:** the service starts.
  - **Then:** it reads `index.html` and the regular files directly inside `assets/` with the extensions `.js`, `.css`, `.svg`, and `.woff2` into memory. Symbolic links, including `assets/` itself, unreadable files, and any other file are skipped, and a missing `assets/` counts as empty. None of them prevents the start. `GET /` returns `index.html`, and `GET /assets/{name}` returns a loaded file. The content types come from a fixed table and not from the host: `text/html; charset=utf-8` for the page, `text/javascript; charset=utf-8`, `text/css; charset=utf-8`, `image/svg+xml`, and `font/woff2`. Neither needs a key. Any other name, including one with an encoded `../`, gets the `404` problem, and a file added after the start is not served.
- **`S2.3` (no build):**
  - **Given:** a directory that is missing, or that has no readable `index.html`.
  - **When:** the service starts.
  - **Then:** it starts, logs the warning `api.web_missing` without a path, and answers `404` to both routes. Every other route works.
- **`S2.4` (headers):**
  - **Given:** any answer that the application produces, including errors.
  - **When:** it is returned.
  - **Then:** it has `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`, and exactly this `Content-Security-Policy`: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`. There is still no CORS header, and `Cache-Control` stays `no-store`.
- **`S2.5` (logs):**
  - **Given:** requests to the routes of `S2.2`.
  - **When:** they are logged.
  - **Then:** the route is `/` or `/assets/{name}`, never the requested name. `ALLOWED_FIELDS` does not change.

### `S3`: Keys and roles

- **`S3.1` (adding a key):**
  - **Given:** the key form.
  - **When:** the user submits a key.
  - **Then:** the UI removes the whitespace around it. A blank key cannot be submitted, and one with characters outside printable ASCII is not valid, without a request. Otherwise, the UI calls `GET /v1/me` with it. On `200`, the key is added under the role that the server returned, becomes active, and the field is cleared. On `401`, a message says that the key is not valid, and nothing is added. On any other failure, the message of `S5.2` appears and nothing is added; a `Retry-After` is shown as a countdown in the form, which cannot be submitted until it ends. The UI holds at most one key for each role: a second one is refused with a message that asks to remove the first.
- **`S3.2` (only in memory):**
  - **Given:** added keys, questions, and answers.
  - **When:** the page is used and then reloaded.
  - **Then:** `localStorage`, `sessionStorage`, IndexedDB, Cache Storage, cookies, and the URL stay empty of them during use, and after the reload there are no keys and no messages. The key field has the type `password` and `autocomplete="off"`. After it is added, a key is never shown: the UI shows its role, client, and key ID. The UI makes requests only to its own origin and writes nothing to the console.
- **`S3.3` (role selector):**
  - **Given:** two or more keys.
  - **When:** the user selects another role.
  - **Then:** only roles with a key can be selected, and the next request carries the key of that role. No request has a role in its body, URL, or headers. Each key has its own conversation, which holds its messages, draft question, date, pending state, error, and countdown. Nothing of a conversation is in the DOM while another is active, including the live region of `S6.1`. An answer that arrives after a switch goes to the conversation that asked, and is not announced.
- **`S3.4` (removing a key):**
  - **Given:** an added key.
  - **When:** the user removes it, or a request with it gets `401`.
  - **Then:** a removal deletes the key and its conversation, and an answer that arrives later is discarded, also if another key of the same role was added meanwhile. After the active key is removed, no key is active until the user selects one, so that no other conversation appears by itself. After a `401`, the key is marked as rejected, its conversation stays, and it cannot send questions until it is removed.

### `S4`: Chat and evidence

- **`S4.1` (asking):**
  - **Given:** an active key.
  - **When:** the user submits a question with the button or `Enter` (`Shift+Enter` adds a line).
  - **Then:** one `POST /v1/query` is sent with `question` and, only if the user chose a date, `as_of_date`. A blank question cannot be sent. While it runs, the conversation shows a pending state and cannot send another question, also with a double click. `Enter` during the composition of an IME does not send. The UI states that each question is answered on its own (`A5`).
- **`S4.2` (answer):**
  - **Given:** a `200` answer.
  - **When:** it is shown.
  - **Then:** it has the text, one numbered chip for each citation in the order of the API, the model, the retrieval and generation times, and the cost, or "not applicable" for a `null` value. Badges mark `abstained`, `degraded`, and `cached` answers. An abstention has its own style and is not shown as an error. It shows the text of the server and the badge, and the interface adds no text about access, roles, or permissions.
- **`S4.3` (evidence panel):**
  - **Given:** an answer with citations.
  - **When:** the user activates a chip.
  - **Then:** a panel shows the document, section, access level, and exact `cited_text` of that citation, with its line breaks. No score is shown (`A3`). `Escape` and a close button close it, and the focus returns to the chip. Switching or removing a key closes it.
- **`S4.4` (untrusted text):**
  - **Given:** an answer, a section, or a cited text with HTML, a script, a link, or an image in HTML or Markdown.
  - **When:** it is shown.
  - **Then:** the answer renders only paragraphs, line breaks, bold, italics, lists, and inline code from Markdown. A single line break is visible as a new line, through `white-space: pre-line`, which a browser test checks by the position of the text. A link keeps its text, an image becomes its alternative text, and a heading, quote, table, or code block keeps its text in paragraphs; none of them creates its own element. A link reference definition produces no output. Raw HTML is shown as text. Citations are always plain text. Nothing is executed and no request is made. A test reads every file of `web/src` except the tests and fails if one contains `dangerouslySetInnerHTML`, `innerHTML`, `eval(`, or `new Function`.

### `S5`: Status, errors, and language

- **`S5.1` (service status):**
  - **Given:** the page is open.
  - **When:** it loads, and then every 30 seconds while it is visible.
  - **Then:** it reads `GET /ready` and shows ready, not ready with the names of the failed checks, or unreachable, as text and not only with color. A `503` with a valid `ReadinessResponse` means not ready; any other failure or body, or no answer within 10 seconds, means unreachable. Two of these requests never run at the same time. Not being ready does not prevent a question.
- **`S5.2` (errors):**
  - **Given:** a failed request.
  - **When:** the answer is a problem document, another body, or a network failure.
  - **Then:** every `ProblemCode` of `docs/openapi.json` has its own message in both languages, and an unknown code or body has a generic one. The message includes `request_id` if there is one, and never raw server text. `Retry-After` is shown as a countdown in the conversation that got it, and that conversation cannot send until it ends, neither with the button nor with `Enter`. The question stays available for a manual retry. The UI never repeats `POST /v1/query` by itself, because it can be paid twice; after a network failure, a `500`, a `502`, a `503` with `ledger_unavailable` (the ledger is also written after the call), or an invalid `200` body of `POST /v1/query`, the message says that the call may have been billed. No other failure and no other route says it.
- **`S5.3` (language):**
  - **Given:** the interface texts in Spanish and English.
  - **When:** the page loads or the user changes the language.
  - **Then:** the first language is Spanish if the preferred language of the browser starts with `es`, and English otherwise. The selector changes every interface text and the `lang` of the document without losing the conversations, and each answer has the `lang` of its `language` field. Both catalogs have the same keys, checked by the compiler. The language of an answer depends only on the question.
- **`S5.4` (contract drift):**
  - **Given:** the TypeScript types of the client, written by hand (`A6`).
  - **When:** `make test` runs.
  - **Then:** the types are derived from constants that exist at run time and describe the fields, with their type and whether they can be `null`, and the values of each enumeration. The same constants validate the `200` bodies and the `503` of `/ready`. A test compares them with the schemas of `QueryRequest`, `QueryResponse`, `CitationResponse`, `ReadinessResponse`, `Problem`, `InvalidRequestProblem`, and the answer of `/v1/me` in `docs/openapi.json`, and with `ProblemCode`, `Role`, and the access level. It follows every `$ref`, so that nested schemas such as `ReadinessChecks` are included. It fails for any difference, which a second test proves with changed copies of the contract. A `200` body without a field that the UI uses is handled as an invalid answer (`S5.2`) and does not break the page.

### `S6`: Accessibility and layout

- **`S6.1` (accessibility):**
  - **Given:** the states without a key, with an answer and an open evidence panel, with an abstention, and with an error, in the light and dark schemes of the system.
  - **When:** axe runs with the WCAG 2.1 A and AA rules.
  - **Then:** it finds 0 violations. With the keyboard alone, a browser test adds a key, asks, opens and closes a citation, switches the role, changes the language, and removes a key; each focused element has an outline. New answers and errors of the active conversation are announced through a live region. With `prefers-reduced-motion`, `document.getAnimations()` is empty while an answer is pending and after it.
- **`S6.2` (responsive):**
  - **Given:** viewports of 320, 768, and 1280 pixels of width.
  - **When:** the states of `S6.1` are shown, with an unbroken string of 200 characters in the answer.
  - **Then:** there is no horizontal scroll of the page, and the question field and the evidence are reachable. Up to 768 pixels, the panel covers the conversation as a modal dialog that keeps the focus inside.

### `S7`: Toolchain

- **`S7.1` (make targets):**
  - **Given:** the 10 verbs, without new ones.
  - **When:** they run.
  - **Then:** each keeps its Python steps and adds these for `web/`, and fails if any step fails:

    | Target | Addition |
    | :--- | :--- |
    | `setup` | `npm ci --ignore-scripts` |
    | `lint`, `fmt`, `fmt-fix` | Biome, and `tsc --noEmit` in `lint` |
    | `test` | Vitest |
    | `test-diff` | Vitest with a minimum of 90% of the lines of `web/src`, without the entry file |
    | `build` | Type check, Vite build into `web/dist`, and the size check of `S7.4` |
    | `scan` | `npm audit` of all dependencies, at any severity |
    | `e2e` | The build, and the browser tests of `S7.3` |

    `release` and `doctor` have no steps of their own for `web/`. Versions in `package.json` are exact, and the lock file is committed. `setup` fails with a Node version other than 22.23.4 or a later 22, through `engines` and `engine-strict`. `web/.npmrc` also has `ignore-scripts=true`, so that no npm command runs install scripts. A contract test checks both lines, the exact versions, and that the runtime dependencies are only `react`, `react-dom`, and `react-markdown`. `web/dist`, `web/coverage`, and the reports of Playwright are ignored by Git. The contract tests run these targets with a stub of `npm` and need no network.
- **`S7.2` (CI):**
  - **Given:** the workflow.
  - **When:** it runs.
  - **Then:** each job installs Node `22.23.4` with `actions/setup-node` pinned to a commit before `make setup`. Only the `e2e` job installs the Chromium of the locked Playwright version. Permissions stay read-only, no secret is used, and each job keeps a limit of at most 15 minutes.
- **`S7.3` (browser tests, without cost):**
  - **Given:** the real service process of the API tests, with Qdrant, the real corpus, a fake encoder, and a fake Messages API, and the real build.
  - **When:** `make e2e` runs, which starts Playwright from `pytest`.
  - **Then:** in Chromium, the main flow passes: a user adds a `viewer` and an `hr` key, asks, opens a citation whose text is in the corpus, switches roles, and sees an abstention. In a separate flow, a revoked key is rejected. `S3.2`, `S4.4`, `S6.1`, and `S6.2` are checked there too. Markers in the question make the fake Messages API answer without citations, with the hostile text of `S4.4`, or with the long string of `S6.2`. The page has its icon in `assets/`, and no asset is inlined as a `data:` URL. In the main flow there are no console messages, CSP violations, failed requests, or requests to another origin. A missing browser makes the target fail with the command that installs it, and never skips the tests.
- **`S7.4` (performance limits):**
  - **Given:** the real build.
  - **When:** `make build` and `make e2e` run.
  - **Then:** `make build` fails if all the JavaScript of `web/dist` is over `150 kB` (150,000 bytes) with gzip. `make e2e` fails if, in the main flow on loopback, LCP is `2.5 s` or more, CLS is `0.1` or more, or the longest `event` entry of the Event Timing API is `200 ms` or more. That entry ends at the next paint, so it does not include the network. The observers start before the navigation, with a `durationThreshold` of 16 ms. The test also fails without an LCP entry, and a second test proves that a slow handler is recorded and rejected.
- **`S7.5` (live check):**
  - **Route: human-only**
  - **Given:** explicit human approval of a limit of `$0.05`.
  - **When:** `rag serve` runs with the real key and the cap set to the current spend plus `0.05`, and a person asks one question in each language and one that the role cannot answer.
  - **Then:** `handoff.md` records the results, the cost, whether the answers had Markdown outside the list of `S4.4`, and the approval of the visual design by the human.

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | LCP `< 2.5 s`, CLS `< 0.1`, interactions `< 200 ms`, and at most `150 kB` of JavaScript with gzip (`S7.4`). |
| **Security** | The server decides the role. Strict CSP without `unsafe-inline`, same origin, no CORS, and no third-party request. Install scripts of npm never run. |
| **Accessibility** | WCAG 2.1 AA (`S6`). |
| **Privacy/PII** | Keys and answers only in the memory of the tab (`S3.2`), and separate conversations for each role (`S3.3`). No analytics. |
| **Availability** | The API works without the interface (`S2.3`), and the interface shows every failure (`S5.2`). |
| **Cost** | `$0` for build and automated tests. At most `$0.05` for `S7.5`. No automatic retries of a question. |
| **Compatibility** | Only additions to `/v1`. The two latest versions of Chrome, Edge, Firefox, and Safari are supported; only Chromium is tested. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, a script steals a key:** strict CSP, no raw HTML, and no stored key reduce it. A malicious dependency in the build could still read the memory of the page, so versions are exact, install scripts are off, and the runtime dependencies are only `react`, `react-dom`, and `react-markdown`.
- **R2, restricted answers on a shared screen:** conversations are separate for each role, and removing a key deletes its own. The browser can offer to save the key, which the page cannot prevent; the documentation says so.
- **R3, a disconnected client:** the server finishes and bills the call (`S4.3` of `07-api-service`). The UI has no cancel button that would suggest the opposite.
- **R4, a page rebuilt during use:** the service keeps the files of its start, so `index.html` and the assets always match. A new build needs a restart.
- **R5, longer pipeline:** every job installs Node packages. The limits of `S7.2` bound it.
- **R6, the access level of a citation could differ from the index:** both come from one function, and a level never depends on the content of the document.

## 6. Boundaries & Out of Scope

- **In Scope:** the surfaces in the header.
- **Out of Scope:**
  - The metrics dashboard, the comparison of runs, and the trace table (`09-web-ui-metrics`), and ingestion from the UI.
  - Streaming, conversation memory in the model, several conversations for one role, and saved history.
  - Scores, and citation markers inside the text of the answer: the API does not give their position.
  - Users, sessions, CORS, TLS, containers, public exposure, and the interface inside the wheel (Phase 9).
  - Changes to prompts, retrieval, thresholds, `knowledge-base/`, or the golden dataset.
