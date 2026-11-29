"""
gemini_service.py — MailMind V5.0 Final
All AI features: generation, improvement, refinement, analysis,
template discovery, meeting detection, attachment reminder,
smart priority, productivity score, draft recommendations
Uses direct HTTP — works with AQ. and AIza keys
"""
import json, os, re, urllib.request, urllib.error

DEFAULT_KEY   = os.environ.get("GEMINI_API_KEY", "YOUR_GEMINI_KEY_HERE")
DEFAULT_MODEL = "gemini-2.5-flash"
API_URL       = f"https://generativelanguage.googleapis.com/v1beta/models/{DEFAULT_MODEL}:generateContent?key={{key}}"

SUGGESTIONS_MAP = {
    "follow-up":    ["Add a specific meeting time", "Mention previous discussion topic", "Keep it concise"],
    "thank":        ["Mention specifically what you're thankful for", "Keep it warm and brief"],
    "invite":       ["Include event date and venue", "Add RSVP deadline", "Mention agenda"],
    "meeting":      ["Propose 2-3 time slots", "Include meeting link", "Mention agenda"],
    "introduction": ["Mention mutual connection if any", "State your purpose clearly"],
    "reminder":     ["Be polite but firm", "Mention original deadline"],
    "appreciation": ["Be specific about what impressed you"],
    "negotiation":  ["State your position clearly", "Offer alternatives"],
    "complaint":    ["Be factual and professional", "State desired resolution"],
    "reply":        ["Reference their original message", "Address all their points"],
    "general":      ["Be clear and concise", "State your purpose in the first line"],
}

CONTACTS_DATA = {}
try:
    with open("contacts.json") as f:
        CONTACTS_DATA = json.load(f)
except Exception:
    pass


def _generate(prompt: str, gemini_key: str = "") -> str:
    """Core HTTP call to Gemini API."""
    key = (gemini_key or DEFAULT_KEY).strip()
    url = API_URL.format(key=key)
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 1024}
    }).encode()
    req = urllib.request.Request(url, data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        if e.code == 429:
            raise RuntimeError("QUOTA_EXCEEDED")
        raise RuntimeError(f"HTTP {e.code}: {body[:120]}")
    except Exception as e:
        raise RuntimeError(str(e)[:200])


def parse_subject_body(text: str) -> tuple:
    """Robustly parse SUBJECT/BODY from any Gemini output format."""
    text    = re.sub(r'\*+', '', text).strip()
    subject = ""
    body    = ""
    sm      = re.search(r'(?im)^subject:\s*(.+)?$', text)
    bm      = re.search(r'(?im)^body:\s*', text)
    if sm:
        subject = (sm.group(1) or "").strip()
        if not subject:
            for line in text[sm.end():].splitlines():
                line = line.strip()
                if line and not line.lower().startswith("body"):
                    subject = line; break
    if bm:
        body = text[bm.end():].strip()
    elif sm:
        body  = text[sm.end():].strip()
        lines = body.splitlines()
        if lines and lines[0].strip() == subject:
            body = "\n".join(lines[1:]).strip()
    return subject.strip().strip('"'), body.strip()


def _get_contact_context(recipient: str) -> str:
    for name, data in CONTACTS_DATA.items():
        if name.lower() in recipient.lower() or recipient.lower() in name.lower():
            return (f"Known contact: {name} | Company: {data.get('company','N/A')} "
                    f"| Last: {data.get('date','N/A')} | Topic: {data.get('topic','N/A')}")
    return ""


# ── Feature 14/15 — Email Generation with all tone support ──────────────────
def generate_reply_with_kb(emails: list, instruction: str, tone: str = "professional",
                            gemini_key: str = "", kb_context: str = "",
                            template_hint: str = "", signoff: str = "MailMind User") -> str:
    ctx = ""
    if emails:
        ctx = "Previous emails in this conversation:\n"
        for i, e in enumerate(emails[:3], 1):
            ctx += f"\n{i}. From: {e.get('sender','')} | Subject: {e.get('subject','')}\n"
            if e.get("body"): ctx += f"   Preview: {e['body'][:200]}\n"

    template_section = ""
    if template_hint:
        template_section = f"\nOrganisation Template (use as base, personalise):\n{template_hint[:600]}\n"

    contact_ctx = _get_contact_context(instruction.split()[-1] if instruction else "")

    prompt = f"""You are MailMind, a professional email assistant.

Instruction: {instruction}
Tone: {tone}
{ctx}
{kb_context[:600] if kb_context else ""}
{contact_ctx}
{template_section}

Write a {tone} email. Return EXACTLY this format (no markdown, no asterisks):

SUBJECT:
<subject line>

BODY:
<full email body>

End with:
Best regards,
{signoff}"""

    result = _generate(prompt, gemini_key)
    print(f"[gemini] Generated preview: {result[:80]}")
    return result


def generate_reply(emails: list, instruction: str, tone: str = "professional",
                   gemini_key: str = "", signoff: str = "MailMind User") -> str:
    return generate_reply_with_kb(emails, instruction, tone, gemini_key, signoff=signoff)


# ── Feature 20 — AI Rewrite Tools ───────────────────────────────────────────
def improve_email(subject: str, body: str, mode: str, gemini_key: str = "") -> str:
    instructions = {
        "improve":  "Improve to be more compelling and professional.",
        "shorter":  "Make significantly shorter, keep key message.",
        "formal":   "Rewrite in formal corporate tone.",
        "friendly": "Rewrite in warm friendly tone.",
        "grammar":  "Fix all grammar and spelling errors.",
        "rewrite":  "Completely rewrite, same intent.",
        "expand":   "Expand with more detail and context.",
        "persuasive":"Rewrite in a persuasive, compelling tone.",
        "apologetic":"Rewrite with an apologetic, empathetic tone.",
        "executive": "Rewrite in a concise executive tone.",
    }
    prompt = f"""{instructions.get(mode, "Improve this email.")}

Subject: {subject}
Body:
{body}

Return EXACTLY (no markdown):
SUBJECT:
<new subject>

BODY:
<new body>"""
    try:
        return _generate(prompt, gemini_key)
    except Exception:
        return f"SUBJECT:\n{subject}\n\nBODY:\n{body}"


# ── Feature 26 — Refinement chat ────────────────────────────────────────────
def refine_email(subject: str, body: str, instruction: str,
                 gemini_key: str = "", signoff: str = "MailMind User") -> str:
    prompt = f"""Refine this email based on user feedback.

Current email:
Subject: {subject}
Body:
{body}

User instruction: {instruction}

Apply ONLY what the instruction asks. Keep everything else the same.
Return EXACTLY (no markdown):
SUBJECT:
<subject>

BODY:
<body>

End with:
Best regards,
{signoff}"""
    try:
        return _generate(prompt, gemini_key)
    except Exception as e:
        raise RuntimeError(str(e))


# ── Feature 6/39 — Inbox Analysis & Follow-up Detection ─────────────────────
def analyze_emails_for_followup(emails: list, gemini_key: str = "") -> str:
    if not emails: return "No unanswered emails found."
    lst = "\n".join([f"{i}. From: {e.get('sender','')} | {e.get('subject','')} | {e.get('snippet','')[:100]}"
                     for i, e in enumerate(emails[:10], 1)])
    prompt = f"""Analyze these unanswered emails and prioritize:

{lst}

Format:
🔴 URGENT (reply today):
🟡 FOLLOW-UP (this week):
🟢 LOW PRIORITY:

Be concise and actionable."""
    try:
        return _generate(prompt, gemini_key)
    except Exception as e:
        return f"Error: {e}"


# ── Feature 5 — Daily AI Briefing ───────────────────────────────────────────
def generate_morning_brief(unanswered: list, scheduled: list, gemini_key: str = "") -> str:
    senders = ', '.join([e.get('sender','').split('<')[0].strip() for e in unanswered[:3]])
    prompt  = f"""Write one sentence morning brief (max 15 words).
Unanswered: {len(unanswered)}, Scheduled today: {len(scheduled)}, Top senders: {senders}
Return ONLY the sentence."""
    try:
        return _generate(prompt, gemini_key)
    except Exception:
        return "Your inbox is ready. Have a productive day!"


# ── Feature 21 — Smart Suggestions ──────────────────────────────────────────
def get_smart_suggestions(intent: str, emails: list) -> list:
    base = SUGGESTIONS_MAP.get(intent, SUGGESTIONS_MAP["general"])
    if emails:
        subj = emails[0].get("subject", "").lower()
        if "deadline" in subj:   base = ["Mention the deadline clearly"] + base
        elif "meeting" in subj:  base = ["Propose specific time slots"] + base
        elif "hr" in subj:       base = ["Reference the specific role"] + base
        elif "interview" in subj: base = ["Confirm date/time/location"] + base
    return base[:3]


# ── Feature 22 — AI Template Discovery from Gmail ───────────────────────────
def find_similar_template_in_gmail(command: str, sent_emails: list,
                                    draft_emails: list, gemini_key: str = "") -> dict:
    all_emails = (sent_emails or [])[:5] + (draft_emails or [])[:5]
    if not all_emails: return None
    lst = "\n".join([f"{i}. [{e['source'].upper()}] Subject: {e['subject']} | {e['body'][:120]}"
                     for i, e in enumerate(all_emails, 1)])
    prompt = f"""User wants to: {command}

Gmail emails (sent/drafts):
{lst}

Is any email similar to what the user wants to write? Return ONLY JSON:
{{"found": true/false, "index": <1-based or 0>, "reason": "brief explanation"}}"""
    try:
        result = _generate(prompt, gemini_key)
        match  = re.search(r'\{.*\}', result, re.DOTALL)
        if match:
            data = json.loads(match.group(0))
            if data.get("found") and data.get("index", 0) > 0:
                idx = data["index"] - 1
                if idx < len(all_emails):
                    return {**all_emails[idx], "match_reason": data.get("reason","")}
    except Exception as e:
        print(f"[gemini] Template discovery: {e}")
    return None


# ── Feature 40 — Meeting Detection ───────────────────────────────────────────
def detect_meeting_in_email(subject: str, body: str, gemini_key: str = "") -> dict:
    prompt = f"""Analyze for meeting/interview/call mentions.
Subject: {subject}
Body: {body[:400]}
Return ONLY JSON: {{"has_meeting": true/false, "type": "meeting/interview/call/none", "suggested_time": "extracted or empty", "action": "what to do or empty"}}"""
    try:
        result = _generate(prompt, gemini_key)
        match  = re.search(r'\{.*\}', result, re.DOTALL)
        if match: return json.loads(match.group(0))
    except Exception:
        pass
    return {"has_meeting": False, "type": "none", "suggested_time": "", "action": ""}


# ── Feature 41 — Attachment Reminder ────────────────────────────────────────
def check_attachment_mention(subject: str, body: str) -> bool:
    keywords = ["attach", "brochure", "document", "pdf", "file", "enclosed",
                "please find", "herewith", "sharing", "sending you", "annexure"]
    text = (subject + " " + body).lower()
    return any(k in text for k in keywords)


# ── Feature 42 — Smart Priority ─────────────────────────────────────────────
def rank_email_priority(subject: str, body: str, sender: str) -> str:
    urgent    = ["urgent", "asap", "immediately", "deadline", "today", "emergency", "critical", "action required"]
    important = ["interview", "offer", "placement", "hiring", "invitation", "meeting", "follow up", "proposal"]
    text = (subject + " " + body).lower()
    if any(k in text for k in urgent):    return "urgent"
    if any(k in text for k in important): return "important"
    return "normal"


# ── Feature 29 — AI Productivity Score ───────────────────────────────────────
def calculate_productivity_score(emails_automated: int, time_saved_mins: int) -> dict:
    score      = min(100, emails_automated * 2 + time_saved_mins // 5)
    hours_saved = round(time_saved_mins / 60, 1)
    return {
        "score":            score,
        "emails_automated": emails_automated,
        "time_saved_hrs":   hours_saved,
        "grade":            "A+" if score>=90 else "A" if score>=80 else "B" if score>=70 else "C",
    }


# ── Feature 43 — Proactive Draft Recommendations ─────────────────────────────
def generate_draft_recommendations(unanswered: list, contacts: list) -> list:
    recs = []
    for e in unanswered[:3]:
        sender = e.get("sender","").split("<")[0].strip()
        recs.append({
            "type": "reply", "icon": "📧",
            "title":   f"Reply to {sender}",
            "reason":  f"Re: {e.get('subject','')}",
            "command": f"Reply to {e.get('sender','')}",
            "priority": "high",
        })
    for c in contacts[:2]:
        name = c.get("name") or c.get("email","").split("@")[0]
        recs.append({
            "type": "followup", "icon": "🔄",
            "title":   f"Follow up with {name}",
            "reason":  f"No reply in {c.get('days_since',5)}+ days",
            "command": f"Follow up with {c.get('email','')}",
            "priority": "medium",
        })
    return recs[:5]


# ── Feature 7 — Universal Search AI Summary ──────────────────────────────────
def search_emails_ai(query: str, emails: list, gemini_key: str = "") -> str:
    if not emails: return "No emails found matching your search."
    lst = "\n".join([f"- {e.get('sender','')} | {e.get('subject','')} | {e.get('body','')[:80]}"
                     for e in emails[:10]])
    try:
        return _generate(f'User searched: "{query}"\n\nEmails:\n{lst}\n\nSummarize results and suggest action. Be concise.', gemini_key)
    except Exception:
        return f"Found {len(emails)} emails."
