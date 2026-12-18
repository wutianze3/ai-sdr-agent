"""Offline, opt-in replay of existing recording leads. No ASR or model requests."""
import argparse
import json
from pathlib import Path
from datetime import datetime,timezone

import agent
import storage
from models import FACT_FIELDS
from call_facts import VERSION
from scoring import VERSION as SCORE


def extraction(meta,lead,text):
    if meta.get('model_extraction'):
        return meta['model_extraction'],'已存模型响应'
    # Older batch caches pair the extraction with numbered roles from precisely this input.
    folder=Path(__file__).parent/'private_asr'/'accept-2-10-12'
    for path in folder.glob('*-roles.json'):
        # The original batch recorded the audio index and SHA prefix before inference.
        import ast
        tree=ast.parse((folder/'run.py').read_text(encoding='utf-8-sig'))
        batches=[ast.literal_eval(n.iter) for n in ast.walk(tree) if isinstance(n,ast.For)
                 and isinstance(n.iter,ast.List) and isinstance(n.target,ast.Tuple)]
        if not any(str(idx)==path.stem.split('-')[0] and meta['recording']['sha256'].startswith(prefix)
                   for pairs in batches for idx,prefix in pairs):
            continue
        roles=json.loads(path.read_text(encoding='utf8'))
        segments=meta['segments']
        if any(i>=len(segments) for i in roles['sales']+roles['customer']):
            continue
        rebuilt='\n'.join(('销售' if i in roles['sales'] and i not in roles['customer'] else
                           '客户' if i in roles['customer'] and i not in roles['sales'] else '不确定')+'：'+s['text']
                          for i,s in enumerate(segments))
        paired=path.with_name(path.name.replace('-roles','-extract'))
        # Also check the immutable original ASR sentences against this recording's cached ASR.
        if rebuilt==text and paired.exists():
            return json.loads(paired.read_text(encoding='utf8')),'已配对的历史模型响应'
    raw=dict(fields={k:lead[k] for k in FACT_FIELDS},evidence=meta['evidence'],signals=meta['signals'],
             rejection=meta['rejection'],quantities=meta.get('quantities',{}))
    for key in ('company_raw','brand_name','legal_name'):
        raw[key]=meta.get(key,'')
    return raw,'仅复用已校验引文及原工作稿（无完整响应）'


def replay(row,apply=False):
    meta=json.loads(row['metadata_json'])
    old=json.loads(row['current_json'])
    origin=meta.get('recording',{})
    if row['mode']!='model' or not origin:
        return '历史演示或无录音来源，不重跑'
    if meta.get('current_version',{}).get('extraction')==VERSION and meta.get('score_version')==SCORE:
        return '当前已是相同版本'
    if meta.get('listening_review'):
        return '保留人工核对及关联重评；全量机器输入和回听版不同，需人工决定是否合并'
    if '小样' in origin['engine']:
        return '仅节选，数量须以对应全通话回听修订核对，保留历史'
    text=row['transcript']
    segments=meta.get('segments',[])
    if not segments or text!='\n'.join(s.get('role',s.get('role_draft','不确定'))+'：'+s['text'] for s in segments):
        return '分段对齐失败，须先校对'
    with storage.connect() as c:
        saved=c.execute('SELECT segments FROM recordings WHERE digest=?',(origin['transcript_key'],)).fetchone()
    if not saved or [(s['start'],s['end'],s.get('speaker_id')) for s in json.loads(saved[0])]!=[
            (s['start'],s['end'],s.get('speaker_id')) for s in segments]:
        return '录音底稿版本不匹配，须先校对'
    raw,method=extraction(meta,old,text)
    inputs=dict(raw,direct_comparison=meta['direct_comparison']) if meta.get('direct_comparison') else raw
    lead,new=agent.assemble(text,inputs,'model',segments=segments)
    refresh_identity=(new.get('contract_title') or new.get('name_dispute') or
                      (new.get('legal_name') and not meta.get('legal_name') and old['company_name']==new.get('company_raw')))
    product_only={f.get('value') for f in new['rejected_facts'] if f.get('field')=='brand_name'}
    # Keep independent company investigations, human listening findings and role history.
    for key in ('company_name','area','industry','contact_name','contact_title','phone','call_time','mendian','shejishi'):
        if refresh_identity and key=='company_name':
            continue
        if old[key] and not (key=='company_name' and old[key] in product_only and not new['company_raw']):
            lead[key]=old[key]
            new['evidence'][key]=meta['evidence'].get(key,{})
    for key in ('company_raw','legal_name','company_dialogue','company_identity','company_relation_evidence'):
        if refresh_identity:
            continue
        if key=='company_dialogue' and new.get(key) and not meta.get('company_identity'):
            continue
        if meta.get(key) and not (key in ('company_raw','legal_name') and meta[key] in product_only and not new[key]):
            new[key]=meta[key]
    if refresh_identity and (meta.get('company_identity') or {}).get('human_evidence'):
        raise ValueError('已有人工作出的主体关联判断，请先复核主体证据')
    if refresh_identity:
        new['company_dialogue']={}
        new['company_identity']={}
    new['quantities']={**new['quantities'],**meta.get('quantities',{})}
    missing=[label for k,label in [('company_name','企业称呼'),('area','地区'),('phone','联系电话'),('demand_summary','客户需求')] if not lead[k]]
    lead['confidence_score']=round(.2*(4-len(missing))+.2*bool(new.get('legal_name')),2)
    def contextual(r):
        score_prefixes=tuple(label+'：' for label,_,_ in agent.DIMENSIONS.values())
        return not r.startswith(('逐事实复核：','缺少有客户原话','信息完整度','暂列 low','有明确否定',*score_prefixes))
    previous=[r for r in meta['review_reasons'] if contextual(r) and not
              (not new.get('candidates') and r.startswith('已有国内公开候选')) and not
              (refresh_identity and r.startswith(('原称呼','客户自报合同','通话涉及门店','销售提及','销售提出了企业候选','未能从客户原话','多个企业称呼')))]
    reasons=list(dict.fromkeys(previous+[
        r for r in new['review_reasons'] if not r.startswith(('缺少有客户原话','信息完整度')) and not
        (lead['company_name'] and r.startswith('未能从客户原话'))]))
    if missing:reasons.append('缺少有客户原话支持的关键信息：'+'、'.join(missing))
    if lead['confidence_score']<.8:reasons.append(f"信息完整度 {lead['confidence_score']:.2f}，低于审核阈值 0.80。")
    lead['need_human_review']=bool(reasons)
    new.update(review_reasons=reasons,缺失字段=[k for k in FACT_FIELDS if not lead[k]])
    if '仅复用' not in method:new['model_extraction']=raw
    combined={**meta,**new,'notice':'基于真实通话的本地重处理 · '+method}
    combined['company_search_scope']+=' 本次仅复查本地资料，未联网核实。'
    details=dict(input=origin,extraction=VERSION,score=SCORE,method=method,model_called=False,
                 updated_at=datetime.now(timezone.utc).isoformat(),source_hash=storage.input_hash(json.dumps(
                     [text,segments,raw],sort_keys=True,ensure_ascii=False)),
                 diff={k:[old[k],v] for k,v in lead.items() if old[k]!=v})
    details['entity_diff']={k:[meta.get(k),new.get(k)] for k in ('company_raw','brand_name','company_queries','identity_hints') if meta.get(k)!=new.get(k)}
    if apply:
        storage.apply_version(row,lead,combined,details)
    return dict(method=method,old=old,new=lead,metadata=combined)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--ids',nargs='+',type=int)
    args=parser.parse_args()
    storage.init()
    for row in storage.list_leads():
        if args.ids and row['id'] not in args.ids:continue
        try:
            result=replay(row,args.apply)
            print(row['id'],result if isinstance(result,str) else result['method']+' · '+result['new']['intent_reason'])
        except ValueError as exc:
            print(row['id'],'未更新',str(exc))
