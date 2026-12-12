"""SEESA Report Card Manager - browser edition."""
import os, io, csv, sqlite3, shutil, secrets, tempfile, re
from datetime import date, datetime
from functools import wraps, lru_cache
from contextlib import nullcontext
from bisect import bisect_right
from flask import Flask, request, redirect, url_for, session, flash, send_file, Response, render_template, abort, jsonify, get_flashed_messages, g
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

# Keep independent transactions and close connections deterministically.
class _DatabaseConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def db():
    c = sqlite3.connect(DB_PATH, timeout=30, factory=_DatabaseConnection)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c


def initialize_database_performance():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    # WAL is persistent; setting it on every connection creates needless work.
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL').fetchone()


def create_performance_indexes():
    with db() as c:
        c.executescript("""
        CREATE INDEX IF NOT EXISTS ix_fast_roster ON learners(year,active,level,class_name,first_name COLLATE NOCASE,last_name COLLATE NOCASE,id);
        CREATE INDEX IF NOT EXISTS ix_fast_lin_year ON learners(lin,year);
        CREATE INDEX IF NOT EXISTS ix_fast_marks_assessment ON marks(assessment_id,subject_id,learner_id);
        CREATE INDEX IF NOT EXISTS ix_fast_absences_assessment ON o_exam_absences(assessment_id,subject_id,learner_id,paper);
        CREATE INDEX IF NOT EXISTS ix_fast_subject_members ON learner_subjects(subject_id,learner_id);
        CREATE INDEX IF NOT EXISTS ix_fast_initials_year ON o_report_initials(year,class_name,term,subject_id);
        CREATE INDEX IF NOT EXISTS ix_fast_comments_assessment ON comments(assessment_id,learner_id);
        """)
        c.execute('PRAGMA optimize')


@lru_cache(maxsize=64)
def _compiled_template(source):
    return app.jinja_env.from_string(source)


def render_template_string(source, **context):
    # Cache template code only, not rendered pages or learner information.
    return render_template(_compiled_template(source), **context)

def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        defaults = {
            'school_name': 'SEESA HIGH SCHOOL',
            'school_postal_address': '',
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

def make_lin(ple_year, ple_index):
    index = str(ple_index or '').strip()
    if not re.fullmatch(r'[0-9]{6}/[0-9]{3}', index):
        raise ValueError('PLE index number must have the format 004464/008.')
    raw_year = str(ple_year or '').strip()
    if not re.fullmatch(r'[0-9]{4}', raw_year):
        raise ValueError('Enter the four-digit year when the learner sat PLE.')
    year = int(raw_year)
    if not 1989 <= year <= min(2088, date.today().year):
        raise ValueError('PLE year is outside the supported range or is in the future.')
    return f'{year - 1989:02d}' + index.replace('/', '')


def lin_init():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        cols = {r['name'] for r in c.execute('PRAGMA table_info(learners)')}
        for name, typ in [('ple_index_no','TEXT'), ('ple_year','INTEGER'), ('lin','TEXT')]:
            if name not in cols:
                c.execute(f'ALTER TABLE learners ADD COLUMN {name} {typ}')
        # LIN identifies the person; each academic year has an independent learner row.
        c.execute('DROP TRIGGER IF EXISTS learner_lin_insert')
        c.execute('DROP TRIGGER IF EXISTS learner_lin_update')
        c.execute('DROP INDEX IF EXISTS idx_learners_lin')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_learners_lin_year ON learners(lin, COALESCE(year,-1)) WHERE lin IS NOT NULL')
        c.execute('DROP TABLE IF EXISTS learner_identity')
        c.execute("""CREATE TABLE IF NOT EXISTS annual_promotion_log (
            source_id INTEGER NOT NULL, source_year INTEGER NOT NULL,
            target_year INTEGER NOT NULL, target_class TEXT NOT NULL,
            result TEXT NOT NULL, target_id INTEGER NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(source_id,source_year))""")


def ple_identity(c, year, index, lid=None, academic_year=None):
    lin = make_lin(year,index)
    if academic_year is None and lid is not None:
        academic_year = c.execute('SELECT year FROM learners WHERE id=?',(lid,)).fetchone()[0]
    other = c.execute('SELECT id FROM learners WHERE lin=? AND year IS ?',(lin,academic_year)).fetchone()
    if other and other[0] != lid:
        raise ValueError('This LIN is already registered in this academic year. Edit the existing learner instead.')
    return (str(index).strip(),int(str(year).strip()),lin)


PLE_PANEL = r"""<div id="ple-fields" class="grid" style="margin-top:12px"><div><label>PLE index number *</label><input name="ple_index_no" placeholder="004464/008" pattern="[0-9]{6}/[0-9]{3}" value="{{r.ple_index_no or '' if r is defined else ''}}"></div><div><label>Year sat PLE *</label><input name="ple_year" type="number" min="1989" max="{{ple_max_year}}" placeholder="2022" value="{{r.ple_year or '' if r is defined else ''}}"></div><div><label>LIN (automatically generated)</label><input id="lin-preview" readonly aria-readonly="true" value="{{r.lin or '' if r is defined else ''}}"><small>Unique learner identification number</small></div></div>
<script>(function(){const panel=document.getElementById('ple-fields'), f=panel.closest('form'), level=f.elements.level, idx=f.elements.ple_index_no, yr=f.elements.ple_year, out=document.getElementById('lin-preview'), old=f.elements.index_no; function refresh(){const o=level.value==='O-Level';panel.hidden=!o;panel.style.display=o?'grid':'none';idx.required=o;yr.required=o;idx.disabled=!o;yr.disabled=!o;if(old){old.closest('div').hidden=o;old.disabled=o;}const y=Number(yr.value);out.value=/^[0-9]{6}\/[0-9]{3}$/.test(idx.value.trim())&&/^[0-9]{4}$/.test(yr.value)&&y>=1989&&y<=Number(yr.max)?String(y-1989).padStart(2,'0')+idx.value.trim().replace('/',''):'';}level.addEventListener('change',refresh);idx.addEventListener('input',refresh);yr.addEventListener('input',refresh);refresh();})();</script>"""

def academic_init():
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS academic_options(kind TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(kind,name))")
        if not c.execute("SELECT 1 FROM settings WHERE key='academic_setup_initialized'").fetchone():
            for kind, names in [('class', ['S.1','S.2','S.3','S.4','S.5','S.6']), ('set',['MID TERM','END OF TERM']), ('type',['INTERNAL','EXTERNAL'])]:
                c.executemany('INSERT OR IGNORE INTO academic_options VALUES(?,?)', [(kind,n) for n in names])
            c.execute("INSERT OR IGNORE INTO academic_options SELECT 'class',class_name FROM learners WHERE trim(class_name)<>''")
            c.execute("INSERT OR IGNORE INTO academic_options SELECT 'class',class_name FROM assessments WHERE trim(class_name)<>''")
            c.execute("INSERT OR IGNORE INTO academic_options SELECT 'set',assessment FROM assessments WHERE trim(assessment)<>''")
            c.execute("INSERT INTO settings VALUES('academic_setup_initialized','1')")
        c.execute("CREATE TABLE IF NOT EXISTS academic_set_types(set_name TEXT PRIMARY KEY, type_name TEXT NOT NULL)")

LEVEL_CLASSES = {'O-Level': ('S.1','S.2','S.3','S.4'), 'A-Level': ('S.5','S.6')}

def classes_for_level(level):
    return list(LEVEL_CLASSES.get(level, ()))

def selected_class(level, value=None, strict=False):
    allowed = classes_for_level(level)
    if value in allowed:
        return value
    if strict or not allowed:
        abort(400, description='Select a valid class for the selected level.')
    return allowed[0]

def academic_options(kind):
    with db() as c:
        return [r[0] for r in c.execute('SELECT name FROM academic_options WHERE kind=? ORDER BY name',(kind,))]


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
    if total is None or total == '' or not n or n <= 0: return ''
    a = total / n
    if a >= 4.5: return 'Exceptional performance. Keep up the excellent work.'
    if a >= 3.5: return 'Very good performance. Continue working hard to achieve even better results.'
    if a >= 2.5: return 'Satisfactory performance. Put in more effort to improve your achievement.'
    if a >= 1.5: return 'Basic performance. More effort and consistent study are needed.'
    return 'Elementary performance. You need to work harder and seek guidance from your teachers.'
def get_head_teacher_comment(total, n):
    if total is None or total == '' or not n or n <= 0: return ''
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
    combo=(learner['combination'] or '').strip().upper()
    equivalents={combo}
    if learner['level']=='A-Level':
        from itertools import permutations
        match=re.fullmatch(r'([A-Z]{3})(/.*)?',combo)
        if match:
            equivalents.update(''.join(p)+(match.group(2) or '') for p in permutations(match.group(1)))
    placeholders=','.join('?' for _ in equivalents)
    with db() as c:
        rules = c.execute(f"""SELECT * FROM grade_rules WHERE level=? AND min_mark<=? AND (subject='' OR UPPER(subject)=?) AND (combination='' OR UPPER(combination) IN ({placeholders})) ORDER BY (subject<>'') DESC,(combination<>'') DESC,(UPPER(combination)=?) DESC,priority DESC,min_mark DESC LIMIT 1""", (learner['level'], mark, subject.strip().upper(), *sorted(equivalents), combo)).fetchall()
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

# Comment points are intentionally separate from the printed UACE total points.
A_COMMENT_POINTS = {'A': 5, 'B': 4, 'C': 3, 'D': 2, 'E': 1, 'F': 0}


def _a_comment_grade(learner, subject, paper_totals):
    """Use the same grading path as the A-Level report, without altering marks."""
    grade, _, _ = uneb_result(subject, paper_totals)
    if not grade and paper_totals:
        grade, _, _ = grade_for(learner, subject, sum(paper_totals) / len(paper_totals))
    return str(grade or '').strip().upper()


def _a_comment_focus(learner, rows):
    """Return short, evidence-based paper targets, worst performance first."""
    targets = []
    for row in rows:
        grade = str(row.get('grade') or '').strip().upper()
        if not row.get('offered') or grade not in ('D', 'E', 'F'):
            continue
        details = row.get('details') or []
        if not details:
            continue
        subject = row.get('grading_subject') or row['subject']
        label = row['subject']
        # A missing MID/END component is not evidence of weak academic ability.
        incomplete = [i + 1 for i, (_, mid, end, total) in enumerate(details)
                      if mid is None or end is None or total is None]
        if incomplete:
            papers = '/'.join(str(i) for i in incomplete)
            targets.append((0, 0, label, f'{label} P{papers} (incomplete marks)', 'missing'))
            continue
        totals = [float(d[3]) for d in details]
        worst = min(totals)
        best = max(totals)
        indices = [i for i, v in enumerate(totals) if v == worst]
        rank = {'F': 0, 'E': 1, 'D': 2, 'C': 3, 'B': 4, 'A': 5, 'O': 1}
        improved = list(totals)
        for i in indices:
            improved[i] = best
        higher = (len(totals) > 1 and best > worst and
                  rank.get(_a_comment_grade(learner, subject, improved), -1) > rank.get(grade, -1))
        # If no better grade is demonstrated, identify weak scores without claiming causation.
        papers = '/'.join(str(i + 1) for i in indices)
        mark = f'{worst:.1f}'.rstrip('0').rstrip('.')
        target = f'{label} P{papers} ({mark}%)'
        targets.append((1 if higher else 2, worst, label, target, 'imbalance' if higher else 'weak'))
    return sorted(targets, key=lambda t: t[:3])


def a_level_auto_comments(learner, rows):
    # The VBA modules define A-E only. Count graded principal subjects, treating
    # a principal F as zero; do not mix subsidiary O/F with the A-E scale.
    points = [A_COMMENT_POINTS[g] for r in rows
              if r.get('offered') and r.get('subject_type') == 'principal'
              and (g := str(r.get('grade') or '').strip().upper()) in A_COMMENT_POINTS]
    if not points:
        return '', ''
    teacher = get_class_teacher_comment(sum(points), len(points))
    head = get_head_teacher_comment(sum(points), len(points))
    focus = _a_comment_focus(learner, rows)
    if focus:
        # Limit the additional text to the most urgent targets so it fits the fixed report boxes.
        first = focus[0]
        teacher += (' Complete ' if first[4] == 'missing' else ' Improve ') + first[3] + '.'
        balanced = [t[3] for t in focus if t[4] == 'imbalance']
        missing = [t[3] for t in focus if t[4] == 'missing']
        weak = [t[3] for t in focus if t[4] == 'weak']
        # The head teacher addresses grade-limiting imbalances first, then other needs.
        if balanced:
            head += ' Balance papers: ' + '; '.join(balanced[:2]) + '.'
        elif missing:
            head += ' Complete assessment records: ' + '; '.join(missing[:2]) + '.'
        elif weak:
            head += ' Prioritise revision in ' + '; '.join(weak[:2]) + '.'
    return teacher, head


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

def teacher_initials_for(c, level, class_name, year, term=None):
    """One assignment per subject, class and year, shared across all terms.

    Keep historical term records intact. Where no annual assignment exists,
    use the latest stored term for that class/year; annual blanks override
    all old values. Legacy A-Level defaults remain available as before.
    """
    result = {}
    if level == 'A-Level':
        for row in c.execute("SELECT s.id, t.initials FROM subjects s JOIN teachers5_t2 t ON lower(trim(s.name))=lower(trim(t.subject_name)) WHERE s.level=?", (level,)):
            result[row['id']] = (row['initials'] or '').strip().upper()
    scoped = c.execute("SELECT t.subject_id,t.class_name,t.term,t.initials FROM o_report_initials t JOIN subjects s ON s.id=t.subject_id WHERE s.level=? AND t.year=? AND t.term IN ('TERM 1','TERM 2','TERM 3','ALL TERMS') ORDER BY t.class_name", (level,year)).fetchall()
    # Apply older terms first and annual values last. Within each period,
    # exact class spelling takes precedence over punctuation variants.
    for period in ('TERM 1','TERM 2','TERM 3','ALL TERMS'):
        for row in scoped:
            if row['term'] == period and row['class_name'] != class_name and o_key(row['class_name']) == o_key(class_name):
                result[row['subject_id']] = (row['initials'] or '').strip().upper()
        for row in scoped:
            if row['term'] == period and row['class_name'] == class_name:
                result[row['subject_id']] = (row['initials'] or '').strip().upper()
    return result


def a_level_offered_subject_ids(learner, subjects, chosen_ids):
    """Use registered subjects first; decode legacy combination-only records safely."""
    names = {s['id']: o_key(s['name']) for s in subjects}
    gp = {sid for sid, name in names.items() if name in ('gp','generalpaper')}
    registered = set(chosen_ids) & names.keys()
    if registered - gp:
        return registered | gp
    offered = registered | gp
    principal, _, subsidiary = str(learner['combination'] or '').upper().partition('/')
    letters = re.sub(r'[^A-Z]', '', principal)
    aliases = {
        'B': ('biology',), 'C': ('chemistry',), 'M': ('mathematics','maths','mathematicsprincipal'),
        'P': ('physics',), 'H': ('history',), 'G': ('geography',),
        'D': ('christianreligiouseducation','cre','divinity'),
        'I': ('islamicreligiouseducation','ire'), 'L': ('literatureinenglish','literature','luganda'),
        'A': ('agriculture','agriculturalscience','fineart','art'),
        'E': ('economics','entrepreneurship'), 'F': ('fineart','art','foodandnutrition','foodnutrition','foodsandnutrition','foodsnutrition'),
        'U': ('luganda',), 'T': ('entrepreneurship',),
    }
    # Do not guess ambiguous elective letters. The explicit subject selection
    # is authoritative, even if the combination text has not been updated.
    if len(letters) == 3 and all(ch in aliases for ch in letters):
        for ch in letters:
            candidates = {sid for sid, name in names.items() if name in aliases[ch]}
            if len(candidates) == 1:
                offered.update(candidates)
    else:
        # Also accept full subject names separated by commas or plus signs.
        for part in re.split(r'[,;+]', principal):
            key = o_key(part)
            offered.update(sid for sid, name in names.items() if key and key == name)
    subkey = o_key(subsidiary)
    subaliases = ('submath','submaths','submathematics','subsidiarymath','subsidiarymathematics','subsidiarymaths') if subkey in ('submath','submaths','submathematics','subsidiarymath','subsidiarymathematics','subsidiarymaths') else ('subict','subsidiaryict','ict') if subkey in ('subict','subsidiaryict','ict') else ()
    candidates = {sid for sid, name in names.items() if name in subaliases}
    if len(candidates) == 1:
        offered.update(candidates)
    return offered


def report_data(lid, year, term, assessment):
    with db() as c:
        l = c.execute('SELECT * FROM learners WHERE id=? AND active=1 AND year=?', (lid,year)).fetchone()
        if not l: return None
        subs = c.execute('SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name', (l['level'],)).fetchall()
        chosen_rows = c.execute('SELECT subject_id,subject_type FROM learner_subjects WHERE learner_id=?', (lid,)).fetchall()
        subject_types = {r['subject_id']: r['subject_type'] for r in chosen_rows}
        selected_ids = {r['subject_id'] for r in chosen_rows} if chosen_rows else None
        if l['level'] == 'A-Level':
            selected_ids = a_level_offered_subject_ids(l, subs, selected_ids or set())
        elif o_junior(l['class_name']):
            selected_ids = (selected_ids or set()) | {sub['id'] for sub in subs if o_group(sub['name']) in O_CORE}
        all_active_subs=list(subs)
        display_names = {}
        stream = (l['stream'] or '').strip().casefold()
        if l['level'] == 'A-Level' and stream == 'arts':
            subs, display_names = _filter_stream_subjects(subs, ARTS_REPORT_SUBJECTS, None)
        elif l['level'] == 'A-Level' and stream in ('science', 'sciences'):
            subs, display_names = _filter_stream_subjects(subs, SCIENCE_REPORT_SUBJECTS, None)
        elif selected_ids is not None:
            subs = [s for s in subs if s['id'] in selected_ids]

        if l['level']=='A-Level' and selected_ids:
            included={x['id'] for x in subs}
            subs += [x for x in all_active_subs if x['id'] in selected_ids and x['id'] not in included]
        rows = []
        assigned_initials = teacher_initials_for(c, l['level'], l['class_name'], year, term)
        assessment_ids = {r['assessment']: r['id'] for r in c.execute('SELECT id,assessment FROM assessments WHERE level=? AND class_name=? AND year=? AND term=?', (l['level'],l['class_name'],year,term))}
        relevant_sets = ('MID TERM','END OF TERM') if l['level']=='A-Level' else (assessment,)
        wanted_ids = [assessment_ids[a] for a in relevant_sets if a in assessment_ids]
        marks_by_key = {(r['assessment_id'],r['subject_id']): r for r in c.execute('SELECT * FROM marks WHERE learner_id=? AND assessment_id IN ('+','.join('?' for _ in wanted_ids)+')',(lid,*wanted_ids))} if wanted_ids else {}
        for s in subs:
            details = []
            offered = selected_ids is None or s['id'] in selected_ids
            if not offered:
                count = max(1, min(3, int(s['paper_count'] or 1)))
                details = [((s['code'] or '') + (f'/{i}' if count > 1 else ''), None, None, None) for i in range(1, count + 1)] if l['level'] == 'A-Level' else []
                rows.append({'subject': display_names.get(s['id'], s['name']), 'values': [], 'total': None, 'grade': '', 'description': '', 'points': None, 'details': details, 'initials': ''})
                continue
            if l['level'] == 'A-Level':
                mid = None
                end = None
                for comp in ('MID TERM', 'END OF TERM'):
                    mr = marks_by_key.get((assessment_ids.get(comp),s['id']))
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
                mr = marks_by_key.get((assessment_ids.get(assessment),s['id']))
                vals = [mr[f'paper{i}'] for i in range(1, effective_paper_count(l['level'],l['class_name'],s) + 1) if mr and mr[f'paper{i}'] is not None]
                total = sum(vals) / len(vals) if vals else None
                details = []
                g, d, p = grade_for(l, s['name'], total)
            if total is None:
                d = 'Missed Assessment'
            initials = assigned_initials.get(s['id'], '')
            row = {'subject': display_names.get(s['id'], s['name']), 'values': vals, 'total': total, 'grade': g, 'description': d, 'points': p, 'details': details, 'initials': initials}
            if l['level'] == 'A-Level':
                key = o_key(s['name'])
                row.update(offered=True, grading_subject=s['name'], subject_type=subject_types.get(s['id'], 'subsidiary' if key in A_GP_KEYS | A_MATH_KEYS | A_ICT_KEYS else 'principal'))
            rows.append(row)
        aid = assessment_ids.get(assessment)
        comment = c.execute('SELECT * FROM comments WHERE learner_id=? AND assessment_id=?', (lid, aid)).fetchone() if aid else None
        total_points = get_total_points(*(r['grade'] for r in rows))
        conduct = (comment['conduct'] or '') if comment else ''
        teacher = (comment['teacher_comment'] or comment['class_teacher'] or '') if comment else ''
        head = comment['head_comment'] if comment else ''
        if l['level'] == 'A-Level':
            teacher, head = a_level_auto_comments(l, rows)
        extra = c.execute('SELECT project_work, fees_balance FROM o_report_details WHERE learner_id=? AND year=? AND term=? AND assessment=?',(lid,year,term,assessment)).fetchone()
        return l, rows, {'teacher_comment': teacher, 'head_comment': head, 'conduct': conduct_label(conduct), 'total_points': total_points, 'project_work': extra['project_work'] if extra else '', 'fees_balance': extra['fees_balance'] if extra else ''}

LOGIN = '''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>SEESA Login</title><style>*{box-sizing:border-box}body{margin:0;font-family:Arial;background:linear-gradient(135deg,#112e50,#246a9e);min-height:100vh;display:grid;place-items:center;color:#182b45}.panel{background:white;padding:38px;border-radius:16px;width:min(420px,92vw);box-shadow:0 20px 60px #001a3b55}.brand{font-size:28px;font-weight:800;color:#15385f}.muted{color:#64748b}label{display:block;margin:18px 0 6px}input{width:100%;padding:13px;border:1px solid #ccd6e2;border-radius:8px;font-size:16px}button,.btn{background:#1769aa;color:white;border:0;border-radius:8px;padding:12px 17px;cursor:pointer;text-decoration:none;display:inline-block}.full{width:100%;margin-top:22px}.msg{background:#fff0e8;padding:10px;border-radius:8px;margin:12px 0}.link{color:#1769aa;text-decoration:none;font-size:13px}</style></head><body><form class="panel" method="post"><div class="brand">SEESA</div><p class="muted">REPORT CARD MANAGER</p><h2>Sign in to your school</h2>{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="msg">{{m}}</div>{% endfor %}{% endwith %}<label>Username</label><input name="username" required autofocus><label>Password</label><input type="password" name="password" required><button class="full">Sign in</button><p style="margin-top:14px"><a class="link" href="{{url_for('reset_credentials')}}">Forgot username or password?</a></p><p class="muted" style="font-size:12px">Secure school management portal</p></form></body></html>'''

RESET_PAGE = '''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Reset Credentials | SEESA</title><style>*{box-sizing:border-box}body{margin:0;font-family:Arial;background:linear-gradient(135deg,#112e50,#246a9e);min-height:100vh;display:grid;place-items:center;color:#182b45}.panel{background:white;padding:38px;border-radius:16px;width:min(440px,92vw);box-shadow:0 20px 60px #001a3b55}.brand{font-size:28px;font-weight:800;color:#15385f}.muted{color:#64748b}label{display:block;margin:14px 0 6px}input{width:100%;padding:12px;border:1px solid #ccd6e2;border-radius:8px;font-size:15px}button{background:#1769aa;color:white;border:0;border-radius:8px;padding:12px 17px;cursor:pointer;width:100%;margin-top:20px;font-size:15px}.msg{background:#fff0e8;padding:10px;border-radius:8px;margin:12px 0}.link{color:#1769aa;text-decoration:none;font-size:13px}</style></head><body><form class="panel" method="post"><div class="brand">SEESA</div><p class="muted">ACCOUNT RECOVERY</p><h2>Reset username &amp; password</h2>{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="msg">{{m}}</div>{% endfor %}{% endwith %}<label>Master Recovery Key</label><input type="password" name="reset_key" placeholder="RESET_KEY or SECRET_KEY from environment" required autofocus><label>New Username</label><input name="new_username" value="{{current_user}}" required><label>New Password</label><input type="password" name="new_password" minlength="6" required><label>Confirm New Password</label><input type="password" name="confirm_password" minlength="6" required><button>Reset Username &amp; Password</button><p style="margin-top:14px"><a class="link" href="{{url_for('login')}}">Back to sign in</a></p></form></body></html>'''

LAYOUT = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=1024"><title>{{title}} | SEESA</title>
<style>
:root{--navy:#112e50;--navy-deep:#0f2847;--blue:#246a9e;--red:#b60000;--canvas:#f3f5f9;--header:#dce4f1;--ink:#25384a;--line:#e4e9ef;--bar-height:64px;--school-height:62px;--sidebar:clamp(224px,25vw,270px)}
*{box-sizing:border-box}html,body{margin:0;min-height:100%;font-family:Arial,Helvetica,sans-serif;color:var(--ink);background:var(--canvas)}body{font-size:14px;min-width:960px}a{color:#17649a}a:hover{text-decoration:underline}button,input,select,textarea{font:inherit}a:focus-visible,button:focus-visible,summary:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid #378fcd;outline-offset:2px}
.app-head{position:sticky;top:0;z-index:30}.app-bar{height:var(--bar-height);background:var(--red);color:#fff;display:flex;align-items:center;justify-content:space-between;padding:0 26px}.app-bar strong{font-size:25px;letter-spacing:.2px}.account-menu{position:relative}.account-menu summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:13px;padding:10px;color:white;font-size:13px}.account-menu summary::-webkit-details-marker{display:none}.account-menu .dots{font-size:26px;line-height:1}.account-menu .menu-box{position:absolute;right:0;top:100%;width:210px;padding:12px;background:white;color:var(--ink);border:1px solid var(--line);border-radius:6px;box-shadow:0 8px 20px #112e5025}.menu-box a{display:block;padding:10px 8px;text-decoration:none}.menu-box a:hover{background:#edf3f9}.school-bar{height:var(--school-height);display:flex;align-items:center;gap:22px;background:var(--header);padding:8px 28px;box-shadow:0 2px 5px #152f5010}.school-logo{display:block;width:52px;height:46px;object-fit:contain}.school-title{font-size:13px;font-weight:800;text-transform:uppercase;letter-spacing:.2px}.school-bar .school-caption{margin-left:auto;color:#536779;font-size:12px}
.shell{display:grid;grid-template-columns:var(--sidebar) minmax(0,1fr);min-height:calc(100vh - var(--bar-height) - var(--school-height))}.side{background:var(--navy);color:#fff;position:sticky;top:calc(var(--bar-height) + var(--school-height));height:calc(100vh - var(--bar-height) - var(--school-height));overflow-y:auto;overscroll-behavior:contain;padding:16px 12px 20px;scrollbar-width:thin;scrollbar-color:#527a9e var(--navy);box-shadow:3px 0 10px #102b4e0d}.side-label{color:#9ebad5;font-size:11px;font-weight:700;letter-spacing:1.2px;padding:0 13px 15px}.side a{display:flex;align-items:center;gap:13px;color:#f5f9ff;padding:13px 12px;min-height:45px;font-weight:700;text-transform:uppercase;font-size:12px;line-height:1.4;text-decoration:none;border-radius:7px;margin:3px 0;border-left:3px solid transparent}.side a:hover{background:#1d4973}.side a.active{background:#246598;border-left-color:#74c9f8;box-shadow:0 2px 7px #081f3b30}.side a .nav-icon{width:17px;height:17px;flex:0 0 17px;color:#c6daef}.nav-divider{height:1px;background:#ffffff18;margin:15px 7px 8px}
.main{min-width:0;padding:24px 22px 36px;max-width:1700px;width:100%;margin:0 auto}h1{margin:0 0 19px;font-size:24px;line-height:1.3;font-weight:750;text-transform:uppercase;color:#243b4b}h2{font-size:20px;line-height:1.3}h3{font-size:16px;margin:0 0 12px;color:#243b4b}h4{font-size:14px}.muted{color:#647582}.small{font-size:12px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:16px 0}.card,.panel{background:#fff;border:1px solid var(--line);border-radius:7px;padding:19px;margin-bottom:16px;box-shadow:0 1px 4px #162e4806;min-width:0}.card{border-top:3px solid #246598}.num{font-size:28px;font-weight:800;color:#193e61;margin-top:9px}.panel p{line-height:1.5}.panel form+form{margin-top:10px}.tablewrap{overflow:auto;max-width:100%;scrollbar-width:thin;border-radius:3px}table{width:100%;border-collapse:collapse;background:white}th,td{text-align:left;padding:10px 9px;border-bottom:1px solid #e5e9ee;font-size:13px;line-height:1.35;vertical-align:middle}th{background:#e8eef5;color:#294153;font-weight:700}tbody tr:hover td{background:#f5f9fc}.report-table th,.report-table td{border:1px solid #000000}.report-table th{background:#000;color:#fff;font-weight:bold}input,select,textarea{padding:9px 10px;border:1px solid #cbd6e2;border-radius:5px;font:inherit;max-width:100%;width:100%;color:#20364a;background:#fff}input[readonly]{background:#eef2f6;color:#40566a;cursor:default}input[type=checkbox],input[type=radio]{width:auto;accent-color:var(--blue)}input[type=file]{padding:8px;margin:6px 0 10px}textarea{min-height:80px}label{font-size:13px;color:#40566a;display:block;margin:8px 0 5px;font-weight:600}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:10px 13px}.grid>*{min-width:0}.btn,button{background:#246598;color:#fff;border:0;padding:9px 13px;border-radius:5px;text-decoration:none;cursor:pointer;display:inline-block;font:inherit;font-weight:600;line-height:1.3}.btn:hover,button:hover{background:#194f7d;text-decoration:none}.btn.secondary,button.secondary{background:#e7eef5;color:#29415e}.btn.danger{background:#b93838}.actions{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}.flash{padding:12px;background:#e8f5ed;border:1px solid #c7e4d2;border-radius:6px;margin-bottom:12px}.right{float:right}.inline{display:inline}.checkboxes{display:flex;gap:14px;flex-wrap:wrap}.checkboxes label,label.checkboxes{display:flex;align-items:center;gap:6px}.checkboxes input{width:auto}
@media(min-width:1440px){.main{padding:28px 30px}.side a{font-size:13px}}@media(max-width:1100px){.main{padding:19px 18px}.side a{padding:12px 10px}.panel{padding:16px}.school-bar{padding-left:25px}}@media print{body{min-width:0;background:#fff}.app-head,.side,.actions,.btn,button{display:none!important}.shell{display:block}.main{padding:0;width:100%;max-width:none}.panel{box-shadow:none;border:0}.tablewrap{overflow:visible}}
/* Pull-to-refresh uses the school strip so the rest of the layout stays still. */
html,body{overscroll-behavior-y:none}
#seesa-refresh-strip{position:absolute;top:var(--bar-height);left:0;right:0;height:var(--school-height);background:#fff;color:var(--red);z-index:3;display:flex;flex-direction:column;justify-content:center;align-items:center;gap:5px;padding:7px 3.6%;box-shadow:0 2px 3px #152f5020;font-weight:700;font-size:19px;text-align:center}
#seesa-refresh-strip[hidden]{display:none}
#seesa-refresh-track{width:100%;height:7px;background:#d6d6d6;overflow:hidden}
#seesa-refresh-fill{width:0;height:100%;background:var(--red);transition:width .15s ease-out}
#seesa-refresh-action{display:block;width:100%;background:transparent;color:#17649a;text-align:left;font-weight:normal;padding:10px 8px;border-radius:0}
#seesa-refresh-action:hover{background:#edf3f9;color:#17649a}
@media(prefers-reduced-motion:reduce){ #seesa-refresh-fill{transition:none}}
@media print{ #seesa-refresh-strip{display:none!important}}
</style></head><body>
<header class="app-head"><div class="app-bar"><strong>SEESA</strong><details class="account-menu"><summary><span>{{session.get('username')}}</span><span class="dots" aria-label="Account menu">⋮</span></summary><div class="menu-box"><button type="button" id="seesa-refresh-action">Refresh</button><a href="{{url_for('settings')}}">Settings / Import</a><a href="{{url_for('logout')}}">Log out</a></div></details></div><div class="school-bar"><img class="school-logo" src="{{url_for('report_badge')}}" alt="School badge"><div class="school-title">{{school_name}} REPORTS SYSTEM</div><span class="school-caption"><a href="{{url_for('dashboard')}}" title="Change academic year on dashboard" style="white-space:nowrap;font-weight:bold">Academic year: {{active_year}}</a></span></div><div id="seesa-refresh-strip" hidden><span id="seesa-refresh-label" role="status" aria-live="polite">Pull down to refresh</span><div id="seesa-refresh-track" role="progressbar" aria-label="Refresh progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div id="seesa-refresh-fill"></div></div></div></header>
<script>(function(){
'use strict';
// Remove the one-use navigation marker before page scripts or forms read the URL.
const u=new URL(location.href);if(u.searchParams.get('_seesa_refresh')==='1'){
 u.searchParams.delete('_seesa_refresh');history.replaceState(history.state,'',u.href);
 window.seesaRefreshArrival=true;
 const strip=document.getElementById('seesa-refresh-strip');strip.hidden=false;
 document.getElementById('seesa-refresh-label').textContent='Refreshing... 20%';
 document.getElementById('seesa-refresh-fill').style.width='20%';
 document.getElementById('seesa-refresh-track').setAttribute('aria-valuenow','20');
}
})();</script>
<div class="shell"><nav class="side" aria-label="Main menu"><div class="side-label">MAIN MENU</div>
{% for endpoint,label,icon,related in [
('dashboard','Dashboard','M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z','dashboard'),
('learners','Learners','M16 7a4 4 0 1 1 -8 0 4 4 0 0 1 8 0z M4 21v-3a8 8 0 0 1 16 0v3z','learners edit_learner learner_subjects'),
('academic_setup','Academic Setup','M4 4h16v16H4z M8 9h8 M8 14h8','academic_setup'),
('subjects','Subjects','M4 3h16v18H4z M8 7h8 M8 11h8 M8 15h6','subjects'),
('import_marks_excel','Import Marks','M12 16V3 M7 8l5-5 5 5 M4 16v5h16v-5','import_marks_excel'),
('marks','Marks Entry','M4 17l-1 5 5-1 12-12-4-4z M14 7l4 4','marks'),
('o_report_extras','Conduct / Fees / Project Work','M4 4h16v16H4z M8 9h8 M8 14h8','o_report_extras'),
('reports','Report Cards','M5 3h10l4 4v14H5z M15 3v5h4 M8 12h8 M8 16h8','reports report_preview'),
('teachers','Teacher Initials','M3 5h18v14H3z M7 9h10 M7 13h6 M9 19v2 M15 19v2','teachers o_teacher_initials'),
('settings','Settings / Import','M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M5 19l2-2 M17 7l2-2 M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0z','settings update_credentials import_grades') ] %}
<a class="{{'active' if request.endpoint in related.split() else ''}}" {% if request.endpoint in related.split() %}aria-current="page"{% endif %} href="{{url_for(endpoint)}}"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{{icon}}"/></svg><span>{{label}}</span></a>{% endfor %}
<div class="nav-divider"></div><a href="{{url_for('logout')}}"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M10 4H4v16h6 M10 12h11 M17 8l4 4-4 4"/></svg><span>Log out</span></a></nav>
<style>#seesa-progress{position:fixed;z-index:1000;right:14px;bottom:16px;width:min(350px,calc(100vw - 28px));background:#fff;color:#243b4b;border:1px solid #b9ccdf;border-radius:9px;padding:13px;box-shadow:0 4px 24px #112e5033;font:14px Arial,sans-serif}#seesa-progress[hidden]{display:none}#seesa-progress progress{width:100%;height:14px;accent-color:#246598}#seesa-progress .progress-head{display:flex;justify-content:space-between;gap:8px;font-weight:bold;margin-bottom:6px}@media print { #seesa-progress{display:none!important}}</style>
<div id="seesa-progress" hidden role="status" aria-live="polite"><div class="progress-head"><span id="seesa-progress-label">Processing</span><span id="seesa-progress-number">0%</span></div><progress id="seesa-progress-bar" max="100" value="0"></progress><small id="seesa-progress-note">Waiting for server</small></div>
<script>(function(){
'use strict';const box=document.getElementById('seesa-progress'),bar=document.getElementById('seesa-progress-bar'),num=document.getElementById('seesa-progress-number'),label=document.getElementById('seesa-progress-label'),note=document.getElementById('seesa-progress-note');
const originalFetch=window.fetch.bind(window), tasks=new Map();let hideTimer;
function id(){const a=new Uint8Array(16);crypto.getRandomValues(a);return Array.from(a,x=>x.toString(16).padStart(2,'0')).join('');}
function render(){clearTimeout(hideTimer);const t=Array.from(tasks.values()).at(-1);if(!t){hideTimer=setTimeout(()=>{if(!tasks.size)box.hidden=true;},1200);return;}box.hidden=false;label.textContent=t.label;bar.value=t.percent;num.textContent=t.percent+'%';note.textContent=t.message;}
function start(text){const token=id(),t={label:text,percent:0,message:'Waiting for server',started:Date.now(),timer:null};tasks.set(token,t);render();
 async function poll(){if(!tasks.has(token))return;try{const r=await originalFetch('/processing/'+token,{credentials:'same-origin',cache:'no-store'});if(r.ok){const j=await r.json();if(!tasks.has(token))return;t.percent=j.percent;t.message=j.message;render();if(j.state==='done'||j.state==='error'){finish(token,j.state==='done',j.message);return;}}}catch(e){}if(Date.now()-t.started>180000){finish(token,false,'Still waiting for the server. Check the page before retrying.');return;}if(tasks.has(token))t.timer=setTimeout(poll,700);}
 t.timer=setTimeout(poll,350);return token;}
function finish(token,ok,msg){const t=tasks.get(token);if(!t)return;clearTimeout(t.timer);if(ok)t.percent=100;t.message=msg||(ok?'Request completed':'Request failed');render();setTimeout(()=>{tasks.delete(token);render();},ok?650:4000);}
function internal(url){return url.origin===location.origin&&!url.pathname.startsWith('/processing/')&&!url.pathname.startsWith('/reports/download/')&&!url.pathname.endsWith('/badge.png');}
window.fetch=function(input,init){let u;try{u=new URL(input instanceof Request?input.url:input,location.href);}catch(e){return originalFetch(input,init);}if(!internal(u))return originalFetch(input,init);const token=start(u.pathname.endsWith('/preview-data')?'Preparing report preview':(init&&init.method==='POST'?'Saving changes':'Loading data'));const h=new Headers(init&&init.headers||(input instanceof Request?input.headers:undefined));h.set('X-SEESA-Progress',token);return originalFetch(input,Object.assign({},init,{headers:h})).then(r=>{finish(token,r.ok,r.ok?'Response received':'Request failed');return r;},e=>{if(e.name==='AbortError'){const t=tasks.get(token);if(t)clearTimeout(t.timer);tasks.delete(token);render();}else finish(token,false,'Connection interrupted');throw e;});};
function trackedUrl(url,text){const token=start(text);url.searchParams.set('_seesa_progress',token);return url;}
function follow(a){const u=new URL(a.href,location.href);if(!internal(u)||a.hasAttribute('data-no-progress')||a.target&&a.target!=='_self'||(u.hash&&u.pathname===location.pathname&&u.search===location.search))return false;location.assign(trackedUrl(u,/\\.pdf$|\\.csv$|\\/backup$|\\/template$/.test(u.pathname)?'Preparing download':'Loading page').href);return true;}
window.addEventListener('click',e=>{if(e.defaultPrevented||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;const a=e.target.closest('a[href]');if(a&&follow(a))e.preventDefault();});
// Also covers existing automatic-save navigation after unsaved edits are flushed.
window.seesaFollow=function(href){const a=document.createElement('a');a.href=href;if(!follow(a))location.assign(href);};
function trackForm(f,submitter){const u=new URL(submitter&&submitter.hasAttribute('formaction')?submitter.formAction:f.action||location.href,location.href);if(!internal(u))return;const method=(submitter&&submitter.hasAttribute('formmethod')?submitter.formMethod:f.method||'get').toLowerCase();const token=start(method==='post'?'Processing submitted data':'Loading data');if(method==='get'){let h=f.querySelector('input[data-progress-token]');if(!h){h=document.createElement('input');h.type='hidden';h.name='_seesa_progress';h.dataset.progressToken='1';f.append(h);}h.value=token;}else{u.searchParams.set('_seesa_progress',token);if(submitter&&submitter.hasAttribute('formaction'))submitter.formAction=u.href;else f.action=u.href;}}
window.addEventListener('submit',e=>{if(!e.defaultPrevented)trackForm(e.target,e.submitter);});
const nativeSubmit=HTMLFormElement.prototype.submit;HTMLFormElement.prototype.submit=function(){trackForm(this,null);return nativeSubmit.call(this);};
window.addEventListener('pageshow',()=>{const u=new URL(location.href);if(u.searchParams.has('_seesa_progress')){u.searchParams.delete('_seesa_progress');history.replaceState(history.state,'',u.href);} });
})();</script>
<main class="main" id="main-content">{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="flash" role="status">{{m}}</div>{% endfor %}{% endwith %}{{content|safe}}</main></div>
<script>document.addEventListener('click',function(e){var m=document.querySelector('.account-menu');if(m&&m.open&&!m.contains(e.target))m.open=false});document.addEventListener('keydown',function(e){if(e.key==='Escape'){var m=document.querySelector('.account-menu');if(m)m.open=false}});</script>
<script>
(function(){
'use strict';
const states=[], loads=[]; let navigation=false;
const delay=650, header={'X-SEESA-Autosave':'1','Accept':'application/json'};
function fields(f){return [...f.elements].filter(e=>e.name&&!e.disabled&&!['hidden','submit','button','reset','file'].includes(e.type)&&!e.readOnly);}
function valid(st){const f=st.f;if(!f.checkValidity())return false;
 if(f.elements.level&&f.elements.level.value==='O-Level'&&f.querySelector('#o-electives')&&(['s1','s2','senior1','senior2'].includes(String(f.elements.class_name.value).toLowerCase().replace(/[^a-z0-9]/g,''))?f.querySelectorAll('#o-electives input:checked').length<2:f.querySelectorAll('#o-electives input:checked').length!==2))return false;
 if((st.marker.dataset.principal||f.elements.a_registration_subjects)&& (f.querySelectorAll('[name=principal]:checked').length!==3||!f.elements.subsidiary.value||[...f.querySelectorAll('[name=principal]:checked')].some(x=>x.value===f.elements.subsidiary.value)))return false;
 if(st.mode==='create'&&f.elements.name&&!f.elements.name.value.trim())return false;
 if(f.elements.learner_name&&!f.elements.learner_name.value.trim())return false;
 return true;}
function status(st,msg,error=false){st.marker.textContent=msg;st.marker.style.color=error?'#b60000':'#536779';st.marker.setAttribute('role','status');}
function snapshot(st){const p=new URLSearchParams(new FormData(st.f));p.sort();return p.toString();}
function changed(st){return snapshot(st)!==st.baseline;}
function markDirty(st,e){if(st.mode==='marks'&&e.name.startsWith('m_'))st.dirty.add(e.name);st.failed=false;clearTimeout(st.timer);
 if(!changed(st)&&!st.pending){st.dirty.clear();status(st,'All changes saved');return;}
 status(st,valid(st)?'Unsaved changes — automatic saving':'Waiting for valid, complete details',!valid(st));
 if(st.mode!=='create')st.timer=setTimeout(()=>save(st),delay);
}
async function save(st){clearTimeout(st.timer);if(st.pending){await st.pending;return changed(st)&&!st.failed?save(st):!st.failed;}
 if(!changed(st))return true;
 if(!valid(st)){status(st,'Complete or correct the required details before leaving.',true);return false;}
 const sent=snapshot(st), data=new URLSearchParams(sent), mode=st.mode;
 if(mode==='marks'||st.marker.dataset.partial){const old=new URLSearchParams(st.baseline);for(const k of [...data.keys()])if(mode==='marks'?k.startsWith('m_')&&!st.dirty.has(k):fields(st.f).some(e=>e.name===k)&&data.get(k)===old.get(k))data.delete(k);}
 status(st,'Saving…');st.failed=false;
 st.pending=(async()=>{try{
   const r=await fetch(st.f.action||location.href,{method:'POST',body:data,headers:header,credentials:'same-origin',redirect:'error'});
   const j=await r.json();if(!r.ok||!j.ok)throw Error(j.message||'Save failed');
   st.baseline=sent;
   if(j.stream!==null&&j.stream!==undefined&&st.f.querySelector('[data-derived-stream]'))st.f.querySelector('[data-derived-stream]').value=j.stream||'Select principal subjects';
   if(mode==='marks'){for(const [k,v] of data)if(k.startsWith('m_')&&st.f.elements[k]&&st.f.elements[k].value===v)st.dirty.delete(k);}
   if(j.edit_url){st.f.action=j.edit_url;st.mode='edit';st.marker.dataset.auto='edit';const a=document.createElement('a');a.className='btn secondary';a.href=location.href;a.textContent='Register another learner';st.marker.after(a);}
   if(j.old){let h=st.f.elements.old;if(!h){const fresh=st.f.cloneNode(true);fresh.reset();fresh.elements.name.value='';if(fresh.elements.exam_type)fresh.elements.exam_type.selectedIndex=0;st.f.before(fresh);setup(fresh.querySelector('[data-auto]'));h=document.createElement('input');h.type='hidden';h.name='old';st.f.append(h);}h.value=j.old;const current=st.f.elements.name;if(current&&current.value===data.get('name'))current.value=j.old;st.mode='edit';st.marker.dataset.auto='edit';const baseline=new URLSearchParams(sent);baseline.set('old',j.old);baseline.set('name',j.old);baseline.sort();st.baseline=baseline.toString();
    // FormData field order differs when a new hidden input is appended.
    if(current&&current.value===j.old&&(!st.f.elements.exam_type||st.f.elements.exam_type.value===data.get('exam_type')))st.baseline=snapshot(st);
   }
   if(mode==='create'&&!j.edit_url&&!j.old){if(snapshot(st)===sent){st.f.reset();st.baseline=snapshot(st);}else{status(st,'Record added. Leave the form again to add the next record.');return true;}}
   status(st,'Saved automatically');
   if(mode==='create')st.refresh=true;
   return true;
 }catch(e){st.failed=true;status(st,'Not saved: '+e.message+' — edit again or leave the field to retry.',true);return false;}})();
 const ok=await st.pending;st.pending=null;
 if(ok&&changed(st)&&st.mode!=='create'){clearTimeout(st.timer);st.timer=setTimeout(()=>save(st),delay);}
 // Refresh visible lists without overwriting active edits or forcing a navigation.
 if(ok&&st.refresh){st.refresh=false;refreshLists();}
 return ok;
}
async function refreshLists(){try{const r=await fetch(location.href,{credentials:'same-origin'});if(!r.ok)return;const d=new DOMParser().parseFromString(await r.text(),'text/html');
 const old=[...document.querySelectorAll('section.panel .tablewrap')], fresh=[...d.querySelectorAll('section.panel .tablewrap')];
 if(old.length===fresh.length)old.forEach((x,i)=>{if(!x.querySelector('[data-auto],input:not([type=hidden]),select,textarea')&&!x.contains(document.activeElement))x.replaceWith(fresh[i]);});
 // Academic setup: the newly created item is already editable in its own form. A new blank entry form is available on revisit.
 }catch(e){/* persisted data is still available on the next automatic load */}}
async function flush(){for(let pass=0;pass<4;pass++){const active=states.filter(s=>s.pending||changed(s));if(!active.length)return true;
 for(const s of active){if(!await save(s)){if(!s.pending&&!valid(s)&&confirm('Leave without saving the incomplete or invalid entry?')){s.baseline=snapshot(s);s.dirty.clear();continue;}return false;}}}
 return !states.some(s=>s.pending||changed(s));}
async function go(fn){if(navigation)return;navigation=true;try{if(await flush())fn();else navigation=false;}catch(e){navigation=false;}}
window.seesaFlushBeforeRefresh=async function(){
 if(navigation)return false;navigation=true;
 try{return await flush();}finally{navigation=false;}
};
function setup(marker){const f=marker.closest('form');if(!f)return;const mode=marker.dataset.auto;
 if(mode==='load'){loads.push(f);marker.remove();let timer;const load=()=>{if(f.checkValidity())go(()=>HTMLFormElement.prototype.submit.call(f));};
 f.addEventListener('change',()=>{clearTimeout(timer);load();});f.addEventListener('input',e=>{if(e.target.name==='q'){clearTimeout(timer);timer=setTimeout(load,850);}});
 f.addEventListener('submit',e=>{e.preventDefault();load();});return;}
 const st={f,marker,mode,dirty:new Set(),baseline:'',pending:null,timer:null,failed:false};st.baseline=snapshot(st);states.push(st);
 status(st,mode==='create'?'Complete the details, then leave this form to add automatically.':'Changes save automatically.');
 f.addEventListener('input',e=>{if(fields(f).includes(e.target))markDirty(st,e.target);});
 f.addEventListener('change',e=>{if(fields(f).includes(e.target))markDirty(st,e.target);});
 f.addEventListener('focusout',()=>setTimeout(()=>{if(st.mode==='create'){if(!f.contains(document.activeElement)&&changed(st))save(st);}else if(changed(st)&&valid(st))save(st);},0));
 for(const el of fields(f).filter(el=>!f.contains(el))){el.addEventListener('input',()=>markDirty(st,el));el.addEventListener('change',()=>markDirty(st,el));el.addEventListener('focusout',()=>{if(changed(st)&&valid(st))save(st);});}
 f.addEventListener('submit',e=>{e.preventDefault();save(st);});
 if(mode==='create')f.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.tagName!=='TEXTAREA'){e.preventDefault();save(st);}});
}
for(const marker of document.querySelectorAll('[data-auto]'))setup(marker);
// Preserve explicit actions (deletion, import, credentials and downloads), but finish edits before navigating.
document.addEventListener('click',e=>{const a=e.target.closest('a[href]');if(!a||e.defaultPrevented||e.ctrlKey||e.metaKey||e.shiftKey||a.target==='_blank'||a.origin!==location.origin||a.hash&&a.pathname===location.pathname)return;
 if(!states.some(s=>s.pending||changed(s)))return;e.preventDefault();go(()=>window.seesaFollow?window.seesaFollow(a.href):location.assign(a.href));});
document.addEventListener('submit',e=>{const f=e.target;if(e.defaultPrevented||loads.includes(f)||states.some(s=>s.f===f)||!states.some(s=>s.pending||changed(s)))return;
 e.preventDefault();const submitter=e.submitter;go(()=>{if(submitter&&submitter.hasAttribute('formaction')){f.action=submitter.formAction;f.method=submitter.formMethod||f.method;}HTMLFormElement.prototype.submit.call(f);});});
window.addEventListener('beforeunload',e=>{if(states.some(s=>s.pending||changed(s))){e.preventDefault();e.returnValue='';}});
window.addEventListener('online',()=>states.forEach(s=>{if(s.mode!=='create'&&changed(s)&&valid(s))save(s);}));
})();
</script>
<script>
(function(){
'use strict';
const catalogue={'O-Level':['S.1','S.2','S.3','S.4'],'A-Level':['S.5','S.6']};
const sensitive=new Set(['username','new_username','school_email','email','reset_key','password','new_password','current_password','confirm_password']);
function editableText(el){return el && !el.hasAttribute('data-ugx') && (el.tagName==='TEXTAREA'||(el.tagName==='INPUT'&&['text','search','tel'].includes(el.type)))&&!el.readOnly&&!el.disabled&&!sensitive.has(el.name)&&!['username','email','current-password','new-password','one-time-code'].includes(el.autocomplete);}
function uppercase(el){if(!editableText(el))return;const old=el.value, next=old.toUpperCase();if(next===old)return;let start=el.selectionStart,end=el.selectionEnd,dir=el.selectionDirection;el.value=next;try{if(start!==null&&end!==null)el.setSelectionRange(old.slice(0,start).toUpperCase().length,old.slice(0,end).toUpperCase().length,dir||'none');}catch(e){}}
function refreshClass(form){const level=form.elements.namedItem('level');if(!level)return;const options=catalogue[level.value]||[];for(const sel of form.querySelectorAll('select[name="class_name"],select[name="class"]')){const previous=sel.value, blank=Array.from(sel.options).find(o=>o.value==='');const blankLabel=blank?blank.textContent:'';sel.replaceChildren();if(blankLabel||!options.length)sel.add(new Option(blankLabel||'Select class',''));for(const cls of options)sel.add(new Option(cls,cls));sel.value=options.includes(previous)?previous:(blankLabel||!options.length?'':options[0]);sel.disabled=!options.length;}}
// Input event runs before auto-save's bubbling handlers; composition is not interrupted.
document.addEventListener('input',e=>{if(!e.isComposing)uppercase(e.target);},true);
document.addEventListener('compositionend',e=>{if(editableText(e.target)){uppercase(e.target);e.target.dispatchEvent(new Event('input',{bubbles:true}));}},true);
document.addEventListener('change',e=>{uppercase(e.target);if(e.target.matches('select[name="level"]')&&e.target.form)refreshClass(e.target.form);},true);
document.addEventListener('submit',e=>{for(const el of e.target.elements||[])uppercase(el);},true);
})();
</script>
<script>
(function(){
'use strict';
const strip=document.getElementById('seesa-refresh-strip'), label=document.getElementById('seesa-refresh-label'), fill=document.getElementById('seesa-refresh-fill'), track=document.getElementById('seesa-refresh-track');
const threshold=64;let gesture=null,busy=false,hideTimer=null,navTimer=null;
function show(text,percent){clearTimeout(hideTimer);strip.hidden=false;label.textContent=text;fill.style.width=percent+'%';track.setAttribute('aria-valuenow',String(percent));}
function hide(){clearTimeout(hideTimer);strip.hidden=true;fill.style.width='0%';track.setAttribute('aria-valuenow','0');}
function stop(message){busy=false;show(message,0);hideTimer=setTimeout(hide,2400);}
function complete(){show('Refreshing... 100%',100);hideTimer=setTimeout(()=>{busy=false;hide();},450);}
if(window.seesaRefreshArrival){busy=true;if(document.readyState==='complete')complete();else window.addEventListener('load',complete,{once:true});}
async function refresh(){
 if(busy)return;busy=true;gesture=null;
 const menu=document.querySelector('.account-menu');if(menu)menu.open=false;
 show('Refreshing... 0%',0);
 try{
  if(navigator.onLine===false){stop('Offline — refresh not completed');return;}
  if(window.seesaFlushBeforeRefresh&&!await window.seesaFlushBeforeRefresh()){stop('Refresh cancelled — changes not saved');return;}
  // 20% is the completed save/preparation stage, not a simulated network percentage.
  show('Refreshing... 20%',20);
  const url=new URL(location.href);url.searchParams.delete('_seesa_progress');url.searchParams.set('_seesa_refresh','1');
  // Use a real GET navigation (never repeat a POST), preserving filters and current page.
  // The destination displays 100% only when its load event completes.
  navTimer=setTimeout(()=>{if(busy)stop('Refresh taking longer — check connection');},45000);
  location.replace(url.href);
 }catch(e){stop('Refresh failed — try again');}
}
function atTop(target){
 if(window.scrollY>2||document.documentElement.scrollTop>2||document.body.scrollTop>2)return false;
 for(let el=target;el&&el!==document.body;el=el.parentElement){
  const style=getComputedStyle(el);if(/auto|scroll|overlay/.test(style.overflowY)&&el.scrollHeight>el.clientHeight+2&&el.scrollTop>2)return false;
 }
 return true;
}
function scale(){return window.visualViewport?window.visualViewport.scale:1;}
function cancel(){if(gesture&&gesture.claimed&&!busy)hide();gesture=null;}
document.addEventListener('touchstart',e=>{
 if(busy||e.touches.length!==1){cancel();return;}
 const target=e.target;if(!target||!target.closest||target.closest('input,textarea,select,button,iframe,[contenteditable=true],.account-menu')||!atTop(target))return;
 if(window.visualViewport&&window.visualViewport.offsetTop>2)return;
 const t=e.touches[0];gesture={id:t.identifier,x:t.clientX,y:t.clientY,scale:scale(),claimed:false,distance:0,target:target};
},{passive:true});
document.addEventListener('touchmove',e=>{
 if(!gesture||busy)return;if(e.touches.length!==1||!atTop(gesture.target)){cancel();return;}
 const t=e.touches[0];if(t.identifier!==gesture.id){cancel();return;}
 const dx=(t.clientX-gesture.x)*gesture.scale,dy=(t.clientY-gesture.y)*gesture.scale;
 if(!gesture.claimed){if(Math.abs(dx)>10&&Math.abs(dx)>Math.abs(dy)||dy< -8){cancel();return;}if(dy<8)return;if(!e.cancelable){cancel();return;}gesture.claimed=true;}
 if(e.cancelable)e.preventDefault();gesture.distance=Math.max(0,dy);
 if(gesture.distance>=threshold)show('Release to refresh',100);else show('Pull down to refresh',Math.min(99,Math.round(gesture.distance/threshold*100)));
},{passive:false});
document.addEventListener('touchend',e=>{if(!gesture)return;const release=gesture.claimed&&gesture.distance>=threshold;cancel();if(release)refresh();},{passive:true});
document.addEventListener('touchcancel',cancel,{passive:true});
document.getElementById('seesa-refresh-action').addEventListener('click',refresh);
window.seesaRefresh=refresh;
window.addEventListener('pagehide',()=>{clearTimeout(navTimer);clearTimeout(hideTimer);});
window.addEventListener('pageshow',e=>{if(e.persisted){busy=false;gesture=null;hide();}});
})();
</script>
</body></html>
'''

ACADEMIC_YEARS = tuple(range(2026, 2051))

def selected_academic_year():
    try:
        year = int(session.get('academic_year', 0))
    except (TypeError, ValueError):
        year = 0
    if year not in ACADEMIC_YEARS:
        year = min(max(date.today().year, ACADEMIC_YEARS[0]), ACADEMIC_YEARS[-1])
    return year

@app.before_request
def start_processing_tracking():
    if not session.get('logged_in') or request.endpoint in ('processing_status','bulk_report_file','report_badge','health'): return
    token=request.headers.get('X-SEESA-Progress') or request.args.get('_seesa_progress')
    if _valid_progress_id(token):
        g.processing_token=token; g.processing_owner=str(session.get('username','admin')); g.processing_percent=0
        try:
            _cleanup_progress()
            _write_progress(token,g.processing_owner,0,'Processing request')
        except OSError: app.logger.warning('Progress storage unavailable',exc_info=True)

@app.after_request
def finish_processing_tracking(response):
    token=getattr(g,'processing_token',None)
    if token:
        ok=response.status_code<400
        try: _write_progress(token,g.processing_owner,100 if ok else getattr(g,'processing_percent',0),'Request completed' if ok else 'Request failed', 'done' if ok else 'error')
        except OSError: app.logger.warning('Progress storage unavailable',exc_info=True)
    return response

@app.before_request
def enforce_academic_year():
    # Dashboard, supplementary report filter and report search can change the session academic year.
    # Never redirect a stale write or download to another year's data.
    if not session.get('logged_in') or request.endpoint == 'dashboard':
        return
    filters = {'learners', 'marks', 'reports', 'teachers', 'o_teacher_initials', 'import_marks_excel', 'o_report_extras'}
    year_routes = filters | {'import_learners', 'edit_learner', 'learner_subjects', 'delete_learner', 'marks_import_template', 'report_preview', 'report_preview_data', 'learner_pdf', 'class_pdf', 'export_marks'}
    if request.endpoint not in year_routes:
        return
    if request.endpoint in ('o_report_extras', 'reports') and request.method == 'GET' and 'year' in request.args:
        requested_year = request.args.get('year', type=int)
        if requested_year not in ACADEMIC_YEARS: abort(400, description='Select a valid academic year.')
        session['academic_year'] = requested_year
    active_year = selected_academic_year()
    supplied = request.form.getlist('year') + request.args.getlist('year')
    if any(str(v).strip() != str(active_year) for v in supplied):
        if request.method == 'GET' and request.endpoint in filters:
            params = request.args.to_dict(flat=True)
            params['year'] = active_year
            return redirect(url_for(request.endpoint, **params))
        abort(409, description='Academic year has changed. Return to the dashboard or reopen this page before continuing.')
    lid = (request.view_args or {}).get('lid')
    if lid is not None:
        with db() as c:
            row = c.execute('SELECT year FROM learners WHERE id=?', (lid,)).fetchone()
        if row is None:
            abort(404)
        if row['year'] != active_year:
            abort(409, description='This learner belongs to a different academic year. Select that year on the dashboard first.')

@app.after_request
def academic_year_no_cache(response):
    if session.get('logged_in') and response.mimetype == 'text/html':
        response.headers['Cache-Control'] = 'no-store, private'
    return response

def page(title, body, **ctx):
    ctx.setdefault('active_year', selected_academic_year())
    if 'years' in ctx and request.endpoint not in ('dashboard','o_report_extras','reports','report_preview'):
        ctx['years'] = [selected_academic_year()]
    ctx.setdefault('academic_classes', classes_for_level(ctx.get('level') or (ctx['r']['level'] if 'r' in ctx and 'level' in ctx['r'].keys() else '')))
    ctx.setdefault('academic_sets', academic_options('set'))
    with db() as c:
        ctx.setdefault('academic_set_types', dict(c.execute('SELECT set_name,type_name FROM academic_set_types').fetchall()))
    content = render_template_string(body, **ctx)
    if request.endpoint not in ('dashboard','o_report_extras','reports','report_preview'):
        content = re.sub(r'<select\b([^>]*\bname=["\']year["\'][^>]*)>(.*?)</select>',
                         lambda m: '<select' + m.group(1) + ' style="background:#eef2f6" title="Change academic year on the dashboard">' + m.group(2) + '</select>',
                         content, flags=re.S)
    return render_template_string(LAYOUT, title=title, content=content, school_name=setting('school_name') or 'SEESA HIGH SCHOOL', active_year=selected_academic_year())

def login_required(fn):
    @wraps(fn)
    def inner(*a, **k):
        if not session.get('logged_in'):
            return redirect(url_for('login', next=request.path))
        return fn(*a, **k)
    return inner


@app.after_request
def autosave_ack(response):
    if request.method != 'POST' or request.headers.get('X-SEESA-Autosave') != '1':
        return response
    messages = get_flashed_messages()
    success = bool(messages) and all(m.startswith((
        'Academic setup saved.', 'Learner registered successfully.', 'Learner updated.',
        'Learner subject selections and combination saved.', 'Subject added.',
        'Marks saved successfully', 'Report details saved.', 'O-Level teacher initials saved.',
        'Teacher initials saved.', 'School details saved.'
    )) for m in messages) and response.status_code < 400
    result = jsonify(ok=success, message=' '.join(messages) or 'Not saved. Please check the entries or sign in again.',
                     edit_url=getattr(g,'autosave_edit_url',None), old=getattr(g,'autosave_old',None), stream=getattr(g,'autosave_stream',None))
    result.status_code = 200 if success else 422
    result.headers['Cache-Control'] = 'no-store'
    return result

@app.route('/academic-setup', methods=['GET','POST'])
@login_required
def academic_setup():
    kinds = {'class':'Classes','type':'Exam types','set':'Exam sets'}
    if request.method == 'POST':
        kind = request.form.get('kind','')
        name = ' '.join(request.form.get('name','').upper().split())
        old = request.form.get('old','')
        if kind=='class' and (name not in LEVEL_CLASSES['O-Level']+LEVEL_CLASSES['A-Level'] or (old and old!=name)):
            flash('Classes are fixed to S.1–S.6. Existing class records are preserved.')
            return redirect(url_for('academic_setup'))
        typ = request.form.get('exam_type','')
        if kind not in kinds or not name or len(name)>100:
            flash('Enter a valid name.'); return redirect(url_for('academic_setup'))
        try:
            with db() as c:
                if old and not c.execute('SELECT 1 FROM academic_options WHERE kind=? AND name=?',(kind,old)).fetchone():
                    raise ValueError('Original option not found.')
                if kind=='set' and old in ('MID TERM','END OF TERM') and old!=name:
                    raise ValueError('MID TERM and END OF TERM are reserved for the existing A-Level calculations.')
                if old!=name and c.execute('SELECT 1 FROM academic_options WHERE kind=? AND upper(name)=upper(?)',(kind,name)).fetchone():
                    raise ValueError('This name already exists.')
                if kind=='set' and typ and not c.execute("SELECT 1 FROM academic_options WHERE kind='type' AND name=?",(typ,)).fetchone():
                    raise ValueError('Choose a valid exam type.')
                if old and old!=name:
                    if kind=='class':
                        c.execute('UPDATE learners SET class_name=? WHERE class_name=?',(name,old))
                        c.execute('UPDATE assessments SET class_name=? WHERE class_name=?',(name,old))
                        c.execute('UPDATE o_report_initials SET class_name=? WHERE class_name=?',(name,old))
                    elif kind=='set':
                        c.execute('UPDATE assessments SET assessment=? WHERE assessment=?',(name,old))
                        c.execute('UPDATE academic_set_types SET set_name=? WHERE set_name=?',(name,old))
                    else:
                        c.execute('UPDATE academic_set_types SET type_name=? WHERE type_name=?',(name,old))
                    c.execute('UPDATE academic_options SET name=? WHERE kind=? AND name=?',(name,kind,old))
                elif not old:
                    c.execute('INSERT INTO academic_options VALUES(?,?)',(kind,name))
                if kind=='set':
                    if typ: c.execute('INSERT INTO academic_set_types VALUES(?,?) ON CONFLICT(set_name) DO UPDATE SET type_name=excluded.type_name',(name,typ))
                    else: c.execute('DELETE FROM academic_set_types WHERE set_name=?',(name,))
            g.autosave_old = name
            flash('Academic setup saved.')
        except (ValueError,sqlite3.IntegrityError) as e:
            flash('Unable to save: '+str(e))
        return redirect(url_for('academic_setup'))
    with db() as c:
        assignments=dict(c.execute('SELECT set_name,type_name FROM academic_set_types').fetchall())
    body = """<h1>Academic Setup</h1><p class="muted">Manage the existing classes and assessment options. Exam types classify exam sets; A-Level reports retain the existing Mid Term and End of Term calculation.</p>{% for kind,label in kinds.items() %}<section class="panel"><h3>{{label}}</h3>{% if kind=='class' %}<p>O-Level: S.1, S.2, S.3, S.4. A-Level: S.5, S.6. Standard classes are fixed.</p>{% else %}<form method="post" class="grid"><input type="hidden" name="kind" value="{{kind}}"><div><label>New name</label><input name="name" required maxlength="100"></div>{% if kind=='set' %}<div><label>Exam type</label><select name="exam_type"><option value="">Unclassified</option>{% for t in types %}<option>{{t}}</option>{% endfor %}</select></div>{% endif %}<div style="align-self:end"><span data-auto="create"></span></div></form>{% for name in options[kind] %}<form method="post" class="grid"><input type="hidden" name="kind" value="{{kind}}"><input type="hidden" name="old" value="{{name}}"><div><input name="name" value="{{name}}" required maxlength="100" {{'readonly' if kind=='set' and name in ['MID TERM','END OF TERM'] else ''}}></div>{% if kind=='set' %}<div><select name="exam_type"><option value="">Unclassified</option>{% for t in types %}<option {{'selected' if assignments.get(name)==t else ''}}>{{t}}</option>{% endfor %}</select></div>{% endif %}<div><span data-auto="edit"></span></div></form>{% endfor %}{% endif %}</section>{% endfor %}"""
    return page('Academic Setup',body,kinds=kinds,options={k:academic_options(k) for k in kinds},types=academic_options('type'),assignments=assignments)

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
    if 'year' in request.args:
        year = request.args.get('year', type=int)
        if year not in ACADEMIC_YEARS:
            flash('Select a valid academic year.')
        else:
            session['academic_year'] = year
        return redirect(url_for('dashboard'))
    year = selected_academic_year()
    with db() as c:
        counts = [
            c.execute('SELECT COUNT(*) FROM learners WHERE active=1 AND year=?', (year,)).fetchone()[0],
            c.execute("SELECT COUNT(*) FROM learners WHERE active=1 AND level='A-Level' AND year=?", (year,)).fetchone()[0],
            c.execute("SELECT COUNT(*) FROM learners WHERE active=1 AND level='O-Level' AND year=?", (year,)).fetchone()[0],
            c.execute('SELECT COUNT(*) FROM subjects WHERE active=1').fetchone()[0],
        ]
        recent = c.execute('SELECT * FROM learners WHERE active=1 AND year=? ORDER BY id DESC LIMIT 8', (year,)).fetchall()
    body = '''<h1>School overview</h1><section class="panel"><form method="get" action="{{url_for('dashboard')}}" class="grid"><div><label for="dashboard-year">Academic year</label><select id="dashboard-year" name="year" required>{% for y in years %}<option value="{{y}}" {{'selected' if y==year else ''}}>{{y}}</option>{% endfor %}</select></div><div style="align-self:center"><p class="muted">The selected year applies throughout the system.</p></div><span data-auto="load"></span></form></section><p class="muted">Manage learners, subjects, marks and report cards for {{year}}.</p><div class="cards">{% for label,n in stats %}<div class="card"><div class="muted">{{label}}</div><div class="num">{{n}}</div></div>{% endfor %}</div><section class="panel"><h3>Getting started</h3><p>1. Register or import learners. 2. Set up subjects. 3. Register subject choices for learners as needed. 4. Select class, term and assessment to enter marks. 5. Preview and generate report cards.</p></section><section class="panel"><h3>Recently added learners</h3><div class="tablewrap"><table><tr><th>Name</th><th>Level</th><th>Class</th><th>Admission</th></tr>{% for l in recent %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td>{{l.admission_no or ''}}</td></tr>{% else %}<tr><td colspan="4">No learners yet.</td></tr>{% endfor %}</table></div></section>'''
    return page('Dashboard', body, stats=list(zip(['Active learners', 'A-Level learners', 'O-Level learners', 'Subjects'], counts)), recent=recent, year=year, years=ACADEMIC_YEARS)


# O-Level subject choices: existing unconfigured learners retain their legacy access.
O_CORE = {
    'Biology': ('biology',), 'Chemistry': ('chemistry',),
    'Mathematics': ('mathematics','maths','math'), 'English': ('english','englishlanguage'),
    'Physics': ('physics',), 'Geography': ('geography',),
    'History': ('history','historyandpoliticaleducation','historypoliticaleducation','historyandpoliticaled'),
    'Physical Education': ('physicaleducation','pe'), 'Entrepreneurship': ('entrepreneurship','entrepreneurshipeducation','ent')
}
@lru_cache(maxsize=2048)
def o_key(name):
    return ''.join(ch for ch in name.casefold() if ch.isalnum())

# A-Level stream is derived from principal subjects, never subsidiary maths.
SCIENCE_STREAM_KEYS = {'math','maths','mathematics','mathematicsprincipal','principlemathematics','principalmathematics','physics','chemistry','biology','agriculture','agriculturalscience','foodandnutrition','foodnutrition','foodsandnutrition','foodsnutrition'}
ARTS_STREAM_KEYS = {'history','geography','economics','entrepreneurship','christianreligiouseducation','cre','divinity','islamicreligiouseducation','ire','fineart','art','literature','literatureinenglish','luganda','english','englishlanguage'}

def stream_subject_key(name):
    return o_key(str(name or ''))

def combination_principal(combination):
    raw = str(combination or '').strip().upper()
    # The system stores subsidiary subjects after a slash; also accept full names.
    raw = re.split(r'/\s*(?=SUB|ICT\b|GP\b|GENERAL PAPER)|\bSUB(?:SIDIARY)?\b|\bGENERAL PAPER\b', raw, maxsplit=1)[0]
    return raw.strip(' ,;+-')

def infer_a_stream(combination, principal_names=(), previous=''):
    principal = combination_principal(combination)
    names = list(principal_names)
    compact = re.sub(r'[^A-Z]', '', principal)
    # Explicit choices disambiguate A (Agriculture/Fine Art), F and other codes.
    # Do not use stale choices when the combination has been changed independently.
    if len(names) == 3:
        from itertools import permutations
        code_sets = []
        for n in names:
            key = stream_subject_key(n)
            codes = {str(n).strip()[0].upper()} if str(n).strip() else set()
            if key in ('fineart','art'): codes.update('AF')
            if key in ('economics','entrepreneurship'): codes.add('E')
            if key in ('agriculture','agriculturalscience'): codes.add('A')
            if key in ('foodandnutrition','foodnutrition','foodsandnutrition','foodsnutrition'): codes.update('FN')
            if key in ('christianreligiouseducation','cre','divinity'): codes.add('D')
            if key in ('islamicreligiouseducation','ire'): codes.add('I')
            if key in ('luganda','literature','literatureinenglish'): codes.add('L')
            code_sets.append(codes)
        matching = len(compact)==3 and any(all(ch in codes for ch,codes in zip(order,code_sets)) for order in permutations(compact))
        if not principal or matching:
            return 'Sciences' if any(stream_subject_key(n) in SCIENCE_STREAM_KEYS for n in names) else 'Arts'
    parts = [stream_subject_key(x) for x in re.split(r'[,;+|/]', principal) if x.strip()]
    if any(x in SCIENCE_STREAM_KEYS for x in parts):
        return 'Sciences'
    if parts and all(x in ARTS_STREAM_KEYS for x in parts):
        return 'Arts'
    # Conventional compact subject combinations: B/C/M/P are unambiguous.
    # N is used for Nutrition. A and F may be ambiguous without subject names.
    if len(compact) == 3 and re.fullmatch(r'[A-Z\s.,+-]+', principal):
        if set(compact) & set('BCMPN'):
            return 'Sciences'
        if set(compact) <= set('HEGDILUTR'):
            return 'Arts'
    # Full subject names separated by whitespace (including Food & Nutrition).
    if re.search(r'\b(?:MATHEMATICS|MATHS|MATH|PHYSICS|CHEMISTRY|BIOLOGY|AGRICULTURE|AGRICULTURAL SCIENCE|FOODS?\s*(?:AND|&)\s*NUTRITION|FOODS?\s+NUTRITION)\b', principal):
        return 'Sciences'
    if principal and parts and all(x in ARTS_STREAM_KEYS for x in parts):
        return 'Arts'
    if principal or names:
        old = str(previous or '').strip().casefold()
        return 'Sciences' if old in ('science','sciences') else 'Arts' if old=='arts' else ''
    return ''

def assign_a_stream(c, lid, previous=None):
    learner = c.execute('SELECT level,combination,stream FROM learners WHERE id=?',(lid,)).fetchone()
    if not learner or learner['level']!='A-Level':
        return None
    names = [r[0] for r in c.execute("SELECT s.name FROM learner_subjects ls JOIN subjects s ON s.id=ls.subject_id WHERE ls.learner_id=? AND ls.subject_type='principal' AND s.level='A-Level'",(lid,))]
    value = infer_a_stream(learner['combination'], names, learner['stream'] if previous is None else previous)
    if learner['stream'] != value:
        c.execute('UPDATE learners SET stream=? WHERE id=?',(value,lid))
    return value

def backfill_a_streams():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for row in c.execute("SELECT id FROM learners WHERE level='A-Level'").fetchall():
            assign_a_stream(c,row['id'])

def o_group(name):
    return next((k for k,v in O_CORE.items() if o_key(name) in v), '')
def o_junior(cls):
    return o_key(cls) in ('s1','s2','senior1','senior2')
def effective_paper_count(level, cls, subject):
    return 1 if level == 'O-Level' and o_junior(cls) else max(1, min(3, int(subject['paper_count'] or 1)))

def o_catalog(c):
    return [dict(r, group=o_group(r['name'])) for r in c.execute("SELECT id,name FROM subjects WHERE level='O-Level' AND active=1 ORDER BY name")]
# Restore the original SEESA elective catalogue only when no elective
# records exist. Do not overwrite, duplicate or reactivate existing subjects.
O_DEFAULT_ELECTIVES = (
    'Agriculture', 'Arabic', 'Art & Design', 'Christian Religious Education',
    'Information and Communication Technology', 'Islamic Religious Education',
    'Literature in English', 'Luganda', 'Lugha na Fasihi ya Kiswahili',
)

def ensure_o_elective_catalog(c):
    names = [r[0] for r in c.execute("SELECT name FROM subjects WHERE level='O-Level'")]
    if any(not o_group(name) for name in names):
        return 0
    # Called in a serialized startup transaction; existing subject IDs stay intact.
    c.executemany("INSERT OR IGNORE INTO subjects(level,name,paper_count) VALUES('O-Level',?,1)",
                  [(name,) for name in O_DEFAULT_ELECTIVES])
    return len(O_DEFAULT_ELECTIVES)

def o_choices(c, cls, raw):
    catalog = o_catalog(c)
    required = list(O_CORE) if o_junior(cls) else list(O_CORE)[:7]
    core = []
    for group in required:
        matches = [r['id'] for r in catalog if r['group']==group]
        if len(matches)!=1: raise ValueError('Configure exactly one active subject for '+group+' in Subjects.')
        core.extend(matches)
    try: elective = [int(x) for x in raw]
    except (ValueError, TypeError): raise ValueError('Invalid elective selection.')
    allowed = {r['id'] for r in catalog} - set(core)
    if len(allowed) < 2:
        raise ValueError('Fewer than two active elective subjects are configured. Add or activate subjects in the Subjects menu.')
    if len(elective)!=len(set(elective)) or not set(elective)<=allowed:
        raise ValueError('Select different valid elective subjects.')
    if (len(elective)<2 if o_junior(cls) else len(elective)!=2):
        raise ValueError('Select at least two elective subjects.' if o_junior(cls) else 'Select exactly two elective subjects.')
    return core + elective

def o_save(c,lid,ids):
    c.execute('DELETE FROM learner_subjects WHERE learner_id=?',(lid,))
    c.executemany("INSERT INTO learner_subjects VALUES(?,?,'principal')",[(lid,sid) for sid in ids])

def o_allowed(c,lid,sid):
    rows = c.execute('SELECT subject_id FROM learner_subjects WHERE learner_id=?',(lid,)).fetchall()
    learner=c.execute('SELECT level,class_name FROM learners WHERE id=?',(lid,)).fetchone()
    if learner and learner['level']=='O-Level' and o_junior(learner['class_name']):
        subject=c.execute("SELECT name FROM subjects WHERE id=? AND level='O-Level' AND active=1",(sid,)).fetchone()
        return bool(subject and (o_group(subject['name']) in O_CORE or sid in {r[0] for r in rows}))
    return not rows or sid in {r[0] for r in rows}

O_PANEL = """<div id="o-choice" style="margin-top:18px"><h3>O-Level subject selection</h3><p>Compulsory subjects are automatically selected. <span id="o-elective-help">Choose elective subjects.</span></p><h4>Compulsory subjects</h4><div class="grid" id="o-core"></div><h4>Elective subjects</h4><div class="grid" id="o-electives"></div><p id="o-catalog-warning" class="muted" role="status" hidden>Fewer than two active elective subjects are configured. Open <a href="{{ url_for('subjects') }}">Subjects</a> to add or activate elective subjects before saving.</p><p id="o-count" class="muted"></p></div>
<script>(function(){
const panel=document.getElementById('o-choice'), form=panel.closest('form'), level=form.querySelector('[name=level]'), cls=form.querySelector('[name=class_name]');
const catalog={{ o_subjects|tojson }}, saved=new Set({{ o_saved|tojson }}), core=document.getElementById('o-core'), electives=document.getElementById('o-electives');
function update(){const enabled=level.value==='O-Level';panel.hidden=!enabled;panel.style.display=enabled?'':'none';core.replaceChildren();electives.replaceChildren();if(!enabled)return;
const junior=['s1','s2','senior1','senior2'].includes(cls.value.toLowerCase().replace(/[^a-z0-9]/g,''));
document.getElementById('o-elective-help').textContent=junior?'Choose at least two electives; more may be selected. Each subject has one paper.':'Choose exactly two electives.';
for(const s of catalog){const compulsory=!!s.group&&(junior||!['Physical Education','Entrepreneurship'].includes(s.group));const label=document.createElement('label');label.className='checkboxes';const box=document.createElement('input');box.type='checkbox';box.value=s.id;box.checked=compulsory||saved.has(s.id);box.disabled=compulsory;if(!compulsory){box.name='o_elective';box.addEventListener('change',()=>{if(!isJunior()&&box.checked&&electives.querySelectorAll('input:checked').length>2){box.checked=false;alert('Select only two elective subjects.');}if(box.checked)saved.add(s.id);else saved.delete(s.id);count();});}label.append(box,document.createTextNode(' '+s.name));(compulsory?core:electives).append(label);}count();}
function isJunior(){return ['s1','s2','senior1','senior2'].includes(cls.value.toLowerCase().replace(/[^a-z0-9]/g,''));}
function count(){const boxes=Array.from(electives.querySelectorAll('input'));const n=boxes.filter(b=>b.checked).length;document.getElementById('o-count').textContent=isJunior()?n+' electives selected — '+(core.querySelectorAll('input:checked').length+n)+' total subjects (minimum 2 electives)':n+' / 2 electives selected';document.getElementById('o-catalog-warning').hidden=boxes.length>=2;for(const b of boxes)b.disabled=!isJunior()&&n>=2&&!b.checked;}
level.addEventListener('change',update);cls.addEventListener('change',update);form.addEventListener('submit',e=>{if(level.value==='O-Level'&&(isJunior()?electives.querySelectorAll('input:checked').length<2:electives.querySelectorAll('input:checked').length!==2)){e.preventDefault();alert(isJunior()?'Select at least two elective subjects.':'Select exactly two elective subjects.');}});update();})();</script>"""

A_GP_KEYS = {'gp','generalpaper'}
A_MATH_KEYS = {'submath','submaths','submathematics','subsidiarymath','subsidiarymaths','subsidiarymathematics'}
A_ICT_KEYS = {'ict','subict','subsidiaryict','subsidiaryinformationandcommunicationtechnology'}

A_SUB_MATH_PRINCIPAL_KEYS = {'math','maths','mathematics','mathematicsprincipal','principlemathematics','principalmathematics','economics'}

def a_subject_letter(name):
    key=stream_subject_key(name)
    if key in ('christianreligiouseducation','cre','divinity'): return 'D'
    if key in ('fineart','art'): return 'A'
    return name.strip()[0].upper()

def a_order_role(name):
    key=stream_subject_key(name)
    if key in A_SUB_MATH_PRINCIPAL_KEYS-{'economics'}: return 'M'
    return {'physics':'P','chemistry':'C','biology':'B','history':'H','geography':'G','economics':'E','entrepreneurship':'T'}.get(key,'')

def a_order_principals(items, science):
    """Canonical ordering; conflict precedence is shared with the browser preview."""
    from itertools import permutations
    items=sorted(items,key=lambda x:(x['name'].casefold(),x['id']))
    if len(items)!=3: return items
    roles={x['order_role'] for x in items}
    if science:
        # Physics keeps first place. With Physics, Biology moves to the end.
        # Mathematics + Geography overrides the usual Mathematics-last rule.
        math_geo={'M','G'} <= roles
        physics_bio={'P','B'} <= roles
        preferences=[('P',0)]
        if math_geo: preferences.extend([('G',2),('M',0)])
        if physics_bio: preferences.append(('B',2))
        preferences.extend([('C',1)])
        if not math_geo: preferences.append(('M',2))
        if not physics_bio: preferences.append(('B',0))
    else:
        preferences=[('H',0)]+([] if 'H' in roles else [('G',0)])
    preferences += [('E',1),('T',1)]
    def score(order):
        pos={x['order_role']:i for i,x in enumerate(order) if x['order_role']}
        return tuple(abs(pos[r]-slot) if r in pos else 0 for r,slot in preferences)
    return list(min(permutations(items),key=score))

def a_catalog(c):
    groups = {'principal':[], 'subsidiary':[], 'gp':[]}
    for row in c.execute("SELECT id,name FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name COLLATE NOCASE"):
        key=stream_subject_key(row['name'])
        group='gp' if key in A_GP_KEYS else 'subsidiary' if key in A_MATH_KEYS | A_ICT_KEYS else 'principal'
        groups[group].append(dict(row,letter=a_subject_letter(row['name']),science=key in SCIENCE_STREAM_KEYS,order_role=a_order_role(row['name']),sub_math=key in A_SUB_MATH_PRINCIPAL_KEYS,suffix='SUB MATH' if key in A_MATH_KEYS else 'SUB ICT'))
    return groups

A_SCIENCE_COMPATIBLE_ARTS = {'G','E','T'}

def a_principal_selection_allowed(items):
    """Science principals may coexist only with sciences, Geography, Economics or Entrepreneurship."""
    return not any(x['science'] for x in items) or all(x['science'] or x['order_role'] in A_SCIENCE_COMPATIBLE_ARTS for x in items)

def a_choices(c, raw, sub=None, *, enforce_compatibility=True):
    # Ignore client-supplied subsidiary; the rule is enforced in the database write path.
    catalog=a_catalog(c)
    try:
        ids=[int(x) for x in raw]
    except (ValueError,TypeError):
        raise ValueError('Choose three principal subjects.')
    principals={x['id']:x for x in catalog['principal']}
    if len(ids)!=3 or len(set(ids))!=3 or not set(ids)<=principals.keys():
        raise ValueError('Choose exactly three different active A-Level principal subjects.')
    if enforce_compatibility and not a_principal_selection_allowed([principals[x] for x in ids]):
        raise ValueError('Science subjects can only be combined with other sciences, Geography, Economics or Entrepreneurship. Remove incompatible subjects.')
    suffix='SUB MATH' if any(principals[x]['sub_math'] for x in ids) else 'SUB ICT'
    matches=[x for x in catalog['subsidiary'] if x['suffix']==suffix]
    if not matches:
        raise ValueError('Activate '+suffix+' in Subjects before registering A-Level learners.')
    if not catalog['gp']:
        raise ValueError('Activate General Paper in Subjects before registering A-Level learners.')
    subsidiary=matches[0]['id']
    gp=catalog['gp'][0]['id']
    stream='Sciences' if any(principals[x]['science'] for x in ids) else 'Arts'
    ids=[x['id'] for x in a_order_principals([principals[x] for x in ids],stream=='Sciences')]
    combo=''.join(principals[x]['letter'] for x in ids)+'/'+suffix
    return ids,subsidiary,gp,combo,stream

def a_save(c,lid,selection):
    ids,subsidiary,gp,combo,stream=selection
    c.execute('DELETE FROM learner_subjects WHERE learner_id=?',(lid,))
    c.executemany("INSERT INTO learner_subjects VALUES(?,?,'principal')",[(lid,x) for x in ids])
    c.executemany("INSERT INTO learner_subjects VALUES(?,?,'subsidiary')",[(lid,subsidiary),(lid,gp)])
    c.execute('UPDATE learners SET combination=?,stream=? WHERE id=?',(combo,stream,lid))
    return stream

def refresh_registered_a_subjects(c,lid):
    learner=c.execute("SELECT combination,stream FROM learners WHERE id=? AND level='A-Level'",(lid,)).fetchone()
    if not learner: return None
    rows=c.execute("SELECT s.id,s.name FROM learner_subjects ls JOIN subjects s ON s.id=ls.subject_id WHERE ls.learner_id=? AND ls.subject_type='principal' AND s.level='A-Level' ORDER BY s.name COLLATE NOCASE",(lid,)).fetchall()
    if len(rows)!=3: return None
    try: selection=a_choices(c,[r['id'] for r in rows],enforce_compatibility=False)
    except ValueError: return None
    ids,sub,gp,combo,stream=selection
    # Only replace subject assignments, never delete historical marks.
    expected=set([(i,'principal') for i in ids]+[(sub,'subsidiary'),(gp,'subsidiary')])
    saved={tuple(r) for r in c.execute('SELECT subject_id,subject_type FROM learner_subjects WHERE learner_id=?',(lid,))}
    if saved!=expected or learner['combination']!=combo or learner['stream']!=stream:
        a_save(c,lid,selection)
    return stream

def reorder_legacy_a_combination(c,lid):
    row=c.execute("SELECT combination,stream FROM learners WHERE id=? AND level='A-Level'",(lid,)).fetchone()
    if not row or row['stream'] not in ('Sciences','Arts'): return
    # Explicit selections always win; do not reinterpret incomplete selections.
    if c.execute("SELECT 1 FROM learner_subjects WHERE learner_id=? AND subject_type='principal' LIMIT 1",(lid,)).fetchone(): return
    raw=str(row['combination'] or '').strip()
    match=re.fullmatch(r'([A-Z]{3})(\s*/.*)?',raw.upper())
    if not match: return
    letters=match.group(1)
    # Only conventional compact codes; ambiguous letters are left intact, not expanded.
    if len(set(letters))!=3 or not set(letters)<=set('ABCD EFGHILMNP TU'.replace(' ','')): return
    science=row['stream']=='Sciences'
    items=[{'id':i,'name':ch,'letter':ch,'order_role':ch if ch in ('PCMBG' if science else 'HG') or ch in 'ET' else ''} for i,ch in enumerate(letters)]
    ordered=''.join(x['letter'] for x in a_order_principals(items,science))
    if ordered!=letters:
        c.execute('UPDATE learners SET combination=? WHERE id=?',(ordered+raw[3:],lid))

def backfill_a_subsidiaries():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for row in c.execute("SELECT id FROM learners WHERE level='A-Level'").fetchall():
            if refresh_registered_a_subjects(c,row['id']) is None:
                reorder_legacy_a_combination(c,row['id'])

A_AUTO_SUB_FIELDS = """<h4>Subsidiary subject (automatic)</h4><input name="subsidiary" type="hidden"><input data-auto-subsidiary readonly aria-readonly="true" value="Select three principal subjects"><small>Principal Mathematics or Economics → Sub Mathematics; all other combinations → Sub ICT.</small><script type="application/json" data-subsidiary-catalog>{{ subsidiary|tojson }}</script>"""
A_AUTO_SUB_SCRIPT = """<script>(function(){const panel=document.getElementById('a-register-subjects'),f=panel.closest('form'),boxes=[...panel.querySelectorAll('[name=principal]')],sub=f.elements.subsidiary,combo=f.elements.combination,stream=f.querySelector('[data-derived-stream]'),out=panel.querySelector('[data-auto-subsidiary]'),catalog=JSON.parse(panel.querySelector('[data-subsidiary-catalog]').textContent);
function orderCombination(checked){
const science=checked.some(b=>b.dataset.science==='1'), roles=checked.map(b=>b.dataset.orderRole);
const mathGeo=roles.includes('M')&&roles.includes('G'), physicsBio=roles.includes('P')&&roles.includes('B');
const prefs=science?[['P',0],...(mathGeo?[['G',2],['M',0]]:[]),...(physicsBio?[['B',2]]:[]),['C',1],...(!mathGeo?[['M',2]]:[]),...(!physicsBio?[['B',0]]:[])]:[['H',0],...(!roles.includes('H')?[['G',0]]:[])];
prefs.push(['E',1],['T',1]);
const orders=[];for(let i=0;i<3;i++)for(let j=0;j<3;j++)if(i!==j)orders.push([checked[i],checked[j],checked[3-i-j]]);
function score(order){return prefs.map(([r,slot])=>{const i=order.findIndex(b=>b.dataset.orderRole===r);return i<0?0:Math.abs(i-slot);});}
orders.sort((a,b)=>{const x=score(a),y=score(b);for(let i=0;i<x.length;i++)if(x[i]!==y[i])return x[i]-y[i];return 0;});
return orders[0].map(b=>b.dataset.letter).join('');}
function isScience(b){return b.dataset.science==='1';}
function isCompatibleArt(b){return ['G','E','T'].includes(b.dataset.orderRole);}
function isRestrictedArt(b){return !isScience(b)&&!isCompatibleArt(b);}
function update(){const checked=boxes.filter(b=>b.checked),hasScience=checked.some(isScience),hasRestrictedArt=checked.some(isRestrictedArt),conflict=hasScience&&hasRestrictedArt;
for(const b of boxes){const incompatible=(hasScience&&isRestrictedArt(b))||(hasRestrictedArt&&isScience(b));b.disabled=!b.checked&&(checked.length>=3||incompatible);const label=b.closest('label');if(label){label.style.opacity=b.disabled?'0.45':'';label.title=b.disabled&&incompatible?'Cannot be combined with the selected subjects':'';}}
const count=document.getElementById('a-principal-count');count.textContent=checked.length+' / 3 principal subjects selected'+(conflict?' — incompatible existing selection. Uncheck a conflicting subject before saving.':'');count.style.color=conflict?'#b60000':'';
const suffix=checked.some(b=>b.dataset.subMath==='1')?'SUB MATH':'SUB ICT';const match=catalog.find(x=>x.suffix===suffix);sub.value=!conflict&&checked.length===3&&match?String(match.id):'';out.value=conflict?'Resolve incompatible subjects':checked.length!==3?'Select three principal subjects':match?match.name:'Configure '+suffix+' in Subjects';if(combo)combo.value=!conflict&&checked.length===3&&match?orderCombination(checked)+'/'+suffix:'';if(stream)stream.value=conflict?'Resolve incompatible subjects':checked.length===3?(hasScience?'Sciences':'Arts'):'Select three principal subjects';}
panel.addEventListener('change',update);update();})();</script>"""
A_REGISTER_PANEL = """{% if level=='A-Level' %}<div id="a-register-subjects" style="margin-top:18px"><input type="hidden" name="a_registration_subjects" value="1"><h3>A-Level subject selection</h3><p class="muted">Choose exactly three principal subjects. General Paper and the subsidiary are assigned automatically. Science subjects can be combined only with other sciences, Geography, Economics or Entrepreneurship. Selecting History or any other incompatible Arts subject disables science subjects. Uncheck a subject to change your selection.</p><h4>Principal subjects</h4><div class="grid">{% for x in a_subjects.principal %}<label class="checkboxes"><input type="checkbox" name="principal" value="{{x.id}}" data-letter="{{x.letter}}" data-order-role="{{x.order_role}}" data-science="{{1 if x.science else 0}}" data-sub-math="{{1 if x.sub_math else 0}}"> {{x.name}}</label>{% endfor %}</div><p id="a-principal-count" class="muted" role="status"></p><h4>Compulsory subject</h4><label class="checkboxes"><input type="checkbox" checked disabled> General Paper</label>{% set subsidiary=a_subjects.subsidiary %}""" + A_AUTO_SUB_FIELDS + """{% if not a_subjects.gp or a_subjects.principal|length < 3 or not a_subjects.subsidiary %}<p class="muted">The active subject catalogue is incomplete. Configure the required subjects in <a href="{{url_for('subjects')}}">Subjects</a>.</p>{% endif %}</div>""" + A_AUTO_SUB_SCRIPT + """{% endif %}"""

def learner_filter(values):
    level = values.get('level','')
    raw_year = str(values.get('year', selected_academic_year())).strip()
    year = int(raw_year) if raw_year.isdigit() and 2026 <= int(raw_year) <= 2050 else None
    return year, level if level in ('O-Level','A-Level') else ''


def split_learner_name(value, existing=None):
    name = ' '.join(str(value or '').upper().split())
    if existing is not None and name == ' '.join((existing['first_name']+' '+(existing['last_name'] or '')).split()):
        return existing['first_name'], existing['last_name'] or ''
    if not name: return '', ''
    parts = name.split(' ',1)
    return parts[0], parts[1] if len(parts)>1 else ''


@app.route('/learners', methods=['GET', 'POST'])
@login_required
def learners():
    year, level = learner_filter(request.form if request.method=='POST' else request.args)
    if request.method=='POST' and (not year or not level):
        flash('Select academic year and level first.')
        return redirect(url_for('learners'))
    if request.method == 'POST':
        f = request.form
        first, last = split_learner_name(f.get('learner_name'))
        if not first:
            flash("Learner's name is required.")
        else:
            vals = [level, f.get('class_name', ''), f.get('stream', '') if level=='O-Level' else '', '', '', first, last, f.get('gender', ''), year, '', '', '']
            with db() as c:
                try:
                    ids = o_choices(c, vals[1], f.getlist('o_elective')) if vals[0]=='O-Level' else None
                    if vals[1] not in teacher_initials_classes(c,level,year): raise ValueError('Choose a class for the selected level.')
                    a_selection=a_choices(c,f.getlist('principal'),f.get('subsidiary')) if level=='A-Level' else None
                    if a_selection: vals[9],vals[2]=a_selection[3],a_selection[4]
                    identity = ple_identity(c,f.get('ple_year'),f.get('ple_index_no'),academic_year=year) if vals[0]=='O-Level' else (None,None,None)
                    if vals[0]=='O-Level': vals[4]=identity[0]
                    cur = c.execute('INSERT INTO learners(level,class_name,stream,admission_no,index_no,first_name,last_name,gender,year,combination,guardian,phone,ple_index_no,ple_year,lin) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (*vals,*identity))
                except (ValueError,sqlite3.IntegrityError) as e:
                    flash(str(e)); return redirect(url_for('learners',year=year,level=level))
                if ids is not None: o_save(c,cur.lastrowid,ids)
                if a_selection: g.autosave_stream=a_save(c,cur.lastrowid,a_selection)
            g.autosave_edit_url = url_for('edit_learner',lid=cur.lastrowid)
            flash('Learner registered successfully.')
        return redirect(url_for('learners',year=year,level=level))
    selector = """<h1>Learner register</h1><section class="panel"><h3>Select academic year and level</h3><form method="get" class="grid"><div><label>Academic year *</label><select name="year" required aria-label="Academic year selected on dashboard">{% for y in years %}<option value="{{y}}" {{'selected' if y==year else ''}}>{{y}}</option>{% endfor %}</select></div><div><label>Level *</label><select name="level" required><option value="">Select level</option>{% for v in ['O-Level','A-Level'] %}<option {{'selected' if v==level else ''}}>{{v}}</option>{% endfor %}</select></div><div style="align-self:end"><span data-auto="load"></span></div></form></section>"""
    years=list(range(2026,2051))
    if not year or not level:
        return page('Learners',selector,year=year,level=level,years=years)
    with db() as c:
        o_subjects=o_catalog(c)
        a_subjects=a_catalog(c)
        register_classes=teacher_initials_classes(c,level,year)
        rows=c.execute('SELECT * FROM learners WHERE active=1 AND year=? AND level=? ORDER BY class_name,first_name,last_name',(year,level)).fetchall()
    q=request.args.get('q','').strip().upper()
    cls=request.args.get('class','')
    if q:
        rows=[r for r in rows if q.casefold() in ' '.join(str(r[k] or '') for k in ('first_name','last_name','admission_no','lin','ple_index_no','index_no')).casefold()]
    if cls:
        rows=[r for r in rows if r['class_name']==cls]
    body=selector+'''<section class="panel"><h3>Register learner — {{level}} {{year}}</h3><form method="post" action="{{url_for('learners')}}"><input type="hidden" name="year" value="{{year}}"><input type="hidden" name="level" value="{{level}}"><div class="grid"><div><label>Learner's name *</label><input name="learner_name" required></div><div><label>Class</label><select name="class_name" required><option value="">Select class</option>{% for x in register_classes %}<option>{{x}}</option>{% endfor %}</select></div><div><label>Stream</label>{% if level=='A-Level' %}<input data-derived-stream readonly aria-readonly="true" value="Automatically assigned on saving"><small>Based on principal subjects.</small>{% else %}<select name="stream"><option value=""></option><option>Sciences</option><option>Arts</option></select>{% endif %}</div><div><label>Gender</label><select name="gender"><option></option><option>Male</option><option>Female</option></select></div>{% if level=='A-Level' %}<div><label>Combination (automatic)</label><input name="combination" readonly aria-readonly="true" placeholder="Select subjects below"></div>{% endif %}</div>''' + PLE_PANEL + O_PANEL + A_REGISTER_PANEL + '''<div class="actions"><span data-auto="create" data-learner-create="1"></span></div></form></section><section class="panel"><h3>Import learners (CSV / Excel)</h3><form method="post" action="{{url_for('import_learners')}}" enctype="multipart/form-data"><input type="hidden" name="year" value="{{year}}"><input type="hidden" name="level" value="{{level}}"><input type="file" name="file" accept=".csv,.xlsx,.xls" required><button>Import file</button></form><p class="muted small">Imports use the selected academic year and level. For new O-Level learners include PLE Index Number and PLE Year. LIN is generated automatically. Blank cells do not overwrite saved fields.</p></section><section class="panel"><h3>Learners ({{rows|length}}) — {{level}} {{year}}</h3><form method="get" class="grid"><input type="hidden" name="year" value="{{year}}"><input type="hidden" name="level" value="{{level}}"><div><label>Search LIN / PLE index / name</label><input name="q" value="{{q}}"></div><div><label>Class</label><select name="class"><option value="">All</option>{% for x in register_classes %}<option {{'selected' if x==cls else ''}}>{{x}}</option>{% endfor %}</select></div><div style="align-self:end"><span data-auto="load"></span></div></form><div class="tablewrap"><table><tr><th>Learner's name</th><th>Level</th><th>Class</th>{% if level=='O-Level' %}<th>PLE index</th><th>PLE year</th><th>LIN</th>{% else %}<th>Combination</th><th>Stream</th>{% endif %}<th></th></tr>{% for l in rows %}<tr><td>{{l.first_name}} {{l.last_name or ''}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td>{% if level=='O-Level' %}<td>{{l.ple_index_no or ''}}</td><td>{{l.ple_year or ''}}</td><td>{{l.lin or 'Not assigned'}}</td>{% else %}<td>{{l.combination or ''}}</td><td>{{l.stream or 'Select principal subjects'}}</td>{% endif %}<td><a href="{{url_for('edit_learner',lid=l.id)}}">Edit</a> · {% if l.level=='A-Level' %}<a href="{{url_for('learner_subjects',lid=l.id)}}">Subjects</a> · {% endif %}<form class="inline" method="post" action="{{url_for('delete_learner',lid=l.id)}}" onsubmit="return confirm('Delete this learner?')"><button class="secondary">Delete</button></form></td></tr>{% else %}<tr><td colspan="{{7 if level=='O-Level' else 6}}">No matching learners.</td></tr>{% endfor %}</table></div></section>'''
    return page('Learners',body,a_subjects=a_subjects,register_classes=register_classes,o_subjects=o_subjects,o_saved=[],ple_max_year=date.today().year,rows=rows,q=q,cls=cls,level=level,year=year,years=years)

@app.route('/learners/<int:lid>/edit', methods=['GET', 'POST'])
@login_required
def edit_learner(lid):
    with db() as c:
        r = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
        o_subjects=o_catalog(c)
        o_saved=[x[0] for x in c.execute('SELECT subject_id FROM learner_subjects WHERE learner_id=?',(lid,))]
    if not r: abort(404)
    if request.method == 'POST':
        f = request.form
        first,last=split_learner_name(f.get('learner_name'),r)
        if not first:
            flash("Learner's name is required."); return redirect(url_for('edit_learner',lid=lid))
        with db() as c:
            try:
                ids=o_choices(c,f['class_name'],f.getlist('o_elective')) if f['level']=='O-Level' else None
                a_selection=a_choices(c,f.getlist('principal'),f.get('subsidiary')) if f['level']=='A-Level' and f.get('a_registration_subjects') else None
                if f['class_name'] not in classes_for_level(f['level']): raise ValueError('Choose a class for the selected level.')
                identity=ple_identity(c,f.get('ple_year'),f.get('ple_index_no'),lid) if f['level']=='O-Level' else (r['ple_index_no'],r['ple_year'],r['lin'])
                index_no=identity[0] if f['level']=='O-Level' else r['index_no']
                c.execute('UPDATE learners SET level=?,class_name=?,stream=?,admission_no=?,index_no=?,first_name=?,last_name=?,gender=?,year=?,combination=?,guardian=?,phone=?,ple_index_no=?,ple_year=?,lin=? WHERE id=?', (f['level'], f['class_name'], (a_selection[4] if a_selection else (r['stream'] if r['level']=='A-Level' else '')) if f['level']=='A-Level' else f.get('stream', ''), r['admission_no'], index_no, first, last, f.get('gender', ''), r['year'], (a_selection[3] if a_selection else (r['combination'] if r['level']=='A-Level' else '')) if f['level']=='A-Level' else (r['combination'] if r['level']=='O-Level' else ''), r['guardian'], r['phone'], *identity, lid))
            except (ValueError,sqlite3.IntegrityError) as e:
                flash(str(e)); return redirect(url_for('edit_learner',lid=lid))
            if ids is not None: o_save(c,lid,ids)
            elif r['level'] != f['level']: c.execute('DELETE FROM learner_subjects WHERE learner_id=?',(lid,))
            if a_selection:
                g.autosave_stream=a_save(c,lid,a_selection)
            elif f['level']=='A-Level':
                g.autosave_stream=refresh_registered_a_subjects(c,lid) or assign_a_stream(c,lid,previous=r['stream'] if r['level']=='A-Level' else '')
                reorder_legacy_a_combination(c,lid)
        flash('Learner updated.')
        return redirect(url_for('learners',year=f.get('year'),level=f['level']))
    body = '''<h1>Edit learner</h1><section class="panel"><form method="post"><div class="grid">{% for key,label in fields %}<div{% if key=='combination' %} id="combination-field"{% endif %}><label>{{label}}</label>{% if key=='learner_name' %}<input name="learner_name" value="{{r.first_name}}{% if r.last_name %} {{r.last_name}}{% endif %}" required>{% elif key=='level' %}<select name="level"><option {{'selected' if r.level=='O-Level'}}>O-Level</option><option {{'selected' if r.level=='A-Level'}}>A-Level</option></select>{% elif key=='class_name' %}<select name="class_name" required><option value="">Select class</option>{% for x in academic_classes %}<option {{'selected' if r.class_name==x}}>{{x}}</option>{% endfor %}</select>{% elif key=='stream' %}<input data-derived-stream readonly aria-readonly="true" value="{{r.stream or 'Automatically assigned on saving'}}"><select name="stream"><option value=""></option>{% for x in stream_options %}<option {{'selected' if (r.stream or '').casefold()==x.casefold()}}>{{x}}</option>{% endfor %}</select>{% elif key=='combination' %}<input name="combination" value="{{r.combination or '' if r.level=='A-Level' else ''}}" readonly aria-readonly="true">{% if r.level=='A-Level' %}<small><a href="{{url_for('learner_subjects',lid=r.id)}}">Change principal subjects</a></small>{% endif %}{% elif key=='year' %}<select name="year">{% for y in years %}<option value="{{y}}" {{'selected' if r.year==y}}>{{y}}</option>{% endfor %}</select>{% else %}<input name="{{key}}" value="{{r[key] or ''}}">{% endif %}</div>{% endfor %}</div>''' + PLE_PANEL + O_PANEL + '''<script>(function(){const p=document.getElementById('combination-field'), l=p.closest('form').elements.level;function refresh(){p.hidden=l.value==='O-Level';p.style.display=p.hidden?'none':'';p.querySelector('input').disabled=p.hidden;const f=p.closest('form'),out=f.querySelector('[data-derived-stream]'),manual=f.elements.stream;out.hidden=p.hidden;out.style.display=p.hidden?'none':'';manual.hidden=!p.hidden;manual.style.display=p.hidden?'':'none';manual.disabled=!p.hidden;}l.addEventListener('change',refresh);refresh();})();</script>''' + '''<div class="actions"><span data-auto="edit"></span><a class="btn secondary" href="{{url_for('learners',year=r.year,level=r.level)}}">Back to learners</a></div></form></section>'''
    fields = [('learner_name', "Learner's name *"), ('level', 'Level'), ('class_name', 'Class'), ('stream', 'Stream'), ('gender', 'Gender'), ('year', 'Year'), ('combination', 'Combination (automatic)')]
    stream_options = ['Sciences', 'Arts']
    if r['stream'] and r['stream'].casefold() not in {'sciences', 'science', 'arts'}:
        stream_options.append(r['stream'])
    return page('Edit learner', body, o_subjects=o_subjects, o_saved=o_saved, ple_max_year=date.today().year, r=r, fields=fields, stream_options=stream_options, years=list(range(2026, 2051)))

@app.route('/learners/<int:lid>/delete', methods=['POST'])
@login_required
def delete_learner(lid):
    with db() as c:
        row=c.execute('SELECT year,level FROM learners WHERE id=?',(lid,)).fetchone()
        if not row: abort(404)
        c.execute('UPDATE learners SET active=0 WHERE id=?', (lid,))
    flash('Learner archived.')
    return redirect(url_for('learners',year=row['year'],level=row['level']))

@app.route('/learners/import', methods=['POST'])
@login_required
def import_learners():
    selected_year,selected_level=learner_filter(request.form)
    if not selected_year or not selected_level:
        flash('Select academic year and level before importing learners.')
        return redirect(url_for('learners'))
    f = request.files.get('file')
    if not f: return redirect(url_for('learners',year=selected_year,level=selected_level))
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
        aliases = {'firstname': 'first_name', 'surname': 'last_name', 'lastname': 'last_name', 'classname': 'class_name', 'class': 'class_name', 'admission': 'admission_no', 'admissionno': 'admission_no', 'admissionnumber': 'admission_no', 'index': 'index_no', 'indexno': 'index_no', 'sex': 'gender', 'studentname': 'name', 'learnername': 'name', 'parent': 'guardian', 'pleindex':'ple_index_no','pleindexno':'ple_index_no','pleindexnumber':'ple_index_no','indexnumber':'index_no','pleyear':'ple_year','yearsatple':'ple_year','yearwhensatple':'ple_year','lin':'lin','linnumber':'lin'}
        ins = upd = skip = 0
        with db() as c:
            for i,raw in enumerate(data,1):
                processing_step(10+int(85*i/max(1,len(data))),"Importing learner records")
                row = {aliases.get(''.join(ch for ch in str(k).lower() if ch.isalnum()), ''.join(ch for ch in str(k).lower() if ch.isalnum())): str(v).strip() for k, v in raw.items() if k and v is not None}
                if not row.get('first_name') and row.get('name'):
                    parts = row['name'].split(); row['first_name'] = parts[0]; row['last_name'] = ' '.join(parts[1:])
                if not row.get('first_name'): skip += 1; continue
                level = {'olevel':'O-Level','alevel':'A-Level'}.get(re.sub(r'[^a-z]', '', (row.get('level') or selected_level).lower()), '')
                cls = row.get('class_name', '').strip().upper()
                match = re.fullmatch(r'(?:SENIOR|S)[.\s-]*([1-6])', cls)
                if match: cls = 'S.'+match.group(1)
                if cls not in classes_for_level(level): raise ValueError('Import requires a valid class for the selected level.')
                if level!=selected_level or (row.get('year') and float(row['year'])!=selected_year):
                    raise ValueError('File contains a learner outside the selected year or level.')
                found = None
                if level not in ('O-Level','A-Level'): raise ValueError('Invalid learner level.')
                index = row.get('ple_index_no') or (row.get('index_no') if level=='O-Level' else '')
                py = row.get('ple_year')
                if py and re.fullmatch(r'[0-9]{4}\.0+',py): py=py.split('.')[0]
                generated = make_lin(py,index) if py and index else None
                supplied = row.get('lin')
                if supplied and (not re.fullmatch(r'[0-9]{11}',supplied) or (generated and supplied!=generated)):
                    raise ValueError('LIN does not match PLE year and index.')
                lookup = generated or supplied
                if lookup:
                    found = c.execute('SELECT * FROM learners WHERE lin=? AND year=?',(lookup,selected_year)).fetchone()
                    if found and (' '.join((found['first_name']+' '+(found['last_name'] or '')).casefold().split()) != ' '.join((row['first_name']+' '+row.get('last_name','')).casefold().split())):
                        raise ValueError('LIN and registered learner name do not match.')
                if not found:
                    candidates = []
                    if row.get('admission_no'):
                        candidates = c.execute('SELECT * FROM learners WHERE admission_no=? AND level=? AND year=?',(row['admission_no'],level,selected_year)).fetchall()
                    if not candidates and level=='A-Level' and row.get('index_no'):
                        candidates = c.execute('SELECT * FROM learners WHERE index_no=? AND level=? AND year=?',(row['index_no'],level,selected_year)).fetchall()
                    if not candidates:
                        candidates = c.execute('SELECT * FROM learners WHERE level=? AND class_name=? AND year=? AND lower(trim(first_name || \' \' || coalesce(last_name,\'\')))=lower(?)',(level,cls,selected_year,(' '.join((row['first_name']+' '+row.get('last_name','')).split())))).fetchall()
                    if len(candidates)>1: raise ValueError('Ambiguous learner; supply the correct LIN or admission number.')
                    found = candidates[0] if candidates else None
                if found and (found['level']!=selected_level or (found['year'] is not None and found['year']!=selected_year)):
                    raise ValueError('Existing learner belongs to a different academic year or level; review the record manually.')
                if generated and found and ' '.join((found['first_name']+' '+(found['last_name'] or '')).casefold().split()) != ' '.join((row['first_name']+' '+row.get('last_name','')).casefold().split()):
                    raise ValueError('PLE identity and registered learner name do not match.')
                if supplied and not generated and (not found or found['lin']!=supplied):
                    raise ValueError('Supply the PLE year and index for a new LIN.')
                if level=='O-Level' and (not found or py or index):
                    if not generated: raise ValueError('O-Level learner requires both PLE index number and PLE year.')
                if found and found['lin'] and generated and found['lin']!=generated:
                    raise ValueError('Existing LIN differs; correct the learner record manually.')
                allowed = ['stream', 'admission_no', 'index_no', 'first_name', 'last_name', 'gender', 'combination', 'guardian', 'phone', 'year']; vals = {'level': level, 'class_name': cls, 'year':selected_year}
                for k in allowed:
                    if k=='combination' and level=='O-Level': continue
                    if row.get(k): vals[k] = int(float(row[k])) if k == 'year' else row[k].upper() if k in ('first_name','last_name','guardian','combination') else row[k]
                if generated:
                    identity = ple_identity(c,py,index,found['id'] if found else None,academic_year=selected_year)
                    vals.update(zip(('ple_index_no','ple_year','lin'),identity))
                    if level=='O-Level': vals['index_no']=identity[0]
                if found:
                    c.execute('UPDATE learners SET ' + ','.join(k + '=?' for k in vals) + ' WHERE id=?', (*vals.values(), found['id'])); upd += 1
                else:
                    cur=c.execute('INSERT INTO learners(' + ','.join(vals) + ') VALUES(' + ','.join('?' for _ in vals) + ')', tuple(vals.values())); ins += 1
                if level=='O-Level' and o_junior(cls) and not found:
                    o_save(c,cur.lastrowid,[r['id'] for r in o_catalog(c) if r['group'] in O_CORE])
                if level=='A-Level':
                    lid=found['id'] if found else cur.lastrowid
                    if refresh_registered_a_subjects(c,lid) is None:
                        assign_a_stream(c,lid,previous=found['stream'] if found and vals.get('combination',found['combination'])==found['combination'] else '')
                        reorder_legacy_a_combination(c,lid)
        flash(f'Import complete: {ins} new, {upd} updated, {skip} skipped.')
    except Exception as e:
        flash('Import failed: ' + str(e))
    return redirect(url_for('learners',year=selected_year,level=selected_level))

@app.route('/learners/<int:lid>/subjects', methods=['GET', 'POST'])
@login_required
def learner_subjects(lid):
    with db() as c:
        learner = c.execute('SELECT * FROM learners WHERE id=?', (lid,)).fetchone()
        if not learner: abort(404)
        if learner['level']=='O-Level': return redirect(url_for('edit_learner',lid=lid))
        subs = c.execute("SELECT * FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name").fetchall()
        saved = {r['subject_id']: r['subject_type'] for r in c.execute('SELECT * FROM learner_subjects WHERE learner_id=?', (lid,)).fetchall()}
    if request.method == 'POST':
        try:
            with db() as c:
                selection=a_choices(c,request.form.getlist('principal'),request.form.get('subsidiary'))
                g.autosave_stream=a_save(c,lid,selection)
        except ValueError as e:
            flash(str(e))
        else:
            flash('Learner subject selections and combination saved.')
            return redirect(url_for('learners',year=learner['year'],level=learner['level']))
    with db() as c:
        catalog=a_catalog(c)
    principal=catalog['principal']; subsidiary=catalog['subsidiary']
    body = """<h1>Subject selection</h1><section class='panel'><h3>{{learner.first_name}} {{learner.last_name}} — {{learner.class_name}}</h3><p class='muted'>Choose three different principal subjects. General Paper and the subsidiary are assigned automatically. Science subjects can be combined only with other sciences, Geography, Economics or Entrepreneurship. Selecting History or any other incompatible Arts subject disables science subjects. Uncheck a subject to change your selection.</p><form method='post'><div id="a-register-subjects"><h4>Principal subjects</h4><div class='grid'>{% for s in principal %}<label class='checkboxes'><input type='checkbox' name='principal' value='{{s.id}}' data-letter='{{s.letter}}' data-order-role='{{s.order_role}}' data-science='{{1 if s.science else 0}}' data-sub-math='{{1 if s.sub_math else 0}}' {{'checked' if saved.get(s.id)=='principal'}}> {{s.name}}</label>{% endfor %}</div><p id="a-principal-count" class="muted" role="status"></p><label class="checkboxes"><input type="checkbox" checked disabled> General Paper</label>""" + A_AUTO_SUB_FIELDS + """<div class="grid"><div><label>Combination (automatic)</label><input name="combination" readonly></div><div><label>Stream (automatic)</label><input data-derived-stream readonly aria-readonly="true"></div></div></div>""" + A_AUTO_SUB_SCRIPT + """<div class='actions'><span data-auto="edit" data-principal="1"></span><a class='btn secondary' href='{{url_for("learners",year=learner.year,level=learner.level)}}'>Back to learners</a></div></form></section>"""
    return page('Subject selection', body, learner=learner, principal=principal, subsidiary=subsidiary, saved=saved)

@app.route('/subjects', methods=['GET', 'POST'])
@login_required
def subjects():
    if request.method == 'POST':
        f = request.form
        try:
            with db() as c:
                name = f['name'].strip().upper()
                if c.execute('SELECT 1 FROM subjects WHERE level=? AND upper(name)=?', (f['level'],name)).fetchone():
                    raise ValueError('This subject already exists for the selected level.')
                c.execute('INSERT INTO subjects(level,code,name,paper_count) VALUES(?,?,?,?)', (f['level'], f.get('code', '').upper(), name, int(f['paper_count'])))
            flash('Subject added.')
        except Exception as e:
            flash('Could not add subject: ' + str(e))
        return redirect(url_for('subjects'))
    with db() as c:
        rows = c.execute('SELECT * FROM subjects ORDER BY level,name').fetchall()
    body = '''<h1>Subject setup</h1><p class="muted">S.1 and S.2 take every active O-Level subject, with exactly one paper each. The configured paper count applies to other classes.</p><section class="panel"><form method="post" class="grid"><div><label>Level</label><select name="level"><option>O-Level</option><option>A-Level</option></select></div><div><label>Subject code</label><input name="code"></div><div><label>Subject name</label><input name="name" required></div><div><label>Number of papers</label><select name="paper_count"><option>1</option><option>2</option><option>3</option></select></div><div style="align-self:end"><span data-auto="create"></span></div></form></section><section class="panel"><div class="tablewrap"><table><tr><th>Level</th><th>Code</th><th>Subject</th><th>Papers</th><th>Status</th><th></th></tr>{% for s in rows %}<tr><td>{{s.level}}</td><td>{{s.code}}</td><td>{{s.name}}</td><td>{{s.paper_count}}</td><td>{{'Active' if s.active else 'Inactive'}}</td><td><form method="post" action="{{url_for('toggle_subject',sid=s.id)}}"><button class="secondary">{{'Deactivate' if s.active else 'Activate'}}</button></form></td></tr>{% endfor %}</table></div></section>'''
    return page('Subjects', body, rows=rows)

@app.route('/subjects/<int:sid>/toggle', methods=['POST'])
@login_required
def toggle_subject(sid):
    with db() as c:
        c.execute('UPDATE subjects SET active=1-active WHERE id=?', (sid,))
    flash('Subject status changed.')
    return redirect(url_for('subjects'))

def marks_import_subject(raw, subjects, level):
    label = str(raw or '').strip()
    exact = [r for r in subjects if r['name'].strip().casefold() == label.casefold()]
    if len(exact) == 1: return exact[0]
    key = o_key(label)
    if not key: raise ValueError('Subject is blank.')
    keys = {key}
    if level == 'O-Level':
        for code, name, aliases in O_REPORT_SUBJECTS:
            group = set(aliases) | {o_key(name), code}
            if key in group: keys.update(group)
        for aliases in O_CORE.values():
            if key in aliases: keys.update(aliases)
    matches = [r for r in subjects if o_key(r['name']) in keys]
    if len(matches) == 1: return matches[0]
    if len(matches) > 1: raise ValueError('Ambiguous subject: ' + label + '. Use the exact registered name.')
    raise ValueError('Subject not found for selected level: ' + label)


def marks_import_file_scope(filename):
    # Converted files use S1_Term1_MID_TERM_Compulsory.xlsx, etc.
    # Unlabelled legacy templates remain supported.
    m = re.match(r'^S[. _-]*([1-6])[ _-]+TERM[ _-]*([1-3])[ _-]+(MID[ _-]+TERM|END[ _-]+OF[ _-]+TERM)(?:[ _.-]|$)', str(filename or ''), re.I)
    if not m: return None
    cls, term, exam = m.groups()
    return 'S.'+cls, 'TERM '+term, re.sub(r'[ _-]+',' ',exam).upper()


@app.route('/marks/import', methods=['GET', 'POST'])
@login_required
def import_marks_excel():
    from math import isfinite
    assessments = academic_options('set')
    years = list(range(2026, 2051))
    terms = ['TERM 1', 'TERM 2', 'TERM 3']
    level = request.values.get('level', 'O-Level')
    classes = classes_for_level(level)
    cls = selected_class(level, request.values.get('class_name'), strict=request.method=='POST')
    year = request.values.get('year', str(selected_academic_year()))
    term = request.values.get('term', 'TERM 1')
    assess = request.values.get('assessment', 'END OF TERM')
    errors = []
    imported_count = 0
    import_mode = request.form.get('import_mode', 'valid') if request.method == 'POST' else 'valid'
    if request.method == 'POST':
        try:
            if import_mode not in ('valid', 'strict'): raise ValueError('Choose a valid import mode.')
            if level not in ('O-Level', 'A-Level') or cls not in classes or int(year) not in years or term not in terms or assess not in assessments:
                raise ValueError('Choose valid examination details.')
            uploaded = request.files.get('file')
            if not uploaded or not uploaded.filename.lower().endswith('.xlsx'):
                raise ValueError('Choose an Excel .xlsx file.')
            scope = marks_import_file_scope(uploaded.filename)
            if scope and scope != (cls, term, assess):
                raise ValueError('This file is for %s, %s, %s. Select those examination details before importing.' % scope)
            import openpyxl
            book = openpyxl.load_workbook(uploaded, read_only=True, data_only=False)
            try:
                ws = book['Marks'] if 'Marks' in book.sheetnames else book.active
                processing_step(2, 'Reading Excel worksheet')
                if ws.max_row is None:
                    ws.calculate_dimension(force=True)
                rows = ws.iter_rows(values_only=True)
                headers = [str(v or '').strip().upper() for v in next(rows, ())]
                junior = level=='O-Level' and o_junior(cls)
                required = ['SUBJECT', 'PAPER 1'] if junior else ['SUBJECT', 'PAPER 1', 'PAPER 2', 'PAPER 3']
                if any(headers.count(h) != 1 for h in required):
                    raise ValueError('Use the template headings exactly as provided.')
                pos = {h: headers.index(h) for h in required}
                for h in ('LEARNER NAME','LEARNER ID','LIN','PAPER 2','PAPER 3'):
                    if headers.count(h)>1: raise ValueError('Duplicate column: '+h)
                    if h in headers: pos[h]=headers.index(h)
                if not set(pos)&{'LEARNER ID','LEARNER NAME','LIN'}: raise ValueError('Include LIN, Learner ID or Learner Name.')
                def value(row, h):
                    if h not in pos: return None
                    i = pos[h]
                    return row[i] if i < len(row) else None
                with db() as c:
                    learner_rows = list(c.execute('SELECT id,first_name,last_name,lin FROM learners WHERE active=1 AND level=? AND class_name=? AND year=?', (level, cls, int(year))))
                    learners = {r['id'] for r in learner_rows}
                    by_lin = {r['lin']:r['id'] for r in learner_rows if r['lin']}
                    def name_key(name):
                        return ' '.join(str(name or '').casefold().split())
                    by_name = {}
                    for r in learner_rows:
                        for key in {name_key((r['first_name'] or '')+' '+(r['last_name'] or '')), name_key((r['last_name'] or '')+' '+(r['first_name'] or ''))}:
                            if key: by_name.setdefault(key, set()).add(r['id'])
                    subjects = list(c.execute('SELECT id,name,paper_count FROM subjects WHERE active=1 AND level=?', (level,)))
                    eligible_by_subject = {s['id']:{l['id'] for l in marks_entry_learners(c,level,cls,int(year),s)} for s in subjects}
                    pending = {}
                    pending_rows = {}
                    duplicate_keys = set()
                    subject_lookup = {}
                    for n, row in enumerate(rows, 2):
                        if ws.max_row: processing_step(5+int(45*min(n,ws.max_row)/max(1,ws.max_row)),"Validating Excel marks")
                        if not any(value(row, 'PAPER '+str(i)) is not None and str(value(row, 'PAPER '+str(i))).strip() for i in range(1,4)): continue
                        try:
                            raw = value(row, 'LEARNER ID')
                            name = name_key(value(row, 'LEARNER NAME'))
                            lin_value = str(value(row,'LIN') or '').strip()
                            if lin_value:
                                lid = by_lin.get(lin_value)
                                if lid is None: raise ValueError('LIN is not registered in the selected class, level and year.')
                                if raw is not None and str(raw).strip() and str(raw).strip()!=str(lid): raise ValueError('LIN and learner ID do not match.')
                                if name and lid not in by_name.get(name,set()): raise ValueError('LIN and learner name do not match.')
                            elif raw is None or not str(raw).strip():
                                matches = by_name.get(name, set())
                                if not matches: raise ValueError('No registered learner matches name: ' + str(value(row, 'LEARNER NAME') or '(blank)'))
                                if len(matches) != 1: raise ValueError('Ambiguous learner name; supply the correct learner ID.')
                                lid = next(iter(matches))
                            else:
                                lid = int(str(raw).strip()) if not isinstance(raw, float) else int(raw) if raw.is_integer() else -1
                                if lid not in learners: raise ValueError('Learner ID is not registered in the selected class, level and year.')
                                if name and lid not in by_name.get(name, set()): raise ValueError('Learner ID and name do not match.')
                            subject_label = str(value(row,'SUBJECT') or '').strip()
                            if subject_label not in subject_lookup:
                                subject_lookup[subject_label]=marks_import_subject(subject_label,subjects,level)
                            s = subject_lookup[subject_label]
                            vals = []
                            for i in range(1, 4):
                                v = value(row, 'PAPER ' + str(i))
                                if v is None or str(v).strip() == '': vals.append(None); continue
                                if i > effective_paper_count(level, cls, s): raise ValueError('Mark supplied for a paper not configured for this class and subject.')
                                if level=='O-Level' and str(v).strip().upper() in ('ABS','ABSENT'):
                                    vals.append('ABS'); continue
                                if isinstance(v, bool): raise ValueError('Marks must be numbers.')
                                mark = float(v)
                                if not isfinite(mark) or not 0 <= mark <= 100: raise ValueError('Marks must be between 0 and 100.')
                                vals.append(mark)
                            if all(v is None for v in vals): continue
                            if lid not in eligible_by_subject[s['id']]: raise ValueError('Learner does not offer this subject.')
                            key = (lid, s['id'])
                            if key in duplicate_keys: raise ValueError('Duplicate learner and subject row; all duplicate rows are skipped.')
                            if key in pending:
                                duplicate_keys.add(key)
                                del pending[key]
                                errors.append(f'Row {pending_rows.pop(key)}: Duplicate learner and subject row; all duplicate rows are skipped.')
                                raise ValueError('Duplicate learner and subject row; all duplicate rows are skipped.')
                            pending[key] = vals
                            pending_rows[key] = n
                        except (ValueError, TypeError, OverflowError) as e:
                            errors.append(f'Row {n} — {value(row, "LEARNER NAME") or value(row, "LIN") or value(row, "LEARNER ID") or "Unknown learner"} — {value(row, "SUBJECT") or "Unknown subject"}: {e}')
                    if errors and import_mode == 'strict': raise ValueError('Import cancelled in strict mode. No marks were changed.')
                    if not pending: raise ValueError('No valid marks were found. No marks were changed.')
                    c.execute('INSERT OR IGNORE INTO assessments(level,class_name,year,term,assessment) VALUES(?,?,?,?,?)', (level,cls,int(year),term,assess))
                    aid = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?',(level,cls,int(year),term,assess)).fetchone()[0]
                    batches={}; absent_add=[]; absent_remove=[]
                    for i,((lid,sid),vals) in enumerate(pending.items(),1):
                        processing_step(50+int(15*i/max(1,len(pending))),"Preparing validated marks")
                        papers=tuple(i for i,v in enumerate(vals,1) if v is not None)
                        batches.setdefault(papers,[]).append((lid,sid,aid,*(None if vals[i-1]=='ABS' else vals[i-1] for i in papers)))
                        if level=='O-Level':
                            for paper in papers:
                                (absent_add if vals[paper-1]=='ABS' else absent_remove).append((lid,sid,aid,paper))
                    for papers,records in batches.items():
                        cols=['paper'+str(i) for i in papers]
                        sql='INSERT INTO marks(learner_id,subject_id,assessment_id,'+','.join(cols)+') VALUES('+','.join('?' for _ in range(3+len(cols)))+') ON CONFLICT(learner_id,subject_id,assessment_id) DO UPDATE SET '+','.join(col+'=excluded.'+col for col in cols)
                        c.executemany(sql,records)
                    processing_step(82,"Saving marks and absences")
                    if absent_add: c.executemany('INSERT OR IGNORE INTO o_exam_absences VALUES(?,?,?,?)',absent_add)
                    if absent_remove: c.executemany('DELETE FROM o_exam_absences WHERE learner_id=? AND subject_id=? AND assessment_id=? AND paper=?',absent_remove)
                    processing_step(90,"Marks saved")
                imported_count = len(pending)
                if level=='O-Level':
                    try:
                        for notice in sync_annual_promotions(cls,int(year),term,'END OF TERM'): flash(notice)
                    except Exception:
                        app.logger.exception('Promotion check failed after marks import')
                        flash('Marks were saved, but the annual promotion check failed. Review promotions separately.')
                if not errors:
                    flash(f'Import successful: {imported_count} learner-subject records saved.')
                    return redirect(url_for('import_marks_excel', level=level,class_name=cls,year=year,term=term,assessment=assess))
            finally:
                book.close()
        except Exception as e:
            flash('Import failed: ' + str(e))
    body = '''<h1>Import marks</h1>{% if imported_count %}<section class="panel" role="status"><h3>{{imported_count}} learner-subject records saved; {{errors|length}} rows skipped.</h3><p>Skipped rows did not change any existing marks. Correct them and import again.</p></section>{% endif %}{% if errors %}<section class="panel"><h3>Import issues ({{errors|length}})</h3><div style="max-height:360px;overflow:auto">{% for e in errors %}<p>{{e}}</p>{% endfor %}</div></section>{% endif %}<section class="panel"><p>Select the examination details, download the class template, enter raw marks out of 100 and upload it. LIN is preferred. Older templates may use learner IDs or a uniquely matching registered name. Blank marks do not overwrite saved marks. Existing nonblank marks will be updated. For O-Level, blank stored marks count as absence; use ABS to clear an existing mark and record absence through an import.</p><form method="post" enctype="multipart/form-data"><div class="grid">
    {% for key,label,options,current in fields %}<div><label>{{label}}</label><select name="{{key}}">{% for x in options %}<option {{'selected' if x|string==current|string}}>{{x}}</option>{% endfor %}</select></div>{% endfor %}</div>
    <div class="actions"><button type="submit" formaction="{{url_for('marks_import_template')}}" formmethod="get" formnovalidate>Download Excel template</button></div><label>Excel marks file (.xlsx)</label><input type="file" name="file" accept=".xlsx" required><label>Import mode</label><select name="import_mode"><option value="valid" {{'selected' if import_mode=='valid'}}>Import valid rows only; list rejected rows</option><option value="strict" {{'selected' if import_mode=='strict'}}>Strict: cancel if any row is invalid</option></select><p class="muted">Only registered learners and offered subjects are accepted. No learner or subject registration is changed. Check class, year, term and exam set before uploading.</p><button onclick="return confirm('Import marks and update existing nonblank scores?')">Import marks</button></form></section>'''
    return page('Import marks', body, errors=errors, imported_count=imported_count, import_mode=import_mode, fields=[('level','Level',['O-Level','A-Level'],level),('class_name','Class',classes,cls),('year','Year',[selected_academic_year()],year),('term','Term',terms,term),('assessment','Exam set',assessments,assess)])

@app.route('/marks/import/template')
@login_required
def marks_import_template():
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    level = request.args.get('level','O-Level')
    cls = request.args.get('class_name','')
    year = request.args.get('year', default=selected_academic_year(), type=int)
    if level not in ('O-Level','A-Level') or cls not in classes_for_level(level) or year not in range(2026,2051): abort(400)
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Marks'
    junior = level=='O-Level' and o_junior(cls)
    ws.append(['LEARNER ID','LEARNER NAME','SUBJECT','PAPER 1','LIN'] if junior else ['LEARNER ID','LEARNER NAME','SUBJECT','PAPER 1','PAPER 2','PAPER 3','LIN'])
    with db() as c:
        learners = c.execute('SELECT id,first_name,last_name,lin FROM learners WHERE active=1 AND level=? AND class_name=? AND year=? ORDER BY first_name,last_name',(level,cls,year)).fetchall()
        subjects = c.execute('SELECT id,name FROM subjects WHERE active=1 AND level=? ORDER BY name',(level,)).fetchall()
        eligible = {s['id']:{l['id'] for l in marks_entry_learners(c,level,cls,year,s)} for s in subjects}
        for i,l in enumerate(learners,1):
            processing_step(5+int(85*i/max(1,len(learners))),"Preparing Excel template")
            for s in subjects:
                if l['id'] not in eligible[s['id']]: continue
                row=[l['id'],(l['first_name']+' '+(l['last_name'] or '')).strip(),s['name'],None]
                ws.append(row+([l['lin'] or ''] if junior else [None,None,l['lin'] or '']))
    for cell in ws[1]: cell.font=Font(bold=True,color='FFFFFF'); cell.fill=PatternFill('solid',fgColor='112E50')
    for col,w in zip('ABCDE' if junior else 'ABCDEFG',[16,34,32,14,18] if junior else [16,34,32,14,14,14,18]): ws.column_dimensions[col].width=w
    ws.freeze_panes='D2'; ws.auto_filter.ref=ws.dimensions
    out=io.BytesIO(); wb.save(out); out.seek(0)
    return send_file(out,as_attachment=True,download_name='SEESA_Marks_Template.xlsx',mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def marks_entry_learners(c, level, cls, year, subject):
    """Only explicitly enrolled learners, or compulsory subjects for legacy records."""
    if subject is None:
        return []
    if level=='O-Level' and o_junior(cls) and o_group(subject['name']) in O_CORE:
        return c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? AND year=? ORDER BY first_name COLLATE NOCASE,last_name COLLATE NOCASE,id',(level,cls,year)).fetchall()
    group = o_group(subject['name']) if level == 'O-Level' else ''
    required = list(O_CORE) if o_junior(cls) else list(O_CORE)[:7]
    compulsory = group in required if level == 'O-Level' else o_key(subject['name']) in ('gp', 'generalpaper')
    return c.execute(
        "SELECT l.* FROM learners l WHERE l.active=1 AND l.level=? AND l.class_name=? AND l.year=? "
        "AND (EXISTS (SELECT 1 FROM learner_subjects ls WHERE ls.learner_id=l.id AND ls.subject_id=?) "
        "OR (?=1 AND NOT EXISTS (SELECT 1 FROM learner_subjects ls JOIN subjects s ON s.id=ls.subject_id "
        "WHERE ls.learner_id=l.id AND s.level=l.level))) "
        "ORDER BY l.first_name COLLATE NOCASE,l.last_name COLLATE NOCASE,l.id",
        (level, cls, year, subject['id'], int(compulsory))
    ).fetchall()


@app.route('/marks', methods=['GET', 'POST'])
@login_required
def marks():
    level = request.values.get('level', 'O-Level')
    cls = selected_class(level, request.values.get('class_name'), strict=request.method=='POST')
    year = int(request.values.get('year') or selected_academic_year())
    term = request.values.get('term', 'TERM 1')
    assess = request.values.get('assessment', 'END OF TERM')
    sid = request.values.get('subject_id', '')

    with db() as c:
        subs = c.execute(
            'SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name',
            (level,)
        ).fetchall()
        selected = next((s for s in subs if str(s['id']) == str(sid)), None)
        # If the level changes, discard a subject ID belonging to the old level.
        if selected is None and subs:
            selected = subs[0]
            sid = str(selected['id'])
        if selected is not None:
            selected = dict(selected, paper_count=effective_paper_count(level,cls,selected))

    if request.method == 'POST':
        if not selected or str(request.form.get('subject_id')) != str(selected['id']):
            flash('Choose a valid subject for the selected level.')
            return redirect(url_for(
                'marks', level=level, class_name=cls, year=year,
                term=term, assessment=assess
            ))

        from math import isfinite
        try:
            with db() as c:
                # Recheck current eligibility in the same write transaction.
                c.execute('BEGIN IMMEDIATE')
                current_subject = c.execute('SELECT * FROM subjects WHERE id=? AND level=? AND active=1', (selected['id'],level)).fetchone()
                eligible = marks_entry_learners(c, level, cls, year, current_subject)
                permitted = {l['id'] for l in eligible}
                count = effective_paper_count(level,cls,current_subject) if current_subject else 0
                pending = {}
                for key in request.form:
                    if not key.startswith('m_'): continue
                    parts = key.split('_')
                    if len(parts)!=3 or not parts[1].isdigit() or not parts[2].isdigit():
                        raise ValueError('Invalid marks field. Reload the page.')
                    lid, paper = int(parts[1]), int(parts[2])
                    if lid not in permitted or not 1 <= paper <= count:
                        raise ValueError('Subject selection has changed or an invalid learner was submitted. Reload Marks Entry; no marks were changed.')
                    raw = request.form[key].strip()
                    value = 'ABS' if level == 'O-Level' and raw.upper() in ('ABS','ABSENT') else float(raw) if raw else None
                    if value is not None and value != 'ABS' and (not isfinite(value) or not 0 <= value <= 100):
                        raise ValueError('Marks must be between 0 and 100. No marks were changed.')
                    pending.setdefault(lid, {})[paper] = value
                if pending:
                    c.execute('INSERT OR IGNORE INTO assessments(level,class_name,year,term,assessment) VALUES(?,?,?,?,?)', (level,cls,year,term,assess))
                    aid = c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?', (level,cls,year,term,assess)).fetchone()[0]
                    for i,(lid,papers) in enumerate(pending.items(),1):
                        processing_step(5+int(85*i/max(1,len(pending))),"Saving learner marks")
                        # Unsubmitted paper fields are never cleared; submitted blanks retain the existing clear-mark behaviour.
                        cols = ['paper'+str(i) for i in sorted(papers)]
                        vals = [None if papers[i] == 'ABS' else papers[i] for i in sorted(papers)]
                        if level == 'O-Level':
                            for paper,value in papers.items():
                                key = (lid,selected['id'],aid,paper)
                                if value == 'ABS':
                                    c.execute('INSERT OR IGNORE INTO o_exam_absences VALUES(?,?,?,?)',key)
                                else:
                                    c.execute('DELETE FROM o_exam_absences WHERE learner_id=? AND subject_id=? AND assessment_id=? AND paper=?',key)
                        c.execute('INSERT INTO marks(learner_id,subject_id,assessment_id,'+','.join(cols)+') VALUES('+','.join('?' for _ in range(3+len(cols)))+') ON CONFLICT(learner_id,subject_id,assessment_id) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in cols), (lid,selected['id'],aid,*vals))
            if level=='O-Level' and pending:
                for notice in sync_annual_promotions(cls,year,term,'END OF TERM'): flash(notice)
            flash(f'Marks saved successfully for {len(pending)} learner(s).' if pending else 'No marks were submitted.')
        except (ValueError, TypeError, OverflowError) as e:
            flash(str(e))
        return redirect(url_for('marks', level=level, class_name=cls, year=year, term=term, assessment=assess, subject_id=selected['id']))

    with db() as c:
        ls = marks_entry_learners(c, level, cls, year, selected)
        aid = c.execute(
            'SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?',
            (level, cls, year, term, assess)
        ).fetchone()
        existing = {
            r['learner_id']: r
            for r in c.execute(
                'SELECT * FROM marks WHERE assessment_id=? AND subject_id=?',
                (aid['id'], selected['id'])
            ).fetchall()
        } if aid and selected else {}

        absences = {(r['learner_id'],r['paper']) for r in c.execute('SELECT learner_id,paper FROM o_exam_absences WHERE assessment_id=? AND subject_id=?',(aid['id'],selected['id']))} if aid and selected and level=='O-Level' else set()

    body = '''<h1>Marks entry</h1>
    <section class="panel">
      <form method="get" class="grid" id="marks-filter">
        <div><label>Level</label><select name="level">
          <option {{'selected' if level=='O-Level'}}>O-Level</option>
          <option {{'selected' if level=='A-Level'}}>A-Level</option>
        </select></div>
        <div><label>Class</label><select name="class_name">
          {% for x in academic_classes %}
          <option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}
        </select></div>
        <div><label>Year</label><select name="year">{% for y in years %}<option value="{{y}}" {{'selected' if y==year}}>{{y}}</option>{% endfor %}</select></div>
        <div><label>Term</label><select name="term">
          {% for x in ['TERM 1','TERM 2','TERM 3'] %}
          <option {{'selected' if term==x}}>{{x}}</option>{% endfor %}
        </select></div>
        <div><label>Assessment</label><select name="assessment">
          {% for x in academic_sets %}
          <option value="{{x}}" {{'selected' if assess==x}}>{{x}}{{' — '+academic_set_types[x] if x in academic_set_types else ''}}</option>{% endfor %}
        </select></div>
        <div><label>Subject</label><select name="subject_id">
          {% for s in subs %}
          <option value="{{s.id}}" {{'selected' if sid|string==s.id|string}}>{{s.name}}</option>
          {% endfor %}
        </select></div>
        <div style="align-self:end"><span data-auto="load"></span></div>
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
        <h3>{{selected.name}} — {{level}} {{cls}}</h3>
        <p class="muted">{{ls|length}} learner(s) offering this subject in {{year}}. {% if level=='O-Level' and cls in ('S.1','S.2') %}Each subject has one paper. Electives appear only for learners registered to offer them.{% else %}For electives and A-Level subject choices, register each learner’s subjects under Learners first.{% endif %}</p>
        {% if level=='O-Level' %}<p class="muted">Enter a mark from 0 to 100. Blank required marks (or ABS) count as absence for the overall result.</p>{% endif %}
        <div class="tablewrap"><table>
          <tr><th>Learner</th>{% for i in range(1,selected.paper_count+1) %}<th>Paper {{i}}</th>{% endfor %}</tr>
          {% for l in ls %}
          <tr>
            <td>{{l.first_name}} {{l.last_name}} <span class="muted small">({{l.lin or l.admission_no or l.id}})</span></td>
            {% for i in range(1,selected.paper_count+1) %}
            <td><input style="width:90px" {% if level=='O-Level' %}type="text" pattern="([0-9]{1,3}([.][0-9]+)?|[Aa][Bb][Ss]|[Aa][Bb][Ss][Ee][Nn][Tt])" title="0–100 or ABS"{% else %}type="number" min="0" max="100" step="0.1"{% endif %}
              name="m_{{l.id}}_{{i}}"
              value="{{'ABS' if (l.id,i) in absences else existing[l.id]['paper'+i|string] if l.id in existing and existing[l.id]['paper'+i|string] is not none else ''}}"></td>
            {% endfor %}
          </tr>
          {% else %}
          <tr><td colspan="{{selected.paper_count + 1}}" class="muted">No registered learners offering this subject for the selected class and year.</td></tr>
          {% endfor %}
        </table></div>
        <div class="actions"><span data-auto="marks"></span></div>
      </section>
    </form>
    {% endif %}'''
    return page(
        'Marks Entry', body, level=level, cls=cls, year=year, years=list(range(2026, 2051)), term=term,
        assess=assess, subs=subs, sid=sid, selected=selected, ls=ls,
        existing=existing, absences=absences
    )

def report_stream(value):
    key = str(value or '').strip().casefold()
    return 'Science' if key in ('science', 'sciences') else 'Arts' if key == 'arts' else ''


def report_roster(level, cls, year, stream=''):
    with db() as c:
        rows = c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? AND year=? ORDER BY first_name COLLATE NOCASE,last_name COLLATE NOCASE,id', (level, cls, year)).fetchall()
    return [l for l in rows if not stream or report_stream(l['stream']) == stream]


def report_filename_part(value):
    # Preserve readable spaces but remove characters invalid in Windows filenames.
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', ' ', str(value or ''))
    return ' '.join(value.split()).strip(' .')


def report_file_title(cls, year, term, assessment, level, stream='', learner=None):
    assessment = 'END OF TERM' if level == 'A-Level' else assessment
    label = report_filename_part(assessment).title()
    label = re.sub(r'\bOf\b', 'of', label)
    term_no = re.sub(r'^TERM\s*', '', str(term).strip(), flags=re.I)
    match = re.fullmatch(r'S\.?\s*(\d+)', str(cls).strip(), re.I)
    class_label = 'S. ' + match.group(1) if match else report_filename_part(cls)
    stream_label = report_stream(stream) if level == 'A-Level' else ''
    title = ' '.join(x for x in (label, report_filename_part(term_no), class_label, stream_label, str(year)) if x)
    if learner is not None:
        name = report_filename_part((learner['first_name'] or '') + ' ' + (learner['last_name'] or '')).upper()
        return f'{name or "LEARNER"} {title} Report.pdf'
    return f'{title} Reports.pdf'


REPORT_SEARCH_BODY = r'''<h1>{{'Report preview' if initial_lid else 'Report cards'}}</h1>
<style>.preview-sheet{display:block;width:100%;height:auto;background:white;max-width:900px;margin:12px auto 24px;border:1px solid #d6dce3;box-shadow:0 2px 8px #0001}.preview-pages{overflow:auto}.preview-toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.preview-sheet.zoomed{width:140%;max-width:none}#report-search-status{margin:8px 0}#report-preview-panel[hidden],#report-table tr[hidden]{display:none!important}@media print{.report-controls,.report-list,.preview-toolbar,h1{display:none!important}.preview-sheet{width:100%;max-width:none;margin:0;border:0;box-shadow:none;break-after:page}.preview-sheet:last-child{break-after:auto}}</style>
<section class="panel report-controls"><form method="get" action="{{url_for('reports')}}" id="report-filter" class="grid">
<div><label>Academic year</label><select name="year">{% for y in years %}<option value="{{y}}" {{'selected' if y==year}}>{{y}}</option>{% endfor %}</select></div>
<div><label>Level</label><select name="level"><option {{'selected' if level=='O-Level'}}>O-Level</option><option {{'selected' if level=='A-Level'}}>A-Level</option></select></div>
<div><label>Class</label><select name="class_name">{% for x in academic_classes %}<option {{'selected' if cls==x}}>{{x}}</option>{% endfor %}</select></div>
{% if level=='A-Level' %}<div><label>Stream</label><select name="stream"><option value="">All streams</option>{% for x in ['Science','Arts'] %}<option {{'selected' if stream==x}}>{{x}}</option>{% endfor %}</select></div>{% endif %}
<div><label>Term</label><select name="term">{% for x in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if term==x}}>{{x}}</option>{% endfor %}</select></div>
{% if level=='O-Level' %}<div><label>Assessment</label><select name="assessment">{% for x in academic_sets %}<option value="{{x}}" {{'selected' if assess==x}}>{{x}}{{' — '+academic_set_types[x] if x in academic_set_types else ''}}</option>{% endfor %}</select></div>{% else %}<input type="hidden" name="assessment" value="END OF TERM">{% endif %}
<div style="grid-column:1/-1"><label for="report-name">Search learner by name</label><input type="search" id="report-name" name="q" value="{{q}}" placeholder="TYPE LEARNER’S NAME" autocomplete="off"><p id="report-search-status" class="muted" role="status">Start typing to preview a matching report automatically.</p></div>
</form><div class="actions"><a class="btn" href="{{url_for('class_pdf',level=level,class_name=cls,year=year,term=term,assessment=assess,stream=stream)}}">Download class reports (PDF)</a><a class="btn secondary" href="{{url_for('export_marks',level=level,class_name=cls,year=year,term=term,assessment=assess)}}">Export class marks CSV</a><a class="btn secondary" href="{{url_for('teachers',level=level,class_name=cls,year=year)}}">Teacher initials</a>{% if level=='O-Level' %}<a class="btn secondary" href="{{url_for('o_report_extras',level=level,class_name=cls,year=year,term=term,assessment=assess)}}">Conduct / Fees / Project Work</a>{% endif %}</div><small class="muted">Bulk download includes all learners in the selected class{% if stream %} and stream{% endif %}, regardless of the name search.</small></section>
<section class="panel" id="report-preview-panel" hidden><h3 id="report-preview-name"></h3><div class="actions preview-toolbar"><a class="btn secondary" href="{{url_for('reports',level=level,class_name=cls,year=year,term=term,assessment=assess,stream=stream)}}">Back to reports</a><a class="btn" id="report-preview-download" hidden>Download PDF</a><button type="button" class="secondary" id="report-zoom">Zoom in / out</button></div><p id="report-preview-status" role="status" class="muted"></p><div class="preview-pages" id="report-preview-pages"></div></section>
<section class="panel report-list"><div class="tablewrap"><table id="report-table"><thead><tr><th>Learner</th><th>Admission</th><th>LIN</th><th>Level</th><th>Class</th>{% if level=='A-Level' %}<th>Stream</th>{% else %}<th>RESULT</th>{% if term=='TERM 3' and assess=='END OF TERM' %}<th>PROMOTIONAL STATUS</th>{% endif %}{% endif %}<th>Report</th></tr></thead><tbody>{% for l in ls %}<tr data-lid="{{l.id}}"><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.admission_no or ''}}</td><td>{{l.lin or ''}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td>{% if level=='O-Level' %}<td>{{results.get(l.id,'')}}</td>{% if term=='TERM 3' and assess=='END OF TERM' %}<td>{{promotion_status(cls,results.get(l.id)) or ''}}</td>{% endif %}{% else %}<td>{{l.stream or ''}}</td>{% endif %}<td><a href="{{url_for('learner_pdf',lid=l.id,year=year,term=term,assessment=assess)}}">Download PDF</a> · <a data-preview="{{l.id}}" href="{{url_for('report_preview',lid=l.id,year=year,term=term,assessment=assess)}}">Preview</a></td></tr>{% endfor %}</tbody></table></div><p id="report-empty" class="muted" hidden>No matching learners.</p></section>
<script type="application/json" id="report-roster">{{search_roster|tojson}}</script>
<script>(function(){
 const form=document.getElementById('report-filter'), input=document.getElementById('report-name'), roster=JSON.parse(document.getElementById('report-roster').textContent), initial={{initial_lid|tojson}};
 const panel=document.getElementById('report-preview-panel'), pages=document.getElementById('report-preview-pages'), status=document.getElementById('report-preview-status'), heading=document.getElementById('report-preview-name'), download=document.getElementById('report-preview-download'), searchStatus=document.getElementById('report-search-status'), empty=document.getElementById('report-empty');
 const rows=new Map(Array.from(document.querySelectorAll('#report-table [data-lid]'), r=>[Number(r.dataset.lid),r]));
 const normalize=s=>String(s||'').toUpperCase().trim().replace(/\s+/g,' ');
 let timer, current=null, controller=null, serial=0;
 function cancel(){if(controller)controller.abort();controller=null;serial++;}
 function clearPreview(){cancel();current=null;panel.hidden=true;pages.replaceChildren();download.hidden=true;download.removeAttribute('href');}
 async function show(l){if(!l)return; if(current===l.id&&!panel.hidden)return;cancel();const token=serial;controller=new AbortController();current=l.id;panel.hidden=false;heading.textContent=l.name;pages.replaceChildren();download.hidden=false;download.href=l.download;status.textContent='Loading report preview…';
 try{const r=await fetch(l.preview,{credentials:'same-origin',cache:'no-store',signal:controller.signal});if(!r.ok)throw Error('Preview unavailable');const j=await r.json();if(token!==serial)return;for(const [i,b64] of j.images.entries()){const img=document.createElement('img');img.className='preview-sheet';img.alt='Report page '+(i+1);img.src='data:image/png;base64,'+b64;img.decoding='async';pages.append(img);}status.textContent='';}catch(e){if(token!==serial||e.name==='AbortError')return;current=null;status.textContent='Unable to load preview. You can download the PDF or select the learner again.';}}
 function find(){const q=normalize(input.value), tokens=q.split(' ').filter(Boolean);const matches=roster.filter(l=>tokens.every(t=>normalize(l.name).includes(t)));const exact=matches.filter(l=>normalize(l.name)===q);const ids=new Set(matches.map(l=>l.id));for(const [id,row] of rows)row.hidden=!ids.has(id);empty.hidden=matches.length>0;searchStatus.textContent=q?(matches.length===0?'No matching learners.':matches.length===1?'1 matching learner.':matches.length+' matching learners — showing the best match; select another below if needed.'):(roster.length+' learner(s) in the selected class and stream. Type a name to preview.');return {q,matches,best:exact[0]||matches[0]};}
 function search(){clearTimeout(timer);const m=find();if(!m.q||!m.best){clearPreview();return;}if(current!==m.best.id)clearPreview();timer=setTimeout(()=>show(m.best),250);}
 input.addEventListener('input',search);form.addEventListener('submit',e=>{e.preventDefault();search();});form.addEventListener('change',e=>{if(e.target===input)return;clearTimeout(timer);cancel();if(e.target.name==='level'){if(form.elements.stream)form.elements.stream.value='';if(form.elements.assessment)form.elements.assessment.value='END OF TERM';}HTMLFormElement.prototype.submit.call(form);});
 document.getElementById('report-table').addEventListener('click',e=>{const a=e.target.closest('[data-preview]');if(!a||e.ctrlKey||e.metaKey||e.shiftKey)return;e.preventDefault();clearTimeout(timer);const l=roster.find(x=>x.id===Number(a.dataset.preview));if(l){show(l);panel.scrollIntoView({block:'start',behavior:'smooth'});}});
 document.getElementById('report-zoom').addEventListener('click',()=>pages.querySelectorAll('.preview-sheet').forEach(i=>i.classList.toggle('zoomed')));
 if(initial){find();const l=roster.find(x=>x.id===initial);if(l)show(l);}else search();
})();</script>'''


def render_report_search(level, cls, year, term, assess, stream='', initial_lid=None):
    stream = report_stream(stream) if level=='A-Level' else ''
    assess = 'END OF TERM' if level=='A-Level' else assess
    if level=='O-Level':
        for notice in sync_annual_promotions(cls,year,term,assess): flash(notice)
    ls = report_roster(level, cls, year, stream)
    results = (_o_report_data(ls[0]['id'],year,term,assess,results_only=True) or {}) if level=='O-Level' and ls else {}
    search_roster = [dict(id=l['id'], name=' '.join(((l['first_name'] or '')+' '+(l['last_name'] or '')).split()), preview=url_for('report_preview_data',lid=l['id'],year=year,term=term,assessment=assess), download=url_for('learner_pdf',lid=l['id'],year=year,term=term,assessment=assess)) for l in ls]
    return page('Report preview' if initial_lid else 'Report Cards', REPORT_SEARCH_BODY, level=level, cls=cls, year=year, years=list(ACADEMIC_YEARS), term=term, assess=assess, stream=stream, ls=ls, results=results, promotion_status=promotion_status, search_roster=search_roster, initial_lid=initial_lid, q=request.args.get('q','')[:200])


@app.route('/reports')
@login_required
def reports():
    level = request.args.get('level', 'O-Level')
    cls = selected_class(level, request.args.get('class_name'))
    year = selected_academic_year()
    return render_report_search(level, cls, year, request.args.get('term','TERM 1'), request.args.get('assessment','END OF TERM'), request.args.get('stream',''))

def school_address_lines():
    postal = (setting('school_postal_address') or '').strip()
    address = (setting('school_address') or '').strip()
    lines = []
    for value in (postal, address):
        for line in value.splitlines():
            line = line.strip()
            if line and line.casefold().rstrip(',') not in [x.casefold().rstrip(',') for x in lines]:
                lines.append(line)
    return lines

def school_telephone_lines():
    """Keep two telephone numbers per centred report line."""
    import re
    raw = (setting('school_phone') or setting('phone') or '').strip()
    raw = re.sub(r'^tel(?:ephone)?\s*:?\s*', '', raw, flags=re.I)
    numbers = [n.strip() for n in re.split(r'[/,;\n]+|\s+(?=\+?\d{9,})', raw) if n.strip()]
    return [('Tel: ' if i == 0 else '') + ' / '.join(numbers[i:i+2]) for i in range(0, len(numbers), 2)]

def _make_science_a_level_pdf(l, rows, comment, year, term):
    """Single-page Sciences report, following the reference card proportions."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    from reportlab.lib.enums import TA_LEFT, TA_CENTER
    from xml.sax.saxutils import escape
    from zoneinfo import ZoneInfo
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4, pageCompression=1)
    c.setTitle('SEESA A-Level Sciences Report Card')
    W,H=A4
    c.scale(W/1024,H/1450)
    def line(x,y,x2,y2,width=1.5):
        c.setLineWidth(width); c.line(x,1450-y,x2,1450-y2)
    def txt(s,x,y,size=19,font='Helvetica',align='left',maxw=None):
        s=str(s if s is not None else '')
        if maxw:
            while size>6 and c.stringWidth(s,font,size)>maxw: size-=.5
        c.setFont(font,size)
        (c.drawCentredString if align=='center' else c.drawRightString if align=='right' else c.drawString)(x,1450-y,s)
    def para(s,x,y,w,h,size=17,font='Helvetica',center=False,color='black'):
        from reportlab.lib.colors import toColor
        s=escape(str(s or '')).replace('\n','<br/>')
        while True:
            p=Paragraph(s,ParagraphStyle('arts',fontName=font,fontSize=size,leading=size*1.13,alignment=TA_CENTER if center else TA_LEFT,textColor=toColor(color)))
            _,ph=p.wrap(w,h)
            if ph<=h or size<=7: break
            size-=.5
        p.drawOn(c,x,1450-y-(h+ph)/2)
    def rect(x,y,w,h,fill=False,width=1.5):
        c.setLineWidth(width); c.rect(x,1450-y-h,w,h,stroke=1,fill=int(fill))
    badge=_resolve_badge_path()
    if badge:
        c.drawImage(ImageReader(badge),85,1450-177,width=124,height=150,preserveAspectRatio=True,anchor='c',mask='auto')
    txt(setting('school_name') or 'SEESA HIGH SCHOOL',554,65,57,'Times-Bold','center',740)
    addr=school_address_lines()
    contacts=addr+[('Email: '+(setting('school_email') or setting('email'))) if (setting('school_email') or setting('email')) else '']+school_telephone_lines()
    para('\n'.join(x for x in contacts if x),220,79,660,100,20,'Times-Italic',True)
    txt("'A' LEVEL END OF TERM ASSESSMENT REPORT CARD",510,200,25,'Times-Bold','center',840)
    line(85,206,928,206,3)
    txt('Name: '+str(l['first_name'])+' '+str(l['last_name'] or ''),85,229,21,'Helvetica-Bold',maxw=530)
    txt('Term: '+str(term or '').upper().replace('TERM','').strip(),623,229,22,'Times-Bold',maxw=110)
    txt('Year: '+str(year),750,229,22,'Times-Bold',maxw=180)
    txt('Class: '+str(l['class_name']),85,271,22,'Times-Bold',maxw=140)
    txt('Category: Sciences',229,271,22,'Times-Bold',maxw=215)
    tp=comment.get('total_points')
    txt('Total Point: '+('' if tp is None else str(tp)),467,271,22,'Times-Bold',maxw=205)
    txt('Combination: '+str(l['combination'] or ''),679,271,22,'Times-Bold',maxw=255)
    # Keep the complete printed Sciences subject list, even for unregistered subjects.
    template=[('General Paper','S101',1),('Subsidiary ICT','S850',2),('Sub Mathematics','S475/1',1),('Mathematics','P425',2),('Physics','P510',2),('Chemistry','P525',2),('Biology','P530',2),('Geography','P250',2),('Fine Art','P610',2),('Entrepreneurship','P230',2),('Economics','P220',2),('Agriculture','P515',2)]
    by={r['subject'].casefold():r for r in rows}
    groups=[]
    for name,code,n in template:
        r=by.get(name.casefold(),{})
        details=list(r.get('details') or [])
        for i in range(len(details),n): details.append(('',None,None,None))
        details=[((code if n==1 else f'{code}/{i+1}') if i<n else d[0],*d[1:]) for i,d in enumerate(details)]
        groups.append((name,r,details))
    printed={name.casefold() for name,_,_ in groups}
    groups.extend((r['subject'],r,list(r['details'])) for r in rows if r['subject'].casefold() not in printed and r.get('details'))
    xs=[85,242,310,390,470,543,615,847,937]
    top=279; head=65; bottom=807
    c.setFillColorRGB(0,0,0); rect(xs[0],top,xs[-1]-xs[0],head,True)
    headers=['Subject Name','CODES','MID\n(Out of 20)','END\n(Out of 80)','TOTAL\nMARKS\n(%)','GRADE',"SUBJECT TEACHER’S\nREMARKS",'TEACHER\nINITIALS']
    for i,s in enumerate(headers):
        para(s,xs[i]+4,top+3,xs[i+1]-xs[i]-8,head-6,17,'Times-Bold',True,'white')
        if i: c.setStrokeColorRGB(1,1,1); line(xs[i],top,xs[i],top+head,1); c.setStrokeColorRGB(0,0,0)
    c.setFillColorRGB(0,0,0)
    rh=(bottom-top-head)/sum(len(d) for _,_,d in groups)
    y=top+head
    def fmt(v):
        if v is None:return ''
        v=float(v)
        return f'{int(round(v)):02d}' if abs(v-round(v))<.05 else f'{v:.1f}'
    for name,r,details in groups:
        gh=rh*len(details)
        for i,s in [(0,name),(5,r.get('grade')),(6,r.get('description')),(7,r.get('initials'))]:
            para(s,xs[i]+5,y,xs[i+1]-xs[i]-10,gh,19 if i in (0,5) else 17,'Times-Bold' if i==5 else 'Helvetica',i!=0)
        for j,d in enumerate(details):
            yy=y+j*rh
            for i,s in enumerate([d[0],fmt(d[1]),fmt(d[2]),fmt(d[3])],1):
                para(s,xs[i]+2,yy,xs[i+1]-xs[i]-4,rh,17,'Helvetica',True)
            if j:line(xs[1],yy,xs[5],yy,1.4)
        y+=gh;line(xs[0],y,xs[-1],y)
    for x in xs:line(x,top+head,x,bottom)
    txt("Class Teacher's Remarks:",85,830,21,'Times-Bold');txt("Head Teacher's Remarks:",574,830,21,'Times-Bold')
    for x,w,n in [(86,433,3),(575,343,5)]:
        c.setDash(1,4)
        for j in range(n):line(x,865+j*22,x+w,865+j*22,.7)
        c.setDash()
    para(comment.get('teacher_comment'),88,835,430,63,17)
    para(comment.get('head_comment'),577,835,342,105,17)
    txt('Signature:..............................................',85,932,18,'Times-Roman')
    txt('Discipline/Conduct: '+str(comment.get('conduct') or ''),85,963,18,'Times-Roman',maxw=430)
    txt('Next term commences on: '+(setting('next_term_date') or '........................'),85,1004,18,'Times-Roman',maxw=455)
    txt('Project Work: '+str(comment.get('project_work') or ''),85,984,18,'Times-Roman',maxw=430)
    txt('Fees balance: '+(format_ugx(comment.get('fees_balance')) or '................................'),85,1045,18,'Times-Roman',maxw=450)
    txt('Signature',574,974,18,'Times-Roman');txt('........................................',574,1015,18,'Times-Roman');txt('Official Stamp',710,1044,20,'Times-Italic','center')
    fee=setting('school_fees_mobile_money') or setting('fees_mobile_money') or '................................'
    txt('SCHOOL FEES MOBILE MONEY NUMBER-'+fee,512,1070,20,'Times-Bold','center',850)
    gx=[92,241,303,452,936]; gy=[1080,1114,1161,1207,1254,1301,1356]
    levels=['Exceptional achievement','Outstanding performance','Satisfactory performance','Basic understanding','Elementary understanding']
    descriptors=['Demonstrates an exceptional level of competence by applying knowledge and skills in real life situations creatively.','Demonstrates a high level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates an adequate level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates a minimum level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates below the basic level of competency by applying the acquired knowledge and skills in real life situations.']
    gr=[['Score Range','Grade','Achievement Level','Descriptor']]+[[a,b,d,e] for a,b,d,e in zip(['80-100','70-79','60-69','50-59','0-49'],'ABCDE',levels,descriptors)]
    for x in gx:line(x,gy[0],x,gy[-1],.7)
    for yy in gy:line(gx[0],yy,gx[-1],yy,.7)
    for j,row in enumerate(gr):
        for i,s in enumerate(row):para(s,gx[i]+7,gy[j],gx[i+1]-gx[i]-14,gy[j+1]-gy[j],16,'Times-Bold' if j==0 or i in (1,2) else 'Times-Roman',i==1)
    now=datetime.now(ZoneInfo('Africa/Kampala'))
    txt('Printed on: '+now.strftime('%A, %B %d, %Y'),75,1422,17,'Helvetica-BoldOblique',maxw=330)
    txt('at: '+now.strftime('%I:%M:%S %p'),416,1422,17,'Helvetica-BoldOblique',maxw=145)
    txt('This report is valid with an official stamp',927,1422,18,'Helvetica-BoldOblique','right',360)
    c.showPage();c.save();out.seek(0);return out

def _make_arts_a_level_pdf(l, rows, comment, year, term):
    """Single-page Arts report, following the reference card proportions."""
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    from reportlab.lib.enums import TA_LEFT, TA_CENTER
    from xml.sax.saxutils import escape
    from zoneinfo import ZoneInfo
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4, pageCompression=1)
    c.setTitle('SEESA A-Level Arts Report Card')
    W,H=A4
    c.scale(W/1024,H/1450)
    def line(x,y,x2,y2,width=1.5):
        c.setLineWidth(width); c.line(x,1450-y,x2,1450-y2)
    def txt(s,x,y,size=19,font='Helvetica',align='left',maxw=None):
        s=str(s if s is not None else '')
        if maxw:
            while size>6 and c.stringWidth(s,font,size)>maxw: size-=.5
        c.setFont(font,size)
        (c.drawCentredString if align=='center' else c.drawRightString if align=='right' else c.drawString)(x,1450-y,s)
    def para(s,x,y,w,h,size=17,font='Helvetica',center=False,color='black'):
        from reportlab.lib.colors import toColor
        s=escape(str(s or '')).replace('\n','<br/>')
        while True:
            p=Paragraph(s,ParagraphStyle('arts',fontName=font,fontSize=size,leading=size*1.13,alignment=TA_CENTER if center else TA_LEFT,textColor=toColor(color)))
            _,ph=p.wrap(w,h)
            if ph<=h or size<=7: break
            size-=.5
        p.drawOn(c,x,1450-y-(h+ph)/2)
    def rect(x,y,w,h,fill=False,width=1.5):
        c.setLineWidth(width); c.rect(x,1450-y-h,w,h,stroke=1,fill=int(fill))
    badge=_resolve_badge_path()
    if badge:
        c.drawImage(ImageReader(badge),85,1450-177,width=124,height=150,preserveAspectRatio=True,anchor='c',mask='auto')
    txt(setting('school_name') or 'SEESA HIGH SCHOOL',554,65,57,'Times-Bold','center',740)
    addr=school_address_lines()
    contacts=addr+[('Email: '+(setting('school_email') or setting('email'))) if (setting('school_email') or setting('email')) else '']+school_telephone_lines()
    para('\n'.join(x for x in contacts if x),220,79,660,100,20,'Times-Italic',True)
    txt("'A' LEVEL END OF TERM ASSESSMENT REPORT CARD",510,200,25,'Times-Bold','center',840)
    line(85,206,928,206,3)
    txt('Name: '+str(l['first_name'])+' '+str(l['last_name'] or ''),85,229,21,'Helvetica-Bold',maxw=530)
    txt('Term: '+str(term or '').upper().replace('TERM','').strip(),623,229,22,'Times-Bold',maxw=110)
    txt('Year: '+str(year),750,229,22,'Times-Bold',maxw=180)
    txt('Class: '+str(l['class_name']),85,271,22,'Times-Bold',maxw=140)
    txt('Category: Arts',229,271,22,'Times-Bold',maxw=215)
    tp=comment.get('total_points')
    txt('Total Point: '+('' if tp is None else str(tp)),467,271,22,'Times-Bold',maxw=205)
    txt('Combination: '+str(l['combination'] or ''),679,271,22,'Times-Bold',maxw=255)
    # Keep the complete printed Arts subject list, even for unregistered subjects.
    template=[('General Paper','S101',1),('Subsidiary ICT','S850',2),('Sub Mathematics','S475/1',1),('Economics','P220',2),('History','P210',2),('Christian Religious Education','P245',2),('Islamic Religious Education','P235',2),('Geography','P250',2),('Fine Art','P610',2),('Entrepreneurship','P230',2),('Luganda','P360',2),('Literature in English','P310',2)]
    by={r['subject'].casefold():r for r in rows}
    groups=[]
    for name,code,n in template:
        r=by.get(name.casefold(),{})
        details=list(r.get('details') or [])
        for i in range(len(details),n): details.append(('',None,None,None))
        details=[(d[0] or (code if n==1 else f'{code}/{i+1}'),*d[1:]) for i,d in enumerate(details)]
        groups.append((name,r,details))
    printed={name.casefold() for name,_,_ in groups}
    groups.extend((r['subject'],r,list(r['details'])) for r in rows if r['subject'].casefold() not in printed and r.get('details'))
    xs=[85,242,310,390,470,543,615,847,937]
    top=279; head=65; bottom=807
    c.setFillColorRGB(0,0,0); rect(xs[0],top,xs[-1]-xs[0],head,True)
    headers=['Subject Name','CODES','MID\n(Out of 20)','END\n(Out of 80)','TOTAL\nMARKS\n(%)','GRADE',"SUBJECT TEACHER’S\nREMARKS",'TEACHER\nINITIALS']
    for i,s in enumerate(headers):
        para(s,xs[i]+4,top+3,xs[i+1]-xs[i]-8,head-6,17,'Times-Bold',True,'white')
        if i: c.setStrokeColorRGB(1,1,1); line(xs[i],top,xs[i],top+head,1); c.setStrokeColorRGB(0,0,0)
    c.setFillColorRGB(0,0,0)
    rh=(bottom-top-head)/sum(len(d) for _,_,d in groups)
    y=top+head
    def fmt(v):
        if v is None:return ''
        v=float(v)
        return f'{int(round(v)):02d}' if abs(v-round(v))<.05 else f'{v:.1f}'
    for name,r,details in groups:
        gh=rh*len(details)
        for i,s in [(0,name),(5,r.get('grade')),(6,r.get('description')),(7,r.get('initials'))]:
            para(s,xs[i]+5,y,xs[i+1]-xs[i]-10,gh,19 if i in (0,5) else 17,'Times-Bold' if i==5 else 'Helvetica',i!=0)
        for j,d in enumerate(details):
            yy=y+j*rh
            for i,s in enumerate([d[0],fmt(d[1]),fmt(d[2]),fmt(d[3])],1):
                para(s,xs[i]+2,yy,xs[i+1]-xs[i]-4,rh,17,'Helvetica',True)
            if j:line(xs[1],yy,xs[5],yy,1.4)
        y+=gh;line(xs[0],y,xs[-1],y)
    for x in xs:line(x,top+head,x,bottom)
    txt("Class Teacher's Remarks:",85,830,21,'Times-Bold');txt("Head Teacher's Remarks:",574,830,21,'Times-Bold')
    for x,w,n in [(86,433,3),(575,343,5)]:
        c.setDash(1,4)
        for j in range(n):line(x,865+j*22,x+w,865+j*22,.7)
        c.setDash()
    para(comment.get('teacher_comment'),88,835,430,63,17)
    para(comment.get('head_comment'),577,835,342,105,17)
    txt('Signature:..............................................',85,932,18,'Times-Roman')
    txt('Discipline/Conduct: '+str(comment.get('conduct') or ''),85,963,18,'Times-Roman',maxw=430)
    txt('Next term commences on: '+(setting('next_term_date') or '........................'),85,1004,18,'Times-Roman',maxw=455)
    txt('Project Work: '+str(comment.get('project_work') or ''),85,984,18,'Times-Roman',maxw=430)
    txt('Fees balance: '+(format_ugx(comment.get('fees_balance')) or '................................'),85,1045,18,'Times-Roman',maxw=450)
    txt('Signature',574,974,18,'Times-Roman');txt('........................................',574,1015,18,'Times-Roman');txt('Official Stamp',710,1044,20,'Times-Italic','center')
    fee=setting('school_fees_mobile_money') or setting('fees_mobile_money') or '................................'
    txt('SCHOOL FEES MOBILE MONEY NUMBER-'+fee,512,1070,20,'Times-Bold','center',850)
    gx=[92,241,303,452,936]; gy=[1080,1114,1161,1207,1254,1301,1356]
    levels=['Exceptional achievement','Outstanding performance','Satisfactory performance','Basic understanding','Elementary understanding']
    descriptors=['Demonstrates an exceptional level of competence by applying knowledge and skills in real life situations creatively.','Demonstrates a high level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates an adequate level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates a minimum level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates below the basic level of competency by applying the acquired knowledge and skills in real life situations.']
    gr=[['Score Range','Grade','Achievement Level','Descriptor']]+[[a,b,d,e] for a,b,d,e in zip(['80-100','70-79','60-69','50-59','0-49'],'ABCDE',levels,descriptors)]
    for x in gx:line(x,gy[0],x,gy[-1],.7)
    for yy in gy:line(gx[0],yy,gx[-1],yy,.7)
    for j,row in enumerate(gr):
        for i,s in enumerate(row):para(s,gx[i]+7,gy[j],gx[i+1]-gx[i]-14,gy[j+1]-gy[j],16,'Times-Bold' if j==0 or i in (1,2) else 'Times-Roman',i==1)
    now=datetime.now(ZoneInfo('Africa/Kampala'))
    txt('Printed on: '+now.strftime('%A, %B %d, %Y'),75,1422,17,'Helvetica-BoldOblique',maxw=330)
    txt('at: '+now.strftime('%I:%M:%S %p'),416,1422,17,'Helvetica-BoldOblique',maxw=145)
    txt('This report is valid with an official stamp',927,1422,18,'Helvetica-BoldOblique','right',360)
    c.showPage();c.save();out.seek(0);return out

# O-Level report card: fixed reference layout, with the full printed subject list.
O_REPORT_SUBJECTS = (
    ('112','English Language',('english','englishlanguage')),
    ('456','Mathematics',('math','maths','mathematics')),
    ('241','History & Pol Educ',('history','historyandpoliticaleducation','historypoliticaleducation','historyandpoliticaled','historypoleduc')),
    ('273','Geography',('geography',)), ('535','Physics',('physics',)),
    ('553','Biology',('biology',)), ('545','Chemistry',('chemistry',)),
    ('335','Luganda',('luganda',)), ('225','IRE',('ire','islamicreligiouseducation')),
    ('223','CRE',('cre','christianreligiouseducation')),
    ('845','Entrepreneurship',('entrepreneurship','entrepreneurshipeducation','ent')),
    ('336','Lugha Ya Kiswahili',('lughanafasihiyakiswahili','lughayakiswahili','kiswahili','swahili')),
    ('840','ICT',('ict','informationandcommunicationtechnology','informationcommunicationtechnology')),
    ('527','Agriculture',('agriculture','agriculturalscience')),
    ('612','Art & Design (IPS)',('artdesign','artanddesign','artdesignips','fineart','art')),
    ('208','Literature',('literature','literatureinenglish')),
    ('555','Physical Educ',('physicaleducation','physicaleduc','pe')),
)

def o_report_init():
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS o_exam_absences (learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE, subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE, assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE, paper INTEGER NOT NULL CHECK(paper BETWEEN 1 AND 3), PRIMARY KEY(learner_id,subject_id,assessment_id,paper))')
        c.execute('CREATE TABLE IF NOT EXISTS o_report_details (learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE, year INTEGER NOT NULL, term TEXT NOT NULL, assessment TEXT NOT NULL, result TEXT DEFAULT "", project_work TEXT DEFAULT "", fees_balance TEXT DEFAULT "", PRIMARY KEY(learner_id,year,term,assessment))')
        c.execute('CREATE TABLE IF NOT EXISTS o_report_initials (subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE, class_name TEXT NOT NULL, year INTEGER NOT NULL, term TEXT NOT NULL, initials TEXT NOT NULL, PRIMARY KEY(subject_id,class_name,year,term))')

def o_class_teacher_comment(total_identifier, gender="the learner"):
    """Python equivalent of modClassTeacherComment.bas: GetCompetencyDescription."""
    if total_identifier is None or total_identifier == "":
        return ""
    score = float(total_identifier)
    if score >= 90:
        return 'Achieved most or all competencies in the subjects exceptionally well. The learner is outstanding in most or all areas of the subjects.'
    if score >= 80:
        return 'Achieved most or all competencies exceedingly well. The learner is excellent in most or all areas of all subjects.'
    if score >= 70:
        return 'Achieved most but not all competencies well. The learner is very good in a number of areas in all subjects.'
    if score >= 60:
        return 'Achieved a good number of competencies in all subjects.'
    if score >= 50:
        return 'Achieved a basic number of competencies in all subjects.'
    if score >= 40:
        return 'Achieved the bare minimum number of competencies in the subjects, just enough to exhibit the required knowledge and skills.'
    if score >= 30:
        return 'Achieved a number of competencies but not enough to make ' + gender + ' competent across all subjects.'
    return 'Achieved very few or no competencies.'

def o_head_teacher_comment(total_identifier, gender="the learner"):
    """Python equivalent of modHeadTeacherComment.bas: GetHeadTeacherComment."""
    if total_identifier is None or total_identifier == "":
        return ""
    score = float(total_identifier)
    if score >= 90:
        return 'Excellent performance. Keep up the outstanding commitment, maintain humility, and continue serving as a positive example to others.'
    if score >= 80:
        return 'Very impressive performance. Continue working hard and strive to maintain this excellent standard in all your undertakings.'
    if score >= 70:
        return 'Very good performance. Remain focused, consistent, and aim even higher in the coming term.'
    if score >= 60:
        return 'Good progress has been demonstrated. Continue putting in consistent effort to achieve even better results.'
    if score >= 45:
        return 'Fair performance. Greater commitment, regular practice, and determination will lead to improved achievement.'
    if score >= 36:
        return 'There is potential for improvement. ' + 'Work harder, seek guidance where necessary, and remain committed to your studies.'
    if score >= 30:
        return 'Performance is below expectation. ' + 'More effort, discipline, and regular attendance are required to achieve better outcomes.'
    return 'Performance is unsatisfactory. ' + 'A renewed commitment to learning, discipline, and consistent hard work is strongly encouraged.'


def o_report_grade(mark):
    if mark is None: return '', ''
    # O-Level percentage bands; a recorded zero remains E and missing marks remain blank.
    for threshold, grade, label in ((80,'A','Exceptional'),(70,'B','Outstanding'),(55,'C','Satisfactory'),(44,'D','Basic'),(0,'E','Elementary')):
        if mark >= threshold: return grade,label
    return '', ''

def o_subject_absent(sid, byid, scores, absences, lid, sets, class_name='S.3'):
    """Missing required papers and legacy explicit ABS entries mean absence."""
    count = effective_paper_count('O-Level',class_name,byid[sid])
    for a in sets:
        row = scores.get((lid,sid,a))
        if any((lid,sid,a,p) in absences or row is None or row['paper'+str(p)] is None
               for p in range(1,count+1)):
            return True
    return False


def o_overall_result(ids, required, byid, scores, absences, lid, assessment, class_name, values):
    """Subject-only O-Level result. Absence takes priority over curriculum checks.
    S.1/S.2 require the nine core subjects and at least two electives, with no elective maximum; S.3/S.4 require 9 subjects.
    End-of-term subject grades retain the existing MID TERM 20% / END OF TERM 80% calculation.
    """
    junior = o_junior(class_name)
    ids = set(ids) & byid.keys()
    sets = ('MID TERM','END OF TERM') if assessment=='END OF TERM' else (assessment,)
    if not ids:
        return '4'
    if any(o_subject_absent(sid, byid, scores, absences, lid, sets, class_name) for sid in ids):
        return '4'
    expected = len(ids) if junior else 9
    groups = {o_group(byid[sid]['name']) for sid in ids}
    distinct = {o_group(byid[sid]['name']) or o_key(byid[sid]['name']) for sid in ids}
    electives = distinct - required
    if len(ids) != expected or len(distinct) != expected or not required <= groups or (len(electives)<2 if junior else len(electives)!=2):
        return '2'
    grades = [o_report_grade(values(lid,sid)[2])[0] for sid in ids]
    if any(g not in ('A','B','C','D','E') for g in grades): return '4'
    return '1' if any(g in ('A','B','C','D') for g in grades) else '3'


def promotion_status(class_name, result):
    """Port of modPerformanceStatus.bas; applies only to S.1–S.4."""
    number = {'s1':1,'s2':2,'s3':3,'s4':4}.get(o_key(class_name))
    if number is None or result is None or not str(result).strip():
        return None
    try:
        value = float(result)
    except (TypeError, ValueError, OverflowError):
        return 'INVALID RESULT'
    if value in (1,2): return f'PROMOTED TO S. {number+1}'
    if value == 3: return f'PROMOTED TO S. {number+1} ON PROBATION'
    if value == 4: return f'ADVISED TO REPEAT S. {number}'
    return 'INVALID RESULT'


def promotion_period(term, assessment):
    return str(term).strip().upper() == 'TERM 3' and str(assessment).strip().upper() == 'END OF TERM'


def sync_annual_promotions(cls, year, term, assessment):
    """Create next-year registrations once, without moving or copying assessment records.
    The audit log is only for idempotence; there are no cascading links between years.
    A later mark correction never deletes or modifies an existing next-year registration.
    """
    if not promotion_period(term,assessment) or cls not in ('S.1','S.2','S.3','S.4') or int(year)+1 not in ACADEMIC_YEARS:
        return []
    year=int(year); next_year=year+1; target='S.'+str(int(cls[-1])+1)
    next_level='A-Level' if target=='S.5' else 'O-Level'
    notices=[]
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        roster=c.execute("SELECT * FROM learners WHERE year=? AND level='O-Level' AND class_name=? AND active=1 ORDER BY id",(year,cls)).fetchall()
        if not roster: return notices
        results=_o_report_data(roster[0]['id'],year,'TERM 3','END OF TERM',results_only=True,connection=c) or {}
        logged={r[0] for r in c.execute('SELECT source_id FROM annual_promotion_log WHERE source_year=?',(year,))}
        catalogue=o_catalog(c) if next_level=='O-Level' else []
        for i,l in enumerate(roster,1):
            promotion_processing_step(i,len(roster))
            lid=l['id']; result=str(results.get(lid,'')); name=(l['first_name']+' '+(l['last_name'] or '')).strip()
            if lid in logged:
                if result=='4': notices.append(name+': result now advises repetition; review the already-created next-year registration manually.')
                continue
            if result not in ('1','2','3'): continue
            # A registration already made independently must not be changed or duplicated.
            if l['lin']:
                existing=c.execute('SELECT * FROM learners WHERE lin=? AND year=?',(l['lin'],next_year)).fetchone()
            else:
                existing=c.execute("SELECT * FROM learners WHERE year=? AND upper(trim(first_name||' '||coalesce(last_name,'')))=upper(?) ORDER BY id LIMIT 1",(next_year,name)).fetchone()
            if existing:
                if not l['lin'] or existing['class_name']!=target or existing['level']!=next_level or not existing['active']:
                    notices.append(name+': existing next-year registration needs review; no duplicate was created.')
                    continue
                new_id=existing['id']
            else:
                new_id=c.execute("""INSERT INTO learners(level,class_name,stream,admission_no,index_no,first_name,last_name,gender,year,combination,guardian,phone,active,ple_index_no,ple_year,lin)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)""", (next_level,target,l['stream'] if next_level=='O-Level' else '',l['admission_no'],l['index_no'] if next_level=='O-Level' else '',l['first_name'],l['last_name'],l['gender'],next_year,'',l['guardian'],l['phone'],l['ple_index_no'],l['ple_year'],l['lin'])).lastrowid
                if next_level=='O-Level':
                    # Rebuild target compulsory subjects and retain only the previous electives.
                    previous_required=set(O_CORE if o_junior(cls) else list(O_CORE)[:7])
                    target_required=set(O_CORE if o_junior(target) else list(O_CORE)[:7])
                    source_ids={r[0] for r in c.execute('SELECT subject_id FROM learner_subjects WHERE learner_id=?',(lid,))}
                    if not source_ids:
                        source_ids={r[0] for r in c.execute("SELECT DISTINCT m.subject_id FROM marks m JOIN assessments a ON a.id=m.assessment_id WHERE m.learner_id=? AND a.year=? AND a.term='TERM 3' AND a.assessment IN ('MID TERM','END OF TERM')",(lid,year))}
                    core=[]
                    for group in target_required:
                        candidates=[r['id'] for r in catalogue if r['group']==group]
                        if len(candidates)==1: core.extend(candidates)
                    electives=[r['id'] for r in catalogue if r['id'] in source_ids and r['group'] not in previous_required and r['group'] not in target_required]
                    if o_junior(target):
                        o_save(c,new_id,core+electives)
                        if len(core)!=len(target_required) or len(electives)<2:
                            notices.append(name+': review next-year subject selection.')
                    elif o_junior(cls):
                        # Preserve two selected electives only when the choice is unambiguous.
                        o_save(c,new_id,core+(electives if len(electives)==2 else []))
                        if len(electives)!=2 or len(core)!=len(target_required):
                            notices.append(name+': select two S.3 electives in the new academic year.')
                    else:
                        o_save(c,new_id,core+(electives if len(electives)<=2 else []))
                        if len(core)!=len(target_required) or len(electives)!=2:
                            notices.append(name+': review next-year subject selection.')
            c.execute('INSERT INTO annual_promotion_log VALUES(?,?,?,?,?,?,?)',(lid,year,next_year,target,result,new_id,datetime.now().isoformat(timespec='seconds')))
    return notices


def _o_report_data(lid, year, term, assessment, results_only=False, class_cache=None, connection=None):
    with (nullcontext(connection) if connection is not None else db()) as c:
        l=c.execute("SELECT * FROM learners WHERE id=? AND level='O-Level' AND active=1 AND year=?",(lid,year)).fetchone()
        if not l: return None
        cls=l['class_name']
        cache_key=(cls,year,term,assessment)
        snapshot=class_cache.get(cache_key) if class_cache is not None else None
        if snapshot is None:
            roster=c.execute("SELECT id FROM learners WHERE active=1 AND level='O-Level' AND class_name=? AND year=?",(cls,year)).fetchall()
            subjects=c.execute("SELECT * FROM subjects WHERE level='O-Level' ORDER BY active DESC,id").fetchall()
            chosen={r['id']:set() for r in roster}
            for r in c.execute("SELECT ls.learner_id,ls.subject_id FROM learner_subjects ls JOIN learners l ON l.id=ls.learner_id JOIN subjects s ON s.id=ls.subject_id WHERE l.active=1 AND l.level='O-Level' AND l.class_name=? AND l.year=? AND s.level='O-Level'",(cls,year)): chosen[r['learner_id']].add(r['subject_id'])
            sets=('MID TERM','END OF TERM') if assessment=='END OF TERM' else (assessment,)
            scores={}
            for r in c.execute("SELECT m.*,a.assessment FROM marks m JOIN assessments a ON a.id=m.assessment_id JOIN learners l ON l.id=m.learner_id WHERE a.level='O-Level' AND a.class_name=? AND a.year=? AND a.term=? AND l.active=1 AND l.level='O-Level' AND l.class_name=? AND l.year=?",(cls,year,term,cls,year)):
                if r['assessment'] in sets: scores[r['learner_id'],r['subject_id'],r['assessment']]=r
            absences={(r['learner_id'],r['subject_id'],r['assessment'],r['paper']) for r in c.execute("SELECT x.*,a.assessment FROM o_exam_absences x JOIN assessments a ON a.id=x.assessment_id WHERE a.level='O-Level' AND a.class_name=? AND a.year=? AND a.term=?",(cls,year,term)) if r['assessment'] in sets}
            initials=teacher_initials_for(c,'O-Level',cls,year,term)
            snapshot=(roster,subjects,chosen,sets,scores,absences,initials)
            if class_cache is not None: class_cache[cache_key]=snapshot
        else:
            roster,subjects,chosen,sets,scores,absences,initials=snapshot
        comment=meta=None
        if not results_only:
            aid=c.execute("SELECT id FROM assessments WHERE level='O-Level' AND class_name=? AND year=? AND term=? AND assessment=?",(cls,year,term,assessment)).fetchone()
            comment=c.execute('SELECT * FROM comments WHERE learner_id=? AND assessment_id=?',(lid,aid[0])).fetchone() if aid else None
            meta=c.execute('SELECT * FROM o_report_details WHERE learner_id=? AND year=? AND term=? AND assessment=?',(lid,year,term,assessment)).fetchone()
    byid={s['id']:s for s in subjects}
    required=set(O_CORE if o_junior(cls) else list(O_CORE)[:7])
    offered_key=('offered',cache_key)
    offered_ids=class_cache.get(offered_key) if class_cache is not None else None
    if offered_ids is None:
        core_ids={sid for sid,sub in byid.items() if sub['active'] and o_group(sub['name']) in required}
        historical={i:set() for i in chosen}
        for (i,sid,period),v in scores.items():
            if i in historical and any(v[f'paper{p}'] is not None for p in (1,2,3)):
                historical[i].add(sid)
        if o_junior(cls):
            offered_ids={i:ids | core_ids for i,ids in chosen.items()}
        else:
            offered_ids={i:ids | core_ids | (historical[i] if not ids else set()) for i,ids in chosen.items()}
        if class_cache is not None: class_cache[offered_key]=offered_ids
    def offered(i): return offered_ids[i]
    def mark(i,sid,a):
        r=scores.get((i,sid,a)); s=byid.get(sid)
        if not r or not s: return None
        vals=[float(r[f'paper{p}']) for p in range(1,effective_paper_count('O-Level',cls,s)+1) if r[f'paper{p}'] is not None]
        return sum(vals)/len(vals) if vals else None
    def values(i,sid):
        if assessment=='END OF TERM':
            m,e=mark(i,sid,'MID TERM'),mark(i,sid,'END OF TERM')
            m=None if m is None else m*.2; e=None if e is None else e*.8
            return m,e,(m or 0)+(e or 0) if m is not None or e is not None else None
        v=mark(i,sid,assessment)
        return (v*.2 if v is not None and assessment=='MID TERM' else None),None,v
    def result(i):
        return o_overall_result(offered(i) if o_junior(cls) else chosen[i] or offered(i), required, byid, scores, absences, i, assessment, cls, values)
    if results_only:
        return {r['id']:result(r['id']) for r in roster}
    def average(i):
        ids=offered(i)
        vals=[values(i,sid)[2] for sid in ids]
        return sum(v or 0 for v in vals)/len(ids) if ids and any(v is not None for v in vals) else None
    averages_key=('averages',cache_key)
    averages=class_cache.get(averages_key) if class_cache is not None else None
    if averages is None:
        averages={r['id']:average(r['id']) for r in roster}
        if class_cache is not None: class_cache[averages_key]=averages
    avg=averages[lid]
    rank_key=('sorted_averages',cache_key)
    ranked=class_cache.get(rank_key) if class_cache is not None else None
    if ranked is None:
        ranked=sorted(v for v in averages.values() if v is not None)
        if class_cache is not None: class_cache[rank_key]=ranked
    pos=1+len(ranked)-bisect_right(ranked,avg+1e-8) if avg is not None else None
    ids=offered(lid); rows=[]; used=set()
    for code,name,aliases in O_REPORT_SUBJECTS:
        candidates=[s for s in subjects if o_key(s['name']) in aliases and s['id'] not in used]
        s=next((s for s in candidates if s['id'] in ids),candidates[0] if candidates else None)
        sid=s['id'] if s else None
        if sid is not None: used.add(sid)
        rows.append((code,name,sid))
    # Include additional registered subjects (e.g. Arabic) without dropping template rows.
    for s in subjects:
        if s['id'] in ids and s['id'] not in used: rows.append((s['code'] or '',s['name'],s['id']))
    output=[]
    for code,name,sid in rows:
        if sid not in ids: output.append((code,name,None,None,None,'','','')); continue
        mid,end,total=values(lid,sid); grade,desc=o_report_grade(total)
        if o_subject_absent(sid, byid, scores, absences, lid, sets, cls):
            grade,desc='','Missed Assessment'
        elif total is None: desc=''
        output.append((code,name,mid,end,total,grade,desc,initials.get(sid,'')))
    _,overall=o_report_grade(avg)
    return l,output,dict(average=avg,position=pos,count=len(roster),overall=overall+' Performance' if overall else '',teacher_comment=o_class_teacher_comment(avg),head_comment=o_head_teacher_comment(avg),conduct=comment['conduct'] or '' if comment else '',result=result(lid),project_work=meta['project_work'] if meta else '',fees_balance=meta['fees_balance'] if meta else '')

def o_report_position_total(class_name, actual_count):
    # Fixed report denominators; actual class ranking and database counts are unchanged.
    key = ''.join(ch for ch in str(class_name or '').upper() if ch.isalnum())
    return {'S1': 140, 'S2': 130, 'S3': 110, 'S4': 120}.get(key, actual_count)

def _make_o_level_pdf(l, rows, meta, year, term, assessment):
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    from reportlab.lib.enums import TA_LEFT,TA_CENTER
    from xml.sax.saxutils import escape
    from zoneinfo import ZoneInfo
    out=io.BytesIO(); c=canvas.Canvas(out,pagesize=A4,pageCompression=1); c.setTitle('SEESA O-Level Assessment Report Card')
    W,H=A4; c.scale(W/1024,H/1450)
    def line(x,y,x2,y2,w=1.2):
        c.setLineWidth(w); c.line(x,1450-y,x2,1450-y2)
    def txt(s,x,y,size=19,font='Helvetica',align='left',maxw=None):
        s=str(s if s is not None else '')
        if maxw:
            while size>7 and c.stringWidth(s,font,size)>maxw: size-=.5
        c.setFont(font,size); (c.drawCentredString if align=='center' else c.drawRightString if align=='right' else c.drawString)(x,1450-y,s)
    def para(s,x,y,w,h,size=17,font='Helvetica',center=False,top=False):
        s=escape(str(s or '')).replace('\n','<br/>')
        while True:
            p=Paragraph(s,ParagraphStyle('o',fontName=font,fontSize=size,leading=size*1.10,alignment=TA_CENTER if center else TA_LEFT))
            _,ph=p.wrap(w,h)
            if ph<=h or size<=7: break
            size-=.5
        p.drawOn(c,x,1450-y-ph if top else 1450-y-(h+ph)/2)
    def shade(x,y,w,h):
        c.setFillGray(.74); c.rect(x,1450-y-h,w,h,stroke=0,fill=1); c.setFillGray(0)
    badge=_resolve_badge_path()
    if badge: c.drawImage(ImageReader(badge),100,1450-208,width=140,height=160,preserveAspectRatio=True,anchor='c',mask='auto')
    txt(setting('school_name') or 'SEESA HIGH SCHOOL',566,96,57,'Times-Bold','center',700)
    contacts=[(a,'Times-Italic') for a in school_address_lines()]
    email=setting('school_email') or setting('email')
    if email: contacts.append(('Email: '+email,'Times-Italic'))
    contacts.extend((a,'Times-BoldItalic') for a in school_telephone_lines())
    step=min(19,96/max(1,len(contacts))); yy=127
    for val,font in contacts:
        txt(val,556,yy,18,font,'center',650); yy+=step
    txt("'O' LEVEL "+assessment+" ASSESSMENT REPORT CARD",512,246,25,'Times-Bold','center',835);line(93,250,928,250,3)
    txt('Name: '+(l['first_name']+' '+(l['last_name'] or '')).strip(),98,272,21,'Helvetica-Bold',maxw=490)
    txt('Term: '+str(term).replace('TERM','').strip(),610,272,22,'Times-Bold',maxw=120);txt('Year: '+str(year),746,272,22,'Times-Bold')
    txt('Class: '+l['class_name'],98,308,22,'Times-Bold',maxw=130);txt("Learner's ID: "+str(l['lin'] or ''),236,308,21,'Times-Bold',maxw=400)
    p=meta['position']; suffix='th' if p is None or 11<=p%100<=13 else {1:'st',2:'nd',3:'rd'}.get(p%10,'th')
    display_count = o_report_position_total(l['class_name'], meta['count'])
    txt('Position: '+(f'{p}{suffix} Out Of {display_count}' if p else '—'),922,308,21,'Times-Bold','right',300)
    status=promotion_status(l['class_name'],meta['result']) if promotion_period(term,assessment) else None
    offset=30 if status else 0
    xs=[95,295,363,430,493,557,842,927]; top=319; hh=39; bottom=841-offset; rh=(bottom-top-hh)/max(1,len(rows))
    shade(xs[0],top,xs[-1]-xs[0],hh)
    for i,s in enumerate(['SUBJECT','MID\n(X/20)','END\n(X/80)','TOTAL\n(X/100)','GRADE','DESCRIPTOR','TEACHER\nINITIALS']): para(s,xs[i]+5,top,xs[i+1]-xs[i]-10,hh,13 if i==4 else 15,'Times-Bold' if i in (0,5) else 'Helvetica-Bold',i!=0)
    for x in xs:line(x,top,x,bottom)
    line(xs[0],top,xs[-1],top);line(xs[0],top+hh,xs[-1],top+hh)
    def fmt(n): return '' if n is None else str(int(n+.5))
    for j,(code,name,mid,end,total,grade,desc,initials) in enumerate(rows):
        y=top+hh+j*rh
        for i,s in enumerate([(code+' '+name).strip(),fmt(mid),fmt(end),fmt(total),grade,desc,initials]):
            para(s,xs[i]+5,y,xs[i+1]-xs[i]-10,rh,min(19,rh*.78),'Helvetica-Bold' if i in (3,4) else 'Times-Roman' if i==5 else 'Helvetica',i!=0)
        line(xs[0],y+rh,xs[-1],y+rh)
    shade(95,841-offset,832,65+offset)
    for y in (841,873,906):line(95,y-offset,927,y-offset)
    for x in (95,493,927):line(x,841-offset,x,906-offset)
    line(430,841-offset,430,873-offset)
    txt('Average Total Mark',262,863-offset,22,'Times-Bold','center',320);txt('' if meta['average'] is None else f"{meta['average']:.2f}",461,864-offset,19,'Helvetica-Bold','center',59)
    txt('Result  '+str(meta['result'] or ''),500,863-offset,21,'Times-Bold',maxw=170);txt('Project Work  '+str(meta['project_work'] or ''),681,863-offset,20,'Times-Bold',maxw=239)
    txt('Overall Descriptor',294,895-offset,22,'Times-Bold','center');txt(meta['overall'],499,896-offset,19,'Helvetica-Bold',maxw=420)
    if status:
        line(95,906,927,906)
        for x in (95,927): line(x,906-offset,x,906)
        txt('PROMOTIONAL STATUS: '+status,511,899,20,'Times-Bold','center',812)
    txt("Class Teacher's Remarks:",98,925,20,'Times-Bold');txt("Head Teacher's Remarks:",564,925,20,'Times-Bold')
    for x,w,n,remark in [(96,420,3,meta['teacher_comment']),(565,346,6,meta['head_comment'])]:
        if remark: continue
        c.setDash(1,4)
        for j in range(n):line(x,950+j*22,x+w,950+j*22,.6)
        c.setDash()
    para(meta['teacher_comment'],96,930,421,69,18,top=True);para(meta['head_comment'],565,930,347,122,18,top=True)
    txt('Signature:........................................',98,1036,17,'Times-Roman');txt('Discipline/Conduct: '+(conduct_label(meta['conduct']) or ''),98,1071,18,'Times-Roman',maxw=445)
    txt('Next term commences on: '+(setting('next_term_date') or '........................'),98,1100,18,'Times-Roman',maxw=453)
    txt('Fees balance: '+(format_ugx(meta['fees_balance']) or '........................'),98,1130,18,'Times-Roman',maxw=445)
    txt('Signature',567,1076,18,'Times-Roman');txt('................................................',567,1115,18,'Times-Roman');txt('Official Stamp',705,1131,18,'Times-Italic','center')
    txt('SCHOOL FEES MOBILE MONEY NUMBER-'+(setting('school_fees_mobile_money') or setting('fees_mobile_money') or '........................'),512,1151,18,'Times-Bold','center',835)
    gx=[96,240,297,439,902]; gy=[1158,1185,1218,1251,1284,1317,1352]
    levels=['Exceptional','Outstanding','Satisfactory','Basic','Elementary']
    descriptors=['Demonstrates an exceptional level of competence by applying knowledge and skills in real life situations creatively.','Demonstrates a high level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates an adequate level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates a minimum level of competency by applying the acquired knowledge and skills in real life situations.','Demonstrates below the basic level of competency by applying the acquired knowledge and skills in real life situations.']
    table=[['Identifier Range','Grade','Achievement Level','Descriptor']]+list(zip(['80-100','70-79.9','55-69.9','44-54.9','01-43.9'],'ABCDE',levels,descriptors))
    for x in gx:line(x,gy[0],x,gy[-1],.65)
    for y in gy:line(gx[0],y,gx[-1],y,.65)
    for j,row in enumerate(table):
        for i,s in enumerate(row):para(s,gx[i]+7,gy[j],gx[i+1]-gx[i]-14,gy[j+1]-gy[j],14 if i==3 else 15,'Times-Bold' if j==0 or i in (1,2) else 'Times-Roman',i==1)
    now=datetime.now(ZoneInfo('Africa/Kampala'));txt('Printed on: '+now.strftime('%A, %B %d, %Y'),104,1390,17,'Helvetica-BoldOblique',maxw=330);txt('at: '+now.strftime('%I:%M:%S %p'),447,1390,17,'Helvetica-BoldOblique',maxw=140);txt('This report is valid with an official stamp',929,1390,17,'Helvetica-BoldOblique','right',345)
    c.showPage();c.save();out.seek(0);return out

# O-Level supplementary report entries. Retain the existing assessment-specific
# storage so historical records remain compatible and other remarks are untouched.
CONDUCT_CHOICES = ('Very Good', 'Good', 'Fair', 'Poor')
PROJECT_GRADES = ('A', 'B', 'C', 'D', 'E')

def conduct_label(value):
    value = str(value or '').strip()
    return next((x for x in CONDUCT_CHOICES if x.casefold()==value.casefold()), value)

def parse_ugx(value):
    value = str(value if value is not None else '').strip()
    if not value:
        return ''
    value = re.sub(r'^UGX\s*\.?\s*', '', value, flags=re.I)
    value = re.sub(r'\s*/=\s*$', '', value).strip()
    if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', value):
        raise ValueError('Enter a whole, non-negative amount in Uganda shillings.')
    digits = value.replace(',', '')
    if len(digits)>15:
        raise ValueError('Fees balance is too large.')
    return str(int(digits))

def format_ugx(value):
    try:
        amount = parse_ugx(value)
        return f'Ugx. {int(amount):,}/=' if amount else ''
    except ValueError:
        # Do not silently discard older manually entered values.
        return str(value or '').strip()

def ugx_input(value):
    try:
        amount = parse_ugx(value)
        return f'{int(amount):,}' if amount else ''
    except ValueError:
        return str(value or '').strip()

@app.route('/reports/supplementary', methods=['GET','POST'])
@login_required
def o_report_extras():
    year = selected_academic_year()
    level = request.values.get('level','')
    cls = request.values.get('class_name','')
    classes = classes_for_level(level)
    term = request.values.get('term','TERM 1')
    sets = academic_options('set')
    assessment = request.values.get('assessment', 'END OF TERM' if 'END OF TERM' in sets else (sets[0] if sets else ''))
    ready = bool(level in LEVEL_CLASSES and cls in classes and term in ('TERM 1','TERM 2','TERM 3') and assessment in sets)
    if request.method == 'POST' and not ready:
        abort(400, description='Choose a valid level, class, term and assessment.')
    if cls not in classes: cls = ''
    back = url_for('o_report_extras', level=level, class_name=cls, year=year, term=term, assessment=assessment)
    if request.method=='POST':
        lid=request.form.get('learner_id',type=int)
        keys=set(request.form) & {'conduct','project_work','fees_balance'}
        with db() as c:
            learner=c.execute("SELECT id FROM learners WHERE id=? AND active=1 AND level=? AND class_name=? AND year=?",(lid,level,cls,year)).fetchone()
        if not learner or not keys:
            abort(400, description='Invalid learner or report fields.')
        try:
            values={}
            if 'conduct' in keys:
                values['conduct']=conduct_label(request.form['conduct'])
                if values['conduct'] and values['conduct'] not in CONDUCT_CHOICES:
                    raise ValueError('Select a valid conduct rating.')
            if 'project_work' in keys:
                values['project_work']=request.form['project_work'].strip().upper()
                if values['project_work'] and values['project_work'] not in PROJECT_GRADES:
                    raise ValueError('Select a valid project work grade.')
            if 'fees_balance' in keys:
                values['fees_balance']=parse_ugx(request.form['fees_balance'])
        except ValueError as exc:
            flash(str(exc)); return redirect(back)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if 'conduct' in values:
                c.execute('INSERT OR IGNORE INTO assessments(level,class_name,year,term,assessment) VALUES(?,?,?,?,?)',(level,cls,year,term,assessment))
                aid=c.execute('SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=?',(level,cls,year,term,assessment)).fetchone()[0]
                c.execute('INSERT INTO comments(learner_id,assessment_id,conduct) VALUES(?,?,?) ON CONFLICT(learner_id,assessment_id) DO UPDATE SET conduct=excluded.conduct',(lid,aid,values['conduct']))
            for field in ('project_work','fees_balance'):
                if field in values:
                    c.execute(f'INSERT INTO o_report_details(learner_id,year,term,assessment,{field}) VALUES(?,?,?,?,?) ON CONFLICT(learner_id,year,term,assessment) DO UPDATE SET {field}=excluded.{field}',(lid,year,term,assessment,values[field]))
        flash('Report details saved.')
        return redirect(back)
    with db() as c:
        rows=c.execute('''SELECT l.id,l.first_name,l.last_name,l.lin,COALESCE(co.conduct,'') AS conduct,COALESCE(d.project_work,'') AS project_work,COALESCE(d.fees_balance,'') AS fees_balance
            FROM learners l LEFT JOIN assessments a ON a.level=l.level AND a.class_name=l.class_name AND a.year=l.year AND a.term=? AND a.assessment=?
            LEFT JOIN comments co ON co.learner_id=l.id AND co.assessment_id=a.id
            LEFT JOIN o_report_details d ON d.learner_id=l.id AND d.year=l.year AND d.term=? AND d.assessment=?
            WHERE l.active=1 AND l.level=? AND l.class_name=? AND l.year=? ORDER BY l.first_name COLLATE NOCASE,l.last_name COLLATE NOCASE,l.id''',(term,assessment,term,assessment,level,cls,year)).fetchall() if ready else []
    return page('Conduct / Fees / Project Work', r'''<h1>Conduct / Fees / Project Work</h1>
<section class="panel"><form method="get" action="{{url_for('o_report_extras')}}" class="grid">
<div><label for="extra-year">Academic year</label><select id="extra-year" name="year">{% for y in years %}<option value="{{y}}" {{'selected' if y==year}}>{{y}}</option>{% endfor %}</select></div>
<div><label for="extra-level">Level</label><select id="extra-level" name="level"><option value="">Select level</option>{% for x in ['O-Level','A-Level'] %}<option value="{{x}}" {{'selected' if x==level}}>{{x}}</option>{% endfor %}</select></div>
<div><label for="extra-class">Class</label><select id="extra-class" name="class_name" {{'disabled' if not classes}}><option value="">Select class</option>{% for x in classes %}<option value="{{x}}" {{'selected' if x==cls}}>{{x}}</option>{% endfor %}</select></div>
<div><label>Term</label><select name="term">{% for x in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if x==term}}>{{x}}</option>{% endfor %}</select></div>
<div><label>Assessment</label><select name="assessment">{% for x in academic_sets %}<option value="{{x}}" {{'selected' if x==assessment}}>{{x}}</option>{% endfor %}</select></div><span data-auto="load"></span></form><p class="muted">Academic year applies throughout the system. Select a level and class to load learners automatically.</p></section>
{% if ready %}<section class="panel"><h3>{{level}} — {{cls}} — {{year}} — {{term}} — {{assessment}}</h3><p class="muted">{{rows|length}} learner(s). Changes save automatically. Enter fees as whole shillings, for example 400000.</p>
<style>.extra-table{min-width:860px;width:100%;border-collapse:collapse}.extra-table th,.extra-table td{border:1px solid #d7e0e8;padding:8px;vertical-align:middle}.extra-table th{white-space:nowrap}.extra-table select{min-width:100px;width:100%;margin:0}.extra-table .ugx-field{display:flex;align-items:center;gap:5px;white-space:nowrap}.extra-table .ugx-field input{min-width:100px;width:100%;text-transform:none;margin:0}.extra-table .save-state{font-size:11px;min-width:105px}.extra-table .save-state a{display:block;margin-top:5px}.extra-table .learner-name{min-width:175px}.extra-table .num{text-align:center}.extra-table td form{margin:0}</style>
{% if rows %}<div class="tablewrap" style="overflow-x:auto"><table class="extra-table"><thead><tr><th scope="col">NO.</th><th scope="col">LEARNER'S NAME</th><th scope="col">CONDUCT</th><th scope="col">PROJECT WORK</th><th scope="col">FEES BALANCE</th><th scope="col">STATUS</th></tr></thead><tbody>
{% for r in rows %}<tr><td class="num">{{loop.index}}</td><td class="learner-name"><strong>{{r.first_name}} {{r.last_name}}</strong></td>
<td><select form="extra-{{r.id}}" aria-label="Conduct for {{r.first_name}} {{r.last_name}}" name="conduct"><option value="">Select</option>{% if r.conduct and conduct_label(r.conduct) not in conducts %}<option selected value="{{r.conduct}}">{{r.conduct}} (existing)</option>{% endif %}{% for x in conducts %}<option value="{{x}}" {{'selected' if conduct_label(r.conduct)==x}}>{{x}}</option>{% endfor %}</select></td>
<td><select form="extra-{{r.id}}" aria-label="Project work for {{r.first_name}} {{r.last_name}}" name="project_work"><option value="">Select</option>{% if r.project_work and r.project_work.upper() not in grades %}<option selected value="{{r.project_work}}">{{r.project_work}} (existing)</option>{% endif %}{% for x in grades %}<option value="{{x}}" {{'selected' if r.project_work.upper()==x}}>{{x}}</option>{% endfor %}</select></td>
<td><div class="ugx-field"><span>Ugx.</span><input form="extra-{{r.id}}" aria-label="Fees balance for {{r.first_name}} {{r.last_name}}" name="fees_balance" data-ugx inputmode="numeric" autocomplete="off" value="{{ugx_input(r.fees_balance)}}" placeholder="400,000" pattern="(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4})"><span>/=</span></div></td>
<td class="save-state"><form id="extra-{{r.id}}" method="post" action="{{back}}"><input type="hidden" name="year" value="{{year}}"><input type="hidden" name="level" value="{{level}}"><input type="hidden" name="class_name" value="{{cls}}"><input type="hidden" name="term" value="{{term}}"><input type="hidden" name="assessment" value="{{assessment}}"><input type="hidden" name="learner_id" value="{{r.id}}"><span data-auto="edit" data-partial="1"></span></form><a href="{{url_for('report_preview',lid=r.id,year=year,term=term,assessment=assessment)}}">Preview report</a></td></tr>{% endfor %}
</tbody></table></div>{% else %}<p>No learners in this class for the selected academic year.</p>{% endif %}</section>{% endif %}
<script>(function(){document.querySelectorAll('input[data-ugx]').forEach(function(el){el.addEventListener('input',function(){const raw=el.value;if(!/^[0-9,]*$/.test(raw))return;const position=el.selectionStart;const remaining=raw.slice(position).replace(/[^0-9]/g,'').length;let digits=raw.replace(/,/g,'');if(digits.length>15)return;if(digits)digits=digits.replace(/^0+(?=\d)/,'');const next=digits.replace(/\B(?=(\d{3})+(?!\d))/g,',');if(next===raw)return;el.value=next;let i=next.length,n=remaining;while(i>0&&n>0){i--;if(/\d/.test(next[i]))n--;}try{el.setSelectionRange(i,i);}catch(e){}});});})();</script>''',level=level,year=year,years=ACADEMIC_YEARS,classes=classes,cls=cls,term=term,assessment=assessment,rows=rows,ready=ready,back=back,conducts=CONDUCT_CHOICES,grades=PROJECT_GRADES,conduct_label=conduct_label,ugx_input=ugx_input)

def teacher_initials_classes(c, level, year):
    """The same standard class catalogue is used on every screen."""
    return classes_for_level(level)


def teacher_initials_page(legacy_level=None):
    values = request.form if request.method=='POST' else request.args
    year = values.get('year', default=selected_academic_year(), type=int)
    level = values.get('level','')
    cls = values.get('class_name','')
    # Preserve old report links that already identify a complete context.
    if legacy_level and not level and year and cls:
        level = legacy_level
    years = sorted(set(range(2026,2051)) | {date.today().year})
    if year not in years: year = None
    if level not in ('O-Level','A-Level'): level = ''
    with db() as c:
        classes = teacher_initials_classes(c,level,year) if year and level else []
        if cls not in classes: cls = ''
        ready = bool(year and level and cls)
        if request.method=='POST' and not ready: abort(400)
        subjects = c.execute("SELECT id,name FROM subjects WHERE level=? AND active=1 ORDER BY name", (level,)).fetchall() if ready else []
        if request.method=='POST':
            for subject in subjects:
                key = 'i_'+str(subject['id'])
                if key not in request.form: continue
                val = request.form[key].strip().upper()[:20]
                c.execute('INSERT INTO o_report_initials(subject_id,class_name,year,term,initials) VALUES(?,?,?,?,?) ON CONFLICT(subject_id,class_name,year,term) DO UPDATE SET initials=excluded.initials', (subject['id'],cls,year,'ALL TERMS',val))
            flash('Teacher initials saved.')
            if request.headers.get('X-SEESA-Autosave')=='1': return '', 200
            return redirect(url_for('teachers',year=year,level=level,class_name=cls))
        initials = teacher_initials_for(c,level,cls,year) if ready else {}
    return page('Teacher initials', """<h1>Teacher initials</h1>
<section class="panel"><h3>Select year, level and class</h3>
<form id="teacher-filter" method="get" action="{{url_for('teachers')}}" class="grid">
<div><label for="teacher-year">Year</label><select id="teacher-year" name="year" aria-label="Academic year selected on dashboard">{% for y in years %}<option value="{{y}}" {{'selected' if y==year else ''}}>{{y}}</option>{% endfor %}</select></div>
<div><label for="teacher-level">Level</label><select id="teacher-level" name="level" {{'disabled' if not year else ''}}><option value="">Select level</option>{% for x in ['O-Level','A-Level'] %}<option value="{{x}}" {{'selected' if x==level else ''}}>{{x}}</option>{% endfor %}</select></div>
<div><label for="teacher-class">Class</label><select id="teacher-class" name="class_name" {{'disabled' if not year or not level else ''}}><option value="">Select class</option>{% for x in classes %}<option value="{{x}}" {{'selected' if x==cls else ''}}>{{x}}</option>{% endfor %}</select></div>
<span data-auto="load"></span></form>
{% if not ready %}<p class="muted">Select the year, level and class to automatically display the subjects and teacher initials.</p>{% if year and level and not classes %}<p class="muted">No classes are configured for this level and year.</p>{% endif %}{% endif %}</section>
{% if ready %}<section class="panel"><h3>{{level}} — {{cls}} — {{year}} (ALL TERMS)</h3><p class="muted">Enter initials, for example N.M.S. Changes save automatically and apply to all three terms of the selected year and class. Existing term-specific values, where present, use the latest stored term until edited.</p><form method="post" action="{{url_for('teachers')}}"><input type="hidden" name="level" value="{{level}}"><input type="hidden" name="class_name" value="{{cls}}"><input type="hidden" name="year" value="{{year}}"><div class="tablewrap"><table><tr><th>Subject</th><th>Teacher initials</th></tr>{% for s in subjects %}<tr><td>{{s.name}}</td><td><input name="i_{{s.id}}" value="{{initials.get(s.id,'')}}" maxlength="20" style="text-transform:uppercase"></td></tr>{% else %}<tr><td colspan="2">No active subjects for this level.</td></tr>{% endfor %}</table></div><span data-auto="edit" data-partial="1"></span></form><div class="actions"><a class="btn secondary" href="{{url_for('reports',level=level,class_name=cls,year=year)}}">Report cards</a></div></section>{% endif %}
<script>(function(){const f=document.getElementById('teacher-filter');f.addEventListener('change',function(e){if(e.target.name==='year'){f.elements.level.value='';f.elements.class_name.value='';}else if(e.target.name==='level'){f.elements.class_name.value='';}});})();</script>""", level=level,classes=classes,cls=cls,year=year,years=years,ready=ready,subjects=subjects,initials=initials)

@app.route('/teachers/o-level',methods=['GET','POST'])
@login_required
def o_teacher_initials():
    return teacher_initials_page('O-Level')


def make_pdf(lid, year, term, assessment, *, prepared_data=None):
    if prepared_data is not None:
        level = prepared_data[0]['level']
    else:
        with db() as c:
            row = c.execute("SELECT level,class_name FROM learners WHERE id=? AND year=?",(lid,year)).fetchone()
        level = row[0] if row else None
        if level=='O-Level': sync_annual_promotions(row['class_name'],year,term,assessment)
    if level == "O-Level":
        data = prepared_data if prepared_data is not None else _o_report_data(lid,year,term,assessment)
        return _make_o_level_pdf(*data,year,term,assessment) if data else None
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    data = prepared_data if prepared_data is not None else report_data(lid, year, term, assessment)
    if not data: return None
    l, rows, comment = data
    if l['level'] == 'A-Level' and (l['stream'] or '').strip().casefold() in ('science', 'sciences'):
        return _make_science_a_level_pdf(l, rows, comment, year, term)
    if l['level'] == 'A-Level' and (l['stream'] or '').strip().casefold() == 'arts':
        return _make_arts_a_level_pdf(l, rows, comment, year, term)
    out = io.BytesIO()
    styles = getSampleStyleSheet()
    badge_file = _resolve_badge_path()
    title_block = [
        Paragraph(setting('school_name'), styles['Title']),
        *[Paragraph(__import__('html').escape(line), ParagraphStyle('addr', parent=styles['Normal'], alignment=TA_CENTER)) for line in school_address_lines()],
        *[Paragraph(__import__('html').escape(line), ParagraphStyle('telephone', parent=styles['Normal'], alignment=TA_CENTER)) for line in school_telephone_lines()],
        Paragraph(setting('school_motto'), ParagraphStyle('motto', parent=styles['Normal'], alignment=TA_CENTER)),
    ]
    if badge_file:
        badge_img = RLImage(badge_file, width=72, height=72, kind='proportional')
        badge_img.hAlign = 'LEFT'
        header_tbl = Table([[badge_img, title_block]], colWidths=[80, 465])
        header_tbl.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (0, 0), (0, 0), 'LEFT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        header_flowable = header_tbl
    else:
        header_flowable = Table([[title_block]], colWidths=[545])
    story = [
        header_flowable,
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
        style_cmds.append(('FONTSIZE', (0, 1), (-1, -1), 11))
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
    meta_lines.append('Project Work: '+str(comment.get('project_work') or '____________'))
    meta_lines.append('Fees balance: '+(format_ugx(comment.get('fees_balance')) or '____________'))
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

@app.route('/reports/badge.png')
@login_required
def report_badge():
    badge_file = _resolve_badge_path()
    if not badge_file:
        abort(404)
    return send_file(badge_file, mimetype='image/png')

def _report_preview_images(pdf_bytes):
    """Render the actual PDF pages in memory for browsers and Android WebView."""
    import base64
    import pypdfium2 as pdfium
    document = pdfium.PdfDocument(pdf_bytes)
    images = []
    try:
        for index in range(len(document)):
            pdf_page = document[index]
            try:
                bitmap = pdf_page.render(scale=2)
                try:
                    with bitmap.to_pil().copy() as image:
                        buffer = io.BytesIO()
                        image.save(buffer, format='PNG', compress_level=3)
                        images.append(base64.b64encode(buffer.getvalue()).decode('ascii'))
                finally:
                    bitmap.close()
            finally:
                pdf_page.close()
    finally:
        document.close()
    return images

@app.route('/reports/<int:lid>/preview')
@login_required
def report_preview(lid):
    y = selected_academic_year()
    with db() as c:
        learner = c.execute('SELECT * FROM learners WHERE id=? AND year=? AND active=1',(lid,y)).fetchone()
    if not learner: abort(404)
    return render_report_search(learner['level'], learner['class_name'], y, request.args.get('term','TERM 1'), request.args.get('assessment','END OF TERM'), (request.args.get('stream','') if report_stream(request.args.get('stream','')) == report_stream(learner['stream']) else ''), initial_lid=lid)


@app.route('/reports/<int:lid>/preview-data')
@login_required
def report_preview_data(lid):
    y = selected_academic_year()
    t = request.args.get('term','TERM 1'); a = request.args.get('assessment','END OF TERM')
    with db() as c:
        l = c.execute('SELECT level FROM learners WHERE id=? AND year=? AND active=1',(lid,y)).fetchone()
    if not l: abort(404)
    if l['level']=='A-Level': a='END OF TERM'
    processing_step(5,'Preparing learner report')
    out = make_pdf(lid, y, t, a)
    if out is None: abort(404)
    processing_step(65,'Report generated')
    try:
        with _PDFIUM_LOCK:
            images = _report_preview_images(out.getvalue())
        processing_step(95,'Report preview rendered')
    except Exception:
        app.logger.exception('Report preview rendering failed')
        return jsonify(ok=False, message='Report preview unavailable.'), 503
    finally:
        out.close()
    response = jsonify(images=images)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@app.route('/reports/<int:lid>.pdf')
@login_required
def learner_pdf(lid):
    y = selected_academic_year(); t = request.args.get('term','TERM 1'); a = request.args.get('assessment','END OF TERM')
    with db() as c:
        l = c.execute('SELECT * FROM learners WHERE id=? AND year=? AND active=1',(lid,y)).fetchone()
    if not l: abort(404)
    if l['level']=='A-Level': a='END OF TERM'
    processing_step(5,'Preparing learner report')
    out = make_pdf(lid, y, t, a)
    if out is None: abort(404)
    processing_step(65,'Report generated')
    fn = report_file_title(l['class_name'],y,t,a,l['level'],l['stream'],learner=l)
    return send_file(out, as_attachment=request.args.get('inline') != '1', download_name=fn, mimetype='application/pdf')


def bulk_report_sort_key(data):
    """Best performance first, using the same values printed on reports."""
    learner, rows, meta = data
    name = ((learner['first_name'] or '').casefold(), (learner['last_name'] or '').casefold(), learner['id'])
    if learner['level'] == 'O-Level':
        position = meta.get('position')
        return (position is None, position if position is not None else 0, *name)
    totals = [r['total'] for r in rows if r.get('total') is not None]
    points = meta.get('total_points')
    average = sum(totals) / len(totals) if totals else 0
    # Preserve the report's points scale; zero points with recorded marks
    # precedes a learner who has not been assessed at all.
    return (not totals, points is None, -(points or 0), -average, *name)


def prepare_bulk_reports(learners, level, year, term, assessment, progress=None):
    loader = _o_report_data if level == 'O-Level' else report_data
    prepared = []
    class_cache={}
    for index, learner in enumerate(learners,1):
        data = loader(learner['id'], year, term, assessment, class_cache=class_cache) if level=='O-Level' else loader(learner['id'], year, term, assessment)
        if progress: progress(5+int(30*index/max(1,len(learners))),f'Preparing learner results ({index}/{len(learners)})')
        if data is None:
            abort(409, description='A learner report could not be generated. Please reload the class and try again.')
        prepared.append(data)
    return sorted(prepared, key=bulk_report_sort_key)


# Bulk jobs are performed outside the web request to avoid gateway timeouts.
import threading, time, json, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
_PROGRESS_DIR=Path(DATA_DIR)/'seesa_processing'
_PROGRESS_DIR.mkdir(mode=0o700,parents=True,exist_ok=True)
_BULK_POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix='seesa-reports')
_PDFIUM_LOCK=threading.RLock()
_JOB_TTL=24*3600
_LAST_PROGRESS_CLEANUP=0.0
_PROGRESS_CLEANUP_LOCK=threading.Lock()

def _valid_progress_id(value):
    return bool(re.fullmatch(r'[0-9a-f]{32}',str(value or '')))

def _progress_path(token): return _PROGRESS_DIR/(token+'.json')

def _read_progress(token):
    if not _valid_progress_id(token): return None
    try: return json.loads(_progress_path(token).read_text(encoding='utf-8'))
    except (OSError,ValueError): return None

def _write_progress(token, owner, percent, message, state='working', **extra):
    if not _valid_progress_id(token): return
    payload=dict(owner=owner,percent=max(0,min(100,int(percent))),message=message,state=state,updated=time.time(),**extra)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=_PROGRESS_DIR,delete=False) as f:
            tmp=f.name; json.dump(payload,f)
        os.replace(tmp,_progress_path(token))
    finally:
        if tmp and os.path.exists(tmp): os.unlink(tmp)

def _cleanup_progress():
    global _LAST_PROGRESS_CLEANUP
    with _PROGRESS_CLEANUP_LOCK:
        now=time.time()
        if now-_LAST_PROGRESS_CLEANUP<300: return
        _LAST_PROGRESS_CLEANUP=now
    cutoff=now-_JOB_TTL
    for path in _PROGRESS_DIR.glob('*.json'):
        try:
            if path.stat().st_mtime<cutoff:
                path.unlink(missing_ok=True)
                (_PROGRESS_DIR/(path.stem+'.pdf')).unlink(missing_ok=True)
                (_PROGRESS_DIR/(path.stem+'.part')).unlink(missing_ok=True)
        except OSError: pass

def promotion_processing_step(index,total):
    from flask import has_request_context
    if not has_request_context(): return
    if request.endpoint in ('marks','import_marks_excel'):
        processing_step(90+int(9*index/max(1,total)),"Checking annual promotions")
    else:
        processing_step(5+int(20*index/max(1,total)),"Checking annual promotions")

def processing_step(percent,message):
    from flask import has_request_context
    if not has_request_context(): return
    token=getattr(g,'processing_token',None)
    if not token: return
    old=getattr(g,'processing_percent',0)
    percent=max(old,min(99,int(percent)))
    # Avoid thousands of filesystem writes for large imports.
    if percent==old and getattr(g,'processing_message',None)==message: return
    g.processing_percent=percent; g.processing_message=message
    try: _write_progress(token,g.processing_owner,percent,message)
    except OSError: app.logger.warning('Progress storage unavailable',exc_info=True)

@app.route('/processing/<token>')
@login_required
def processing_status(token):
    info=_read_progress(token)
    if not info or info.get('owner')!=str(session.get('username','admin')): abort(404)
    return jsonify({k:v for k,v in info.items() if k in ('percent','message','state','updated','filename')})


def build_class_report_file(token,owner,learners,level,cls,year,term,assessment,stream):
    path=_PROGRESS_DIR/(token+'.pdf'); part=_PROGRESS_DIR/(token+'.part')
    last_pct=-1
    def progress(pct,msg):
        nonlocal last_pct
        if pct!=last_pct:
            _write_progress(token,owner,pct,msg)
            last_pct=pct
    try:
        progress(1,'Checking class and promotional status')
        if level=='O-Level': sync_annual_promotions(cls,year,term,assessment)
        prepared=prepare_bulk_reports(learners,level,year,term,assessment,progress)
        # PDFium is not thread-safe; only one PDFium operation at a time per process.
        import pypdfium2 as pdfium
        with _PDFIUM_LOCK:
            combined=pdfium.PdfDocument.new()
        try:
            for i,data in enumerate(prepared,1):
                report=make_pdf(data[0]['id'],year,term,assessment,prepared_data=data)
                if report is None: raise ValueError('Unable to generate a learner report.')
                try:
                    with _PDFIUM_LOCK:
                        source=pdfium.PdfDocument(report.getvalue())
                        try: combined.import_pages(source)
                        finally: source.close()
                finally: report.close()
                progress(35+int(60*i/len(prepared)),f'Generating report cards ({i}/{len(prepared)})')
            progress(97,'Saving combined PDF')
            with _PDFIUM_LOCK:
                combined.save(str(part))
        finally:
            with _PDFIUM_LOCK: combined.close()
        os.replace(part,path)
        filename=report_file_title(cls,year,term,assessment,level,stream)
        _write_progress(token,owner,100,'PDF ready for download','done',filename=filename)
    except Exception:
        app.logger.exception('Bulk report generation failed')
        part.unlink(missing_ok=True); path.unlink(missing_ok=True)
        previous=_read_progress(token) or {}
        _write_progress(token,owner,previous.get('percent',0),'Could not generate the class PDF. Try again or check the server logs.','error')

@app.route('/reports/class.zip')
@app.route('/reports/class.pdf')
@login_required
def class_pdf():
    level=request.args.get('level','O-Level'); cls=selected_class(level,request.args.get('class_name'),strict='class_name' in request.args)
    year=selected_academic_year(); term=request.args.get('term','TERM 1'); assessment=request.args.get('assessment','END OF TERM')
    stream=report_stream(request.args.get('stream','')) if level=='A-Level' else ''
    if level=='A-Level': assessment='END OF TERM'
    learners=report_roster(level,cls,year,stream)
    if not learners: abort(404,description='No learners in the selected class and stream.')
    if level=='A-Level' and not stream:
        streams={report_stream(l['stream']) for l in learners}
        if len(streams)==1: stream=next(iter(streams))
    _cleanup_progress()
    token=uuid.uuid4().hex; owner=str(session.get('username','admin'))
    _write_progress(token,owner,0,'Waiting to generate class reports')
    _BULK_POOL.submit(build_class_report_file,token,owner,learners,level,cls,year,term,assessment,stream)
    return redirect(url_for('bulk_report_job',token=token,level=level,class_name=cls,year=year,term=term,assessment=assessment,stream=stream,count=len(learners)))

@app.route('/reports/job/<token>')
@login_required
def bulk_report_job(token):
    info=_read_progress(token)
    if not info or info.get('owner')!=str(session.get('username','admin')): abort(404)
    level=request.args.get('level','O-Level'); cls=selected_class(level,request.args.get('class_name'))
    year=request.args.get('year',type=int,default=selected_academic_year()); term=request.args.get('term','TERM 1'); assessment=request.args.get('assessment','END OF TERM'); stream=report_stream(request.args.get('stream',''))
    count=request.args.get('count',type=int,default=0)
    return page('Class PDF download', BULK_PROGRESS_BODY, token=token, count=count, filename=report_file_title(cls,year,term,assessment,level,stream),back=url_for('reports',level=level,class_name=cls,year=year,term=term,assessment=assessment,stream=stream),status_url=url_for('processing_status',token=token),file_url=url_for('bulk_report_file',token=token))

@app.route('/reports/download/<token>')
@login_required
def bulk_report_file(token):
    info=_read_progress(token)
    if not info or info.get('owner')!=str(session.get('username','admin')): abort(404)
    if info.get('state')!='done' or not info.get('filename'): abort(409,description='The PDF is not ready yet.')
    path=_PROGRESS_DIR/(token+'.pdf')
    if not path.is_file(): abort(404,description='The report file expired. Generate it again.')
    return send_file(path,as_attachment=True,download_name=info['filename'],mimetype='application/pdf',conditional=True)

BULK_PROGRESS_BODY=r'''<h1>Class report download</h1><section class="panel"><h3>{{filename}}</h3><p>{{count}} learner(s) — sorted by performance</p><div style="display:flex;align-items:center;gap:12px"><progress id="bulk-bar" max="100" value="0" style="width:100%;height:22px"></progress><strong id="bulk-percent">0%</strong></div><p id="bulk-message" role="status" aria-live="polite">Waiting to generate reports…</p><div class="actions"><a id="bulk-download" class="btn" style="display:none" href="{{file_url}}" hidden data-no-progress>Download PDF</a><a class="btn secondary" href="{{back}}">Back to reports</a></div><p class="muted" id="bulk-help">Keep this page open until the PDF is ready.</p></section><script>(function(){const status={{status_url|tojson}},link=document.getElementById('bulk-download'),bar=document.getElementById('bulk-bar'),pct=document.getElementById('bulk-percent'),msg=document.getElementById('bulk-message'),help=document.getElementById('bulk-help');let failures=0;async function poll(){try{const r=await fetch(status,{cache:'no-store',credentials:'same-origin'});if(!r.ok)throw Error('Status unavailable');const j=await r.json();failures=0;bar.value=j.percent;pct.textContent=j.percent+'%';msg.textContent=j.message;if(j.state==='done'){link.hidden=false;link.style.display='inline-block';help.textContent='PDF is ready. Tap Download PDF if the automatic download does not start.';try{if(!sessionStorage.getItem('seesa-downloaded-'+status)){sessionStorage.setItem('seesa-downloaded-'+status,'1');link.click();}}catch(e){link.click();}return;}if(j.state==='error'){help.textContent='Return to reports and try again.';return;}if(Date.now()/1000-j.updated>600){help.textContent='The server has not updated this job for 10 minutes. Return to reports and try again.';return;}}catch(e){if(++failures>=15){msg.textContent='Connection lost. Refresh this page or return to reports.';return;}msg.textContent='Reconnecting to server…';}setTimeout(poll,800);}poll();})();</script>'''

@app.route('/reports/export.csv')
@login_required
def export_marks():
    level = request.args.get('level', 'O-Level'); cls = selected_class(level, request.args.get('class_name'), strict='class_name' in request.args); y = int(request.args.get('year') or selected_academic_year()); term = request.args.get('term', 'TERM 1'); ass = request.args.get('assessment', 'END OF TERM')
    aid = ensure_assessment(level, cls, y, term, ass)
    out = io.StringIO()
    w = csv.writer(out)
    junior=level=='O-Level' and o_junior(cls)
    paper_columns=['Paper 1'] if junior else ['Paper 1','Paper 2','Paper 3']
    w.writerow(['Admission No.', 'Index No.', 'Learner', 'Subject', *paper_columns,'LIN','PLE Year','PLE Index Number'] + (['RESULT'] if level=='O-Level' else []))
    with db() as c:
        learners=c.execute('SELECT * FROM learners WHERE active=1 AND level=? AND class_name=? AND year=?',(level,cls,y)).fetchall()
        results=_o_report_data(learners[0]['id'],y,term,ass,results_only=True) if level=='O-Level' and learners else {}
        absences={(r['learner_id'],r['subject_id'],r['paper']) for r in c.execute('SELECT learner_id,subject_id,paper FROM o_exam_absences WHERE assessment_id=?',(aid,))} if level=='O-Level' else set()
        subjects=c.execute('SELECT * FROM subjects WHERE level=? AND active=1',(level,)).fetchall()
        marks_by_key={(r['learner_id'],r['subject_id']):r for r in c.execute('SELECT * FROM marks WHERE assessment_id=?',(aid,))}
        registrations={}
        if level=='O-Level':
            for r in c.execute('SELECT ls.learner_id,ls.subject_id FROM learner_subjects ls JOIN subjects s ON s.id=ls.subject_id JOIN learners l ON l.id=ls.learner_id WHERE s.level=? AND l.level=? AND l.class_name=? AND l.year=? AND l.active=1',(level,level,cls,y)):
                registrations.setdefault(r['learner_id'],set()).add(r['subject_id'])
        required = set(O_CORE if o_junior(cls) else list(O_CORE)[:7])
        for i,l in enumerate(learners,1):
            processing_step(5+int(90*i/max(1,len(learners))),"Exporting class marks")
            registered=registrations.get(l['id'],set())
            for s in subjects:
                m=marks_by_key.get((l['id'],s['id']))
                offered = level=='O-Level' and (s['id'] in registered or ((junior or not registered) and o_group(s['name']) in required))
                if offered or (m and not junior):
                    papers=['ABS' if (l['id'],s['id'],i) in absences else (m['paper'+str(i)] if m else None) for i in ((1,) if junior else (1,2,3))]
                    w.writerow([l['admission_no'], l['index_no'], l['first_name'] + ' ' + l['last_name'], s['name'], *papers,l['lin'],l['ple_year'],l['ple_index_no']] + ([results.get(l['id'],'')] if level=='O-Level' else []))
    return Response('\ufeff' + out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename={cls}_{term}_{y}_marks.csv'})

@app.route('/teachers', methods=['GET', 'POST'])
@login_required
def teachers():
    return teacher_initials_page()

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
        for k in ('school_name', 'school_postal_address', 'school_address', 'school_motto', 'head_teacher', 'school_email', 'school_phone', 'school_fees_mobile_money', 'next_term_date', 'school_fees_balance'):
            if request.headers.get('X-SEESA-Autosave')=='1' and k not in request.form: continue
            value = request.form.get(k, '')
            set_setting(k, value if k=='school_email' else value.upper())
        flash('School details saved.')
        return redirect(url_for('settings'))
    current_user, _ = get_admin_credentials()
    body = '''<h1>School settings and data tools</h1><section class="panel"><form method="post"><div class="grid">{% for k,label in fields %}<div><label>{{label}}</label><input name="{{k}}" value="{{values[k]}}"></div>{% endfor %}</div><div class="actions"><span data-auto="edit" data-partial="1"></span></div></form></section><section class="panel"><h3>Admin login credentials</h3><p class="muted small">Update your sign-in username, password, or both. Leave new password blank if you only want to change the username.</p><form method="post" action="{{url_for('update_credentials')}}"><div class="grid"><div><label>Current password *</label><input type="password" name="current_password" required></div><div><label>Username</label><input name="new_username" value="{{current_user}}" required></div><div><label>New password (optional)</label><input type="password" name="new_password" minlength="6" placeholder="Leave blank to keep current"></div><div><label>Confirm new password</label><input type="password" name="confirm_password" minlength="6"></div></div><div class="actions"><button>Update username / password</button></div></form></section><section class="panel"><h3>Import custom grading rules (CSV)</h3><p class="muted small">Required columns: level,min_mark,grade. Optional: subject,combination,description,points,priority.</p><form method="post" action="{{url_for('import_grades')}}" enctype="multipart/form-data"><input type="file" name="file" accept=".csv" required><button>Import grading rules</button></form></section><section class="panel"><h3>Database backup</h3><p>Download a copy of the live SQLite database.</p><a class="btn" href="{{url_for('backup')}}">Download database backup</a></section>'''
    keys = ['school_name', 'school_postal_address', 'school_address', 'school_motto', 'head_teacher', 'school_email', 'school_phone', 'school_fees_mobile_money', 'next_term_date', 'school_fees_balance']
    labels = ['School name', 'Postal address', 'School address', 'School motto', 'Head teacher', 'School email', 'School telephone', 'School fees mobile money number', 'Next term commencement date', 'Fees balance display']
    return page('Settings', body, fields=list(zip(keys, labels)), values={k: setting(k) for k in keys}, current_user=current_user)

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
            source.backup(target,progress=lambda status,remaining,total: processing_step(int(95*(total-remaining)/max(1,total)),"Backing up database"))
            target.close()
        response = send_file(path, as_attachment=True, download_name='seesa_reports_backup.db', mimetype='application/x-sqlite3')
        response.call_on_close(lambda: os.path.exists(path) and os.remove(path))
        return response
    except Exception:
        if os.path.exists(path): os.remove(path)
        raise

import base64 as _b64

_SEESA_BADGE_B64 = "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"
BADGE_PATH = os.path.join(DATA_DIR, 'seesa_badge.png')

def _ensure_badge_file():
    for target in (BADGE_PATH, os.path.join(BASE_DIR, 'seesa_badge.png')):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
            if not os.path.exists(target):
                with open(target, 'wb') as out_f:
                    out_f.write(_b64.b64decode(_SEESA_BADGE_B64))
            if os.path.exists(target):
                return target
        except OSError:
            continue
    return None

def _resolve_badge_path():
    for p in (BADGE_PATH, os.path.join(BASE_DIR, 'seesa_badge.png')):
        if p and os.path.exists(p):
            return p
    return _ensure_badge_file()

os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
if not os.path.exists(DB_PATH) and os.path.exists(os.path.join(BASE_DIR, 'seesa_reports.db')):
    shutil.copy2(os.path.join(BASE_DIR, 'seesa_reports.db'), DB_PATH)

initialize_database_performance()
init_db()
o_report_init()
lin_init()
academic_init()
create_performance_indexes()
with db() as c:
    c.execute('BEGIN IMMEDIATE')
    groups={o_group(r[0]) for r in c.execute("SELECT name FROM subjects WHERE level='O-Level'")}
    for name in O_CORE:
        if name not in groups:
            c.execute("INSERT OR IGNORE INTO subjects(level,name,paper_count) VALUES('O-Level',?,1)",(name,))
    ensure_o_elective_catalog(c)
    existing={stream_subject_key(r[0]) for r in c.execute("SELECT name FROM subjects WHERE level='A-Level'")}
    defaults=[('General Paper','S101',1,A_GP_KEYS),('Subsidiary ICT','S850',2,A_ICT_KEYS),('Sub Mathematics','S475',1,A_MATH_KEYS)]
    standard_codes={'Mathematics':'P425','Physics':'P510','Chemistry':'P525','Biology':'P530','Geography':'P250','Fine Art':'P610','Entrepreneurship':'P230','Economics':'P220','Agriculture':'P515','History':'P210','Christian Religious Education':'P245','Islamic Religious Education':'P235','Luganda':'P360','Literature in English':'P310'}
    for name,aliases in ARTS_REPORT_SUBJECTS+SCIENCE_REPORT_SUBJECTS:
        if name in standard_codes:
            defaults.append((name,standard_codes[name],2,{stream_subject_key(a) for a in aliases}))
    defaults.append(('Food and Nutrition','',1,{'foodandnutrition','foodnutrition','foodsandnutrition','foodsnutrition'}))
    for name,code,papers,aliases in defaults:
        if not existing & aliases:
            c.execute("INSERT OR IGNORE INTO subjects(level,name,code,paper_count) VALUES('A-Level',?,?,?)",(name,code,papers))
            existing.add(stream_subject_key(name))
backfill_a_streams()
backfill_a_subsidiaries()
_ensure_badge_file()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 10000)))
