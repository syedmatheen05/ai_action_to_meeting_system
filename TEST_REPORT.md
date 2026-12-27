# Audit and test report (27 Dec 2026)

## Results
| Check | Result |
|---|---|
| Original test suite, before changes | 96 passed, 1 failed |
| Test suite after changes, SQLite | 118 passed |
| Test suite after changes, PostgreSQL 16 | 118 passed |
| Fresh virtual environment install (Linux, Python 3.12) | installs, `pip check` clean, 118 passed |
| Upgrade of a database created by `legacy_v1` on PostgreSQL | old account logs in, main pages load |
| `flask --app main init-db`, `db upgrade`, `db check` | passed, no model/schema drift |
| `python main.py`, gunicorn, waitress (on Linux) | `/healthz` or full flow OK |
| Real google-genai SDK against a LOCAL STAND-IN server | text, inline audio, Files API, chat, document summary |
| SMTP against a LOCAL catcher | mail delivered |

## Bugs found and fixed
| # | Severity | Problem | Fix |
|---|---|---|---|
| 1 | Critical | Procfile and README started `run:app`, which does not exist | `main:app` |
| 2 | High | google-genai 3.0.0 defaults to API `v1`; the code was written for `v1beta` | version pinned (`GEMINI_API_VERSION`) |
| 3 | High | Reset/verification links were built from the request's Host header | `APP_BASE_URL`, required in production |
| 4 | High | `/\evil.com` passed the redirect check; two routes redirected to any Referer | stricter check used everywhere |
| 5 | High | Database errors ended in a raw traceback | checked at startup, plain advice, password hidden |
| 6 | Medium | Schema changes ran on every PostgreSQL start | only via `init-db` (SQLite unchanged) |
| 7 | Medium | New database connection for every request (`NullPool`) | small pool with pre-ping |
| 8 | Medium | Reloading login/sign-up/reset pages used up the rate limit | only submissions count |
| 9 | Medium | Minutes opened before analysis stayed empty | unedited minutes are refreshed |
| 10 | Medium | "Ravi Kumar" could be assigned to participant "Ravi Sharma" | first-name match tightened |
| 11 | Medium | CSV export allowed spreadsheet formulas | values escaped |
| 12 | Low | Duplicate transcript + audio left an orphan file | file removed |
| 13 | Low | Status polling never stopped after sign-out | stops |
| 14 | Low | More than 5 documents were dropped silently | message shown |
| 15 | Low | No HSTS header in production | added |
| 16 | Test | Dashboard test expected the AI title although the user had typed one | expectation corrected |

## Not verified (needs you)
- Your Supabase project. The `tenant/user ... not found` error is about the connection values, not the code.
- Real Gemini answers: needs your `GEMINI_API_KEY`.
- Your real SMTP provider.
- Windows itself, and clicking through the UI in a real browser (pages were crawled and JavaScript syntax-checked).

## Known limitations
- PDFs use Latin fonts only, so Kannada/Hindi text will not render in them.
- One server process only: reminders and rate limits live in memory.
- A job interrupted by a restart can be retried after 20 minutes.
- Uploaded files are stored on local disk.
