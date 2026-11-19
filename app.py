"""SEESA Report Card Manager - browser edition."""
import os, io, csv, sqlite3, shutil, secrets, tempfile
from datetime import date, datetime
from functools import wraps
from flask import Flask, request, redirect, url_for, session, flash, send_file, Response, render_template_string, abort
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _resolve_data_dir():
    preferred = os.environ.get('SEESA_DATA_DIR', '/var/data')
    for candidate in (preferred, os.path.join(BASE_DIR, 'data')):
        try:
            os.makedirs(candidate, exist_ok=True)
            test_file = os.path.join(candidate, '.write_test')
            with open(test_file, 'w', encoding='utf-8') as f:
                f.write('ok')
            os.remove(test_file)
            return candidate
        except OSError:
            continue
    return BASE_DIR

DATA_DIR = _resolve_data_dir()
DB_PATH = os.environ.get('SEESA_DB_PATH', os.path.join(DATA_DIR, 'seesa_reports.db'))
REPORTS_DIR = os.path.join(DATA_DIR, 'online_reports')
os.makedirs(REPORTS_DIR, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config['MAX_CONTENT_LENGTH'] = 30 * 1024 * 1024

ADMIN_USER = os.environ.get('ADMIN_USERNAME', 'admin')
ADMIN_HASH = generate_password_hash(os.environ.get('ADMIN_PASSWORD', '')) if os.environ.get('ADMIN_PASSWORD') else None
RECOVERY_KEY = os.environ.get('RESET_KEY') or os.environ.get('SECRET_KEY', '')

ARTS_REPORT_SUBJECTS = [
    ('General Paper', ['general paper', 'gp']),
    ('Subsidiary ICT', ['subsidiary ict', 'sub ict', 'ict']),
    ('Sub Mathematics', ['sub mathematics', 'subsidiary mathematics', 'sub math', 'subsidiary math']),
    ('Economics', ['economics']),
    ('History', ['history']),
    ('Christian Religious Education', ['christian religious education', 'cre']),
    ('Islamic Religious Education', ['islamic religious education', 'ire']),
    ('Geography', ['geography']),
    ('Fine Art', ['fine art', 'art']),
    ('Entrepreneurship', ['entrepreneurship']),
    ('Luganda', ['luganda']),
    ('Literature in English', ['literature in english', 'literature']),
]

SCIENCE_REPORT_SUBJECTS = [
    ('General Paper', ['general paper', 'gp']),
    ('Subsidiary ICT', ['subsidiary ict', 'sub ict', 'ict']),
    ('Sub Mathematics', ['sub mathematics', 'subsidiary mathematics', 'sub math', 'subsidiary math']),
    ('Mathematics', ['mathematics', 'maths', 'mathematics (principal)']),
    ('Physics', ['physics']),
    ('Chemistry', ['chemistry']),
    ('Biology', ['biology']),
    ('Geography', ['geography']),
    ('Fine Art', ['fine art', 'art']),
    ('Entrepreneurship', ['entrepreneurship']),
    ('Economics', ['economics']),
    ('Agriculture', ['agriculture', 'agricultural science']),
]

SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS learners(id INTEGER PRIMARY KEY AUTOINCREMENT,level TEXT NOT NULL CHECK(level IN ('A-Level','O-Level')),class_name TEXT NOT NULL,stream TEXT DEFAULT '',admission_no TEXT,index_no TEXT,first_name TEXT NOT NULL,last_name TEXT DEFAULT '',gender TEXT DEFAULT '',year INTEGER,combination TEXT DEFAULT '',guardian TEXT DEFAULT '',phone TEXT DEFAULT '',active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY AUTOINCREMENT,level TEXT NOT NULL,code TEXT DEFAULT '',name TEXT NOT NULL,paper_count INTEGER DEFAULT 1,max_mark REAL DEFAULT 100,active INTEGER DEFAULT 1,UNIQUE(level,name));
CREATE TABLE IF NOT EXISTS learner_subjects(learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,subject_id INTEGER NOT NULL REFERENCES subjects(id),subject_type TEXT NOT NULL CHECK(subject_type IN ('principal','subsidiary')),PRIMARY KEY(learner_id,subject_id));
CREATE TABLE IF NOT EXISTS assessments(id INTEGER PRIMARY KEY AUTOINCREMENT,level TEXT NOT NULL,class_name TEXT NOT NULL,year INTEGER NOT NULL,term TEXT NOT NULL,assessment TEXT NOT NULL,UNIQUE(level,class_name,year,term,assessment));
CREATE TABLE IF NOT EXISTS marks(id INTEGER PRIMARY KEY AUTOINCREMENT,learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,subject_id INTEGER NOT NULL REFERENCES subjects(id),assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,paper1 REAL,paper2 REAL,paper3 REAL,UNIQUE(learner_id,subject_id,assessment_id));
CREATE TABLE IF NOT EXISTS grade_rules(id INTEGER PRIMARY KEY AUTOINCREMENT,level TEXT NOT NULL,subject TEXT DEFAULT '',combination TEXT DEFAULT '',min_mark REAL NOT NULL,grade TEXT NOT NULL,description TEXT DEFAULT '',points REAL,priority INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_grade_rules ON grade_rules(level,subject,combination,min_mark);
CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY AUTOINCREMENT,learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,class_teacher TEXT DEFAULT '',head_teacher TEXT DEFAULT '',conduct TEXT DEFAULT '',teacher_comment TEXT DEFAULT '',head_comment TEXT DEFAULT '',UNIQUE(learner_id,assessment_id));
CREATE TABLE IF NOT EXISTS teachers5_t2(id INTEGER PRIMARY KEY AUTOINCREMENT,subject_name TEXT NOT NULL UNIQUE,initials TEXT NOT NULL DEFAULT '');
'''

def db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA busy_timeout=30000')
    c.execute('PRAGMA journal_mode=WAL')
    return c

def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        defaults = {
            'school_name': 'SEESA HIGH SCHOOL',
            'school_address': 'Mityana, Uganda',
            'school_motto': '',
            'head_teacher': '',
            'grading_mode': 'Uganda configurable',
            'a_level_subjects': 'GENERAL PAPER,ICT,Subsidiary Mathematics,Subsidiary ICT',
            'o_level_subjects': 'ENGLISH LANGUAGE,MATHEMATICS,BIOLOGY,CHEMISTRY,PHYSICS,HISTORY AND POLITICAL EDUCATION,GEOGRAPHY,CRE,AGRICULTURE,ICT',
        }
        for k, v in defaults.items():
            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (k, v))
        c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', ('admin_username', ADMIN_USER))
        if ADMIN_HASH:
            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', ('admin_password_hash', ADMIN_HASH))
        cols = [r['name'] for r in c.execute('PRAGMA table_info(marks)')]
        if 'coursework' in cols:
            c.execute('ALTER TABLE marks DROP COLUMN coursework')

def setting(k):
    with db() as c:
        r = c.execute('SELECT value FROM settings WHERE key=?', (k,)).fetchone()
        return r['value'] if r else ''

def set_setting(k, v):
    with db() as c:
        c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (k, v))

def get_admin_credentials():
    user = setting('admin_username') or ADMIN_USER
    pw_hash = setting('admin_password_hash') or ADMIN_HASH
    return user, pw_hash

def ensure_assessment(level, cls, year, term, assess):
    with db() as c:
        c.execute('INSERT OR IGNORE INTO assessments(level,class_name,year,term,assessment) VALUES(?,?,?,?,?)', (level, cls, year, term, assess))
        return c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (level, cls, year, term, assess)).fetchone()['id']

def grade_point(grade):
    if grade is None:
        return 0
    g = str(grade).strip().upper()
    if not g:
        return 0
    return {
        'A': 6,
        'B': 5,
        'C': 4,
        'D': 3,
        'E': 2,
        'O': 1,
    }.get(g, 0)

def get_total_points(*grades):
    total_points = 0
    has_grade = False
    for g in grades:
        if g is not None and str(g).strip() != '':
            has_grade = True
            total_points += grade_point(g)
    if not has_grade:
        return None
    return total_points

def a_level_mid_contribution(x): return float(x) * .2 if x is not None else None
def a_level_end_contribution(x): return float(x) * .8 if x is not None else None
def calculate_a_level_total(mid, end):
    vals = [v for v in (a_level_mid_contribution(mid), a_level_end_contribution(end)) if v is not None]
    return sum(vals) if vals else None
def get_grade_comment(g): return {'A': 'Exceptional achievement', 'B': 'Outstanding performance', 'C': 'Satisfactory performance', 'D': 'Basic understanding', 'E': 'Elementary understanding', 'O': 'Ordinary achievement', 'F': 'Needs Improvement'}.get(str(g or '').upper())
def get_grade_comment_subsidiary(g): return {'O': 'Exceptional achievement', 'F': 'Elementary understanding'}.get(str(g or '').upper())
def get_class_teacher_comment(total, n):
    if not n: return ''
    a = total / n
    if a >= 4.5: return 'Exceptional performance. Keep up the excellent work.'
    if a >= 3.5: return 'Very good performance. Continue working hard to achieve even better results.'
    if a >= 2.5: return 'Satisfactory performance. Put in more effort to improve your achievement.'
    if a >= 1.5: return 'Basic performance. More effort and consistent study are needed.'
    return 'Elementary performance. You need to work harder and seek guidance from your teachers.'
def get_head_teacher_comment(total, n):
    if not n: return ''
    a = total / n
    if a >= 4.5: return 'Excellent achievement. Maintain your academic discipline and continue preparing diligently for the next level.'
    if a >= 3.5: return 'Very good achievement. Continue with consistent effort and focused preparation for higher academic goals.'
    if a >= 2.5: return 'A commendable performance. Increased consistency and purposeful study should result in further improvement.'
    if a >= 1.5: return 'Performance is below expectation. Greater commitment, effective time management and focused study are required.'
    return 'Performance requires considerable improvement. The learner is encouraged to take greater responsibility for academic progress.'
def _uneb_mark_to_points(mark):
    if mark is None: return None
    x = float(mark)
    if not 0 <= x <= 100: return None
    for threshold, p in [(75, 1), (70, 2), (65, 3), (60, 4), (55, 5), (50, 6), (45, 7), (40, 8), (0, 9)]:
        if x >= threshold: return p

DESKTOP_SOURCE = os.path.join(BASE_DIR, 'desktop_app.py')
if os.path.exists(DESKTOP_SOURCE):
    _src = open(DESKTOP_SOURCE, encoding='utf-8').read()
    _a = _src.find('_UNEB_SUBJECT_LOOKUP =')
    _b = _src.find('\nclass App(', _a)
    if _a >= 0 and _b > _a:
        exec(_src[_a:_b], globals())
else:
    _UNEB_SUBJECT_LOOKUP = {}
    _UNEB_AVERAGE_LOOKUP = {}

def uneb_result(subject, marks):
    valid = [float(x) for x in marks if x is not None and 0 <= float(x) <= 100]
    if not valid: return ('', '', None)
    if subject.strip().upper() in {'GENERAL PAPER', 'GP', 'SUBSIDIARY MATHEMATICS', 'SUB MATH', 'SUBSIDIARY MATH', 'SUB ICT'} or 'SUBSIDIARY' in subject.upper():
        g = 'O' if sum(valid) / len(valid) >= 50 else 'F'
        return g, ('Ordinary achievement' if g == 'O' else 'Needs improvement'), None
    pts = sorted(_uneb_mark_to_points(x) for x in valid[:3])
    key = ','.join(map(str, pts))
    g = _UNEB_SUBJECT_LOOKUP.get(key)
    avg = _UNEB_AVERAGE_LOOKUP.get(key)
    return g or '', get_grade_comment(g) or '', avg

def grade_for(learner, subject, mark):
    if mark is None: return ('', '', None)
    with db() as c:
        rules = c.execute("""SELECT * FROM grade_rules WHERE level=? AND min_mark<=? AND (subject='' OR UPPER(subject)=?) AND (combination='' OR UPPER(combination)=?) ORDER BY (subject<>'') DESC,(combination<>'') DESC,priority DESC,min_mark DESC""", (learner['level'], mark, subject.strip().upper(), (learner['combination'] or '').strip().upper())).fetchall()
    if rules:
        r = rules[0]
        return r['grade'], r['description'], r['points']
    if learner['level'] == 'O-Level':
        bands = [(75, 'D1', 'Distinction', 1), (70, 'D2', 'Distinction', 2), (65, 'C3', 'Credit', 3), (60, 'C4', 'Credit', 4), (55, 'C5', 'Credit', 5), (50, 'C6', 'Credit', 6), (45, 'P7', 'Pass', 7), (40, 'P8', 'Pass', 8), (0, 'F9', 'Needs improvement', 9)]
    else:
        bands = [(80, 'A', 'Exceptional achievement', 5), (70, 'B', 'Outstanding performance', 4), (60, 'C', 'Satisfactory performance', 3), (50, 'D', 'Basic understanding', 2), (40, 'E', 'Elementary understanding', 1), (0, 'F', 'Needs improvement', None)]
    for t, g, d, p in bands:
        if mark >= t: return g, d, p
    return ('', '', None)

def _filter_stream_subjects(subs, stream_order, selected_ids=None):
    by = {x['name'].strip().casefold(): x for x in subs}
    ordered = []
    display_names = {}
    used_ids = set()
    for label, aliases in stream_order:
        found = next((by[a] for a in aliases if a in by and by[a]['id'] not in used_ids), None)
        if found:
            if selected_ids is not None:
                is_gp = label.casefold() == 'general paper'
                if found['id'] not in selected_ids and not is_gp:
                    continue
            ordered.append(found)
            display_names[found['id']] = label
            used_ids.add(found['id'])
    return ordered, display_names

def report_data(lid, year, term, assessment):
    with db() as c:
        l = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
        if not l: return None
        subs = c.execute('SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name', (l['level'],)).fetchall()
        chosen_rows = c.execute('SELECT subject_id FROM learner_subjects WHERE learner_id=?', (lid,)).fetchall()
        selected_ids = {r['subject_id'] for r in chosen_rows} if chosen_rows else None
        display_names = {}
        stream = (l['stream'] or '').strip().casefold()
        if l['level'] == 'A-Level' and stream == 'arts':
            subs, display_names = _filter_stream_subjects(subs, ARTS_REPORT_SUBJECTS, None)
        elif l['level'] == 'A-Level' and stream in ('science', 'sciences'):
            subs, display_names = _filter_stream_subjects(subs, SCIENCE_REPORT_SUBJECTS, None)
        elif selected_ids is not None:
            subs = [s for s in subs if s['id'] in selected_ids]

        rows = []
        for s in subs:
            details = []
            if l['level'] == 'A-Level':
                mid = None
                end = None
                for comp in ('MID TERM', 'END OF TERM'):
                    ar = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (l['level'], l['class_name'], year, term, comp)).fetchone()
                    mr = c.execute('SELECT * FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?', (lid, s['id'], ar['id'])).fetchone() if ar else None
                    if comp == 'MID TERM': mid = mr
                    else: end = mr
                count = max(1, min(3, int(s['paper_count'] or 1)))
                totals = []; midvals = []; endvals = []
                for i in range(1, count + 1):
                    m = mid[f'paper{i}'] if mid and mid[f'paper{i}'] is not None else None
                    e = end[f'paper{i}'] if end and end[f'paper{i}'] is not None else None
                    mt = a_level_mid_contribution(m)
                    et = a_level_end_contribution(e)
                    total = calculate_a_level_total(m, e)
                    midvals.append(mt); endvals.append(et)
                    if total is not None: totals.append(total)
                    code = (s['code'] or '') + (f'/{i}' if count > 1 else '')
                    details.append((code, mt, et, total))
                vals = [
                    sum(x for x in midvals if x is not None) / len([x for x in midvals if x is not None]) if any(x is not None for x in midvals) else None,
                    sum(x for x in endvals if x is not None) / len([x for x in endvals if x is not None]) if any(x is not None for x in endvals) else None,
                ]
                total = sum(totals) / len(totals) if totals else None
                g, d, p = uneb_result(s['name'], [x[3] for x in details if x[3] is not None]) if total is not None else ('', '', None)
                if not g and total is not None: g, d, p = grade_for(l, s['name'], total)
            else:
                aid = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (l['level'], l['class_name'], year, term, assessment)).fetchone()
                mr = c.execute('SELECT * FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?', (lid, s['id'], aid['id'])).fetchone() if aid else None
                vals = [mr[f'paper{i}'] for i in range(1, max(1, min(3, int(s['paper_count'] or 1))) + 1) if mr and mr[f'paper{i}'] is not None]
                total = sum(vals) / len(vals) if vals else None
                details = []
                g, d, p = grade_for(l, s['name'], total)
            initials = ''
            if l['level'] == 'A-Level':
                scores = []
                for component in ('MID TERM', 'END OF TERM'):
                    ar = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (l['level'], l['class_name'], year, term, component)).fetchone()
                    mr = c.execute('SELECT paper1,paper2,paper3 FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?', (lid, s['id'], ar['id'])).fetchone() if ar else None
                    if mr: scores.extend(mr[k] for k in ('paper1', 'paper2', 'paper3'))
                if any(x is not None for x in scores):
                    tr = c.execute('SELECT initials FROM teachers5_t2 WHERE lower(trim(subject_name))=lower(trim(?)) LIMIT 1', (s['name'],)).fetchone()
                    initials = tr['initials'] if tr else ''
            rows.append({'subject': display_names.get(s['id'], s['name']), 'values': vals, 'total': total, 'grade': g, 'description': d, 'points': p, 'details': details, 'initials': initials})
        aid = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (l['level'], l['class_name'], year, term, assessment)).fetchone()
        comment = c.execute('SELECT * FROM comments WHERE learner_id=? AND assessment_id=?', (lid, aid['id'])).fetchone() if aid else None
        total_points = get_total_points(*(r['grade'] for r in rows))
        pts_for_comment = [grade_point(r['grade']) for r in rows if r['grade'] and str(r['grade']).strip()]
        conduct = (comment['conduct'] or '') if comment else ''
        teacher = (comment['teacher_comment'] or comment['conduct']) if comment else ''
        head = comment['head_comment'] if comment else ''
        if l['level'] == 'A-Level':
            teacher = teacher or get_class_teacher_comment(total_points or 0, len(pts_for_comment))
            head = head or get_head_teacher_comment(total_points or 0, len(pts_for_comment))
        return l, rows, {'teacher_comment': teacher, 'head_comment': head, 'conduct': conduct, 'total_points': total_points}

LOGIN = '''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>SEESA Login</title><style>*{box-sizing:border-box}body{margin:0;font-family:Arial;background:linear-gradient(135deg,#102b4e,#1769aa);min-height:100vh;display:grid;place-items:center;color:#182b45}.panel{background:white;padding:38px;border-radius:16px;width:min(420px,92vw);box-shadow:0 20px 60px #001a3b55}.brand{font-size:28px;font-weight:800;color:#15385f}.muted{color:#64748b}label{display:block;margin:18px 0 6px}input{width:100%;padding:13px;border:1px solid #ccd6e2;border-radius:8px;font-size:16px}button,.btn{background:#1769aa;color:white;border:0;border-radius:8px;padding:12px 17px;cursor:pointer;text-decoration:none;display:inline-block}.full{width:100%;margin-top:22px}.msg{background:#fff0e8;padding:10px;border-radius:8px;margin:12px 0}.link{color:#1769aa;text-decoration:none;font-size:13px}</style></head><body><form class="panel" method="post"><div class="brand">SEESA</div><p class="muted">REPORT CARD MANAGER</p><h2>Sign in to your school</h2>{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="msg">{{m}}</div>{% endfor %}{% endwith %}<label>Username</label><input name="username" required autofocus><label>Password</label><input type="password" name="password" required><button class="full">Sign in</button><p style="margin-top:14px"><a class="link" href="{{url_for('reset_credentials')}}">Forgot username or password?</a></p><p class="muted" style="font-size:12px">Secure school management portal</p></form></body></html>'''

RESET_PAGE = '''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Reset Credentials | SEESA</title><style>*{box-sizing:border-box}body{margin:0;font-family:Arial;background:linear-gradient(135deg,#102b4e,#1769aa);min-height:100vh;display:grid;place-items:center;color:#182b45}.panel{background:white;padding:38px;border-radius:16px;width:min(440px,92vw);box-shadow:0 20px 60px #001a3b55}.brand{font-size:28px;font-weight:800;color:#15385f}.muted{color:#64748b}label{display:block;margin:14px 0 6px}input{width:100%;padding:12px;border:1px solid #ccd6e2;border-radius:8px;font-size:15px}button{background:#1769aa;color:white;border:0;border-radius:8px;padding:12px 17px;cursor:pointer;width:100%;margin-top:20px;font-size:15px}.msg{background:#fff0e8;padding:10px;border-radius:8px;margin:12px 0}.link{color:#1769aa;text-decoration:none;font-size:13px}</style></head><body><form class="panel" method="post"><div class="brand">SEESA</div><p class="muted">ACCOUNT RECOVERY</p><h2>Reset username &amp; password</h2>{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="msg">{{m}}</div>{% endfor %}{% endwith %}<label>Master Recovery Key</label><input type="password" name="reset_key" placeholder="RESET_KEY or SECRET_KEY from environment" required autofocus><label>New Username</label><input name="new_username" value="{{current_user}}" required><label>New Password</label><input type="password" name="new_password" minlength="6" required><label>Confirm New Password</label><input type="password" name="confirm_password" minlength="6" required><button>Reset Username &amp; Password</button><p style="margin-top:14px"><a class="link" href="{{url_for('login')}}">Back to sign in</a></p></form></body></html>'''

LAYOUT = '''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{title}} | SEESA</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f6fa;font-family:Arial,sans-serif;color:#203047}.top{background:#142d4e;color:white;padding:17px 25px;display:flex;justify-content:space-between;align-items:center}.top b{font-size:22px}.shell{display:flex;min-height:calc(100vh - 60px)}nav{width:220px;background:#fff;padding:18px 12px;border-right:1px solid #e3e9f0}nav a{display:block;padding:11px 13px;color:#29415e;text-decoration:none;border-radius:7px;margin:3px 0}nav a:hover,nav a.active{background:#eaf2fb;color:#125487}.main{padding:26px;width:calc(100% - 220px);max-width:1500px;margin:0 auto}h1{margin:0 0 18px;font-size:26px}.muted{color:#718096}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:14px;margin:18px 0}.card,.panel{background:white;border:1px solid #e5ebf2;border-radius:10px;padding:18px;margin-bottom:16px}.num{font-size:28px;font-weight:bold;color:#153c65;margin-top:8px}table{width:100%;border-collapse:collapse;background:white}th,td{text-align:left;padding:11px;border-bottom:1px solid #e8edf3;font-size:14px}th{background:#f7f9fc;color:#42536a}.report-table th,.report-table td{border:1px solid #000000}.report-table th{background:#000000;color:#ffffff;font-weight:bold}input,select,textarea{padding:10px;border:1px solid #cbd5e1;border-radius:6px;font:inherit;max-width:100%;width:100%}textarea{min-height:80px}label{font-size:13px;color:#526176;display:block;margin:8px 0 5px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}.btn,button{background:#1769aa;color:white;border:0;padding:10px 14px;border-radius:6px;text-decoration:none;cursor:pointer;display:inline-block;font:inherit}.btn.secondary,button.secondary{background:#e9eff6;color:#29415e}.btn.danger{background:#b93838}.actions{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}.flash{padding:12px;background:#e8f5ed;border-radius:7px;margin-bottom:12px}.right{float:right}.small{font-size:12px}.tablewrap{overflow:auto}.inline{display:inline}.checkboxes{display:flex;gap:14px;flex-wrap:wrap}.checkboxes label{display:flex;align-items:center;gap:6px}.checkboxes input{width:auto}@media(max-width:800px){.shell{display:block}nav{width:100%;display:flex;overflow:auto;border-right:0;border-bottom:1px solid #ddd}nav a{white-space:nowrap}.main{width:100%;padding:16px}}
</style></head><body><header class="top"><b>SEESA <span style="font-size:12px;font-weight:normal;color:#cbd5e1">REPORT CARD MANAGER</span></b><span>{{session.get('username')}} &nbsp; <a style="color:white" href="{{url_for('logout')}}">Sign out</a></span></header><div class="shell"><nav>{% for endpoint,label in [('dashboard','Dashboard'),('learners','Learners'),('subjects','Subjects'),('marks','Marks Entry'),('reports','Report Cards'),('teachers','Teacher Initials'),('settings','Settings / Import')] %}<a class="{{'active' if request.endpoint==endpoint else ''}}" href="{{url_for(endpoint)}}">{{label}}</a>{% endfor %}</nav><main class="main">{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="flash">{{m}}</div>{% endfor %}{% endwith %}{{content|safe}}</main></div></body></html>'''

def page(title, body, **ctx):
    content = render_template_string(body, **ctx)
    return render_template_string(LAYOUT, title=title, content=content)

def login_required(fn):
    @wraps(fn)
    def inner(*a, **k):
        if not session.get('logged_in'):
            return redirect(url_for('login', next=request.path))
        return fn(*a, **k)
    return inner

@app.route('/healthz')
def health(): return 'ok', 200

@app.route('/login', methods=['GET', 'POST'])
def login():
    admin_user, admin_hash = get_admin_credentials()
    if not admin_hash:
        return 'Set ADMIN_PASSWORD in environment variables before logging in.', 503
    if request.method == 'POST':
        submitted_user = request.form.get('username', '').strip()
        if submitted_user == admin_user and check_password_hash(admin_hash, request.form.get('password', '')):
            session.clear()
            session['logged_in'] = True
            session['username'] = admin_user
            return redirect(request.args.get('next') or url_for('dashboard'))
        flash('Incorrect username or password.')
    return render_template_string(LOGIN)

@app.route('/reset-credentials', methods=['GET', 'POST'])
def reset_credentials():
    current_user, _ = get_admin_credentials()
    if request.method == 'POST':
        key = request.form.get('reset_key', '').strip()
        new_user = request.form.get('new_username', '').strip()
        new_pw = request.form.get('new_password', '')
        confirm_pw = request.form.get('confirm_password', '')
        if not RECOVERY_KEY:
            flash('No RESET_KEY or SECRET_KEY is configured in environment variables.')
        elif not secrets.compare_digest(key, RECOVERY_KEY):
            flash('Invalid master recovery key.')
        elif not new_user:
            flash('New username is required.')
        elif len(new_pw) < 6:
            flash('New password must be at least 6 characters.')
        elif new_pw != confirm_pw:
            flash('New password and confirmation do not match.')
        else:
            set_setting('admin_username', new_user)
            set_setting('admin_password_hash', generate_password_hash(new_pw))
            session.clear()
            flash('Username and password have been reset. Please sign in with your new credentials.')
            return redirect(url_for('login'))
    return render_template_string(RESET_PAGE, current_user=current_user)

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
def root():
    return redirect(url_for('dashboard') if session.get('logged_in') else url_for('login'))

@app.route('/dashboard')
@login_required
def dashboard():
    with db() as c:
        counts = [
            c.execute('SELECT COUNT(*) FROM learners WHERE active=1').fetchone()[0],
            c.execute("SELECT COUNT(*) FROM learners WHERE active=1 AND level='A-Level'").fetchone()[0],
            c.execute("SELECT COUNT(*) FROM learners WHERE active=1 AND level='O-Level'").fetchone()[0],
            c.execute('SELECT COUNT(*) FROM subjects WHERE active=1').fetchone()[0],
        ]
        recent = c.execute('SELECT * FROM learners WHERE active=1 ORDER BY id DESC LIMIT 8').fetchall()
    body = '''<h1>School overview</h1><p class="muted">Manage learners, subjects, marks and report cards.</p><div class="cards">{% for label,n in stats %}<div class="card"><div class="muted">{{label}}</div><div class="num">{{n}}</div></div>{% endfor %}</div><section class="panel"><h3>Getting started</h3><p>1. Register or import learners. 2. Set up subjects. 3. Register subject choices for learners as needed. 4. Select class, term and assessment to enter marks. 5. Preview and generate report cards.</p></section><section class="panel"><h3>Recently added learners</h3><div class="tablewrap"><table><tr><th>Name</th><th>Level</th><th>Class</th><th>Admission</th></tr>{% for l in recent %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td>{{l.admission_no or ''}}</td></tr>{% else %}<tr><td colspan="4">No learners yet.</td></tr>{% endfor %}</table></div></section>'''
    return page('Dashboard', body, stats=list(zip(['Active learners', 'A-Level learners', 'O-Level learners', 'Subjects'], counts)), recent=recent)

@app.route('/learners', methods=['GET', 'POST'])
@login_required
def learners():
    if request.method == 'POST':
        f = request.form
        first = f.get('first_name', '').strip()
        if not first:
            flash('First name is required.')
        else:
            vals = [f.get('level', 'O-Level'), f.get('class_name', 'S.1'), f.get('stream', ''), f.get('admission_no', ''), f.get('index_no', ''), first, f.get('last_name', ''), f.get('gender', ''), int(f.get('year') or date.today().year), f.get('combination', ''), f.get('guardian', ''), f.get('phone', '')]
            with db() as c:
                c.execute('INSERT INTO learners(level,class_name,stream,admission_no,index_no,first_name,last_name,gender,year,combination,guardian,phone) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', vals)
            flash('Learner registered successfully.')
        return redirect(url_for('learners'))
    with db() as c:
        rows = c.execute('SELECT * FROM learners WHERE active=1 ORDER BY class_name,first_name,last_name').fetchall()
    body = '''<h1>Learner register</h1><section class="panel"><h3>Register learner</h3><form method="post"><div class="grid"><div><label>First name *</label><input name="first_name" required></div><div><label>Last name</label><input name="last_name"></div><div><label>Level</label><select name="level"><option>O-Level</option><option>A-Level</option></select></div><div><label>Class</label><select name="class_name">{% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option>{{x}}</option>{% endfor %}</select></div><div><label>Stream</label><select name="stream"><option value=""></option><option>Sciences</option><option>Arts</option></select></div><div><label>Gender</label><select name="gender"><option></option><option>Male</option><option>Female</option></select></div><div><label>Admission number</label><input name="admission_no"></div><div><label>Index number</label><input name="index_no"></div><div><label>Year</label><input name="year" type="number" value="{{year}}"></div><div><label>Combination</label><input name="combination"></div><div><label>Guardian</label><input name="guardian"></div><div><label>Phone</label><input name="phone"></div></div><div class="actions"><button>Save learner</button></div></form></section><section class="panel"><h3>Import learners (CSV)</h3><form method="post" action="{{url_for('import_learners')}}" enctype="multipart/form-data"><input type="file" name="file" accept=".csv,.xlsx,.xls" required><button>Import file</button></form><p class="muted small">Imports match admission number, index number, or learner name and update existing records without overwriting fields with blank cells.</p></section><section class="panel"><h3>Learners ({{rows|length}})</h3><form method="get" class="grid"><div><label>Search name / admission</label><input name="q" value="{{q}}"></div><div><label>Class</label><select name="class"><option value="">All</option>{% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if x==cls else ''}}>{{x}}</option>{% endfor %}</select></div><div><label>Level</label><select name="level"><option value="">All</option><option {{'selected' if level=='O-Level' else ''}}>O-Level</option><option {{'selected' if level=='A-Level' else ''}}>A-Level</option></select></div><div style="align-self:end"><button>Filter</button></div></form><div class="tablewrap"><table><tr><th>Name</th><th>Level</th><th>Class</th><th>Admission</th><th>Combination</th><th></th></tr>{% for l in rows %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td>{{l.admission_no or ''}}</td><td>{{l.combination or ''}}</td><td><a href="{{url_for('edit_learner',lid=l.id)}}">Edit</a> · {% if l.level=='A-Level' %}<a href="{{url_for('learner_subjects',lid=l.id)}}">Subjects</a> · {% endif %}<form class="inline" method="post" action="{{url_for('delete_learner',lid=l.id)}}" onsubmit="return confirm('Delete this learner?')"><button class="secondary">Delete</button></form></td></tr>{% else %}<tr><td colspan="6">No matching learners.</td></tr>{% endfor %}</table></div></section>'''
    q = request.args.get('q', '').strip()
    cls = request.args.get('class', '')
    level = request.args.get('level', '')
    if q: rows = [r for r in rows if q.casefold() in (r['first_name'] + ' ' + r['last_name'] + ' ' + (r['admission_no'] or '')).casefold()]
    if cls: rows = [r for r in rows if r['class_name'] == cls]
    if level: rows = [r for r in rows if r['level'] == level]
    return page('Learners', body, rows=rows, q=q, cls=cls, level=level, year=date.today().year)

@app.route('/learners/<int:lid>/edit', methods=['GET', 'POST'])
@login_required
def edit_learner(lid):
    with db() as c:
        r = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
    if not r: abort(404)
    if request.method == 'POST':
        f = request.form
        with db() as c:
            c.execute('UPDATE learners SET level=?,class_name=?,stream=?,admission_no=?,index_no=?,first_name=?,last_name=?,gender=?,year=?,combination=?,guardian=?,phone=? WHERE id=?', (f['level'], f['class_name'], f.get('stream', ''), f.get('admission_no', ''), f.get('index_no', ''), f['first_name'], f.get('last_name', ''), f.get('gender', ''), int(f.get('year') or date.today().year), f.get('combination', ''), f.get('guardian', ''), f.get('phone', ''), lid))
        flash('Learner updated.')
        return redirect(url_for('learners'))
    body = '''<h1>Edit learner</h1><section class="panel"><form method="post"><div class="grid">{% for key,label in fields %}<div><label>{{label}}</label>{% if key=='level' %}<select name="level"><option {{'selected' if r.level=='O-Level'}}>O-Level</option><option {{'selected' if r.level=='A-Level'}}>A-Level</option></select>{% elif key=='class_name' %}<select name="class_name">{% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if r.class_name==x}}>{{x}}</option>{% endfor %}</select>{% elif key=='stream' %}<select name="stream"><option value=""></option>{% for x in stream_options %}<option {{'selected' if (r.stream or '').casefold()==x.casefold()}}>{{x}}</option>{% endfor %}</select>{% else %}<input name="{{key}}" value="{{r[key] or ''}}">{% endif %}</div>{% endfor %}</div><div class="actions"><button>Save changes</button><a class="btn secondary" href="{{url_for('learners')}}">Cancel</a></div></form></section>'''
    fields = [('first_name', 'First name'), ('last_name', 'Last name'), ('level', 'Level'), ('class_name', 'Class'), ('stream', 'Stream'), ('admission_no', 'Admission number'), ('index_no', 'Index number'), ('gender', 'Gender'), ('year', 'Year'), ('combination', 'Combination'), ('guardian', 'Guardian'), ('phone', 'Phone')]
    stream_options = ['Sciences', 'Arts']
    if r['stream'] and r['stream'].casefold() not in {'sciences', 'science', 'arts'}:
        stream_options.append(r['stream'])
    return page('Edit learner', body, r=r, fields=fields, stream_options=stream_options)

@app.route('/learners/<int:lid>/delete', methods=['POST'])
@login_required
def delete_learner(lid):
    with db() as c:
        c.execute('UPDATE learners SET active=0 WHERE id=?', (lid,))
    flash('Learner archived.')
    return redirect(url_for('learners'))

@app.route('/learners/import', methods=['POST'])
@login_required
def import_learners():
    f = request.files.get('file')
    if not f: return redirect(url_for('learners'))
    name = f.filename.lower()
    data = []
    try:
        if name.endswith('.csv'): data = list(csv.DictReader(io.StringIO(f.stream.read().decode('utf-8-sig'))))
        elif name.endswith('.xlsx'):
            import openpyxl
            wb = openpyxl.load_workbook(f, read_only=True, data_only=True); ws = wb.active; it = ws.iter_rows(values_only=True); heads = [str(x or '').strip() for x in next(it)]; data = [dict(zip(heads, row)) for row in it]
        elif name.endswith('.xls'):
            import xlrd
            wb = xlrd.open_workbook(file_contents=f.read()); ws = wb.sheet_by_index(0); heads = ws.row_values(0); data = [dict(zip(heads, ws.row_values(i))) for i in range(1, ws.nrows)]
        else: raise ValueError('Choose CSV, XLS or XLSX.')
        aliases = {'firstname': 'first_name', 'surname': 'last_name', 'lastname': 'last_name', 'classname': 'class_name', 'class': 'class_name', 'admission': 'admission_no', 'admissionno': 'admission_no', 'admissionnumber': 'admission_no', 'index': 'index_no', 'indexno': 'index_no', 'sex': 'gender', 'studentname': 'name', 'learnername': 'name', 'parent': 'guardian'}
        ins = upd = skip = 0
        with db() as c:
            for raw in data:
                row = {aliases.get(''.join(ch for ch in str(k).lower() if ch.isalnum()), ''.join(ch for ch in str(k).lower() if ch.isalnum())): str(v).strip() for k, v in raw.items() if k and v is not None}
                if not row.get('first_name') and row.get('name'):
                    parts = row['name'].split(); row['first_name'] = parts[0]; row['last_name'] = ' '.join(parts[1:])
                if not row.get('first_name'): skip += 1; continue
                level = row.get('level', 'O-Level').replace('OLevel', 'O-Level').replace('ALevel', 'A-Level'); cls = row.get('class_name', 'S.1')
                found = None
                for col in ('admission_no', 'index_no'):
                    if row.get(col): found = c.execute(f'SELECT id FROM learners WHERE {col}=? AND level=? LIMIT 1', (row[col], level)).fetchone()
                    if found: break
                if not found: found = c.execute('SELECT id FROM learners WHERE level=? AND class_name=? AND lower(first_name)=lower(?) AND lower(last_name)=lower(?) LIMIT 1', (level, cls, row['first_name'], row.get('last_name', ''))).fetchone()
                allowed = ['stream', 'admission_no', 'index_no', 'first_name', 'last_name', 'gender', 'combination', 'guardian', 'phone', 'year']; vals = {'level': level, 'class_name': cls}
                for k in allowed:
                    if row.get(k): vals[k] = int(float(row[k])) if k == 'year' else row[k]
                if found:
                    c.execute('UPDATE learners SET ' + ','.join(k + '=?' for k in vals) + ' WHERE id=?', (*vals.values(), found['id'])); upd += 1
                else:
                    c.execute('INSERT INTO learners(' + ','.join(vals) + ') VALUES(' + ','.join('?' for _ in vals) + ')', tuple(vals.values())); ins += 1
        flash(f'Import complete: {ins} new, {upd} updated, {skip} skipped.')
    except Exception as e:
        flash('Import failed: ' + str(e))
    return redirect(url_for('learners'))

@app.route('/learners/<int:lid>/subjects', methods=['GET', 'POST'])
@login_required
def learner_subjects(lid):
    with db() as c:
        learner = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
        if not learner: abort(404)
        subs = c.execute("SELECT * FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name").fetchall()
        saved = {r['subject_id']: r['subject_type'] for r in c.execute('SELECT * FROM learner_subjects WHERE learner_id=?', (lid,)).fetchall()}
    if request.method == 'POST':
        chosen = request.form.getlist('principal'); subsidiary = request.form.get('subsidiary', '')
        if learner['level'] == 'A-Level' and (len(chosen) != 3 or len(set(chosen)) != 3 or not subsidiary):
            flash('Choose three different principal subjects and one subsidiary subject. General Paper is added automatically.')
        else:
            with db() as c:
                c.execute('DELETE FROM learner_subjects WHERE learner_id=?', (lid,))
                for sid in chosen: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?,'principal')", (lid, int(sid)))
                gp = c.execute("SELECT id FROM subjects WHERE level='A-Level' AND (upper(name)='GP' OR upper(name) LIKE '%GENERAL PAPER%') ORDER BY id LIMIT 1").fetchone()
                if gp: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?,'subsidiary')", (lid, gp['id']))
                if subsidiary: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?,'subsidiary')", (lid, int(subsidiary)))
                names = [c.execute('SELECT name FROM subjects WHERE id=?', (int(x),)).fetchone()['name'] for x in chosen]
                subname = c.execute('SELECT name FROM subjects WHERE id=?', (int(subsidiary),)).fetchone()['name'] if subsidiary else ''
                combination = ''.join(n[0].upper() for n in names) + ('/SUB MATH' if 'MATH' in subname.upper() else '/SUB ICT')
                c.execute('UPDATE learners SET combination=? WHERE id=?', (combination, lid))
            flash('Learner subject selections and combination saved.')
            return redirect(url_for('learners'))
    principal = [x for x in subs if not any(z in x['name'].upper() for z in ('SUB MATH', 'SUBSIDIARY MATHEMATICS', 'SUB ICT', 'SUBSIDIARY ICT', 'GENERAL PAPER')) and x['name'].upper() != 'GP']
    subsidiary = [x for x in subs if any(z in x['name'].upper() for z in ('SUB MATH', 'SUBSIDIARY MATHEMATICS', 'SUB ICT', 'SUBSIDIARY ICT'))]
    body = """<h1>Subject selection</h1><section class='panel'><h3>{{learner.first_name}} {{learner.last_name}} — {{learner.class_name}}</h3><p class='muted'>Choose three different principal subjects and one subsidiary. General Paper is compulsory and is added automatically when configured.</p><form method='post'><h4>Principal subjects</h4><div class='grid'>{% for s in principal %}<label class='checkboxes'><input type='checkbox' name='principal' value='{{s.id}}' {{'checked' if saved.get(s.id)=='principal'}}> {{s.name}}</label>{% endfor %}</div><h4>Subsidiary subject</h4><select name='subsidiary'><option value=''>Choose subsidiary</option>{% for s in subsidiary %}<option value='{{s.id}}' {{'selected' if saved.get(s.id)=='subsidiary'}}> {{s.name}}</option>{% endfor %}</select><div class='actions'><button>Save subject choices</button><a class='btn secondary' href='{{url_for("learners")}}'>Cancel</a></div></form></section>"""
    return page('Subject selection', body, learner=learner, principal=principal, subsidiary=subsidiary, saved=saved)

@app.route('/subjects', methods=['GET', 'POST'])
@login_required
def subjects():
    if request.method == 'POST':
        f = request.form
        try:
            with db() as c:
                c.execute('INSERT INTO subjects(level,code,name,paper_count) VALUES(?,?,?,?)', (f['level'], f.get('code', ''), f['name'].strip(), int(f['paper_count'])))
            flash('Subject added.')
        except Exception as e:
            flash('Could not add subject: ' + str(e))
        return redirect(url_for('subjects'))
    with db() as c:
        rows = c.execute('SELECT * FROM subjects ORDER BY level,name').fetchall()
    body = '''<h1>Subject setup</h1><section class="panel"><form method="post" class="grid"><div><label>Level</label><select name="level"><option>O-Level</option><option>A-Level</option></select></div><div><label>Subject code</label><input name="code"></div><div><label>Subject name</label><input name="name" required></div><div><label>Number of papers</label><select name="paper_count"><option>1</option><option>2</option><option>3</option></select></div><div style="align-self:end"><button>Add subject</button></div></form></section><section class="panel"><div class="tablewrap"><table><tr><th>Level</th><th>Code</th><th>Subject</th><th>Papers</th><th>Status</th><th></th></tr>{% for s in rows %}<tr><td>{{s.level}}</td><td>{{s.code}}</td><td>{{s.name}}</td><td>{{s.paper_count}}</td><td>{{'Active' if s.active else 'Inactive'}}</td><td><form method="post" action="{{url_for('toggle_subject',sid=s.id)}}"><button class="secondary">{{'Deactivate' if s.active else 'Activate'}}</button></form></td></tr>{% endfor %}</table></div></section>'''
    return page('Subjects', body, rows=rows)

@app.route('/subjects/<int:sid>/toggle', methods=['POST'])
@login_required
def toggle_subject(sid):
    with db() as c:
        c.execute('UPDATE subjects SET active=1-active WHERE id=?', (sid,))
    flash('Subject status changed.')
    return redirect(url_for('subjects'))

@app.route('/marks', methods=['GET', 'POST'])
@login_required
def marks():
    level = request.values.get('level', 'O-Level'); cls = request.values.get('class_name', 'S.1'); year = int(request.values.get('year') or date.today().year); term = request.values.get('term', 'TERM 1'); assess = request.values.get('assessment', 'END OF TERM'); sid = request.values.get('subject_id', '')
    if request.method == 'POST':
        sid = int(request.form['subject_id']); aid = ensure_assessment(level, cls, year, term, assess)
        with db() as c:
            for l in c.execute('SELECT id FROM learners WHERE active=1 AND level=? AND class_name=?', (level, cls)).fetchall():
                vals = []
                for i in range(1, 4):
                    v = request.form.get(f"m_{l['id']}_{i}", '').strip()
                    x = float(v) if v else None
                    if x is not None and not 0 <= x <= 100:
                        flash('Marks must be between 0 and 100.')
                        return redirect(request.url)
                    vals.append(x)
                c.execute('INSERT INTO marks(learner_id,subject_id,assessment_id,paper1,paper2,paper3) VALUES(?,?,?,?,?,?) ON CONFLICT(learner_id,subject_id,assessment_id) DO UPDATE SET paper1=excluded.paper1,paper2=excluded.paper2,paper3=excluded.paper3', (l['id'], sid, aid, *vals))
        flash('Marks saved successfully.')
        return redirect(url_for('marks', level=level, class_name=cls, year=year, term=term, assessment=assess, subject_id=sid))
    with db() as c:
        subs = c.execute('SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name', (level,)).fetchall()
        ls = c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? ORDER BY first_name,last_name', (level, cls)).fetchall()
        selected = next((s for s in subs if str(s['id']) == str(sid)), None)
        aid = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (level, cls, year, term, assess)).fetchone()
        existing = {r['learner_id']: r for r in c.execute('SELECT * FROM marks WHERE assessment_id=? AND subject_id=?', (aid['id'], sid)).fetchall()} if aid and sid else {}
    body = '''<h1>Marks entry</h1><section class="panel"><form method="get" class="grid"><div><label>Level</label><select name="level"><option {{'selected' if level=='O-Level'}}>O-Level</option><option {{'selected' if level=='A-Level'}}>A-Level</option></select></div><div><label>Class</label><select name="class_name">{% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}</select></div><div><label>Year</label><input name="year" type="number" value="{{year}}"></div><div><label>Term</label><select name="term">{% for x in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if term==x}}>{{x}}</option>{% endfor %}</select></div><div><label>Assessment</label><select name="assessment">{% for x in ['MID TERM','END OF TERM'] %}<option {{'selected' if assess==x}}>{{x}}</option>{% endfor %}</select></div><div><label>Subject</label><select name="subject_id">{% for s in subs %}<option value="{{s.id}}" {{'selected' if sid|string==s.id|string}}>{{s.name}}</option>{% endfor %}</select></div><div style="align-self:end"><button>Load learners</button></div></form></section>{% if selected %}<form method="post"><input type="hidden" name="level" value="{{level}}"><input type="hidden" name="class_name" value="{{cls}}"><input type="hidden" name="year" value="{{year}}"><input type="hidden" name="term" value="{{term}}"><input type="hidden" name="assessment" value="{{assess}}"><input type="hidden" name="subject_id" value="{{selected.id}}"><section class="panel"><h3>{{selected.name}} — {{level}} {{cls}}</h3><div class="tablewrap"><table><tr><th>Learner</th>{% for i in range(1,selected.paper_count+1) %}<th>Paper {{i}}</th>{% endfor %}</tr>{% for l in ls %}<tr><td>{{l.first_name}} {{l.last_name}} <span class="muted small">({{l.admission_no or l.id}})</span></td>{% for i in range(1,selected.paper_count+1) %}<td><input style="width:90px" type="number" min="0" max="100" step="0.1" name="m_{{l.id}}_{{i}}" value="{{existing[l.id]['paper'+i|string] if l.id in existing and existing[l.id]['paper'+i|string] is not none else ''}}"></td>{% endfor %}</tr>{% endfor %}</table></div><div class="actions"><button>Save marks</button></div></section></form>{% endif %}'''
    return page('Marks Entry', body, level=level, cls=cls, year=year, term=term, assess=assess, subs=subs, sid=sid, selected=selected, ls=ls, existing=existing)

@app.route('/reports')
@login_required
def reports():
    level = request.args.get('level', 'O-Level'); cls = request.args.get('class_name', 'S.1'); year = int(request.args.get('year') or date.today().year); term = request.args.get('term', 'TERM 1'); assess = request.args.get('assessment', 'END OF TERM')
    with db() as c:
        ls = c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? ORDER BY first_name,last_name', (level, cls)).fetchall()
    body = '''<h1>Report cards</h1><section class="panel"><form method="get" class="grid"><div><label>Level</label><select name="level"><option {{'selected' if level=='O-Level'}}>O-Level</option><option {{'selected' if level=='A-Level'}}>A-Level</option></select></div><div><label>Class</label><select name="class_name">{% for x in ['S.1','S.2','S.3','S.4','S.5','S.6'] %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}</select></div><div><label>Year</label><input name="year" type="number" value="{{year}}"></div><div><label>Term</label><select name="term">{% for x in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if term==x}}>{{x}}</option>{% endfor %}</select></div><div><label>O-Level assessment</label><select name="assessment">{% for x in ['MID TERM','END OF TERM'] %}<option {{'selected' if assess==x}}>{{x}}</option>{% endfor %}</select></div><div style="align-self:end"><button>Show class</button></div></form></section><section class="panel"><div class="actions"><a class="btn" href="{{url_for('class_pdf',level=level,class_name=cls,year=year,term=term,assessment=assess)}}">Generate class PDF ZIP</a><a class="btn secondary" href="{{url_for('export_marks',level=level,class_name=cls,year=year,term=term,assessment=assess)}}">Export class marks CSV</a></div><div class="tablewrap"><table><tr><th>Learner</th><th>Admission</th><th>Level</th><th>Class</th><th>Report</th></tr>{% for l in ls %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.admission_no or ''}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td><a href="{{url_for('learner_pdf',lid=l.id,year=year,term=term,assessment=assess)}}">Download PDF</a> · <a href="{{url_for('report_preview',lid=l.id,year=year,term=term,assessment=assess)}}">Preview</a></td></tr>{% endfor %}</table></div></section>'''
    return page('Report Cards', body, level=level, cls=cls, year=year, term=term, assess=assess, ls=ls)

def make_pdf(lid, year, term, assessment):
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    data = report_data(lid, year, term, assessment)
    if not data: return None
    l, rows, comment = data
    out = io.BytesIO()
    styles = getSampleStyleSheet()
    story = [
        Paragraph(setting('school_name'), styles['Title']),
        Paragraph(setting('school_address'), ParagraphStyle('addr', parent=styles['Normal'], alignment=TA_CENTER)),
        Paragraph(setting('school_motto'), ParagraphStyle('motto', parent=styles['Normal'], alignment=TA_CENTER)),
        Spacer(1, 10),
        Paragraph(f"{term} {year} — {'MID TERM AND END OF TERM' if l['level'] == 'A-Level' else assessment} REPORT CARD", styles['Heading2']),
        Paragraph(f"Learner: {l['first_name']} {l['last_name']} &nbsp;&nbsp; Class: {l['class_name']} &nbsp;&nbsp; Level: {l['level']}", styles['Normal']),
        Paragraph(f"Admission: {l['admission_no'] or ''} &nbsp;&nbsp; Index: {l['index_no'] or ''} &nbsp;&nbsp; Gender: {l['gender'] or ''}", styles['Normal']),
        Spacer(1, 10),
    ]
    style_cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.black),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.8, colors.black),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('PADDING', (0, 0), (-1, -1), 6),
    ]
    if l['level'] == 'A-Level':
        table = [['SUBJECT', 'CODE', 'MID /20', 'END /80', 'TOTAL', 'GRADE', 'REMARK', 'INITIALS']]
        style_cmds.append(('ALIGN', (2, 0), (7, -1), 'CENTER'))
        style_cmds.append(('FONTSIZE', (0, 1), (-1, -1), 12))
        for r in rows:
            start_row = len(table)
            paper_count = len(r['details'])
            for i, d in enumerate(r['details']):
                table.append([
                    r['subject'] if i == 0 else '',
                    d[0],
                    '' if d[1] is None else f'{d[1]:.1f}',
                    '' if d[2] is None else f'{d[2]:.1f}',
                    '' if d[3] is None else f'{d[3]:.1f}',
                    r['grade'] if i == 0 else '',
                    r['description'] if i == 0 else '',
                    r['initials'] if i == 0 else '',
                ])
            end_row = len(table) - 1
            if paper_count > 1:
                style_cmds.append(('SPAN', (0, start_row), (0, end_row)))
                style_cmds.append(('VALIGN', (0, start_row), (0, end_row), 'MIDDLE'))
                style_cmds.append(('SPAN', (5, start_row), (5, end_row)))
                style_cmds.append(('VALIGN', (5, start_row), (5, end_row), 'MIDDLE'))
                style_cmds.append(('ALIGN', (5, start_row), (5, end_row), 'CENTER'))
                style_cmds.append(('SPAN', (6, start_row), (6, end_row)))
                style_cmds.append(('VALIGN', (6, start_row), (6, end_row), 'MIDDLE'))
                style_cmds.append(('SPAN', (7, start_row), (7, end_row)))
                style_cmds.append(('VALIGN', (7, start_row), (7, end_row), 'MIDDLE'))
                style_cmds.append(('ALIGN', (7, start_row), (7, end_row), 'CENTER'))
            style_cmds.append(('FONTSIZE', (5, start_row), (5, end_row), 14))
            style_cmds.append(('FONTNAME', (5, start_row), (5, end_row), 'Helvetica-Bold'))
        widths = [115, 55, 52, 52, 50, 42, 136, 40]
    else:
        table = [['SUBJECT', 'MARK', 'GRADE', 'TEACHER REMARKS']]
        style_cmds.append(('ALIGN', (1, 0), (2, -1), 'CENTER'))
        for r in rows:
            row_idx = len(table)
            table.append([r['subject'], '' if r['total'] is None else f"{r['total']:.1f}", r['grade'], r['description']])
            style_cmds.append(('FONTSIZE', (2, row_idx), (2, row_idx), 10))
            style_cmds.append(('FONTNAME', (2, row_idx), (2, row_idx), 'Helvetica-Bold'))
        widths = [190, 65, 65, 220]
    t = Table(table, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle(style_cmds))
    meta_lines = []
    if l['combination']:
        meta_lines.append(f"Combination: {l['combination']}")
    if l['level'] == 'A-Level':
        tp = comment.get('total_points')
        meta_lines.append(f"Total Point: {'N/A' if tp is None else tp}")
    if comment.get('conduct'):
        meta_lines.append(f"Discipline/Conduct: {comment['conduct']}")
    else:
        meta_lines.append("Discipline/Conduct: ____________________________")
    story += [
        t,
        Spacer(1, 10),
        Paragraph(' &nbsp;&nbsp;&nbsp; '.join(meta_lines), styles['Normal']),
        Spacer(1, 8),
        Paragraph('Class teacher: ' + (comment['teacher_comment'] or ''), styles['Normal']),
        Paragraph('Head teacher: ' + (comment['head_comment'] or ''), styles['Normal']),
        Spacer(1, 20),
        Paragraph('Class Teacher: ____________________________', styles['Normal']),
        Spacer(1, 10),
        Paragraph('Head Teacher: ____________________________', styles['Normal']),
    ]
    SimpleDocTemplate(out, pagesize=A4, rightMargin=25, leftMargin=25, topMargin=25, bottomMargin=25).build(story)
    out.seek(0)
    return out

@app.route('/reports/<int:lid>/preview')
@login_required
def report_preview(lid):
    y = int(request.args.get('year') or date.today().year); t = request.args.get('term', 'TERM 1'); a = request.args.get('assessment', 'END OF TERM')
    data = report_data(lid, y, t, a)
    if not data: abort(404)
    l, rows, comment = data
    body = '''<h1>Report preview</h1><section class="panel"><h2>{{school}}</h2><p>{{address}} · {{motto}}</p><h3>{{l.first_name}} {{l.last_name}} — {{l.class_name}} · {{term}} {{year}}</h3><div class="tablewrap"><table class="report-table"><tr><th>Subject</th><th>Mark / Total</th><th>Grade</th><th>Teacher remarks</th></tr>{% for r in rows %}<tr><td>{{r.subject}}</td><td>{{'%.1f'|format(r.total) if r.total is not none else ''}}</td><td>{{r.grade}}</td><td>{{r.description}}</td></tr>{% endfor %}</table></div><p>Class teacher: {{comment.teacher_comment}}</p><p>Head teacher: {{comment.head_comment}}</p><a class="btn" href="{{url_for('learner_pdf',lid=l.id,year=year,term=term,assessment=assessment)}}">Download PDF</a></section>'''
    return page('Report preview', body, school=setting('school_name'), address=setting('school_address'), motto=setting('school_motto'), l=l, rows=rows, comment=comment, term=t, year=y, assessment=a)

@app.route('/reports/<int:lid>.pdf')
@login_required
def learner_pdf(lid):
    y = int(request.args.get('year') or date.today().year); t = request.args.get('term', 'TERM 1'); a = request.args.get('assessment', 'END OF TERM')
    out = make_pdf(lid, y, t, a)
    if out is None: abort(404)
    with db() as c:
        l = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
    fn = f"{l['first_name']}_{l['last_name']}_{l['admission_no'] or lid}.pdf"
    return send_file(out, as_attachment=True, download_name=fn, mimetype='application/pdf')

@app.route('/reports/class.zip')
@login_required
def class_pdf():
    import zipfile
    level = request.args.get('level', 'O-Level'); cls = request.args.get('class_name', 'S.1'); y = int(request.args.get('year') or date.today().year); term = request.args.get('term', 'TERM 1'); ass = request.args.get('assessment', 'END OF TERM')
    with db() as c:
        ls = c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=?', (level, cls)).fetchall()
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for l in ls:
            pdf = make_pdf(l['id'], y, term, ass)
            if pdf: z.writestr(f"{l['first_name']}_{l['last_name']}_{l['admission_no'] or l['id']}.pdf", pdf.read())
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f'{cls}_{term}_{y}_reports.zip', mimetype='application/zip')

@app.route('/reports/export.csv')
@login_required
def export_marks():
    level = request.args.get('level', 'O-Level'); cls = request.args.get('class_name', 'S.1'); y = int(request.args.get('year') or date.today().year); term = request.args.get('term', 'TERM 1'); ass = request.args.get('assessment', 'END OF TERM')
    aid = ensure_assessment(level, cls, y, term, ass)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['Admission No.', 'Index No.', 'Learner', 'Subject', 'Paper 1', 'Paper 2', 'Paper 3'])
    with db() as c:
        for l in c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=?', (level, cls)):
            for s in c.execute('SELECT * FROM subjects WHERE level=? AND active=1', (level,)):
                m = c.execute('SELECT * FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?', (l['id'], s['id'], aid)).fetchone()
                if m: w.writerow([l['admission_no'], l['index_no'], l['first_name'] + ' ' + l['last_name'], s['name'], m['paper1'], m['paper2'], m['paper3']])
    return Response('\ufeff' + out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename={cls}_{term}_{y}_marks.csv'})

@app.route('/teachers', methods=['GET', 'POST'])
@login_required
def teachers():
    if request.method == 'POST':
        s = request.form.get('subject', '').strip()
        i = request.form.get('initials', '').strip().upper()
        if s and i:
            with db() as c:
                c.execute('INSERT INTO teachers5_t2(subject_name,initials) VALUES(?,?) ON CONFLICT(subject_name) DO UPDATE SET initials=excluded.initials', (s, i))
            flash('Teacher initials saved.')
    with db() as c:
        subs = c.execute("SELECT name FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name").fetchall()
        rows = c.execute('SELECT * FROM teachers5_t2 ORDER BY subject_name').fetchall()
    body = '''<h1>A-Level teacher initials</h1><section class="panel"><form method="post" class="grid"><div><label>Subject</label><select name="subject">{% for s in subs %}<option>{{s.name}}</option>{% endfor %}</select></div><div><label>Teacher initials</label><input name="initials" maxlength="12" required></div><div style="align-self:end"><button>Save / Update</button></div></form></section><section class="panel"><table><tr><th>Subject</th><th>Initials</th><th></th></tr>{% for r in rows %}<tr><td>{{r.subject_name}}</td><td>{{r.initials}}</td><td><form method="post" action="{{url_for('delete_teacher',tid=r.id)}}"><button class="secondary">Delete</button></form></td></tr>{% endfor %}</table></section>'''
    return page('Teacher initials', body, subs=subs, rows=rows)

@app.route('/teachers/<int:tid>/delete', methods=['POST'])
@login_required
def delete_teacher(tid):
    with db() as c:
        c.execute('DELETE FROM teachers5_t2 WHERE id=?', (tid,))
    flash('Assignment deleted.')
    return redirect(url_for('teachers'))

@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    if request.method == 'POST':
        for k in ('school_name', 'school_address', 'school_motto', 'head_teacher'):
            set_setting(k, request.form.get(k, ''))
        flash('School details saved.')
        return redirect(url_for('settings'))
    current_user, _ = get_admin_credentials()
    body = '''<h1>School settings and data tools</h1><section class="panel"><form method="post"><div class="grid">{% for k,label in fields %}<div><label>{{label}}</label><input name="{{k}}" value="{{values[k]}}"></div>{% endfor %}</div><div class="actions"><button>Save school details</button></div></form></section><section class="panel"><h3>Admin login credentials</h3><p class="muted small">Update your sign-in username, password, or both. Leave new password blank if you only want to change the username.</p><form method="post" action="{{url_for('update_credentials')}}"><div class="grid"><div><label>Current password *</label><input type="password" name="current_password" required></div><div><label>Username</label><input name="new_username" value="{{current_user}}" required></div><div><label>New password (optional)</label><input type="password" name="new_password" minlength="6" placeholder="Leave blank to keep current"></div><div><label>Confirm new password</label><input type="password" name="confirm_password" minlength="6"></div></div><div class="actions"><button>Update username / password</button></div></form></section><section class="panel"><h3>Import custom grading rules (CSV)</h3><p class="muted small">Required columns: level,min_mark,grade. Optional: subject,combination,description,points,priority.</p><form method="post" action="{{url_for('import_grades')}}" enctype="multipart/form-data"><input type="file" name="file" accept=".csv" required><button>Import grading rules</button></form></section><section class="panel"><h3>Database backup</h3><p>Download a copy of the live SQLite database.</p><a class="btn" href="{{url_for('backup')}}">Download database backup</a></section>'''
    keys = ['school_name', 'school_address', 'school_motto', 'head_teacher']
    return page('Settings', body, fields=list(zip(keys, ['School name', 'School address', 'School motto', 'Head teacher'])), values={k: setting(k) for k in keys}, current_user=current_user)

@app.route('/settings/credentials', methods=['POST'])
@login_required
def update_credentials():
    current_user, current_hash = get_admin_credentials()
    cur_pw = request.form.get('current_password', '')
    new_user = request.form.get('new_username', '').strip()
    new_pw = request.form.get('new_password', '')
    confirm_pw = request.form.get('confirm_password', '')
    if not current_hash or not check_password_hash(current_hash, cur_pw):
        flash('Current password is incorrect.')
    elif not new_user:
        flash('Username cannot be empty.')
    elif new_pw and len(new_pw) < 6:
        flash('New password must be at least 6 characters.')
    elif new_pw != confirm_pw:
        flash('New password and confirmation do not match.')
    else:
        set_setting('admin_username', new_user)
        session['username'] = new_user
        if new_pw:
            set_setting('admin_password_hash', generate_password_hash(new_pw))
            flash('Username and password updated.')
        else:
            flash('Username updated.')
    return redirect(url_for('settings'))

@app.route('/settings/grades', methods=['POST'])
@login_required
def import_grades():
    f = request.files.get('file')
    count = 0
    try:
        reader = csv.DictReader(io.StringIO(f.stream.read().decode('utf-8-sig')))
        if not {'level', 'min_mark', 'grade'}.issubset({x.strip().lower() for x in (reader.fieldnames or [])}):
            raise ValueError('CSV requires level,min_mark,grade.')
        with db() as c:
            for r in reader:
                if r.get('level') not in ('A-Level', 'O-Level'): continue
                c.execute('INSERT INTO grade_rules(level,subject,combination,min_mark,grade,description,points,priority) VALUES(?,?,?,?,?,?,?,?)', (r['level'], (r.get('subject') or '').strip().upper(), (r.get('combination') or '').strip().upper(), float(r['min_mark']), r['grade'].strip().upper(), (r.get('description') or '').strip(), float(r['points']) if (r.get('points') or '').strip() else None, int(r.get('priority') or 0)))
                count += 1
        flash(f'Imported {count} grading rules.')
    except Exception as e:
        flash('Import failed: ' + str(e))
    return redirect(url_for('settings'))

@app.route('/settings/backup')
@login_required
def backup():
    fd, path = tempfile.mkstemp(prefix='seesa-backup-', suffix='.db')
    os.close(fd)
    try:
        with db() as source:
            target = sqlite3.connect(path)
            source.backup(target)
            target.close()
        response = send_file(path, as_attachment=True, download_name='seesa_reports_backup.db', mimetype='application/x-sqlite3')
        response.call_on_close(lambda: os.path.exists(path) and os.remove(path))
        return response
    except Exception:
        if os.path.exists(path): os.remove(path)
        raise

if not os.path.exists(DB_PATH) and os.path.exists(os.path.join(BASE_DIR, 'seesa_reports.db')):
    shutil.copy2(os.path.join(BASE_DIR, 'seesa_reports.db'), DB_PATH)

init_db()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 10000)))