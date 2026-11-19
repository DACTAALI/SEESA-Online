"""Run basic pre-deployment checks for the SEESA Render package."""
from pathlib import Path
import sqlite3
import sys
root = Path(__file__).resolve().parent
required = ['app.py','desktop_app.py','Dockerfile','requirements.txt','render.yaml','seesa_reports.db']
missing = [x for x in required if not (root/x).exists()]
if missing:
    print('Missing required files:', ', '.join(missing))
    sys.exit(1)
try:
    compile((root/'app.py').read_text(encoding='utf-8'), str(root/'app.py'), 'exec')
except Exception as exc:
    print('Python syntax check failed:', exc)
    sys.exit(1)
with sqlite3.connect(root/'seesa_reports.db') as db:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    needed = {'learners','subjects','assessments','marks','settings'}
    if not needed.issubset(tables):
        print('Seed DB missing tables:', ', '.join(sorted(needed-tables)))
        sys.exit(1)
print('SEESA deployment package check passed.')
