"""Local audio inventory, immutable recognizer output and revision history."""
import hashlib
import json
import os
import uuid
from pathlib import Path

from storage import connect


ROOT = Path(__file__).resolve().parent
SUPPORTED = {'.mp3', '.wav', '.flac', '.ogg'}
FUN_ASR = 'fun-asr 全通话'


def audio_files():
    configured = os.getenv('AUDIO_DIR', '').strip()
    root = ROOT / configured if configured else ROOT / 'data/audio'
    if not configured and not root.is_dir():
        root = ROOT.parent / 'data/audio'
    return sorted(p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in SUPPORTED
                  and not any(s == '__MACOSX' or s.startswith('._') for s in p.parts))


def audio_id(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def init_audio():
    with connect() as c:
        c.executescript("""
            CREATE TABLE IF NOT EXISTS recordings(
                digest TEXT PRIMARY KEY, engine TEXT NOT NULL, duration REAL NOT NULL,
                segments TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS transcript_revisions(
                digest TEXT NOT NULL REFERENCES recordings(digest), revision INTEGER NOT NULL,
                transcript TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(digest,revision));
            CREATE TABLE IF NOT EXISTS asr_runs(
                transcript_key TEXT PRIMARY KEY REFERENCES recordings(digest),
                audio_sha256 TEXT NOT NULL, profile TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS asr_runs_by_audio ON asr_runs(audio_sha256,profile);
        """)
        c.execute('BEGIN IMMEDIATE')
        if 'role_segments' not in {r['name'] for r in c.execute('PRAGMA table_info(transcript_revisions)')}:
            c.execute('ALTER TABLE transcript_revisions ADD COLUMN role_segments TEXT')


def full_call_digests():
    with connect() as c:
        return {r[0] for r in c.execute("SELECT audio_sha256 FROM asr_runs WHERE profile='fun-asr 全通话'")}


def revisions(key):
    with connect() as c:
        return [dict(r) for r in c.execute('SELECT * FROM transcript_revisions WHERE digest=? ORDER BY revision DESC',(key,))]


def cached(digest):
    with connect() as c:
        row = c.execute('SELECT * FROM recordings WHERE digest=?',(digest,)).fetchone()
    return dict(row) if row else None


def latest_revision(digest):
    with connect() as c:
        row = c.execute('SELECT * FROM transcript_revisions WHERE digest=? ORDER BY revision DESC LIMIT 1',
                        (digest,)).fetchone()
    return dict(row) if row else None


def earlier_revisions(digest, revision):
    with connect() as c:
        return [dict(row) for row in c.execute(
            'SELECT revision,transcript FROM transcript_revisions WHERE digest=? AND revision<? ORDER BY revision DESC',
            (digest,revision))]


def recognition(path):
    import miniaudio
    from vosk import KaldiRecognizer, Model, SetLogLevel

    model_dir = ROOT / (os.getenv('ASR_MODEL_PATH') or '.local-models/vosk-model-small-cn-0.22')
    if not (model_dir / 'am/final.mdl').is_file():
        raise ValueError('未找到 Vosk 中文模型，请按 README 设置 ASR_MODEL_PATH。')
    SetLogLevel(-1)
    recognizer = KaldiRecognizer(Model(str(model_dir)),16000)
    recognizer.SetWords(True)
    segments = []
    frames = 0

    def collect(raw):
        result = json.loads(raw)
        if result.get('text','').strip():
            segments.append(result)

    for chunk in miniaudio.stream_file(str(path),nchannels=1,sample_rate=16000,frames_to_read=8000,
                                       output_format=miniaudio.SampleFormat.SIGNED16):
        frames += len(chunk)
        if recognizer.AcceptWaveform(chunk.tobytes()):
            collect(recognizer.Result())
    collect(recognizer.FinalResult())
    if not segments:
        raise ValueError('录音解码后未识别出语音，请试听并检查语言或音质。')
    return f'vosk/{model_dir.name}', frames/16000, segments


def runs(digest,profile):
    expected = 'vosk/' + Path(os.getenv('ASR_MODEL_PATH') or 'vosk-model-small-cn-0.22').name if profile=='vosk' else profile
    with connect() as c:
        rows = c.execute('''SELECT r.* FROM recordings r JOIN asr_runs a
                            ON a.transcript_key=r.digest WHERE a.audio_sha256=? AND a.profile=?
                            ORDER BY a.rowid DESC''',(digest,expected)).fetchall()
    result = [dict(r) for r in rows]
    if profile=='vosk':
        legacy = cached(digest)
        if legacy and legacy['engine']==expected and not any(r['digest']==digest for r in result):
            result.append(legacy)
    return result


def cloud_folder(digest):
    return ROOT/'private_asr'/digest/'fun-asr'


def cloud_status(digest):
    folder=cloud_folder(digest)
    ledger=folder/'cloud_state.json'
    if not ledger.exists():
        return 'new'
    state=json.loads(ledger.read_text(encoding='utf8'))
    if state.get('sha256')!=digest:
        raise ValueError('任务账本与本条录音不一致，请核对本地缓存。')
    if (folder/'fun-asr.json').exists():
        return 'cached' if state.get('deleted') else 'downloaded'
    job=state['jobs'].get('fun-asr',{})
    if job.get('status') in ('FAILED','CANCELED','CANCELLED','request_rejected'):
        return 'failed' if state.get('deleted') else 'cleanup'
    if job.get('task_id'):
        return 'submitted'
    if job or (state.get('upload_attempted') and not state.get('file_id')):
        return 'unknown'
    return 'new'


def transcribe_cloud(path,digest,duration,*,retry_failed=False,cache_only=False):
    from cloud_sample import process_cloud,RATES
    from filelock import FileLock,Timeout
    if not (0<duration<=43200) or path.stat().st_size>2*1024**3:
        raise ValueError('fun-asr 支持不超过 12 小时、2 GB 的文件。')
    prior=runs(digest,FUN_ASR)
    if prior:
        return prior[0]
    folder=cloud_folder(digest)
    folder.mkdir(parents=True,exist_ok=True)
    try:
        with FileLock(str(folder/'task.lock'),timeout=0):
            prior=runs(digest,FUN_ASR)
            if prior:
                return prior[0]
            status=cloud_status(digest)
            if cache_only and status!='cached':
                raise ValueError('缓存状态变化，请刷新查看。')
            if status=='unknown':
                raise ValueError('上次上传或提交的响应不确定。请在百炼核对文件及任务，已阻止再次上传和提交。')
            if status=='failed':
                if not retry_failed:
                    raise ValueError('上次任务已失败，请重新核对费用后手动重试。')
                (folder/'cloud_state.json').rename(folder/f'failed-{uuid.uuid4().hex}.json')
            if status!='cached' and not process_cloud(path,digest,folder,{'fun-asr':RATES['fun-asr']},duration,polls=4):
                return None
            raw=json.loads((folder/'fun-asr.json').read_text(encoding='utf8'))
            if raw.get('model')!='fun-asr' or raw.get('clip_sha256')!=digest:
                raise ValueError('云端结果与所选录音或引擎不符。')
            segments=[{'text':s['text'],'start':s['begin_time']/1000,'end':s['end_time']/1000,
                       'speaker_id':s.get('speaker_id')} for t in raw['transcripts'] for s in t['sentences']
                      if s.get('text','').strip()]
            if not segments:
                raise ValueError('云端未返回有效语音分段，原始响应已缓存，请核查音质。')
            key='full:fun-asr:'+digest
            with connect() as c:
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT INTO recordings(digest,engine,duration,segments) VALUES(?,?,?,?)',
                          (key,FUN_ASR,duration,json.dumps(segments,ensure_ascii=False)))
                c.execute('INSERT INTO asr_runs VALUES(?,?,?)',(key,digest,FUN_ASR))
            return cached(key)
    except Timeout as exc:
        raise ValueError('该录音已有操作进行中，请稍后查看缓存或继续查询。') from exc


def transcribe(path,profile='vosk',force=False):
    from sense_asr import VERSION, recognition as sense_recognition
    if profile not in ('vosk',VERSION):
        raise ValueError('未知的本地引擎版本')
    digest = audio_id(path)
    prior = runs(digest,profile)
    if prior and not force:
        return prior[0]
    engine,duration,segments = (recognition if profile=='vosk' else sense_recognition)(path)
    key = digest if profile=='vosk' and not cached(digest) else uuid.uuid4().hex
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if not force:
            previous = runs(digest,profile)
            if previous:
                return previous[0]
        c.execute('INSERT OR IGNORE INTO recordings(digest,engine,duration,segments) VALUES(?,?,?,?)',
                  (key,engine,duration,json.dumps(segments,ensure_ascii=False)))
        cache_profile = ('vosk/' + Path(os.getenv('ASR_MODEL_PATH') or 'vosk-model-small-cn-0.22').name
                         if profile=='vosk' else profile)
        c.execute('INSERT INTO asr_runs VALUES(?,?,?)',(key,digest,cache_profile))
    return cached(key)


def draft(row):
    # Pause boundaries in mono calls are not speaker boundaries.
    return '\n'.join('不确定：' + s['text'].replace(' ','') for s in json.loads(row['segments']))


def role_hint(text):
    text = text.replace(' ','')
    if any(marker in text for marker in ('我是酷家乐','我们是酷家乐','您这边主要做','方便了解一下您')):
        return '可能是销售，请试听确认'
    if any(marker in text for marker in ('我们不考虑','我们暂时不需要','我们有几家门店','不要再联系我')):
        return '可能是客户，请试听确认'
    return '角色不确定'


def save_revision(digest, text, base_revision):
    text = text.strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not all(any(line.startswith(prefix) and line[len(prefix):].strip()
                                for prefix in ('销售：','客户：','不确定：')) for line in lines):
        raise ValueError('请按行使用 销售：、客户：或 不确定：，并保留每行原话。')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM recordings WHERE digest=?',(digest,)).fetchone():
            raise ValueError('请先转写录音')
        last = c.execute('SELECT revision,transcript FROM transcript_revisions WHERE digest=? ORDER BY revision DESC LIMIT 1',
                         (digest,)).fetchone()
        version = last['revision'] if last else 0
        if version != base_revision:
            raise ValueError('已有新修订，请刷新后重试')
        if last and last['transcript']==text:
            return version
        c.execute('INSERT INTO transcript_revisions(digest,revision,transcript) VALUES(?,?,?)',
                  (digest,version+1,text))
    return version+1
