"""
scheduler_service.py — MailMind V5.0 Final
Tracks scheduled jobs. Gmail APScheduler handles actual sending.
"""
from datetime import datetime
import uuid

scheduled_jobs: list = []


def add_job_to_log(subject: str, recipient: str, send_at: datetime) -> dict:
    job = {
        "id":        str(uuid.uuid4())[:8],
        "recipient": recipient,
        "subject":   subject,
        "send_at":   send_at.strftime("%d %b %Y at %I:%M %p"),
        "status":    "⏳ Scheduled"
    }
    scheduled_jobs.append(job)
    return job


def mark_job_sent(job_id: str, success: bool):
    for job in scheduled_jobs:
        if job["id"] == job_id:
            job["status"] = "✅ Sent" if success else "❌ Failed"
            break


def get_scheduled_jobs() -> list:
    return scheduled_jobs
