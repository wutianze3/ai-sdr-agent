"""Append a local, versioned score from a lead's explicitly checked audio evidence."""
import argparse
import hashlib
import json

from models import Evidence
from scoring import VERSION, score, followup_evidence
from storage import connect, init


def assess(lead_id):
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT metadata_json FROM leads WHERE id=?',(lead_id,)).fetchone()
        if not row:
            raise ValueError('找不到线索')
        meta=json.loads(row[0])
        origin=meta.get('recording',{})
        notes=meta.get('listening_review',[])
        revision=conn.execute('SELECT transcript FROM transcript_revisions WHERE digest=? AND revision=?',
                              (origin.get('transcript_key'),origin.get('revision'))).fetchone()
        if not revision or not notes:
            raise ValueError('缺少可定位的回听修订')
        lines=revision[0].splitlines()
        checked=[]
        for note in notes:
            ev=note['evidence']
            if ev['speaker']!='customer' or not ev['spans']:
                raise ValueError('回听证据缺角色或时间')
            for span in ev['spans']:
                valid=any(s['start']==span['start'] and s['end']==span['end'] and
                          line.startswith('客户：') and ev['quote'] in line[3:]
                          for s,line in zip(meta['segments'],lines,strict=True))
                if not valid:
                    raise ValueError('回听证据与修订稿不一致')
            checked.append(ev)
        signals={}
        candidates={**meta['signals'],'replacement':meta.get('replacement_intent',{})}
        for key,ev in candidates.items():
            if any(ev.get('quote')==e['quote'] and ev.get('spans')==e['spans'] for e in checked):
                signals[key]=Evidence.model_validate(ev)
        text='\n'.join('客户：'+ev['quote'] for ev in checked)
        contexts=followup_evidence(text,signals)
        rejection=meta.get('rejection',{})
        denied=Evidence.model_validate(rejection) if rejection in checked else Evidence()
        level,reason,card=score(signals,denied,contexts)
        for item in card.values():
            item['spans']=[s for ev in checked if item['evidence'] and item['evidence'] in ev['quote'] for s in ev['spans']]
        result={'version':VERSION,'recording':origin,'intent_level':level,'intent_reason':reason,
                'scorecard':card,'reviewed_evidence':notes,'scope':'仅对已人工回听证据重评，其他机器分段未计分。'}
        digest=hashlib.sha256(json.dumps([origin,notes,revision[0]],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        conn.execute('INSERT OR IGNORE INTO score_assessments(lead_id,version,source_hash,result_json) VALUES(?,?,?,?)',
                     (lead_id,VERSION,digest,json.dumps(result,ensure_ascii=False)))
        saved=conn.execute('SELECT id,result_json FROM score_assessments WHERE lead_id=? AND version=? AND source_hash=?',
                           (lead_id,VERSION,digest)).fetchone()
        return saved[0],json.loads(saved[1])


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('lead_id',type=int)
    args=parser.parse_args()
    init()
    identifier,result=assess(args.lead_id)
    print('Assessment',identifier,result['version'],result['intent_level'])
