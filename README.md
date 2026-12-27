# NEXUS AI – Meeting to Action

An AI-powered meeting productivity platform: upload a recording or paste a transcript, and NEXUS transcribes it
(Gemini), extracts summary / decisions / action items, and turns them into tracked tasks, minutes, reminders and
analytics. Built with Flask, SQLAlchemy and Google Gemini.

> Test results and the list of bugs fixed are in [TEST_REPORT.md](TEST_REPORT.md).

---

## 1. Introduction
NEXUS AI – *Meeting to Action* converts unstructured meeting conversations into structured, trackable work.

## 2. Problem statement
Teams lose decisions and commitments after meetings: notes are incomplete, owners and deadlines are unclear, and
follow-up depends on memory. Manual minute-taking is slow and inconsistent.

## 3. Objectives
- Transcribe recordings and analyse transcripts automatically with a generative-AI model.
- Convert discussions into tasks with owners, deadlines and priorities – never inventing what was not said.
- Provide dashboards, calendar, reminders, minutes (PDF) and analytics from real stored data.
- Keep every user's meetings private; provide an administrator panel with audit logging.

## 4. Existing system
The original project (preserved in `legacy_v1/`) was a single-file Flask app: 4 tables, upload→transcribe→analyse in one
blocking request, 3 analytics numbers, no tests, no migrations, no notifications, no calendar/participants/minutes.

## 5. Proposed system
A modular Flask application (application factory + 16 blueprints + service layer) with a relational schema of 22 tables,
a resilient background AI pipeline, 16 functional modules and an automated test suite.

## 6. Main features
Audio/transcript → analysis pipeline with retry · speaker-wise, timestamped transcripts with version history ·
editable AI results · smart tasks with comments & history · calendar (month/week/day) · participants · workspace &
per-meeting assistants · minutes PDF · analytics with CSV/PDF export · reminders (in-app + email digest) ·
documents with AI summaries · global search · admin panel · audit log.

## 7. Modules implemented
| # | Module | Where | Notes |
|---|---|---|---|
| 1 | Authentication & users | `app/auth` | register, login/logout, hashing, forgot/reset (single-use hashed tokens), change password, profile + picture, settings, "sign out other devices", roles, email verification (optional enforcement) |
| 2 | Dashboard | `app/dashboard` | all numbers from the DB; charts; upcoming meetings/deadlines; activity |
| 3 | Meeting management | `app/meetings` | create/schedule, edit, delete, archive, categories, tags, duration, location/link, status, search/filter/pagination |
| 4 | Transcription | `app/transcription` | audio upload, structured transcript, speakers/timestamps (model-estimated), edit → versions, restore, re-transcribe, download, search |
| 5 | AI analysis | `app/analysis` | summary, executive summary, decisions, tasks, topics, risks, unresolved, next steps…; edit results; follow-up email; compare meetings |
| 6 | Tasks | `app/tasks` | CRUD, assign/reassign, priority, categories, 4 statuses, overdue detection, comments, history, filters/sort |
| 7 | Calendar | `app/calendar` | month/week/day views, schedule/edit/cancel, task deadlines, upcoming list |
| 8 | Assistants | `app/chatbot` | per-meeting chat + workspace chat; strictly user-scoped data |
| 9 | Minutes (MOM) | `app/minutes` | drafted from stored data (no AI call), editable, PDF |
| 10 | Analytics | `app/analytics` | date filters, 7 charts, assignee performance, CSV/PDF export, AI weekly report |
| 11 | Notifications | `app/notifications` | meeting/task reminders, overdue, assignment, analysis-ready; read/unread; preferences; de-duplicated; email digests |
| 12 | Participants | `app/participants` | CRUD, link to meetings, per-person tasks & history, search |
| 13 | Documents | `app/documents` | PDF/DOCX/PPTX/TXT/MD, magic-byte validation, owner-only download, text extraction, AI summary |
| 14 | Search | `app/search` | meetings, transcripts, decisions, tasks, participants, minutes + 6 filters |
| 15 | Admin | `app/admin` | users (activate/role/reset link), all meetings (metadata only), categories, failed AI ops, logs, issues |
| 16 | Audit log | `services/activity_service.py` | logins, CRUD, status changes, uploads, admin actions |

**AI extras (all labelled as suggestions):** auto title, auto category, tone, keywords, repeated-discussion detection,
priority suggestion, follow-up email draft, meeting comparison, weekly report, next-meeting agenda.

## 8. Technology stack
Flask 3 · Blueprints · Flask-SQLAlchemy/SQLAlchemy 2 · Flask-Login · Flask-WTF (CSRF) · Flask-Mailman · Flask-Migrate ·
SQLite (local) / PostgreSQL & Supabase · google-genai (Gemini) · APScheduler · ReportLab · pypdf · python-docx ·
Jinja2 · vanilla JS · Chart.js (bundled) · pytest.

*Deviation from the brief:* **Bootstrap 5 is not used.** A single hand-written design system (`static/css/nexus.css`)
keeps the original dark NEXUS look, works offline, and avoids class collisions. It can be added later if required.

## 9. System architecture
```
Browser ──► Flask blueprints (routes, validation, authorization)
                 │
                 ├─► services/ (business logic)   ──► Gemini (services/gemini_service.py – the only AI gateway)
                 │        pipeline_service ─ background thread: transcribe → analyse → save → notify
                 ├─► app/models (SQLAlchemy)       ──► SQLite / PostgreSQL
                 └─► APScheduler job (every N min) ──► reminders + email digests
```
Request flow for a recording: `POST /meetings/new` saves the meeting + audio and returns immediately → a background
job transcribes (state `transcribing`), saves the transcript, analyses (state `analyzing`), saves results, notifies →
the meeting page polls `/meetings/<id>/status.json` and reloads when done.

## 10. Folder structure
```
app/            factory, extensions, db_upgrade, scheduler, models/, 16 blueprint packages, utils/
services/       gemini, transcription, meeting_analysis, pipeline, task, notification, email, report, chat, …
templates/      Jinja2 (base layout, macros, one folder per module)
static/         css/nexus.css, js/nexus.js, js/chart.umd.min.js
migrations/     Alembic (baseline migration)
tests/          pytest suite (+ conftest with a fake Gemini)
legacy_v1/      the original main.py / ai.py / forms.py, kept for reference
config.py  main.py  check_db.py  requirements.txt  .env.example  Procfile  pytest.ini
```

## 11. Database overview
Tables: `user`, `user_preference`, `password_reset_token`, `meeting_category`, `meeting`, `meeting_summary`,
`meeting_decision`, `transcript`, `transcript_segment`, `meeting_minutes`, `participant`, `meeting_participant`,
`task`, `task_comment`, `task_history`, `chat_message`, `workspace_message`, `notification`, `document`,
`activity_log`, `ai_operation`, `issue_report`.

Key relationships (all foreign keys indexed; children cascade from their owner):
- `user 1─* meeting`, `user 1─* participant`, `user 1─1 user_preference`, `user 1─* notification`
- `meeting 1─1 meeting_summary`, `meeting 1─1 meeting_minutes`, `meeting 1─* meeting_decision`
- `meeting 1─* transcript 1─* transcript_segment` (each edit/re-transcription = new version, one `is_current`)
- `meeting *─* participant` via `meeting_participant` (unique pair, role, responsibility)
- `meeting 1─* task`, `task *─1 participant` (nullable `assignee_id`, plus the `assignee_name` text kept from v1),
  `task 1─* task_comment`, `task 1─* task_history`
- `meeting 1─* document` (`kind` = attachment | audio), `meeting 1─* chat_message`
- Unique constraints: `user.email`, `(user_id,email)` on participant, `(meeting_id,version)` on transcript,
  `(user_id,dedupe_key)` on notification (prevents duplicate reminders), `document.stored_name`.
- Dates: audit columns are UTC; meeting times and task deadlines are wall-clock in `APP_TIMEZONE`. Task deadlines are
  dates – a task is overdue only once its date has passed.

## 12. Installation (Windows PowerShell)
**Quick start:** put your `.env` in this folder and double-click `run.bat`. The manual steps are below.

Needs Python 3.12 (the tested version). In the project folder:
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1     # if blocked:  Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
Test-Path .env                 # if False:  copy .env.example .env   (never overwrite an existing .env)
notepad .env
```

## 13. Database setup
**Local (SQLite):** leave `SUPABASE` and `DATABASE_URL` empty. Tables are created at startup.

**Supabase:**
1. Open the project in the dashboard (restore it if it is paused), click **Connect**, choose **Session pooler**.
2. Copy the whole string into `.env` as `SUPABASE=...` and replace only `[YOUR-PASSWORD]`.
3. Then:
```powershell
python check_db.py             # tests the connection, changes nothing
flask --app main init-db       # adds missing tables/columns (never drops data)
```
4. **Recommended:** run `scripts/supabase_enable_rls.sql` in the Supabase SQL Editor. Without row level security,
   anyone holding the project's public API key may be able to read these tables through Supabase's Data API.

Back up a database that already holds data before `init-db`. On PostgreSQL the app never changes the schema at
startup unless you set `AUTO_DB_SETUP=true`.

If you see `tenant/user postgres.<ref> not found`, the host/user pair does not match a Supabase project: copy the
string again from **Connect** (the host cannot be guessed). A Windows environment variable named `SUPABASE` or
`DATABASE_URL` overrides `.env`; check with `echo $env:SUPABASE`.

## 14. Run
```powershell
python main.py                                        # development: http://127.0.0.1:5000/
waitress-serve --listen=127.0.0.1:5000 main:app       # production on Windows
flask --app main create-admin                         # make an administrator
```
Alternatively set `ADMIN_EMAIL` and `ADMIN_PASSWORD` before the first start / `init-db`.

## 15. Gemini configuration
1. Create a key at https://aistudio.google.com/apikey and put it in `.env` as `GEMINI_API_KEY`.
2. `GEMINI_TEXT_MODEL` / `GEMINI_AUDIO_MODEL` default to the original project's models. If you see *"model was not
   found"*, set a model your key can use.
3. Audio ≤ 15 MB is sent inline; larger files use the Gemini Files API (uploaded, polled, deleted afterwards).
4. **What the model does vs. what the app does:** speech-to-text, language detection, speaker turns and approximate
   timestamps come from Gemini in one structured request – they are **estimates** (speaker labels can be wrong,
   timestamps are approximate). If that answer is unusable the app retries with a plain prompt and parses
   "Speaker N:" locally (no timestamps). Search, editing, versioning and download are done by the app.

## 16. How to use each module
- **Meetings → New meeting:** fill details; upload audio *or* paste a transcript *or* leave both empty to just schedule.
  Blank title → AI proposes one. The meeting page shows progress and updates itself.
- **If something fails:** the meeting page shows the exact stage and message and offers *Retry transcription* /
  *Retry analysis*; your recording/transcript are kept.
- **Meeting page tabs:** Overview (AI results – use *Edit results* to correct), Tasks, Transcript (upload/paste, play
  audio, re-transcribe), Participants, Documents, Assistant.
- **Transcript view:** timeline or by-speaker, in-transcript search, edit (new version), history/restore, download .txt.
- **Tasks:** filter/sort, change status inline, open a task for comments/history, edit to reassign.
- **Calendar:** switch month/week/day; "+ Schedule meeting"; deadlines show as ⚑.
- **Minutes:** *Meetings → Minutes* edits the draft; *Download PDF*.
- **Analytics:** pick dates; export CSV/PDF; generate the AI weekly report.
- **Settings:** choose which notifications and emails you get and the reminder lead times.
- **Admin:** users, categories, failed AI operations, logs, reported issues.

## 17. Testing
```powershell
pytest
```
Gemini is replaced by a fake, so no key or network is needed. To run against a throwaway **local** PostgreSQL
database (its name must contain `test`; all its tables are dropped):
```powershell
$env:TEST_DATABASE_URL="postgresql://postgres:password@127.0.0.1:5432/nexus_test"; pytest
```

## 18. Deployment
- `Procfile`: `gunicorn main:app --workers 1 --threads 4 --timeout 600` (use **one worker**: the reminder scheduler and
  the in-memory rate limiter are per-process). Alternatively set `SCHEDULER_ENABLED=false` and run
  `flask --app main send-reminders` from a cron job.
- Set `FLASK_ENV=production`, a strong `SECRET_KEY`, `SUPABASE` (Postgres URL; special characters in the password are
  encoded automatically; `sslmode=require` is added), `APP_BASE_URL`, `ADMIN_EMAIL/ADMIN_PASSWORD`, `GEMINI_API_KEY`, `MAIL_*`.
- Uploads are stored on local disk (`uploads/`). On hosts with ephemeral disks, mount a persistent volume or accept
  that recordings/attachments are lost on redeploy (meeting data in the database is unaffected).
- AI work runs in background threads; this suits a single gunicorn worker. A job queue (Celery/RQ) would be the next step for scale.

## Bugs fixed / improvements over the original
1. Transcript, analysis and DB writes ran in **one blocking request** → now a persisted, resumable pipeline with a status page.
2. A failed AI step **lost the uploaded audio** → recording is stored; *Retry* buttons; input never discarded.
3. Success/failure could be misreported → state is only "completed" after results are saved; failures recorded in `ai_operation`.
4. **Submit button stayed disabled** after browser *Back* → reset on `pageshow`; server-side one-time form tokens block double submits.
5. Missing `.env.example` (README referenced it) → provided, fully documented.
6. Task status limited to 3 values (no *Cancelled*) → 4 statuses; legacy constraint upgraded.
7. No schema upgrade path (`create_all` only) → `upgrade-db` + Alembic baseline.
8. *(Not changed, only documented)* the session cookie is `Secure` when `FLASK_ENV=production`; do not copy a production `.env` to local HTTP testing.
9. SQLite did not enforce foreign keys (orphaned rows after delete) → `PRAGMA foreign_keys=ON` on every connection.
10. Analytics showed 3 numbers → full analytics from real rows; overdue detection; per-assignee stats.
11. Unverifiable Interactions-API transcription branch removed in favour of the documented `generate_content` path.
13. Found by the first real run and fixed: Jinja resolved `cfg.values` to `dict.values()` in the chart macro (500 on the dashboard); regression test added.
12. Google Fonts CDN dependency removed (works offline); strict CSP without inline scripts.

## Troubleshooting
- *`ModuleNotFoundError`* → activate the venv, `pip install -r requirements.txt`.
- *"Gemini is not configured"* → set `GEMINI_API_KEY` in `.env`, restart.
- *"model was not found"* → change `GEMINI_TEXT_MODEL` / `GEMINI_AUDIO_MODEL`.
- *Transcription "failed"* → open the meeting; the message states why. *Admin → AI operations* lists all failures. Try mp3/wav.
- *Quota/429* → wait a minute and press Retry.
- *Times look shifted* → set `APP_TIMEZONE` (e.g. `Asia/Kolkata`) and restart.
- *Port 5000 busy* → `$env:PORT=5001` then `python main.py`.
- *Reset database (dev only)* → stop the app and delete `instance\nexus.db`.
- *Logs* → `instance\logs\nexus.log` (also in Admin → Logs).
