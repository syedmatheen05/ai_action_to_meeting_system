-- Run once in the Supabase SQL Editor (after `flask --app main init-db`).
-- Turns on row level security with no policies, so Supabase's public Data API cannot read or write these tables.
-- The Flask app connects as the table owner (postgres), which is not affected. No data is changed.
-- If something else of yours reads these tables through the Data API, it will stop seeing rows.
ALTER TABLE IF EXISTS public."activity_log" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."ai_operation" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."chat_message" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."document" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."issue_report" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting_category" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting_decision" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting_minutes" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting_participant" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."meeting_summary" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."notification" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."participant" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."password_reset_token" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."task" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."task_comment" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."task_history" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."transcript" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."transcript_segment" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."user" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."user_preference" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."workspace_message" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."alembic_version" ENABLE ROW LEVEL SECURITY;
