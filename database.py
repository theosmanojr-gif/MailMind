"""
database.py — MailMind V5.0 Final
All 55 features supported via 10 tables
"""
import sqlite3, os, secrets, json
from datetime import datetime, timedelta

DB_PATH = os.environ.get("DB_PATH", "mailmind.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS organizations (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        name         TEXT NOT NULL,
        domain       TEXT NOT NULL UNIQUE,
        gemini_key   TEXT NOT NULL DEFAULT '',
        logo_url     TEXT DEFAULT '',
        brand_name   TEXT DEFAULT '',
        plan         TEXT DEFAULT 'pro',
        seats_total  INTEGER DEFAULT 25,
        seats_used   INTEGER DEFAULT 0,
        valid_until  TEXT NOT NULL,
        created_at   TEXT DEFAULT (datetime('now')),
        active       INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS users (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        email        TEXT NOT NULL UNIQUE,
        name         TEXT DEFAULT '',
        avatar_url   TEXT DEFAULT '',
        domain       TEXT NOT NULL,
        org_id       INTEGER REFERENCES organizations(id),
        role         TEXT DEFAULT 'member',
        gmail_token  TEXT DEFAULT '',
        created_at   TEXT DEFAULT (datetime('now')),
        last_login   TEXT DEFAULT '',
        active       INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS sessions (
        token      TEXT PRIMARY KEY,
        user_id    INTEGER REFERENCES users(id),
        created_at TEXT DEFAULT (datetime('now')),
        expires_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS templates (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        org_id      INTEGER REFERENCES organizations(id),
        name        TEXT NOT NULL,
        category    TEXT DEFAULT 'general',
        description TEXT DEFAULT '',
        subject     TEXT NOT NULL,
        body        TEXT NOT NULL,
        created_by  INTEGER REFERENCES users(id),
        version     INTEGER DEFAULT 1,
        is_approved INTEGER DEFAULT 0,
        use_count   INTEGER DEFAULT 0,
        created_at  TEXT DEFAULT (datetime('now')),
        updated_at  TEXT DEFAULT (datetime('now')),
        active      INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS knowledge_base (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        org_id     INTEGER REFERENCES organizations(id),
        title      TEXT NOT NULL,
        content    TEXT NOT NULL,
        file_type  TEXT DEFAULT 'text',
        created_by INTEGER REFERENCES users(id),
        created_at TEXT DEFAULT (datetime('now')),
        active     INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS usage_log (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER REFERENCES users(id),
        org_id     INTEGER REFERENCES organizations(id),
        action     TEXT NOT NULL,
        metadata   TEXT DEFAULT '{}',
        created_at TEXT DEFAULT (datetime('now'))
    );

    CREATE TABLE IF NOT EXISTS invitations (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        org_id     INTEGER REFERENCES organizations(id),
        email      TEXT NOT NULL,
        role       TEXT DEFAULT 'member',
        token      TEXT NOT NULL UNIQUE,
        invited_by INTEGER REFERENCES users(id),
        created_at TEXT DEFAULT (datetime('now')),
        expires_at TEXT NOT NULL,
        used       INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS contacts (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        org_id          INTEGER REFERENCES organizations(id),
        user_id         INTEGER REFERENCES users(id),
        email           TEXT NOT NULL,
        name            TEXT DEFAULT '',
        company         TEXT DEFAULT '',
        last_emailed    TEXT DEFAULT '',
        email_count     INTEGER DEFAULT 0,
        follow_up_status TEXT DEFAULT 'none',
        notes           TEXT DEFAULT '',
        created_at      TEXT DEFAULT (datetime('now')),
        updated_at      TEXT DEFAULT (datetime('now')),
        UNIQUE(user_id, email)
    );

    CREATE TABLE IF NOT EXISTS user_preferences (
        user_id          INTEGER PRIMARY KEY REFERENCES users(id),
        signature        TEXT DEFAULT '',
        default_tone     TEXT DEFAULT 'professional',
        writing_style    TEXT DEFAULT '',
        emails_automated INTEGER DEFAULT 0,
        time_saved_mins  INTEGER DEFAULT 0,
        updated_at       TEXT DEFAULT (datetime('now'))
    );

    CREATE TABLE IF NOT EXISTS audit_logs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER REFERENCES users(id),
        org_id     INTEGER REFERENCES organizations(id),
        action     TEXT NOT NULL,
        resource   TEXT DEFAULT '',
        details    TEXT DEFAULT '{}',
        created_at TEXT DEFAULT (datetime('now'))
    );

    CREATE TABLE IF NOT EXISTS support_tickets (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        org_id     INTEGER REFERENCES organizations(id),
        user_id    INTEGER REFERENCES users(id),
        subject    TEXT NOT NULL,
        message    TEXT NOT NULL,
        status     TEXT DEFAULT 'open',
        priority   TEXT DEFAULT 'normal',
        created_at TEXT DEFAULT (datetime('now')),
        updated_at TEXT DEFAULT (datetime('now'))
    );

    INSERT OR IGNORE INTO organizations
        (name, domain, gemini_key, seats_total, plan, valid_until, brand_name)
    VALUES
        ('MailMind Admin','mailmind.admin','YOUR_GEMINI_KEY_HERE',999,'admin','2099-12-31','MailMind Admin');
    """)
    conn.commit()
    conn.close()
    print("[db] MailMind V5.0 database initialized.")


# ── Organizations ────────────────────────────────────────────────────────────
def get_org_by_domain(domain):
    conn = get_db()
    row  = conn.execute("SELECT * FROM organizations WHERE domain=? AND active=1",(domain,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_org_by_id(org_id):
    conn = get_db()
    row  = conn.execute("SELECT * FROM organizations WHERE id=?",(org_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_all_orgs():
    conn = get_db()
    rows = conn.execute("""
        SELECT o.*,
               COUNT(DISTINCT u.id)  as user_count,
               COUNT(DISTINCT t.id)  as template_count,
               COUNT(DISTINCT ul.id) as email_count
        FROM organizations o
        LEFT JOIN users u  ON u.org_id=o.id  AND u.active=1
        LEFT JOIN templates t ON t.org_id=o.id AND t.active=1
        LEFT JOIN usage_log ul ON ul.org_id=o.id AND ul.action='generate'
        GROUP BY o.id ORDER BY o.created_at DESC""").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_org(name, domain, gemini_key, seats, plan, valid_until, brand_name=""):
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO organizations (name,domain,gemini_key,seats_total,plan,valid_until,brand_name) VALUES (?,?,?,?,?,?,?)",
            (name, domain, gemini_key, seats, plan, valid_until, brand_name or name))
        conn.commit()
        return True, "Organisation added successfully."
    except sqlite3.IntegrityError:
        return False, f"Domain '{domain}' already exists."
    finally:
        conn.close()

def update_org(org_id, **kwargs):
    conn   = get_db()
    fields = ", ".join(f"{k}=?" for k in kwargs)
    conn.execute(f"UPDATE organizations SET {fields} WHERE id=?", (*kwargs.values(), org_id))
    conn.commit()
    conn.close()

def check_org_access(domain):
    org = get_org_by_domain(domain)
    if not org:               return None, "domain_not_registered"
    if not org["active"]:     return None, "subscription_inactive"
    if org["valid_until"] < datetime.now().strftime("%Y-%m-%d"): return None, "subscription_expired"
    if org["seats_used"] >= org["seats_total"]: return None, "seats_full"
    return org, None


# ── Users ────────────────────────────────────────────────────────────────────
def get_user_by_email(email):
    conn = get_db()
    row  = conn.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_user_by_id(user_id):
    conn = get_db()
    row  = conn.execute("SELECT * FROM users WHERE id=?",(user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def get_org_users(org_id):
    conn = get_db()
    rows = conn.execute("""
        SELECT u.*, COUNT(ul.id) as email_count, MAX(ul.created_at) as last_active
        FROM users u LEFT JOIN usage_log ul ON ul.user_id=u.id
        WHERE u.org_id=? AND u.active=1 GROUP BY u.id ORDER BY u.created_at DESC""",(org_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_or_create_user(email, name, avatar_url, gmail_token):
    domain      = email.split("@")[1] if "@" in email else ""
    super_admin = os.environ.get("SUPER_ADMIN_EMAIL","")
    is_super    = bool(super_admin) and email.lower() == super_admin.lower()
    conn        = get_db()
    user        = conn.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
    if user:
        conn.execute("UPDATE users SET last_login=?,gmail_token=?,name=?,avatar_url=? WHERE email=?",
                     (datetime.now().isoformat(), gmail_token, name, avatar_url, email))
        conn.commit()
        result = dict(conn.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone())
        conn.close()
        return result, "existing"
    if not is_super:
        org, err = check_org_access(domain)
        if err:
            conn.close()
            return None, err
        conn.execute("INSERT INTO users (email,name,avatar_url,domain,org_id,role,gmail_token,last_login) VALUES (?,?,?,?,?,?,?,?)",
                     (email,name,avatar_url,domain,org["id"],"member",gmail_token,datetime.now().isoformat()))
        conn.execute("UPDATE organizations SET seats_used=seats_used+1 WHERE id=?",(org["id"],))
    else:
        conn.execute("INSERT INTO users (email,name,avatar_url,domain,org_id,role,gmail_token,last_login) VALUES (?,?,?,?,?,?,?,?)",
                     (email,name,avatar_url,domain,None,"super_admin",gmail_token,datetime.now().isoformat()))
    conn.commit()
    result = dict(conn.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone())
    conn.close()
    return result, "new"

def update_user_role(user_id, role):
    conn = get_db(); conn.execute("UPDATE users SET role=? WHERE id=?",(role,user_id)); conn.commit(); conn.close()

def deactivate_user(user_id, org_id):
    conn = get_db()
    conn.execute("UPDATE users SET active=0 WHERE id=? AND org_id=?",(user_id,org_id))
    conn.execute("UPDATE organizations SET seats_used=MAX(0,seats_used-1) WHERE id=?",(org_id,))
    conn.commit(); conn.close()


# ── Sessions ─────────────────────────────────────────────────────────────────
def create_session(user_id):
    token = secrets.token_urlsafe(32)
    exp   = (datetime.now()+timedelta(days=7)).isoformat()
    conn  = get_db()
    conn.execute("INSERT INTO sessions (token,user_id,expires_at) VALUES (?,?,?)",(token,user_id,exp))
    conn.commit(); conn.close()
    return token

def get_session(token):
    if not token: return None
    conn = get_db()
    row  = conn.execute("""SELECT s.token,s.user_id,s.expires_at,
               u.email,u.name,u.avatar_url,u.domain,u.org_id,u.role,u.gmail_token,u.active
               FROM sessions s JOIN users u ON s.user_id=u.id
               WHERE s.token=? AND s.expires_at>datetime('now') AND u.active=1""",(token,)).fetchone()
    conn.close()
    return dict(row) if row else None

def delete_session(token):
    conn = get_db(); conn.execute("DELETE FROM sessions WHERE token=?",(token,)); conn.commit(); conn.close()


# ── Templates ─────────────────────────────────────────────────────────────────
def get_org_templates(org_id, category=None):
    conn = get_db()
    if category:
        rows = conn.execute("SELECT t.*,u.name as creator_name FROM templates t LEFT JOIN users u ON t.created_by=u.id WHERE t.org_id=? AND t.category=? AND t.active=1 ORDER BY t.use_count DESC",(org_id,category)).fetchall()
    else:
        rows = conn.execute("SELECT t.*,u.name as creator_name FROM templates t LEFT JOIN users u ON t.created_by=u.id WHERE t.org_id=? AND t.active=1 ORDER BY t.use_count DESC",(org_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def find_matching_template(org_id, command):
    conn  = get_db()
    rows  = conn.execute("SELECT * FROM templates WHERE org_id=? AND active=1 AND is_approved=1 ORDER BY use_count DESC",(org_id,)).fetchall()
    conn.close()
    cmd   = command.lower()
    for row in rows:
        t = dict(row)
        if (t["name"].lower() in cmd or t["category"].lower() in cmd or
            any(w in cmd for w in t["name"].lower().split())):
            return t
    return None

def add_template(org_id, name, category, description, subject, body, created_by, is_approved=0):
    conn = get_db()
    cur  = conn.execute("INSERT INTO templates (org_id,name,category,description,subject,body,created_by,is_approved) VALUES (?,?,?,?,?,?,?,?)",
                        (org_id,name,category,description,subject,body,created_by,is_approved))
    conn.commit(); tid = cur.lastrowid; conn.close()
    return tid

def update_template(template_id, **kwargs):
    kwargs["updated_at"] = datetime.now().isoformat()
    conn   = get_db()
    fields = ", ".join(f"{k}=?" for k in kwargs)
    conn.execute(f"UPDATE templates SET {fields} WHERE id=?",(*kwargs.values(),template_id))
    conn.commit(); conn.close()

def increment_template_use(template_id):
    conn = get_db(); conn.execute("UPDATE templates SET use_count=use_count+1 WHERE id=?",(template_id,)); conn.commit(); conn.close()


# ── Knowledge Base ─────────────────────────────────────────────────────────────
def get_org_knowledge(org_id):
    conn = get_db()
    rows = conn.execute("SELECT * FROM knowledge_base WHERE org_id=? AND active=1 ORDER BY created_at DESC",(org_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_knowledge_context(org_id):
    items = get_org_knowledge(org_id)
    if not items: return ""
    ctx = "Organisation Knowledge Base:\n\n"
    for item in items[:5]:
        ctx += f"[{item['title']}]\n{item['content'][:500]}\n\n"
    return ctx

def add_knowledge(org_id, title, content, file_type, created_by):
    conn = get_db()
    cur  = conn.execute("INSERT INTO knowledge_base (org_id,title,content,file_type,created_by) VALUES (?,?,?,?,?)",
                        (org_id,title,content,file_type,created_by))
    conn.commit(); kid = cur.lastrowid; conn.close()
    return kid

def delete_knowledge(kb_id, org_id):
    conn = get_db(); conn.execute("UPDATE knowledge_base SET active=0 WHERE id=? AND org_id=?",(kb_id,org_id)); conn.commit(); conn.close()


# ── Analytics ─────────────────────────────────────────────────────────────────
def log_usage(user_id, org_id, action, metadata=None):
    conn = get_db()
    conn.execute("INSERT INTO usage_log (user_id,org_id,action,metadata) VALUES (?,?,?,?)",
                 (user_id,org_id,action,json.dumps(metadata or {})))
    conn.commit(); conn.close()

def get_org_analytics(org_id):
    conn = get_db()
    def q(sql,*p): return conn.execute(sql,p).fetchone()[0]
    total    = q("SELECT COUNT(*) FROM usage_log WHERE org_id=? AND action='generate'",org_id)
    month    = q("SELECT COUNT(*) FROM usage_log WHERE org_id=? AND action='generate' AND created_at>=date('now','start of month')",org_id)
    week     = q("SELECT COUNT(*) FROM usage_log WHERE org_id=? AND action='generate' AND created_at>=date('now','-7 days')",org_id)
    sent     = q("SELECT COUNT(*) FROM usage_log WHERE org_id=? AND action='send'",org_id)
    sched    = q("SELECT COUNT(*) FROM usage_log WHERE org_id=? AND action='schedule'",org_id)
    top_u    = conn.execute("SELECT u.name,u.email,COUNT(ul.id) as count FROM usage_log ul JOIN users u ON ul.user_id=u.id WHERE ul.org_id=? AND ul.action='generate' GROUP BY ul.user_id ORDER BY count DESC LIMIT 5",(org_id,)).fetchall()
    daily    = conn.execute("SELECT date(created_at) as day,COUNT(*) as count FROM usage_log WHERE org_id=? AND action='generate' AND created_at>=date('now','-7 days') GROUP BY day ORDER BY day",(org_id,)).fetchall()
    top_t    = conn.execute("SELECT name,use_count,category FROM templates WHERE org_id=? AND active=1 ORDER BY use_count DESC LIMIT 5",(org_id,)).fetchall()
    conn.close()
    return {"total_generated":total,"this_month":month,"this_week":week,"total_sent":sent,
            "total_scheduled":sched,"top_users":[dict(r) for r in top_u],
            "daily_activity":[dict(r) for r in daily],"top_templates":[dict(r) for r in top_t]}

def get_super_admin_analytics():
    conn = get_db()
    def q(sql): return conn.execute(sql).fetchone()[0]
    orgs     = q("SELECT COUNT(*) FROM organizations WHERE active=1")
    users    = q("SELECT COUNT(*) FROM users WHERE active=1")
    emails   = q("SELECT COUNT(*) FROM usage_log WHERE action='generate'")
    month    = q("SELECT COUNT(*) FROM usage_log WHERE action='generate' AND created_at>=date('now','start of month')")
    top_orgs = conn.execute("SELECT o.name,o.domain,o.plan,o.seats_used,o.seats_total,o.valid_until,COUNT(ul.id) as email_count FROM organizations o LEFT JOIN usage_log ul ON ul.org_id=o.id AND ul.action='generate' GROUP BY o.id ORDER BY email_count DESC LIMIT 10").fetchall()
    conn.close()
    return {"total_orgs":orgs,"total_users":users,"total_emails":emails,"this_month":month,"top_orgs":[dict(r) for r in top_orgs]}


# ── Invitations ───────────────────────────────────────────────────────────────
def create_invitation(org_id, email, role, invited_by):
    token = secrets.token_urlsafe(24)
    exp   = (datetime.now()+timedelta(days=7)).isoformat()
    conn  = get_db()
    try:
        conn.execute("INSERT INTO invitations (org_id,email,role,token,invited_by,expires_at) VALUES (?,?,?,?,?,?)",
                     (org_id,email,role,token,invited_by,exp))
        conn.commit(); conn.close()
        return token
    except sqlite3.IntegrityError:
        conn.close()
        return create_invitation(org_id,email,role,invited_by)

def get_invitation(token):
    conn = get_db()
    row  = conn.execute("SELECT i.*,o.name as org_name,o.domain FROM invitations i JOIN organizations o ON i.org_id=o.id WHERE i.token=? AND i.used=0 AND i.expires_at>datetime('now')",(token,)).fetchone()
    conn.close()
    return dict(row) if row else None

def use_invitation(token):
    conn = get_db(); conn.execute("UPDATE invitations SET used=1 WHERE token=?",(token,)); conn.commit(); conn.close()


# ── Contacts / Relationship Memory ───────────────────────────────────────────
def upsert_contact(user_id, org_id, email, name="", company=""):
    conn = get_db()
    existing = conn.execute("SELECT * FROM contacts WHERE user_id=? AND email=?",(user_id,email)).fetchone()
    if existing:
        conn.execute("UPDATE contacts SET name=?,company=?,email_count=email_count+1,last_emailed=datetime('now'),updated_at=datetime('now') WHERE user_id=? AND email=?",
                     (name or existing["name"], company or existing["company"],user_id,email))
    else:
        conn.execute("INSERT INTO contacts (org_id,user_id,email,name,company,email_count,last_emailed) VALUES (?,?,?,?,?,1,datetime('now'))",
                     (org_id,user_id,email,name,company))
    conn.commit(); conn.close()

def get_user_contacts(user_id, limit=20):
    conn = get_db()
    rows = conn.execute("SELECT * FROM contacts WHERE user_id=? AND email_count>0 ORDER BY last_emailed DESC LIMIT ?",(user_id,limit)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_contacts_needing_followup(user_id, days=5):
    conn = get_db()
    rows = conn.execute("SELECT * FROM contacts WHERE user_id=? AND last_emailed<datetime('now',?) AND follow_up_status!='done' AND email_count>0 ORDER BY last_emailed ASC",(user_id,f"-{days} days")).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── User Preferences ──────────────────────────────────────────────────────────
def get_user_prefs(user_id):
    conn = get_db()
    row  = conn.execute("SELECT * FROM user_preferences WHERE user_id=?",(user_id,)).fetchone()
    conn.close()
    return dict(row) if row else {"user_id":user_id,"signature":"","default_tone":"professional","writing_style":"","emails_automated":0,"time_saved_mins":0}

def upsert_user_prefs(user_id, **kwargs):
    conn = get_db()
    ex   = conn.execute("SELECT user_id FROM user_preferences WHERE user_id=?",(user_id,)).fetchone()
    if not ex:
        conn.execute("INSERT INTO user_preferences (user_id) VALUES (?)",(user_id,))
    if kwargs:
        kwargs["updated_at"] = datetime.now().isoformat()
        fields = ", ".join(f"{k}=?" for k in kwargs)
        conn.execute(f"UPDATE user_preferences SET {fields} WHERE user_id=?",(*kwargs.values(),user_id))
    conn.commit(); conn.close()

def increment_productivity(user_id, emails=1, time_mins=3):
    conn = get_db()
    conn.execute("INSERT INTO user_preferences (user_id,emails_automated,time_saved_mins) VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET emails_automated=emails_automated+?,time_saved_mins=time_saved_mins+?",
                 (user_id,emails,time_mins,emails,time_mins))
    conn.commit(); conn.close()


# ── Audit Logs ────────────────────────────────────────────────────────────────
def audit(user_id, org_id, action, resource="", details=None):
    conn = get_db()
    conn.execute("INSERT INTO audit_logs (user_id,org_id,action,resource,details) VALUES (?,?,?,?,?)",
                 (user_id,org_id,action,resource,json.dumps(details or {})))
    conn.commit(); conn.close()

def get_audit_logs(org_id=None, limit=50):
    conn = get_db()
    if org_id:
        rows = conn.execute("SELECT a.*,u.email,u.name as user_name FROM audit_logs a LEFT JOIN users u ON a.user_id=u.id WHERE a.org_id=? ORDER BY a.created_at DESC LIMIT ?",(org_id,limit)).fetchall()
    else:
        rows = conn.execute("SELECT a.*,u.email,u.name as user_name FROM audit_logs a LEFT JOIN users u ON a.user_id=u.id ORDER BY a.created_at DESC LIMIT ?",(limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Support Tickets ───────────────────────────────────────────────────────────
def create_ticket(org_id, user_id, subject, message, priority="normal"):
    conn = get_db()
    cur  = conn.execute("INSERT INTO support_tickets (org_id,user_id,subject,message,priority) VALUES (?,?,?,?,?)",
                        (org_id,user_id,subject,message,priority))
    conn.commit(); tid = cur.lastrowid; conn.close()
    return tid

def get_tickets(org_id=None):
    conn = get_db()
    if org_id:
        rows = conn.execute("SELECT t.*,u.name as user_name,u.email as user_email FROM support_tickets t LEFT JOIN users u ON t.user_id=u.id WHERE t.org_id=? ORDER BY t.created_at DESC",(org_id,)).fetchall()
    else:
        rows = conn.execute("SELECT t.*,u.name as user_name,o.name as org_name FROM support_tickets t LEFT JOIN users u ON t.user_id=u.id LEFT JOIN organizations o ON t.org_id=o.id ORDER BY t.created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def update_ticket(ticket_id, status):
    conn = get_db(); conn.execute("UPDATE support_tickets SET status=?,updated_at=datetime('now') WHERE id=?",(status,ticket_id)); conn.commit(); conn.close()
