import csv
import hashlib
import os
from pathlib import Path
import io
import json
from datetime import datetime, timedelta, timezone
import streamlit as st
from agent import analyze
from domestic_lookup import panel as domestic_panel
from audio_page import render_audio_page
from connection_panel import connection_panel
from examples import EXAMPLES
from models import SQLLead, FIELDS
from result_view import summary,score_table,replay,LEVEL,show_review_reasons
from web_candidates import panel as web_panel,context_from_lead
from storage import init, save, list_leads, update_lead, confirm_batch, logs, candidates, add_candidate, verify_company, matching_leads, DuplicateLead, input_hash


def record_label(row):
    result = json.loads(row['current_json'])
    created = (datetime.fromisoformat(row['created_at']) + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
    mode = '固定示例' if row['mode'] == 'example' else '模型 API'
    verified = '企业主体未核实' if row['company_verification_status']=='unverified' else '企业主体已核实'
    return f"#{row['id']} · {result['company_name'] or '未知企业'} · {result['intent_level']} · {created} 北京时间 · {mode} · {verified}"


def show_candidates(rows,default_retrieval=''):
    if not rows:
        st.info('此范围内没有匹配的名称。')
        return
    st.dataframe([{'候选全称':r['legal_name'],'主体类别':r.get('entity_type','待核对'),
                   '候选来源':r.get('source_kind','历史资料'),'资料取得方式':r.get('retrieval_mode') or
                   (default_retrieval if r.get('retrieved_at') else '本地材料或未记录'),
                   '来源地区':r.get('area',''),
                   '来源行业':r.get('industry',''),'匹配依据':r.get('basis',''),
                   '公开资料':r['source'] if r['source'].startswith(('https://','http://')) else None,
                   '核实材料':'' if r['source'].startswith(('https://','http://')) else r['source'],
                   '来源取得时间 UTC':datetime.fromtimestamp(r['retrieved_at'],timezone.utc).isoformat() if r.get('retrieved_at') else '未记录'}
                  for r in rows],hide_index=True,column_config={'公开资料':st.column_config.LinkColumn(display_text='查看来源')})
    with st.expander('候选原始资料'):
        st.json(rows,expanded=False)


def show_lookup(meta):
    lookup=meta.get('szse_lookup',{})
    scope=meta.get('company_search_scope','')
    if lookup.get('attempted_at'):
        st.caption('本次深市查询时间 UTC　'+lookup['attempted_at'])
    failed=lookup.get('status')=='failed' or (not lookup and '深市检索失败' in scope)
    if failed:
        st.warning(lookup.get('message') or '该次深市联网查询失败；显示该次保存的已有来源。')
    st.caption(scope)
    return '历史缓存' if failed else '历史记录未区分'


def company_panel(row):
    if row['company_verification_status'] == 'verified':
        st.success(f"企业主体已核实 · {row['verified_legal_name']}")
        st.text(f"核实来源：{row['verification_source']}")
        return
    st.warning('企业主体未核实')
    with st.expander('核实企业主体'):
        with st.form(f"verify-{row['id']}"):
            legal_name = st.text_input('企业法定名称')
            source = st.text_input('核实来源')
            checked = st.checkbox('我已根据上述来源核实该企业主体')
            submitted = st.form_submit_button('确认企业核实',help='有原始称呼和地区时同步保存别名映射。')
        if submitted:
            try:
                verify_company(row['id'],legal_name,source,human_confirmed=checked)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

offline=os.environ.get('SDR_DEMO_ONLY')=='1'
st.set_page_config(page_title='AI SDR Agent',layout='wide',initial_sidebar_state='expanded')
if offline:
    import storage,enterprise
    storage.DB=Path(__file__).with_name('demo.sqlite3')
    enterprise.DIRECTORY=Path(__file__).with_name('demo-unused.csv')
    init()
    enterprise.save_external(json.loads(Path(__file__).with_name('demo_public.json').read_text('utf8')))
    st.sidebar.caption('离线演示 · 人工构造通话')
    st.sidebar.info('① 分析通话　② 人工审核　③ 导出')
st.title('AI SDR Agent')
page = st.sidebar.radio('页面',['分析通话','人工审核','导出'] if offline else ['分析通话','真实录音','人工审核','企业候选','导出','开发集标注','验证集标注'],
                        index=1 if not offline and 'recording' in st.query_params else 0)
if page in ('开发集标注','验证集标注'):
    from dev_labels import render
    render('validation' if page=='验证集标注' else 'dev')
    st.stop()
init()

if page == '分析通话':
    mode = '示例演示' if offline else st.radio('分析方式',['示例演示（人工构造，非模型分析）','真实模型 API'])
    if offline:
        st.caption('本地评分与证据校验 · 企业资料来自公开快照 · 未调用大模型或实时工商查询')
    demo = mode.startswith('示例')
    connected = demo or connection_panel()
    selected = st.selectbox('示例案例',range(len(EXAMPLES)),format_func=lambda i:EXAMPLES[i]['name']) if demo else None
    if demo:
        digest = hashlib.sha256(EXAMPLES[selected]['transcript'].encode()).hexdigest()[:16]
        sample = Path(__file__).resolve().parent / 'demo_audio' / f'{digest}.wav'
        if sample.is_file():
            st.caption('示例音频 · 根据下方人工构造的转写合成，仅供试听。分析使用预设标注，未现场转写。')
            st.audio(sample.read_bytes(), format='audio/wav')
    public_lookup = not offline and (not demo or EXAMPLES[selected]['name'].startswith(('公开企业还原','简称还原','同音错字'))) and st.checkbox('同时查询深市上市企业公开资料（免费，仅向深交所发送证券代码）')
    transcript = st.text_area('销售通话转写文本',value=EXAMPLES[selected]['transcript'] if demo else '',height=220,disabled=demo,key=f'transcript-{selected}',placeholder='每行一位发言人，使用“客户：”或“销售：”开头')
    if demo:
        transcript = EXAMPLES[selected]['transcript']
        st.warning('固定示例使用只读原文和预设的人工标注，不调用模型。'+('' if offline else '要编辑文本并提交给模型，请选择「真实模型 API」。'))
    independent=not demo and st.checkbox('独立复核意向与企业候选（额外一次文本调用）',
        help='再次发送通话文本和最多六条候选资料，包括企业名称、行业与地址。交叉验证通过时可上调一级并转人工，不改变企业核实状态。')
    mode_key = 'example' if demo else 'model'
    matches = matching_leads(transcript,mode_key) if transcript.strip() else []
    if matches:
        st.warning('已有相同记录')
        matched = st.selectbox('相同内容的历史记录',matches,format_func=record_label)
        if st.button('查看已有记录'):
            st.text(matched['transcript'])
            st.session_state['visible_analysis']=(mode_key,input_hash(transcript),matched['id'])
        submit = st.button('重新分析并另存为新记录',key=f"repeat-{mode_key}-{input_hash(transcript)}",disabled=not connected,
                           help='固定示例将复用人工标注并重新运行本地规则。' if demo else '将重新调用模型。')
    else:
        submit = st.button('运行固定示例并保存' if demo else '分析并保存',type='primary',disabled=not connected)
    if submit and connected:
        try:
            lead,meta = analyze(transcript,EXAMPLES[selected]['data'] if demo else None,public_lookup=public_lookup,independent=independent)
            lead_id = save(transcript,mode_key,lead,meta,reanalyze=bool(matches))
            st.success(f'已保存记录 #{lead_id}；模式：{meta["notice"]}')
            st.session_state['visible_analysis']=(mode_key,input_hash(transcript),lead_id)
        except DuplicateLead:
            st.rerun()
        except Exception as exc:
            st.error(str(exc) if type(exc) is ValueError else f'分析失败（{type(exc).__name__}）。请检查模型配置和返回格式，详见 README。')
    visible=st.session_state.get('visible_analysis')
    if visible and visible[:2]==(mode_key,input_hash(transcript)):
        row=next((r for r in matching_leads(transcript,mode_key) if r['id']==visible[2]),None)
        if row:
            from storage import effective,version_history
            family,_=version_history(row['id'])
            current_row=effective(family)
            if current_row['id']!=row['id']:
                st.caption(f"所选为历史 #{row['id']}，以下展示同一线索的当前有效结果 #{current_row['id']}。")
                row=current_row
            lead,meta=json.loads(row['current_json']),json.loads(row['metadata_json'])
            st.subheader(f"线索 #{row['id']}")
            summary(lead,meta,row['review_status'],row['company_verification_status'])
            if row['mode']=='model':
                domestic_panel(meta.get('company_queries',[]),lead['area'],lead['industry'],f"analysis-{row['id']}")
            show_review_reasons(meta)
            retrieval=show_lookup(meta)
            if meta['candidates']:
                show_candidates(meta['candidates'],retrieval)
            with st.expander('完整 SQL 与分析元数据'):
                st.json(lead)
                st.json(meta,expanded=False)

elif page == '真实录音':
    render_audio_page(record_label)

elif page == '人工审核':
    queue = st.radio('审核列表',['待审核','已审核','无需人工处理'],horizontal=True)
    pending = queue == '待审核'
    only_unverified = queue=='已审核' and st.checkbox('只看未核实企业')
    rows = list_leads(review_status='reviewed' if queue=='已审核' else 'pending',
                      company_verification_status='unverified' if only_unverified else None)
    if queue!='已审核':
        rows=[r for r in rows if json.loads(r['current_json'])['need_human_review']==pending]
    st.caption(f'{queue} · {len(rows)} 条')
    if not rows:
        st.info('此筛选范围内暂无记录。')
    if pending and rows:
        labels = {r['id']:record_label(r) for r in rows}
        ids = st.multiselect('选择待批量处理的记录',list(labels),format_func=labels.get)
        batch_reason = st.text_input('批量确认原因')
        if st.button('批量确认已选记录'):
            try:
                confirm_batch(ids,batch_reason)
                st.success(f'已确认 {len(ids)} 条')
                st.rerun()
            except Exception as exc: st.error(str(exc))
        with st.expander('批量订正意向'):
            from storage import correct_batch
            level=st.selectbox('统一订正为',['high','medium','low'],index=None)
            reason=st.text_input('批量订正原因')
            if st.button('保存已选记录的意向订正',disabled=not ids or not level or not reason.strip()):
                try:
                    correct_batch(ids,level,reason,{r['id']:r['current_json'] for r in rows})
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
    if rows:
        row = st.selectbox('查看记录',rows,format_func=record_label)
        current = json.loads(row['current_json'])
        meta = json.loads(row['metadata_json'])
        if (row['mode']=='model' and row['review_status']=='pending'
                and row['company_verification_status']=='unverified' and meta.get('recording')
                and meta.get('model_extraction') and not meta.get('independent')
                and not meta.get('listening_review') and not meta.get('company_identity',{}).get('human_evidence')):
            from update_analyses import replay as offline_replay, VERSION as extraction_version
            if meta.get('extraction_version')!=extraction_version:
                with st.expander('旧版结果 · 使用原模型响应本地复查'):
                    st.caption('不上传、不计费。仅重跑本地校验，不含新提示词或独立模型复核。')
                    if st.checkbox('预览变化',key=f"preview-{row['id']}"):
                        try:
                            preview=offline_replay(dict(row))
                            if isinstance(preview,str):
                                st.info(preview)
                            else:
                                st.table([{'字段':k,'原值':str(v),'复查值':str(preview['new'][k])}
                                          for k,v in current.items() if v!=preview['new'][k]])
                                st.text('复查查询词　'+' / '.join(preview['metadata'].get('company_queries',[])))
                                show_review_reasons(preview['metadata'])
                                if st.button('保存为当前线索的关联版本',key=f"local-replay-{row['id']}"):
                                    offline_replay(dict(row),apply=True)
                                    st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
        if meta.get('recording') and not offline:
            from result_view import recording_context
            from recordings import audio_files
            from audio_page import file_digest
            digest=meta['recording']['sha256']
            index=next((i for i,p in enumerate(audio_files(),1) if file_digest(p,p.stat().st_size,p.stat().st_mtime_ns)==digest),None)
            st.subheader(f"业务线索 #{row['id']} · "+(f"录音 {index}" if index else '原文件未找到'))
            recording_context(digest,meta)
        company_panel(row)
        st.caption(meta['notice'])
        summary(current,meta,row['review_status'],row['company_verification_status'])
        if row['mode']=='model':
            domestic_panel(meta.get('company_queries',[]),current['area'],current['industry'],f"review-{row['id']}")
        if not offline:
            web_panel(*context_from_lead(current,meta),widget=f"lead-web-{row['id']}")
        from storage import connect
        with connect() as conn:
            linked=conn.execute('SELECT * FROM score_assessments WHERE lead_id=? ORDER BY id DESC',(row['id'],)).fetchall()
        for item in linked:
            assessment=json.loads(item['result_json'])
            st.subheader(f"回听证据关联重评 · {item['version']} · {LEVEL[assessment['intent_level']]}")
            st.text(assessment['intent_reason'])
            st.caption(assessment['scope']+' 当前 SQL 和导出仍采用已保存的审核版本。')
            with st.expander('关联重评的评分与时间戳'):
                score_table(assessment['scorecard'])
        replay(meta,row['id'])
        if meta.get('listening_review'):
            st.subheader('人工回听核对')
            for note in meta['listening_review']:
                st.write(note['label'] + ' · ' + note['finding'])
                for item in note.get('context',[]) + [note['evidence']]:
                    span = item['spans'][0]
                    st.text(f"{span['start']:.2f}–{span['end']:.2f} 秒　{item['quote']}")
        if 'review_reasons' in meta:
            show_review_reasons(meta)
        retrieval=''
        if 'company_search_scope' in meta:
            retrieval=show_lookup(meta)
            with st.expander('规模口径与审核元数据'):
                st.json({'规模口径（仅列有证据项）':meta['quantities'],'待核对规模原话':meta.get('unresolved_scale',{}),'意向判断类型':meta['intent_basis']},expanded=False)
        if 'recording' in meta:
            revision = meta['recording']['revision']
            st.caption(f"录音 {meta['recording']['sha256'][:12]} · "+(f"人工修订 v{revision}" if revision else '机器角色草稿，未经人工校对'))
            if meta.get('listening_review'):
                origin = meta.get('before_listening_review',{}).get('recording',meta['recording'])
                st.caption(f"{origin['engine']} · 模型分析输入 v{origin['revision']} · 回听修订 v{revision}。在「真实录音」可按声源编辑合并工作稿。")
            if meta.get('segments'):
                with st.expander('分段时间与角色初判（原录音秒数）'):
                    st.table([{'开始':s['start'],'结束':s['end'],'speaker_id':s['speaker_id'],'角色':s['role_draft'],
                               '角色依据':s.get('source','机器初判，待核对'),'原文':s['text']} for s in meta['segments']])
        if meta.get('listening_review'):
            from storage import connect
            with connect() as conn:
                corrected = conn.execute('SELECT transcript FROM transcript_revisions WHERE digest=? AND revision=?',
                                         (meta['recording']['transcript_key'],meta['recording']['revision'])).fetchone()
            if corrected:
                st.text_area('回听修订稿（仅已核对片段标注角色）',corrected['transcript'],height=180,disabled=True)
        st.text_area('通话原文',row['transcript'],height=180,disabled=True)
        st.text(f"原始称呼：{meta['company_raw'] or '未知'}　品牌：{meta['brand_name'] or '未知'}　候选法定名称：{meta['legal_name'] or '待核实'}")
        if meta['candidates']:
            show_candidates(meta['candidates'],retrieval)
        if meta.get('company_relation_evidence'):
            st.json({'客户原话中的经营关系线索':meta['company_relation_evidence']})
        st.caption(f"当前有效结果 #{row['id']} · 导出采用上方 SQL · "+meta.get('extraction_version','历史抽取版本'))
        with st.expander('历史版本、首次保存快照与审核日志'):
            from storage import version_history
            family,versions=version_history(row['id'])
            for entry in family:
                st.write(f"#{entry['id']} 首次保存快照 · {entry['created_at']} UTC")
                st.json(json.loads(entry['original_json']),expanded=False)
                st.json(logs(entry['id']),expanded=False)
            for version in versions:
                st.write(f"#{version['lead_id']} 版本变更 · {version['created_at']} UTC")
                st.json(json.loads(version['details']),expanded=False)
                st.json({'更新前':json.loads(version['previous_sql']),'更新后':json.loads(version['new_sql'])},expanded=False)
    if rows and pending:
        with st.form(f'review-{row["id"]}'):
            company = st.text_input('企业名称',current['company_name'],disabled=row['company_verification_status']=='verified')
            intent = st.selectbox('意向等级',['high','medium','low'],index=['high','medium','low'].index(current['intent_level']))
            reason = st.text_input('修改或确认原因')
            col1,col2 = st.columns(2)
            edit = col1.form_submit_button('保存修改')
            confirm = col2.form_submit_button('保存并确认')
        if edit or confirm:
            try:
                revised = SQLLead.model_validate({**current,'company_name':company,'intent_level':intent,'need_human_review':not confirm}).model_dump()
                if intent != current['intent_level']:
                    revised['intent_reason'] = '人工复核：' + reason.strip()
                update_lead(row['id'],revised,reason,confirm)
                st.success('审核已保存')
                st.rerun()
            except Exception as exc: st.error(str(exc))

elif page == '企业候选':
    from registry import DOMESTIC_SCOPE,domestic_candidates
    from enterprise import directory_candidates,external_candidates,rank_results,refresh_index,lookup_szse,network_issue
    st.caption(DOMESTIC_SCOPE+' GLEIF 仅覆盖有 LEI 的实体。')
    st.markdown('中小门店请以营业执照上的名称或统一社会信用代码，在[国家企业信用信息公示系统](https://www.gsxt.gov.cn/)人工核对登记主体。')
    alias = st.text_input('原始称呼')
    area = st.text_input('地区（核实别名必填）')
    industry = st.text_input('行业')
    web_panel([alias] if alias else [],area,industry,'',widget='company-web')
    if st.button('刷新免费公开简称索引'):
        try:
            st.success(f'已从巨潮资讯读取 {refresh_index()} 个深市 A 股简称。')
        except Exception as exc:
            st.error(f'索引刷新失败：{network_issue(exc)}。保留原缓存。')
    if st.button('免费检索深市上市主体',disabled=len(alias.strip())<2):
        fetched,lookup=lookup_szse(alias)
        st.caption('本次深市查询时间 UTC　'+lookup['attempted_at'])
        if lookup['status']=='failed':
            st.warning(lookup['message'])
            show_candidates(external_candidates([alias],area,industry,public_only=True),'历史缓存')
        else:
            st.info(lookup['message'])
            show_candidates(rank_results(fetched,[alias],area,industry),'本次联网')
    hints=domestic_candidates(alias,area=area,industry=industry)
    suggestions=[alias]+[r['alias'] for r in candidates(alias,area,industry)]+[r['legal_name'] for r in hints]
    if alias.strip() and area.strip():
        suggestions.append(area.strip()+alias.strip())
    domestic_panel(suggestions,area,industry,'directory')
    if st.button('以此称呼查 GLEIF 公开登记库',help='只向 GLEIF 发送输入的名称。覆盖已分配 LEI 的机构，候选需人工核实。'):
        from registry import lookup
        try:
            public = lookup(alias,area)
            if public:
                show_candidates([dict(r,source_kind='外部检索 · GLEIF',entity_type='LEI 登记主体') for r in public])
            else:
                st.info('返回范围内没有名称匹配的登记候选。请保留原称呼，或核对营业执照。')
        except Exception as exc:
            st.error(f'登记库查询未完成（{type(exc).__name__}）。')
    if st.button('查询候选'):
        directory,scope=directory_candidates([alias],area,industry)
        st.caption(scope)
        local=candidates(alias,area,industry)+hints+external_candidates([alias],area,industry)+directory
        if local:
            st.caption('本地来源比较 · 外部资料使用此前查询时保存的快照')
            show_candidates(local,'历史缓存')
        else:
            st.info('当前缓存及别名没有匹配候选，保留原称呼待核实。')
    with st.expander('录入有来源的企业候选'):
        legal = st.text_input('核实的企业法定名称')
        source = st.text_input('来源（如人工核对营业执照）')
        checked = st.checkbox('我已根据上述来源核实该企业主体')
        if st.button('保存候选'):
            try:
                add_candidate(alias,area,industry,legal,source,human_confirmed=checked)
                st.success('已保存；查询结果展示来源、地区、行业与匹配依据（别名+地区）')
            except Exception as exc: st.error(str(exc))

else:
    scope = st.selectbox('导出范围',['全部','已审核'])
    rows = list_leads(review_status='reviewed' if scope=='已审核' else None)
    st.caption(f'将导出 {len(rows)} 条线索的当前 SQL 及管理状态。')
    if not rows:
        st.info('所选范围暂无记录。可先运行一个分析案例，或调整导出范围。')
    management = ['id','mode','review_status','company_verification_status','verified_legal_name','verification_source']
    records = [{**json.loads(r['current_json']),**{k:r[k] for k in management}} for r in rows]
    for record, row in zip(records,rows):
        meta=json.loads(row['metadata_json'])
        codes={c['security_code'] for c in meta.get('candidates',[]) if c.get('security_code')
               and c.get('legal_name')==record['company_name']==meta.get('legal_name')}
        if len(codes)==1:
            record['security_code']=codes.pop()
        origin = meta.get('recording')
        if origin:
            record.update(audio_sha256=origin['sha256'],transcript_revision=origin['revision'])
    if any('audio_sha256' in record for record in records):
        management += ['audio_sha256','transcript_revision']
    if any('security_code' in record for record in records):
        management.append('security_code')
    st.download_button('下载 JSON',json.dumps(records,ensure_ascii=False,indent=2),'leads.json','application/json')
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer,fieldnames=[*management,*FIELDS])
    writer.writeheader(); writer.writerows(records)
    st.download_button('下载 CSV（UTF-8 BOM）',buffer.getvalue().encode('utf-8-sig'),'leads.csv','text/csv')
    from excel_export import workbook_bytes
    from openpyxl.utils.exceptions import IllegalCharacterError
    try:
        workbook=workbook_bytes(records,[*management,*FIELDS])
    except (ValueError,IllegalCharacterError):
        st.warning('有字段超出 XLSX 单元格长度限制或含不支持的控制字符，请使用 JSON 或 CSV 保留原值。')
    else:
        st.download_button('下载 Excel（XLSX）',workbook,'leads.xlsx',
                           'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
