"""Analyze an existing private Fun-ASR transcript. No audio uploads."""
import argparse
import json
from pathlib import Path
from filelock import FileLock

from agent import assemble,request_json,SYSTEM
from cloud_sample import DIR,store
from recordings import init_audio
import storage
from datetime import datetime,timezone

from role_drafts import apply_proposal, propose_roles


def prepare(full, revalidate_id=None):
    folder=DIR/'full' if full else DIR
    raw=json.loads((folder/'fun-asr.json').read_text(encoding='utf8'))
    sentences=[s for t in raw['transcripts'] for s in t['sentences']]
    origin=40 if not full else 0
    key='fun-asr:'+raw['clip_sha256']
    segments=[{'text':s['text'],'start':s['begin_time']/1000+origin,'end':s['end_time']/1000+origin,
               'speaker_id':s.get('speaker_id')} for s in sentences]
    init_audio()
    full_hash='eaae43960a4e42c1793ee9d6d3210589564a9870d2e5ef8d0ce8f92b7718e7a3'
    profile='fun-asr 全通话' if full else 'fun-asr 小样 00:40–02:20'
    with storage.connect() as c:
        c.execute('INSERT OR IGNORE INTO recordings(digest,engine,duration,segments) VALUES(?,?,?,?)',
                  (key,profile,693.504 if full else 100,json.dumps(segments,ensure_ascii=False)))
        c.execute('INSERT OR IGNORE INTO asr_runs(transcript_key,audio_sha256,profile) VALUES(?,?,?)',(key,full_hash,profile))
    role_file=folder/'role-draft.json'
    if role_file.exists():
        proposal=json.loads(role_file.read_text(encoding='utf8'))
    elif revalidate_id is None:
        proposal=propose_roles(segments)
        store(role_file,proposal)
    else:
        raise ValueError('缺少缓存的角色草稿')
    lines=[]
    for s,draft in zip(segments,apply_proposal(segments,proposal)):
        s.update(draft,role_draft=draft['role'])
        lines.append(draft['role']+'：'+s['text'])
    text='\n'.join(lines)
    existing = storage.matching_leads(text,'model')
    if revalidate_id is not None and not any(r['id']==revalidate_id for r in existing):
        raise ValueError('缓存输入与指定记录不一致')
    if existing and revalidate_id is None:
        print('Existing model lead; skipped')
        return
    import hashlib
    extraction_file=folder/('extraction-'+hashlib.sha256((SYSTEM+text).encode()).hexdigest()[:16]+'.json')
    if extraction_file.exists():
        extracted=json.loads(extraction_file.read_text(encoding='utf8'))
    elif revalidate_id is None:
        extracted=request_json(SYSTEM,text)
        store(extraction_file,extracted)
    else:
        raise ValueError('缺少同一转写和提示词对应的抽取缓存')
    if not isinstance(extracted,dict) or not all(isinstance(extracted.get(k),dict) for k in ('fields','evidence')):
        raise ValueError('Missing extraction fields')
    lead,meta=assemble(text,extracted,'model',segments=segments)
    lead['need_human_review']=True
    meta['review_reasons'].append('说话人角色由模型初判，需对照时间戳校对。')
    if not full:
        meta['review_reasons'].append('只分析了原通话 00:40–02:20，不代表整通意向。')
    meta.update(notice=profile+' · 真实模型抽取 · 角色未经人工确认',segments=segments,
                recording={'sha256':full_hash,'revision':0,'engine':profile,'transcript_key':key})
    meta['model_extraction']=extracted
    if revalidate_id is not None:
        row=next(r for r in existing if r['id']==revalidate_id)
        old=json.loads(row['current_json'])
        if any(log['action'] not in ('revalidate','analysis_version') for log in storage.logs(revalidate_id)):
            raise ValueError('该线索已有独立修订，需复核差异')
        details=dict(input=meta['recording'],extraction=meta['extraction_version'],score=meta['score_version'],
                     method='本地复用同一提示词及输入的抽取响应',model_called=False,updated_at=datetime.now(timezone.utc).isoformat(),
                     source_hash=storage.input_hash(json.dumps([text,extracted],sort_keys=True,ensure_ascii=False)),
                     diff={k:[old[k],v] for k,v in lead.items() if old[k]!=v})
        storage.apply_version(row,lead,meta,details)
        rid=revalidate_id
    else:
        rid=storage.save(text,'model',lead,meta)
    print('Saved model lead',rid,'intent',lead['intent_level'],'review',lead['need_human_review'])


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--full',action='store_true')
    parser.add_argument('--revalidate-id',type=int,help='只用现有缓存更新一条未经人工处理的线索，保留原始 SQL 和变更日志。')
    args=parser.parse_args()
    try:
        with FileLock(str(DIR/'text-analysis.lock'),timeout=0):
            prepare(args.full,args.revalidate_id)
    except Exception as exc:
        print('Stopped:',type(exc).__name__)
        raise SystemExit(1)
