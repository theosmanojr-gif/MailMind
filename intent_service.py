"""
intent_service.py — MailMind V5.0 Final
Extracts intent, recipient, schedule, tone via Gemini API (direct HTTP)
Supports all 13 intent types from the product spec
"""
import os, re, json, urllib.request, urllib.error
from datetime import datetime

DEFAULT_KEY = os.environ.get("GEMINI_API_KEY", "YOUR_GEMINI_KEY_HERE")
EMAIL_RE    = re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}')
API_URL     = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"


def _call(prompt: str, key: str) -> str:
    url     = API_URL.format(key=key.strip())
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
    req     = urllib.request.Request(url, data=payload,
                headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()


def understand_command(command: str, gemini_key: str = "") -> dict:
    """
    Extract structured info from natural language command.
    Supports all intents: follow-up, thank, invite, reply, reminder,
    meeting, introduction, appreciation, complaint, negotiation,
    memory, schedule, search, general
    """
    today        = datetime.now().strftime("%d %B %Y")
    direct_email = EMAIL_RE.search(command)
    key          = (gemini_key or DEFAULT_KEY).strip()

    prompt = f"""You are an email assistant. Today: {today}.

Command: {command}

INTENT options (pick exactly one):
- memory      → user asks who to follow up with / what emails need action
- schedule    → user wants to send at a specific date/time
- search      → user wants to search emails/contacts/templates
- follow-up   → following up on a previous conversation
- thank       → sending a thank you note
- invite      → inviting someone to an event/drive/meeting
- reply       → replying to an email
- reminder    → sending a reminder
- meeting     → requesting a meeting or interview
- introduction → introducing yourself to someone new
- appreciation → expressing appreciation
- complaint   → raising a complaint or concern
- negotiation → negotiating terms or conditions
- general     → anything else

RECIPIENT: person's name or email address. If email in command, copy exactly. Else extract name. UNKNOWN if none.
SCHEDULE: YYYY-MM-DD HH:MM if date/time mentioned, else leave empty.
TONE: professional | formal | friendly | casual | academic | executive | persuasive (default: professional)

Return ONLY these 4 lines (no extra text, no markdown):
INTENT: <value>
RECIPIENT: <value>
SCHEDULE: <value>
TONE: <value>"""

    result = {"intent": "general", "recipient": "UNKNOWN", "schedule": "", "tone": "professional"}
    try:
        raw = _call(prompt, key)
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("INTENT:"):    result["intent"]    = line.replace("INTENT:","").strip().lower()
            elif line.startswith("RECIPIENT:"): result["recipient"] = line.replace("RECIPIENT:","").strip()
            elif line.startswith("SCHEDULE:"): result["schedule"]  = line.replace("SCHEDULE:","").strip()
            elif line.startswith("TONE:"):    result["tone"]      = line.replace("TONE:","").strip().lower()
    except Exception as e:
        print(f"[intent] Error: {e}")

    # Fallback: if email in command but Gemini missed it
    if result["recipient"] == "UNKNOWN" and direct_email:
        result["recipient"] = direct_email.group(0)
        print(f"[intent] Email fallback: {result['recipient']}")

    result["recipient"] = result["recipient"].strip("\"'")
    print(f"[intent] intent={result['intent']} recipient={result['recipient']}")
    return result
