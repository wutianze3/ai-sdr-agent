"""Offline evaluation. No network, ASR or inference. Keep all material under private_asr."""
import hashlib
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field
import recordings
import storage

ROOT=Path(__file__).resolve().parent
OUT=ROOT/'private_asr'/'independent-v1'
LEVELS=('low','medium','high')


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def write(path,value):
    with path.open('x',encoding='utf8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def split():
    OUT.mkdir(parents=True,exist_ok=True)
    if (OUT/'manifest.json').exists():
        return manifest()
    with storage.connect() as c:
        used={json.loads(r[0]).get('recording',{}).get('sha256') for r in c.execute('select metadata_json from leads')}
        used.update(r[0] for r in c.execute('select audio_sha256 from asr_runs union select digest from recordings'))
    pool={}
    for i,path in enumerate(recordings.audio_files(),1):
        digest=recordings.audio_id(path)
        if digest not in used and recordings.cloud_status(digest)=='new':
            pool.setdefault(digest,i)
    if len(pool)!=18:
        raise ValueError('未处理的不同录音数与本轮方案不符，请另建评测批次')
    keys=sorted(pool,key=lambda d:fingerprint(('independent-v1:'+d).encode()))
    data=[dict(id=pool[d],sha256=d,group='dev' if j<8 else 'validation' if j<13 else 'blind')
          for j,d in enumerate(keys)]
    path=OUT/'manifest.json'
    write(path,data)
    write(OUT/'lock.json',dict(manifest=fingerprint(path.read_bytes()),rubric='独立人工确认；三档混淆矩阵、高判低、主体召回与还原、无依据回填、失败率'))
    for s in data:
        folder=OUT/s['group']/str(s['id'])
        folder.mkdir(parents=True,exist_ok=True)
        write(folder/'reference.json',dict(sha256=s['sha256'],human_confirmed=False,reviewer='',intent=None,
             company_status='unknown',spoken='',legal_name='',source='',risks=[],evidence=[],notes=''))
    return data


def manifest():
    path=OUT/'manifest.json'
    if fingerprint(path.read_bytes())!=read(OUT/'lock.json')['manifest']:
        raise ValueError('评测清单校验失败，拒绝重分组')
    return read(path)


def build():
    return {p.name:fingerprint(p.read_bytes()) for p in sorted(ROOT.glob('*.py')) if not p.name.startswith('test_')}


def locked(digest):
    if not (OUT/'manifest.json').exists():
        return False
    return any(r['group']=='blind' and r['sha256']==digest for r in manifest())


class Citation(BaseModel):
    field: Literal['company','intent','risk']
    segment_id: int
    quote: str=Field(min_length=1)
    start: float=Field(ge=0)
    end: float=Field(gt=0)


class Reference(BaseModel):
    sha256:str
    reviewer:str
    human_confirmed:bool
    intent:Literal['low','medium','high','unscorable']
    company_status:Literal['verified','spoken','absent','unknown']
    spoken:str
    legal_name:str
    source:str
    risks:list[str]
    evidence:list[Citation]
    notes:str

    def check(self,digest,segments):
        if not self.human_confirmed or not self.reviewer.strip() or self.sha256!=digest:
            raise ValueError('须由人工独立核对该录音并署名')
        rows={s['segment_id']:s for s in segments}
        fields=set()
        for e in self.evidence:
            row=rows.get(e.segment_id)
            if not row or not e.quote.strip() or e.quote not in row['text'] or e.start>=e.end or (e.start,e.end)!=(row['start'],row['end']):
                raise ValueError('段号、原文或起止时间不符')
            fields.add(e.field)
        if self.intent!='unscorable' and 'intent' not in fields:
            raise ValueError('缺少意向依据')
        if self.risks and 'risk' not in fields:
            raise ValueError('缺少风险依据')
        if self.company_status in ('spoken','verified') and (not self.spoken.strip() or 'company' not in fields):
            raise ValueError('缺少企业称呼或原话')
        if self.company_status=='verified' and not (self.legal_name.strip() and self.source.strip()):
            raise ValueError('缺少全称或独立核实来源')
        if self.intent=='unscorable' and not self.notes.strip():
            raise ValueError('请说明无法判定原因')


def metrics(pairs):
    matrix={a:{b:0 for b in (*LEVELS,'missing')} for a in LEVELS}
    verified=hit=correct=absent=hallucinated=failed=total=0
    for ref,result in pairs:
        total+=1
        sql=(result or {}).get('sql',{})
        if not sql:failed+=1
        if ref.intent in matrix:
            matrix[ref.intent][sql.get('intent_level','missing')]+=1
        if ref.company_status=='verified':
            verified+=1
            hit+=any(c['legal_name']==ref.legal_name for c in (result or {}).get('meta',{}).get('candidates',[]))
            correct+=sql.get('company_name')==ref.legal_name
        if ref.company_status=='absent' and sql:
            absent+=1
            hallucinated+=bool(sql.get('company_name'))
    return dict(total=total,failed=failed,confusion=matrix,high_to_low=matrix['high']['low'],
                high_recall=[matrix['high']['high'],sum(matrix['high'].values())],
                recall=[hit,verified],restored=[correct,verified],unsupported=[hallucinated,absent])


def stage(group):
    # This command reads cached ASR only. Missing inputs remain explicitly pending.
    if group=='blind' and read(OUT/'final.json')['build']!=build():
        raise ValueError('最终版本尚未冻结或校验失败')
    from role_drafts import timed_segments
    for s in manifest():
        if s['group']!=group:continue
        folder=OUT/group/str(s['id'])
        if (folder/'segments.json').exists():continue
        rows=recordings.runs(s['sha256'],recordings.FUN_ASR)
        if not rows:
            print(s['id'],'等待已授权转写')
            continue
        parts=timed_segments(rows[0])
        write(folder/'segments.json',parts)


def seal(group):
    if group=='blind' and read(OUT/'final.json')['build']!=build():
        raise ValueError('冻结后代码已变化')
    for s in manifest():
        if s['group']!=group:continue
        folder=OUT/group/str(s['id'])
        if (folder/'sealed.json').exists():continue
        ref=Reference.model_validate(read(folder/'reference.json'))
        if any(folder.glob('prediction*.json')):raise ValueError('已有预测，不得补标为独立参考')
        ref.check(s['sha256'],read(folder/'segments.json'))
        write(folder/'sealed.json',dict(ref.model_dump(),segments_sha256=fingerprint((folder/'segments.json').read_bytes())))


def record_prediction(digest,version,segments,result):
    """Append a result or explicit failure after sealing, with the same input across versions."""
    if version not in ('baseline','candidate'):raise ValueError('未知版本')
    sample=next((r for r in manifest() if r['sha256']==digest),None)
    if not sample:raise ValueError('录音不在评测批次')
    folder=OUT/sample['group']/str(sample['id'])
    if sample['group']=='blind':
        if version!='candidate' or read(OUT/'final.json')['build']!=build():
            raise ValueError('盲验只允许冻结的候选版本')
    sealed=read(folder/'sealed.json')
    if sealed['segments_sha256']!=fingerprint((folder/'segments.json').read_bytes()):
        raise ValueError('标注后分段内容发生变化')
    raw=read(folder/'segments.json')
    keys=('segment_id','speaker_id','text','start','end')
    if [[s.get(k) for k in keys] for s in raw]!=[[s.get(k) for k in keys] for s in segments]:
        raise ValueError('转写与参考分段不符')
    input_hash=fingerprint(json.dumps(segments,sort_keys=True,ensure_ascii=False).encode())
    for other in folder.glob('prediction-*.json'):
        if read(other)['input_hash']!=input_hash:
            raise ValueError('新旧评测输入或角色不同')
    result=dict(result,sha256=digest,input_hash=input_hash,
                build=build() if version=='candidate' else fingerprint((OUT/'baseline.zip').read_bytes()))
    write(folder/f'prediction-{version}.json',result)


def report(group,version):
    if group=='blind' and version!='candidate':raise ValueError('盲验不运行旧版')
    pairs=[]
    for s in manifest():
        if s['group']!=group:continue
        folder=OUT/group/str(s['id'])
        sealed=read(folder/'sealed.json')
        if fingerprint((folder/'segments.json').read_bytes())!=sealed['segments_sha256']:
            raise ValueError('标注后分段内容发生变化')
        ref=Reference.model_validate(sealed)
        ref.check(s['sha256'],read(folder/'segments.json'))
        path=folder/f'prediction-{version}.json'
        result=read(path)
        if not result.get('sql') and not result.get('failure'):
            raise ValueError('模型失败须保留失败阶段和原因')
        if result.get('sql'):
            from models import SQLLead,FIELDS
            if set(result['sql'])!=set(FIELDS):raise ValueError('SQL 字段不完整')
            SQLLead.model_validate(result['sql'])
        if result['sha256']!=s['sha256'] or path.stat().st_mtime_ns<(folder/'sealed.json').stat().st_mtime_ns:
            raise ValueError('来源或标注顺序不符')
        if group=='blind' and result['build']!=read(OUT/'final.json')['build']:
            raise ValueError('盲验版本不符')
        pairs.append((ref,result))
    return metrics(pairs)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['split','stage','seal','report','freeze','compare'])
    parser.add_argument('--group',choices=['dev','validation','blind'],default='dev')
    parser.add_argument('--version',choices=['baseline','candidate'],default='candidate')
    args=parser.parse_args()
    if args.action=='split':
        print([(r['id'],r['group']) for r in split()])
    elif args.action=='stage':
        stage(args.group)
    elif args.action=='compare':
        if args.group=='blind':raise ValueError('盲测只报告最终候选版')
        print(json.dumps({v:report(args.group,v) for v in ('baseline','candidate')},ensure_ascii=False))
    elif args.action=='seal':
        seal(args.group)
    elif args.action=='freeze':
        results={v:report('validation',v) for v in ('baseline','candidate')}
        if any(r['failed']==r['total'] for r in results.values()):raise ValueError('验证集无有效结果')
        write(OUT/'final.json',dict(build=build(),validation=results))
    else:print(json.dumps(report(args.group,args.version),ensure_ascii=False))
