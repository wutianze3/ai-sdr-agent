"""Shared business summary and evidence tables for the analysis and review pages."""
import io
import wave
import streamlit as st
from scoring import DIMENSIONS
from call_facts import LABELS

FIELD_LABELS={'company_name':'企业抬头','industry':'行业','area':'地区','contact_name':'联系人','contact_title':'职位',
              'phone':'手机号','demand_summary':'客户需求','mendian':'门店数','shejishi':'设计师人数','call_time':'通话时间','next_action':'下一步'}
LEVEL={'high':'高','medium':'中','low':'低'}


def timing(ev):
    spans=ev.get('spans',[])
    if spans and any('segment_id' not in s for s in spans):
        return '历史引文未绑定分段，待核对'
    return '、'.join(f"段 {s['segment_id']}"+(f" · {s['start']:.2f}–{s['end']:.2f}" if 'start' in s else '') for s in spans)


def audio_excerpt(path,start,end):
    import miniaudio
    pcm=miniaudio.decode_file(str(path),nchannels=1,sample_rate=16000)
    a,b=round(start*16000),round(end*16000)
    if not 0<=a<b<=len(pcm.samples):
        raise ValueError('引文时间超出录音范围')
    out=io.BytesIO()
    with wave.open(out,'wb') as wav:
        wav.setparams((1,2,16000,0,'NONE','not compressed'))
        wav.writeframes(pcm.samples[a:b].tobytes())
    return out.getvalue()


def score_table(card):
    st.dataframe([{'维度':DIMENSIONS[k][0] if k in DIMENSIONS else k,'得分':v['points'],'最高分':v['max'],
                   '客户依据':v.get('evidence') or '—','销售前文':v.get('sales_context',''),
                   '客户片段':timing(v),'销售片段':timing({'spans':v.get('sales_spans',[])}),
                   '计分说明':v.get('basis','历史评分')} for k,v in card.items()],hide_index=True)


def show_review_reasons(meta):
    st.write('分析时触发的审核原因')
    reasons=meta.get('review_reasons',[])
    for reason in reasons:
        st.text('• '+reason)
    if not reasons:
        st.caption('未触发人工处理规则')


def summary(lead,meta,review,verified):
    if meta.get('revision_of'):
        st.caption(f"证据修订 · 关联原线索 #{meta['revision_of']}")
    for note in meta.get('intent_listening_notes',[]):
        st.info(f"人工回听 · 段 {note['segment_id']} · {note['start']:.2f}–{note['end']:.2f} 秒 · {note['finding']}")
    if meta.get('company_resolution'):
        st.write('企业还原判断 · '+meta['company_resolution'])
        st.caption('查询称呼 · '+(' / '.join(meta.get('company_queries',[])) or '无'))
    if meta.get('index_hits'):
        with st.expander('深市简称索引 · 本地缓存，仅供查证'):
            st.table([{'查询':h['query'],'简称':h['short'],'代码':h['code'],'依据':h['basis'],'索引来源':h['source']} for h in meta['index_hits']])
    if meta.get('entity_clues'):
        with st.expander('地址、字号和拼字依据'):
            st.table([{'类别':r['kind'],'原词':r['name'],'说话人':r['speaker'],'原话':r['quote'],'位置':timing(r)} for r in meta['entity_clues']])
            if meta.get('spelling_variants'):
                st.caption('拼字生成的待核候选 · '+'、'.join(meta['spelling_variants']))
    if meta.get('query_audit'):
        with st.expander('逐项查询来源与召回结果'):
            st.table([{'查询词':q['name'],'深市检索':q['retrieval'],'各来源候选':'、'.join(q['results']) or '当前范围未命中'}
                      for q in meta['query_audit']])
            st.caption('未命中仅表示现有来源未找到匹配，不能判断主体不存在。')
    if meta.get('name_dispute'):
        st.table([{'发言人':e['speaker'],'名称问答原文':e['quote'],'位置':timing(e)}
                  for e in meta['name_dispute']['context']])
    if meta.get('identity_hints'):
        with st.expander('企业关系 · 模型初判与原话核对'):
            st.table([{'称呼':h['name'],'模型初判':h.get('model_relation','—'),'核对后关系':h['relation'],'用于检索':'是' if h['name'] in meta.get('company_queries',[]) else '否','发言人':h['speaker'],
                       '原话':h['quote'],'位置':timing(h)} for h in meta['identity_hints']])
    if meta.get('business_mentions'):
        st.write('通话中的销售提名 · 登记主体待核实')
        st.table([{'称呼':m['name'],'销售原话':m['quote'],'段号与时间':timing(m),
                   '后续客户发言（仅供核对）':m['response'].get('quote',''),'回应时间':timing(m['response'])}
                  for m in meta['business_mentions']])
    dialogue=meta.get('company_dialogue')
    for cue in (dialogue or {}).get('speaker_cues',[]):
        st.warning('企业问答可能混声，以下片段未用于确认主体。')
        for part in (cue['question'],cue['possible_reply']):
            st.text(f"段 {part.get('segment_id',part['turn'])} · {part['speaker']}　{part['quote']}")
    identity=meta.get('company_identity')
    if identity:
        st.write('旧账号主体候选：'+'、'.join(identity['historical_names']))
        st.write('当前主体关联：'+identity['current_association']+'　'+identity.get('current_name',''))
        human=identity.get('human_evidence')
        if human:
            ev=human['exchange']['response']
            st.text(f"用户回听 · {ev['start']:.2f}–{ev['end']:.2f} 秒 · {human['finding']}")
        if identity.get('spelling_check'):
            st.caption(identity['spelling_check'])
    if dialogue:
        st.subheader('企业候选与确认问答')
        def turn(ev):
            stamp=f"{ev['start']:.2f}–{ev['end']:.2f} 秒 " if 'start' in ev else ''
            return stamp+ev['speaker']+'：'+ev['quote']
        for m in dialogue['mentions']:
            st.text(f"{m['kind']} · {m['name']}\n{turn(m)}")
        for a in dialogue['answers']:
            st.text(f"{a['strength']} · {' / '.join(a['names'])}\n{turn(a['question'])}\n{turn(a['response'])}")
        facts=dialogue.get('context_facts',[])
        if facts:
            st.table([{'核对项':f['field'],'线索':f['value'],'判断范围':f['basis'],
                       '原话':turn(f['question']),'相邻回应':turn(f['response']) if f['response'] else '—'} for f in facts])
            st.caption(dialogue['comparison']['surname_check'])
        for name,lookup in dialogue['searches'].items():
            st.caption(name+' · '+lookup['message'])
        for relation in dialogue['relations']:
            st.caption(relation['former']+' · '+relation['status']+' '+' '.join(relation['sources']))
        if dialogue['conflict']:
            st.warning('前后确认有冲突，需回听核对。')
    if meta.get('validation_of'):
        st.caption(f"修复验证 · 原记录 #{meta['validation_of']} · {meta.get('validation_note','')}")
    company,intent,status=st.columns(3)
    company.metric('企业抬头',lead['company_name'] or '未知企业')
    intent.metric('当前意向',LEVEL[lead['intent_level']])
    status.metric('处理状态','已人工审核' if review=='reviewed' else '待审核' if lead['need_human_review'] else '无需人工处理')
    st.caption('企业主体已核实' if verified=='verified' else '企业主体未核实')
    st.text('客户需求　'+(lead['demand_summary'] or '待了解')+'\n下一步　'+(lead['next_action'] or '待约定'))
    st.text(lead['intent_reason'])
    if meta.get('decision_review'):
        st.info('本次综合判断采用独立复核与已采信事实的交叉证据。下表仅展示基础评分，分歧需人工确认。')
        st.table([{'综合判断依据':f['quote'],'段号':f['segment_id'],'位置':timing(f)}
                  for f in meta['decision_review']['basis']])
    st.caption('以下为该次分析保存的评分依据 · '+meta.get('score_version','历史九分制'))
    score_table(meta['scorecard'])
    if meta.get('business_profile'):
        profile=meta['business_profile']
        st.caption(f"信息完整度 {lead['confidence_score']:.2f} · 付费依据 {profile['payment']}")
        if not meta.get('decision_review'):
            st.caption(f"试评等级 {profile['candidate']} · {profile['note']}")
        if profile['observations']:
            st.table([{'购买条件与风险':o['kind'],'客户原话':o['quote'],'位置':timing(o)} for o in profile['observations']])
    review_data=meta.get('independent')
    if review_data:
        st.write('独立模型判断 · '+review_data['level']+'　分析时评分卡 · '+review_data['card_level'])
        if review_data.get('error'):
            st.warning('独立复核失败 · '+review_data['error'])
        else:
            st.text('模型意见，待核实　'+review_data['reason'])
            if review_data['signals']:
                st.table([{'类型':r['kind'],'依据':r['quote'],'前问':' / '.join(c['quote'] for c in r['context']),'定位':timing(r)} for r in review_data['signals']])
            if review_data['comparisons']:
                st.table([{'主体':r['name'],'来源':r['source'],'资料引文':r['quote'],'通话':r['call']['quote'],'判断':r['relation']} for r in review_data['comparisons']])
            for reason in set(review_data['rejected']):
                st.caption(reason)
    if 'actions' in meta:
        with st.expander('有效事实、跟进归属及未采信依据'):
            st.table([{'类型':LABELS.get(f['kind'],DIMENSIONS.get(f['kind'],(f['kind'],))[0]),'计分限制':f.get('excluded_from_score',''),'原话或建议':f['quote'],'段号与时间':timing(f),
                       '前文':(f.get('proposal') or f.get('context') or {}).get('quote',''),
                       '前文段号与时间':timing(f.get('proposal') or f.get('context') or {})} for f in meta['accepted_facts']+meta['actions']])
            if meta.get('rejected_facts'):
                st.write('以下为未采信的模型提议，当前保存值见右列')
                st.dataframe([{'字段':r.get('field'),'未采信提议':str(r.get('value',r.get('quote',''))),
                               '未采信原因':r['reason'],'当前 SQL':lead.get(r.get('field'),'—') or '留空'}
                              for r in meta['rejected_facts']],hide_index=True)
    if meta.get('decision_notes'):
        st.table([{'决策与跟进线索':n['label'],'客户原话':n['quote'],'原录音秒数':timing(n)}
                  for n in meta['decision_notes']])
    if meta.get('extraction_audit'):
        with st.expander('抽取与评分修订依据'):
            audit=meta['extraction_audit']
            st.caption(audit['replay_input'])
            st.table([{'项目':FIELD_LABELS.get(k,DIMENSIONS.get(k,(k,))[0]),'追踪结果':v}
                      for k,v in audit['stage_findings'].items()])
    if meta.get('objections') or meta.get('rejection',{}).get('quote'):
        st.write('否定及后续表态')
        st.table([{'原话':v['quote'],'判断':v['status'],'后来表态':v.get('later_quote','')} for v in meta.get('objections',[])]+
                 ([{'原话':meta['rejection']['quote'],'判断':'明确拒绝，最终分最高 2 分','后来表态':''}] if meta['rejection'].get('quote') else []))
    with st.expander('SQL 字段与客户原话'):
        st.dataframe([{'字段':label,'当前值':lead.get(k,'') or '待了解',
                       '引文角色':{'sales':'销售','customer':'客户'}.get(meta['evidence'].get(k,{}).get('speaker'),'待核对'),
                       '分析时的原话':meta['evidence'].get(k,{}).get('quote',''),
                       '原录音秒数':timing(meta['evidence'].get(k,{}))} for k,label in FIELD_LABELS.items()],hide_index=True)


def replay(meta,key):
    origin=meta.get('recording')
    if not origin:
        return
    clips={}
    for cue in (meta.get('company_dialogue') or {}).get('speaker_cues',[]):
        q,a=cue['question'],cue['possible_reply']
        if 'start' in q and 'end' in a:
            clips[(q['start'],a['end'])]='企业提名与疑似混声回应（待核对）'
    dispute_spans=[s for row in meta.get('name_dispute',{}).get('context',[])
                   for s in row['spans'] if 'start' in s and 'end' in s]
    if dispute_spans:
        clips[(dispute_spans[0]['start'],dispute_spans[-1]['end'])]='企业称呼冲突 · 前问、回答与复述'
    for note in meta.get('intent_listening_notes',[]):
        clips[(note['start'],note['end'])]='人工回听 · '+note['finding']
    for note in meta.get('listening_review',[]):
        for s in note['evidence']['spans']:
            clips[(s['start'],s['end'])]=note['label']
    for k,v in {**meta.get('scorecard',{}),**meta.get('evidence',{})}.items():
        for field,role in [('spans','原话'),('sales_spans','销售前问')]:
            for s in v.get(field,[]):
                if 'segment_id' in s and 'start' in s:
                    label=f"段 {s['segment_id']} · "+FIELD_LABELS.get(k,DIMENSIONS.get(k,(k,))[0])+' · '+role
                    t=(s['start'],s['end'])
                    clips[t]=clips[t]+' / '+label if t in clips else label
    for item in meta.get('independent',{}).get('signals',[]):
        for ref in [*item['context'],item]:
            for s in ref.get('spans',[]):
                if 'start' in s:
                    clips.setdefault((s['start'],s['end']),'独立复核 · '+item['kind'])
    if clips:
        with st.expander('按证据时间戳回听'):
            span=st.selectbox('选择回听片段',sorted(clips),format_func=lambda s:f'{s[0]:.2f}–{s[1]:.2f} 秒 · {clips[s]}',key=f'clip-{key}')
            if st.checkbox('加载本地音频',key=f'play-{key}'):
                from recordings import audio_files,audio_id
                path=next((p for p in audio_files() if audio_id(p)==origin['sha256']),None)
                if path:
                    try:
                        st.audio(audio_excerpt(path,*span),format='audio/wav')
                    except (RuntimeError,OSError,ValueError) as exc:
                        st.error(f'无法读取对应音频片段（{type(exc).__name__}）')
                else:
                    st.info('此环境未找到对应录音，可按时间戳核对本地原件。')


def recording_context(digest, meta=None):
    # Resolve references only by file fingerprint. Evaluation labels never enter SQL.
    import evaluation as ev
    saved_version_notice(meta)
    if not digest or not (ev.OUT/'manifest.json').exists():
        return
    try:
        entry=next((x for x in ev.manifest() if x['group'] in ('dev','validation') and x['sha256']==digest),None)
        if not entry:
            st.caption('该录音没有对应的开发集或验证集标注。录音编号和业务线索编号分别生成。')
            return
        import dev_labels as labels
        token=labels._group.set(entry['group'])
        try:
            i=entry['id']
            ref=labels.latest(i)
            if not ref.get('human_confirmed'):
                st.caption('此录音尚无已确认的评测标注。')
                return
            group='开发集' if entry['group']=='dev' else '验证集'
            st.subheader(f"{group}录音 {i} · 人工标注 v{ref['revision']}")
            st.caption('按音频指纹匹配。标注用于评测，独立于业务 SQL 和工商核实状态。')
            st.table([{'通话称呼':ref['spoken'] or '—','人工纠字':ref.get('corrected') or '—',
                       '地区':ref.get('area') or '—','行业':ref.get('industry') or '—',
                       '意向':labels.LEVEL[ref['intent']],'企业状态':labels.STATUS[ref['company_status']]}])
            if ref.get('relation'):
                st.write(ref['relation'])
            with st.expander('人工标注证据与时间戳'):
                st.table(ref['evidence'])
            results=list(labels.compare(i))
            st.caption('以下为评测时保存的预测，含修复回放。未重新调用模型。')
            st.table([{k:r[k] for k in ('版本','企业字段','预测','差异')} for r in results])
        finally:
            labels._group.reset(token)
    except (ValueError,OSError,KeyError,TypeError):
        st.warning('标注或评测文件不完整，或与转写指纹不一致。请到标注页核查。')


def saved_version_notice(meta):
    if meta:
        from scoring import VERSION as score
        from call_facts import VERSION as extraction
        if meta.get('score_version')!=score or meta.get('extraction_version')!=extraction:
            st.info(f"历史分析 · 抽取 {meta.get('extraction_version') or '未记录'} · 评分 {meta.get('score_version') or '未记录'}。当前代码 {extraction} / {score}。旧 SQL 未自动重算。")
