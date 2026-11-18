import os, io, csv, zipfile, secrets, threading, webbrowser
from datetime import datetime
from functools import wraps
from flask import Flask, request, redirect, url_for, session, flash, render_template_string, send_file, abort, Response
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import UniqueConstraint, text, or_

app=Flask(__name__)

# Render runs multiple Gunicorn workers. All workers must share one stable key
# or login cookies can fail when requests are handled by different workers.
secret_key = os.getenv('SECRET_KEY')
if not secret_key:
 if os.getenv('RENDER'):
  raise RuntimeError(
   'Missing SECRET_KEY. In Render, open Environment and add SECRET_KEY '
   'with a long random value, then redeploy.'
  )
 secret_key = 'local-development-only-change-before-deployment'
app.config['SECRET_KEY'] = secret_key
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

uri = os.getenv('DATABASE_URL', 'sqlite:///seesa_online.db').strip()
# Render may provide either legacy postgres:// or postgresql:// URLs.
# The project installs psycopg v3, so select its SQLAlchemy dialect explicitly.
if uri.startswith('postgres://'):
 uri = uri.replace('postgres://', 'postgresql+psycopg://', 1)
elif uri.startswith('postgresql://'):
 uri = uri.replace('postgresql://', 'postgresql+psycopg://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = uri
app.config['SQLALCHEMY_TRACK_MODIFICATIONS']=False
app.config['SQLALCHEMY_ENGINE_OPTIONS']={'pool_pre_ping':True}
db=SQLAlchemy(app)

class User(db.Model):
 id=db.Column(db.Integer,primary_key=True); username=db.Column(db.String(80),unique=True,nullable=False); password=db.Column(db.String(255),nullable=False); full_name=db.Column(db.String(160),default=''); role=db.Column(db.String(20),default='teacher'); active=db.Column(db.Boolean,default=True)
class Setting(db.Model): key=db.Column(db.String(80),primary_key=True); value=db.Column(db.Text,nullable=False,default='')
class Learner(db.Model):
 id=db.Column(db.Integer,primary_key=True); level=db.Column(db.String(20),nullable=False); class_name=db.Column(db.String(30),nullable=False); stream=db.Column(db.String(40),default=''); admission_no=db.Column(db.String(80)); index_no=db.Column(db.String(80)); first_name=db.Column(db.String(100),nullable=False); last_name=db.Column(db.String(100),default=''); gender=db.Column(db.String(20),default=''); year=db.Column(db.Integer); combination=db.Column(db.String(100),default=''); guardian=db.Column(db.String(160),default=''); phone=db.Column(db.String(60),default=''); active=db.Column(db.Boolean,default=True)
class Subject(db.Model):
 id=db.Column(db.Integer,primary_key=True); level=db.Column(db.String(20),nullable=False); code=db.Column(db.String(30),default=''); name=db.Column(db.String(120),nullable=False); paper_count=db.Column(db.Integer,default=1); max_mark=db.Column(db.Float,default=100); active=db.Column(db.Boolean,default=True); __table_args__=(UniqueConstraint('level','name'),)
class LearnerSubject(db.Model): learner_id=db.Column(db.Integer,db.ForeignKey('learner.id',ondelete='CASCADE'),primary_key=True); subject_id=db.Column(db.Integer,db.ForeignKey('subject.id'),primary_key=True); subject_type=db.Column(db.String(20),nullable=False)
class Assessment(db.Model):
 id=db.Column(db.Integer,primary_key=True); level=db.Column(db.String(20)); class_name=db.Column(db.String(30)); year=db.Column(db.Integer); term=db.Column(db.String(20)); assessment=db.Column(db.String(30)); __table_args__=(UniqueConstraint('level','class_name','year','term','assessment'),)
class Mark(db.Model):
 id=db.Column(db.Integer,primary_key=True); learner_id=db.Column(db.Integer,db.ForeignKey('learner.id',ondelete='CASCADE')); subject_id=db.Column(db.Integer,db.ForeignKey('subject.id')); assessment_id=db.Column(db.Integer,db.ForeignKey('assessment.id',ondelete='CASCADE')); paper1=db.Column(db.Float); paper2=db.Column(db.Float); paper3=db.Column(db.Float); __table_args__=(UniqueConstraint('learner_id','subject_id','assessment_id'),)
class GradeRule(db.Model): id=db.Column(db.Integer,primary_key=True); level=db.Column(db.String(20)); subject=db.Column(db.String(120),default=''); combination=db.Column(db.String(100),default=''); min_mark=db.Column(db.Float); grade=db.Column(db.String(10)); description=db.Column(db.String(255),default=''); points=db.Column(db.Float); priority=db.Column(db.Integer,default=0)
class Comment(db.Model):
 id=db.Column(db.Integer,primary_key=True); learner_id=db.Column(db.Integer,db.ForeignKey('learner.id',ondelete='CASCADE')); assessment_id=db.Column(db.Integer,db.ForeignKey('assessment.id',ondelete='CASCADE')); class_teacher=db.Column(db.String(120),default=''); head_teacher=db.Column(db.String(120),default=''); conduct=db.Column(db.Text,default=''); teacher_comment=db.Column(db.Text,default=''); head_comment=db.Column(db.Text,default=''); __table_args__=(UniqueConstraint('learner_id','assessment_id'),)
class TeacherInitial(db.Model): id=db.Column(db.Integer,primary_key=True); subject_name=db.Column(db.String(120),unique=True); initials=db.Column(db.String(30),default='')

DEFAULTS={'school_name':'SEESA HIGH SCHOOL','school_address':'Mityana, Uganda','school_motto':'','head_teacher':'','grading_mode':'Uganda configurable','a_level_subjects':'GENERAL PAPER,ICT,Subsidiary Mathematics,Subsidiary ICT','o_level_subjects':'ENGLISH LANGUAGE,MATHEMATICS,BIOLOGY,CHEMISTRY,PHYSICS,HISTORY AND POLITICAL EDUCATION,GEOGRAPHY,CRE,AGRICULTURE,ICT'}
def setting(k):
 x=db.session.get(Setting,k); return x.value if x else DEFAULTS.get(k,'')
def setsetting(k,v):
 x=db.session.get(Setting,k)
 if not x: x=Setting(key=k); db.session.add(x)
 x.value=v

def login_required(f):
 @wraps(f)
 def w(*a,**kw):
  if not session.get('uid'): return redirect(url_for('login',next=request.path))
  u=db.session.get(User,session['uid'])
  if not u or not u.active: session.clear(); return redirect(url_for('login'))
  return f(*a,**kw)
 return w
def admin_required(f):
 @wraps(f)
 @login_required
 def w(*a,**kw):
  if session.get('role')!='admin': abort(403)
  return f(*a,**kw)
 return w

BASE='''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ title }} | SEESA</title><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"><style>body{background:#f3f6fa;color:#243247}.navbar{background:#17365d}.navbar-brand,.navbar a{color:white!important}.sidebar{background:#fff;border-radius:12px;padding:14px;box-shadow:0 2px 12px #172b4d10}.sidebar a{display:block;padding:10px;color:#24415f;text-decoration:none;border-radius:7px}.sidebar a:hover{background:#edf3fa}.panel{background:#fff;border:0;border-radius:12px;box-shadow:0 2px 14px #172b4d10}.btn-primary{background:#17365d;border-color:#17365d}.table thead{background:#eaf0f7}.muted{color:#718096}.form-label{font-weight:600;font-size:.9rem}</style></head><body><nav class="navbar navbar-expand-lg"><div class="container-fluid"><a class="navbar-brand fw-bold" href="{{ url_for('dashboard') }}">SEESA REPORT CARD MANAGER</a><div class="text-white ms-auto">{{ session.get('full_name','') }} · {{ session.get('role','') }} &nbsp; <a href="{{ url_for('logout') }}">Sign out</a></div></div></nav><div class="container-fluid py-4"><div class="row g-3"><aside class="col-lg-2"><div class="sidebar"><div class="fw-bold mb-2">MAIN MENU</div>{% for ep,label in [('dashboard','Dashboard'),('learners','Learners'),('marks','Marks Entry'),('reports','Report Cards'),('initials','Teacher Initials'),('settings','Settings & Subjects'),('users','User Accounts')] %}{% if ep!='users' or session.get('role')=='admin' %}<a href="{{ url_for(ep) }}">{{ label }}</a>{% endif %}{% endfor %}</div></aside><main class="col-lg-10">{% with messages=get_flashed_messages(with_categories=true) %}{% for cat,msg in messages %}<div class="alert alert-{{cat}} alert-dismissible">{{msg}}<button class="btn-close" data-bs-dismiss="alert"></button></div>{% endfor %}{% endwith %}{{ body|safe }}</main></div></div><script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script></body></html>'''
def page(title,body,**ctx): return render_template_string(BASE,title=title,body=render_template_string(body,**ctx),**ctx)
def ctxform(): return {'level':request.values.get('level','O-Level'),'cls':request.values.get('cls','S.1'),'year':request.values.get('year',str(datetime.now().year)),'term':request.values.get('term','TERM 1'),'assess':request.values.get('assess','END OF TERM')}
def assessment_for(level,cls,year,term,assess):
 a=Assessment.query.filter_by(level=level,class_name=cls,year=int(year),term=term,assessment=assess).first()
 if not a: a=Assessment(level=level,class_name=cls,year=int(year),term=term,assessment=assess); db.session.add(a); db.session.flush()
 return a

def grade(level,mark,subject=''):
 if mark is None:return ('','')
 if not 0<=float(mark)<=100:return ('','Mark must be between 0 and 100')
 n=subject.strip().upper()
 if level=='A-Level' and (n in {'GENERAL PAPER','GP','SUBSIDIARY MATHEMATICS','SUB MATH','SUBSIDIARY MATH','SUB ICT'} or 'SUBSIDIARY' in n): return ('O','Ordinary achievement') if mark>=50 else ('F','Needs improvement')
 bands=[(75,'D1','Distinction'),(70,'D2','Distinction'),(65,'C3','Credit'),(60,'C4','Credit'),(55,'C5','Credit'),(50,'C6','Credit'),(45,'P7','Pass'),(40,'P8','Pass'),(0,'F9','Needs improvement')] if level=='O-Level' else [(80,'A','Exceptional achievement'),(70,'B','Outstanding performance'),(60,'C','Satisfactory performance'),(50,'D','Basic understanding'),(40,'E','Elementary understanding'),(0,'F','Needs improvement')]
 return next(( (g,d) for t,g,d in bands if mark>=t),('',''))
def graded(learner,subject,mark):
 r=GradeRule.query.filter(GradeRule.level==learner.level,GradeRule.min_mark<=mark,or_(GradeRule.subject=='',GradeRule.subject==subject.upper()),or_(GradeRule.combination=='',db.func.upper(GradeRule.combination)==(learner.combination or '').upper())).order_by((GradeRule.subject!='').desc(),(GradeRule.combination!='').desc(),GradeRule.priority.desc(),GradeRule.min_mark.desc()).first() if mark is not None else None
 if r:return r.grade,r.description,r.points
 g,d=grade(learner.level,mark,subject); pts={'D1':1,'D2':2,'C3':3,'C4':4,'C5':5,'C6':6,'P7':7,'P8':8,'F9':9,'A':5,'B':4,'C':3,'D':2,'E':1}.get(g)
 return g,d,pts

def eligible(learner,subject):
 if learner.level!='A-Level' or subject.name.strip().upper() in ('GP','GENERAL PAPER'):return True
 link=LearnerSubject.query.filter_by(learner_id=learner.id,subject_id=subject.id).first()
 has= LearnerSubject.query.filter_by(learner_id=learner.id).first()
 if link:return True
 if has:return False
 code=(subject.code or '').upper().strip(); comb=(learner.combination or '').upper().replace(' ','')
 return bool(code and (code in comb if len(code)>1 else code in comb))

@app.route('/login',methods=['GET','POST'])
def login():
 if request.method=='POST':
  u=User.query.filter_by(username=request.form['username'].strip(),active=True).first()
  if u and check_password_hash(u.password,request.form['password']):
   session.clear()
   session.update(uid=u.id,role=u.role,full_name=u.full_name or u.username)
   # Only allow a local relative redirect, never an external website.
   next_url = request.args.get('next', '')
   if not next_url.startswith('/') or next_url.startswith('//'):
    next_url = url_for('dashboard')
   return redirect(next_url)
  flash('Invalid username or password.','danger')
 return render_template_string('''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"><style>body{background:linear-gradient(135deg,#17365d,#3977a8);min-height:100vh;display:grid;place-items:center}.login{width:min(420px,94vw);background:white;padding:34px;border-radius:16px;box-shadow:0 15px 50px #0003}</style></head><body><form class="login" method="post"><h3 class="mb-1">SEESA</h3><p class="text-muted">Report Card Manager · Online</p>{% with m=get_flashed_messages(with_categories=true) %}{% for c,t in m %}<div class="alert alert-{{c}}">{{t}}</div>{% endfor %}{% endwith %}<label class="form-label">Username</label><input class="form-control mb-3" name="username" required autofocus><label class="form-label">Password</label><input class="form-control mb-4" type="password" name="password" required><button class="btn btn-primary w-100">Sign in</button></form></body></html>''')
@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))
@app.route('/')
@login_required
def dashboard():
 return page('Dashboard','''<h3 class="mb-3">Dashboard</h3><div class="row g-3">{% for n,v in stats %}<div class="col-md-3"><div class="panel p-4"><div class="muted">{{n}}</div><div class="display-6 fw-bold">{{v}}</div></div></div>{% endfor %}</div><div class="panel p-4 mt-3"><h5>Welcome to SEESA Report Card Manager</h5><p class="muted mb-0">Manage O-Level and A-Level learners, subjects, assessments, marks and report cards from one shared online workspace.</p></div>''',stats=[('Active learners',Learner.query.filter_by(active=True).count()),('O-Level learners',Learner.query.filter_by(level='O-Level',active=True).count()),('A-Level learners',Learner.query.filter_by(level='A-Level',active=True).count()),('Subjects',Subject.query.filter_by(active=True).count())])

@app.route('/learners',methods=['GET','POST'])
@login_required
def learners():
 if request.method=='POST':
  f=request.form; lid=f.get('id'); l=db.session.get(Learner,int(lid)) if lid else Learner()
  l.level=f.get('level'); l.class_name=f.get('class_name'); l.stream=f.get('stream',''); l.admission_no=f.get('admission_no',''); l.index_no=f.get('index_no',''); l.first_name=f.get('first_name','').strip(); l.last_name=f.get('last_name','').strip(); l.gender=f.get('gender',''); l.year=int(f.get('year') or datetime.now().year); l.combination=f.get('combination',''); l.guardian=f.get('guardian',''); l.phone=f.get('phone',''); l.active=True
  if not l.first_name: flash('First name is required.','danger')
  else: db.session.add(l); db.session.commit(); flash('Learner saved.','success')
  return redirect(url_for('learners'))
 q=request.args.get('q',''); query=Learner.query
 if q: query=query.filter(or_(Learner.first_name.ilike(f'%{q}%'),Learner.last_name.ilike(f'%{q}%'),Learner.admission_no.ilike(f'%{q}%')))
 rows=query.order_by(Learner.class_name,Learner.first_name,Learner.last_name).limit(500).all()
 return page('Learners','''<h3>Learners</h3><div class="panel p-3 mb-3"><form method="post" class="row g-2"><input type="hidden" name="id"><div class="col-md-2"><label class="form-label">Level</label><select class="form-select" name="level"><option>O-Level</option><option>A-Level</option></select></div><div class="col-md-2"><label class="form-label">Class</label><input class="form-control" name="class_name" placeholder="S.1" required></div><div class="col-md-2"><label class="form-label">First name</label><input class="form-control" name="first_name" required></div><div class="col-md-2"><label class="form-label">Last name</label><input class="form-control" name="last_name"></div><div class="col-md-2"><label class="form-label">Admission No.</label><input class="form-control" name="admission_no"></div><div class="col-md-2"><label class="form-label">Index No.</label><input class="form-control" name="index_no"></div><div class="col-md-2"><label class="form-label">Gender</label><select class="form-select" name="gender"><option></option><option>Male</option><option>Female</option></select></div><div class="col-md-2"><label class="form-label">Year</label><input class="form-control" name="year" type="number" value="{{year}}"></div><div class="col-md-2"><label class="form-label">Stream</label><input class="form-control" name="stream"></div><div class="col-md-2"><label class="form-label">Combination</label><input class="form-control" name="combination"></div><div class="col-md-2"><label class="form-label">Guardian</label><input class="form-control" name="guardian"></div><div class="col-md-2"><label class="form-label">Phone</label><input class="form-control" name="phone"></div><div class="col-md-2 d-flex align-items-end"><button class="btn btn-primary w-100">Save learner</button></div></form></div><div class="d-flex justify-content-between mb-2"><form class="d-flex gap-2"><input class="form-control" name="q" value="{{q}}" placeholder="Search learners"><button class="btn btn-outline-primary">Search</button></form><form method="post" action="{{url_for('import_learners')}}" enctype="multipart/form-data" class="d-flex gap-2"><input class="form-control" type="file" name="file" accept=".csv,.xlsx" required><button class="btn btn-outline-secondary">Import CSV/XLSX</button></form></div><div class="panel p-3"><div class="table-responsive"><table class="table table-hover"><thead><tr><th>Name</th><th>Admission</th><th>Level</th><th>Class</th><th>Stream</th><th>Combination</th><th></th></tr></thead><tbody>{% for l in rows %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.admission_no or ''}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td>{{l.stream}}</td><td>{{l.combination}}</td><td><a class="btn btn-sm btn-outline-danger" href="{{url_for('delete_learner',lid=l.id)}}" onclick="return confirm('Deactivate this learner?')">Deactivate</a></td></tr>{% else %}<tr><td colspan="7">No learners found.</td></tr>{% endfor %}</tbody></table></div></div>''',rows=rows,q=q,year=datetime.now().year)
@app.route('/learners/delete/<int:lid>')
@login_required
def delete_learner(lid): l=db.session.get(Learner,lid); l.active=False if l else False; db.session.commit(); flash('Learner deactivated.','success'); return redirect(url_for('learners'))
@app.route('/learners/import',methods=['POST'])
@login_required
def import_learners():
 f=request.files.get('file')
 if not f: flash('Choose a file.','danger'); return redirect(url_for('learners'))
 try:
  if f.filename.lower().endswith('.csv'): rows=list(csv.DictReader(io.StringIO(f.stream.read().decode('utf-8-sig'))))
  else:
   from openpyxl import load_workbook
   wb=load_workbook(f,read_only=True,data_only=True); ws=wb.active; vals=list(ws.values); headers=[str(x or '').strip().lower().replace(' ','_') for x in vals[0]]; rows=[dict(zip(headers,r)) for r in vals[1:]]
  count=0
  for r in rows:
   r={str(k).strip().lower().replace(' ','_'):v for k,v in r.items()}; first=str(r.get('first_name') or r.get('firstname') or '').strip()
   if not first: continue
   l=Learner(level=str(r.get('level') or 'O-Level'),class_name=str(r.get('class_name') or r.get('class') or 'S.1'),first_name=first,last_name=str(r.get('last_name') or ''),admission_no=str(r.get('admission_no') or ''),index_no=str(r.get('index_no') or ''),gender=str(r.get('gender') or ''),stream=str(r.get('stream') or ''),combination=str(r.get('combination') or ''),year=int(r.get('year') or datetime.now().year),guardian=str(r.get('guardian') or ''),phone=str(r.get('phone') or '')); db.session.add(l); count+=1
  db.session.commit(); flash(f'Imported {count} learner(s).','success')
 except Exception as e: db.session.rollback(); flash(f'Import failed: {e}','danger')
 return redirect(url_for('learners'))

@app.route('/marks',methods=['GET','POST'])
@login_required
def marks():
 c=ctxform(); subs=Subject.query.filter_by(level=c['level'],active=True).order_by(Subject.name).all(); selected=int(request.values.get('subject_id') or (subs[0].id if subs else 0)); subject=db.session.get(Subject,selected) if selected else None; learners_list=[]; values={}; status='Choose context and subject, then load learners.'
 if request.method=='POST' and request.form.get('action')=='save':
  subject=db.session.get(Subject,int(request.form['subject_id'])); c=ctxform(); a=assessment_for(c['level'],c['cls'],c['year'],c['term'],c['assess']); errors=[]; pending=[]
  for lid in request.form.getlist('learner_id'):
   vals=[]
   for n in range(1,4):
    raw=request.form.get(f'p{n}_{lid}','').strip()
    try: v=float(raw) if raw else None
    except: errors.append(f'Invalid mark for learner ID {lid}, paper {n}.'); v=None
    if v is not None and not 0<=v<=100: errors.append(f'Mark for learner ID {lid}, paper {n} must be 0–100.')
    vals.append(v)
   pending.append((int(lid),vals))
  if errors: flash(' '.join(errors),'danger')
  else:
   for lid,vals in pending:
    m=Mark.query.filter_by(learner_id=lid,subject_id=subject.id,assessment_id=a.id).first()
    if not m: m=Mark(learner_id=lid,subject_id=subject.id,assessment_id=a.id); db.session.add(m)
    m.paper1,m.paper2,m.paper3=vals
   db.session.commit(); flash('Marks saved successfully.','success')
  return redirect(url_for('marks',**c,subject_id=subject.id))
 if subject:
  learners_list=Learner.query.filter_by(level=c['level'],class_name=c['cls'],active=True).order_by(Learner.first_name,Learner.last_name).all(); learners_list=[l for l in learners_list if eligible(l,subject)]; a=Assessment.query.filter_by(level=c['level'],class_name=c['cls'],year=int(c['year']),term=c['term'],assessment=c['assess']).first()
  for l in learners_list:
   m=Mark.query.filter_by(learner_id=l.id,subject_id=subject.id,assessment_id=a.id).first() if a else None; values[l.id]=[getattr(m,f'paper{i}') if m else None for i in range(1,4)]
  status=f'{len(learners_list)} eligible learner(s) for {subject.name}.'
 return page('Marks Entry','''<h3>Marks Entry</h3><div class="panel p-3 mb-3"><form method="get" class="row g-2"><div class="col-md-2"><label class="form-label">Level</label><select name="level" class="form-select"><option {{'selected' if c.level=='O-Level'}}>O-Level</option><option {{'selected' if c.level=='A-Level'}}>A-Level</option></select></div><div class="col-md-1"><label class="form-label">Class</label><input class="form-control" name="cls" value="{{c.cls}}"></div><div class="col-md-2"><label class="form-label">Year</label><input class="form-control" type="number" name="year" value="{{c.year}}"></div><div class="col-md-2"><label class="form-label">Term</label><select class="form-select" name="term">{% for t in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if c.term==t}}>{{t}}</option>{% endfor %}</select></div><div class="col-md-2"><label class="form-label">Assessment</label><select class="form-select" name="assess">{% for t in ['MID TERM','END OF TERM'] %}<option {{'selected' if c.assess==t}}>{{t}}</option>{% endfor %}</select></div><div class="col-md-3"><label class="form-label">Subject</label><select class="form-select" name="subject_id">{% for s in subs %}<option value="{{s.id}}" {{'selected' if subject and subject.id==s.id}}>{{s.name}}</option>{% endfor %}</select></div><div class="col-12"><button class="btn btn-primary">Load learners</button></div></form></div><p class="muted">{{status}}</p><form method="post"><input type="hidden" name="action" value="save">{% for k,v in c.items() %}<input type="hidden" name="{{k}}" value="{{v}}">{% endfor %}<input type="hidden" name="subject_id" value="{{subject.id if subject else ''}}"><div class="panel p-3 table-responsive"><table class="table align-middle"><thead><tr><th>Learner</th><th>Paper 1</th><th>Paper 2</th><th>Paper 3</th></tr></thead><tbody>{% for l in learner_rows %}<tr><td>{{l.first_name}} {{l.last_name}} <small class="muted">{{l.admission_no or l.id}}</small><input type="hidden" name="learner_id" value="{{l.id}}"></td>{% for n in range(1,4) %}<td>{% if n<=subject.paper_count %}<input class="form-control" style="max-width:120px" type="number" min="0" max="100" step="0.01" name="p{{n}}_{{l.id}}" value="{{values[l.id][n-1] if values[l.id][n-1] is not none else ''}}">{% else %}—{% endif %}</td>{% endfor %}</tr>{% endfor %}</tbody></table>{% if learner_rows %}<button class="btn btn-primary">Save marks</button>{% endif %}</div></form>''',c=c,subs=subs,subject=subject,learner_rows=learners_list,values=values,status=status)

@app.route('/reports',methods=['GET'])
@login_required
def reports():
 c=ctxform(); rows=Learner.query.filter_by(level=c['level'],class_name=c['cls'],active=True).order_by(Learner.first_name,Learner.last_name).all()
 return page('Report Cards','''<h3>Report Cards</h3><div class="panel p-3 mb-3"><form class="row g-2"><div class="col-md-2"><label class="form-label">Level</label><select name="level" class="form-select"><option {{'selected' if c.level=='O-Level'}}>O-Level</option><option {{'selected' if c.level=='A-Level'}}>A-Level</option></select></div><div class="col-md-2"><label class="form-label">Class</label><input name="cls" class="form-control" value="{{c.cls}}"></div><div class="col-md-2"><label class="form-label">Year</label><input name="year" type="number" class="form-control" value="{{c.year}}"></div><div class="col-md-2"><label class="form-label">Term</label><select name="term" class="form-select">{% for t in ['TERM 1','TERM 2','TERM 3'] %}<option {{'selected' if c.term==t}}>{{t}}</option>{% endfor %}</select></div><div class="col-md-2"><label class="form-label">Assessment</label><select name="assess" class="form-select">{% for t in ['MID TERM','END OF TERM'] %}<option {{'selected' if c.assess==t}}>{{t}}</option>{% endfor %}</select></div><div class="col-md-2 d-flex align-items-end"><button class="btn btn-primary w-100">Load class</button></div></form></div><div class="panel p-3"><div class="table-responsive"><table class="table"><thead><tr><th>Learner</th><th>Admission</th><th>Level</th><th>Class</th><th>Report</th></tr></thead><tbody>{% for l in rows %}<tr><td>{{l.first_name}} {{l.last_name}}</td><td>{{l.admission_no}}</td><td>{{l.level}}</td><td>{{l.class_name}}</td><td><a class="btn btn-sm btn-outline-primary" href="{{url_for('report_pdf',lid=l.id,**c)}}">Preview / PDF</a></td></tr>{% endfor %}</tbody></table>{% if rows %}<a class="btn btn-primary" href="{{url_for('class_reports',**c)}}">Download whole class PDF ZIP</a><a class="btn btn-outline-secondary ms-2" href="{{url_for('export_marks',**c)}}">Export marks CSV</a>{% endif %}</div></div>''',c=c,rows=rows)

def report_rows(l,c):
 a=Assessment.query.filter_by(level=l.level,class_name=l.class_name,year=int(c['year']),term=c['term'],assessment=c['assess']).first(); mid=Assessment.query.filter_by(level=l.level,class_name=l.class_name,year=int(c['year']),term=c['term'],assessment='MID TERM').first(); end=Assessment.query.filter_by(level=l.level,class_name=l.class_name,year=int(c['year']),term=c['term'],assessment='END OF TERM').first()
 subs=Subject.query.filter_by(level=l.level,active=True).order_by(Subject.name).all(); out=[]
 for s in subs:
  if not eligible(l,s):continue
  if l.level=='A-Level':
   mm=Mark.query.filter_by(learner_id=l.id,subject_id=s.id,assessment_id=mid.id).first() if mid else None; em=Mark.query.filter_by(learner_id=l.id,subject_id=s.id,assessment_id=end.id).first() if end else None
   mvals=[mm.paper1 if mm else None,mm.paper2 if mm else None,mm.paper3 if mm else None]; evals=[em.paper1 if em else None,em.paper2 if em else None,em.paper3 if em else None]
   for i in range(s.paper_count):
    total=(mvals[i]*.2+evals[i]*.8) if mvals[i] is not None and evals[i] is not None else None; g,d,p=graded(l,s.name,total); out.append((s.name,s.code or f'P{i+1}',mvals[i],evals[i],total,g,d,p))
  else:
   m=Mark.query.filter_by(learner_id=l.id,subject_id=s.id,assessment_id=a.id).first() if a else None; vals=[m.paper1 if m else None,m.paper2 if m else None,m.paper3 if m else None]; present=[v for v in vals[:s.paper_count] if v is not None]; total=sum(present) if present else None; g,d,p=graded(l,s.name,total); out.append((s.name,s.code, total,None,total,g,d,p))
 return out

def make_pdf(l,c):
 from reportlab.lib.pagesizes import A4,landscape
 from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,TableStyle
 from reportlab.lib import colors
 from reportlab.lib.styles import getSampleStyleSheet,ParagraphStyle
 from reportlab.lib.enums import TA_CENTER
 b=io.BytesIO(); rows=report_rows(l,c); styles=getSampleStyleSheet(); story=[Paragraph(setting('school_name'),styles['Title']),Paragraph(setting('school_address'),ParagraphStyle('addr',parent=styles['Normal'],alignment=TA_CENTER)),Paragraph(setting('school_motto'),ParagraphStyle('motto',parent=styles['Normal'],alignment=TA_CENTER)),Spacer(1,10),Paragraph(f"{c['term']} {c['year']} — {c['assess']} REPORT CARD",styles['Heading2']),Paragraph(f"Learner: {l.first_name} {l.last_name} &nbsp;&nbsp; Class: {l.class_name} &nbsp;&nbsp; Level: {l.level} &nbsp;&nbsp; Admission: {l.admission_no or ''}",styles['Normal']),Spacer(1,10)]
 if l.level=='A-Level': data=[['SUBJECT','CODE','MID TERM','END TERM','TOTAL','GRADE','TEACHER REMARKS','INITIALS']]
 else:data=[['SUBJECT','MARK','GRADE','TEACHER REMARKS']]
 for name,code,mid,end,total,g,d,p in rows:
  init=TeacherInitial.query.filter(db.func.lower(TeacherInitial.subject_name)==name.lower()).first(); initials=init.initials if init else ''
  if l.level=='A-Level':data.append([name,code,'' if mid is None else f'{mid:g}','' if end is None else f'{end:g}','' if total is None else f'{total:g}',g,d,initials])
  else:data.append([name,'' if total is None else f'{total:g}',g,d])
 widths=[90,42,50,50,45,38,125,38] if l.level=='A-Level' else [175,55,55,205]; t=Table(data,colWidths=widths,repeatRows=1); t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#17365d')),('TEXTCOLOR',(0,0),(-1,0),colors.white),('GRID',(0,0),(-1,-1),.4,colors.grey),('FONTSIZE',(0,0),(-1,-1),7.5),('PADDING',(0,0),(-1,-1),5)])); story += [t,Spacer(1,12)]
 comment=Comment.query.filter_by(learner_id=l.id,assessment_id=(Assessment.query.filter_by(level=l.level,class_name=l.class_name,year=int(c['year']),term=c['term'],assessment=c['assess']).first().id if Assessment.query.filter_by(level=l.level,class_name=l.class_name,year=int(c['year']),term=c['term'],assessment=c['assess']).first() else -1)).first()
 if comment: story += [Paragraph('Class teacher: '+(comment.teacher_comment or comment.conduct or ''),styles['Normal']),Paragraph('Head teacher: '+(comment.head_comment or ''),styles['Normal'])]
 story += [Spacer(1,20),Paragraph('Class Teacher: ____________________________',styles['Normal']),Spacer(1,12),Paragraph('Head Teacher: ____________________________',styles['Normal'])]
 SimpleDocTemplate(b,pagesize=landscape(A4) if l.level=='A-Level' else A4,rightMargin=25,leftMargin=25,topMargin=25,bottomMargin=25).build(story); b.seek(0); return b
@app.route('/report/<int:lid>.pdf')
@login_required
def report_pdf(lid):
 l=db.session.get(Learner,lid)
 if not l:abort(404)
 c=ctxform(); return send_file(make_pdf(l,c),mimetype='application/pdf',as_attachment=False,download_name=f'{l.first_name}_{l.last_name}_report.pdf')
@app.route('/reports/class.zip')
@login_required
def class_reports():
 c=ctxform(); ls=Learner.query.filter_by(level=c['level'],class_name=c['cls'],active=True).all(); z=io.BytesIO()
 with zipfile.ZipFile(z,'w',zipfile.ZIP_DEFLATED) as f:
  for l in ls: f.writestr(f'{l.first_name}_{l.last_name}_{l.id}.pdf',make_pdf(l,c).getvalue())
 z.seek(0); return send_file(z,mimetype='application/zip',as_attachment=True,download_name=f"{c['cls']}_{c['term']}_{c['year']}_reports.zip")
@app.route('/reports/export.csv')
@login_required
def export_marks():
 c=ctxform(); s=io.StringIO(); w=csv.writer(s); w.writerow(['Learner ID','Learner','Subject','Mark','Grade','Remarks'])
 for l in Learner.query.filter_by(level=c['level'],class_name=c['cls'],active=True).all():
  for r in report_rows(l,c):w.writerow([l.id,l.first_name+' '+l.last_name,r[0],r[4],r[5],r[6]])
 return Response('\ufeff'+s.getvalue(),mimetype='text/csv',headers={'Content-Disposition':f"attachment; filename={c['cls']}_marks.csv"})

@app.route('/initials',methods=['GET','POST'])
@login_required
def initials():
 if request.method=='POST':
  name=request.form['subject_name'].strip(); val=request.form['initials'].strip(); x=TeacherInitial.query.filter_by(subject_name=name).first()
  if not x:x=TeacherInitial(subject_name=name); db.session.add(x)
  x.initials=val; db.session.commit(); flash('Teacher initials saved.','success'); return redirect(url_for('initials'))
 return page('Teacher Initials','''<h3>Teacher Initials</h3><div class="panel p-3 mb-3"><form method="post" class="row g-2"><div class="col-md-6"><label class="form-label">Subject name</label><input name="subject_name" class="form-control" required></div><div class="col-md-3"><label class="form-label">Initials</label><input name="initials" class="form-control" required></div><div class="col-md-3 d-flex align-items-end"><button class="btn btn-primary w-100">Save initials</button></div></form></div><div class="panel p-3"><table class="table"><tr><th>Subject</th><th>Initials</th></tr>{% for x in rows %}<tr><td>{{x.subject_name}}</td><td>{{x.initials}}</td></tr>{% endfor %}</table></div>''',rows=TeacherInitial.query.order_by(TeacherInitial.subject_name).all())

@app.route('/settings',methods=['GET','POST'])
@login_required
def settings():
 if request.method=='POST':
  for k in ['school_name','school_address','school_motto','head_teacher'] : setsetting(k,request.form.get(k,''))
  db.session.commit(); flash('School details saved.','success'); return redirect(url_for('settings'))
 return page('Settings','''<h3>School Setup & Subjects</h3><div class="panel p-3 mb-3"><form method="post" class="row g-3">{% for k,label in [('school_name','School name'),('school_address','School address'),('school_motto','School motto'),('head_teacher','Head teacher')] %}<div class="col-md-6"><label class="form-label">{{label}}</label><input class="form-control" name="{{k}}" value="{{vals[k]}}"></div>{% endfor %}<div class="col-12"><button class="btn btn-primary">Save school details</button></div></form></div><div class="panel p-3 mb-3"><h5>Add subject</h5><form method="post" action="{{url_for('add_subject')}}" class="row g-2"><div class="col-md-2"><select name="level" class="form-select"><option>O-Level</option><option>A-Level</option></select></div><div class="col-md-2"><input name="code" class="form-control" placeholder="Code"></div><div class="col-md-5"><input name="name" class="form-control" placeholder="Subject name" required></div><div class="col-md-1"><select name="paper_count" class="form-select"><option>1</option><option>2</option><option>3</option></select></div><div class="col-md-2"><button class="btn btn-primary w-100">Add subject</button></div></form></div><div class="panel p-3"><h5>Subjects</h5><table class="table"><tr><th>Level</th><th>Code</th><th>Name</th><th>Papers</th><th></th></tr>{% for s in subjects %}<tr><td>{{s.level}}</td><td>{{s.code}}</td><td>{{s.name}}</td><td>{{s.paper_count}}</td><td><a href="{{url_for('toggle_subject',sid=s.id)}}" class="btn btn-sm btn-outline-secondary">{{'Deactivate' if s.active else 'Activate'}}</a></td></tr>{% endfor %}</table></div>''',vals={k:setting(k) for k in ['school_name','school_address','school_motto','head_teacher']},subjects=Subject.query.order_by(Subject.level,Subject.name).all())
@app.route('/subjects/add',methods=['POST'])
@login_required
def add_subject():
 f=request.form
 try: db.session.add(Subject(level=f['level'],code=f.get('code',''),name=f['name'].strip(),paper_count=int(f.get('paper_count',1)))); db.session.commit(); flash('Subject added.','success')
 except Exception as e: db.session.rollback(); flash(f'Could not add subject: {e}','danger')
 return redirect(url_for('settings'))
@app.route('/subjects/<int:sid>/toggle')
@login_required
def toggle_subject(sid):
 s=db.session.get(Subject,sid); s.active=not s.active; db.session.commit(); return redirect(url_for('settings'))

@app.route('/users',methods=['GET','POST'])
@admin_required
def users():
 if request.method=='POST':
  f=request.form
  if User.query.filter_by(username=f['username'].strip()).first(): flash('Username already exists.','danger')
  else: db.session.add(User(username=f['username'].strip(),password=generate_password_hash(f['password']),full_name=f.get('full_name',''),role=f.get('role','teacher'))); db.session.commit(); flash('User account created.','success')
 return page('User Accounts','''<h3>User Accounts</h3><div class="panel p-3 mb-3"><form method="post" class="row g-2"><div class="col-md-3"><input name="full_name" class="form-control" placeholder="Full name"></div><div class="col-md-2"><input name="username" class="form-control" placeholder="Username" required></div><div class="col-md-2"><input name="password" type="password" class="form-control" placeholder="Temporary password" required minlength="10"></div><div class="col-md-2"><select name="role" class="form-select"><option value="teacher">Teacher</option><option value="admin">Administrator</option></select></div><div class="col-md-3"><button class="btn btn-primary">Create account</button></div></form></div><div class="panel p-3"><table class="table"><tr><th>Name</th><th>Username</th><th>Role</th><th>Status</th></tr>{% for u in rows %}<tr><td>{{u.full_name}}</td><td>{{u.username}}</td><td>{{u.role}}</td><td>{{'Active' if u.active else 'Disabled'}}</td></tr>{% endfor %}</table></div>''',rows=User.query.order_by(User.username).all())

@app.route('/health')
def health(): return {'status':'ok'}

with app.app_context():
 db.create_all()
 for k,v in DEFAULTS.items():
  if not db.session.get(Setting,k):db.session.add(Setting(key=k,value=v))
 if not User.query.filter_by(role='admin').first():
  username=os.getenv('ADMIN_USERNAME','admin'); password=os.getenv('ADMIN_PASSWORD','')
  if not password: password=secrets.token_urlsafe(18); print('INITIAL ADMIN PASSWORD (save it now):',password)
  db.session.add(User(username=username,password=generate_password_hash(password),full_name='System Administrator',role='admin'))
 db.session.commit()

if __name__ == '__main__':
    port = int(os.getenv('PORT', '5000'))
    # Open the local app in the default browser when running on a computer.
    # Render starts the app through Gunicorn, so this is skipped there.
    if not os.getenv('RENDER'):
        threading.Timer(1.2, lambda: webbrowser.open(f'http://127.0.0.1:{port}/')).start()
    app.run(host='0.0.0.0', port=port, debug=False)
