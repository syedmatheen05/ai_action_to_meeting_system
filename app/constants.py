"""Shared constants (pure Python, no Flask imports)."""
TASK_STATUSES = ("Pending", "In Progress", "Completed", "Cancelled")
ACTIVE_TASK_STATUSES = ("Pending", "In Progress")
TASK_PRIORITIES = ("Low", "Medium", "High", "Urgent")
TASK_CATEGORIES = ("General", "Follow-up", "Development", "Design", "Research", "Communication", "Review", "Administrative")
MEETING_STATUSES = ("Scheduled", "Completed", "Cancelled")
MEETING_TYPES = ("Team Sync", "Project Review", "Client Call", "Planning", "Brainstorming", "One-on-One",
                 "Interview", "Training", "Other")
AI_BUSY_STATUSES = ("transcribing", "analyzing")
DEFAULT_ASSIGNEE = "Unassigned"
ROLES = ("user", "admin")
TONES = ("positive", "neutral", "negative", "mixed", "tense")
ISSUE_STATUSES = ("Open", "In Review", "Resolved")
DEFAULT_CATEGORIES = (
    ("General", "#7f8ba2"), ("Project", "#8d70ff"), ("Client", "#72e0b9"),
    ("Planning", "#f5b66b"), ("Review", "#59a5ff"), ("Training", "#ff7a9a"),
)
