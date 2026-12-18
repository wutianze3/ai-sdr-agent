"""Local development annotations. No inference, production writes or blind-set staging."""
import re
from datetime import datetime, timezone
from uuid import uuid4
from contextvars import ContextVar

from filelock import FileLock
import streamlit as st
import evaluation as ev

LEVEL = {'high':'高','medium':'中','low':'低','unscorable':'无法判断'}
STATUS = {'spoken':'有称呼，登记未核实','verified':'有独立材料核实全称','absent':'未提及名称','unknown':'有疑点，无法确定'}
VERSIONS = {'baseline':'旧版','candidate':'候选版','replay':'修复回放'}
DEV_VERSION='crosscheck-1'


def expected_names(ref):
    """Keep human free text unchanged. Compare alternatives separately from notes."""
    spoken=[s.strip() for s in re.split('[；;、]',ref['spoken']) if s.strip()]
    correction=re.split('[（(；;]',ref.get('corrected',''))[0].strip()
    if correction in ('无','不确定','留空','未知','待确认'):
        correction=''
    return spoken,correction
SIGNALS = {
    '需求':['明确','模糊','没有'], '痛点':['明确','没有'], '主动询价':['有','无'],
    '试用':['主动要求','同意体验','仅销售提出','无'],
    '购买意愿':['明确','有条件','评估中','明确拒绝'],
    '预算':['已明确','仅接受付费模式','无法接受','未提及'],
    '时间':['明确计划','仅评估','仅催促','未提及'],
    '决策权':['本人','共同决定','需上报'],
    '推进动作':['已约定','主动请求','被动同意','无'],
    '否定信号':['拒绝推进','局部或有条件否定','未见拒绝']
}


_group=ContextVar('annotation_group',default='dev')


def dataset():
    group=_group.get()
    if group not in ('dev','validation'):
        raise ValueError('不允许访问封存组')
    return {s['id']:s['sha256'] for s in ev.manifest() if s['group']==group}


def folder(i):
    if type(i) is not int or i not in dataset():
        raise ValueError('录音不属于当前组')
    return ev.OUT/_group.get()/str(i)


def history(i):
    return sorted((folder(i)/'labels').glob('*.json'))


def latest(i):
    files=history(i)
    if not files:
        return {}
    value=ev.read(files[-1])
    if value['sha256']!=dataset()[i] or value['segments_sha256']!=ev.fingerprint((folder(i)/'segments.json').read_bytes()):
        raise ValueError('录音或转写已更换，请先核查历史版本')
    return value


def save(i, data, confirm, previous):
    p=folder(i)
    target=p/'labels'
    target.mkdir(exist_ok=True)
    with FileLock(str(target/'write.lock')):
        old=latest(i)
        if old and old['human_confirmed']==confirm and all(old.get(k)==v for k,v in data.items()
                if k not in ('revision','saved_at','human_confirmed','evidence','segments_sha256','sha256')):
            return
        if old.get('revision',0)!=previous:
            raise ValueError('另一窗口已保存新版本，请刷新后再提交')
        raw=p/'segments.json'
        digest=dataset()[i]
        rows={s['segment_id']:s for s in ev.read(raw)}
        evidence=[dict(field=k,segment_id=n,**{a:rows[n][a] for a in ('text','start','end')})
                  for k,ids in data['selected'].items() for n in ids]
        for entry in evidence:
            entry['quote']=entry.pop('text')
        value=dict(data,sha256=digest,human_confirmed=confirm,evidence=evidence,
                   segments_sha256=ev.fingerprint(raw.read_bytes()),revision=previous+1,
                   saved_at=datetime.now(timezone.utc).isoformat())
        if confirm:
            if not value['intent'] or not value['company_status']:
                raise ValueError('请选择企业状态和意向等级')
            if value['company_status']=='absent' and (value['spoken'] or value['corrected']):
                raise ValueError('已填称呼，请核对企业状态')
            if value['corrected'] and not value['selected']['company']:
                raise ValueError('请为回听纠字选择企业证据段号')
            if value['company_status']!='verified' and value['legal_name']:
                raise ValueError('未核实的名称请写在通话称呼或备注中')
            ev.Reference.model_validate(value).check(digest,list(rows.values()))
        temp=target/(uuid4().hex+'.tmp')
        ev.write(temp,value)
        temp.replace(target/f"{previous+1:06}.json")


def compare(i):
    ref=latest(i)
    if not ref.get('human_confirmed'):
        raise ValueError('只对照已确认的标注')
    p=folder(i)
    ev.Reference.model_validate(ref).check(dataset()[i],ev.read(p/'segments.json'))
    results={v:ev.read(p/(v+'.draft.json')) for v in VERSIONS}
    versions=dict(VERSIONS)
    if _group.get()=='validation':
        versions.update(candidate='冻结首轮',replay='观察后回放')
    extra=p/(DEV_VERSION+'.draft.json')
    if extra.exists():
        results[DEV_VERSION]=ev.read(extra)
        versions[DEV_VERSION]='本轮综合'
    if any(x['sha256']!=ref['sha256'] for x in results.values()) or len({x['input_hash'] for x in results.values()})!=1:
        raise ValueError('预测输入不一致')
    from role_drafts import transcript
    work=ev.read(p/'work.json')
    def signature(rows):
        return [(r['segment_id'],r['text'],r['speaker_id'],r['start'],r['end']) for r in rows]
    if signature(work)!=signature(ev.read(p/'segments.json')):
        raise ValueError('工作稿与原始分段不符')
    if results['candidate']['input_hash']!=ev.fingerprint(transcript(work).encode()):
        raise ValueError('角色稿与分析输入不符')
    rows=[]
    for v,x in results.items():
        sql,m=x['sql'],x['meta']
        company=sql['company_name']
        errors=[]
        names,correction=expected_names(ref)
        known=ref['company_status']=='verified'
        if ref['company_status']=='absent' and company:
            errors.append('企业误提')
        if ref['company_status'] in ('spoken','verified'):
            if not company:
                errors.append('企业漏填')
            elif company not in (*names,correction,ref['legal_name']):
                errors.append('企业名称差异')
            queries=set(m.get('company_queries',[]))
            if not queries.intersection(names):
                errors.append('原称呼未进查询')
            if correction and correction not in queries and company!=correction:
                errors.append('纠字候选遗漏')
        if known:
            if company!=ref['legal_name']:
                errors.append('全称未还原')
            if not any(c.get('legal_name')==ref['legal_name'] for c in m['candidates']):
                errors.append('候选未召回')
        citations={s['segment_id'] for f in m['accepted_facts'] for s in f.get('spans',[])}
        citations.update(s['segment_id'] for f in m['scorecard'].values() for s in f.get('spans',[]))
        rows.append((versions[v],company,sql['intent_level'],errors,citations,sql['intent_reason']))
    j=results['candidate']['meta']['independent']
    rows.append(('独立模型','—',j['level'],[],{s['segment_id'] for f in j['signals'] for s in f['spans']},j['reason']))
    for title,name,level,errors,cited,reason in rows:
        if ref['intent']!='unscorable' and level!=ref['intent']:
            errors.append(LEVEL[ref['intent']]+'判'+LEVEL.get(level,'未知'))
        missing=sorted(set(ref['selected']['intent'])-cited)
        if missing:
            errors.append('意向证据未覆盖')
        yield {'录音':i,'版本':title,'人工称呼':ref['spoken'],'人工纠字':ref['corrected'],
               '已核实全称':ref['legal_name'],'企业字段':name or '空','人工意向':LEVEL[ref['intent']],
               '预测':LEVEL.get(level,'未知'),'差异':'、'.join(errors),'未覆盖段号':str(missing) if missing else '',
               '理由':reason}


def report(labels):
    from collections import Counter
    rows=[]
    for i,r in labels.items():
        if r.get('human_confirmed'):
            try:
                rows.extend(list(compare(i)))
            except (OSError,ValueError,KeyError):
                st.warning(f'录音 {i} 对照文件缺失或输入校验失败，未计入')
    if not rows:
        st.info('确认至少一条标注后才可查看对照。')
        return
    st.caption('仅用于诊断。预测生成早于人工标注。验证集以冻结首轮为准，观察后回放不能算首次成绩。证据按采信段号检查，替代引文也可能有效。')
    totals=[]
    for v in dict.fromkeys(r['版本'] for r in rows):
        group=[r for r in rows if r['版本']==v]
        counts=Counter(error for r in group for error in r['差异'].split('、') if error)
        totals.append({'版本':v,'记录':len(group),**counts})
    keys=sorted(set().union(*(set(t) for t in totals))-{'版本','记录'})
    st.dataframe([{'版本':t['版本'],'记录':t['记录'],**{k:t.get(k,0) for k in keys}} for t in totals],hide_index=True)
    st.dataframe(rows,hide_index=True)
    for r in rows:
        with st.expander(f"录音 {r['录音']} · {r['版本']} · {r['预测']}"):
            st.text(r['理由'])

def listen(i,rows):
    p=folder(i)
    st.subheader('回听原声')
    st.caption('声源编号和转写均来自机器。请选择证据对应的段号，听错的字可在标注中修正。')
    clips=sorted(p.glob('*-*.wav'),key=lambda f:int(f.stem.split('-')[0]))
    offset=0
    if _group.get()=='validation':
        st.caption('按时间连续分段，包含静音和未转写部分。请以原声为准。')
        if any(r['end']-r['start']>45 for r in rows.values()):
            st.warning('存在超长识别段，可能包含多人发言或识别缺失。无法判断时请注明原因。')
    if not clips:
        st.info('没有预切片段，可从完整转写选择原声。')
    for clip in clips:
        lo,hi=map(int,clip.stem.split('-'))
        start,end=rows[lo]['start'],rows[hi]['end']
        if _group.get()=='validation':
            import wave
            with wave.open(str(clip)) as wav:
                start=offset
                end=offset=offset+wav.getnframes()/wav.getframerate()
        st.markdown(f"**段 {lo}–{hi}**　{start:.2f}–{end:.2f} 秒")
        st.audio(clip.read_bytes(),format='audio/wav')
        with st.expander(f'段 {lo}–{hi} 原话及前后两段'):
            for n,r in rows.items():
                if lo-2<=n<=hi+2:
                    st.text(f"{n} · {r['start']:.2f}s · 声源 {r['speaker_id']}　{r['text']}")
    with st.expander('完整转写与补听'):
        st.dataframe([{'段号':n,'声源':r['speaker_id'],'开始秒':r['start'],'结束秒':r['end'],'转写':r['text']}
                      for n,r in rows.items()],hide_index=True)
        n=st.selectbox('补听段号（含前后两段）',list(rows),index=None,key=f'listen{i}')
        if n is not None:
            from recordings import audio_files,audio_id
            from result_view import audio_excerpt
            try:
                path=audio_files()[i-1]
                if audio_id(path)!=dataset()[i]:
                    raise ValueError
                nearby=[r for j,r in rows.items() if n-2<=j<=n+2]
                st.audio(audio_excerpt(path,nearby[0]['start'],nearby[-1]['end']),format='audio/wav')
            except Exception:
                st.warning('原录音不可读或与清单不符，未播放。')


def editor(i,r,rows):
    st.subheader(f'人工判断 · 录音 {i}')
    rev=r.get('revision',0)
    def pick(label,options,current):
        keys=list(options)
        return st.selectbox(label,keys,index=keys.index(current) if current in keys else None,
                            format_func=options.get,placeholder='请选择')
    def evidence(label,kind):
        return st.multiselect(label,list(rows),default=r.get('selected',{}).get(kind,[]),
                              format_func=lambda n:f"{n} · {rows[n]['start']:.1f}s　{rows[n]['text'][:27]}")
    with st.form(f'label-{i}-{rev}'):
        reviewer=st.text_input('核对人（姓名或代号）',r.get('reviewer',st.session_state.get('last_reviewer',''))).strip()
        status=pick('企业状态',STATUS,r.get('company_status'))
        spoken=st.text_input('通话中的原始称呼',r.get('spoken','')).strip()
        corrected=st.text_input('回听纠正的名称（仅需纠字时填）',r.get('corrected','')).strip()
        a,b=st.columns(2)
        area=a.text_input('地区',r.get('area',''))
        industry=b.text_input('行业',r.get('industry',''))
        relation=st.text_input('主体关系及歧义',r.get('relation',''),placeholder='门店、加盟品牌、旧主体等')
        legal=st.text_input('已核实的法定全称',r.get('legal_name','')).strip()
        source=st.text_input('独立核实来源或链接',r.get('source','')).strip()
        company=evidence('企业证据段号（可多选）','company')
        st.markdown('**购买兴趣与风险**')
        cols=st.columns(2)
        signals={}
        for j,(k,options) in enumerate(SIGNALS.items()):
            choices=['未知',*options]
            signals[k]=cols[j%2].selectbox(k,choices,index=choices.index(r.get('signals',{}).get(k,'未知')))
        st.caption('高 · 有明确需求、实质推进及购买承诺或紧迫证据。中 · 正在评估。低 · 泛问或明确拒绝。音频不足可选无法判断，并注明原因。')
        intent=pick('综合意向',LEVEL,r.get('intent'))
        intent_ids=evidence('意向证据段号（含必要前问）','intent')
        risk=st.text_input('风险（没有可留空）','；'.join(r.get('risks',[])))
        risk_ids=evidence('风险证据段号','risk')
        notes=st.text_area('判断理由、时间、金额或转写修正',r.get('notes',''))
        st.caption(f'当前录音 {i} · '+('已确认，未修改可直接进入下一条' if r.get('human_confirmed') else '待确认'))
        a,b=st.columns(2)
        draft=a.form_submit_button('保存草稿')
        confirm=b.form_submit_button('确认并进入下一条',type='primary')
    if draft or confirm:
        value=dict(reviewer=reviewer,company_status=status,spoken=spoken,corrected=corrected,
                   area=area,industry=industry,relation=relation,legal_name=legal,source=source,
                   signals=signals,intent=intent,risks=[v.strip() for v in re.split('[；;]',risk) if v.strip()],
                   notes=notes,selected=dict(company=company,intent=intent_ids,risk=risk_ids))
        try:
            save(i,value,confirm,rev)
        except (ValueError,OSError) as exc:
            st.error(str(exc))
            return
        st.session_state.last_reviewer=reviewer
        st.session_state.label_msg=f'录音 {i} 已'+('确认' if confirm else '保存草稿')
        if confirm:
            ids=list(dataset())
            j=ids.index(i)+1
            target=next((k for k in ids[j:]+ids[:j-1] if not latest(k).get('human_confirmed')),None)
            if target is None:
                st.session_state.label_msg+='，本组已全部完成。'
            else:
                st.session_state.label_msg+=f'，已切换到录音 {target}。'
                st.session_state.label_current=target
                # A fresh selector cannot inherit the previous browser widget's selection.
                st.session_state.label_generation=st.session_state.get('label_generation',0)+1
        st.rerun()


def render(group='dev'):
    token=_group.set(group)
    try:
        _page('验证集' if group=='validation' else '开发集')
    finally:
        _group.reset(token)


def _page(title_prefix):
    st.header(title_prefix+'标注')
    if not (ev.OUT/'manifest.json').exists():
        st.info('此环境没有本地开发集，标注页不会自动上传或转写。')
        return
    try:
        if title_prefix=='验证集' and not all((folder(i)/'segments.json').exists() for i in dataset()):
            st.info('本地没有完整验证缓存，不会发起转写。')
            return
        labels={i:latest(i) for i in dataset()}
        done=sum(bool(r.get('human_confirmed')) for r in labels.values())
        if not labels:
            st.info('没有开发集录音。')
            return
        st.progress(done/len(labels),text=f'已确认 {done} / {len(labels)} 条')
        if 'label_msg' in st.session_state:
            st.success(st.session_state.pop('label_msg'))
        st.caption('先回听再标注。切换录音、补听或离开前请保存草稿。已确认记录重新存为草稿时，暂停计入对照，旧版本保留。')
        if title_prefix=='验证集' and done<len(labels):
            st.info('本组全部确认后开放对照。请独立判断，原声不清可选无法判断。')
        elif done and st.checkbox('查看已确认记录的模型对照与差异统计',key='report-'+title_prefix):
            report(labels)
            return
        def title(k):
            status='已确认' if labels[k].get('human_confirmed') else '草稿' if labels[k] else '待标注'
            return f'录音 {k} · {status}'
        ids=list(labels)
        current=st.session_state.get('label_current')
        if current not in labels:
            current=next((k for k in ids if not labels[k].get('human_confirmed')),ids[0])
        selector=f"{title_prefix}-select-{st.session_state.get('label_generation',0)}"
        def selected():
            st.session_state.label_current=st.session_state[selector]
        i=st.selectbox(title_prefix+'录音',ids,index=ids.index(current),format_func=title,
                       key=selector,on_change=selected)
        st.session_state.label_current=i
        rows={s['segment_id']:s for s in ev.read(folder(i)/'segments.json')}
        left,right=st.columns(2)
        with left:
            listen(i,rows)
        with right:
            editor(i,labels[i],rows)
            if labels[i]:
                with st.expander('人工标注历史'):
                    for f in reversed(history(i)):
                        st.json(ev.read(f),expanded=False)
    except (OSError,KeyError,ValueError) as exc:
        st.error(f'开发集文件缺失或校验失败，未继续读取。{exc}')
