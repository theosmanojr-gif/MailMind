"""
gmail_service_v2.py — MailMind V5.0 Final (Fixed)
All Gmail operations with proper error handling and live data
"""
import base64, time, json
import email.mime.text
from email.utils import formatdate


def _extract_email(raw: str) -> str:
    if "<" in raw and ">" in raw:
        return raw.split("<")[1].split(">")[0].strip()
    return raw.strip()


def _clean_name(raw: str) -> str:
    """Extract display name, strip email address and quotes."""
    if "<" in raw:
        name = raw.split("<")[0].strip().strip('"').strip("'").strip()
        return name if name else _extract_email(raw)
    return raw.strip()


def get_my_email_from_service(service) -> str:
    try:
        return service.users().getProfile(userId="me").execute().get("emailAddress", "")
    except Exception as e:
        print(f"[gmail] getProfile error: {e}")
        return ""


def _build_raw(subject, body, to, in_reply_to=None, references=None) -> str:
    msg = email.mime.text.MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["To"]      = to or ""
    msg["Date"]    = formatdate(localtime=True)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"]  = (references + " " + in_reply_to).strip() if references else in_reply_to
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")


def _get_body(service, msg_id: str) -> str:
    try:
        msg   = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
        parts = msg.get("payload", {}).get("parts", [])
        for part in parts:
            if part.get("mimeType") == "text/plain":
                data = part["body"].get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
        data = msg.get("payload", {}).get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"[gmail] body error: {e}")
    return ""


def _enrich_messages(service, messages: list, max_results: int = 20) -> list:
    """Fetch full metadata for a list of message refs."""
    emails = []
    for msg_ref in messages[:max_results]:
        try:
            msg = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["From","To","Subject","Date","Message-ID"]
            ).execute()
            headers   = msg.get("payload", {}).get("headers", [])
            label_ids = msg.get("labelIds", [])
            sender    = next((h["value"] for h in headers if h["name"]=="From"),  "")
            to        = next((h["value"] for h in headers if h["name"]=="To"),    "")
            subject   = next((h["value"] for h in headers if h["name"]=="Subject"),"")
            date      = next((h["value"] for h in headers if h["name"]=="Date"),  "")
            mid       = next((h["value"] for h in headers if h["name"]=="Message-ID"),"")
            emails.append({
                "id":            msg_ref["id"],
                "thread_id":     msg.get("threadId", ""),
                "message_id":    mid,
                "sender":        sender,
                "sender_name":   _clean_name(sender),
                "sender_email":  _extract_email(sender),
                "to":            to,
                "subject":       subject,
                "date":          date,
                "snippet":       msg.get("snippet", ""),
                "label_ids":     label_ids,
                "is_important":  "IMPORTANT" in label_ids,
                "is_starred":    "STARRED"   in label_ids,
                "is_unread":     "UNREAD"    in label_ids,
            })
        except Exception as e:
            print(f"[gmail] enrich error msg {msg_ref.get('id','?')}: {e}")
    return emails


# ── FEATURE 6 — Smart Inbox: Important ───────────────────────────────────────
def get_important_emails(service, max_results: int = 20) -> list:
    """Fetch emails tagged Important in Gmail (is:important)."""
    try:
        # Try unread important first
        r    = service.users().messages().list(
            userId="me", q="is:important is:unread in:inbox", maxResults=max_results
        ).execute()
        msgs = r.get("messages", [])
        if not msgs:
            # Fall back to all important inbox
            r    = service.users().messages().list(
                userId="me", q="is:important in:inbox", maxResults=max_results
            ).execute()
            msgs = r.get("messages", [])
        result = _enrich_messages(service, msgs, max_results)
        print(f"[gmail] Important emails: {len(result)}")
        return result
    except Exception as e:
        print(f"[gmail] Important error: {e}")
        return []


def get_starred_emails(service, max_results: int = 10) -> list:
    """Fetch starred emails (is:starred)."""
    try:
        r    = service.users().messages().list(
            userId="me", q="is:starred", maxResults=max_results
        ).execute()
        msgs = r.get("messages", [])
        return _enrich_messages(service, msgs, max_results)
    except Exception as e:
        print(f"[gmail] Starred error: {e}")
        return []


def get_unanswered(service, max_results: int = 15) -> list:
    """Inbox emails not replied to."""
    try:
        r    = service.users().messages().list(
            userId="me", q="in:inbox -from:me is:unread", maxResults=max_results
        ).execute()
        msgs = r.get("messages", [])
        if not msgs:
            r    = service.users().messages().list(
                userId="me", q="in:inbox -from:me", maxResults=max_results
            ).execute()
            msgs = r.get("messages", [])
        result = _enrich_messages(service, msgs, max_results)
        print(f"[gmail] Unanswered: {len(result)}")
        return result
    except Exception as e:
        print(f"[gmail] Unanswered error: {e}")
        return []


def get_waiting_for_reply(service, max_results: int = 8) -> list:
    """Threads where we sent last message and haven't got a reply."""
    try:
        me_email = get_my_email_from_service(service)
        r        = service.users().messages().list(
            userId="me", q="in:sent", maxResults=max_results * 2
        ).execute()
        waiting  = []
        seen     = set()
        for msg_ref in r.get("messages", []):
            try:
                msg = service.users().messages().get(
                    userId="me", id=msg_ref["id"], format="metadata",
                    metadataHeaders=["Subject","To","Date"]
                ).execute()
                thread_id = msg.get("threadId","")
                if thread_id in seen:
                    continue
                seen.add(thread_id)
                headers = msg.get("payload",{}).get("headers",[])
                subject = next((h["value"] for h in headers if h["name"]=="Subject"), "")
                to      = next((h["value"] for h in headers if h["name"]=="To"), "")
                date    = next((h["value"] for h in headers if h["name"]=="Date"), "")
                thread  = service.users().threads().get(
                    userId="me", id=thread_id, format="metadata"
                ).execute()
                t_msgs    = thread.get("messages",[])
                if t_msgs:
                    last_hdrs = t_msgs[-1].get("payload",{}).get("headers",[])
                    last_from = next((h["value"] for h in last_hdrs if h["name"]=="From"), "")
                    if me_email and me_email.lower() in last_from.lower():
                        waiting.append({
                            "sender":       to,
                            "sender_name":  _clean_name(to),
                            "sender_email": _extract_email(to),
                            "subject":      subject,
                            "date":         date,
                            "snippet":      msg.get("snippet",""),
                            "thread_id":    thread_id,
                            "category":     "waiting",
                            "priority":     "normal",
                        })
                if len(waiting) >= max_results:
                    break
            except Exception:
                continue
        print(f"[gmail] Waiting for reply: {len(waiting)}")
        return waiting
    except Exception as e:
        print(f"[gmail] Waiting error: {e}")
        return []


def get_draft_count(service) -> int:
    try:
        r = service.users().drafts().list(userId="me", maxResults=50).execute()
        return len(r.get("drafts", []))
    except Exception:
        return 0


# ── FEATURE 7/22 — Search + Sent/Drafts for Template Discovery ───────────────
def search_emails(service, query: str, me: str = "", max_results: int = 5) -> list:
    import re
    email_re = re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}')
    rec      = query.strip()
    if email_re.search(rec):
        addr  = email_re.search(rec).group(0)
        q     = f"from:{addr} OR to:{addr}"
    else:
        q = rec
    msgs = []
    try:
        r    = service.users().messages().list(userId="me", q=q, maxResults=max_results).execute()
        msgs = r.get("messages", [])
    except Exception as e:
        print(f"[gmail] Search error: {e}")
    if not msgs and " " in rec:
        try:
            r    = service.users().messages().list(userId="me", q=rec.split()[0], maxResults=max_results).execute()
            msgs = r.get("messages", [])
        except Exception:
            pass
    # Enrich with body
    emails = []
    for msg_ref in msgs:
        try:
            msg     = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["From","To","Subject","Message-ID","References","Date"]
            ).execute()
            headers = msg.get("payload",{}).get("headers",[])
            sender  = next((h["value"] for h in headers if h["name"]=="From"),  "")
            to      = next((h["value"] for h in headers if h["name"]=="To"),    "")
            subject = next((h["value"] for h in headers if h["name"]=="Subject"),"")
            mid     = next((h["value"] for h in headers if h["name"]=="Message-ID"),"")
            refs    = next((h["value"] for h in headers if h["name"]=="References"),"")
            date    = next((h["value"] for h in headers if h["name"]=="Date"),  "")
            if not mid:
                try:
                    full = service.users().messages().get(userId="me", id=msg_ref["id"], format="full").execute()
                    for h in full.get("payload",{}).get("headers",[]):
                        if h["name"]=="Message-ID": mid = h["value"]; break
                except Exception:
                    pass
            body = _get_body(service, msg_ref["id"])
            print(f"[gmail] Search found: '{subject}' thread={msg.get('threadId','')} mid={mid[:25] if mid else 'NONE'}")
            emails.append({
                "sender":       sender,
                "sender_name":  _clean_name(sender),
                "sender_email": _extract_email(sender),
                "to":           to,
                "to_email":     _extract_email(to) if to else "",
                "subject":      subject,
                "body":         body[:500] if body else "",
                "snippet":      msg.get("snippet",""),
                "date":         date,
                "thread_id":    msg.get("threadId",""),
                "message_id":   mid,
                "references":   refs,
            })
        except Exception as e:
            print(f"[gmail] Enrich search email error: {e}")
    return emails


def get_gmail_labels(service) -> list:
    try:
        r      = service.users().labels().list(userId="me").execute()
        labels = r.get("labels", [])
        return [
            {"id": l["id"], "name": l["name"], "type": l.get("type","user")}
            for l in labels if l.get("type") == "user"  # only user-created labels
        ]
    except Exception as e:
        print(f"[gmail] Labels error: {e}")
        return []


def get_emails_by_label(service, label_id: str, max_results: int = 20) -> list:
    try:
        r    = service.users().messages().list(
            userId="me", labelIds=[label_id], maxResults=max_results
        ).execute()
        return _enrich_messages(service, r.get("messages",[]), max_results)
    except Exception as e:
        print(f"[gmail] Label emails error: {e}")
        return []


def get_gmail_drafts(service, max_results: int = 8) -> list:
    try:
        r     = service.users().drafts().list(userId="me", maxResults=max_results).execute()
        items = []
        for d in r.get("drafts", []):
            try:
                full    = service.users().drafts().get(userId="me", id=d["id"], format="metadata",
                              metadataHeaders=["Subject","To"]).execute()
                msg     = full.get("message",{})
                headers = msg.get("payload",{}).get("headers",[])
                subject = next((h["value"] for h in headers if h["name"]=="Subject"), "")
                to      = next((h["value"] for h in headers if h["name"]=="To"), "")
                body    = _get_body(service, msg.get("id","")) if msg.get("id") else ""
                if subject or body:
                    items.append({"source":"draft","subject":subject,"to":to,"body":body[:600],"draft_id":d["id"]})
            except Exception:
                continue
        return items
    except Exception as e:
        print(f"[gmail] Drafts error: {e}")
        return []


def get_sent_emails(service, max_results: int = 10) -> list:
    try:
        r    = service.users().messages().list(
            userId="me", q="in:sent", maxResults=max_results
        ).execute()
        emails = []
        for msg_ref in r.get("messages",[]):
            try:
                msg     = service.users().messages().get(
                    userId="me", id=msg_ref["id"], format="metadata",
                    metadataHeaders=["Subject","To","Date"]).execute()
                headers = msg.get("payload",{}).get("headers",[])
                subject = next((h["value"] for h in headers if h["name"]=="Subject"), "")
                to      = next((h["value"] for h in headers if h["name"]=="To"), "")
                body    = _get_body(service, msg_ref["id"])
                emails.append({"source":"sent","subject":subject,"to":to,"body":body[:600]})
            except Exception:
                continue
        return emails
    except Exception as e:
        print(f"[gmail] Sent error: {e}")
        return []


# ── FEATURE 10 — Conversation Timeline ───────────────────────────────────────
def get_conversation_timeline(service, thread_id: str) -> list:
    try:
        thread   = service.users().threads().get(
            userId="me", id=thread_id, format="metadata",
            metadataHeaders=["From","To","Subject","Date","Message-ID"]
        ).execute()
        timeline = []
        for msg in thread.get("messages",[]):
            headers = msg.get("payload",{}).get("headers",[])
            sender  = next((h["value"] for h in headers if h["name"]=="From"),  "")
            to      = next((h["value"] for h in headers if h["name"]=="To"),    "")
            subject = next((h["value"] for h in headers if h["name"]=="Subject"),"")
            date    = next((h["value"] for h in headers if h["name"]=="Date"),  "")
            mid     = next((h["value"] for h in headers if h["name"]=="Message-ID"),"")
            body    = _get_body(service, msg["id"])
            timeline.append({
                "id":           msg["id"],
                "thread_id":    thread_id,
                "message_id":   mid,
                "sender":       sender,
                "sender_name":  _clean_name(sender),
                "sender_email": _extract_email(sender),
                "to":           to,
                "subject":      subject,
                "date":         date,
                "body":         body[:1000],
                "snippet":      msg.get("snippet",""),
                "label_ids":    msg.get("labelIds",[]),
                "is_unread":    "UNREAD" in msg.get("labelIds",[]),
            })
        return timeline
    except Exception as e:
        print(f"[gmail] Timeline error: {e}")
        return []


# ── FEATURE 17/18 — Send ─────────────────────────────────────────────────────
def send_now(service, subject, body, to, thread_id=None, in_reply_to=None, references=None) -> bool:
    try:
        raw     = _build_raw(subject, body, to, in_reply_to, references)
        payload = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
            print(f"[gmail] Sending reply in thread: {thread_id}")
        else:
            print(f"[gmail] Sending new email to: {to}")
        r = service.users().messages().send(userId="me", body=payload).execute()
        print(f"[gmail] Sent! id={r.get('id')} thread={r.get('threadId')}")
        return True
    except Exception as e:
        print(f"[gmail] Send failed: {e}")
        return False


# ── FEATURE 19 — Schedule Email (APScheduler) ────────────────────────────────
_scheduler = None

def _get_scheduler():
    global _scheduler
    if _scheduler is None or not _scheduler.running:
        from apscheduler.schedulers.background import BackgroundScheduler
        _scheduler = BackgroundScheduler()
        _scheduler.start()
        print("[gmail] APScheduler started.")
    return _scheduler


def schedule_email(service, subject, body, to, send_at, thread_id=None,
                   in_reply_to=None, references=None, job_id=None) -> bool:
    try:
        creds_json = service._http.credentials.to_json()
        jid        = job_id or f"mail_{int(time.time())}"
        _get_scheduler().add_job(
            func=_fire_job, trigger="date", run_date=send_at,
            args=[creds_json, subject, body, to, thread_id, in_reply_to, references, jid],
            id=jid, misfire_grace_time=300, replace_existing=True,
        )
        print(f"[gmail] Scheduled {jid} for {send_at}")
        return True
    except Exception as e:
        print(f"[gmail] Schedule failed: {e}")
        return False


def _fire_job(creds_json, subject, body, to, thread_id, in_reply_to, references, job_id):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build as _build
    try:
        creds   = Credentials.from_authorized_user_info(json.loads(creds_json))
        service = _build("gmail", "v1", credentials=creds)
        success = send_now(service, subject, body, to, thread_id, in_reply_to, references)
    except Exception as e:
        print(f"[gmail] Fire job error: {e}")
        success = False
    from scheduler_service import mark_job_sent
    mark_job_sent(job_id, success)


def create_draft(service, subject, body, to="") -> str:
    try:
        raw   = _build_raw(subject, body, to)
        draft = service.users().drafts().create(
            userId="me", body={"message": {"raw": raw}}
        ).execute()
        return draft.get("id","")
    except Exception as e:
        print(f"[gmail] Draft failed: {e}")
        return ""


def rank_email_priority(subject: str, body: str, sender: str) -> str:
    urgent    = ["urgent","asap","immediately","deadline","today","emergency","critical","action required"]
    important = ["interview","offer","placement","hiring","invitation","meeting","follow up","proposal"]
    text      = (subject+" "+body).lower()
    if any(k in text for k in urgent):    return "urgent"
    if any(k in text for k in important): return "important"
    return "normal"
