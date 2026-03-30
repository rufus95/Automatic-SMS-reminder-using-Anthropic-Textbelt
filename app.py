import os
import json
import sqlite3
import threading
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import anthropic
import requests as http_requests

app = Flask(__name__)
scheduler = BackgroundScheduler()
scheduler.start()

# ── Clients ──────────────────────────────────────────────────────────────────
claude = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
TEXTBELT_KEY = os.environ.get("TEXTBELT_API_KEY", "textbelt")
MY_PHONE     = os.environ.get("MY_PHONE_NUMBER", "")

# ── Database ──────────────────────────────────────────────────────────────────
DB_PATH = "reminders.db"

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                task        TEXT    NOT NULL,
                cron_expr   TEXT    NOT NULL,
                human_time  TEXT    NOT NULL,
                phone       TEXT    NOT NULL,
                active      INTEGER DEFAULT 1,
                created_at  TEXT    DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                reminder_id INTEGER,
                message     TEXT,
                status      TEXT,
                sent_at     TEXT DEFAULT (datetime('now'))
            )
        """)

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

# ── AI: parse natural language → cron ────────────────────────────────────────
def parse_reminder_with_claude(user_input: str) -> dict:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    resp = claude.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=400,
        messages=[{
            "role": "user",
            "content": f"""Current datetime: {now}

Parse this reminder request and return ONLY valid JSON (no markdown, no explanation):
{{
  "task": "short description of the task",
  "cron_expr": "standard 5-field cron expression",
  "human_time": "human-readable schedule (e.g. Every day at 8:00 AM)"
}}

Rules for cron:
- Use standard 5-field cron: minute hour day month weekday
- For daily: "0 8 * * *"  (8am every day)
- For weekly Monday 9am: "0 9 * * 1"
- For every weekday: "0 9 * * 1-5"
- For hourly: "0 * * * *"

Request: "{user_input}"
"""
        }]
    )
    raw = resp.content[0].text.strip()
    raw = raw.replace("```json", "").replace("```", "").strip()
    return json.loads(raw)

# ── AI: generate friendly SMS message ────────────────────────────────────────
def generate_sms_with_claude(task: str) -> str:
    resp = claude.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=100,
        messages=[{
            "role": "user",
            "content": f'Write a short, friendly SMS reminder (max 120 chars) for: "{task}". Just the message, no quotes.'
        }]
    )
    return resp.content[0].text.strip()

# ── Send SMS via Textbelt ─────────────────────────────────────────────────────
def send_sms(reminder_id: int, task: str, phone: str):
    message = generate_sms_with_claude(task)
    status = "sent"
    try:
        response = http_requests.post("https://textbelt.com/text", {
            "phone":   phone,
            "message": message,
            "key":     TEXTBELT_KEY,
        })
        result = response.json()
        if not result.get("success"):
            status = f"error: {result.get('error', 'unknown')}"
            print(f"[SMS ERROR] {result}")
        else:
            print(f"[SMS SENT] → {phone}: {message}")
    except Exception as e:
        status = f"error: {e}"
        print(f"[SMS ERROR] {e}")

    with get_db() as conn:
        conn.execute(
            "INSERT INTO logs (reminder_id, message, status) VALUES (?,?,?)",
            (reminder_id, message, status)
        )

# ── Schedule a reminder ───────────────────────────────────────────────────────
def schedule_reminder(reminder: dict):
    job_id = f"reminder_{reminder['id']}"
    scheduler.add_job(
        send_sms,
        CronTrigger.from_crontab(reminder["cron_expr"]),
        args=[reminder["id"], reminder["task"], reminder["phone"]],
        id=job_id,
        replace_existing=True,
    )

def load_active_reminders():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM reminders WHERE active=1").fetchall()
    for row in rows:
        schedule_reminder(dict(row))

# ── API routes ────────────────────────────────────────────────────────────────
@app.route("/api/reminders", methods=["GET"])
def list_reminders():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM reminders ORDER BY created_at DESC").fetchall()
    return jsonify([dict(r) for r in rows])

@app.route("/api/reminders", methods=["POST"])
def create_reminder():
    data = request.json
    user_input = data.get("input", "").strip()
    phone      = data.get("phone", MY_PHONE).strip()
    if not user_input:
        return jsonify({"error": "input required"}), 400

    try:
        parsed = parse_reminder_with_claude(user_input)
    except Exception as e:
        return jsonify({"error": f"Could not parse reminder: {e}"}), 400

    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO reminders (task, cron_expr, human_time, phone) VALUES (?,?,?,?)",
            (parsed["task"], parsed["cron_expr"], parsed["human_time"], phone)
        )
        reminder_id = cur.lastrowid
        row = conn.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()

    schedule_reminder(dict(row))
    return jsonify(dict(row)), 201

@app.route("/api/reminders/<int:rid>", methods=["DELETE"])
def delete_reminder(rid):
    with get_db() as conn:
        conn.execute("UPDATE reminders SET active=0 WHERE id=?", (rid,))
    job_id = f"reminder_{rid}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
    return jsonify({"deleted": rid})

@app.route("/api/reminders/<int:rid>/toggle", methods=["POST"])
def toggle_reminder(rid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
        if not row:
            return jsonify({"error": "not found"}), 404
        new_active = 0 if row["active"] else 1
        conn.execute("UPDATE reminders SET active=? WHERE id=?", (new_active, rid))
        row = conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()

    job_id = f"reminder_{rid}"
    if new_active:
        schedule_reminder(dict(row))
    else:
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)
    return jsonify(dict(row))

@app.route("/api/logs", methods=["GET"])
def list_logs():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT l.*, r.task FROM logs l
            LEFT JOIN reminders r ON l.reminder_id = r.id
            ORDER BY l.sent_at DESC LIMIT 50
        """).fetchall()
    return jsonify([dict(r) for r in rows])

@app.route("/api/test/<int:rid>", methods=["POST"])
def test_reminder(rid):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
    if not row:
        return jsonify({"error": "not found"}), 404
    threading.Thread(target=send_sms, args=(rid, row["task"], row["phone"])).start()
    return jsonify({"status": "sending"})

# ── Dashboard UI ──────────────────────────────────────────────────────────────
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>AI Reminder Agent</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Fraunces:ital,opsz,wght@0,9..144,300;0,9..144,600;1,9..144,300&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #0d0f12;
    --surface: #151820;
    --border: #232733;
    --accent: #7effc4;
    --accent2: #f7c873;
    --text: #e8eaf0;
    --muted: #6b7280;
    --danger: #ff6b6b;
    --radius: 12px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: 'DM Mono', monospace; min-height: 100vh; }

  .grain {
    position: fixed; inset: 0; pointer-events: none; z-index: 0;
    background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 256 256' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='4' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='0.04'/%3E%3C/svg%3E");
    opacity: 0.4;
  }

  .layout { position: relative; z-index: 1; max-width: 860px; margin: 0 auto; padding: 48px 24px; }

  header { margin-bottom: 48px; }
  header h1 {
    font-family: 'Fraunces', serif; font-size: 2.8rem; font-weight: 600; letter-spacing: -1px;
    background: linear-gradient(135deg, var(--accent) 0%, var(--accent2) 100%);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    margin-bottom: 6px;
  }
  header p { color: var(--muted); font-size: 0.85rem; }

  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 24px; margin-bottom: 20px;
  }
  .card h2 { font-family: 'Fraunces', serif; font-size: 1.1rem; font-weight: 300; color: var(--accent); margin-bottom: 16px; letter-spacing: 0.5px; }

  .input-row { display: flex; gap: 10px; flex-wrap: wrap; }
  input[type=text] {
    flex: 1; min-width: 200px; background: var(--bg); border: 1px solid var(--border);
    color: var(--text); padding: 11px 14px; border-radius: 8px; font-family: 'DM Mono', monospace;
    font-size: 0.85rem; outline: none; transition: border-color .2s;
  }
  input[type=text]:focus { border-color: var(--accent); }
  input[type=text]::placeholder { color: var(--muted); }

  button {
    cursor: pointer; border: none; border-radius: 8px; font-family: 'DM Mono', monospace;
    font-size: 0.82rem; font-weight: 500; transition: all .15s; padding: 11px 18px;
  }
  .btn-primary { background: var(--accent); color: #0d0f12; }
  .btn-primary:hover { background: #5de8ac; }
  .btn-primary:disabled { opacity: .5; cursor: not-allowed; }
  .btn-ghost { background: transparent; border: 1px solid var(--border); color: var(--muted); padding: 6px 12px; font-size: 0.75rem; }
  .btn-ghost:hover { border-color: var(--accent); color: var(--accent); }
  .btn-danger { background: transparent; border: 1px solid var(--border); color: var(--danger); padding: 6px 12px; font-size: 0.75rem; }
  .btn-danger:hover { background: var(--danger); color: #fff; }

  .status-msg { margin-top: 10px; font-size: 0.8rem; color: var(--accent); min-height: 18px; }
  .status-msg.err { color: var(--danger); }

  .reminders-list { display: flex; flex-direction: column; gap: 10px; }
  .reminder-item {
    display: flex; align-items: center; gap: 12px;
    background: var(--bg); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px; transition: border-color .2s;
  }
  .reminder-item:hover { border-color: #303544; }
  .reminder-item.inactive { opacity: 0.45; }

  .dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
  .dot.on { background: var(--accent); box-shadow: 0 0 6px var(--accent); }
  .dot.off { background: var(--muted); }

  .ri-info { flex: 1; }
  .ri-task { font-size: 0.9rem; margin-bottom: 3px; }
  .ri-time { font-size: 0.75rem; color: var(--muted); }
  .ri-actions { display: flex; gap: 6px; }

  .logs-list { display: flex; flex-direction: column; gap: 6px; }
  .log-item {
    display: flex; gap: 12px; align-items: baseline;
    font-size: 0.78rem; padding: 8px 12px;
    background: var(--bg); border-radius: 8px; border: 1px solid var(--border);
  }
  .log-time { color: var(--muted); flex-shrink: 0; }
  .log-task { color: var(--accent2); flex-shrink: 0; max-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .log-msg { color: var(--text); flex: 1; }
  .log-status { flex-shrink: 0; }
  .log-status.ok { color: var(--accent); }
  .log-status.err { color: var(--danger); }

  .empty { color: var(--muted); font-size: 0.82rem; padding: 16px 0; text-align: center; }

  .tabs { display: flex; gap: 4px; margin-bottom: 16px; }
  .tab { padding: 6px 14px; border-radius: 6px; font-size: 0.78rem; cursor: pointer; border: 1px solid var(--border); color: var(--muted); background: transparent; transition: all .15s; }
  .tab.active { background: var(--accent); color: #0d0f12; border-color: var(--accent); }

  @keyframes fadeIn { from { opacity:0; transform:translateY(8px); } to { opacity:1; transform:none; } }
  .reminder-item, .log-item { animation: fadeIn .25s ease both; }
</style>
</head>
<body>
<div class="grain"></div>
<div class="layout">
  <header>
    <h1>Reminder Agent</h1>
    <p>AI-powered SMS reminders — just describe what and when.</p>
  </header>

  <div class="card">
    <h2>/ new reminder</h2>
    <div class="input-row">
      <input type="text" id="inp-task" placeholder="e.g. Remind me to drink water every day at 9am" />
      <input type="text" id="inp-phone" placeholder="Phone (+61400000000)" />
      <button class="btn-primary" id="btn-add" onclick="addReminder()">Schedule →</button>
    </div>
    <div class="status-msg" id="add-status"></div>
  </div>

  <div class="card">
    <div class="tabs">
      <button class="tab active" onclick="showTab('reminders', this)">Reminders</button>
      <button class="tab" onclick="showTab('logs', this)">SMS Logs</button>
    </div>

    <div id="tab-reminders">
      <div class="reminders-list" id="reminders-list">
        <div class="empty">Loading…</div>
      </div>
    </div>

    <div id="tab-logs" style="display:none">
      <div class="logs-list" id="logs-list">
        <div class="empty">Loading…</div>
      </div>
    </div>
  </div>
</div>

<script>
async function api(path, opts={}) {
  const r = await fetch(path, { headers:{'Content-Type':'application/json'}, ...opts });
  return r.json();
}

function showTab(name, el) {
  document.getElementById('tab-reminders').style.display = name==='reminders' ? '' : 'none';
  document.getElementById('tab-logs').style.display      = name==='logs'      ? '' : 'none';
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  el.classList.add('active');
  if (name==='logs') loadLogs();
}

async function addReminder() {
  const task  = document.getElementById('inp-task').value.trim();
  const phone = document.getElementById('inp-phone').value.trim();
  const btn   = document.getElementById('btn-add');
  const status= document.getElementById('add-status');
  if (!task) { status.textContent='Please describe the reminder.'; status.className='status-msg err'; return; }
  btn.disabled = true; btn.textContent = 'Parsing…';
  status.textContent = ''; status.className = 'status-msg';
  try {
    const body = { input: task };
    if (phone) body.phone = phone;
    const res = await api('/api/reminders', { method:'POST', body: JSON.stringify(body) });
    if (res.error) throw new Error(res.error);
    status.textContent = `✓ Scheduled: ${res.human_time}`;
    document.getElementById('inp-task').value = '';
    loadReminders();
  } catch(e) {
    status.textContent = '✗ ' + e.message; status.className = 'status-msg err';
  } finally { btn.disabled=false; btn.textContent='Schedule →'; }
}

async function loadReminders() {
  const list = await api('/api/reminders');
  const el = document.getElementById('reminders-list');
  if (!list.length) { el.innerHTML='<div class="empty">No reminders yet.</div>'; return; }
  el.innerHTML = list.map(r => `
    <div class="reminder-item ${r.active?'':'inactive'}" id="ri-${r.id}">
      <div class="dot ${r.active?'on':'off'}"></div>
      <div class="ri-info">
        <div class="ri-task">${r.task}</div>
        <div class="ri-time">${r.human_time} &nbsp;·&nbsp; <span style="opacity:.6">${r.cron_expr}</span> &nbsp;·&nbsp; ${r.phone}</div>
      </div>
      <div class="ri-actions">
        <button class="btn-ghost" onclick="testReminder(${r.id})">test</button>
        <button class="btn-ghost" onclick="toggleReminder(${r.id})">${r.active?'pause':'resume'}</button>
        <button class="btn-danger" onclick="deleteReminder(${r.id})">del</button>
      </div>
    </div>`).join('');
}

async function toggleReminder(id) {
  await api(`/api/reminders/${id}/toggle`, {method:'POST'});
  loadReminders();
}

async function deleteReminder(id) {
  if (!confirm('Delete this reminder?')) return;
  await api(`/api/reminders/${id}`, {method:'DELETE'});
  loadReminders();
}

async function testReminder(id) {
  await api(`/api/test/${id}`, {method:'POST'});
  alert('Test SMS sending! Check your logs in a moment.');
  setTimeout(loadLogs, 2000);
}

async function loadLogs() {
  const logs = await api('/api/logs');
  const el = document.getElementById('logs-list');
  if (!logs.length) { el.innerHTML='<div class="empty">No logs yet.</div>'; return; }
  el.innerHTML = logs.map(l => `
    <div class="log-item">
      <span class="log-time">${l.sent_at.slice(5,16)}</span>
      <span class="log-task">${l.task||'—'}</span>
      <span class="log-msg">${l.message}</span>
      <span class="log-status ${l.status==='sent'?'ok':'err'}">${l.status==='sent'?'✓':'✗'}</span>
    </div>`).join('');
}

document.getElementById('inp-task').addEventListener('keydown', e => { if(e.key==='Enter') addReminder(); });
loadReminders();
</script>
</body>
</html>"""

@app.route("/")
def dashboard():
    return DASHBOARD_HTML

# ── Boot ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    load_active_reminders()
    print("🤖 AI Reminder Agent running at http://localhost:5000")
    app.run(debug=False, port=5000)
