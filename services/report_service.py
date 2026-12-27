"""Downloadable output: meeting-minutes PDF, analytics PDF/CSV, transcript text.

Note: ReportLab's built-in fonts cover Latin text only. Meetings in other scripts (e.g. Devanagari) are exported
with the transcript .txt download instead of the PDF.
"""
import csv
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ACCENT = colors.HexColor("#5b3fd6")


def _styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("H1x", parent=styles["Title"], fontSize=20, textColor=ACCENT, spaceAfter=6))
    styles.add(ParagraphStyle("H2x", parent=styles["Heading2"], fontSize=12, textColor=ACCENT, spaceBefore=12,
                              spaceAfter=4))
    styles.add(ParagraphStyle("Bodyx", parent=styles["BodyText"], fontSize=10, leading=14))
    return styles


def _p(text, style):
    return Paragraph(escape(text or "").replace("\n", "<br/>"), style)


def _doc(buffer, title):
    return SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                             bottomMargin=16 * mm, title=title, author="NEXUS AI")


def _table(rows, widths, header=True):
    table = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    style = [("FONTSIZE", (0, 0), (-1, -1), 9), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9cfdb")),
             ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eceaff")), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold")]
    table.setStyle(TableStyle(style))
    return table


def minutes_pdf(meeting, minutes):
    """Minutes of Meeting as PDF bytes. `minutes` is a MeetingMinutes row (possibly user-edited)."""
    s = _styles()
    buf = io.BytesIO()
    story = [_p("Minutes of Meeting", s["H1x"]), _p(meeting.title, s["Heading3"])]
    when = meeting.meeting_date.strftime("%A, %d %B %Y, %I:%M %p") if meeting.meeting_date else "—"
    info = [["Date & time", when],
            ["Duration", f"{meeting.duration_minutes} minutes" if meeting.duration_minutes else "Not recorded"],
            ["Location / link", meeting.location or meeting.meeting_link or "Not recorded"],
            ["Participants", ", ".join(p.name for p in meeting.participants) or "Not recorded"]]
    story += [_table([[Paragraph(f"<b>{escape(k)}</b>", s["Bodyx"]), _p(v, s["Bodyx"])] for k, v in info],
                     [38 * mm, 130 * mm], header=False)]
    for heading, text in (("Objectives", minutes.objectives), ("Agenda", minutes.agenda),
                          ("Discussion summary", minutes.discussion), ("Decisions taken", minutes.decisions)):
        story += [_p(heading, s["H2x"]), _p(text or "Not recorded.", s["Bodyx"])]
    story.append(_p("Action items", s["H2x"]))
    rows = [["#", "Action", "Responsible", "Deadline", "Status"]]
    for i, t in enumerate(meeting.tasks, 1):
        if t.status == "Cancelled":
            continue
        rows.append([str(i), _p(t.description, s["Bodyx"]), t.assignee_name or "Unassigned",
                     t.deadline.strftime("%d %b %Y") if t.deadline else "Unspecified", t.status])
    story.append(_table(rows, [8 * mm, 78 * mm, 32 * mm, 26 * mm, 24 * mm]) if len(rows) > 1
                 else _p("No action items.", s["Bodyx"]))
    if minutes.action_items:
        story += [_p("Notes on action items", s["Heading4"]), _p(minutes.action_items, s["Bodyx"])]
    story += [_p("Next meeting", s["H2x"]), _p(minutes.next_meeting or "Not scheduled.", s["Bodyx"])]
    _doc(buf, f"Minutes - {meeting.title}").build(story)
    return buf.getvalue()


def analytics_pdf(user_name, stats, period_label):
    s = _styles()
    buf = io.BytesIO()
    totals = stats["totals"]
    story = [_p("Meeting & Task Analytics Report", s["H1x"]),
             _p(f"Prepared for {user_name} · {period_label}", s["Bodyx"]), Spacer(1, 6)]
    story.append(_table([["Metric", "Value"], ["Meetings", totals["meetings"]], ["Tasks", totals["tasks"]],
                         ["Completed", totals["completed"]], ["Pending", totals["pending"]],
                         ["In progress", totals["in_progress"]], ["Cancelled", totals["cancelled"]],
                         ["Overdue", totals["overdue"]], ["Completion rate", f"{totals['completion_pct']}%"],
                         ["Average meeting duration", f"{stats['duration']['average']} min"
                          if stats["duration"]["average"] else "No durations recorded"]], [80 * mm, 60 * mm]))
    for title, data in (("Meetings per month", stats["meetings_by_month"]), ("Tasks by priority", stats["by_priority"]),
                        ("Meetings by category", stats["by_category"]), ("Meetings by type", stats["by_type"])):
        story.append(_p(title, s["H2x"]))
        story.append(_table([["Label", "Count"]] + [[l, v] for l, v in zip(data["labels"], data["values"])],
                            [100 * mm, 40 * mm]) if data["labels"] else _p("No data.", s["Bodyx"]))
    story.append(_p("Assignee performance", s["H2x"]))
    rows = [["Assignee", "Assigned", "Completed", "Overdue", "Completion"]] + [
        [r["name"], r["assigned"], r["completed"], r["overdue"], f"{r['rate']}%"] for r in stats["assignees"]]
    story.append(_table(rows, [60 * mm, 25 * mm, 25 * mm, 25 * mm, 25 * mm]) if stats["assignees"]
                 else _p("No assigned tasks in this period.", s["Bodyx"]))
    _doc(buf, "Analytics report").build(story)
    return buf.getvalue()


def _csv_safe(value):
    """Stop spreadsheet programs from running a name such as '=HYPERLINK(...)' as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def analytics_csv(stats):
    out = io.StringIO()
    w = csv.writer(out)
    totals = stats["totals"]
    w.writerow(["Section", "Label", "Value"])
    for key, value in totals.items():
        w.writerow(["Totals", key, value])
    for section, key in (("Meetings per month", "meetings_by_month"), ("Tasks by priority", "by_priority"),
                         ("Meetings by category", "by_category"), ("Meetings by type", "by_type"),
                         ("Tasks by status", "by_status"), ("Tasks completed per week", "completed_per_week")):
        for label, value in zip(stats[key]["labels"], stats[key]["values"]):
            w.writerow([section, _csv_safe(label), value])
    w.writerow([])
    w.writerow(["Assignee", "Assigned", "Completed", "Overdue", "Completion %"])
    for r in stats["assignees"]:
        w.writerow([_csv_safe(r["name"]), r["assigned"], r["completed"], r["overdue"], r["rate"]])
    return out.getvalue()


def transcript_text(meeting):
    lines = [f"Transcript - {meeting.title}", f"Date: {meeting.meeting_date:%Y-%m-%d %H:%M}" if meeting.meeting_date else "",
             "", ""]
    current = meeting.current_transcript
    if current and current.segments:
        for seg in current.segments:
            stamp = f"[{seg.start_label}] " if seg.start_label else ""
            who = f"{seg.speaker}: " if seg.speaker else ""
            lines.append(f"{stamp}{who}{seg.text}")
    else:
        lines.append(meeting.transcript or "")
    return "\n".join(lines)
