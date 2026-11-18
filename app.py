"""
SEESA Report Card Manager
Standalone desktop application for A-Level and O-Level report cards.
Data is stored locally in seesa_reports.db (SQLite).
"""
import os, sys, csv, sqlite3, shutil, subprocess
from contextlib import nullcontext
from datetime import date, datetime
from xml.sax.saxutils import escape as xml_escape
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
DB_PATH = os.path.join(APP_DIR, "seesa_reports.db")

def db():
    # Database lives beside app.py. In hosted deployment this directory is
    # the persistent Render disk (/var/data), not the disposable container.
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    c.execute("PRAGMA journal_mode=WAL")
    return c


ONLINE_REPORTS_DIR = os.environ.get(
    "SEESA_ONLINE_REPORTS_DIR",
    os.path.join(APP_DIR, "online_reports")
)


def combination_includes_subject(combination, subject_code, subject_name):
    """Return whether an A-Level combination contains a selected subject.

    Combination values may be compact codes (for example PCM), separated
    codes, or full subject names. Prefer the configured subject code.
    """
    raw = str(combination or '').strip().upper()
    if not raw:
        return False
    compact = ''.join(ch for ch in raw if ch.isalnum())
    code = ''.join(ch for ch in str(subject_code or '').upper() if ch.isalnum())
    name = ' '.join(str(subject_name or '').upper().replace('&', ' AND ').split())

    # Compulsory/common A-Level subjects are normally taken irrespective of
    # the principal-subject combination.
    universal = ('GENERAL PAPER', 'GP', 'SUBSIDIARY MATHEMATICS',
                 'SUB MATH', 'SUBSIDIARY ICT', 'SUB ICT')
    if any(tag in name for tag in universal):
        return True

    # Exact configured subject code: one-character codes are common in
    # combinations such as PCM/BCM; longer codes may be separated or compact.
    if code:
        if len(code) == 1 and code in compact:
            return True
        tokens = [x for x in __import__('re').split(r'[^A-Z0-9]+', raw) if x]
        if code in tokens or (len(code) > 1 and code in compact):
            return True

    # Also accept full subject names written into the combination field.
    name_compact = ''.join(ch for ch in name if ch.isalnum())
    if name_compact and name_compact in compact:
        return True

    # Standard single-letter subject abbreviations used in Ugandan A-Level
    # combinations when a subject code has not been configured.
    initials = {
        'PHYSICS':'P', 'CHEMISTRY':'C', 'BIOLOGY':'B', 'MATHEMATICS':'M',
        'ECONOMICS':'E', 'GEOGRAPHY':'G', 'HISTORY':'H',
        'AGRICULTURE':'A', 'LITERATURE':'L', 'CHRISTIAN RELIGIOUS EDUCATION':'D', 'CRE':'D',
        'ISLAMIC RELIGIOUS EDUCATION':'I', 'IRE':'I',
        'ENTREPRENEURSHIP':'E',
    }
    for subject, letter in initials.items():
        if subject in name and letter in compact:
            return True
    return False

def subjects_from_imported_combination(combination, subsidiary_name, available_subjects):
    """Decode imported Ugandan A-Level combination letters into subject names.

    A is context-sensitive (Fine Art in arts combinations, Agriculture in
    science combinations). E is context-sensitive to the subsidiary choice.
    """
    raw=str(combination or '').strip().upper()
    if not raw:
        return []
    # The combination may include a suffix such as /SUB MATH or /SUB ICT.
    principal_part=raw.split('/',1)[0]
    letters=''.join(ch for ch in principal_part if ch.isalpha())
    science_markers=set('PCBM')
    is_science=bool(set(letters) & science_markers)
    sub=(subsidiary_name or '').upper()
    e_subject='ENTREPRENEURSHIP' if ('ICT' in sub) else 'ECONOMICS'

    code_map={
        'P':'PHYSICS','C':'CHEMISTRY','B':'BIOLOGY','M':'MATHEMATICS',
        'G':'GEOGRAPHY','H':'HISTORY','L':'LITERATURE',
        'D':'CHRISTIAN RELIGIOUS EDUCATION','I':'ISLAMIC RELIGIOUS EDUCATION',
        'E':'ENTREPRENEURSHIP'
    }
    code_map['A']='AGRICULTURE' if is_science else 'FINE ART'
    code_map['E']=e_subject

    def find_name(target):
        target=target.upper()
        # Match exact names or common variants in the school's subject list.
        for name in available_subjects:
            n=name.upper().replace('&','AND')
            if target=='FINE ART' and ('FINE ART' in n or n=='ART'):
                return name
            if target=='AGRICULTURE' and 'AGRICULTURE' in n:
                return name
            if target=='MATHEMATICS' and n in ('MATHEMATICS','MATH'):
                return name
            if target=='CHRISTIAN RELIGIOUS EDUCATION' and (n in ('CRE','C.R.E','C.R.E.','CHRISTIAN RELIGIOUS EDUCATION') or 'CHRISTIAN RELIGIOUS EDUCATION' in n):
                return name
            if target=='ISLAMIC RELIGIOUS EDUCATION' and (n in ('IRE','I.R.E','I.R.E.','ISLAMIC RELIGIOUS EDUCATION') or 'ISLAMIC RELIGIOUS EDUCATION' in n):
                return name
            if target in n:
                return name
        return None

    decoded=[]
    for letter in letters:
        target=code_map.get(letter)
        if target:
            name=find_name(target)
            if name and name not in decoded:
                decoded.append(name)
    return decoded[:3]



def get_grade_comment(grade_value):
    """Port of modTeacherRemarks.GetGradeComment."""
    if grade_value is None or str(grade_value).strip() == "": return None
    return {"A":"Exceptional achievement","B":"Outstanding performance","C":"Satisfactory performance",
            "D":"Basic understanding","E":"Elementary understanding","O":"Ordinary achievement",
            "F":"Needs Improvement"}.get(str(grade_value).strip().upper())

def get_grade_comment_subsidiary(grade_value):
    """Port of modTeacherRemarksSubsidiary.GetGradeComment2."""
    if grade_value is None or str(grade_value).strip() == "": return None
    return {"O":"Exceptional achievement","F":"Elementary understanding"}.get(str(grade_value).strip().upper())

def get_class_teacher_comment(total_points, number_of_subjects):
    """Port of modClassTeacherComment.GetClassTeacherComment."""
    try:
        if total_points is None or number_of_subjects is None or float(number_of_subjects) <= 0: return None
        average=float(total_points)/float(number_of_subjects)
    except (TypeError,ValueError,ZeroDivisionError): return None
    if average >= 4.5: return "Exceptional performance. Keep up the excellent work."
    if average >= 3.5: return "Very good performance. Continue working hard to achieve even better results."
    if average >= 2.5: return "Satisfactory performance. Put in more effort to improve your achievement."
    if average >= 1.5: return "Basic performance. More effort and consistent study are needed."
    return "Elementary performance. You need to work harder and seek guidance from your teachers."

def get_head_teacher_comment(total_points, number_of_subjects):
    """Port of modHeadTeacherComment.GetHeadTeacherComment."""
    try:
        if total_points is None or number_of_subjects is None or float(number_of_subjects) <= 0: return None
        average=float(total_points)/float(number_of_subjects)
    except (TypeError,ValueError,ZeroDivisionError): return None
    if average >= 4.5: return "Excellent achievement. Maintain your academic discipline and continue preparing diligently for the next level."
    if average >= 3.5: return "Very good achievement. Continue with consistent effort and focused preparation for higher academic goals."
    if average >= 2.5: return "A commendable performance. Increased consistency and purposeful study should result in further improvement."
    if average >= 1.5: return "Performance is below expectation. Greater commitment, effective time management and focused study are required."
    return "Performance requires considerable improvement. The learner is encouraged to take greater responsibility for academic progress."

def get_teacher_initials(connection, subject_name, scores):
    """Port of the two teacher-initial VBA modules."""
    if not any(v is not None and str(v).strip() for v in scores) or not subject_name: return None
    row=connection.execute("SELECT initials FROM teachers5_t2 WHERE lower(trim(subject_name))=lower(trim(?)) LIMIT 1",(str(subject_name),)).fetchone()
    return row["initials"] if row and row["initials"] else None

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS learners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL CHECK(level IN ('A-Level','O-Level')),
            class_name TEXT NOT NULL, stream TEXT DEFAULT '',
            admission_no TEXT, index_no TEXT, first_name TEXT NOT NULL,
            last_name TEXT DEFAULT '', gender TEXT DEFAULT '',
            year INTEGER, combination TEXT DEFAULT '',
            guardian TEXT DEFAULT '', phone TEXT DEFAULT '',
            active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL, code TEXT DEFAULT '',
            name TEXT NOT NULL, paper_count INTEGER DEFAULT 1,
            max_mark REAL DEFAULT 100, active INTEGER DEFAULT 1,
            UNIQUE(level,name)
        );
        CREATE TABLE IF NOT EXISTS learner_subjects (
            learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,
            subject_id INTEGER NOT NULL REFERENCES subjects(id),
            subject_type TEXT NOT NULL CHECK(subject_type IN ('principal','subsidiary')),
            PRIMARY KEY(learner_id,subject_id)
        );
        CREATE TABLE IF NOT EXISTS assessments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL, class_name TEXT NOT NULL,
            year INTEGER NOT NULL, term TEXT NOT NULL,
            assessment TEXT NOT NULL,
            UNIQUE(level,class_name,year,term,assessment)
        );
        CREATE TABLE IF NOT EXISTS marks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,
            subject_id INTEGER NOT NULL REFERENCES subjects(id),
            assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
            paper1 REAL, paper2 REAL, paper3 REAL,
            UNIQUE(learner_id,subject_id,assessment_id)
        );
        CREATE TABLE IF NOT EXISTS grade_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT NOT NULL,
            subject TEXT DEFAULT '',
            combination TEXT DEFAULT '',
            min_mark REAL NOT NULL,
            grade TEXT NOT NULL,
            description TEXT DEFAULT '',
            points REAL,
            priority INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_grade_rules ON grade_rules(level,subject,combination,min_mark);
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            learner_id INTEGER NOT NULL REFERENCES learners(id) ON DELETE CASCADE,
            assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
            class_teacher TEXT DEFAULT '', head_teacher TEXT DEFAULT '',
            conduct TEXT DEFAULT '', teacher_comment TEXT DEFAULT '',
            head_comment TEXT DEFAULT '',
            UNIQUE(learner_id,assessment_id)
        );
        CREATE TABLE IF NOT EXISTS teachers5_t2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_name TEXT NOT NULL UNIQUE,
            initials TEXT NOT NULL DEFAULT ''
        );
        """)
        # Migrate existing databases: permanently remove the legacy coursework column
        # while preserving learner marks already stored in the three paper columns.
        mark_columns = [row["name"] for row in c.execute("PRAGMA table_info(marks)").fetchall()]
        if "coursework" in mark_columns:
            c.execute("ALTER TABLE marks DROP COLUMN coursework")
        defaults = {
            "school_name":"SEESA HIGH SCHOOL",
            "school_address":"Mityana, Uganda",
            "school_motto":"",
            "head_teacher":"", "grading_mode":"Uganda configurable",
            "a_level_subjects":"GENERAL PAPER,ICT,Subsidiary Mathematics,Subsidiary ICT",
            "o_level_subjects":"ENGLISH LANGUAGE,MATHEMATICS,BIOLOGY,CHEMISTRY,PHYSICS,HISTORY AND POLITICAL EDUCATION,GEOGRAPHY,CRE,AGRICULTURE,ICT"
        }
        for k,v in defaults.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",(k,v))

def setting(key):
    with db() as c:
        r=c.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
        return r["value"] if r else ""

def set_setting(key,value):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))

def ensure_assessment(level, cls, year, term, assess):
    with db() as c:
        c.execute("""INSERT OR IGNORE INTO assessments(level,class_name,year,term,assessment)
                     VALUES(?,?,?,?,?)""",(level,cls,year,term,assess))
        return c.execute("""SELECT id FROM assessments WHERE level=? AND class_name=?
                            AND year=? AND term=? AND assessment=?""",
                         (level,cls,year,term,assess)).fetchone()["id"]

def calculate_a_level_total(mid_term, end_term):
    """Convert percentage marks into weighted contributions: Mid /20 and End /80."""
    mid_contribution = float(mid_term) * 0.20 if mid_term is not None else None
    end_contribution = float(end_term) * 0.80 if end_term is not None else None
    contributions = [v for v in (mid_contribution, end_contribution) if v is not None]
    return sum(contributions) if contributions else None


def a_level_mid_contribution(mark):
    """Convert a raw Mid-Term percentage to its report contribution out of 20."""
    return float(mark) * 0.20 if mark is not None else None


def a_level_end_contribution(mark):
    """Convert a raw End-of-Term percentage to its report contribution out of 80."""
    return float(mark) * 0.80 if mark is not None else None


def grade(level, mark, subject_name=""):
    """Grade using the rules found in the supplied Access database."""
    if mark is None:
        return ("", "")
    if not 0 <= float(mark) <= 100:
        return ("", "Mark must be between 0 and 100")
    name = (subject_name or "").strip().upper()
    subsidiary = name in {"GENERAL PAPER", "GP", "SUBSIDIARY MATHEMATICS",
                          "SUB MATH", "SUBSIDIARY MATH", "SUB ICT"} or "SUBSIDIARY" in name
    if level == "A-Level" and subsidiary:
        return ("O", "Ordinary achievement") if mark >= 50 else ("F", "Needs improvement")
    if level == "O-Level":
        bands = [(75,"D1","Distinction"),(70,"D2","Distinction"),(65,"C3","Credit"),
                 (60,"C4","Credit"),(55,"C5","Credit"),(50,"C6","Credit"),
                 (45,"P7","Pass"),(40,"P8","Pass"),(0,"F9","Needs improvement")]
    else:
        # Starter bands only: principal A-Level grades depend on the source
        # database's UNEB subject-combination lookup table, not fully extracted here.
        bands = [(80,"A","Exceptional achievement"),(70,"B","Outstanding performance"),
                 (60,"C","Satisfactory performance"),(50,"D","Basic understanding"),
                 (40,"E","Elementary understanding"),(0,"F","Needs improvement")]
    for threshold, label, description in bands:
        if mark >= threshold:
            return label, description
    return ("", "")


# UNEB A-Level combined grading ported from the supplied modUNEBCombinedGrading.bas.
# Lookup tables are copied directly from that module so the report generator can
# use the same subject-grade, subsidiary-grade and average-points results.
_UNEB_SUBJECT_LOOKUP = {'1': 'A', '2': 'A', '3': 'B', '4': 'C', '5': 'D', '6': 'E', '7': 'O', '8': 'F', '9': 'F', '1,1': 'A', '1,2': 'A', '1,3': 'B', '1,4': 'C', '1,5': 'D', '1,6': 'E', '1,7': 'O', '1,8': 'O', '1,9': 'F', '2,2': 'A', '2,3': 'B', '2,4': 'C', '2,5': 'D', '2,6': 'E', '2,7': 'O', '2,8': 'O', '2,9': 'F', '3,3': 'B', '3,4': 'C', '3,5': 'D', '3,6': 'E', '3,7': 'O', '3,8': 'O', '3,9': 'F', '4,4': 'C', '4,5': 'D', '4,6': 'E', '4,7': 'O', '4,8': 'O', '4,9': 'F', '5,5': 'D', '5,6': 'E', '5,7': 'O', '5,8': 'O', '5,9': 'F', '6,6': 'E', '6,7': 'O', '6,8': 'O', '6,9': 'F', '7,7': 'O', '7,8': 'O', '7,9': 'F', '8,8': 'F', '8,9': 'F', '9,9': 'F', '1,1,1': 'A', '1,1,2': 'A', '1,1,3': 'A', '1,1,4': 'B', '1,1,5': 'C', '1,1,6': 'D', '1,1,7': 'E', '1,1,8': 'E', '1,1,9': 'O', '1,2,2': 'A', '1,2,3': 'A', '1,2,4': 'B', '1,2,5': 'C', '1,2,6': 'D', '1,2,7': 'E', '1,2,8': 'E', '1,2,9': 'O', '1,3,3': 'B', '1,3,4': 'B', '1,3,5': 'C', '1,3,6': 'D', '1,3,7': 'E', '1,3,8': 'E', '1,3,9': 'O', '1,4,4': 'C', '1,4,5': 'C', '1,4,6': 'D', '1,4,7': 'E', '1,4,8': 'E', '1,4,9': 'O', '1,5,5': 'D', '1,5,6': 'D', '1,5,7': 'E', '1,5,8': 'E', '1,5,9': 'O', '1,6,6': 'E', '1,6,7': 'E', '1,6,8': 'E', '1,6,9': 'O', '1,7,7': 'O', '1,7,8': 'O', '1,7,9': 'O', '1,8,8': 'O', '1,8,9': 'F', '1,9,9': 'F', '2,2,2': 'A', '2,2,3': 'A', '2,2,4': 'B', '2,2,5': 'C', '2,2,6': 'D', '2,2,7': 'E', '2,2,8': 'E', '2,2,9': 'O', '2,3,3': 'B', '2,3,4': 'B', '2,3,5': 'C', '2,3,6': 'D', '2,3,7': 'E', '2,3,8': 'E', '2,3,9': 'O', '2,4,4': 'C', '2,4,5': 'C', '2,4,6': 'D', '2,4,7': 'E', '2,4,8': 'E', '2,4,9': 'O', '2,5,5': 'D', '2,5,6': 'D', '2,5,7': 'E', '2,5,8': 'E', '2,5,9': 'O', '2,6,6': 'E', '2,6,7': 'E', '2,6,8': 'E', '2,6,9': 'O', '2,7,7': 'O', '2,7,8': 'O', '2,7,9': 'O', '2,8,8': 'O', '2,8,9': 'F', '2,9,9': 'F', '3,3,3': 'B', '3,3,4': 'B', '3,3,5': 'C', '3,3,6': 'D', '3,3,7': 'E', '3,3,8': 'E', '3,3,9': 'O', '3,4,4': 'C', '3,4,5': 'C', '3,4,6': 'D', '3,4,7': 'E', '3,4,8': 'E', '3,4,9': 'O', '3,5,5': 'D', '3,5,6': 'D', '3,5,7': 'E', '3,5,8': 'E', '3,5,9': 'O', '3,6,6': 'E', '3,6,7': 'E', '3,6,8': 'E', '3,6,9': 'O', '3,7,7': 'O', '3,7,8': 'O', '3,7,9': 'O', '3,8,8': 'O', '3,8,9': 'F', '3,9,9': 'F', '4,4,4': 'C', '4,4,5': 'C', '4,4,6': 'D', '4,4,7': 'E', '4,4,8': 'E', '4,4,9': 'O', '4,5,5': 'D', '4,5,6': 'D', '4,5,7': 'E', '4,5,8': 'E', '4,5,9': 'O', '4,6,6': 'D', '4,6,7': 'E', '4,6,8': 'E', '4,6,9': 'O', '4,7,7': 'O', '4,7,8': 'O', '4,7,9': 'O', '4,8,8': 'O', '4,8,9': 'F', '4,9,9': 'F', '5,5,5': 'D', '5,5,6': 'D', '5,5,7': 'E', '5,5,8': 'E', '5,5,9': 'O', '5,6,6': 'E', '5,6,7': 'E', '5,6,8': 'E', '5,6,9': 'O', '5,7,7': 'O', '5,7,8': 'O', '5,7,9': 'O', '5,8,8': 'O', '5,8,9': 'F', '5,9,9': 'F', '6,6,6': 'E', '6,6,7': 'E', '6,6,8': 'E', '6,6,9': 'O', '6,7,7': 'O', '6,7,8': 'O', '6,7,9': 'O', '6,8,8': 'O', '6,8,9': 'F', '6,9,9': 'F', '7,7,7': 'O', '7,7,8': 'O', '7,7,9': 'O', '7,8,8': 'O', '7,8,9': 'F', '7,9,9': 'F', '8,8,8': 'O', '8,8,9': 'F', '8,9,9': 'F', '9,9,9': 'F'}
_UNEB_SUBSIDIARY_LOOKUP = {'1': 'SP', '2': 'SP', '3': 'SP', '4': 'SP', '5': 'SP', '6': 'SP', '7': 'SF', '8': 'SF', '9': 'SF', '1,1': 'SP', '1,2': 'SP', '1,3': 'SP', '1,4': 'SP', '1,5': 'SP', '1,6': 'SP', '1,7': 'SP', '1,8': 'SP', '1,9': 'SP', '2,2': 'SP', '2,3': 'SP', '2,4': 'SP', '2,5': 'SP', '2,6': 'SP', '2,7': 'SP', '2,8': 'SP', '2,9': 'SP', '3,3': 'SP', '3,4': 'SP', '3,5': 'SP', '3,6': 'SP', '3,7': 'SP', '3,8': 'SP', '3,9': 'SP', '4,4': 'SP', '4,5': 'SP', '4,6': 'SP', '4,7': 'SP', '4,8': 'SP', '4,9': 'SP', '5,5': 'SP', '5,6': 'SP', '5,7': 'SP', '5,8': 'SP', '5,9': 'SF', '6,6': 'SP', '6,7': 'SP', '6,8': 'SF', '6,9': 'SF', '7,7': 'SF', '7,8': 'SF', '7,9': 'SF', '8,8': 'SF', '8,9': 'SF', '9,9': 'SF', '1,1,1': 'SP', '1,1,2': 'SP', '1,1,3': 'SP', '1,1,4': 'SP', '1,1,5': 'SP', '1,1,6': 'SP', '1,1,7': 'SP', '1,1,8': 'SP', '1,1,9': 'SP', '1,2,2': 'SP', '1,2,3': 'SP', '1,2,4': 'SP', '1,2,5': 'SP', '1,2,6': 'SP', '1,2,7': 'SP', '1,2,8': 'SP', '1,2,9': 'SP', '1,3,3': 'SP', '1,3,4': 'SP', '1,3,5': 'SP', '1,3,6': 'SP', '1,3,7': 'SP', '1,3,8': 'SP', '1,3,9': 'SP', '1,4,4': 'SP', '1,4,5': 'SP', '1,4,6': 'SP', '1,4,7': 'SP', '1,4,8': 'SP', '1,4,9': 'SP', '1,5,5': 'SP', '1,5,6': 'SP', '1,5,7': 'SP', '1,5,8': 'SP', '1,5,9': 'SP', '1,6,6': 'SP', '1,6,7': 'SP', '1,6,8': 'SP', '1,6,9': 'SP', '1,7,7': 'SP', '1,7,8': 'SP', '1,7,9': 'SP', '1,8,8': 'SP', '1,8,9': 'SP', '1,9,9': 'SP', '2,2,2': 'SP', '2,2,3': 'SP', '2,2,4': 'SP', '2,2,5': 'SP', '2,2,6': 'SP', '2,2,7': 'SP', '2,2,8': 'SP', '2,2,9': 'SP', '2,3,3': 'SP', '2,3,4': 'SP', '2,3,5': 'SP', '2,3,6': 'SP', '2,3,7': 'SP', '2,3,8': 'SP', '2,3,9': 'SP', '2,4,4': 'SP', '2,4,5': 'SP', '2,4,6': 'SP', '2,4,7': 'SP', '2,4,8': 'SP', '2,4,9': 'SP', '2,5,5': 'SP', '2,5,6': 'SP', '2,5,7': 'SP', '2,5,8': 'SP', '2,5,9': 'SP', '2,6,6': 'SP', '2,6,7': 'SP', '2,6,8': 'SP', '2,6,9': 'SP', '2,7,7': 'SP', '2,7,8': 'SP', '2,7,9': 'SP', '2,8,8': 'SP', '2,8,9': 'SP', '2,9,9': 'SP', '3,3,3': 'SP', '3,3,4': 'SP', '3,3,5': 'SP', '3,3,6': 'SP', '3,3,7': 'SP', '3,3,8': 'SP', '3,3,9': 'SP', '3,4,4': 'SP', '3,4,5': 'SP', '3,4,6': 'SP', '3,4,7': 'SP', '3,4,8': 'SP', '3,4,9': 'SP', '3,5,5': 'SP', '3,5,6': 'SP', '3,5,7': 'SP', '3,5,8': 'SP', '3,5,9': 'SP', '3,6,6': 'SP', '3,6,7': 'SP', '3,6,8': 'SP', '3,6,9': 'SP', '3,7,7': 'SP', '3,7,8': 'SP', '3,7,9': 'SP', '3,8,8': 'SP', '3,8,9': 'SP', '3,9,9': 'SF', '4,4,4': 'SP', '4,4,5': 'SP', '4,4,6': 'SP', '4,4,7': 'SP', '4,4,8': 'SP', '4,4,9': 'SP', '4,5,5': 'SP', '4,5,6': 'SP', '4,5,7': 'SP', '4,5,8': 'SP', '4,5,9': 'SP', '4,6,6': 'SP', '4,6,7': 'SP', '4,6,8': 'SP', '4,6,9': 'SP', '4,7,7': 'SP', '4,7,8': 'SP', '4,7,9': 'SP', '4,8,8': 'SP', '4,8,9': 'SF', '4,9,9': 'SF', '5,5,5': 'SP', '5,5,6': 'SP', '5,5,7': 'SP', '5,5,8': 'SP', '5,5,9': 'SP', '5,6,6': 'SP', '5,6,7': 'SP', '5,6,8': 'SP', '5,6,9': 'SP', '5,7,7': 'SP', '5,7,8': 'SP', '5,7,9': 'SF', '5,8,8': 'SF', '5,8,9': 'SF', '5,9,9': 'SF', '6,6,6': 'SP', '6,6,7': 'SP', '6,6,8': 'SP', '6,6,9': 'SF', '6,7,7': 'SP', '6,7,8': 'SF', '6,7,9': 'SF', '6,8,8': 'SF', '6,8,9': 'SF', '6,9,9': 'SF', '7,7,7': 'SF', '7,7,8': 'SF', '7,7,9': 'SF', '7,8,8': 'SF', '7,8,9': 'SF', '7,9,9': 'SF', '8,8,8': 'SF', '8,8,9': 'SF', '8,9,9': 'SF', '9,9,9': 'SF'}
_UNEB_AVERAGE_LOOKUP = {'1': 1.0, '2': 2.0, '3': 3.0, '4': 4.0, '5': 5.0, '6': 6.0, '7': 7.0, '8': 8.0, '9': 9.0, '1,1': 1.0, '1,2': 1.5, '1,3': 2.0, '1,4': 2.5, '1,5': 3.0, '1,6': 3.5, '1,7': 4.0, '1,8': 4.5, '1,9': 5.0, '2,2': 2.0, '2,3': 2.5, '2,4': 3.0, '2,5': 3.5, '2,6': 4.0, '2,7': 4.5, '2,8': 5.0, '2,9': 5.5, '3,3': 3.0, '3,4': 3.5, '3,5': 4.0, '3,6': 4.5, '3,7': 5.0, '3,8': 5.5, '3,9': 6.0, '4,4': 4.0, '4,5': 4.5, '4,6': 5.0, '4,7': 5.5, '4,8': 6.0, '4,9': 6.5, '5,5': 5.0, '5,6': 5.5, '5,7': 6.0, '5,8': 6.5, '5,9': 7.0, '6,6': 6.0, '6,7': 6.5, '6,8': 7.0, '6,9': 7.5, '7,7': 7.0, '7,8': 7.5, '7,9': 8.0, '8,8': 8.0, '8,9': 8.5, '9,9': 9.0, '1,1,1': 1.0, '1,1,2': 1.3, '1,1,3': 1.7, '1,1,4': 2.0, '1,1,5': 2.3, '1,1,6': 2.7, '1,1,7': 3.0, '1,1,8': 3.3, '1,1,9': 3.7, '1,2,2': 1.7, '1,2,3': 2.0, '1,2,4': 2.3, '1,2,5': 2.7, '1,2,6': 3.0, '1,2,7': 3.3, '1,2,8': 3.7, '1,2,9': 4.0, '1,3,3': 2.3, '1,3,4': 2.7, '1,3,5': 3.0, '1,3,6': 3.3, '1,3,7': 3.7, '1,3,8': 4.0, '1,3,9': 4.3, '1,4,4': 3.0, '1,4,5': 3.3, '1,4,6': 3.7, '1,4,7': 4.0, '1,4,8': 4.3, '1,4,9': 4.7, '1,5,5': 3.7, '1,5,6': 4.0, '1,5,7': 4.3, '1,5,8': 4.7, '1,5,9': 5.0, '1,6,6': 4.3, '1,6,7': 4.7, '1,6,8': 5.0, '1,6,9': 5.3, '1,7,7': 5.0, '1,7,8': 5.3, '1,7,9': 5.7, '1,8,8': 5.7, '1,8,9': 6.0, '1,9,9': 6.3, '2,2,2': 2.0, '2,2,3': 2.3, '2,2,4': 2.7, '2,2,5': 3.0, '2,2,6': 3.3, '2,2,7': 3.7, '2,2,8': 4.0, '2,2,9': 4.3, '2,3,3': 2.7, '2,3,4': 3.0, '2,3,5': 3.3, '2,3,6': 3.7, '2,3,7': 4.0, '2,3,8': 4.3, '2,3,9': 4.7, '2,4,4': 3.3, '2,4,5': 3.7, '2,4,6': 4.0, '2,4,7': 4.3, '2,4,8': 4.7, '2,4,9': 5.0, '2,5,5': 4.0, '2,5,6': 4.3, '2,5,7': 4.7, '2,5,8': 5.0, '2,5,9': 5.3, '2,6,6': 4.7, '2,6,7': 5.0, '2,6,8': 5.3, '2,6,9': 5.7, '2,7,7': 5.3, '2,7,8': 5.7, '2,7,9': 6.0, '2,8,8': 6.0, '2,8,9': 6.3, '2,9,9': 6.7, '3,3,3': 3.0, '3,3,4': 3.3, '3,3,5': 3.7, '3,3,6': 4.0, '3,3,7': 4.3, '3,3,8': 4.7, '3,3,9': 5.0, '3,4,4': 3.7, '3,4,5': 4.0, '3,4,6': 4.3, '3,4,7': 4.7, '3,4,8': 5.0, '3,4,9': 5.3, '3,5,5': 4.3, '3,5,6': 4.7, '3,5,7': 5.0, '3,5,8': 5.3, '3,5,9': 5.7, '3,6,6': 5.0, '3,6,7': 5.3, '3,6,8': 5.7, '3,6,9': 6.0, '3,7,7': 5.7, '3,7,8': 6.0, '3,7,9': 6.3, '3,8,8': 6.3, '3,8,9': 6.7, '3,9,9': 7.0, '4,4,4': 4.0, '4,4,5': 4.3, '4,4,6': 4.7, '4,4,7': 5.0, '4,4,8': 5.3, '4,4,9': 5.7, '4,5,5': 4.7, '4,5,6': 5.0, '4,5,7': 5.3, '4,5,8': 5.7, '4,5,9': 6.0, '4,6,6': 5.3, '4,6,7': 5.7, '4,6,8': 6.0, '4,6,9': 6.3, '4,7,7': 6.0, '4,7,8': 6.3, '4,7,9': 6.7, '4,8,8': 6.7, '4,8,9': 7.0, '4,9,9': 7.3, '5,5,5': 5.0, '5,5,6': 5.3, '5,5,7': 5.7, '5,5,8': 6.0, '5,5,9': 6.3, '5,6,6': 5.7, '5,6,7': 6.0, '5,6,8': 6.3, '5,6,9': 6.7, '5,7,7': 6.3, '5,7,8': 6.7, '5,7,9': 7.0, '5,8,8': 7.0, '5,8,9': 7.3, '5,9,9': 7.7, '6,6,6': 6.0, '6,6,7': 6.3, '6,6,8': 6.7, '6,6,9': 7.0, '6,7,7': 6.7, '6,7,8': 7.0, '6,7,9': 7.3, '6,8,8': 7.3, '6,8,9': 7.7, '6,9,9': 8.0, '7,7,7': 7.0, '7,7,8': 7.3, '7,7,9': 7.7, '7,8,8': 7.7, '7,8,9': 8.0, '7,9,9': 8.3, '8,8,8': 8.0, '8,8,9': 8.3, '8,9,9': 8.7, '9,9,9': 9.0}

def _uneb_mark_to_points(mark):
    if mark is None:
        return None
    try:
        value = float(mark)
    except (TypeError, ValueError):
        return None
    if value < 0 or value > 100:
        return None
    if value >= 75: return 1
    if value >= 70: return 2
    if value >= 65: return 3
    if value >= 60: return 4
    if value >= 55: return 5
    if value >= 50: return 6
    if value >= 45: return 7
    if value >= 40: return 8
    return 9

def _uneb_a_level_result(subject_name, paper_marks):
    """Return (grade, achievement, average_points) using the supplied UNEB module."""
    name = (subject_name or "").strip().upper()
    subsidiary = name in {
        "GENERAL PAPER", "GP", "SUBSIDIARY MATHEMATICS", "SUB MATH",
        "SUBSIDIARY MATH", "SUB ICT"
    } or "SUBSIDIARY" in name
    valid = []
    for mark in (paper_marks or []):
        if mark is None:
            continue
        try:
            v = float(mark)
        except (TypeError, ValueError):
            continue
        if 0 <= v <= 100:
            valid.append(v)
    if not valid:
        return ("", "", None)
    if subsidiary:
        g = "O" if sum(valid) / len(valid) >= 50 else "F"
        return (g, "Ordinary achievement" if g == "O" else "Needs improvement", None)
    pts = [_uneb_mark_to_points(v) for v in valid[:3]]
    pts = sorted(p for p in pts if p is not None)
    if not pts:
        return ("", "", None)
    key = ",".join(str(p) for p in pts)
    g = _UNEB_SUBJECT_LOOKUP.get(key)
    avg = _UNEB_AVERAGE_LOOKUP.get(key)
    descriptions = {
        "A": "Exceptional achievement",
        "B": "Outstanding performance",
        "C": "Good performance",
        "D": "Satisfactory performance",
        "E": "Basic understanding",
        "O": "Ordinary achievement",
        "F": "Needs improvement",
    }
    return (g or "", descriptions.get(g, ""), avg)

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("SEESA | Report Card Manager")
        # Start maximized so the application fills the available desktop area
        # while leaving the Windows taskbar visible (not exclusive fullscreen).
        self.minsize(980,640)
        try:
            self.state("zoomed")
        except tk.TclError:
            self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
        self.configure(bg="#eef2f7")
        self.level=tk.StringVar(value="O-Level")
        self.cls=tk.StringVar(value="S.1")
        self.year=tk.StringVar(value=str(date.today().year))
        self.term=tk.StringVar(value="TERM 1")
        self.assess=tk.StringVar(value="END OF TERM")
        self._style()
        self._header()
        self.nb=ttk.Notebook(self)
        self.nb.pack(fill="both",expand=True,padx=14,pady=(0,14))
        self.dashboard_tab=ttk.Frame(self.nb,padding=14)
        self.learners_tab=ttk.Frame(self.nb,padding=14)
        self.marks_tab=ttk.Frame(self.nb,padding=14)
        self.reports_tab=ttk.Frame(self.nb,padding=14)
        self.teacher_initials_tab=ttk.Frame(self.nb,padding=14)
        self.settings_tab=ttk.Frame(self.nb,padding=14)
        for tab,label in [(self.dashboard_tab,"Dashboard"),(self.learners_tab,"Learners"),
                          (self.marks_tab,"Marks Entry"),(self.reports_tab,"Report Cards"),
                          (self.teacher_initials_tab,"Teacher Initials"),
                          (self.settings_tab,"Settings / Import")]:
            self.nb.add(tab,text=label)
        self.build_dashboard(); self.build_learners(); self.build_marks()
        self.build_reports(); self.build_teacher_initials(); self.build_settings()
        self.refresh_all()
        self.refresh_teacher_initials()

    def _style(self):
        s=ttk.Style(self); s.theme_use("clam")
        s.configure("TFrame",background="#ffffff")
        s.configure("TLabel",background="#ffffff",foreground="#233044",font=("Segoe UI",10))
        s.configure("Title.TLabel",font=("Segoe UI",19,"bold"),foreground="#142d4e")
        s.configure("Sub.TLabel",font=("Segoe UI",10),foreground="#64748b")
        s.configure("TButton",font=("Segoe UI",10),padding=7)
        s.configure("Accent.TButton",background="#1769aa",foreground="white")
        s.map("Accent.TButton",background=[("active","#125487")])
        s.configure("Treeview",rowheight=28,font=("Segoe UI",9))
        s.configure("Treeview.Heading",font=("Segoe UI",9,"bold"))
        s.configure("TNotebook",background="#eef2f7",borderwidth=0)
        s.configure("TNotebook.Tab",padding=(16,9),font=("Segoe UI",10,"bold"))

    def _header(self):
        h=tk.Frame(self,bg="#142d4e",height=78); h.pack(fill="x"); h.pack_propagate(False)
        tk.Label(h,text="SEESA",bg="#142d4e",fg="white",font=("Segoe UI",22,"bold")).pack(side="left",padx=(22,12))
        tk.Label(h,text="REPORT CARD MANAGER",bg="#142d4e",fg="#dbeafe",font=("Segoe UI",12,"bold")).pack(side="left",pady=8)
        tk.Label(h,text="Standalone • Local database",bg="#142d4e",fg="#cbd5e1",font=("Segoe UI",9)).pack(side="right",padx=22)

    def card(self,parent,title,desc):
        f=ttk.Frame(parent,padding=14); f.pack(fill="x",pady=6)
        ttk.Label(f,text=title,font=("Segoe UI",13,"bold")).pack(anchor="w")
        ttk.Label(f,text=desc,style="Sub.TLabel").pack(anchor="w",pady=(4,0))
        return f

    def context_bar(self,parent):
        bar=ttk.Frame(parent); bar.pack(fill="x",pady=(0,10))
        for label,var,values,width in [
            ("Level",self.level,["O-Level","A-Level"],12),
            ("Class",self.cls,["S.1","S.2","S.3","S.4","S.5","S.6"],9),
            ("Year",self.year,None,8),("Term",self.term,["TERM 1","TERM 2","TERM 3"],12),
            ("Assessment",self.assess,["MID TERM","END OF TERM"],15)]:
            ttk.Label(bar,text=label).pack(side="left",padx=(0,5))
            if values: ttk.Combobox(bar,textvariable=var,values=values,width=width,state="readonly").pack(side="left",padx=(0,12))
            else: ttk.Entry(bar,textvariable=var,width=width).pack(side="left",padx=(0,12))
        ttk.Button(bar,text="Apply",command=self.refresh_all).pack(side="left")

    def build_dashboard(self):
        p=self.dashboard_tab
        ttk.Label(p,text="School overview",style="Title.TLabel").pack(anchor="w")
        ttk.Label(p,text="Manage learners, record subject marks and produce printable report cards.",style="Sub.TLabel",wraplength=700,justify="left").pack(anchor="w",pady=(3,12))
        self.stats=ttk.Frame(p); self.stats.pack(fill="x")
        self.stat_labels=[]
        for title in ["Active learners","A-Level learners","O-Level learners","Subjects"]:
            box=ttk.Frame(self.stats,padding=18); box.pack(side="left",fill="x",expand=True,padx=5)
            ttk.Label(box,text=title,style="Sub.TLabel").pack(anchor="w")
            val=ttk.Label(box,text="0",font=("Segoe UI",23,"bold")); val.pack(anchor="w",pady=4)
            self.stat_labels.append(val)
        self.card(p,"Getting started","1. Add or import learners.  2. Set up subjects.  3. Select class, term and assessment.  4. Enter marks.  5. Preview and print report cards.")
        self.card(p,"Important","The supplied Access databases are preserved as source files. This application uses its own SQLite database and includes CSV import/export so data can be transferred without changing the originals. Confirm your school's grading rules before issuing official reports.")

    def build_learners(self):
        p=self.learners_tab
        register_header=ttk.Frame(p)
        register_header.pack(fill="x",pady=(0,8))
        register_intro=ttk.Frame(register_header)
        register_intro.pack(side="left",fill="both",expand=True,anchor="n")
        ttk.Label(register_intro,text="Learner register",style="Title.TLabel").pack(anchor="w")
        ttk.Label(register_intro,text="Add, edit, import or remove learner records. Imports update matching learners instead of creating duplicates.",style="Sub.TLabel",wraplength=500,justify="left").pack(anchor="w",pady=(3,8))
        # Keep learner particulars and A-Level subject selectors together in one aligned form.
        form=ttk.Frame(p); form.pack(fill="x",pady=6)
        # Retain legacy database fields internally for compatibility with existing records/imports,
        # but do not display them on the learner registration form.
        self.lvars={k:tk.StringVar() for k in ["first","last","admission","index","gender","combination","guardian","phone","stream","year"]}
        self.lvars["level"]=tk.StringVar(value="O-Level"); self.lvars["class"]=tk.StringVar(value="S.1")
        self.principal_vars=[tk.StringVar() for _ in range(3)]
        self.subsidiary_var=tk.StringVar()

        # Only show the learner particulars requested for manual entry.
        # Legacy fields remain internal so existing records and imports stay compatible.
        form_fields=[("First name","first"),("Last name","last"),("Gender","gender"),
                     ("Combination (auto-generated)","combination")]
        for i,(lab,key) in enumerate(form_fields):
            r,c=divmod(i,4); cell=ttk.Frame(form); cell.grid(row=r,column=c,sticky="ew",padx=5,pady=4)
            ttk.Label(cell,text=lab).pack(anchor="w")
            ttk.Entry(cell,textvariable=self.lvars[key],width=22).pack(fill="x")

        self.principal_picks=[]
        for i,var in enumerate(self.principal_vars,1):
            pos=len(form_fields)+(i-1)
            r,c=divmod(pos,4); cell=ttk.Frame(form); cell.grid(row=r,column=c,sticky="ew",padx=5,pady=4)
            ttk.Label(cell,text=f"Principal subject {i}").pack(anchor="w")
            pick=ttk.Combobox(cell,textvariable=var,state="readonly",width=20)
            pick.pack(fill="x"); pick.bind("<<ComboboxSelected>>",self.update_generated_combination)
            self.principal_picks.append(pick)

        pos=len(form_fields)+3; r,c=divmod(pos,4)
        cell=ttk.Frame(form); cell.grid(row=r,column=c,sticky="ew",padx=5,pady=4)
        ttk.Label(cell,text="Subsidiary 1 (compulsory)").pack(anchor="w")
        ttk.Label(cell,text="GENERAL PAPER (GP)",foreground="#176b45").pack(anchor="w",pady=5)

        pos=len(form_fields)+4; r,c=divmod(pos,4)
        cell=ttk.Frame(form); cell.grid(row=r,column=c,sticky="ew",padx=5,pady=4)
        ttk.Label(cell,text="Subsidiary 2").pack(anchor="w")
        self.subsidiary_pick=ttk.Combobox(cell,textvariable=self.subsidiary_var,state="readonly",width=20)
        self.subsidiary_pick.pack(fill="x")
        self.subsidiary_pick.bind("<<ComboboxSelected>>",self.update_generated_combination)
        for col in range(4): form.columnconfigure(col,weight=1)
        self.lvars["combination"].set("")
        self.lvars["level"].trace_add("write",lambda *_: self.refresh_registration_subject_choices())
        self.refresh_registration_subject_choices()
        row=ttk.Frame(p); row.pack(fill="x",pady=4)
        ttk.Label(row,text="Level").pack(side="left")
        ttk.Combobox(row,textvariable=self.lvars["level"],values=["O-Level","A-Level"],state="readonly",width=12).pack(side="left",padx=6)
        ttk.Label(row,text="Class to manage").pack(side="left")
        ttk.Combobox(row,textvariable=self.lvars["class"],values=["S.1","S.2","S.3","S.4","S.5","S.6"],state="readonly",width=8).pack(side="left",padx=6)
        ttk.Button(row,text="Save new learner",style="Accent.TButton",command=self.save_learner).pack(side="left",padx=(10,4))
        ttk.Button(row,text="Edit selected",command=self.edit_selected_learner).pack(side="left",padx=4)
        ttk.Button(row,text="Update learner",command=self.update_learner).pack(side="left",padx=4)
        ttk.Button(row,text="Clear form",command=self.clear_learner_form).pack(side="left",padx=4)
        actions=ttk.Frame(p); actions.pack(fill="x",pady=(4,2))
        ttk.Button(actions,text="Delete selected learner",command=self.delete_learner).pack(side="left",padx=(0,6))
        ttk.Button(actions,text="Delete ALL learners in selected class",command=self.delete_class_learners).pack(side="left",padx=6)
        ttk.Button(actions,text="Import learners (XLS / XLSX / CSV)",command=self.import_learners).pack(side="left",padx=6)
        # Search learners by name; the list refreshes as the user types.
        search_bar=ttk.Frame(p)
        search_bar.pack(fill="x",pady=(7,0))
        ttk.Label(search_bar,text="Search learner name:").pack(side="left",padx=(0,7))
        self.learner_search=tk.StringVar()
        search_entry=ttk.Entry(search_bar,textvariable=self.learner_search,width=36)
        search_entry.pack(side="left",fill="x",expand=True)
        self.learner_search.trace_add("write",lambda *_: self.filter_learner_list())
        ttk.Button(search_bar,text="Clear search",command=lambda: self.learner_search.set("")).pack(side="left",padx=7)
        ttk.Label(search_bar,text="Level:").pack(side="left",padx=(12,4))
        self.learner_level_filter=tk.StringVar(value="All")
        self.learner_level_combo=ttk.Combobox(search_bar,textvariable=self.learner_level_filter,
            values=["All","O-Level","A-Level"],state="readonly",width=11)
        self.learner_level_combo.pack(side="left")
        self.learner_level_combo.bind("<<ComboboxSelected>>",lambda _e: self.filter_learner_list())
        ttk.Label(search_bar,text="Class:").pack(side="left",padx=(10,4))
        self.learner_class_filter=tk.StringVar(value="All")
        self.learner_class_combo=ttk.Combobox(search_bar,textvariable=self.learner_class_filter,
            values=["All","S.1","S.2","S.3","S.4","S.5","S.6"],state="readonly",width=7)
        self.learner_class_combo.pack(side="left")
        self.learner_class_combo.bind("<<ComboboxSelected>>",lambda _e: self.filter_learner_list())
        ttk.Button(search_bar,text="Clear filters",command=self.clear_learner_filters).pack(side="left",padx=7)
        # Keep the database ID as a hidden first value for reliable selection,
        # while showing only columns relevant to the simplified learner form.
        cols=("id","level","class_name","name","gender","combination")
        self.learner_tree=ttk.Treeview(p,columns=cols,show="headings",height=11)
        heads=["","Level","Class","Learner name","Gender","Combination"]
        widths=[0,90,75,260,90,150]
        for col,h,w in zip(cols,heads,widths):
            self.learner_tree.heading(col,text=h)
            self.learner_tree.column(col,width=w,anchor="w",stretch=(col!="id"))
        self.learner_tree.pack(fill="both",expand=True,pady=7)
        self.learner_tree.bind("<<TreeviewSelect>>", self.on_learner_select)
        self.editing_learner_id=None

    def clear_learner_filters(self):
        """Reset learner name, level and class filters."""
        self.learner_search.set("")
        self.learner_level_filter.set("All")
        self.learner_class_filter.set("All")
        self.filter_learner_list()

    def filter_learner_list(self):
        """Refresh the learner register using name, level and class filters."""
        if not hasattr(self, "learner_tree"):
            return
        term=self.learner_search.get().strip() if hasattr(self, "learner_search") else ""
        level=self.learner_level_filter.get() if hasattr(self,"learner_level_filter") else "All"
        class_name=self.learner_class_filter.get() if hasattr(self,"learner_class_filter") else "All"
        for item in self.learner_tree.get_children():
            self.learner_tree.delete(item)
        clauses=["active=1"]
        params=[]
        if term:
            clauses.append("(first_name || ' ' || last_name) LIKE ?")
            params.append(f"%{term}%")
        if level!="All":
            clauses.append("level=?"); params.append(level)
        if class_name!="All":
            clauses.append("class_name=?"); params.append(class_name)
        with db() as c:
            rows=c.execute("SELECT * FROM learners WHERE "+" AND ".join(clauses)+
                " ORDER BY level,class_name,first_name,last_name",params).fetchall()
        for learner in rows:
            name=(learner["first_name"]+" "+learner["last_name"]).strip()
            self.learner_tree.insert("", "end", values=(learner["id"],learner["level"],learner["class_name"],name,learner["gender"],learner["combination"]))

    def refresh_registration_subject_choices(self):
        if not hasattr(self,"principal_picks"): return
        # Subject selectors are laid out directly in the learner form grid.
        # Do not pack/unpack a separate panel here: older builds referenced a
        # removed combo_frame, which raised AttributeError during startup.
        is_a=self.lvars["level"].get()=="A-Level"
        with db() as c:
            rows=c.execute("SELECT name FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name").fetchall()
        all_names=[r["name"] for r in rows]
        subsidiary=[n for n in all_names if any(x in n.upper() for x in ("SUB MATH","SUBSIDIARY MATHEMATICS","SUB ICT","SUBSIDIARY ICT"))]
        principal=[n for n in all_names if n not in subsidiary and "GENERAL PAPER" not in n.upper() and n.upper()!="GP"]
        for pick in self.principal_picks:
            pick["values"]=principal
            pick.configure(state=("readonly" if is_a else "disabled"))
        self.subsidiary_pick["values"]=[""]+subsidiary
        self.subsidiary_pick.configure(state=("readonly" if is_a else "disabled"))
        if not is_a:
            for var in self.principal_vars:
                var.set("")
            self.subsidiary_var.set("")
            self.lvars["combination"].set("")
        else:
            self.update_generated_combination()

    def update_generated_combination(self, _event=None):
        if self.lvars["level"].get()!="A-Level": return
        chosen=[v.get().strip() for v in self.principal_vars]
        if all(chosen):
            initials=''.join(name[0].upper() for name in chosen)
            sub=self.subsidiary_var.get().strip()
            sub_label=("SUB MATH" if "MATH" in sub.upper() else "SUB ICT" if "ICT" in sub.upper() else "")
            self.lvars["combination"].set(initials+("/"+sub_label if sub_label else ""))
        else:
            self.lvars["combination"].set("")

    def save_learner_subjects(self, learner_id, connection=None):
        chosen=[v.get().strip() for v in self.principal_vars]
        if self.lvars["level"].get()!="A-Level":
            manager=nullcontext(connection) if connection is not None else db()
            with manager as c: c.execute("DELETE FROM learner_subjects WHERE learner_id=?",(learner_id,))
            return
        if not all(chosen) or len(set(chosen))!=3:
            raise ValueError("Select three different principal subjects before saving an A-Level learner.")
        subsidiary=self.subsidiary_var.get().strip()
        if not subsidiary:
            raise ValueError("Select Sub Mathematics or Sub ICT. General Paper is added automatically as the compulsory subsidiary subject.")
        manager=nullcontext(connection) if connection is not None else db()
        with manager as c:
            c.execute("DELETE FROM learner_subjects WHERE learner_id=?",(learner_id,))
            for name in chosen:
                row=c.execute("SELECT id FROM subjects WHERE level='A-Level' AND name=?",(name,)).fetchone()
                if row: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?, 'principal')",(learner_id,row["id"]))
            # GP is compulsory for every A-Level learner when the subject exists.
            gp=c.execute("SELECT id FROM subjects WHERE level='A-Level' AND (upper(name)='GP' OR upper(name) LIKE '%GENERAL PAPER%') ORDER BY id LIMIT 1").fetchone()
            if gp: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?, 'subsidiary')",(learner_id,gp["id"]))
            if subsidiary:
                row=c.execute("SELECT id FROM subjects WHERE level='A-Level' AND name=?",(subsidiary,)).fetchone()
                if row: c.execute("INSERT OR IGNORE INTO learner_subjects VALUES(?,?, 'subsidiary')",(learner_id,row["id"]))

    def clear_learner_form(self):
        self.editing_learner_id=None
        for key,var in self.lvars.items():
            if key not in ("level","class"): var.set("")
        self.learner_tree.selection_remove(self.learner_tree.selection())

    def load_learner_subjects_into_form(self, learner_id):
        """Load saved subjects, falling back to the imported combination codes."""
        with db() as c:
            learner=c.execute("SELECT level,combination FROM learners WHERE id=?",(learner_id,)).fetchone()
            rows=c.execute(
                "SELECT s.name,ls.subject_type FROM learner_subjects ls "
                "JOIN subjects s ON s.id=ls.subject_id WHERE ls.learner_id=? "
                "ORDER BY ls.rowid", (learner_id,)
            ).fetchall()
            all_rows=c.execute("SELECT name FROM subjects WHERE level='A-Level' ORDER BY name").fetchall()
        for var in self.principal_vars:
            var.set("")
        self.subsidiary_var.set("")
        if not learner or learner["level"]!="A-Level":
            self.lvars["level"].set("O-Level")
            self.lvars["combination"].set(learner["combination"] if learner else "")
            self.refresh_registration_subject_choices()
            return

        self.lvars["level"].set("A-Level")
        self.refresh_registration_subject_choices()
        all_names=[r["name"] for r in all_rows]
        saved_principals=[r["name"] for r in rows if r["subject_type"]=="principal"]
        saved_subs=[r["name"] for r in rows if r["subject_type"]=="subsidiary"
                    and "GENERAL PAPER" not in r["name"].upper()
                    and r["name"].strip().upper()!="GP"]
        subsidiary=saved_subs[0] if saved_subs else ""

        # Decode imported combinations where no explicit subject links exist.
        # Prefer saved links when present, but use the imported letters to fill
        # any missing principal slots.
        decoded=subjects_from_imported_combination(learner["combination"], subsidiary, all_names)
        principals=list(saved_principals)
        for name in decoded:
            if len(principals)>=3:
                break
            if name not in principals:
                principals.append(name)
        for i,var in enumerate(self.principal_vars):
            value=principals[i] if i<len(principals) else ""
            if value and value not in self.principal_picks[i]["values"]:
                self.principal_picks[i]["values"]=list(self.principal_picks[i]["values"])+[value]
            var.set(value)

        # Determine the E interpretation from subsidiary suffix when no saved
        # subsidiary link is available; /SUB ICT means Entrepreneurship, while
        # /SUB MATH means Economics.
        combo=str(learner["combination"] or "").upper()
        if not subsidiary:
            if "SUB ICT" in combo or "SUBICT" in combo:
                subsidiary=next((n for n in all_names if "SUBSIDIARY ICT" in n.upper() or "SUB ICT" in n.upper()),"")
            elif "SUB MATH" in combo or "SUBMATH" in combo or "SUB MATHEMATICS" in combo:
                subsidiary=next((n for n in all_names if "SUBSIDIARY MATHEMATICS" in n.upper() or "SUB MATH" in n.upper()),"")
            else:
                subsidiary=next((n for n in all_names if "SUBSIDIARY MATHEMATICS" in n.upper() or "SUB MATH" in n.upper()),"")
        if subsidiary:
            if subsidiary not in self.subsidiary_pick["values"]:
                self.subsidiary_pick["values"]=list(self.subsidiary_pick["values"])+[subsidiary]
            self.subsidiary_var.set(subsidiary)

        # Keep the imported combination exactly as stored; don't replace its
        # original codes with first-letter abbreviations from the display names.
        self.lvars["combination"].set(learner["combination"] or "")

    def on_learner_select(self, _event=None):
        """Load every saved learner detail and subject into the registration form."""
        sel=self.learner_tree.selection()
        if not sel:
            return
        values=self.learner_tree.item(sel[0]).get("values", [])
        if not values:
            return
        learner_id=int(values[0])
        with db() as c:
            learner=c.execute("SELECT * FROM learners WHERE id=?",(learner_id,)).fetchone()
        if not learner:
            return
        self.editing_learner_id=learner_id
        mapping={"first":"first_name","last":"last_name","admission":"admission_no",
                 "index":"index_no","gender":"gender","combination":"combination",
                 "guardian":"guardian","phone":"phone","stream":"stream",
                 "year":"year","level":"level","class":"class_name"}
        for key,col in mapping.items():
            self.lvars[key].set(learner[col] or "")
        # Load linked A-Level subjects (or decode imported combinations) as well.
        self.load_learner_subjects_into_form(learner_id)

    def edit_selected_learner(self):
        sel=self.learner_tree.selection()
        if not sel: return messagebox.showwarning("Select learner","Select a learner to edit.")
        learner_id=int(self.learner_tree.item(sel[0])["values"][0])
        with db() as c: learner=c.execute("SELECT * FROM learners WHERE id=?",(learner_id,)).fetchone()
        if not learner: return messagebox.showerror("Not found","That learner record no longer exists.")
        self.editing_learner_id=learner_id
        mapping={"first":"first_name","last":"last_name","admission":"admission_no","index":"index_no",
                 "gender":"gender","combination":"combination","guardian":"guardian","phone":"phone",
                 "stream":"stream","year":"year","level":"level","class":"class_name"}
        for key,col in mapping.items(): self.lvars[key].set(learner[col] or "")
        # Load by record ID directly; do not depend on Treeview event timing.
        self.load_learner_subjects_into_form(learner_id)

    def update_learner(self):
        if not self.editing_learner_id:
            return messagebox.showwarning("Choose learner","Click a learner, then click Edit selected before updating.")
        v=self.lvars
        if not v["first"].get().strip(): return messagebox.showwarning("Required","Enter the learner's first name.")
        try:
            learner_year=int(v["year"].get() or self.year.get() or date.today().year)
            with db() as c:
                c.execute("""UPDATE learners SET level=?,class_name=?,admission_no=?,index_no=?,first_name=?,last_name=?,
                             gender=?,combination=?,guardian=?,phone=?,stream=?,year=? WHERE id=?""",
                          (v["level"].get(),v["class"].get(),v["admission"].get().strip(),v["index"].get().strip(),
                           v["first"].get().strip(),v["last"].get().strip(),v["gender"].get().strip(),
                           v["combination"].get().strip(),v["guardian"].get().strip(),v["phone"].get().strip(),
                           v["stream"].get().strip(),learner_year,self.editing_learner_id))
                self.save_learner_subjects(self.editing_learner_id,c)
        except (sqlite3.IntegrityError,ValueError) as e:
            return messagebox.showerror("Update failed",str(e))
        self.refresh_all(); self.clear_learner_form()
        messagebox.showinfo("Updated","Learner particulars updated successfully.")

    def save_learner(self):
        v=self.lvars
        if not v["first"].get().strip(): return messagebox.showwarning("Required","Enter the learner's first name.")
        with db() as c:
            c.execute("""INSERT INTO learners(level,class_name,admission_no,index_no,first_name,last_name,gender,
                         combination,guardian,phone,stream,year) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (v["level"].get(),v["class"].get(),v["admission"].get().strip(),v["index"].get().strip(),
                       v["first"].get().strip(),v["last"].get().strip(),v["gender"].get().strip(),
                       v["combination"].get().strip(),v["guardian"].get().strip(),v["phone"].get().strip(),
                       v["stream"].get().strip(),int(v["year"].get() or self.year.get() or date.today().year)))
            learner_id=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            try: self.save_learner_subjects(learner_id,c)
            except ValueError as e:
                c.execute("DELETE FROM learners WHERE id=?",(learner_id,))
                return messagebox.showwarning("Subjects required",str(e))
        self.refresh_all(); self.clear_learner_form(); messagebox.showinfo("Saved","Learner record saved.")

    def delete_learner(self):
        sel=self.learner_tree.selection()
        if not sel: return messagebox.showwarning("Select learner","Select a learner to delete.")
        learner_id=int(self.learner_tree.item(sel[0])["values"][0])
        if messagebox.askyesno("Confirm deletion","Delete the selected learner and all their marks and comments?"):
            with db() as c: c.execute("DELETE FROM learners WHERE id=?",(learner_id,))
            self.clear_learner_form(); self.refresh_all()

    def delete_class_learners(self):
        level=self.lvars["level"].get(); cls=self.lvars["class"].get()
        with db() as c:
            count=c.execute("SELECT COUNT(*) FROM learners WHERE level=? AND class_name=?",(level,cls)).fetchone()[0]
        if not count: return messagebox.showinfo("No learners",f"There are no learners in {level} {cls}.")
        prompt=(f"Permanently delete all {count} learner(s) in {level} {cls}?\n\n"
                "Their associated marks and comments will also be deleted. This cannot be undone.")
        if messagebox.askyesno("Delete entire class",prompt):
            with db() as c: c.execute("DELETE FROM learners WHERE level=? AND class_name=?",(level,cls))
            self.clear_learner_form(); self.refresh_all()
            messagebox.showinfo("Class cleared",f"Deleted {count} learner(s) from {level} {cls}.")

    def build_marks(self):
        p=self.marks_tab
        ttk.Label(p,text="Marks entry",style="Title.TLabel").pack(anchor="w")
        self.context_bar(p)
        ttk.Label(p,text="Enter marks as numbers. Leave a paper blank if it does not apply. Save marks for the selected class, term and assessment.",style="Sub.TLabel").pack(anchor="w",pady=(0,8))
        bar=ttk.Frame(p); bar.pack(fill="x")
        ttk.Label(bar,text="Subject").pack(side="left")
        self.subject_pick=ttk.Combobox(bar,width=36,state="readonly"); self.subject_pick.pack(side="left",padx=7)
        self.subject_pick.bind("<<ComboboxSelected>>", self.on_mark_subject_selected)
        ttk.Button(bar,text="Load learners",command=self.load_mark_rows).pack(side="left",padx=5)
        ttk.Button(bar,text="Save marks",style="Accent.TButton",command=self.save_marks).pack(side="left",padx=5)
        self.mark_status=tk.StringVar(value="Choose a subject to display eligible learners.")
        ttk.Label(p,textvariable=self.mark_status,style="Sub.TLabel").pack(anchor="w",pady=(5,0))
        self.mark_frame=ttk.Frame(p); self.mark_frame.pack(fill="both",expand=True,pady=10)
        self.mark_canvas=tk.Canvas(self.mark_frame,bg="white",highlightthickness=0)
        self.mark_scroll=ttk.Scrollbar(self.mark_frame,orient="vertical",command=self.mark_canvas.yview)
        self.mark_inner=ttk.Frame(self.mark_canvas)
        self.mark_inner.bind("<Configure>",lambda e:self.mark_canvas.configure(scrollregion=self.mark_canvas.bbox("all")))
        self.mark_canvas.create_window((0,0),window=self.mark_inner,anchor="nw")
        self.mark_canvas.configure(yscrollcommand=self.mark_scroll.set)
        self.mark_canvas.pack(side="left",fill="both",expand=True); self.mark_scroll.pack(side="right",fill="y")
        self.mark_entries=[]
        # Populate the subject selector as soon as the Marks Entry tab is built.
        self.refresh_mark_subject_choices(load_rows=False)
        # Changing the level changes the available subject list immediately.
        self.level.trace_add("write", self._mark_level_changed)

    def _mark_level_changed(self, *_):
        if hasattr(self, "subject_pick"):
            self.refresh_mark_subject_choices(load_rows=True)

    def refresh_mark_subject_choices(self, load_rows=False):
        """Refresh the Marks Entry subject dropdown from active subjects in Settings."""
        if not hasattr(self, "subject_pick"):
            return
        current = self.subject_pick.get().strip()
        with db() as c:
            subjects = c.execute(
                "SELECT id,code,name,paper_count FROM subjects WHERE level=? AND active=1 ORDER BY name",
                (self.level.get(),)
            ).fetchall()
        labels = [f'{row["code"].strip()} - {row["name"]}' if row["code"].strip() else row["name"]
                  for row in subjects]
        self._mark_subject_by_label = {label: row for label, row in zip(labels, subjects)}
        self.subject_pick["values"] = labels
        if current in self._mark_subject_by_label:
            self.subject_pick.set(current)
        elif labels:
            self.subject_pick.current(0)
        else:
            self.subject_pick.set("")
            self.mark_status.set(f"No active {self.level.get()} subjects. Add subjects in Settings first.")
            for widget in self.mark_inner.winfo_children():
                widget.destroy()
            self.mark_entries = []
            return
        if load_rows and labels:
            self.load_mark_rows()

    def build_reports(self):
        p=self.reports_tab
        ttk.Label(p,text="Report cards",style="Title.TLabel").pack(anchor="w")
        self.context_bar(p)
        row=ttk.Frame(p); row.pack(fill="x",pady=6)
        ttk.Button(row,text="Preview selected learner",style="Accent.TButton",command=self.preview_report).pack(side="left",padx=(0,8))
        ttk.Button(row,text="Generate PDF for whole class",command=self.class_pdf).pack(side="left")
        ttk.Button(row,text="Export class marks CSV",command=self.export_csv).pack(side="left",padx=8)
        ttk.Label(p,text="Select a learner below to preview their report. PDF generation requires the reportlab package.",style="Sub.TLabel").pack(anchor="w",pady=6)
        self.report_tree=ttk.Treeview(p,columns=("id","name","adm","level","class"),show="headings",height=17)
        for col,h,w in [("id","ID",50),("name","Learner",260),("adm","Admission No.",140),("level","Level",100),("class","Class",90)]:
            self.report_tree.heading(col,text=h); self.report_tree.column(col,width=w)
        self.report_tree.pack(fill="both",expand=True,pady=8)

    def build_teacher_initials(self):
        """Create the A-Level subject-teacher initials management screen."""
        p=self.teacher_initials_tab
        ttk.Label(p,text="A-Level teacher initials",style="Title.TLabel").pack(anchor="w")
        ttk.Label(p,text=("Assign or update the initials printed beside each A-Level subject on learner reports. "
                          "These entries are saved in the local SEESA database and used automatically by report previews and PDFs."),
                  style="Sub.TLabel",wraplength=900,justify="left").pack(anchor="w",pady=(4,12))
        form=ttk.LabelFrame(p,text="Subject teacher assignment",padding=12)
        form.pack(fill="x",pady=(0,10))
        self.teacher_subject_var=tk.StringVar()
        self.teacher_initials_var=tk.StringVar()
        ttk.Label(form,text="A-Level subject",width=18).grid(row=0,column=0,sticky="w",padx=(0,8),pady=5)
        self.teacher_subject_pick=ttk.Combobox(form,textvariable=self.teacher_subject_var,state="readonly",width=42)
        self.teacher_subject_pick.grid(row=0,column=1,sticky="ew",padx=4,pady=5)
        self.teacher_subject_pick.bind("<<ComboboxSelected>>",self.on_teacher_subject_selected)
        ttk.Label(form,text="Teacher initials",width=18).grid(row=1,column=0,sticky="w",padx=(0,8),pady=5)
        self.teacher_initials_entry=ttk.Entry(form,textvariable=self.teacher_initials_var,width=18)
        self.teacher_initials_entry.grid(row=1,column=1,sticky="w",padx=4,pady=5)
        ttk.Label(form,text="Enter the initials exactly as they should appear on the report (for example, JMK).",style="Sub.TLabel").grid(row=2,column=1,sticky="w",padx=4,pady=(0,5))
        form.columnconfigure(1,weight=1)
        actions=ttk.Frame(form); actions.grid(row=3,column=1,sticky="w",padx=4,pady=(5,0))
        ttk.Button(actions,text="Save / Update",style="Accent.TButton",command=self.save_teacher_initials).pack(side="left",padx=(0,6))
        ttk.Button(actions,text="Clear",command=self.clear_teacher_initials).pack(side="left",padx=6)
        ttk.Button(actions,text="Delete assignment",command=self.delete_teacher_initials).pack(side="left",padx=6)
        ttk.Button(actions,text="Refresh subjects",command=self.refresh_teacher_initials).pack(side="left",padx=6)
        ttk.Label(p,text="Saved A-Level subject assignments",font=("Segoe UI",13,"bold")).pack(anchor="w",pady=(6,5))
        self.teacher_initials_tree=ttk.Treeview(p,columns=("subject","initials"),show="headings",height=15)
        self.teacher_initials_tree.heading("subject",text="A-Level subject")
        self.teacher_initials_tree.heading("initials",text="Teacher initials")
        self.teacher_initials_tree.column("subject",width=420,anchor="w")
        self.teacher_initials_tree.column("initials",width=180,anchor="center")
        self.teacher_initials_tree.pack(fill="both",expand=True)
        self.teacher_initials_tree.bind("<<TreeviewSelect>>",self.on_teacher_initials_row_selected)
        self.teacher_initials_status=tk.StringVar(value="Select a subject, enter initials and save.")
        ttk.Label(p,textvariable=self.teacher_initials_status,style="Sub.TLabel").pack(anchor="w",pady=(7,0))

    def refresh_teacher_initials(self):
        if not hasattr(self,"teacher_initials_tree"):
            return
        with db() as c:
            subjects=[r["name"] for r in c.execute(
                "SELECT name FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name COLLATE NOCASE").fetchall()]
            saved={r["subject_name"]:r["initials"] for r in c.execute(
                "SELECT subject_name,initials FROM teachers5_t2 ORDER BY subject_name COLLATE NOCASE").fetchall()}
        # Include saved names even if a subject was later deactivated or renamed.
        choices=sorted(set(subjects)|set(saved),key=str.casefold)
        self.teacher_subject_pick["values"]=choices
        for item in self.teacher_initials_tree.get_children():
            self.teacher_initials_tree.delete(item)
        for subject in choices:
            self.teacher_initials_tree.insert("","end",iid=subject,values=(subject,saved.get(subject,"")))
        if self.teacher_subject_var.get() not in choices:
            self.teacher_subject_var.set("")
            self.teacher_initials_var.set("")
        self.teacher_initials_status.set(f"{len(saved)} saved assignment(s); {len(subjects)} active A-Level subject(s).")

    def on_teacher_subject_selected(self,event=None):
        subject=self.teacher_subject_var.get().strip()
        if not subject:
            return
        with db() as c:
            row=c.execute("SELECT initials FROM teachers5_t2 WHERE lower(trim(subject_name))=lower(trim(?)) LIMIT 1",(subject,)).fetchone()
        self.teacher_initials_var.set(row["initials"] if row else "")

    def on_teacher_initials_row_selected(self,event=None):
        selected=self.teacher_initials_tree.selection()
        if not selected:
            return
        subject=self.teacher_initials_tree.item(selected[0],"values")[0]
        self.teacher_subject_var.set(subject)
        self.on_teacher_subject_selected()

    def clear_teacher_initials(self):
        self.teacher_subject_var.set("")
        self.teacher_initials_var.set("")
        self.teacher_initials_tree.selection_remove(self.teacher_initials_tree.selection())
        self.teacher_initials_status.set("Ready for a new assignment.")

    def save_teacher_initials(self):
        subject=self.teacher_subject_var.get().strip()
        initials=self.teacher_initials_var.get().strip().upper()
        if not subject:
            messagebox.showwarning("Subject required","Select an A-Level subject first.")
            return
        if not initials:
            messagebox.showwarning("Initials required","Enter the teacher initials before saving.")
            return
        if len(initials)>12:
            messagebox.showwarning("Initials too long","Teacher initials should not exceed 12 characters.")
            return
        with db() as c:
            existing=c.execute("SELECT id FROM teachers5_t2 WHERE lower(trim(subject_name))=lower(trim(?)) LIMIT 1",(subject,)).fetchone()
            if existing:
                c.execute("UPDATE teachers5_t2 SET subject_name=?, initials=? WHERE id=?",(subject,initials,existing["id"]))
            else:
                c.execute("INSERT INTO teachers5_t2(subject_name,initials) VALUES(?,?)",(subject,initials))
        self.refresh_teacher_initials()
        self.teacher_subject_var.set(subject)
        self.teacher_initials_var.set(initials)
        self.teacher_initials_status.set(f"Saved {initials} for {subject}. It will appear on reports when marks are present.")
        messagebox.showinfo("Saved","Teacher initials saved. Report previews and newly generated PDFs will use this assignment.")

    def delete_teacher_initials(self):
        subject=self.teacher_subject_var.get().strip()
        if not subject:
            messagebox.showwarning("Select assignment","Select a subject assignment to delete.")
            return
        if not messagebox.askyesno("Confirm deletion",f"Delete the teacher initials assigned to {subject}?"):
            return
        with db() as c:
            c.execute("DELETE FROM teachers5_t2 WHERE lower(trim(subject_name))=lower(trim(?))",(subject,))
        self.refresh_teacher_initials()
        self.clear_teacher_initials()
        self.teacher_initials_status.set(f"Deleted the initials assignment for {subject}.")

    def build_settings(self):
        p=self.settings_tab
        ttk.Label(p,text="School setup and data transfer",style="Title.TLabel").pack(anchor="w")
        self.svars={}
        for key,label in [("school_name","School name"),("school_address","School address"),("school_motto","School motto"),("head_teacher","Head teacher")]:
            r=ttk.Frame(p); r.pack(fill="x",pady=5)
            ttk.Label(r,text=label,width=18).pack(side="left")
            var=tk.StringVar(value=setting(key)); self.svars[key]=var
            ttk.Entry(r,textvariable=var).pack(side="left",fill="x",expand=True)
        ttk.Button(p,text="Save school details",style="Accent.TButton",command=self.save_settings).pack(anchor="w",pady=8)
        ttk.Separator(p).pack(fill="x",pady=12)
        ttk.Label(p,text="Subject setup",font=("Segoe UI",13,"bold")).pack(anchor="w")
        r=ttk.Frame(p); r.pack(fill="x",pady=5)
        self.sub_level=tk.StringVar(value="O-Level"); self.sub_name=tk.StringVar(); self.sub_code=tk.StringVar(); self.sub_papers=tk.StringVar(value="1")
        ttk.Combobox(r,textvariable=self.sub_level,values=["O-Level","A-Level"],state="readonly",width=12).pack(side="left",padx=3)
        ttk.Entry(r,textvariable=self.sub_code,width=12).pack(side="left",padx=3); ttk.Entry(r,textvariable=self.sub_name,width=32).pack(side="left",padx=3)
        ttk.Combobox(r,textvariable=self.sub_papers,values=["1","2","3"],width=4,state="readonly").pack(side="left",padx=3)
        ttk.Button(r,text="Add subject",command=self.add_subject).pack(side="left",padx=3)
        ttk.Button(r,text="Edit subject",command=self.edit_subject).pack(side="left",padx=3)
        ttk.Button(r,text="Delete subject",command=self.delete_subject).pack(side="left",padx=3)
        self.subject_tree=ttk.Treeview(p,columns=("level","code","name","papers"),show="headings",height=7)
        for col,h,w in [("level","Level",100),("code","Code",100),("name","Subject",300),("papers","Papers",80)]:
            self.subject_tree.heading(col,text=h); self.subject_tree.column(col,width=w)
        self.subject_tree.pack(fill="x",pady=5)
        ttk.Separator(p).pack(fill="x",pady=10)
        ttk.Label(p,text="Learner import is available in the Learners tab. Supported formats: CSV, Excel .xls and .xlsx. Existing learners are matched and updated to prevent duplicate records.",style="Sub.TLabel",wraplength=900).pack(anchor="w",pady=6)
        ttk.Button(p,text="Import custom grading rules CSV",command=self.import_grade_rules).pack(anchor="w",pady=3)
        ttk.Button(p,text="Backup local database",command=self.backup).pack(anchor="w",pady=3)
        ttk.Label(p,text="Custom grading CSV columns: level,subject,combination,min_mark,grade,description,points. Leave subject or combination blank to create a general rule. More specific subject/combination rules take priority.",style="Sub.TLabel",wraplength=900).pack(anchor="w",pady=5)
        ttk.Label(p,text="Access migration: use access_migration.py on Windows with the Microsoft Access Database Engine to export every source table and a schema inventory. The exported files can then be used to map the original tables into this system. Original .accdb files are never modified.",style="Sub.TLabel",wraplength=900).pack(anchor="w",pady=5)

    def save_settings(self):
        for k,v in self.svars.items(): set_setting(k,v.get())
        messagebox.showinfo("Saved","School details updated.")

    def add_subject(self):
        if not self.sub_name.get().strip(): return messagebox.showwarning("Required","Enter a subject name.")
        with db() as c:
            try: c.execute("INSERT INTO subjects(level,code,name,paper_count) VALUES(?,?,?,?)",
                           (self.sub_level.get(),self.sub_code.get(),self.sub_name.get().strip(),int(self.sub_papers.get())))
            except sqlite3.IntegrityError: return messagebox.showwarning("Exists","That subject is already registered for this level.")
        self.sub_name.set(""); self.sub_code.set(""); self.sub_papers.set("1"); self.refresh_all()

    def edit_subject(self):
        """Edit the subject selected in the Subject setup list."""
        selected=self.subject_tree.selection()
        if not selected:
            return messagebox.showinfo("Select subject","Select a subject in the list, then click Edit subject.")
        try:
            subject_id=int(selected[0])
        except (TypeError, ValueError):
            return messagebox.showerror("Subject error","Could not identify the selected subject. Refresh the list and try again.")
        with db() as c:
            subject=c.execute("SELECT * FROM subjects WHERE id=?",(subject_id,)).fetchone()
        if not subject:
            return messagebox.showwarning("Not found","The selected subject no longer exists.")

        win=tk.Toplevel(self.root)
        win.title("Edit subject")
        win.transient(self.root)
        win.grab_set()
        win.resizable(False,False)
        body=ttk.Frame(win,padding=14); body.pack(fill="both",expand=True)
        level_var=tk.StringVar(value=subject["level"])
        code_var=tk.StringVar(value=subject["code"] or "")
        name_var=tk.StringVar(value=subject["name"] or "")
        papers_var=tk.StringVar(value=str(subject["paper_count"] or 1))
        fields=[("Level",level_var,"combo"),("Subject code",code_var,"entry"),
                ("Subject name",name_var,"entry"),("Number of papers",papers_var,"papers")]
        for label,var,kind in fields:
            row=ttk.Frame(body); row.pack(fill="x",pady=5)
            ttk.Label(row,text=label,width=18).pack(side="left")
            if kind=="combo":
                widget=ttk.Combobox(row,textvariable=var,values=["O-Level","A-Level"],state="readonly",width=24)
            elif kind=="papers":
                widget=ttk.Combobox(row,textvariable=var,values=["1","2","3"],state="readonly",width=24)
            else:
                widget=ttk.Entry(row,textvariable=var,width=27)
            widget.pack(side="left",fill="x",expand=True)

        def save_subject_changes():
            new_name=name_var.get().strip()
            if not new_name:
                return messagebox.showwarning("Required","Enter a subject name.",parent=win)
            try:
                paper_count=int(papers_var.get())
                if paper_count not in (1,2,3): raise ValueError
            except ValueError:
                return messagebox.showwarning("Invalid papers","Choose 1, 2 or 3 papers.",parent=win)
            try:
                with db() as c:
                    c.execute("UPDATE subjects SET level=?,code=?,name=?,paper_count=? WHERE id=?",
                              (level_var.get(),code_var.get().strip(),new_name,paper_count,subject_id))
            except sqlite3.IntegrityError:
                return messagebox.showwarning("Exists","Another subject with that name is already registered for this level.",parent=win)
            win.destroy()
            self.refresh_all()
            messagebox.showinfo("Updated","Subject details updated successfully.")

        actions=ttk.Frame(body); actions.pack(fill="x",pady=(12,0))
        ttk.Button(actions,text="Save changes",style="Accent.TButton",command=save_subject_changes).pack(side="left",padx=(0,6))
        ttk.Button(actions,text="Cancel",command=win.destroy).pack(side="left")

    def delete_subject(self):
        """Delete a subject only when no learner registrations or marks depend on it."""
        selected = self.subject_tree.selection()
        if not selected:
            return messagebox.showinfo("Select subject", "Select a subject in the list, then click Delete subject.")
        try:
            subject_id = int(selected[0])
        except (TypeError, ValueError):
            return messagebox.showerror("Subject error", "Could not identify the selected subject. Refresh the list and try again.")

        with db() as c:
            subject = c.execute("SELECT * FROM subjects WHERE id=?", (subject_id,)).fetchone()
            if not subject:
                return messagebox.showwarning("Not found", "The selected subject no longer exists.")
            registrations = c.execute("SELECT COUNT(*) FROM learner_subjects WHERE subject_id=?", (subject_id,)).fetchone()[0]
            marks = c.execute("SELECT COUNT(*) FROM marks WHERE subject_id=?", (subject_id,)).fetchone()[0]

        if registrations or marks:
            return messagebox.showwarning(
                "Subject is in use",
                f'"{subject["name"]}" cannot be deleted because it is linked to {registrations} learner registration(s) and {marks} mark record(s). '
                "This protection prevents loss of learner subject choices and marks. Edit the subject instead, or remove its dependent records through the appropriate learner/marks workflow before deleting it."
            )

        if not messagebox.askyesno(
            "Confirm deletion",
            f'Delete the subject "{subject["name"]}" ({subject["level"]})?\n\nThis action cannot be undone.',
            icon="warning"
        ):
            return

        with db() as c:
            registrations = c.execute("SELECT COUNT(*) FROM learner_subjects WHERE subject_id=?", (subject_id,)).fetchone()[0]
            marks = c.execute("SELECT COUNT(*) FROM marks WHERE subject_id=?", (subject_id,)).fetchone()[0]
            if registrations or marks:
                return messagebox.showwarning("Subject is in use", "The subject has become linked to learner records or marks and was not deleted.")
            c.execute("DELETE FROM subjects WHERE id=?", (subject_id,))

        self.refresh_all()
        messagebox.showinfo("Deleted", "Subject deleted successfully.")

    @staticmethod
    def _normalise_import_header(value):
        key="".join(ch for ch in str(value or "").strip().lower() if ch.isalnum())
        aliases={"class":"class_name","classname":"class_name","streamname":"stream",
                 "admissionnumber":"admission_no","admissionno":"admission_no","admission":"admission_no","admno":"admission_no",
                 "indexnumber":"index_no","indexnumberno":"index_no","indexno":"index_no","index":"index_no",
                 "firstname":"first_name","surname":"last_name","lastname":"last_name",
                 "learnername":"name","studentname":"name","sex":"gender",
                 "parent":"guardian","parentname":"guardian","guardianname":"guardian",
                 "telephone":"phone","contact":"phone","comb":"combination"}
        return aliases.get(key,key)

    def _read_learner_file(self,path):
        ext=os.path.splitext(path)[1].lower()
        if ext==".csv":
            with open(path,newline="",encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
        if ext==".xlsx":
            from openpyxl import load_workbook
            wb=load_workbook(path,read_only=True,data_only=True)
            ws=wb.active
            rows=ws.iter_rows(values_only=True)
            headers=next(rows,None)
            if not headers: return []
            names=[str(x).strip() if x is not None else "" for x in headers]
            return [dict(zip(names,row)) for row in rows if any(x is not None and str(x).strip() for x in row)]
        if ext==".xls":
            import xlrd
            wb=xlrd.open_workbook(path,on_demand=True)
            ws=wb.sheet_by_index(0)
            if ws.nrows<1: return []
            names=[str(x).strip() for x in ws.row_values(0)]
            return [dict(zip(names,ws.row_values(i))) for i in range(1,ws.nrows) if any(str(x).strip() for x in ws.row_values(i))]
        raise ValueError("Choose a CSV, XLS or XLSX file.")

    def import_learners(self):
        path=filedialog.askopenfilename(filetypes=[("Learner files","*.csv *.xls *.xlsx"),("CSV files","*.csv"),("Excel 97-2003","*.xls"),("Excel workbook","*.xlsx")])
        if not path:return
        try:
            raw_rows=self._read_learner_file(path)
            inserted=updated=skipped=0
            allowed={"level","class_name","stream","admission_no","index_no","first_name","last_name","gender","combination","guardian","phone","year"}
            with db() as c:
                for raw in raw_rows:
                    def cell_text(value):
                        if value is None: return ""
                        if isinstance(value,float) and value.is_integer(): return str(int(value))
                        return str(value).strip()
                    row={self._normalise_import_header(k): cell_text(v) for k,v in raw.items() if k is not None}
                    # Split a full learner name only when first_name is not supplied.
                    if not row.get("first_name") and row.get("name"):
                        parts=row["name"].strip().split()
                        if parts: row["first_name"]=parts[0]; row.setdefault("last_name"," ".join(parts[1:]))
                    first=row.get("first_name","").strip()
                    if not first: skipped+=1; continue
                    level=row.get("level") or self.level.get()
                    cls=row.get("class_name") or self.cls.get()
                    if level.lower() in ("olevel","o level"): level="O-Level"
                    if level.lower() in ("alevel","a level"): level="A-Level"
                    # Prefer stable school identifiers. Fall back to exact name + level + class.
                    found=None
                    adm=row.get("admission_no","").strip(); idx=row.get("index_no","").strip()
                    if adm:
                        found=c.execute("SELECT id FROM learners WHERE admission_no=? AND level=? ORDER BY id LIMIT 1",(adm,level)).fetchone()
                    if found is None and idx:
                        found=c.execute("SELECT id FROM learners WHERE index_no=? AND level=? ORDER BY id LIMIT 1",(idx,level)).fetchone()
                    if found is None:
                        found=c.execute("""SELECT id FROM learners WHERE level=? AND class_name=?
                                           AND lower(trim(first_name))=lower(trim(?)) AND lower(trim(last_name))=lower(trim(?))
                                           ORDER BY id LIMIT 1""",(level,cls,first,row.get("last_name", ""))).fetchone()
                    values={"level":level,"class_name":cls}
                    for col in allowed-{"level","class_name"}:
                        val=row.get(col,"")
                        if val!="":
                            if col=="year":
                                try: val=int(float(val))
                                except ValueError: continue
                            values[col]=val
                    if found:
                        # Blank spreadsheet cells do not erase existing particulars.
                        assignments=", ".join(f"{col}=?" for col in values)
                        c.execute(f"UPDATE learners SET {assignments} WHERE id=?",(*values.values(),found["id"]))
                        updated+=1
                    else:
                        cols=list(values)
                        marks=",".join("?" for _ in cols)
                        c.execute(f"INSERT INTO learners({','.join(cols)}) VALUES({marks})",tuple(values[x] for x in cols))
                        inserted+=1
        except Exception as e:
            return messagebox.showerror("Import failed",str(e))
        self.refresh_all()
        messagebox.showinfo("Import complete",f"New learners: {inserted}\nUpdated learners: {updated}\nSkipped rows: {skipped}\n\nBlank cells were left unchanged for existing learners.")

    # Backward-compatible alias for older menus or shortcuts.
    def import_csv(self):
        return self.import_learners()

    def import_grade_rules(self):
        path=filedialog.askopenfilename(filetypes=[("CSV files","*.csv")])
        if not path: return
        required={"level","min_mark","grade"}
        count=0
        try:
            with open(path,newline="",encoding="utf-8-sig") as f, db() as c:
                reader=csv.DictReader(f)
                fields={x.strip().lower() for x in (reader.fieldnames or [])}
                if not required.issubset(fields):
                    raise ValueError("CSV must contain at least: level,min_mark,grade")
                for row in reader:
                    level=(row.get("level") or "").strip()
                    if level not in ("A-Level","O-Level"): continue
                    c.execute("""INSERT INTO grade_rules(level,subject,combination,min_mark,grade,description,points,priority)
                                 VALUES(?,?,?,?,?,?,?,?)""",
                              (level,(row.get("subject") or "").strip().upper(),
                               (row.get("combination") or "").strip().upper(),float(row["min_mark"]),
                               (row.get("grade") or "").strip().upper(),(row.get("description") or "").strip(),
                               float(row["points"]) if (row.get("points") or "").strip() else None,
                               int(row.get("priority") or 0)))
                    count+=1
        except Exception as e:
            return messagebox.showerror("Grading import failed",str(e))
        messagebox.showinfo("Grading rules imported",f"Imported {count} custom rules. They override built-in defaults where applicable.")

    def backup(self):
        dest=filedialog.asksaveasfilename(defaultextension=".db",filetypes=[("SQLite database","*.db")],initialfile="seesa_reports_backup.db")
        if dest: shutil.copy2(DB_PATH,dest); messagebox.showinfo("Backup","Database backup created.")

    def on_mark_subject_selected(self, _event=None):
        # Subject selection immediately refreshes the eligible learner list.
        self.load_mark_rows()

    def load_mark_rows(self):
        # Resolve the selected subject from the dropdown's current level-specific list.
        self.refresh_mark_subject_choices(load_rows=False)
        for w in self.mark_inner.winfo_children():
            w.destroy()
        self.mark_entries=[]
        selected_label=self.subject_pick.get().strip()
        selected_subject=getattr(self, "_mark_subject_by_label", {}).get(selected_label)
        if selected_subject is None:
            self.mark_status.set(f"No active {self.level.get()} subjects. Add subjects in Settings first.")
            return
        with db() as c:
            all_learners=c.execute(
                "SELECT * FROM learners WHERE level=? AND class_name=? AND active=1 ORDER BY first_name,last_name",
                (self.level.get(),self.cls.get())).fetchall()
            self.loaded_subject=selected_subject

            if self.level.get() == "A-Level":
                selected_rows=c.execute("SELECT learner_id FROM learner_subjects WHERE subject_id=?",(self.loaded_subject["id"],)).fetchall()
                selected_ids={r["learner_id"] for r in selected_rows}
                if "GENERAL PAPER" in self.loaded_subject["name"].upper() or self.loaded_subject["name"].upper()=="GP":
                    learners=all_learners
                else:
                    learners=[]
                    for learner in all_learners:
                        has_saved_subjects=c.execute("SELECT 1 FROM learner_subjects WHERE learner_id=? LIMIT 1",(learner["id"],)).fetchone()
                        if learner["id"] in selected_ids or (not has_saved_subjects and combination_includes_subject(
                            learner["combination"],self.loaded_subject["code"],self.loaded_subject["name"])):
                            learners.append(learner)
                if not learners:
                    self.mark_status.set(
                        f'No learners in {self.cls.get()} have a combination matching {self.loaded_subject["name"]}. '
                        'Check learner subject selections and subject setup.'
                    )
                    return
                self.mark_status.set(
                    f'{len(learners)} eligible learner(s) for {self.loaded_subject["name"]} '
                    f'in {self.cls.get()} (filtered by registered subjects/combination).'
                )
            else:
                learners=all_learners
                self.mark_status.set(
                    f'{len(learners)} learner(s) in {self.cls.get()} for {self.loaded_subject["name"]}.'
                )

            if not learners:
                self.mark_status.set(f"There are no active learners in {self.level.get()} {self.cls.get()}.")
                return

            aid=ensure_assessment(self.level.get(),self.cls.get(),int(self.year.get()),self.term.get(),self.assess.get())
            ttk.Label(self.mark_inner,text=f'Learner • {self.loaded_subject["name"]}',
                      font=("Segoe UI",11,"bold")).grid(row=0,column=0,sticky="w",padx=8,pady=7)
            paper_count = max(1, min(3, int(self.loaded_subject["paper_count"] or 1)))
            paper_keys = ["paper1", "paper2", "paper3"][:paper_count]
            for j,lab in enumerate([f"Paper {n}" for n in range(1, paper_count + 1)],1):
                ttk.Label(self.mark_inner,text=lab,font=("Segoe UI",9,"bold")).grid(row=0,column=j,padx=8)
            for i,l in enumerate(learners,1):
                ttk.Label(self.mark_inner,text=f'{l["first_name"]} {l["last_name"]}  ({l["admission_no"] or l["id"]})').grid(
                    row=i,column=0,sticky="w",padx=8,pady=4)
                old=c.execute("SELECT * FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?",
                               (l["id"],self.loaded_subject["id"],aid)).fetchone()
                vars=[]
                for j,key in enumerate(paper_keys,1):
                    v=tk.StringVar(value="" if not old or old[key] is None else str(old[key]))
                    e=ttk.Entry(self.mark_inner,textvariable=v,width=12); e.grid(row=i,column=j,padx=6,pady=3)
                    vars.append(v)
                self.mark_entries.append((l["id"],vars,aid,self.loaded_subject["id"]))

    def save_marks(self):
        if not self.mark_entries: return messagebox.showwarning("Nothing to save","Load learners first.")
        with db() as c:
            for lid,vars,aid,sid in self.mark_entries:
                vals=[]
                for v in vars:
                    try: vals.append(float(v.get()) if v.get().strip() else None)
                    except ValueError: return messagebox.showerror("Invalid mark",f"Enter a number for learner ID {lid}.")
                    if vals[-1] is not None and not 0 <= vals[-1] <= 100:
                        return messagebox.showerror("Invalid mark",f"Marks must be between 0 and 100 (learner ID {lid}).")
                # Only write the papers configured for this subject; clear unused paper slots.
                vals = (vals + [None, None, None])[:3]
                c.execute("""INSERT INTO marks(learner_id,subject_id,assessment_id,paper1,paper2,paper3)
                             VALUES(?,?,?,?,?,?) ON CONFLICT(learner_id,subject_id,assessment_id)
                             DO UPDATE SET paper1=excluded.paper1,paper2=excluded.paper2,paper3=excluded.paper3""",
                          (lid,sid,aid,*vals))
        messagebox.showinfo("Saved","Marks saved successfully.")

    def selected_context(self):
        try: year=int(self.year.get())
        except: year=date.today().year
        return self.level.get(),self.cls.get(),year,self.term.get(),self.assess.get()

    def refresh_all(self):
        if hasattr(self, "subject_pick"):
            self.refresh_mark_subject_choices(load_rows=False)
        with db() as c:
            if hasattr(self, "learners_subject_tree"):
                for item in self.learners_subject_tree.get_children():
                    self.learners_subject_tree.delete(item)
                offered_subjects=c.execute(
                    "SELECT code,name FROM subjects WHERE level='A-Level' AND active=1 ORDER BY name"
                ).fetchall()
                for subject in offered_subjects:
                    code=(subject["code"] or "").strip() or "Not set"
                    self.learners_subject_tree.insert("", "end", values=(code, subject["name"]))
                if not offered_subjects:
                    self.learners_subject_tree.insert("", "end", values=("—", "No A-Level subjects added"))
            counts=[c.execute("SELECT COUNT(*) n FROM learners WHERE active=1").fetchone()["n"],
                    c.execute("SELECT COUNT(*) n FROM learners WHERE level='A-Level' AND active=1").fetchone()["n"],
                    c.execute("SELECT COUNT(*) n FROM learners WHERE level='O-Level' AND active=1").fetchone()["n"],
                    c.execute("SELECT COUNT(*) n FROM subjects WHERE active=1").fetchone()["n"]]
            for label,n in zip(self.stat_labels,counts): label.config(text=str(n))
            if hasattr(self,"learner_tree"):
                for t in (self.learner_tree,self.report_tree,self.subject_tree):
                    for x in t.get_children(): t.delete(x)
                search_term=self.learner_search.get().strip() if hasattr(self,"learner_search") else ""
                level_filter=self.learner_level_filter.get() if hasattr(self,"learner_level_filter") else "All"
                class_filter=self.learner_class_filter.get() if hasattr(self,"learner_class_filter") else "All"
                filter_clauses=["active=1"]; filter_params=[]
                if search_term:
                    filter_clauses.append("(first_name || ' ' || last_name) LIKE ?")
                    filter_params.append(f"%{search_term}%")
                if level_filter!="All":
                    filter_clauses.append("level=?"); filter_params.append(level_filter)
                if class_filter!="All":
                    filter_clauses.append("class_name=?"); filter_params.append(class_filter)
                learner_rows=c.execute("SELECT * FROM learners WHERE "+" AND ".join(filter_clauses)+
                    " ORDER BY level,class_name,first_name,last_name",filter_params).fetchall()
                for l in learner_rows:
                    name=(l["first_name"]+" "+l["last_name"]).strip()
                    self.learner_tree.insert("", "end",values=(l["id"],l["level"],l["class_name"],name,l["gender"],l["combination"]))
                for l in c.execute("SELECT * FROM learners WHERE active=1 ORDER BY level,class_name,first_name,last_name"):
                    name=(l["first_name"]+" "+l["last_name"]).strip()
                    self.report_tree.insert("", "end",values=(l["id"],name,l["admission_no"],l["level"],l["class_name"]))
                for s in c.execute("SELECT * FROM subjects WHERE active=1 ORDER BY level,name"):
                    self.subject_tree.insert("", "end",iid=str(s["id"]),values=(s["level"],s["code"],s["name"],s["paper_count"]))
        if hasattr(self,"teacher_initials_tree"):
            self.refresh_teacher_initials()

    def get_report_data(self, learner_id):
        level, cls, year, term, assess = self.selected_context()
        with db() as c:
            learner = c.execute("SELECT * FROM learners WHERE id=?", (learner_id,)).fetchone()
            if not learner:
                return None
            subjects = c.execute(
                "SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name",
                (learner["level"],)
            ).fetchall()
            display_names = {}
            # Match the school's supplied A-Level Arts report: only these subjects,
            # in the same order as Arts.pdf. Other active A-Level subjects must not
            # leak into Arts learners' reports.
            if learner["level"] == "A-Level" and (learner["stream"] or "").strip().casefold() == "arts":
                arts_order = [
                    "General Paper", "Subsidiary ICT", "Sub Mathematics", "Economics",
                    "History", "Christian Religious Education", "Islamic Religious Education",
                    "Geography", "Fine Art", "Entrepreneurship", "Luganda", "Literature in English"
                ]
                by_name = {row["name"].strip().casefold(): row for row in subjects}
                # Accept common abbreviations in existing subject setup while preserving
                # the exact display names used on the school's reference report.
                aliases = {
                    "general paper": ["general paper"],
                    "subsidiary ict": ["subsidiary ict", "ict"],
                    "sub mathematics": ["sub mathematics", "subsidiary mathematics", "mathematics"],
                    "economics": ["economics"], "history": ["history"],
                    "christian religious education": ["christian religious education", "cre"],
                    "islamic religious education": ["islamic religious education", "ire"],
                    "geography": ["geography"], "fine art": ["fine art", "art"],
                    "entrepreneurship": ["entrepreneurship"], "luganda": ["luganda"],
                    "literature in english": ["literature in english", "literature"]
                }
                ordered = []
                for display_name in arts_order:
                    found = next((by_name[a] for a in aliases[display_name.casefold()] if a in by_name), None)
                    if found is not None:
                        ordered.append(found)
                        display_names[found["id"]] = display_name
                subjects = ordered
            elif learner["level"] == "A-Level" and (learner["stream"] or "").strip().casefold() in ("science", "sciences"):
                # Match the school's supplied A-Level Sciences report (Sciences.pdf):
                # keep only the subjects shown there and in exactly that order.
                science_subjects = [
                    ("General Paper", ["general paper", "gp"]),
                    ("Subsidiary ICT", ["subsidiary ict", "subsidiary information and communication technology", "ict"]),
                    ("Sub Mathematics", ["sub mathematics", "subsidiary mathematics", "subsidiary maths"]),
                    ("Mathematics", ["mathematics", "maths", "mathematics (principal)"]),
                    ("Physics", ["physics"]),
                    ("Chemistry", ["chemistry"]),
                    ("Biology", ["biology"]),
                    ("Geography", ["geography"]),
                    ("Fine Art", ["fine art", "art"]),
                    ("Entrepreneurship", ["entrepreneurship"]),
                    ("Economics", ["economics"]),
                    ("Agriculture", ["agriculture", "agricultural science"]),
                ]
                by_name = {row["name"].strip().casefold(): row for row in subjects}
                ordered = []
                display_names = {}
                for display_name, aliases_for_subject in science_subjects:
                    found = next((by_name[a] for a in aliases_for_subject if a in by_name), None)
                    if found is not None:
                        ordered.append(found)
                        display_names[found["id"]] = display_name
                subjects = ordered
            report_rows = []
            for subject in subjects:
                paper_details = []
                if learner["level"] == "A-Level":
                    # Keep every configured paper as its own report row, with both
                    # assessment sets side by side, as in the school's reference PDF.
                    component_rows = {}
                    for component in ("MID TERM", "END OF TERM"):
                        assessment_row = c.execute(
                            """SELECT id FROM assessments WHERE level=? AND class_name=?
                               AND year=? AND term=? AND assessment=?""",
                            (learner["level"], learner["class_name"], year, term, component)
                        ).fetchone()
                        mark_row = c.execute(
                            """SELECT paper1,paper2,paper3 FROM marks
                               WHERE learner_id=? AND subject_id=? AND assessment_id=?""",
                            (learner_id, subject["id"], assessment_row["id"])
                        ).fetchone() if assessment_row else None
                        component_rows[component] = mark_row
                    paper_count = max(1, min(3, int(subject["paper_count"] or 1)))
                    mid_values=[]; end_values=[]; paper_totals=[]
                    raw_code=(subject["code"] or "").strip()
                    import re
                    base_code=re.sub(r"/\d+$", "", raw_code)
                    for paper_index in range(1, paper_count+1):
                        key=f"paper{paper_index}"
                        mr=component_rows["MID TERM"]; er=component_rows["END OF TERM"]
                        mid_paper=mr[key] if mr and mr[key] is not None else None
                        end_paper=er[key] if er and er[key] is not None else None
                        # Stored marks are percentages; convert each paper separately for display.
                        mid_converted=a_level_mid_contribution(mid_paper)
                        end_converted=a_level_end_contribution(end_paper)
                        paper_total=calculate_a_level_total(mid_paper,end_paper)
                        mid_values.append(mid_converted); end_values.append(end_converted)
                        if paper_total is not None: paper_totals.append(paper_total)
                        if raw_code:
                            code = f"{base_code}/{paper_index}" if paper_count > 1 or re.search(r"/\d+$", raw_code) else raw_code
                        else:
                            code = f"{subject['name']}/{paper_index}" if paper_count > 1 else ""
                        paper_details.append((code, mid_converted, end_converted, paper_total))
                    mid_nonblank=[v for v in mid_values if v is not None]
                    end_nonblank=[v for v in end_values if v is not None]
                    mid_mark=sum(mid_nonblank)/len(mid_nonblank) if mid_nonblank else None
                    end_mark=sum(end_nonblank)/len(end_nonblank) if end_nonblank else None
                    total=sum(paper_totals)/len(paper_totals) if paper_totals else None
                    values = [mid_mark, end_mark]
                else:
                    assessment_row = c.execute(
                        """SELECT id FROM assessments WHERE level=? AND class_name=?
                           AND year=? AND term=? AND assessment=?""",
                        (learner["level"], learner["class_name"], year, term, assess)
                    ).fetchone()
                    mark_row = c.execute(
                        """SELECT paper1,paper2,paper3 FROM marks
                           WHERE learner_id=? AND subject_id=? AND assessment_id=?""",
                        (learner_id, subject["id"], assessment_row["id"])
                    ).fetchone() if assessment_row else None
                    values = [mark_row[k] for k in ("paper1","paper2","paper3")[:max(1, min(3, int(subject["paper_count"] or 1)))]
                              if mark_row and mark_row[k] is not None]
                    total = sum(values)/len(values) if values else None
                if total is not None and learner["level"] == "A-Level" and paper_details:
                    # The UNEB module grades each paper's combined Mid /20 + End /80 mark,
                    # then looks up the subject grade from the resulting 1-3 paper grades.
                    uneb_marks = [detail[3] for detail in paper_details if detail[3] is not None]
                    letter, description, points = _uneb_a_level_result(subject["name"], uneb_marks)
                    if letter:
                        if letter in ("O", "F") and ("SUB" in subject["name"].upper() or subject["name"].upper() in ("GENERAL PAPER", "GP")):
                            description = get_grade_comment_subsidiary(letter) or description
                        else:
                            description = get_grade_comment(letter) or description
                    if not letter:
                        letter, description, points = self.grade_for(learner, subject["name"], total)
                else:
                    letter, description, points = self.grade_for(learner, subject["name"], total) if total is not None else ("", "", None)
                if learner["level"] == "A-Level":
                    initials_scores=[]
                    for component_key in ("MID TERM","END OF TERM"):
                        source_mark=component_rows.get(component_key)
                        if source_mark:
                            initials_scores.extend(source_mark[k] for k in ("paper1","paper2","paper3"))
                    initials=get_teacher_initials(c,subject["name"],initials_scores)
                else:
                    initials=None
                report_rows.append((display_names.get(subject["id"], subject["name"]), values, total, letter, description, points, paper_details, initials))
            comment = c.execute("SELECT * FROM comments WHERE learner_id=? AND assessment_id=(SELECT id FROM assessments WHERE level=? AND class_name=? AND year=? AND term=? AND assessment=? LIMIT 1)",
                                (learner_id, learner["level"], learner["class_name"], year, term, assess)).fetchone()
            if learner["level"] == "A-Level":
                valid_points=[r[5] for r in report_rows if r[5] is not None]
                points_total=sum(valid_points) if valid_points else None
                generated_class=get_class_teacher_comment(points_total,len(valid_points))
                generated_head=get_head_teacher_comment(points_total,len(valid_points))
                saved=dict(comment) if comment else {}
                saved["teacher_comment"]=saved.get("teacher_comment") or saved.get("conduct") or generated_class
                saved["head_comment"]=saved.get("head_comment") or generated_head
                comment=saved
            return learner, report_rows, comment

    def grade_for(self, learner, subject_name, mark):
        """Apply imported source-specific rules before the documented defaults."""
        with db() as c:
            rules=c.execute("""SELECT * FROM grade_rules WHERE level=? AND min_mark<=?
                               AND (subject='' OR subject=?) AND (combination='' OR UPPER(combination)=?)
                               ORDER BY (subject<>'') DESC,(combination<>'') DESC,priority DESC,min_mark DESC""",
                            (learner["level"],mark,subject_name.strip().upper(),(learner["combination"] or "").strip().upper())).fetchall()
        if rules:
            r=rules[0]
            return r["grade"],r["description"],r["points"]
        g,d=grade(learner["level"],mark,subject_name)
        default_points={"D1":1,"D2":2,"C3":3,"C4":4,"C5":5,"C6":6,"P7":7,"P8":8,"F9":9,
                        "A":5,"B":4,"C":3,"D":2,"E":1}
        return g,d,default_points.get(g)


    def preview_report(self):
        sel=self.report_tree.selection()
        if not sel: return messagebox.showwarning("Select learner","Select a learner first.")
        lid=self.report_tree.item(sel[0])["values"][0]
        data=self.get_report_data(lid)
        if not data:return
        l,rows,comment=data
        win=tk.Toplevel(self); win.title("Report card preview"); win.geometry("760x700")
        box=tk.Text(win,wrap="word",font=("Courier New",10),padx=18,pady=18)
        box.pack(fill="both",expand=True)
        box.insert("end",f'{setting("school_name")}\n{setting("school_address")}\n{setting("school_motto")}\n')
        box.insert("end","="*76+"\n")
        report_title = "MID TERM AND END OF TERM REPORT CARD" if l["level"] == "A-Level" else f'{self.assess.get()} REPORT CARD'
        box.insert("end",f'LEARNER REPORT CARD   {self.term.get()}  {self.year.get()}   {report_title}\n')
        box.insert("end","-"*76+"\n")
        box.insert("end",f'Name: {l["first_name"]} {l["last_name"]}    Level: {l["level"]}    Class: {l["class_name"]}\n')
        box.insert("end",f'Admission: {l["admission_no"]}    Index: {l["index_no"]}    Gender: {l["gender"]}\n')
        box.insert("end","-"*76+"\n")
        if l["level"] == "A-Level":
            box.insert("end",f'{"SUBJECT":20} {"CODE":9} {"MID":>7} {"END":>7} {"TOTAL":>7} {"GRADE":>6}  TEACHER\'S REMARKS  {"INITIALS":>8}\n')
            for row in rows:
                name,vals,total,g,desc,points = row[:6]
                details = row[6] if len(row) > 6 else []
                initials = row[7] if len(row) > 7 else ""
                fmt = lambda v: "" if v is None else f"{v:.1f}"
                for i,(code,pmid,pend,ptotal) in enumerate(details):
                    box.insert("end",f'{(name if i==0 else "")[:19]:20} {code[:9]:9} {fmt(pmid):>7} {fmt(pend):>7} {fmt(ptotal):>7} {g if i==len(details)-1 else "":>6}  {desc if i==len(details)-1 else "":<20} {initials if i==len(details)-1 and initials else "":>8}\n')
        else:
            box.insert("end",f'{"SUBJECT":32} {"MARK":>8} {"GRADE":>8}  TEACHER\'S REMARKS\n')
            for row in rows:
                name,vals,total,g,desc,points = row[:6]
                box.insert("end",f'{name[:31]:32} {("" if total is None else f"{total:.1f}"):>8} {g:>8}  {desc}\n')
        if not rows: box.insert("end","No marks have been entered for this learner and assessment.\n")
        aggregate=sum(x[5] for x in rows if x[5] is not None)
        box.insert("end",f"\nAggregate / points total (only where configured): {aggregate if any(x[5] is not None for x in rows) else 'Not configured'}\n")
        if comment:
            box.insert("end",f'Class teacher comment: {comment["teacher_comment"] or comment["conduct"] or ""}\nHead teacher comment: {comment["head_comment"] or ""}\n')
        box.insert("end","\nClass Teacher: _____________________    Head Teacher: _____________________\n")
        box.insert("end",f'\n{setting("school_name")} • Generated {datetime.now():%d %b %Y %H:%M}\n')
        box.config(state="disabled")

    def pdf_for(self,learner_id,path):
        try:
            from reportlab.lib.pagesizes import A4, landscape
            from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle
            from reportlab.lib import colors
            from reportlab.lib.styles import getSampleStyleSheet,ParagraphStyle
            from reportlab.lib.enums import TA_CENTER
        except ImportError:
            raise RuntimeError("Install PDF support with: pip install reportlab")
        data=self.get_report_data(learner_id)
        if not data:return
        l,rows,comment=data
        styles=getSampleStyleSheet()
        story=[Paragraph(xml_escape(setting("school_name")),styles["Title"]),
               Paragraph(xml_escape(setting("school_address")),ParagraphStyle("a",parent=styles["Normal"],alignment=TA_CENTER)),
               Paragraph(xml_escape(setting("school_motto")),ParagraphStyle("b",parent=styles["Normal"],alignment=TA_CENTER)),
               Spacer(1,12),Paragraph((f'{self.term.get()} {self.year.get()} — MID TERM AND END OF TERM REPORT CARD' if l["level"] == "A-Level" else f'{self.term.get()} {self.year.get()} — {self.assess.get()} REPORT CARD'),styles["Heading2"]),
               Paragraph(f'<b>Learner:</b> {xml_escape(l["first_name"])} {xml_escape(l["last_name"])} &nbsp;&nbsp; <b>Class:</b> {xml_escape(l["class_name"])} &nbsp;&nbsp; <b>Level:</b> {xml_escape(l["level"])}',styles["Normal"]),
               Paragraph(f'<b>Admission:</b> {xml_escape(l["admission_no"] or "")} &nbsp;&nbsp; <b>Index:</b> {xml_escape(l["index_no"] or "")} &nbsp;&nbsp; <b>Gender:</b> {xml_escape(l["gender"] or "")}',styles["Normal"]),Spacer(1,10)]
        if l["level"] == "A-Level":
            table_data=[["SUBJECT","CODE","MID TERM","END TERM","TOTAL","GRADE","TEACHER\'S REMARKS","INITIALS"]]
            for row in rows:
                name,vals,total,g,desc,points = row[:6]
                details = row[6] if len(row) > 6 else []
                initials = row[7] if len(row) > 7 else ""
                if details:
                    for i,(code,pmid,pend,ptotal) in enumerate(details):
                        table_data.append([name if i==0 else "", code,
                            "" if pmid is None else f"{pmid:.1f}",
                            "" if pend is None else f"{pend:.1f}",
                            "" if ptotal is None else f"{ptotal:.1f}",
                            g if i==len(details)-1 else "",
                            initials if i==len(details)-1 else "",
                            desc if i==len(details)-1 else ""])
                else:
                    table_data.append([name,"","","","" if total is None else f"{total:.1f}",g,desc,""])
            col_widths=[100,48,52,52,46,38,135,42]
        else:
            table_data=[["SUBJECT","MARK","GRADE","TEACHER\'S REMARKS"]]
            for row in rows:
                name,vals,total,g,desc,points = row[:6]
                table_data.append([name,"" if total is None else f"{total:.1f}",g,desc])
            col_widths=[180,65,65,190]
        t=Table(table_data,colWidths=col_widths,repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#17365D")),("TEXTCOLOR",(0,0),(-1,0),colors.white),
                               ("GRID",(0,0),(-1,-1),.4,colors.grey),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#eef3f8")]),
                               ("FONTSIZE",(0,0),(-1,-1),8),("PADDING",(0,0),(-1,-1),6)]))
        available_points=[x[5] for x in rows if x[5] is not None]
        aggregate=sum(available_points) if available_points else None
        story += [t,Spacer(1,10),Paragraph("Aggregate / points total: " + (f"{aggregate:g}" if aggregate is not None else "Not configured"),styles["Heading3"])]
        if comment:
            story += [Paragraph("<b>Class teacher comment:</b> " + xml_escape(comment["teacher_comment"] or comment["conduct"] or ""),styles["Normal"]),
                      Spacer(1,5),Paragraph("<b>Head teacher comment:</b> " + xml_escape(comment["head_comment"] or ""),styles["Normal"])]
        story += [Spacer(1,25),Paragraph("Class Teacher: ______________________________",styles["Normal"]),
                  Spacer(1,15),Paragraph("Head Teacher: ______________________________",styles["Normal"])]
        SimpleDocTemplate(path,pagesize=(landscape(A4) if l["level"] == "A-Level" else A4),rightMargin=28,leftMargin=28,topMargin=28,bottomMargin=28).build(story)

    def class_pdf(self):
        level,cls,year,term,assess=self.selected_context()
        with db() as c:
            ids=[r["id"] for r in c.execute("SELECT id FROM learners WHERE level=? AND class_name=? AND active=1 ORDER BY first_name,last_name",(level,cls))]
        if not ids:return messagebox.showwarning("No learners","No learners in the selected class.")
        folder=filedialog.askdirectory()
        if not folder:return
        try:
            os.makedirs(ONLINE_REPORTS_DIR, exist_ok=True)
            for lid in ids:
                with db() as c:
                    r=c.execute("SELECT first_name,last_name,admission_no FROM learners WHERE id=?",(lid,)).fetchone()
                safe="_".join((r["first_name"]+"_"+r["last_name"]).split())
                filename=f'{safe}_{r["admission_no"] or lid}.pdf'
                local_path=os.path.join(folder,filename)
                self.pdf_for(lid,local_path)
                # Publish a persistent copy for authenticated browser downloads.
                shutil.copy2(local_path, os.path.join(ONLINE_REPORTS_DIR, filename))
        except Exception as e:return messagebox.showerror("PDF error",str(e))
        messagebox.showinfo(
            "Complete",
            f"Generated {len(ids)} report card PDF files in:\n{folder}"
            f"\n\nOnline downloads: open /downloads/ in your browser."
        )

    def export_csv(self):
        path=filedialog.asksaveasfilename(defaultextension=".csv",filetypes=[("CSV files","*.csv")])
        if not path:return
        level,cls,year,term,assess=self.selected_context()
        aid=ensure_assessment(level,cls,year,term,assess)
        with db() as c:
            subjects=c.execute("SELECT * FROM subjects WHERE level=? AND active=1 ORDER BY name",(level,)).fetchall()
            learners=c.execute("SELECT * FROM learners WHERE level=? AND class_name=? AND active=1 ORDER BY first_name,last_name",(level,cls)).fetchall()
            with open(path,"w",newline="",encoding="utf-8-sig") as f:
                w=csv.writer(f); w.writerow(["Admission No.","Index No.","Learner","Subject","Paper 1","Paper 2","Paper 3"])
                for l in learners:
                    for s in subjects:
                        m=c.execute("SELECT * FROM marks WHERE learner_id=? AND subject_id=? AND assessment_id=?",(l["id"],s["id"],aid)).fetchone()
                        if m:w.writerow([l["admission_no"],l["index_no"],l["first_name"]+" "+l["last_name"],s["name"],m["paper1"],m["paper2"],m["paper3"]])
        messagebox.showinfo("Exported","Class marks exported.")

if __name__=="__main__":
    init_db()
    App().mainloop()
