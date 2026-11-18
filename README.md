# NEXUS AI - Meeting to Action

Upload a recording or paste a transcript; Gemini produces a summary, decisions, topics and action items
(owner + deadline). Track tasks, see analytics and chat with an assistant that only knows that one meeting.
The interface and features are unchanged - only the project structure was changed to match the
24/7 Roadside Assist project so it deploys the same way.

## Structure

```
main.py            config, extensions, models, startup schema check, reminders, ALL routes
forms.py           input validation + audio upload checks
ai.py              Gemini: analysis, chat reply, transcription
templates/  static/    unchanged UI (HTML, CSS, JS, bundled Chart.js)
Procfile           web: gunicorn main:app --workers 1 --threads 4 --timeout 600
requirements.txt   .env.example   .gitignore
```

Same URLs as before: `/auth/login`, `/auth/signup`, `/dashboard`, `/meeting/new`, `/meeting/<id>`,
`/tasks`, `/analytics`, `/chat/<id>`.

## What changed (and why it helps deployment)

- No app factory / `run.py` / blueprints: `gunicorn main:app` works directly.
- Tables are created automatically on startup (`db.create_all()`); no `flask db upgrade` step.
  Table names are unchanged, so an existing Supabase database keeps its data.
- Database URL comes from the `SUPABASE` env var (`DATABASE_URL` also works), `psycopg2-binary` + `NullPool`.
- Gunicorn timeout is 600 s so audio transcription is not killed at 30 s; one worker so reminder emails are not duplicated.
- Reminder scheduler starts with the app (it previously only started via `run.py`, so it never ran under gunicorn).
- Uploads go to a temp folder (audio is deleted right after transcription), safe on read-only/ephemeral hosts.
- Alembic/Flask-Migrate, `config.py`, `scripts/` and the old pytest suite were removed with the factory.

## Environment variables

See `.env.example`. Required: `SECRET_KEY`, `GEMINI_API_KEY`, `SUPABASE`. On the host also set `FLASK_ENV=production`.

## Run locally

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env     # fill SECRET_KEY, GEMINI_API_KEY (SUPABASE optional locally -> SQLite)
python main.py
```
Open http://127.0.0.1:5000/

## Deploy

Push to GitHub, create a web service from the repo, set the env vars above, start command
`gunicorn main:app --workers 1 --threads 4 --timeout 600` (the Procfile has it). Use Python 3.11-3.13.
If your host has a hard request limit (for example 30 s), long audio uploads may still time out there;
pasting a transcript always works.

## Reminder emails

Set the `MAIL_*` variables. Alternatively run once from a platform cron: `flask --app main send-reminders`
(then set `SCHEDULER_ENABLED=false`).
