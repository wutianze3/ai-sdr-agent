import json
import hashlib
import sqlite3
from models import SQLLead, Candidate
from contextlib import contextmanager
from pathlib import Path

DB = Path(__file__).with_name('sdr.sqlite3')

@contextmanager
def connect():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

def init():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS analysis_versions(
          id INTEGER PRIMARY KEY,lead_id INTEGER NOT NULL,version_key TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          previous_sql TEXT NOT NULL,previous_meta TEXT NOT NULL,new_sql TEXT NOT NULL,new_meta TEXT NOT NULL,
          details TEXT NOT NULL, UNIQUE(lead_id,version_key));
        CREATE TABLE IF NOT EXISTS score_assessments(
          id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL REFERENCES leads(id), version TEXT NOT NULL,
          source_hash TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(lead_id,version,source_hash));
        CREATE TABLE IF NOT EXISTS public_stock_index(code TEXT PRIMARY KEY, short_name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS external_companies(source TEXT PRIMARY KEY, row_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS leads(id INTEGER PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          transcript TEXT NOT NULL, mode TEXT NOT NULL, original_json TEXT NOT NULL,
          current_json TEXT NOT NULL, metadata_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
        CREATE TABLE IF NOT EXISTS review_log(id INTEGER PRIMARY KEY, lead_id INTEGER NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, old_json TEXT NOT NULL, new_json TEXT NOT NULL,
          reason TEXT NOT NULL, action TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS aliases(id INTEGER PRIMARY KEY, mode TEXT NOT NULL DEFAULT 'model', alias TEXT NOT NULL, area TEXT NOT NULL,
          industry TEXT NOT NULL, legal_name TEXT NOT NULL, source TEXT NOT NULL,
          UNIQUE(mode,alias,area,industry,legal_name));
        ''')
        # Serialize schema changes across Streamlit sessions. Old snapshots stay intact.
        c.execute('BEGIN IMMEDIATE')
        if 'review_status' not in {r['name'] for r in c.execute('PRAGMA table_info(leads)')}:
            c.execute("ALTER TABLE leads ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending' CHECK(review_status IN ('pending','reviewed'))")
            c.execute("ALTER TABLE leads ADD COLUMN company_verification_status TEXT NOT NULL DEFAULT 'unverified' CHECK(company_verification_status IN ('unverified','verified'))")
            c.execute("ALTER TABLE leads ADD COLUMN verified_legal_name TEXT NOT NULL DEFAULT ''")
            c.execute("ALTER TABLE leads ADD COLUMN verification_source TEXT NOT NULL DEFAULT ''")
            c.execute("UPDATE leads SET review_status='reviewed' WHERE status='confirmed'")
            for row in c.execute("SELECT id,current_json FROM leads WHERE review_status='reviewed'").fetchall():
                current = json.loads(row['current_json'])
                if current.get('need_human_review') is True:
                    current['need_human_review'] = False
                    c.execute('UPDATE leads SET current_json=? WHERE id=?',(json.dumps(current,ensure_ascii=False),row['id']))
        if 'human_verified' not in {r['name'] for r in c.execute('PRAGMA table_info(aliases)')}:
            c.execute("ALTER TABLE aliases ADD COLUMN human_verified INTEGER NOT NULL DEFAULT 0")
        if 'input_hash' not in {r['name'] for r in c.execute('PRAGMA table_info(leads)')}:
            c.execute("ALTER TABLE leads ADD COLUMN input_hash TEXT")
            for row in c.execute('SELECT id,transcript FROM leads WHERE transcript IS NOT NULL'):
                c.execute('UPDATE leads SET input_hash=? WHERE id=?',(input_hash(row['transcript']),row['id']))
            c.execute('CREATE INDEX leads_content ON leads(mode,input_hash)')

def input_hash(transcript):
    content = transcript.replace('\r\n','\n').replace('\r','\n').strip()
    return hashlib.sha256(content.encode('utf-8')).hexdigest()

def matching_leads(transcript, mode):
    with connect() as c:
        return [dict(row) for row in c.execute('SELECT * FROM leads WHERE mode=? AND input_hash=? ORDER BY id DESC',
                                                (mode,input_hash(transcript)))]

class DuplicateLead(ValueError):
    pass

def save(transcript, mode, lead, metadata, *, reanalyze=False, revision_of=None, listening_reason=None, analysis_reason=None):
    data = SQLLead.model_validate(lead).model_dump_json()
    digest = input_hash(transcript)
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if revision_of is not None:
            parent=c.execute('SELECT current_json,mode,transcript FROM leads WHERE id=?',(revision_of,)).fetchone()
            if not parent or parent['mode']!=mode or parent['transcript']!=transcript:
                raise ValueError('关联修订与原记录的来源或输入不符')
            metadata=dict(metadata,revision_of=revision_of)
        if not reanalyze and c.execute('SELECT 1 FROM leads WHERE mode=? AND input_hash=? LIMIT 1',(mode,digest)).fetchone():
            raise DuplicateLead('已有相同记录')
        cur = c.execute('INSERT INTO leads(transcript,mode,original_json,current_json,metadata_json,input_hash) VALUES(?,?,?,?,?,?)',
                        (transcript,mode,data,data,json.dumps(metadata,ensure_ascii=False),digest))
        if revision_of is not None:
            note=f'从原记录 #{revision_of} 另存企业问答证据至 #{cur.lastrowid}'
            action='company_evidence_revision'
            if listening_reason:
                note=f'原记录 #{revision_of} → 回听修订 #{cur.lastrowid}：{listening_reason}'
                action='intent_evidence_revision'
            if analysis_reason:
                note=f'原记录 #{revision_of} → 抽取与评分修订 #{cur.lastrowid}：{analysis_reason}'
                action='extraction_score_revision'
            c.executemany('INSERT INTO review_log(lead_id,old_json,new_json,reason,action) VALUES(?,?,?,?,?)',
                          [(i,parent['current_json'],data,note,action) for i in (revision_of,cur.lastrowid)])
        return cur.lastrowid

def families():
    groups={}
    roots={}
    recordings={}
    with connect() as c:
        for row in c.execute('SELECT * FROM leads ORDER BY id'):
            r=dict(row)
            m=json.loads(r['metadata_json'] or '{}')
            parent=m.get('revision_of') or m.get('validation_of')
            origin=m.get('recording',{})
            identity=(r['mode'],origin.get('sha256'),origin.get('transcript_key'))
            root=roots.get(parent,r['id'])
            if all(identity):
                root=recordings.setdefault(identity,root)
            roots[r['id']]=root
            groups.setdefault(root,[]).append(r)
    return groups


def effective(rows):
    with connect() as c:
        protected={r[0] for r in c.execute("SELECT DISTINCT lead_id FROM review_log WHERE action IN ('edit','correct','batch_edit','batch_correct','listening_review')")}
    return max(rows,key=lambda r:(r['company_verification_status']=='verified',r['review_status']=='reviewed',r['id'] in protected,r['id']))


def list_leads(pending_only=False, *, review_status=None, company_verification_status=None):
    status='pending' if pending_only else review_status
    rows=[effective(group) for group in families().values()]
    return sorted((r for r in rows if (not status or r['review_status']==status) and
                   (not company_verification_status or r['company_verification_status']==company_verification_status)),
                  key=lambda r:-r['id'])


def version_history(lead_id):
    family=next(rows for rows in families().values() if any(r['id']==lead_id for r in rows))
    with connect() as c:
        versions=[dict(v) for r in family for v in c.execute(
            'SELECT * FROM analysis_versions WHERE lead_id=? ORDER BY id',(r['id'],))]
    return family,versions


def apply_version(row,lead,meta,details):
    data=SQLLead.model_validate(lead).model_dump_json()
    key=input_hash(json.dumps([details['input'],details['extraction'],details['score'],details['method'],
                               details['source_hash']],sort_keys=True))
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM analysis_versions WHERE lead_id=? AND version_key=?',(row['id'],key)).fetchone():
            return False
        now=c.execute('SELECT * FROM leads WHERE id=?',(row['id'],)).fetchone()
        if dict(now)!=row:
            raise ValueError('处理期间记录已修改，请重新读取')
        if now['review_status']=='reviewed' or now['company_verification_status']=='verified' or c.execute(
                "SELECT 1 FROM review_log WHERE lead_id=? AND action IN ('edit','batch_edit','batch_correct','confirm','batch_confirm','verify_company','listening_review')",(row['id'],)).fetchone():
            raise ValueError('人工处理结果受保护，机器差异须人工复核')
        meta=dict(meta,current_version=details)
        encoded=json.dumps(meta,ensure_ascii=False)
        c.execute('INSERT INTO analysis_versions(lead_id,version_key,previous_sql,previous_meta,new_sql,new_meta,details) VALUES(?,?,?,?,?,?,?)',
                  (row['id'],key,now['current_json'],now['metadata_json'],data,encoded,json.dumps(details,ensure_ascii=False)))
        c.execute('UPDATE leads SET current_json=?,metadata_json=? WHERE id=?',(data,encoded,row['id']))
        c.execute('INSERT INTO review_log(lead_id,old_json,new_json,reason,action) VALUES(?,?,?,?,?)',
                  (row['id'],now['current_json'],data,details['method']+' · '+details['extraction'],'analysis_version'))
    return True

def update_lead(lead_id, new, reason, confirm=False):
    if not reason.strip():
        raise ValueError('请填写修改或确认原因')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT * FROM leads WHERE id=?',(lead_id,)).fetchone()
        if row is None:
            raise ValueError('记录不存在')
        if row['review_status'] != 'pending':
            raise ValueError('记录已审核，请刷新列表')
        if row['company_verification_status']=='verified' and new['company_name'] != row['verified_legal_name']:
            raise ValueError('企业已经核实，请刷新后使用核实的法定名称。')
        old = row['current_json']
        current = SQLLead.model_validate(dict(new,need_human_review=not confirm)).model_dump_json()
        c.execute('UPDATE leads SET current_json=?,review_status=? WHERE id=?',(current,'reviewed' if confirm else 'pending',lead_id))
        c.execute('INSERT INTO review_log(lead_id,old_json,new_json,reason,action) VALUES(?,?,?,?,?)',
                  (lead_id,old,current,reason,'confirm' if confirm else 'edit'))

def verify_company(lead_id, legal_name, source, *, human_confirmed=False):
    legal_name, source = legal_name.strip(), source.strip()
    if human_confirmed is not True or not legal_name or not source:
        raise ValueError('请填写企业法定名称、核实来源，并明确勾选人工核实确认。')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT * FROM leads WHERE id=?',(lead_id,)).fetchone()
        if row is None or row['company_verification_status'] == 'verified':
            raise ValueError('记录不存在或企业已核实，请刷新。')
        lead = SQLLead.model_validate_json(row['current_json'])
        lead.company_name = legal_name
        new = lead.model_dump_json()
        c.execute("""UPDATE leads SET company_verification_status='verified',
                  verified_legal_name=?,verification_source=?,current_json=? WHERE id=?""",
                  (legal_name,source,new,lead_id))
        meta=json.loads(row['metadata_json'])
        raw = meta.get('company_raw','')
        claimed_former={r['former'] for r in meta.get('company_dialogue',{}).get('relations',[])}
        if raw and raw not in claimed_former and lead.area and not meta.get('company_relation_evidence'):
            _write_alias(c,row['mode'],raw,lead.area,lead.industry,legal_name,source)
        c.execute("""INSERT INTO review_log(lead_id,old_json,new_json,reason,action)
                  VALUES(?,?,?,?,'verify_company')""",(lead_id,row['current_json'],new,source))

def candidates(alias, area='', industry='', mode='model'):
    if not alias or not area:
        return []
    with connect() as c:
        rows = c.execute('SELECT * FROM aliases WHERE human_verified=1 AND mode=? AND alias=? AND area=? AND (industry=? OR industry="" OR ?="")',
                         (mode,alias,area,industry,industry)).fetchall()
        if not rows and len(alias)>=2:
            from enterprise import name_match
            nearby = c.execute('SELECT * FROM aliases WHERE human_verified=1 AND mode=? AND area=? AND (industry=? OR industry="" OR ?="")',
                               (mode,area,industry,industry)).fetchall()
            similar = sorted(((name_match(alias,r['alias']),r) for r in nearby),key=lambda pair:-pair[0][0])
            return [dict(Candidate(**dict(r),basis=f"同地区，登记别名“{r['alias']}”，{basis}；需核实").model_dump(),
                         source_kind='已核实别名',entity_type='历史核实主体',auto_match=False) for (rank,basis),r in similar[:5] if rank]
    return [dict(Candidate(**dict(r),basis='原称呼和地区完全一致' + ('，行业一致' if industry and r['industry'] else '，行业未参与匹配')).model_dump(),
                 source_kind='已核实别名',entity_type='历史核实主体',auto_match=True) for r in rows]

def confirm_batch(ids,reason):
    if not ids or not reason.strip():
        raise ValueError('请选择记录并填写确认原因')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        for lead_id in ids:
            row = c.execute("SELECT current_json FROM leads WHERE id=? AND review_status='pending'",(lead_id,)).fetchone()
            if row is None:
                raise ValueError('记录状态已变化，请刷新列表')
            lead = SQLLead.model_validate_json(row[0])
            lead.need_human_review = False
            new = lead.model_dump_json()
            c.execute("UPDATE leads SET current_json=?,review_status='reviewed' WHERE id=?",(new,lead_id))
            c.execute("INSERT INTO review_log(lead_id,old_json,new_json,reason,action) VALUES(?,?,?,?,'confirm')",(lead_id,row[0],new,reason))

def correct_batch(ids, level, reason, snapshots):
    if not ids or level not in ('high','medium','low') or not reason.strip():
        raise ValueError('请选择记录、目标意向和修改原因。')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        for lead_id in dict.fromkeys(ids):
            row=c.execute("SELECT current_json FROM leads WHERE id=? AND review_status='pending'",(lead_id,)).fetchone()
            if not row or row[0]!=snapshots.get(lead_id):
                raise ValueError('记录已变化，请刷新后重新核对。')
            lead=SQLLead.model_validate_json(row[0])
            lead.intent_level=level
            lead.intent_reason='人工批量订正：'+reason.strip()
            lead.need_human_review=True
            new=lead.model_dump_json()
            c.execute('UPDATE leads SET current_json=? WHERE id=?',(new,lead_id))
            c.execute("INSERT INTO review_log(lead_id,old_json,new_json,reason,action) VALUES(?,?,?,?,'batch_edit')",
                      (lead_id,row[0],new,reason.strip()))

def logs(lead_id):
    with connect() as c:
        return [dict(r) for r in c.execute('SELECT * FROM review_log WHERE lead_id=? ORDER BY id DESC',(lead_id,))]

def _write_alias(c,mode,alias,area,industry,legal_name,source):
    c.execute("""INSERT INTO aliases(mode,alias,area,industry,legal_name,source,human_verified)
              VALUES(?,?,?,?,?,?,1) ON CONFLICT(mode,alias,area,industry,legal_name)
              DO UPDATE SET source=excluded.source,human_verified=1""",
              (mode,alias,area,industry,legal_name,source))

def add_candidate(alias, area, industry, legal_name, source, *, human_confirmed=False):
    if human_confirmed is not True or not all(x.strip() for x in (alias,area,legal_name,source)):
        raise ValueError('请填写简称、地区、法定名称、核实来源，并勾选人工核实确认')
    with connect() as c:
        _write_alias(c,'model',alias.strip(),area.strip(),industry.strip(),legal_name.strip(),source.strip())
