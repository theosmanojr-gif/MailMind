"""
main.py — MailMind Milestone 3 (Team Edition)
Multi-tenant SaaS: organizations, roles, shared templates, knowledge base, analytics
"""
import json, os
from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, RedirectResponse
from datetime import datetime

from database import (
    init_db, get_org_by_domain, get_org_by_id, get_all_orgs,
    add_org, update_org, check_org_access,
    get_user_by_id, get_org_users, get_or_create_user,
    update_user_role, deactivate_user,
    create_session, get_session, delete_session,
    get_org_templates, find_matching_template, add_template,
    update_template, increment_template_use,
    get_org_knowledge, get_knowledge_context, add_knowledge, delete_knowledge,
    log_usage, get_org_analytics, get_super_admin_analytics,
    create_invitation, get_invitation, use_invitation,
    # New V5 features
    upsert_contact, get_user_contacts, get_contacts_needing_followup,
    get_user_prefs, upsert_user_prefs, increment_productivity,
    audit, get_audit_logs,
    create_ticket, get_tickets, update_ticket,
)
from auth_service import get_auth_url, handle_oauth_callback, get_user_gmail_service, get_user_gemini_key
from scheduler_service import add_job_to_log, get_scheduled_jobs

SUPER_ADMIN = os.environ.get("SUPER_ADMIN_EMAIL", "")

init_db()

app = FastAPI()
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

REPLY_INTENTS = {"follow-up", "reply", "thank", "reminder", "appreciation"}


# ── Auth helpers ──────────────────────────────────────────────────────────────
def get_session_user(request: Request) -> dict:
    return get_session(request.cookies.get("mm_session"))

def require_auth(request: Request):
    u = get_session_user(request)
    if not u:
        raise RedirectResponse("/")
    return u

def require_role(user: dict, *roles):
    return user.get("role") in roles


# ═══════════════════════════════════════════════════════════════════
# PUBLIC ROUTES
# ═══════════════════════════════════════════════════════════════════

@app.get("/")
def root(request: Request):
    if get_session_user(request):
        return RedirectResponse("/app")
    return templates.TemplateResponse(request=request, name="landing.html", context={})

@app.get("/login")
def login(request: Request):
    if get_session_user(request):
        return RedirectResponse("/app")
    return RedirectResponse(get_auth_url())

@app.get("/auth/callback")
def auth_callback(request: Request, code: str = None, error: str = None, state: str = ""):
    if error or not code:
        return RedirectResponse(f"/login-error?msg={error or 'No code received'}")
    session_token, err = handle_oauth_callback(code, state)
    if err:
        return RedirectResponse(f"/login-error?msg={err}")
    response = RedirectResponse("/app")
    response.set_cookie("mm_session", session_token, httponly=True, max_age=604800, samesite="lax")
    return response

@app.get("/login-error")
def login_error(request: Request, msg: str = "Authentication failed."):
    return templates.TemplateResponse(request=request, name="login_error.html", context={"msg": msg})

@app.get("/logout")
def logout(request: Request):
    token = request.cookies.get("mm_session")
    if token: delete_session(token)
    r = RedirectResponse("/")
    r.delete_cookie("mm_session")
    return r


# ═══════════════════════════════════════════════════════════════════
# MAIN APP
# ═══════════════════════════════════════════════════════════════════

@app.get("/app")
def app_home(request: Request):
    user = get_session_user(request)
    if not user: return RedirectResponse("/")

    # Always ensure super admin has correct role in DB
    if user.get("email","").lower() == SUPER_ADMIN.lower() and user.get("role") != "super_admin":
        from database import get_db
        conn = get_db()
        conn.execute("UPDATE users SET role='super_admin' WHERE email=?", (user["email"],))
        conn.commit()
        conn.close()
        user["role"] = "super_admin"

    org = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    return templates.TemplateResponse(request=request, name="app.html", context={
        "user":     user,
        "org":      org,
        "is_admin": require_role(user, "org_admin", "super_admin"),
        "is_super": user.get("role") == "super_admin",
    })


# ═══════════════════════════════════════════════════════════════════
# GENERATE EMAIL
# ═══════════════════════════════════════════════════════════════════

@app.post("/generate")
async def generate(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"type":"error","message":"Not logged in."}, status_code=401)

    form    = await request.form()
    command = form.get("command","").strip()
    tone    = form.get("tone","professional")
    if not command: return JSONResponse({"type":"error","message":"Please enter a command."})

    org        = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    gemini_key = org["gemini_key"] if org else ""
    org_id     = user.get("org_id")

    if not gemini_key:
        return JSONResponse({"type":"error","message":"No Gemini API key configured for your organisation. Contact your admin."})

    from intent_service import understand_command
    from gemini_service import generate_reply, parse_subject_body, get_smart_suggestions, analyze_emails_for_followup, generate_morning_brief
    from gmail_service_v2 import search_emails, get_my_email_from_service

    parsed    = understand_command(command, gemini_key)
    intent    = parsed["intent"]
    recipient = parsed["recipient"]
    schedule  = parsed["schedule"]

    if intent == "memory":
        from gmail_service_v2 import get_unanswered
        gmail     = get_user_gmail_service(user)
        unanswered = get_unanswered(gmail) if gmail else []
        analysis  = analyze_emails_for_followup(unanswered, gemini_key)
        log_usage(user["user_id"], org_id, "memory")
        return JSONResponse({"type":"memory","analysis":analysis,"count":len(unanswered)})

    if recipient == "UNKNOWN":
        return JSONResponse({"type":"error","message":"Could not identify a recipient."})

    # Feature 22: AI Template Discovery — search Gmail sent+drafts FIRST, then org templates
    template_match      = None
    gmail_template_hint = None
    if gmail:
        try:
            from gmail_service_v2 import get_sent_emails, get_gmail_drafts
            from gemini_service import find_similar_template_in_gmail
            sent_emails  = get_sent_emails(gmail, max_results=8)
            draft_emails = get_gmail_drafts(gmail, max_results=5)
            gmail_template_hint = find_similar_template_in_gmail(command, sent_emails, draft_emails, gemini_key)
            if gmail_template_hint:
                print(f"[main] Found Gmail template: {gmail_template_hint.get('subject','?')} ({gmail_template_hint.get('source','?')})")
        except Exception as ex:
            print(f"[main] Gmail template discovery error: {ex}")

    # Then check org templates
    if org_id:
        template_match = find_matching_template(org_id, command)

    gmail  = get_user_gmail_service(user)
    ME     = get_my_email_from_service(gmail) if gmail else ""

    # If user explicitly provided an email address, use it directly
    # Otherwise search by name
    import re as _re
    _email_re = _re.compile(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}')
    forced_email = form.get("forced_email", "").strip()  # set when user picks from ambiguity modal

    if forced_email:
        # User already chose — search specifically for this email
        emails = search_emails(gmail, forced_email, ME) if gmail else []
    else:
        emails = search_emails(gmail, recipient, ME) if gmail else []

    conv_emails = []
    thread_id = in_reply_to = references = ""
    sender_email = recipient

    if emails:
        # ── AMBIGUITY DETECTION ──────────────────────────────────────────
        # Collect all unique non-me email addresses found in results
        unique_contacts = {}  # email → display name
        for e in emails:
            for addr_field in ["sender_email", "to_email"]:
                addr = e.get(addr_field, "")
                if addr and addr.lower() != ME.lower() and addr not in unique_contacts:
                    display = e["sender"].split("<")[0].strip() if addr_field == "sender_email" else addr
                    unique_contacts[addr] = display

        # If multiple distinct contacts AND no forced choice yet → ask user
        if len(unique_contacts) > 1 and not forced_email:
            choices = [{"email": k, "name": v} for k, v in unique_contacts.items()]
            return JSONResponse({
                "type":      "ambiguous",
                "message":   f"Found {len(choices)} different people matching '{recipient}'. Which one did you mean?",
                "choices":   choices,
                "command":   command,   # pass back so frontend can re-submit
                "tone":      tone,
            })

        for e in emails:
            conv_emails.append({"sender":e["sender"],"subject":e["subject"],"snippet":e["body"][:120] if e.get("body") else ""})
        latest = emails[0]
        thread_id    = latest.get("thread_id","")
        in_reply_to  = latest.get("message_id","")
        references   = latest.get("references","")
        ls = latest.get("sender_email","")
        lt = latest.get("to_email","")
        if ls and ls.lower() != ME.lower():   sender_email = ls
        elif lt and lt.lower() != ME.lower(): sender_email = lt

    # Get org knowledge base context
    kb_context = get_knowledge_context(org_id) if org_id else ""

    try:
        from gemini_service import generate_reply_with_kb
        # Build signoff from user's name + org name
        user_first = (user.get("name") or "").strip() or "MailMind User"
        org_name   = org["name"] if org else ""
        signoff    = f"{user_first}, {org_name}" if org_name else user_first
        # Priority: org template > gmail sent/draft template
        template_body = ""
        if template_match:
            template_body = template_match["body"]
        elif gmail_template_hint:
            template_body = gmail_template_hint.get("body","")

        generated = generate_reply_with_kb(emails, command, tone, gemini_key, kb_context,
                                           template_body, signoff=signoff)
    except Exception as e:
        if "QUOTA_EXCEEDED" in str(e):
            return JSONResponse({"type":"quota_error","message":"Gemini API quota exceeded.",
                "wait":"Contact your admin to update the Gemini API key."})
        return JSONResponse({"type":"error","message":f"AI error: {str(e)[:120]}"})

    subject, body = parse_subject_body(generated)
    if not subject and not body:
        return JSONResponse({"type":"error","message":"AI response parsing failed. Try again."})

    if intent in REPLY_INTENTS and subject and not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"

    if template_match:
        increment_template_use(template_match["id"])

    log_usage(user["user_id"], org_id, "generate", {"intent": intent, "recipient": sender_email})
    # V5: Track contact relationship memory
    if sender_email and "@" in sender_email:
        try:
            recipient_name = conv_emails[0]["sender"].split("<")[0].strip() if conv_emails else ""
            upsert_contact(user["user_id"], org_id, sender_email, recipient_name)
        except Exception: pass
    # V5: Increment productivity score (3 mins saved per email generated)
    try:
        increment_productivity(user["user_id"], emails=1, time_mins=3)
    except Exception: pass
    # V5: Audit log
    try:
        audit(user["user_id"], org_id, "generate_email", "email", {"intent": intent, "to": sender_email})
    except Exception: pass

    return JSONResponse({
        "type":            "email",
        "intent":          intent.replace("-"," ").title(),
        "recipient_name":  conv_emails[0]["sender"].split("<")[0].strip() if conv_emails else recipient,
        "recipient_email": sender_email,
        "confidence":      95 if emails else 72,
        "subject":         subject,
        "body":            body,
        "conv_emails":     conv_emails,
        "thread_id":       thread_id,
        "in_reply_to":     in_reply_to,
        "references":      references,
        "is_reply_intent": intent in REPLY_INTENTS and bool(thread_id),
        "schedule_hint":   schedule,
        "suggestions":     get_smart_suggestions(intent, emails),
        "email_count":     len(conv_emails),
        "template_used":   template_match["name"] if template_match else (
                           f"Gmail {gmail_template_hint['source'].upper()}: {gmail_template_hint.get('subject','')}"
                           if gmail_template_hint else None),
    })


# ═══════════════════════════════════════════════════════════════════
# EMAIL ACTIONS
# ═══════════════════════════════════════════════════════════════════

@app.post("/improve")
async def improve(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"type":"error"}, status_code=401)
    form = await request.form()
    org  = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key  = org["gemini_key"] if org else ""
    from gemini_service import improve_email, parse_subject_body
    result = improve_email(form.get("subject",""), form.get("body",""), form.get("mode","improve"), key)
    ns, nb = parse_subject_body(result)
    log_usage(user["user_id"], user.get("org_id"), "improve")
    return JSONResponse({"subject": ns or form.get("subject",""), "body": nb or form.get("body","")})


@app.post("/send-now")
async def send_now(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False}, status_code=401)
    form  = await request.form()
    gmail = get_user_gmail_service(user)
    from gmail_service_v2 import send_now as _send
    use_t = form.get("reply_mode") == "thread"
    success = _send(gmail, form.get("subject",""), form.get("body",""),
                    form.get("recipient_email",""),
                    form.get("thread_id","") if use_t else None,
                    form.get("in_reply_to","") if use_t else None,
                    form.get("references","")  if use_t else None)
    log_usage(user["user_id"], user.get("org_id"), "send", {"to": form.get("recipient_email","")})
    if success:
        try:
            audit(user["user_id"], user.get("org_id"), "send_email", "email", {"to": form.get("recipient_email","")})
            increment_productivity(user["user_id"], time_mins=2)
        except Exception: pass
    return JSONResponse({"ok":success,"message":f"✅ Sent to {form.get('recipient_email')}!" if success else "❌ Send failed."})


@app.post("/schedule")
async def schedule_route(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False}, status_code=401)
    form = await request.form()
    try:
        send_at = datetime.strptime(f"{form.get('send_date')} {form.get('send_time')}", "%Y-%m-%d %H:%M")
    except ValueError:
        return JSONResponse({"ok":False,"message":"❌ Invalid date/time."})
    job   = add_job_to_log(form.get("subject",""), form.get("recipient_email",""), send_at)
    gmail = get_user_gmail_service(user)
    use_t = form.get("reply_mode") == "thread"
    from gmail_service_v2 import schedule_email as _sched
    success = _sched(gmail, form.get("subject",""), form.get("body",""),
                     form.get("recipient_email",""), send_at,
                     form.get("thread_id","") if use_t else None,
                     form.get("in_reply_to","") if use_t else None,
                     form.get("references","")  if use_t else None, job["id"])
    log_usage(user["user_id"], user.get("org_id"), "schedule", {"to": form.get("recipient_email","")})
    return JSONResponse({"ok":success,"message":f"✅ Scheduled for {job['send_at']}." if success else "❌ Scheduling failed."})


@app.post("/create-draft")
async def create_draft(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False}, status_code=401)
    form  = await request.form()
    gmail = get_user_gmail_service(user)
    from gmail_service_v2 import create_draft as _draft
    did   = _draft(gmail, form.get("subject",""), form.get("body",""), form.get("recipient_email",""))
    log_usage(user["user_id"], user.get("org_id"), "draft")
    return JSONResponse({"ok":bool(did),"message":"✅ Draft saved!" if did else "❌ Draft failed."})


# ═══════════════════════════════════════════════════════════════════
# SHARED TEMPLATES API
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/templates")
def api_get_templates(request: Request, category: str = None):
    user = get_session_user(request)
    if not user or not user.get("org_id"):
        return JSONResponse({"templates": []})
    return JSONResponse({"templates": get_org_templates(user["org_id"], category)})


@app.post("/api/templates")
async def api_add_template(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False}, status_code=401)
    form = await request.form()
    is_admin = require_role(user, "org_admin", "super_admin")
    tid = add_template(
        org_id      = user["org_id"],
        name        = form.get("name",""),
        category    = form.get("category","general"),
        description = form.get("description",""),
        subject     = form.get("subject",""),
        body        = form.get("body",""),
        created_by  = user["user_id"],
        is_approved = 1 if is_admin else 0,
    )
    return JSONResponse({"ok":True,"id":tid,
        "message":"Template saved and approved." if is_admin else "Template submitted for admin approval."})


@app.post("/api/templates/{tid}/approve")
async def api_approve_template(request: Request, tid: int):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    update_template(tid, is_approved=1)
    return JSONResponse({"ok":True})


@app.delete("/api/templates/{tid}")
async def api_delete_template(request: Request, tid: int):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    update_template(tid, active=0)
    return JSONResponse({"ok":True})


# ═══════════════════════════════════════════════════════════════════
# KNOWLEDGE BASE API
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/knowledge")
def api_get_knowledge(request: Request):
    user = get_session_user(request)
    if not user or not user.get("org_id"):
        return JSONResponse({"items": []})
    return JSONResponse({"items": get_org_knowledge(user["org_id"])})


@app.post("/api/knowledge")
async def api_add_knowledge(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False,"message":"Admin access required."}, status_code=403)
    form    = await request.form()
    title   = form.get("title","")
    content = form.get("content","")
    kid = add_knowledge(user["org_id"], title, content, "text", user["user_id"])
    return JSONResponse({"ok":True,"id":kid})


@app.delete("/api/knowledge/{kid}")
async def api_delete_knowledge(request: Request, kid: int):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    delete_knowledge(kid, user["org_id"])
    return JSONResponse({"ok":True})


# ═══════════════════════════════════════════════════════════════════
# ORG ADMIN PANEL
# ═══════════════════════════════════════════════════════════════════

@app.get("/org-admin")
def org_admin(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return RedirectResponse("/app")
    org       = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    org_users = get_org_users(user["org_id"]) if user.get("org_id") else []
    templates_list = get_org_templates(user["org_id"]) if user.get("org_id") else []
    kb_items  = get_org_knowledge(user["org_id"]) if user.get("org_id") else []
    analytics = get_org_analytics(user["org_id"]) if user.get("org_id") else {}
    return templates.TemplateResponse(request=request, name="org_admin.html", context={
        "user": user, "org": org, "org_users": org_users,
        "templates_list": templates_list, "kb_items": kb_items,
        "analytics": analytics,
    })


@app.post("/org-admin/update-role")
async def org_admin_update_role(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    form = await request.form()
    uid  = int(form.get("user_id"))
    role = form.get("role","member")
    if role not in ("member","org_admin"):
        return JSONResponse({"ok":False,"message":"Invalid role."})
    update_user_role(uid, role)
    return JSONResponse({"ok":True,"message":"Role updated."})


@app.post("/org-admin/remove-user")
async def org_admin_remove_user(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    form = await request.form()
    uid  = int(form.get("user_id"))
    deactivate_user(uid, user["org_id"])
    return JSONResponse({"ok":True,"message":"User removed."})


@app.post("/org-admin/invite")
async def org_admin_invite(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user, "org_admin","super_admin"):
        return JSONResponse({"ok":False}, status_code=403)
    form  = await request.form()
    email = form.get("email","").strip()
    role  = form.get("role","member")
    token = create_invitation(user["org_id"], email, role, user["user_id"])
    invite_link = f"{request.base_url}invite/{token}"
    return JSONResponse({"ok":True,"link":invite_link,
        "message":f"Invitation link created for {email}"})


@app.get("/api/org-analytics")
def api_org_analytics(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user,"org_admin","super_admin"):
        return JSONResponse({}, status_code=403)
    return JSONResponse(get_org_analytics(user["org_id"]))


# ═══════════════════════════════════════════════════════════════════
# SUPER ADMIN PANEL (you only)
# ═══════════════════════════════════════════════════════════════════

@app.get("/admin")
def super_admin_panel(request: Request):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return RedirectResponse("/")
    stats = get_super_admin_analytics()
    orgs  = get_all_orgs()
    return templates.TemplateResponse(request=request, name="admin.html", context={
        "user": user, "orgs": orgs, "stats": stats,
    })


@app.post("/admin/add-org")
async def admin_add_org(request: Request):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({"ok":False}, status_code=403)
    form = await request.form()
    ok, msg = add_org(
        form.get("name"), form.get("domain"), form.get("gemini_key"),
        int(form.get("seats",25)), form.get("plan","pro"),
        form.get("valid_until"), form.get("brand_name","")
    )
    return JSONResponse({"ok":ok,"message":msg})


@app.post("/admin/update-org")
async def admin_update_org(request: Request):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({"ok":False}, status_code=403)
    form = await request.form()
    update_org(int(form.get("id")),
        gemini_key  = form.get("gemini_key","").strip(),
        seats_total = int(form.get("seats_total", 25)),
        valid_until = form.get("valid_until",""),
        active      = 1 if form.get("active") == "true" else 0,
        plan        = form.get("plan", "pro"),
        brand_name  = form.get("brand_name", "").strip(),
    )
    return JSONResponse({"ok":True,"message":"Organisation updated."})


@app.get("/admin/org/{org_id}/analytics")
def admin_org_analytics(request: Request, org_id: int):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({}, status_code=403)
    return JSONResponse({
        "org": get_org_by_id(org_id),
        "users": get_org_users(org_id),
        "analytics": get_org_analytics(org_id),
    })


# ═══════════════════════════════════════════════════════════════════
# UTILITY ROUTES
# ═══════════════════════════════════════════════════════════════════

@app.get("/morning-brief")
async def morning_brief(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"connected": False})

    from gmail_service_v2 import (
        get_unanswered, get_important_emails,
        get_waiting_for_reply, get_draft_count
    )
    from gemini_service import generate_morning_brief

    gmail = get_user_gmail_service(user)
    org   = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key   = org["gemini_key"] if org else ""

    # Live Gmail data for all KPI cards
    unanswered  = get_unanswered(gmail, max_results=15)       if gmail else []
    important   = get_important_emails(gmail, max_results=20)  if gmail else []
    waiting     = get_waiting_for_reply(gmail, max_results=8)  if gmail else []
    draft_count = get_draft_count(gmail)                       if gmail else 0

    sched = get_scheduled_jobs()
    today = [j for j in sched if datetime.now().strftime("%d %b %Y") in j.get("send_at","")]

    try:
        brief = generate_morning_brief(unanswered, today, key)
    except Exception:
        brief = f"You have {len(important)} important emails and {len(unanswered)} unanswered messages."

    # User name directly from Google profile (no hardcoding)
    user_first = (user.get("name") or user.get("email","").split("@")[0]).split()[0]

    # Org name from DB only, never hardcoded
    org_display = ""
    if org:
        org_display = org.get("brand_name","") or org.get("name","")

    return JSONResponse({
        "connected":    True,
        "brief":        brief,
        "action":       len(important),     # Gmail Important tag
        "unanswered":   len(unanswered),    # Inbox not replied
        "waiting":      len(waiting),       # Sent, awaiting reply
        "scheduled":    len(today),         # Scheduled today
        "drafts":       draft_count,        # Gmail drafts
        "followups":    sum(1 for e in unanswered if "follow" in e.get("subject","").lower()),
        "user_name":    user_first,         # From Google profile
        "user_email":   user.get("email",""),
        "user_avatar":  user.get("avatar_url",""),  # From Google
        "org_name":     org_display,        # From DB, not hardcoded
        "seats_used":   org["seats_used"]   if org else 0,
        "seats_total":  org["seats_total"]  if org else 0,
        "role":         user.get("role","member"),
    })


@app.get("/scheduled-jobs")
def scheduled_jobs_r(request: Request):
    if not get_session_user(request): return JSONResponse({"jobs":[]})
    return JSONResponse({"jobs": get_scheduled_jobs()})


@app.get("/memory-analysis")
async def memory_analysis(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"analysis":"","count":0})
    from gmail_service_v2 import get_unanswered
    from gemini_service import analyze_emails_for_followup
    gmail = get_user_gmail_service(user)
    org   = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key   = org["gemini_key"] if org else ""
    u     = get_unanswered(gmail) if gmail else []
    return JSONResponse({"analysis": analyze_emails_for_followup(u, key), "count": len(u)})


@app.get("/auth-status")
def auth_status(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"connected":False})
    return JSONResponse({"connected":True,"email":user.get("email"),"name":user.get("name"),
                         "role":user.get("role")})

# ═══════════════════════════════════════════════════════════════════
# REFINE EMAIL — inline chat refinement below the draft
# ═══════════════════════════════════════════════════════════════════

@app.post("/refine")
async def refine(request: Request):
    user = get_session_user(request)
    if not user:
        return JSONResponse({"type": "error", "message": "Not logged in."}, status_code=401)
    form        = await request.form()
    subject     = form.get("subject", "")
    body        = form.get("body", "")
    instruction = form.get("instruction", "").strip()
    if not instruction:
        return JSONResponse({"type": "error", "message": "Please enter a refinement instruction."})

    org        = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    gemini_key = org["gemini_key"] if org else ""
    user_name  = (user.get("name") or "").strip() or "MailMind User"
    org_name   = org["name"] if org else ""
    signoff    = f"{user_name}, {org_name}" if org_name else user_name

    from gemini_service import refine_email, parse_subject_body
    try:
        result = refine_email(subject, body, instruction, gemini_key, signoff)
    except RuntimeError as e:
        if "QUOTA_EXCEEDED" in str(e):
            return JSONResponse({"type": "quota_error", "message": "Gemini quota exceeded."})
        return JSONResponse({"type": "error", "message": f"AI error: {str(e)[:120]}"})

    new_subject, new_body = parse_subject_body(result)
    log_usage(user["user_id"], user.get("org_id"), "improve")
    return JSONResponse({
        "ok":      True,
        "subject": new_subject or subject,
        "body":    new_body    or body,
    })

# ═══════════════════════════════════════════════════════════════════
# V5 — SMART INBOX
# ═══════════════════════════════════════════════════════════════════

@app.get("/smart-inbox")
async def smart_inbox(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"items": []}, status_code=401)
    from gmail_service_v2 import get_unanswered
    from gemini_service import analyze_inbox_smart, rank_email_priority
    gmail  = get_user_gmail_service(user)
    org    = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key    = org["gemini_key"] if org else ""
    emails = get_unanswered(gmail, max_results=15) if gmail else []

    # Add priority ranking to each email
    for e in emails:
        e["priority"] = rank_email_priority(e.get("subject",""), e.get("snippet",""), e.get("sender",""))

    # Sort: urgent first
    emails.sort(key=lambda e: {"urgent":0,"important":1,"normal":2}.get(e["priority"],2))

    return JSONResponse({
        "action_required": [e for e in emails if e["priority"] in ("urgent","important")][:5],
        "all_items":       emails,
        "urgent_count":    sum(1 for e in emails if e["priority"] == "urgent"),
        "important_count": sum(1 for e in emails if e["priority"] == "important"),
        "total":           len(emails),
    })


# ═══════════════════════════════════════════════════════════════════
# V5 — CONTACTS / RELATIONSHIP MEMORY
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/contacts")
async def get_contacts(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"contacts": []}, status_code=401)
    contacts = get_user_contacts(user["user_id"])
    return JSONResponse({"contacts": contacts})


@app.get("/api/followup-suggestions")
async def followup_suggestions(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"suggestions": []}, status_code=401)
    from gemini_service import detect_followup_needed
    from datetime import datetime as dt
    contacts = get_contacts_needing_followup(user["user_id"], days=5)
    # Add days_since calculation
    for c in contacts:
        if c.get("last_emailed"):
            try:
                last = dt.fromisoformat(c["last_emailed"][:19])
                c["days_since"] = (dt.now() - last).days
            except Exception:
                c["days_since"] = 5
    suggestions = detect_followup_needed(contacts)
    return JSONResponse({"suggestions": suggestions, "count": len(suggestions)})


# ═══════════════════════════════════════════════════════════════════
# V5 — USER PREFERENCES & SIGNATURE
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/preferences")
async def get_preferences(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({}, status_code=401)
    prefs = get_user_prefs(user["user_id"])
    return JSONResponse(prefs)


@app.post("/api/preferences")
async def save_preferences(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    form = await request.form()
    updates = {}
    for key in ["signature", "default_tone", "writing_style"]:
        val = form.get(key)
        if val is not None:
            updates[key] = val
    upsert_user_prefs(user["user_id"], **updates)
    audit(user["user_id"], user.get("org_id"), "update_preferences")
    return JSONResponse({"ok": True, "message": "Preferences saved."})


# ═══════════════════════════════════════════════════════════════════
# V5 — PRODUCTIVITY SCORE
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/productivity")
async def productivity(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({}, status_code=401)
    from gemini_service import calculate_productivity_score
    prefs = get_user_prefs(user["user_id"])
    score = calculate_productivity_score(
        prefs.get("emails_automated", 0),
        prefs.get("time_saved_mins", 0)
    )
    return JSONResponse(score)


# ═══════════════════════════════════════════════════════════════════
# V5 — MEETING DETECTION
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/detect-meeting")
async def detect_meeting(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({}, status_code=401)
    form = await request.form()
    org  = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key  = org["gemini_key"] if org else ""
    from gemini_service import detect_meeting_in_email
    result = detect_meeting_in_email(form.get("subject",""), form.get("body",""), key)
    return JSONResponse(result)


# ═══════════════════════════════════════════════════════════════════
# V5 — ATTACHMENT REMINDER
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/check-attachment")
async def check_attachment(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"mentioned": False}, status_code=401)
    form = await request.form()
    from gemini_service import check_attachment_mention
    mentioned = check_attachment_mention(form.get("subject",""), form.get("body",""))
    return JSONResponse({"mentioned": mentioned})


# ═══════════════════════════════════════════════════════════════════
# V5 — UNIVERSAL SEARCH
# ═══════════════════════════════════════════════════════════════════

@app.post("/search")
async def universal_search(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"results": []}, status_code=401)
    form  = await request.form()
    query = form.get("query","").strip()
    if not query: return JSONResponse({"results": []})

    results = []

    # Search Gmail
    try:
        from gmail_service_v2 import search_emails
        gmail  = get_user_gmail_service(user)
        emails = search_emails(gmail, query) if gmail else []
        for e in emails:
            results.append({"type":"email","title":e["subject"],"sub":e["sender"],"preview":e["body"][:100],"icon":"✉️"})
    except Exception: pass

    # Search Templates
    try:
        org_id = user.get("org_id")
        if org_id:
            templates = get_org_templates(org_id)
            for t in templates:
                if query.lower() in t["name"].lower() or query.lower() in t.get("description","").lower():
                    results.append({"type":"template","title":t["name"],"sub":t["category"],"preview":t.get("description",""),"icon":"📋"})
    except Exception: pass

    # Search Knowledge Base
    try:
        if org_id:
            kb = get_org_knowledge(org_id)
            for k in kb:
                if query.lower() in k["title"].lower() or query.lower() in k["content"].lower():
                    results.append({"type":"kb","title":k["title"],"sub":"Knowledge Base","preview":k["content"][:100],"icon":"📚"})
    except Exception: pass

    log_usage(user["user_id"], user.get("org_id"), "search", {"query": query})
    return JSONResponse({"results": results[:20], "total": len(results)})


# ═══════════════════════════════════════════════════════════════════
# V5 — SUPPORT TICKETS
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/tickets")
async def get_tickets_route(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"tickets": []}, status_code=401)
    if user.get("role") == "super_admin":
        tickets = get_tickets()  # all tickets
    else:
        tickets = get_tickets(user.get("org_id"))
    return JSONResponse({"tickets": tickets})


@app.post("/api/tickets")
async def create_ticket_route(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    form = await request.form()
    tid  = create_ticket(
        org_id   = user.get("org_id"),
        user_id  = user["user_id"],
        subject  = form.get("subject",""),
        message  = form.get("message",""),
        priority = form.get("priority","normal"),
    )
    audit(user["user_id"], user.get("org_id"), "create_ticket", "support_ticket", {"id": tid})
    return JSONResponse({"ok": True, "id": tid, "message": "Support ticket submitted."})


@app.post("/api/tickets/{ticket_id}/status")
async def update_ticket_route(request: Request, ticket_id: int):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({"ok": False}, status_code=403)
    form   = await request.form()
    status = form.get("status","open")
    update_ticket(ticket_id, status)
    return JSONResponse({"ok": True})


# ═══════════════════════════════════════════════════════════════════
# V5 — AUDIT LOGS
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/audit-logs")
async def audit_logs_route(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"logs": []}, status_code=401)
    if user.get("role") == "super_admin":
        logs = get_audit_logs(limit=100)
    elif user.get("role") == "org_admin":
        logs = get_audit_logs(org_id=user.get("org_id"), limit=50)
    else:
        return JSONResponse({"logs": []}, status_code=403)
    return JSONResponse({"logs": logs})


# ═══════════════════════════════════════════════════════════════════
# V5 — TEMPLATE VERSIONING
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/templates/{tid}/version")
async def create_template_version(request: Request, tid: int):
    """Create a new version of an existing template."""
    user = get_session_user(request)
    if not user or not require_role(user,"org_admin","super_admin"):
        return JSONResponse({"ok": False}, status_code=403)
    form = await request.form()
    # Get current template
    from database import get_db
    conn = get_db()
    old  = conn.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone()
    conn.close()
    if not old:
        return JSONResponse({"ok": False, "message": "Template not found."})
    # Create new version
    new_tid = add_template(
        org_id      = user["org_id"],
        name        = dict(old)["name"],
        category    = dict(old)["category"],
        description = form.get("description", dict(old)["description"]),
        subject     = form.get("subject", dict(old)["subject"]),
        body        = form.get("body", dict(old)["body"]),
        created_by  = user["user_id"],
        is_approved = 1,
    )
    # Increment version number
    old_version = dict(old).get("version", 1)
    update_template(new_tid, version=old_version + 1)
    # Deactivate old
    update_template(tid, active=0)
    audit(user["user_id"], user["org_id"], "template_versioned", "template", {"old_id": tid, "new_id": new_tid})
    return JSONResponse({"ok": True, "new_id": new_tid, "version": old_version + 1})

# ═══════════════════════════════════════════════════════════════════
# FEATURE 10 — Conversation Timeline
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/conversation/{thread_id}")
async def conversation_timeline(request: Request, thread_id: str):
    user = get_session_user(request)
    if not user: return JSONResponse({"messages": []}, status_code=401)
    from gmail_service_v2 import get_conversation_timeline
    gmail    = get_user_gmail_service(user)
    timeline = get_conversation_timeline(gmail, thread_id) if gmail else []
    return JSONResponse({"messages": timeline, "count": len(timeline)})


# ═══════════════════════════════════════════════════════════════════
# FEATURE 6b — Waiting for Reply
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/waiting-for-reply")
async def waiting_for_reply(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"items": []}, status_code=401)
    from gmail_service_v2 import get_waiting_for_reply
    gmail = get_user_gmail_service(user)
    items = get_waiting_for_reply(gmail) if gmail else []
    return JSONResponse({"items": items, "count": len(items)})


# ═══════════════════════════════════════════════════════════════════
# FEATURE 43 — Draft Recommendations (Proactive)
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/recommendations")
async def draft_recommendations(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"recommendations": []}, status_code=401)
    from gmail_service_v2 import get_unanswered
    from gemini_service import generate_draft_recommendations
    from datetime import datetime as dt

    gmail      = get_user_gmail_service(user)
    unanswered = get_unanswered(gmail, max_results=5) if gmail else []
    contacts   = get_contacts_needing_followup(user["user_id"], days=5)
    for c in contacts:
        if c.get("last_emailed"):
            try:
                c["days_since"] = (dt.now() - dt.fromisoformat(c["last_emailed"][:19])).days
            except Exception:
                c["days_since"] = 5

    recs = generate_draft_recommendations(unanswered, contacts)
    return JSONResponse({"recommendations": recs})


# ═══════════════════════════════════════════════════════════════════
# FEATURE 36 — Branding (org logo, theme)
# ═══════════════════════════════════════════════════════════════════

@app.post("/org-admin/update-branding")
async def update_branding(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user,"org_admin","super_admin"):
        return JSONResponse({"ok": False}, status_code=403)
    form = await request.form()
    update_org(user["org_id"],
        brand_name = form.get("brand_name","").strip(),
        logo_url   = form.get("logo_url","").strip(),
    )
    audit(user["user_id"], user["org_id"], "update_branding")
    return JSONResponse({"ok": True, "message": "Branding updated."})


# ═══════════════════════════════════════════════════════════════════
# FEATURE 45 — Security Dashboard
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/security")
async def security_dashboard(request: Request):
    user = get_session_user(request)
    if not user or not require_role(user,"org_admin","super_admin"):
        return JSONResponse({}, status_code=403)
    logs = get_audit_logs(org_id=user.get("org_id"), limit=100)
    failed_logins   = [l for l in logs if "login" in l.get("action","").lower()]
    recent_activity = logs[:10]
    return JSONResponse({
        "total_actions":   len(logs),
        "failed_logins":   len(failed_logins),
        "recent_activity": recent_activity,
        "active_sessions": 1,  # current user
    })


# ═══════════════════════════════════════════════════════════════════
# FEATURE 47/48 — Admin Analytics + AI Usage Monitoring
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/admin-analytics")
async def admin_analytics_deep(request: Request):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({}, status_code=403)
    stats = get_super_admin_analytics()
    orgs  = get_all_orgs()

    # Revenue estimation (plan prices)
    plan_prices = {"starter":2999,"pro":6999,"business":14999,"enterprise":50000,"admin":0}
    monthly_revenue = sum(plan_prices.get(o.get("plan",""),0) for o in orgs if o.get("active"))
    annual_revenue  = monthly_revenue * 12

    # Growth (orgs added this month)
    from database import get_db
    conn = get_db()
    new_this_month = conn.execute(
        "SELECT COUNT(*) as c FROM organizations WHERE created_at >= date('now','start of month')"
    ).fetchone()["c"]
    # AI usage per org
    usage_by_org = conn.execute("""
        SELECT o.name, o.plan, COUNT(ul.id) as email_count,
               COUNT(DISTINCT ul.user_id) as user_count
        FROM organizations o
        LEFT JOIN usage_log ul ON ul.org_id=o.id AND ul.action='generate'
        GROUP BY o.id ORDER BY email_count DESC LIMIT 10
    """).fetchall()
    conn.close()

    return JSONResponse({
        **stats,
        "monthly_revenue":  monthly_revenue,
        "annual_revenue":   annual_revenue,
        "new_orgs_month":   new_this_month,
        "usage_by_org":     [dict(r) for r in usage_by_org],
        "avg_emails_per_user": round(stats["total_emails"] / max(stats["total_users"],1), 1),
    })


# ═══════════════════════════════════════════════════════════════════
# FEATURE 50 — System Health Dashboard
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/system-health")
async def system_health(request: Request):
    user = get_session_user(request)
    if not user or user.get("role") != "super_admin":
        return JSONResponse({}, status_code=403)

    import os
    health = {"database": "ok", "oauth": "ok", "ai_provider": "unknown",
              "scheduler": "ok", "overall": "operational"}

    # Check DB
    try:
        from database import get_db
        conn = get_db()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        health["database"] = "ok"
    except Exception:
        health["database"] = "error"
        health["overall"]  = "degraded"

    # Check AI key
    org_with_key = None
    try:
        orgs = get_all_orgs()
        org_with_key = next((o for o in orgs if o.get("gemini_key")), None)
        if org_with_key:
            health["ai_provider"] = "configured"
    except Exception:
        health["ai_provider"] = "unknown"

    # DB size
    db_size = os.path.getsize("mailmind.db") if os.path.exists("mailmind.db") else 0

    return JSONResponse({
        **health,
        "db_size_kb":       round(db_size / 1024, 1),
        "version":          "5.0.0",
        "components": {
            "database":     health["database"],
            "oauth":        "ok",
            "ai_provider":  health["ai_provider"],
            "scheduler":    "ok",
            "email_queue":  "ok",
        }
    })


# ═══════════════════════════════════════════════════════════════════
# FEATURE 6 — SMART INBOX (Live Gmail data — Important, Starred, Labels)
# ═══════════════════════════════════════════════════════════════════

@app.get("/smart-inbox")
async def smart_inbox(request: Request):
    user = get_session_user(request)
    if not user:
        return JSONResponse({"error": "Not logged in"}, status_code=401)

    from gmail_service_v2 import (
        get_important_emails, get_starred_emails, get_unanswered,
        get_gmail_labels, get_waiting_for_reply, get_draft_count,
        rank_email_priority
    )

    gmail = get_user_gmail_service(user)
    if not gmail:
        return JSONResponse({"error": "Gmail not connected", "items": [], "labels": []})

    # Fetch all categories in parallel-ish order
    try: important = get_important_emails(gmail, max_results=20)
    except Exception as e: important = []; print(f"[inbox] important err: {e}")

    try: starred = get_starred_emails(gmail, max_results=10)
    except Exception as e: starred = []; print(f"[inbox] starred err: {e}")

    try: unanswered = get_unanswered(gmail, max_results=15)
    except Exception as e: unanswered = []; print(f"[inbox] unanswered err: {e}")

    try: waiting = get_waiting_for_reply(gmail, max_results=8)
    except Exception as e: waiting = []; print(f"[inbox] waiting err: {e}")

    try: labels = get_gmail_labels(gmail)
    except Exception as e: labels = []; print(f"[inbox] labels err: {e}")

    try: draft_count = get_draft_count(gmail)
    except Exception: draft_count = 0

    # Add category tags
    seen = set()
    all_items = []

    for e in important:
        key = e.get("thread_id") or e.get("id","")
        if key not in seen:
            seen.add(key)
            e["category"] = "important"
            e["priority"]  = "important"
            all_items.append(e)

    for e in starred:
        key = e.get("thread_id") or e.get("id","")
        if key not in seen:
            seen.add(key)
            e["category"] = "starred"
            e["priority"]  = "important"
            all_items.append(e)

    for e in unanswered:
        key = e.get("thread_id","") or e.get("sender_email","")
        if key not in seen:
            seen.add(key)
            e["category"] = "unanswered"
            e["priority"]  = rank_email_priority(e.get("subject",""), e.get("snippet",""), e.get("sender",""))
            all_items.append(e)

    # Sort: urgent → important → starred → normal
    priority_order = {"urgent": 0, "important": 1, "normal": 2}
    all_items.sort(key=lambda x: priority_order.get(x.get("priority","normal"), 2))

    # Filter user-created labels only (no system labels)
    user_labels = [l for l in labels if l.get("type") == "user"]

    return JSONResponse({
        "items":         all_items,
        "important":     [e for e in all_items if e.get("category") == "important"],
        "starred":       [e for e in all_items if e.get("category") == "starred"],
        "unanswered":    [e for e in all_items if e.get("category") == "unanswered"],
        "waiting":       waiting,
        "labels":        user_labels,
        "draft_count":   draft_count,
        "urgent_count":  sum(1 for e in all_items if e.get("priority") == "urgent"),
        "action_count":  len(important),
        "waiting_count": len(waiting),
        "total":         len(all_items),
    })

# ═══════════════════════════════════════════════════════════════════
# FEATURE 6 — Load emails by Gmail Label
# ═══════════════════════════════════════════════════════════════════

@app.get("/api/gmail-label/{label_id}")
async def gmail_label_emails(request: Request, label_id: str):
    user = get_session_user(request)
    if not user: return JSONResponse({"emails": []}, status_code=401)
    from gmail_service_v2 import get_emails_by_label
    gmail  = get_user_gmail_service(user)
    emails = get_emails_by_label(gmail, label_id, max_results=20) if gmail else []
    return JSONResponse({"emails": emails, "count": len(emails)})

# ═══════════════════════════════════════════════════════════════════
# BULK EMAIL
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/bulk-preview")
async def bulk_preview(request: Request, file: UploadFile = File(...)):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False,"message":"Not logged in."}, status_code=401)
    try:
        import openpyxl, io
        content_bytes = await file.read()
        wb = openpyxl.load_workbook(io.BytesIO(content_bytes))
        ws = wb.active
        headers = [ws.cell(1,i).value for i in range(1, ws.max_column+1)]
        rows = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            if any(v for v in row):
                obj = dict(zip(headers, row))
                email = str(obj.get("Recipient Mail") or obj.get("Recipient") or obj.get("Email") or obj.get("email") or "")
                name  = str(obj.get("Name") or obj.get("name") or "")
                if email and "@" in email:
                    # Support both old and new column name formats
                        spc = str(
                            obj.get("SPC Name | JPC Name") or
                            obj.get("SPC Name") or
                            obj.get("SPC") or
                            name
                        )
                        contact = str(
                            obj.get("SPC Contact | JPC Contact") or
                            obj.get("SPC Contact") or
                            obj.get("Contact") or
                            ""
                        )
                        rows.append({
                            "salutation": str(obj.get("Salutation") or ""),
                            "name":       name,
                            "company":    str(obj.get("Company") or ""),
                            "email":      email,
                            "spc":        spc,
                            "contact":    contact,
                        })
        return JSONResponse({"ok": True, "leads": rows, "count": len(rows)})
    except Exception as e:
        return JSONResponse({"ok": False, "message": f"Error: {str(e)[:100]}"})


@app.post("/api/bulk-send")
async def bulk_send_route(request: Request):
    user = get_session_user(request)
    if not user: return JSONResponse({"ok":False}, status_code=401)
    import json as _json, time as _time
    form      = await request.form()
    leads     = _json.loads(form.get("leads","[]"))
    command   = form.get("command","").strip()
    tone      = form.get("tone","professional")
    send_mode = form.get("send_mode","draft")
    if not leads: return JSONResponse({"ok":False,"message":"No leads."})
    org   = get_org_by_id(user["org_id"]) if user.get("org_id") else None
    key   = org["gemini_key"] if org else ""
    gmail = get_user_gmail_service(user)
    if not gmail: return JSONResponse({"ok":False,"message":"Gmail not connected."})
    if not key:   return JSONResponse({"ok":False,"message":"No Gemini API key."})
    from gemini_service import _generate, parse_subject_body
    from gmail_service_v2 import send_now as _send, create_draft as _draft
    results = []
    for lead in leads:
        email,name,company = lead.get("email","").strip(),lead.get("name",""),lead.get("company","")
        sal,spc = lead.get("salutation",""),lead.get("spc",name)
        if not email or "@" not in email:
            results.append({"email":email,"status":"skipped"}); continue
        prompt = f"""You are MailMind. Task: {command or "Write a professional outreach email"}
Tone: {tone}
Recipient: {sal} {name}, {company}
Signed by: {spc}

Write a personalised {tone} email to {sal} {name} from {company}.
Return EXACTLY:
SUBJECT:
<subject>

BODY:
<body>

Best regards,
{spc}"""
        try:
            result = _generate(prompt, key)
            subject, body = parse_subject_body(result)
            if not subject: subject = f"Partnership Opportunity — {company}"
            if not body: body = result
            if send_mode == "send":
                ok = _send(gmail, subject, body, email)
                status = "sent" if ok else "failed"
            else:
                did = _draft(gmail, subject, body, email)
                status = "drafted" if did else "failed"
            results.append({"email":email,"name":name,"company":company,"subject":subject,"status":status})
            _time.sleep(1.2)
        except Exception as e:
            results.append({"email":email,"name":name,"status":"failed","reason":str(e)[:80]})
    sent = sum(1 for r in results if r["status"] in ("sent","drafted"))
    log_usage(user["user_id"], user.get("org_id"), "bulk_email", {"count":sent,"mode":send_mode})
    return JSONResponse({"ok":True,"results":results,
        "summary":{"processed":sent,"failed":len(results)-sent,"total":len(leads)}})

# ═══════════════════════════════════════════════════════════════════
# BULK SEND — Template-based (no AI generation, just merge + send)
# ═══════════════════════════════════════════════════════════════════

@app.post("/api/bulk-send-template")
async def bulk_send_template(request: Request):
    """
    Receives pre-merged emails (subject+body already filled from template).
    Just sends/drafts each one via Gmail. No Gemini call needed.
    """
    user = get_session_user(request)
    if not user:
        return JSONResponse({"ok": False, "message": "Not logged in."}, status_code=401)

    import json as _json, time as _time
    form      = await request.form()
    emails    = _json.loads(form.get("emails", "[]"))
    send_mode = form.get("send_mode", "draft")   # "draft" or "send"

    if not emails:
        return JSONResponse({"ok": False, "message": "No emails provided."})

    gmail = get_user_gmail_service(user)
    if not gmail:
        return JSONResponse({"ok": False, "message": "Gmail not connected. Please sign out and sign in again."})

    from gmail_service_v2 import send_now as _send, create_draft as _draft

    results = []
    for item in emails:
        email   = (item.get("email") or "").strip()
        subject = (item.get("subject") or "").strip()
        body    = (item.get("body") or "").strip()
        name    = item.get("name", "")
        company = item.get("company", "")

        if not email or "@" not in email:
            results.append({"email": email, "name": name, "company": company,
                            "subject": subject, "status": "skipped", "reason": "Invalid email"})
            continue
        if not subject or not body:
            results.append({"email": email, "name": name, "company": company,
                            "subject": subject, "status": "skipped", "reason": "Empty subject or body"})
            continue

        try:
            if send_mode == "send":
                ok = _send(gmail, subject, body, email)
                status = "sent" if ok else "failed"
            else:
                did = _draft(gmail, subject, body, email)
                status = "drafted" if did else "failed"

            results.append({"email": email, "name": name, "company": company,
                            "subject": subject, "status": status})
            _time.sleep(0.5)   # brief pause to avoid rate limits

        except Exception as e:
            print(f"[bulk-template] {email}: {e}")
            results.append({"email": email, "name": name, "company": company,
                            "subject": subject, "status": "failed", "reason": str(e)[:100]})

    processed = sum(1 for r in results if r["status"] in ("sent", "drafted"))
    failed    = sum(1 for r in results if r["status"] == "failed")
    skipped   = sum(1 for r in results if r["status"] == "skipped")

    log_usage(user["user_id"], user.get("org_id"), "bulk_template",
              {"count": processed, "mode": send_mode})

    return JSONResponse({
        "ok":      True,
        "results": results,
        "summary": {
            "processed": processed,
            "failed":    failed,
            "skipped":   skipped,
            "total":     len(emails),
        }
    })
