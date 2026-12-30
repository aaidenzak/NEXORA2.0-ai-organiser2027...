import os, re, json, sqlite3, hashlib, secrets, contextlib
from datetime import datetime, date, timedelta
from typing import Optional
import httpx
from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT=os.path.dirname(os.path.abspath(__file__)); DB_PATH=os.path.join(ROOT,'nexora.db')
def _load_env():
 env_path=os.path.join(ROOT,'.env')
 if os.path.isfile(env_path):
  with open(env_path,'r',encoding='utf-8') as f:
   for raw in f:
    line=raw.strip()
    if not line or line.startswith('#') or '=' not in line: continue
    k,v=line.split('=',1); k=k.strip(); v=v.strip().strip('"').strip("'")
    if k and k not in os.environ: os.environ[k]=v
_load_env()
GEMINI_API_KEY=os.getenv('GEMINI_API_KEY','').strip(); GEMINI_MODEL=os.getenv('GEMINI_MODEL','gemini-flash-latest')
app=FastAPI(title='VELORA Personal Intelligence System',version='2.0.0')
app.mount('/static',StaticFiles(directory=os.path.join(ROOT,'static')),name='static')
@contextlib.contextmanager
def db():
 c=sqlite3.connect(DB_PATH); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON')
 try:
  yield c
  c.commit()
 except Exception:
  c.rollback()
  raise
 finally:
  c.close()
def init_db():
 with db() as c:
  c.executescript('''
  CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT NOT NULL,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,token TEXT,created_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,summary TEXT DEFAULT '',key_points TEXT DEFAULT '[]',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
  CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,name TEXT NOT NULL,description TEXT DEFAULT '',status TEXT DEFAULT 'Active',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
  CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,note_id INTEGER,project_id INTEGER,title TEXT NOT NULL,owner TEXT DEFAULT '',due_date TEXT DEFAULT '',due_iso TEXT DEFAULT '',priority TEXT DEFAULT 'Medium',status TEXT DEFAULT 'Not Started',source TEXT DEFAULT 'Manual',confidence TEXT DEFAULT 'Confirmed',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,FOREIGN KEY(note_id) REFERENCES notes(id) ON DELETE SET NULL,FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL);
  CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,category TEXT DEFAULT 'Personal',content TEXT NOT NULL,pinned INTEGER DEFAULT 0,created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
  CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,event_date TEXT NOT NULL,event_time TEXT DEFAULT '',details TEXT DEFAULT '',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
  CREATE TABLE IF NOT EXISTS commitments(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,note_id INTEGER,title TEXT NOT NULL,person TEXT DEFAULT '',recipient TEXT DEFAULT '',due_date TEXT DEFAULT '',status TEXT DEFAULT 'Open',source TEXT DEFAULT 'Manual',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,FOREIGN KEY(note_id) REFERENCES notes(id) ON DELETE SET NULL);
  CREATE TABLE IF NOT EXISTS preferences(user_id INTEGER PRIMARY KEY,work_start TEXT DEFAULT '09:00',work_end TEXT DEFAULT '17:00',focus_minutes INTEGER DEFAULT 50,goals TEXT DEFAULT '',webhook_url TEXT DEFAULT '',smtp_host TEXT DEFAULT '',smtp_port INTEGER DEFAULT 587,smtp_user TEXT DEFAULT '',smtp_pass TEXT DEFAULT '',notify_email TEXT DEFAULT '',reminders_enabled INTEGER DEFAULT 0,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
  ''')
  cols={r['name'] for r in c.execute('PRAGMA table_info(tasks)').fetchall()}
  if 'due_iso' not in cols:
   c.execute("ALTER TABLE tasks ADD COLUMN due_iso TEXT DEFAULT ''")
  pcols={r['name'] for r in c.execute('PRAGMA table_info(preferences)').fetchall()}
  for col,ddl in [('webhook_url',"TEXT DEFAULT ''"),('smtp_host',"TEXT DEFAULT ''"),('smtp_port','INTEGER DEFAULT 587'),('smtp_user',"TEXT DEFAULT ''"),('smtp_pass',"TEXT DEFAULT ''"),('notify_email',"TEXT DEFAULT ''"),('reminders_enabled','INTEGER DEFAULT 0')]:
   if col not in pcols:
    c.execute(f'ALTER TABLE preferences ADD COLUMN {col} {ddl}')
  ccols={r['name'] for r in c.execute('PRAGMA table_info(commitments)').fetchall()}
  if 'recipient' not in ccols:
   c.execute("ALTER TABLE commitments ADD COLUMN recipient TEXT DEFAULT ''")
  if 'note_id' not in ccols:
   c.execute("ALTER TABLE commitments ADD COLUMN note_id INTEGER")
init_db()
def now(): return datetime.now().isoformat(timespec='seconds')
def pw_hash(p):
 s=secrets.token_hex(16); return s+'$'+hashlib.pbkdf2_hmac('sha256',p.encode(),s.encode(),180000).hex()
def pw_ok(p,stored):
 try:
  s,h=stored.split('$',1); return secrets.compare_digest(hashlib.pbkdf2_hmac('sha256',p.encode(),s.encode(),180000).hex(),h)
 except: return False
def auth(authorization:Optional[str]=Header(default=None)):
 if not authorization or not authorization.startswith('Bearer '): raise HTTPException(401,'Please sign in.')
 with db() as c: r=c.execute('SELECT id,name,email FROM users WHERE token=?',(authorization[7:],)).fetchone()
 if not r: raise HTTPException(401,'Session expired. Please sign in again.')
 return dict(r)
class Register(BaseModel): name:str=Field(min_length=2,max_length=80); email:str; password:str=Field(min_length=8,max_length=100)
class Login(BaseModel): email:str; password:str
class Note(BaseModel): title:str='Untitled note'; content:str=Field(min_length=5,max_length=30000); project_id:Optional[int]=None
class Task(BaseModel): title:str=Field(min_length=2,max_length=250); owner:str=''; due_date:str=''; priority:str='Medium'; status:str='Not Started'; project_id:Optional[int]=None
class Project(BaseModel): name:str; description:str=''
class Memory(BaseModel): category:str='Personal'; content:str; pinned:bool=False
class Event(BaseModel): title:str; event_date:str; event_time:str=''; details:str=''
class Commitment(BaseModel): title:str; person:str=''; recipient:str=''; due_date:str=''
class Prefs(BaseModel): work_start:str='09:00'; work_end:str='17:00'; focus_minutes:int=50; goals:str=''; webhook_url:str=''; reminders_enabled:bool=False
class Ask(BaseModel): prompt:str

_ACTION_RE=re.compile(
 r'\b(need to|needs to|must|should|will|please|remember to|has to|have to|agreed to|send|prepare|submit|review|call|schedule|build|create|finish|complete|deliver|follow up|follow-up|book|pay|meet|update|revise|ask|share|check|fix|write|draft|plan|organise|organize|research|test)\b',
 re.I
)
_NON_ACTION_RE=re.compile(
 r'^(?:we\s+discussed|maybe\b|no\s+owner\s+was\s+assigned|the\s+\w+\s+has\s+not\s+confirmed|.*\b(?:should consider|might|may cover)\b)',
 re.I
)
_DUE_RE=re.compile(
 r'\b('
 r'(?:by|before)\s+the\s+end\s+of\s+(?:the\s+)?(?:week|month)|'
 r'(?:by|before|for)\s+\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b|'
 r'\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)|'
 r'(?:by|before|on|this|next)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|'
 r'this\s+(?:morning|afternoon|evening)|tonight|today|tomorrow|next\s+week|this\s+week|'
 r'monday|tuesday|wednesday|thursday|friday|saturday|sunday|'
 r'\d{4}-\d{2}-\d{2}'
 r')\b',
 re.I
)
_OWNER_RE=re.compile(r'\b([A-Z][a-z]{1,20})\s+(?:will|must|should|needs to|need to|has to)\b')
_SELF_OWNER_RE=re.compile(r'\bI\s+(?:will|must|should|need to|have to)\b')

_MONTHS={'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}
_WEEKDAYS={'monday':0,'tuesday':1,'wednesday':2,'thursday':3,'friday':4,'saturday':5,'sunday':6}

def resolve_due_date(phrase:str,ref:Optional[date]=None)->str:
 if not phrase: return ''
 ref=ref or date.today()
 p=phrase.strip().lower()
 if re.match(r'^\d{4}-\d{2}-\d{2}$',p): return p
 if any(k in p for k in ('today','this evening','this afternoon','this morning','tonight')): return ref.isoformat()
 if 'tomorrow' in p: return (ref+timedelta(days=1)).isoformat()
 if 'end of the week' in p or 'end of week' in p:
  days_to_fri=(4-ref.weekday())%7
  return (ref+timedelta(days=days_to_fri)).isoformat()
 if 'end of the month' in p or 'end of month' in p:
  nxt=(ref.replace(day=28)+timedelta(days=4))
  return (nxt-timedelta(days=nxt.day)).isoformat()
 if 'next week' in p: return (ref+timedelta(days=7-ref.weekday())).isoformat()
 if 'this week' in p: return (ref+timedelta(days=(4-ref.weekday())%7)).isoformat()
 m_day=re.search(r'(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*',p)
 if m_day:
  d_num,m_num=int(m_day.group(1)),_MONTHS[m_day.group(2)]
  try:
   cand=date(ref.year,m_num,d_num)
   if cand<ref-timedelta(days=30): cand=date(ref.year+1,m_num,d_num)
   return cand.isoformat()
  except ValueError: return ''
 for wd,idx in _WEEKDAYS.items():
  if wd in p:
   delta=(idx-ref.weekday())%7
   if 'next ' in p:
    if delta==0 or idx>ref.weekday(): delta+=7
   elif delta==0 and ('by ' in p or 'before ' in p): delta=7
   return (ref+timedelta(days=delta)).isoformat()
 return ''

def extract(content):
 tasks=[]
 for line in re.split(r'[\n.!?]+',content):
  s=line.strip(' -•\t')
  if len(s)<8 or _NON_ACTION_RE.search(s) or not _ACTION_RE.search(s): continue
  due=''
  m=_DUE_RE.search(s)
  if m: due=m.group(0).strip()
  owner=''
  om=_OWNER_RE.search(s)
  if om:
   cand=om.group(1)
   if cand.lower() not in {'the','we','this','that','it','there','someone','everyone'}: owner=cand
  elif _SELF_OWNER_RE.search(s):
   owner='Me'
  recipient=''
  rm=re.search(r'\bto\s+([A-Z][a-z]{1,20})\b',s)
  if rm and rm.group(1).lower() not in {'monday','tuesday','wednesday','thursday','friday','saturday','sunday','january','february','march','april','may','june','july','august','september','october','november','december'}:
   recipient=rm.group(1)
  priority='High' if re.search(r'\b(urgent|asap|critical|important)\b',s,re.I) else 'Medium'
  confidence='Confirmed' if (due and owner) else ('Inferred' if (due or owner) else 'Uncertain')
  tasks.append({'title':s[:240],'owner':owner,'recipient':recipient,'due_date':due,'due_iso':resolve_due_date(due),'priority':priority,'confidence':confidence})
 seen=set(); return [x for x in tasks if not (x['title'].lower() in seen or seen.add(x['title'].lower()))][:25]
async def _call_gemini(prompt:str,expect_json:bool=True):
 if not GEMINI_API_KEY: return None
 models=list(dict.fromkeys([GEMINI_MODEL,'gemini-flash-latest','gemini-3.5-flash-lite','gemini-3.8-flash']))
 cfg={'temperature':0.2}
 if expect_json: cfg['responseMimeType']='application/json'
 async with httpx.AsyncClient(timeout=20) as client:
  for m in models:
   if not m: continue
   url=f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={GEMINI_API_KEY}'
   try:
    r=await client.post(url,json={'contents':[{'parts':[{'text':prompt}]}],'generationConfig':cfg})
    if r.status_code==200:
     txt=r.json()['candidates'][0]['content']['parts'][0]['text'].strip()
     return (json.loads(txt),m) if expect_json else (txt,m)
   except Exception: continue
 return None

async def process_ai(content):
 if not GEMINI_API_KEY:
  sentences=[x.strip(' -•\t') for x in re.split(r'(?<=[.!?])\s+|\n+',content) if x.strip()]
  return {'summary':' '.join(sentences[:3])[:700],'key_points':sentences[:8],'tasks':extract(content),'mode':'offline'}
 prompt='Analyse this personal note. Return JSON with summary, key_points array, tasks array (title,owner,due_date,priority,confidence). Extract only real actions; never invent names or dates. Keep relative dates as written. Text:\n'+content
 res=await _call_gemini(prompt,expect_json=True)
 if res:
  data,model_used=res
  data['mode']=f'gemini ({model_used})'
  for t in data.get('tasks',[]):
   t['due_iso']=resolve_due_date(t.get('due_date',''))
   if not t.get('confidence'): t['confidence']='Confirmed' if (t.get('owner') and t.get('due_date')) else 'Inferred'
  return data
 return {'summary':'AI provider unavailable; showing local analysis.','key_points':content.splitlines()[:8],'tasks':extract(content),'mode':'offline-fallback'}
@app.get('/')
def home(): return FileResponse(os.path.join(ROOT,'static','index.html'))
@app.get('/api/health')
def health(): return {'status':'ok','version':'2.0.0','ai_mode':'gemini' if GEMINI_API_KEY else 'offline','features':['memory','commitments','planner','calendar','projects','documents','insights','agents']}
@app.post('/api/register')
def register(b:Register):
 email=b.email.strip().lower()
 if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$',email): raise HTTPException(400,'Enter a valid email.')
 token=secrets.token_urlsafe(36)
 try:
  with db() as c:
   cur=c.execute('INSERT INTO users(name,email,password_hash,token,created_at) VALUES(?,?,?,?,?)',(b.name.strip(),email,pw_hash(b.password),token,now())); uid=cur.lastrowid
   c.execute('INSERT INTO preferences(user_id) VALUES(?)',(uid,))
 except sqlite3.IntegrityError: raise HTTPException(409,'That email is already registered.')
 return {'token':token,'user':{'id':uid,'name':b.name.strip(),'email':email}}
@app.post('/api/login')
def login(b:Login):
 with db() as c:
  r=c.execute('SELECT * FROM users WHERE email=?',(b.email.strip().lower(),)).fetchone()
  if not r or not pw_ok(b.password,r['password_hash']): raise HTTPException(401,'Incorrect email or password.')
  token=secrets.token_urlsafe(36); c.execute('UPDATE users SET token=? WHERE id=?',(token,r['id']))
 return {'token':token,'user':{'id':r['id'],'name':r['name'],'email':r['email']}}
@app.post('/api/logout')
def logout(u=Depends(auth),authorization:str=Header(...)):
 with db() as c:c.execute('UPDATE users SET token=NULL WHERE id=?',(u['id'],))
 return {'ok':True}
@app.get('/api/me')
def me(u=Depends(auth)): return u
@app.get('/api/dashboard')
def dashboard(u=Depends(auth)):
 with db() as c:
  tasks=[dict(x) for x in c.execute('SELECT * FROM tasks WHERE user_id=?',(u['id'],))]; notes=c.execute('SELECT COUNT(*) n FROM notes WHERE user_id=?',(u['id'],)).fetchone()['n']; projects=c.execute('SELECT COUNT(*) n FROM projects WHERE user_id=?',(u['id'],)).fetchone()['n']; memories=c.execute('SELECT COUNT(*) n FROM memories WHERE user_id=?',(u['id'],)).fetchone()['n']; commits=c.execute("SELECT COUNT(*) n FROM commitments WHERE user_id=? AND status='Open'",(u['id'],)).fetchone()['n']
 today=date.today().isoformat(); total=len(tasks); done=sum(t['status']=='Completed' for t in tasks); overdue=sum(bool(t.get('due_iso') or (re.match(r'^\d{4}-\d\d-\d\d$',t['due_date']) and t['due_date'])) and (t.get('due_iso') or t['due_date'])<today and t['status']!='Completed' for t in tasks)
 return {'total_tasks':total,'completed':done,'pending':total-done,'overdue':overdue,'notes':notes,'projects':projects,'memories':memories,'commitments':commits,'completion_rate':round(done/total*100) if total else 0}
@app.get('/api/brief')
def daily_brief(u=Depends(auth)):
 today=date.today().isoformat()
 with db() as c:
  tasks=[dict(x) for x in c.execute("SELECT t.*,p.name project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.user_id=? AND t.status!='Completed' ORDER BY id DESC",(u['id'],))]
  commits=[dict(x) for x in c.execute("SELECT * FROM commitments WHERE user_id=? AND status='Open' ORDER BY id DESC LIMIT 5",(u['id'],))]
  memories=[dict(x) for x in c.execute("SELECT * FROM memories WHERE user_id=? AND pinned=1 ORDER BY id DESC LIMIT 5",(u['id'],))]
 overdue=[]; due_today=[]; needs_review=[]
 for t in tasks:
  d=t.get('due_iso') or (t['due_date'] if re.match(r'^\d{4}-\d\d-\d\d$',t.get('due_date','')) else '')
  if d and d<today: overdue.append(t)
  elif d==today: due_today.append(t)
  if not t.get('owner') or not t.get('due_date') or t.get('confidence')=='Inferred': needs_review.append(t)
 return {'date':today,'overdue':overdue[:5],'due_today':due_today[:5],'needs_review':needs_review[:5],'open_commitments':commits,'pinned_memories':memories,'total_open':len(tasks)}
@app.post('/api/notes/process')
async def process_note(b:Note,u=Depends(auth)):
 result=await process_ai(b.content)
 saved_tasks=[]
 with db() as c:
  cur=c.execute('INSERT INTO notes(user_id,title,content,summary,key_points,created_at) VALUES(?,?,?,?,?,?)',(u['id'],b.title.strip() or 'Untitled',b.content,result.get('summary',''),json.dumps(result.get('key_points',[])),now())); nid=cur.lastrowid
  for t in result.get('tasks',[]):
   due_raw=str(t.get('due_date',''))
   due_iso=t.get('due_iso') or resolve_due_date(due_raw)
   t_cur=c.execute('INSERT INTO tasks(user_id,note_id,project_id,title,owner,due_date,due_iso,priority,status,source,confidence,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(u['id'],nid,b.project_id,str(t.get('title','Action'))[:250],t.get('owner',''),due_raw,due_iso,t.get('priority','Medium') if t.get('priority') in ['Critical','High','Medium','Low'] else 'Medium','Not Started','AI Extracted',t.get('confidence','Inferred'),now()))
   saved_tasks.append(dict(c.execute('SELECT * FROM tasks WHERE id=?',(t_cur.lastrowid,)).fetchone()))
   if t.get('owner') or due_raw or t.get('recipient'): c.execute('INSERT INTO commitments(user_id,note_id,title,person,recipient,due_date,status,source,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(u['id'],nid,t.get('title','')[:250],t.get('owner',''),t.get('recipient',''),due_raw,'Open','Note extraction',now()))
 result['note_id']=nid; result['tasks']=saved_tasks; return result
@app.get('/api/notes')
def notes(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute('SELECT id,title,summary,created_at FROM notes WHERE user_id=? ORDER BY id DESC',(u['id'],))]
@app.get('/api/notes/{nid}')
def note(nid:int,u=Depends(auth)):
 with db() as c:r=c.execute('SELECT * FROM notes WHERE id=? AND user_id=?',(nid,u['id'])).fetchone()
 if not r:raise HTTPException(404,'Note not found')
 d=dict(r);d['key_points']=json.loads(d['key_points']);return d
@app.delete('/api/notes/{nid}')
def del_note(nid:int,u=Depends(auth)):
 with db() as c:c.execute('DELETE FROM notes WHERE id=? AND user_id=?',(nid,u['id']))
 return {'ok':True}
@app.get('/api/tasks')
def tasks(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute("SELECT t.*,p.name project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.user_id=? ORDER BY CASE t.status WHEN 'Completed' THEN 1 ELSE 0 END,t.id DESC",(u['id'],))]
@app.post('/api/tasks')
def add_task(b:Task,u=Depends(auth)):
 due_iso=resolve_due_date(b.due_date)
 with db() as c:
  cur=c.execute('INSERT INTO tasks(user_id,project_id,title,owner,due_date,due_iso,priority,status,source,confidence,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(u['id'],b.project_id,b.title,b.owner,b.due_date,due_iso,b.priority,b.status,'Manual','Confirmed',now()));return dict(c.execute('SELECT * FROM tasks WHERE id=?',(cur.lastrowid,)).fetchone())
@app.patch('/api/tasks/{tid}')
def patch_task(tid:int,b:dict,u=Depends(auth)):
 fields={k:v for k,v in b.items() if k in {'title','owner','due_date','priority','status','project_id','confidence'}}
 if 'due_date' in fields: fields['due_iso']=resolve_due_date(str(fields['due_date'] or ''))
 if not fields:return {'ok':True}
 with db() as c:
  if not c.execute('SELECT id FROM tasks WHERE id=? AND user_id=?',(tid,u['id'])).fetchone():raise HTTPException(404,'Task not found')
  c.execute('UPDATE tasks SET '+','.join(k+'=?' for k in fields)+' WHERE id=? AND user_id=?',(*fields.values(),tid,u['id']))
 return {'ok':True}
@app.delete('/api/tasks/{tid}')
def del_task(tid:int,u=Depends(auth)):
 with db() as c:c.execute('DELETE FROM tasks WHERE id=? AND user_id=?',(tid,u['id']))
 return {'ok':True}
@app.get('/api/projects')
def projects(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute("SELECT p.*,COUNT(t.id) task_count,SUM(CASE WHEN t.status='Completed' THEN 1 ELSE 0 END) completed_count FROM projects p LEFT JOIN tasks t ON t.project_id=p.id WHERE p.user_id=? GROUP BY p.id ORDER BY p.id DESC",(u['id'],))]
@app.post('/api/projects')
def add_project(b:Project,u=Depends(auth)):
 with db() as c:cur=c.execute('INSERT INTO projects(user_id,name,description,created_at) VALUES(?,?,?,?)',(u['id'],b.name,b.description,now()));return dict(c.execute('SELECT * FROM projects WHERE id=?',(cur.lastrowid,)).fetchone())
@app.delete('/api/projects/{pid}')
def del_project(pid:int,u=Depends(auth)):
 with db() as c:c.execute('DELETE FROM projects WHERE id=? AND user_id=?',(pid,u['id']))
 return {'ok':True}
@app.get('/api/memories')
def memories(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute('SELECT * FROM memories WHERE user_id=? ORDER BY pinned DESC,id DESC',(u['id'],))]
@app.post('/api/memories')
def add_memory(b:Memory,u=Depends(auth)):
 with db() as c:cur=c.execute('INSERT INTO memories(user_id,category,content,pinned,created_at) VALUES(?,?,?,?,?)',(u['id'],b.category,b.content,int(b.pinned),now()));return dict(c.execute('SELECT * FROM memories WHERE id=?',(cur.lastrowid,)).fetchone())
@app.delete('/api/memories/{mid}')
def del_memory(mid:int,u=Depends(auth)):
 with db() as c:c.execute('DELETE FROM memories WHERE id=? AND user_id=?',(mid,u['id']))
 return {'ok':True}
@app.get('/api/commitments')
def commitments(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute('SELECT c.*,n.title note_title FROM commitments c LEFT JOIN notes n ON n.id=c.note_id WHERE c.user_id=? ORDER BY c.id DESC',(u['id'],))]
@app.post('/api/commitments')
def add_commitment(b:Commitment,u=Depends(auth)):
 with db() as c:cur=c.execute('INSERT INTO commitments(user_id,title,person,recipient,due_date,created_at) VALUES(?,?,?,?,?,?)',(u['id'],b.title,b.person,b.recipient,b.due_date,now()));return dict(c.execute('SELECT * FROM commitments WHERE id=?',(cur.lastrowid,)).fetchone())
@app.patch('/api/commitments/{cid}')
def patch_commitment(cid:int,b:dict,u=Depends(auth)):
 status=b.get('status')
 if status not in ['Open','Completed','Cancelled']:raise HTTPException(400,'Invalid status')
 with db() as c:c.execute('UPDATE commitments SET status=? WHERE id=? AND user_id=?',(status,cid,u['id']))
 return {'ok':True}
@app.get('/api/events')
def events(u=Depends(auth)):
 with db() as c:return [dict(x) for x in c.execute('SELECT * FROM events WHERE user_id=? ORDER BY event_date,event_time',(u['id'],))]
@app.post('/api/events')
def add_event(b:Event,u=Depends(auth)):
 with db() as c:cur=c.execute('INSERT INTO events(user_id,title,event_date,event_time,details,created_at) VALUES(?,?,?,?,?,?)',(u['id'],b.title,b.event_date,b.event_time,b.details,now()));return dict(c.execute('SELECT * FROM events WHERE id=?',(cur.lastrowid,)).fetchone())
@app.delete('/api/events/{eid}')
def del_event(eid:int,u=Depends(auth)):
 with db() as c:c.execute('DELETE FROM events WHERE id=? AND user_id=?',(eid,u['id']))
 return {'ok':True}
@app.get('/api/preferences')
def get_prefs(u=Depends(auth)):
 with db() as c:r=c.execute('SELECT * FROM preferences WHERE user_id=?',(u['id'],)).fetchone();return dict(r) if r else {}
@app.put('/api/preferences')
def put_prefs(b:Prefs,u=Depends(auth)):
 with db() as c:c.execute('INSERT INTO preferences(user_id,work_start,work_end,focus_minutes,goals,webhook_url,reminders_enabled) VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET work_start=excluded.work_start,work_end=excluded.work_end,focus_minutes=excluded.focus_minutes,goals=excluded.goals,webhook_url=excluded.webhook_url,reminders_enabled=excluded.reminders_enabled',(u['id'],b.work_start,b.work_end,b.focus_minutes,b.goals,b.webhook_url.strip(),int(b.reminders_enabled)))
 return {'ok':True}
@app.post('/api/planner')
def planner(u=Depends(auth)):
 today=date.today().isoformat()
 with db() as c:
  tasks=[dict(x) for x in c.execute("SELECT * FROM tasks WHERE user_id=? AND status!='Completed' AND status!='Cancelled'",(u['id'],))]; prefs=c.execute('SELECT * FROM preferences WHERE user_id=?',(u['id'],)).fetchone(); events=[dict(x) for x in c.execute('SELECT * FROM events WHERE user_id=? AND event_date=?',(u['id'],today))]
 p_rank={'Critical':0,'High':1,'Medium':2,'Low':3}
 def _key(t):
  d=t.get('due_iso') or ''
  due_rank=0 if (d and d<today) else (1 if d==today else (2 if d else 3))
  return (due_rank,p_rank.get(t['priority'],2),t['id'])
 tasks.sort(key=_key)
 slots=[]; start=(prefs['work_start'] if prefs else '09:00'); focus=prefs['focus_minutes'] if prefs else 50
 try: cur=datetime.strptime(start,'%H:%M')
 except: cur=datetime.strptime('09:00','%H:%M')
 for i,t in enumerate(tasks[:8]):
  slots.append({'time':cur.strftime('%H:%M'),'duration':focus,'task':t['title'],'priority':t['priority'],'due_date':t.get('due_date',''),'due_iso':t.get('due_iso',''),'task_id':t['id']});cur+=timedelta(minutes=focus+10)
 return {'date':today,'slots':slots,'events':events,'note':'Suggested schedule prioritising overdue/due-today tasks, priority, and your focus preference.'}
@app.post('/api/agent')
def agent(b:Ask,u=Depends(auth)):
 prompt=b.prompt.strip()
 if len(prompt)<5:raise HTTPException(400,'Please describe what you want to work on.')
 # Safe planning agent: creates a suggested plan, never sends messages or performs external actions.
 actions=extract(prompt)
 if not actions: actions=[{'title':'Clarify the desired outcome: '+prompt[:180],'priority':'High','due_date':'','owner':'','confidence':'Suggested'}]
 return {'agent':'VELORA Planning Agent','goal':prompt,'analysis':'I converted your request into a practical starting plan. Review each suggestion before adding it to your workspace.','steps':[{'step':i+1,'action':x['title'],'priority':x.get('priority','Medium')} for i,x in enumerate(actions[:10])],'safety':'Suggestions only. VELORA will not contact people, spend money, or change external accounts.'}
@app.get('/api/samples')
def list_samples():
 sample_dir=os.path.join(ROOT,'sample_notes')
 if not os.path.isdir(sample_dir): return []
 items=[]
 for fname in sorted(os.listdir(sample_dir)):
  if not fname.endswith('.txt'): continue
  fpath=os.path.join(sample_dir,fname)
  with open(fpath,'r',encoding='utf-8') as f: text=f.read().strip()
  lines=text.splitlines()
  title=lines[0].strip() if lines else fname[:-4].replace('_',' ').title()
  items.append({'id':fname[:-4],'filename':fname,'title':title,'content':text})
 return items
@app.post('/api/notes/ask')
async def ask_notes(b:Ask,u=Depends(auth)):
 q=b.prompt.strip()
 if len(q)<3: raise HTTPException(400,'Ask a specific question about your notes.')
 with db() as c:
  user_notes=[dict(x) for x in c.execute('SELECT id,title,content,summary,created_at FROM notes WHERE user_id=? ORDER BY id DESC LIMIT 30',(u['id'],))]
  user_tasks=[dict(x) for x in c.execute('SELECT id,title,owner,due_date,status,priority FROM tasks WHERE user_id=? ORDER BY id DESC LIMIT 50',(u['id'],))]
 if not user_notes and not user_tasks:
  return {'answer':'You do not have any saved notes or tasks yet. Capture a note first, then ask questions about it.','matches':[],'mode':'offline'}
 if GEMINI_API_KEY:
  context_parts=[f"[Note: {n['title']}]\n{n['content'][:1200]}" for n in user_notes[:12]]
  context_parts.append('[Tasks]\n'+'\n'.join(f"- {t['title']} (owner: {t['owner'] or 'Unassigned'}, due: {t['due_date'] or 'None'}, status: {t['status']})" for t in user_tasks[:25]))
  prompt='Answer the user question using ONLY the provided notes and tasks. If the answer is not in the notes/tasks, say so honestly. Question: '+q+'\n\n'+'\n\n'.join(context_parts)
  res=await _call_gemini(prompt,expect_json=False)
  if res:
   ans,model_used=res
   return {'answer':ans,'matches':[{'type':'note','title':n['title']} for n in user_notes[:3]],'mode':f'gemini ({model_used})'}
 words=[w for w in re.findall(r'[a-z0-9]{3,}',q.lower()) if w not in {'what','when','where','who','which','how','does','did','are','was','were','the','and','for','with','about','from','have','has','notes','note','task','tasks'}]
 matches=[]
 for n in user_notes:
  text=(n['title']+' '+n['content']).lower()
  score=sum(1 for w in words if w in text)
  if score>0 or not words:
   best_lines=[ln.strip() for ln in n['content'].splitlines() if ln.strip() and any(w in ln.lower() for w in words)]
   snippet=' | '.join(best_lines[:3]) if best_lines else (n['summary'] or n['content'][:200])
   matches.append({'score':score,'type':'note','title':n['title'],'snippet':snippet})
 for t in user_tasks:
  text=f"{t['title']} {t['owner']} {t['due_date']}".lower()
  score=sum(1 for w in words if w in text)
  if score>0:
   matches.append({'score':score+1,'type':'task','title':t['title'],'snippet':f"Owner: {t['owner'] or 'Unassigned'} · Due: {t['due_date'] or 'No due date'} · Status: {t['status']}"})
 matches.sort(key=lambda x:x['score'],reverse=True)
 top=matches[:5]
 if not top:
  return {'answer':'No saved notes or tasks matched that question. Try another keyword or capture a note first.','matches':[],'mode':'offline'}
 summary='Found relevant items in your workspace:\n'+'\n'.join(f"• [{m['type'].upper()}] {m['title']}: {m['snippet']}" for m in top)
 return {'answer':summary,'matches':top,'mode':'offline'}
@app.get('/api/insights')
def insights(u=Depends(auth)):
 with db() as c:
  ts=[dict(x) for x in c.execute('SELECT * FROM tasks WHERE user_id=?',(u['id'],))]; ns=c.execute('SELECT COUNT(*) n FROM notes WHERE user_id=?',(u['id'],)).fetchone()['n']; active=c.execute("SELECT COUNT(*) n FROM projects WHERE user_id=? AND status='Active'",(u['id'],)).fetchone()['n']
 total=len(ts);done=sum(t['status']=='Completed' for t in ts); priorities={p:sum(t['priority']==p and t['status']!='Completed' for t in ts) for p in ['Critical','High','Medium','Low']}
 return {'completion_rate':round(done/total*100) if total else 0,'total_tasks':total,'completed_tasks':done,'open_by_priority':priorities,'notes_created':ns,'active_projects':active,'observations':(['You have no open tasks. Capture your next priority.' ] if total==done else ([f"{priorities['Critical']+priorities['High']} open tasks are marked critical or high priority."] if priorities['Critical']+priorities['High'] else ['Your open tasks currently have no critical/high priority labels.']))}

from fastapi.responses import Response
class WebhookAction(BaseModel): title:str='VELORA Daily Brief'; message:str=''

@app.get('/api/export/ics')
def export_ics(u=Depends(auth)):
 with db() as c:
  evs=[dict(x) for x in c.execute('SELECT * FROM events WHERE user_id=? ORDER BY event_date',(u['id'],))]
  ts=[dict(x) for x in c.execute("SELECT * FROM tasks WHERE user_id=? AND status!='Completed' AND due_iso!=''",(u['id'],))]
 lines=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//VELORA//Personal Intelligence//EN']
 for e in evs:
  dt=e['event_date'].replace('-','')
  lines+=['BEGIN:VEVENT',f"UID:nexora-ev-{e['id']}@local",f"DTSTART;VALUE=DATE:{dt}",f"SUMMARY:{e['title']}",f"DESCRIPTION:{e.get('details','')}",'END:VEVENT']
 for t in ts:
  dt=t['due_iso'].replace('-','')
  lines+=['BEGIN:VEVENT',f"UID:nexora-task-{t['id']}@local",f"DTSTART;VALUE=DATE:{dt}",f"SUMMARY:[Task] {t['title']}",f"DESCRIPTION:Owner: {t.get('owner') or 'Unassigned'} | Priority: {t.get('priority','Medium')}",'END:VEVENT']
 lines.append('END:VCALENDAR')
 return Response('\r\n'.join(lines),media_type='text/calendar',headers={'Content-Disposition':'attachment; filename="nexora_schedule.ics"'})

@app.get('/api/export/markdown')
def export_markdown(u=Depends(auth)):
 with db() as c:
  ts=[dict(x) for x in c.execute("SELECT * FROM tasks WHERE user_id=? ORDER BY status,id DESC",(u['id'],))]
  ns=[dict(x) for x in c.execute("SELECT title,summary,created_at FROM notes WHERE user_id=? ORDER BY id DESC LIMIT 10",(u['id'],))]
 out=['# VELORA Workspace Brief','']
 out.append('## Open Tasks')
 for t in [x for x in ts if x['status']!='Completed']:
  out.append(f"- [ ] **{t['title']}** (Owner: {t['owner'] or 'Unassigned'} | Due: {t['due_iso'] or t['due_date'] or 'None'} | Priority: {t['priority']})")
 out+=['','## Recent Notes']
 for n in ns:
  out.append(f"- **{n['title']}**: {n['summary']}")
 return Response('\n'.join(out),media_type='text/markdown',headers={'Content-Disposition':'attachment; filename="nexora_brief.md"'})

@app.post('/api/actions/webhook')
async def trigger_webhook(b:WebhookAction,u=Depends(auth)):
 with db() as c:
  pref=c.execute('SELECT webhook_url FROM preferences WHERE user_id=?',(u['id'],)).fetchone()
  open_tasks=[dict(x) for x in c.execute("SELECT title,owner,due_date,due_iso,priority FROM tasks WHERE user_id=? AND status!='Completed' ORDER BY id DESC LIMIT 10",(u['id'],))]
 url=(pref['webhook_url'] if pref else '').strip()
 if not re.match(r'^https?://',url):
  raise HTTPException(400,'Configure a valid http:// or https:// webhook URL in Preferences first.')
 payload={'source':'VELORA 2.0','user':u['name'],'title':b.title,'message':b.message or f'You have {len(open_tasks)} open tasks in VELORA.','tasks':open_tasks,'sent_at':now()}
 try:
  async with httpx.AsyncClient(timeout=15) as client:
   r=await client.post(url,json=payload)
  return {'ok':r.status_code<400,'status_code':r.status_code,'destination':url}
 except Exception as exc:
  raise HTTPException(502,f'Webhook request failed: {exc}')

_FOUNDATION_RE=re.compile(r'\b(database|schema|architecture|design|setup|auth|backend|foundation)\b',re.I)

def _compute_alerts(user_id:int):
 today=date.today()
 today_s=today.isoformat()
 soon_s=(today+timedelta(days=2)).isoformat()
 dep_soon_s=(today+timedelta(days=7)).isoformat()
 with db() as c:
  tasks=[dict(x) for x in c.execute("SELECT t.*,p.name project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.user_id=? AND t.status!='Completed' AND t.status!='Cancelled'",(user_id,))]
  projects=[dict(x) for x in c.execute('SELECT * FROM projects WHERE user_id=?',(user_id,))]
 alerts=[]
 overdue=[t for t in tasks if t.get('due_iso') and t['due_iso']<today_s]
 if overdue:
  alerts.append({'level':'high','type':'Overdue','title':f'{len(overdue)} overdue task(s) need attention','detail':'Past due date: '+', '.join(t['title'] for t in overdue[:3]),'supporting_tasks':[t['id'] for t in overdue[:5]]})
 approaching=[t for t in tasks if t.get('due_iso') and today_s<=t['due_iso']<=soon_s]
 if approaching:
  alerts.append({'level':'medium','type':'Approaching','title':f'{len(approaching)} deadline(s) within 48 hours','detail':'Due soon: '+', '.join(f"{t['title']} ({t['due_iso']})" for t in approaching[:3]),'supporting_tasks':[t['id'] for t in approaching[:5]]})
 unowned_high=[t for t in tasks if not t.get('owner') and t.get('priority') in ('High','Critical')]
 if unowned_high:
  alerts.append({'level':'medium','type':'Ownership','title':f'{len(unowned_high)} high-priority task(s) have no owner','detail':'Assign an owner: '+', '.join(t['title'] for t in unowned_high[:3]),'supporting_tasks':[t['id'] for t in unowned_high[:5]]})
 for p in projects:
  ptasks=[t for t in tasks if t.get('project_id')==p['id']]
  blockers=[t for t in ptasks if _FOUNDATION_RE.search(t['title'])]
  dependent=[t for t in ptasks if t not in blockers and t.get('due_iso') and t['due_iso']<=dep_soon_s]
  if blockers and dependent:
   alerts.append({'level':'high','type':'Dependency Risk','title':f"Project '{p['name']}' may experience delays",'detail':f"Foundational task '{blockers[0]['title']}' is still open while '{dependent[0]['title']}' is due {dependent[0]['due_iso']}.",'supporting_tasks':[blockers[0]['id'],dependent[0]['id']]})
 return alerts

@app.get('/api/alerts')
def get_alerts(u=Depends(auth)):
 return _compute_alerts(u['id'])

@app.post('/api/command')
async def ai_command(b:Ask,u=Depends(auth)):
 q=b.prompt.strip()
 if len(q)<3: raise HTTPException(400,'Enter a command or question.')
 today=date.today().isoformat()
 tomorrow=(date.today()+timedelta(days=1)).isoformat()
 with db() as c:
  tasks=[dict(x) for x in c.execute("SELECT t.*,p.name project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.user_id=? ORDER BY id DESC LIMIT 60",(u['id'],))]
  projects=[dict(x) for x in c.execute("SELECT p.*,COUNT(t.id) task_count,SUM(CASE WHEN t.status='Completed' THEN 1 ELSE 0 END) completed_count FROM projects p LEFT JOIN tasks t ON t.project_id=p.id WHERE p.user_id=? GROUP BY p.id",(u['id'],))]
  commits=[dict(x) for x in c.execute("SELECT * FROM commitments WHERE user_id=? AND status='Open' ORDER BY id DESC LIMIT 20",(u['id'],))]
  notes=[dict(x) for x in c.execute("SELECT id,title,summary FROM notes WHERE user_id=? ORDER BY id DESC LIMIT 15",(u['id'],))]
 alerts=_compute_alerts(u['id'])
 open_tasks=[t for t in tasks if t['status'] not in ('Completed','Cancelled')]
 if GEMINI_API_KEY:
  ctx={
   'today':today,'open_tasks':[{'title':t['title'],'owner':t['owner'],'due':t['due_iso'] or t['due_date'],'priority':t['priority'],'project':t.get('project_name')} for t in open_tasks[:25]],
   'projects':[{'name':p['name'],'done':p['completed_count'] or 0,'total':p['task_count']} for p in projects],
   'open_commitments':[{'title':x['title'],'person':x['person'],'due':x['due_date']} for x in commits],
   'alerts':alerts,'recent_notes':notes[:8]
  }
  prompt='You are MINDPILOT / VELORA AI Command Centre. Answer the user query concisely and actionably using ONLY this workspace JSON. Cite real task/project names. Query: '+q+'\nWorkspace:\n'+json.dumps(ctx)
  res=await _call_gemini(prompt,expect_json=False)
  if res:
   ans,model_used=res
   return {'answer':ans,'alerts':alerts[:3],'mode':f'gemini ({model_used})'}
 ql=q.lower()
 if 'overdue' in ql:
  ov=[t for t in open_tasks if t.get('due_iso') and t['due_iso']<today]
  ans='Overdue tasks:\n'+'\n'.join(f"• {t['title']} (Due {t['due_iso']}, Owner: {t['owner'] or 'Unassigned'})" for t in ov) if ov else 'You have no overdue tasks.'
 elif 'commitment' in ql or 'promise' in ql:
  ans='Open commitments:\n'+'\n'.join(f"• {c['title']} — {c['person'] or 'Unassigned'} ({c['due_date'] or 'No deadline'})" for c in commits) if commits else 'No open commitments.'
 elif 'project' in ql or 'behind' in ql or 'delay' in ql:
  ans='Project status:\n'+'\n'.join(f"• {p['name']}: {p['completed_count'] or 0}/{p['task_count']} tasks done" for p in projects) if projects else 'No projects yet.'
  if alerts: ans+='\n\nAlerts:\n'+'\n'.join(f"• {a['title']}: {a['detail']}" for a in alerts)
 elif 'tomorrow' in ql or 'schedule' in ql:
  due_tm=[t for t in open_tasks if t.get('due_iso')==tomorrow][:5] or open_tasks[:5]
  ans=f'Suggested focus for {tomorrow}:\n'+'\n'.join(f"• [{t['priority']}] {t['title']} ({t['owner'] or 'Unassigned'})" for t in due_tm) if due_tm else 'No open tasks to schedule.'
 else:
  top=sorted(open_tasks,key=lambda t:(0 if t.get('due_iso')==today else 1,0 if t['priority'] in ('Critical','High') else 1))[:5]
  ans='Recommended focus today:\n'+'\n'.join(f"• [{t['priority']}] {t['title']} — Due: {t['due_iso'] or t['due_date'] or 'Unscheduled'}" for t in top) if top else 'Your queue is clear! Capture a note or add a task.'
 return {'answer':ans,'alerts':alerts[:3],'mode':'offline'}

@app.get('/api/projects/{pid}/intelligence')
def project_intelligence(pid:int,u=Depends(auth)):
 with db() as c:
  p=c.execute('SELECT * FROM projects WHERE id=? AND user_id=?',(pid,u['id'])).fetchone()
  if not p: raise HTTPException(404,'Project not found')
  ptasks=[dict(x) for x in c.execute('SELECT * FROM tasks WHERE project_id=? AND user_id=? ORDER BY id DESC',(pid,u['id']))]
 people=sorted({t['owner'] for t in ptasks if t.get('owner')})
 open_t=[t for t in ptasks if t['status'] not in ('Completed','Cancelled')]
 done_t=[t for t in ptasks if t['status']=='Completed']
 alerts=[a for a in _compute_alerts(u['id']) if any(tid in a.get('supporting_tasks',[]) for tid in [t['id'] for t in ptasks])]
 graph=[{'task':t['title'],'owner':t['owner'] or 'Unassigned','due':t['due_iso'] or t['due_date'] or 'No date','status':t['status'],'confidence':t['confidence']} for t in ptasks]
 return {'project':dict(p),'open_count':len(open_t),'completed_count':len(done_t),'people':people,'alerts':alerts,'graph':graph}

@app.post('/api/projects/{pid}/ask')
async def ask_project(pid:int,b:Ask,u=Depends(auth)):
 q=b.prompt.strip()
 if len(q)<3: raise HTTPException(400,'Ask a question about this project.')
 info=project_intelligence(pid,u)
 if GEMINI_API_KEY:
  prompt='You are VELORA Project Intelligence. Answer the question about this project using ONLY the provided JSON. Query: '+q+'\nProject:\n'+json.dumps(info)
  res=await _call_gemini(prompt,expect_json=False)
  if res:
   ans,model_used=res
   return {'answer':ans,'mode':f'gemini ({model_used})'}
 open_items=[g for g in info['graph'] if g['status']!='Completed']
 parts=[f"Project '{info['project']['name']}': {info['open_count']} open, {info['completed_count']} completed."]
 if info['alerts']:
  parts.append('Blockers / Alerts:\n'+'\n'.join(f"• {a['title']}: {a['detail']}" for a in info['alerts']))
 if open_items:
  parts.append('Open tasks:\n'+'\n'.join(f"• {g['task']} (Owner: {g['owner']}, Due: {g['due']})" for g in open_items[:6]))
 return {'answer':'\n\n'.join(parts),'mode':'offline'}

def _build_reminders(user_id:int):
 today=date.today()
 today_s=today.isoformat()
 soon_s=(today+timedelta(days=2)).isoformat()
 with db() as c:
  tasks=[dict(x) for x in c.execute("SELECT t.*,p.name project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.user_id=? AND t.status!='Completed' AND t.status!='Cancelled' ORDER BY id DESC",(user_id,))]
 overdue=[t for t in tasks if t.get('due_iso') and t['due_iso']<today_s]
 due_soon=[t for t in tasks if t.get('due_iso') and today_s<=t['due_iso']<=soon_s]
 seen={t['id'] for t in overdue+due_soon}
 important=[t for t in tasks if t['id'] not in seen and t.get('priority') in ('High','Critical')]
 lines=[]
 if overdue: lines.append('OVERDUE:\n'+'\n'.join(f"- {t['title']} (Due {t['due_iso']})" for t in overdue[:6]))
 if due_soon: lines.append('DUE TODAY / NEXT 48H:\n'+'\n'.join(f"- {t['title']} (Due {t['due_iso']})" for t in due_soon[:6]))
 if important: lines.append('IMPORTANT PENDING:\n'+'\n'.join(f"- [{t['priority']}] {t['title']}" for t in important[:6]))
 return {'date':today_s,'overdue':overdue,'due_soon':due_soon,'important_pending':important,'total_count':len(overdue)+len(due_soon)+len(important),'digest':'\n\n'.join(lines) or 'No pending, due, or important reminders right now.'}

@app.get('/api/reminders')
def get_reminders(u=Depends(auth)):
 return _build_reminders(u['id'])

@app.post('/api/reminders/send')
async def send_reminders(u=Depends(auth)):
 rem=_build_reminders(u['id'])
 with db() as c:
  pref=c.execute('SELECT * FROM preferences WHERE user_id=?',(u['id'],)).fetchone()
 p=dict(pref) if pref else {}
 webhook=(p.get('webhook_url') or '').strip()
 if not re.match(r'^https?://',webhook):
  raise HTTPException(400,'Configure a Webhook URL in Preferences first.')
 try:
  async with httpx.AsyncClient(timeout=15) as client:
   r=await client.post(webhook,json={'source':'VELORA','type':'reminder','user':u['name'],'total':rem['total_count'],'digest':rem['digest'],'sent_at':now()})
  if r.status_code>=400: raise HTTPException(502,f'Webhook returned HTTP {r.status_code}')
 except HTTPException: raise
 except Exception as exc:
  raise HTTPException(502,f'Webhook send failed: {exc}')
 return {'ok':True,'channels':['webhook'],'total_items':rem['total_count']}
