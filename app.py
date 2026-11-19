import os
import sqlite3
from datetime import date
from functools import wraps

from flask import Flask, flash, redirect, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-in-production")
DB_PATH = os.environ.get("DB_PATH", "school.db")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'teacher',
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS learners (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admission_no TEXT,
                first_name TEXT NOT NULL,
                last_name TEXT NOT NULL,
                level TEXT NOT NULL,
                class_name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS subjects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                level TEXT NOT NULL,
                paper_count INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE(name, level)
            );

            CREATE TABLE IF NOT EXISTS assessments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,
                class_name TEXT NOT NULL,
                year INTEGER NOT NULL,
                term TEXT NOT NULL,
                assessment TEXT NOT NULL,
                UNIQUE(level, class_name, year, term, assessment)
            );

            CREATE TABLE IF NOT EXISTS marks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,
                subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
                assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
                paper1 REAL,
                paper2 REAL,
                paper3 REAL,
                UNIQUE(learner_id, subject_id, assessment_id)
            );
            """
        )

        # Default admin account if no users exist
        if not c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            c.execute(
                "INSERT INTO users(username, password_hash, role, active) VALUES(?,?,?,1)",
                ("admin", generate_password_hash("admin123"), "admin"),
            )

        # Seed default O-Level and A-Level subjects if none exist
        if not c.execute("SELECT 1 FROM subjects LIMIT 1").fetchone():
            default_subjects = [
                ("Mathematics", "O-Level", 2),
                ("English Language", "O-Level", 2),
                ("Physics", "O-Level", 2),
                ("Chemistry", "O-Level", 2),
                ("Biology", "O-Level", 2),
                ("History", "O-Level", 1),
                ("Geography", "O-Level", 2),
                ("General Paper", "A-Level", 1),
                ("Mathematics", "A-Level", 2),
                ("Physics", "A-Level", 3),
                ("Chemistry", "A-Level", 3),
                ("Biology", "A-Level", 3),
                ("Economics", "A-Level", 2),
            ]
            c.executemany(
                "INSERT OR IGNORE INTO subjects(name, level, paper_count, active) VALUES(?,?,?,1)",
                default_subjects,
            )


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)

    return decorated


def ensure_assessment(level, cls, year, term, assess):
    with db() as c:
        c.execute(
            "INSERT OR IGNORE INTO assessments(level, class_name, year, term, assessment) VALUES(?,?,?,?,?)",
            (level, cls, year, term, assess),
        )
        row = c.execute(
            "SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?",
            (level, cls, year, term, assess),
        ).fetchone()
        return row["id"]


BASE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ title }} — School Marks System</title>
  <style>
    :root {
      --bg: #f4f6f9;
      --surface: #ffffff;
      --text: #1f2937;
      --muted: #6b7280;
      --border: #e5e7eb;
      --primary: #1d4ed8;
      --primary-hover: #1e40af;
      --flash-bg: #eff6ff;
      --flash-border: #bfdbfe;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    header {
      background: #111827;
      color: #fff;
      padding: 0.85rem 1.5rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }
    .brand { font-weight: 700; font-size: 1.05rem; color: #fff; text-decoration: none; }
    nav { display: flex; flex-wrap: wrap; gap: 1rem; align-items: center; }
    nav a { color: #d1d5db; text-decoration: none; font-size: 0.92rem; }
    nav a:hover { color: #fff; }
    .container { max-width: 1120px; margin: 1.5rem auto; padding: 0 1rem; }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 1.25rem;
      margin-bottom: 1.25rem;
      box-shadow: 0 1px 2px rgba(0,0,0,0.03);
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(165px, 1fr));
      gap: 0.9rem;
      align-items: end;
    }
    label { display: block; font-size: 0.85rem; font-weight: 600; margin-bottom: 0.3rem; color: #374151; }
    input, select {
      width: 100%;
      padding: 0.48rem 0.6rem;
      border: 1px solid #d1d5db;
      border-radius: 6px;
      font-size: 0.92rem;
      background: #fff;
    }
    button {
      background: var(--primary);
      color: #fff;
      border: none;
      padding: 0.55rem 1rem;
      border-radius: 6px;
      font-size: 0.92rem;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { background: var(--primary-hover); }
    .actions { margin-top: 1rem; display: flex; gap: 0.75rem; }
    .tablewrap { overflow-x: auto; margin-top: 0.75rem; }
    table { width: 100%; border-collapse: collapse; font-size: 0.92rem; }
    th, td { border-bottom: 1px solid var(--border); padding: 0.6rem 0.65rem; text-align: left; }
    th { background: #f9fafb; font-weight: 600; color: #374151; }
    .muted { color: var(--muted); }
    .small { font-size: 0.82rem; }
    .flash {
      background: var(--flash-bg);
      border: 1px solid var(--flash-border);
      color: #1e3a8a;
      padding: 0.75rem 1rem;
      border-radius: 6px;
      margin-bottom: 1rem;
    }
  </style>
</head>
<body>
  <header>
    <a class="brand" href="{{ url_for('marks') }}">Marks &amp; Learner Portal</a>
    {% if session.get('user_id') %}
    <nav>
      <a href="{{ url_for('marks') }}">Marks Entry</a>
      <a href="{{ url_for('learners') }}">Learners</a>
      <a href="{{ url_for('subjects') }}">Subjects</a>
      <a href="{{ url_for('logout') }}">Logout ({{ session.get('username') }})</a>
    </nav>
    {% endif %}
  </header>
  <main class="container">
    {% for msg in get_flashed_messages() %}
      <div class="flash">{{ msg }}</div>
    {% endfor %}
    {{ content | safe }}
  </main>
</body>
</html>
"""


def page(title, body, **ctx):
    rendered_body = render_template_string(body, **ctx)
    return render_template_string(BASE_TEMPLATE, title=title, content=rendered_body)


@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("marks"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with db() as c:
            user = c.execute(
                "SELECT * FROM users WHERE username=? AND active=1", (username,)
            ).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            flash("Welcome back.")
            return redirect(request.args.get("next") or url_for("marks"))
        flash("Invalid username or password.")

    body = """<h1>Sign in</h1>
<section class="panel" style="max-width:420px">
  <form method="post">
    <div style="margin-bottom:0.85rem">
      <label>Username</label>
      <input name="username" required autofocus>
    </div>
    <div style="margin-bottom:1rem">
      <label>Password</label>
      <input name="password" type="password" required>
    </div>
    <button type="submit">Sign in</button>
  </form>
  <p class="muted small" style="margin-top:0.85rem">Default credentials: <code>admin</code> / <code>admin123</code></p>
</section>"""
    return page("Login", body)


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.")
    return redirect(url_for("login"))


@app.route("/learners", methods=["GET", "POST"])
@login_required
def learners():
    if request.method == "POST":
        admission_no = request.form.get("admission_no", "").strip() or None
        first_name = request.form.get("first_name", "").strip()
        last_name = request.form.get("last_name", "").strip()
        level = request.form.get("level", "O-Level")
        class_name = request.form.get("class_name", "S.1")
        if first_name and last_name:
            with db() as c:
                c.execute(
                    "INSERT INTO learners(admission_no, first_name, last_name, level, class_name, active) VALUES(?,?,?,?,?,1)",
                    (admission_no, first_name, last_name, level, class_name),
                )
            flash("Learner added.")
        else:
            flash("First name and last name are required.")
        return redirect(url_for("learners", level=level, class_name=class_name))

    level = request.args.get("level", "O-Level")
    cls = request.args.get("class_name", "S.1")
    with db() as c:
        rows = c.execute(
            "SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? ORDER BY first_name, last_name",
            (level, cls),
        ).fetchall()

    body = """<h1>Learners</h1>
<section class="panel">
  <h3>Add Learner</h3>
  <form method="post" class="grid">
    <div>
      <label>Admission No</label>
      <input name="admission_no" placeholder="e.g. ADM001">
    </div>
    <div>
      <label>First Name</label>
      <input name="first_name" required>
    </div>
    <div>
      <label>Last Name</label>
      <input name="last_name" required>
    </div>
    <div>
      <label>Level</label>
      <select name="level">
        <option {{'selected' if level=='O-Level'}}>O-Level</option>
        <option {{'selected' if level=='A-Level'}}>A-Level</option>
      </select>
    </div>
    <div>
      <label>Class</label>
      <select name="class_name">
        {% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}
      </select>
    </div>
    <div>
      <button type="submit">Add Learner</button>
    </div>
  </form>
</section>

<section class="panel">
  <h3>Active Learners — {{level}} {{cls}} ({{rows|length}})</h3>
  <form method="get" class="grid" style="margin-bottom:0.75rem">
    <div>
      <label>Filter Level</label>
      <select name="level" onchange="this.form.submit()">
        <option {{'selected' if level=='O-Level'}}>O-Level</option>
        <option {{'selected' if level=='A-Level'}}>A-Level</option>
      </select>
    </div>
    <div>
      <label>Filter Class</label>
      <select name="class_name" onchange="this.form.submit()">
        {% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}
      </select>
    </div>
  </form>
  <div class="tablewrap">
    <table>
      <tr><th>Name</th><th>Admission No</th><th>Level</th><th>Class</th></tr>
      {% for r in rows %}
      <tr>
        <td>{{r.first_name}} {{r.last_name}}</td>
        <td>{{r.admission_no or ''}}</td>
        <td>{{r.level}}</td>
        <td>{{r.class_name}}</td>
      </tr>
      {% else %}
      <tr><td colspan="4">No learners found for {{level}} {{cls}}.</td></tr>
      {% endfor %}
    </table>
  </div>
</section>"""
    return page("Learners", body, level=level, cls=cls, rows=rows)


@app.route("/subjects", methods=["GET", "POST"])
@login_required
def subjects():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        level = request.form.get("level", "O-Level")
        paper_count = int(request.form.get("paper_count") or 1)
        paper_count = max(1, min(3, paper_count))
        if name:
            with db() as c:
                c.execute(
                    "INSERT INTO subjects(name, level, paper_count, active) VALUES(?,?,?,1) "
                    "ON CONFLICT(name, level) DO UPDATE SET paper_count=excluded.paper_count, active=1",
                    (name, level, paper_count),
                )
            flash("Subject saved.")
        else:
            flash("Subject name is required.")
        return redirect(url_for("subjects", level=level))

    level = request.args.get("level", "O-Level")
    with db() as c:
        rows = c.execute(
            "SELECT * FROM subjects WHERE active=1 AND level=? ORDER BY name",
            (level,),
        ).fetchall()

    body = """<h1>Subjects</h1>
<section class="panel">
  <h3>Add or Update Subject</h3>
  <form method="post" class="grid">
    <div>
      <label>Subject Name</label>
      <input name="name" required placeholder="e.g. Fine Art">
    </div>
    <div>
      <label>Level</label>
      <select name="level">
        <option {{'selected' if level=='O-Level'}}>O-Level</option>
        <option {{'selected' if level=='A-Level'}}>A-Level</option>
      </select>
    </div>
    <div>
      <label>Papers (1–3)</label>
      <input name="paper_count" type="number" min="1" max="3" value="1" required>
    </div>
    <div>
      <button type="submit">Save Subject</button>
    </div>
  </form>
</section>

<section class="panel">
  <h3>Subjects for {{level}} ({{rows|length}})</h3>
  <form method="get" class="grid" style="margin-bottom:0.75rem">
    <div>
      <label>Level</label>
      <select name="level" onchange="this.form.submit()">
        <option {{'selected' if level=='O-Level'}}>O-Level</option>
        <option {{'selected' if level=='A-Level'}}>A-Level</option>
      </select>
    </div>
  </form>
  <div class="tablewrap">
    <table>
      <tr><th>Subject</th><th>Level</th><th>Papers</th></tr>
      {% for r in rows %}
      <tr>
        <td>{{r.name}}</td>
        <td>{{r.level}}</td>
        <td>{{r.paper_count}}</td>
      </tr>
      {% else %}
      <tr><td colspan="3">No subjects found for {{level}}.</td></tr>
      {% endfor %}
    </table>
  </div>
</section>"""
    return page("Subjects", body, level=level, rows=rows)


@app.route("/marks", methods=["GET", "POST"])
@login_required
def marks():
    level = request.values.get("level", "O-Level")
    cls = request.values.get("class_name", "S.1")
    year = int(request.values.get("year") or date.today().year)
    term = request.values.get("term", "TERM 1")
    assess = request.values.get("assessment", "END OF TERM")
    sid = request.values.get("subject_id", "")

    if request.method == "POST":
        sid = int(request.form["subject_id"])
        aid = ensure_assessment(level, cls, year, term, assess)
        with db() as c:
            for l in c.execute(
                "SELECT id FROM learners WHERE active=1 AND level=? AND class_name=?",
                (level, cls),
            ).fetchall():
                vals = []
                for i in range(1, 4):
                    v = request.form.get(f"m_{l['id']}_{i}", "").strip()
                    x = float(v) if v else None
                    if x is not None and not 0 <= x <= 100:
                        flash("Marks must be between 0 and 100.")
                        return redirect(request.url)
                    vals.append(x)
                c.execute(
                    "INSERT INTO marks(learner_id,subject_id,assessment_id,paper1,paper2,paper3) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(learner_id,subject_id,assessment_id) DO UPDATE SET paper1=excluded.paper1,paper2=excluded.paper2,paper3=excluded.paper3",
                    (l["id"], sid, aid, *vals),
                )
        flash("Marks saved successfully.")
        return redirect(
            url_for(
                "marks",
                level=level,
                class_name=cls,
                year=year,
                term=term,
                assessment=assess,
                subject_id=sid,
            )
        )

    with db() as c:
        subs = c.execute(
            "SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name", (level,)
        ).fetchall()
        ls = c.execute(
            "SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? ORDER BY first_name,last_name",
            (level, cls),
        ).fetchall()
        selected = next((s for s in subs if str(s["id"]) == str(sid)), None)
        if not selected and subs and sid:
            sid = ""
        aid = c.execute(
            "SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?",
            (level, cls, year, term, assess),
        ).fetchone()
        existing = (
            {
                r["learner_id"]: r
                for r in c.execute(
                    "SELECT * FROM marks WHERE assessment_id=? AND subject_id=?",
                    (aid["id"], selected["id"]),
                ).fetchall()
            }
            if aid and selected
            else {}
        )

    body = """<h1>Marks entry</h1>
<section class="panel">
  <form id="marksFilterForm" method="get" class="grid">
    <div>
      <label>Level</label>
      <select name="level" onchange="this.form.subject_id.value=''; this.form.submit();">
        <option {{'selected' if level=='O-Level'}}>O-Level</option>
        <option {{'selected' if level=='A-Level'}}>A-Level</option>
      </select>
    </div>
    <div>
      <label>Class</label>
      <select name="class_name" onchange="this.form.submit();">
        {% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}
      </select>
    </div>
    <div>
      <label>Year</label>
      <input name="year" type="number" value="{{year}}" onchange="this.form.submit();">
    </div>
    <div>
      <label>Term</label>
      <select name="term" onchange="this.form.submit();">
        {% for x in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if term==x}}>{{x}}</option>{% endfor %}
      </select>
    </div>
    <div>
      <label>Assessment</label>
      <select name="assessment" onchange="this.form.submit();">
        {% for x in ['MID TERM','END OF TERM'] %}<option {{'selected' if assess==x}}>{{x}}</option>{% endfor %}
      </select>
    </div>
    <div>
      <label>Subject</label>
      <select name="subject_id" onchange="this.form.submit();">
        <option value="">-- Select subject ({{subs|length}} available) --</option>
        {% for s in subs %}<option value="{{s.id}}" {{'selected' if sid|string==s.id|string}}>{{s.name}}</option>{% endfor %}
      </select>
    </div>
    <noscript><div style="align-self:end"><button>Load learners</button></div></noscript>
  </form>
</section>

{% if selected %}
<form method="post">
  <input type="hidden" name="level" value="{{level}}">
  <input type="hidden" name="class_name" value="{{cls}}">
  <input type="hidden" name="year" value="{{year}}">
  <input type="hidden" name="term" value="{{term}}">
  <input type="hidden" name="assessment" value="{{assess}}">
  <input type="hidden" name="subject_id" value="{{selected.id}}">
  <section class="panel">
    <h3>{{selected.name}} — {{level}} {{cls}} ({{term}} {{year}} · {{assess}})</h3>
    <div class="tablewrap">
      <table>
        <tr>
          <th>Learner</th>
          {% for i in range(1,selected.paper_count+1) %}<th>Paper {{i}}</th>{% endfor %}
        </tr>
        {% for l in ls %}
        <tr>
          <td>{{l.first_name}} {{l.last_name}} <span class="muted small">({{l.admission_no or l.id}})</span></td>
          {% for i in range(1,selected.paper_count+1) %}
          <td><input style="width:90px" type="number" min="0" max="100" step="0.1" name="m_{{l.id}}_{{i}}" value="{{existing[l.id]['paper'+i|string] if l.id in existing and existing[l.id]['paper'+i|string] is not none else ''}}"></td>
          {% endfor %}
        </tr>
        {% else %}
        <tr><td colspan="{{selected.paper_count + 1}}">No active learners found for {{level}} {{cls}}.</td></tr>
        {% endfor %}
      </table>
    </div>
    <div class="actions"><button>Save marks</button></div>
  </section>
</form>
{% else %}
<section class="panel">
  <h3>Retrieved learners for {{level}} {{cls}} ({{ls|length}})</h3>
  <p class="muted small">{{term}} {{year}} · {{assess}} — Select a subject above to enter or edit marks.</p>
  <div class="tablewrap">
    <table>
      <tr><th>Learner</th><th>Admission</th><th>Class</th><th>Level</th></tr>
      {% for l in ls %}
      <tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.admission_no or ''}}</td><td>{{l.class_name}}</td><td>{{l.level}}</td></tr>
      {% else %}
      <tr><td colspan="4">No active learners found for {{level}} {{cls}}.</td></tr>
      {% endfor %}
    </table>
  </div>
</section>
{% endif %}"""

    return page(
        "Marks Entry",
        body,
        level=level,
        cls=cls,
        year=year,
        term=term,
        assess=assess,
        subs=subs,
        sid=sid,
        selected=selected,
        ls=ls,
        existing=existing,
    )


init_db()

if __name__ == "__main__":
    app.run(debug=True)