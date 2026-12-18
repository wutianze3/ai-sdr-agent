import json
from copy import deepcopy
import streamlit as st

import recordings
import role_drafts
from sense_asr import VERSION, DISPLAY_NAME
from agent import analyze, customer_quotes
from connection_panel import connection_panel
from storage import DuplicateLead, matching_leads, save


@st.cache_data(show_spinner=False)
def file_digest(path, size, mtime):
    return recordings.audio_id(path)


@st.cache_data(show_spinner=False)
def audio_duration(path,size,mtime):
    import miniaudio
    return miniaudio.get_file_info(str(path)).duration


def cloud_controls(path,digest):
    from cloud_sample import RATES,cloud_config
    try:
        stat=path.stat()
        seconds=audio_duration(path,stat.st_size,stat.st_mtime_ns)
        status=recordings.cloud_status(digest)
    except Exception:
        st.error('无法读取录音时长或本地任务状态，请检查文件后刷新。')
        return
    if status=='cached':
        try:
            recordings.transcribe_cloud(path,digest,seconds,cache_only=True)
            st.rerun()
        except Exception as exc:
            st.error(f'已下载的本地原稿未能载入（{type(exc).__name__}），请核对缓存文件。')
        return
    st.info({'new':'尚未转写','submitted':'已有云端任务，可继续查询同一个任务。',
             'downloaded':'云端结果已下载，可恢复原稿并检查临时文件清理状态。',
             'unknown':'上次请求结果不确定，请在百炼核对任务及文件。已阻止重复提交。',
             'failed':'上次任务失败，重试会重新提交并可能产生费用。',
             'cleanup':'上次任务失败，可继续清理临时文件。'}[status])
    rate=RATES['fun-asr']
    st.caption(f'北京 fun-asr · {seconds:.3f} 秒 × ¥{rate}/秒 ≈ ¥{seconds*rate:.4f}。'
               '估算未扣免费额度，实际以账单为准。仅提交所选录音，使用私有临时文件，完成后删除。')
    ready=status!='unknown'
    if status!='downloaded':
        try:
            cloud_config()
        except ValueError as exc:
            st.warning(str(exc))
            ready=False
    label={'submitted':'继续查询云端任务','downloaded':'恢复已下载的转写','failed':'重试云端转写',
           'cleanup':'清理临时文件'}.get(status,'云端转写')
    if st.button(label,key=f'cloud-{digest}-{status}',disabled=not ready,type='primary'):
        try:
            with st.spinner('正在处理所选录音的 fun-asr 任务'):
                recordings.transcribe_cloud(path,digest,seconds,retry_failed=status=='failed')
            st.rerun()
        except Exception as exc:
            st.error(str(exc) if type(exc) in (ValueError,RuntimeError) else
                     f'云端操作未完成（{type(exc).__name__}）。请刷新查看已保存的任务状态。')


def role_editor(key, version, rows, latest):
    state_key = f'role-buffer-{key}-{version}'
    if state_key not in st.session_state:
        st.session_state[state_key] = (0, deepcopy(rows))
    serial, buffer = st.session_state[state_key]
    if any('segment_id' not in r for r in buffer):
        buffer=role_drafts.bind_saved(buffer,rows)
        serial+=1
        st.session_state[state_key]=(serial,buffer)
    checked = sum(r['source']=='人工已核对' for r in buffer)
    st.caption(f'工作稿 · {len(buffer)} 段 · 人工已核对 {checked} 段 · 待核对 {len(buffer)-checked} 段')
    with st.form(f'edit-roles-{key}-{version}'):
        edited = st.data_editor([dict(r, checked=r['source']=='人工已核对') for r in buffer],
            key=f'{state_key}-{serial}', hide_index=True, disabled=['segment_id','start','end','speaker_id','source','basis','basis_quote'],
            column_config={'segment_id':'原始段号','start':'起始秒','end':'结束秒','speaker_id':'ASR speaker_id','source':'角色来源','basis':'初判依据','basis_quote':'本段引文',
                           'role':st.column_config.SelectboxColumn('角色',options=role_drafts.ROLES,required=True),
                           'text':st.column_config.TextColumn('转写',required=True),'checked':'已回听并确认该段角色'},
            column_order=['segment_id','start','end','speaker_id','role','source','text','basis_quote','basis','checked'])
        st.caption('可逐段编辑，也可按声源批量调整。批量调整跳过已核对段，其余角色保留待核对状态。')
        ids = sorted({r['speaker_id'] for r in rows if r['speaker_id'] is not None and r.get('call_membership')!='suspected_background'})
        mapping = {}
        for speaker in ids:
            value = st.selectbox(f'speaker_id {speaker} 的角色映射',['保留逐段判断',*role_drafts.ROLES],
                                 key=f'map-{key}-{version}-{speaker}')
            if value != '保留逐段判断':
                mapping[speaker] = value
        apply = st.form_submit_button('应用角色映射到工作稿')
        save_version = st.form_submit_button('保存修订版本',disabled=version!=latest)
    if not (apply or save_version):
        return
    result = deepcopy(buffer)
    edits={r['segment_id']:r for r in edited}
    for dest in result:
        if dest.get('call_membership')=='suspected_background':
            continue
        edit=edits[dest['segment_id']]
        changed = (dest['role'],dest['text']) != (edit['role'],edit['text'])
        was_checked = dest['source']=='人工已核对'
        if changed or was_checked != edit['checked']:
            dest.update(role=edit['role'],text=edit['text'] or '',source='人工编辑，待核对')
            if changed:
                role_drafts.clear_basis(dest)
            if edit['checked'] and not (changed and was_checked):
                dest['source']='人工已核对'
    if apply:
        role_drafts.apply_mapping(result, mapping)
    if save_version:
        try:
            role_drafts.save_roles(key, version, result)
        except ValueError as exc:
            st.error(str(exc))
            return
        st.session_state.pop(state_key,None)
    else:
        st.session_state[state_key] = (serial+1,result)
    st.rerun()


def render_audio_page(record_label):
    recordings.init_audio()
    paths = recordings.audio_files()
    if not paths:
        st.info('未发现支持的录音，请在 .env 设置 AUDIO_DIR 并重启。')
        return
    def digest_of(p):
        stat = p.stat()
        return file_digest(p,stat.st_size,stat.st_mtime_ns)
    full = recordings.full_call_digests()
    default = next((i for i,p in enumerate(paths) if digest_of(p) in full),0) if full else 0
    requested=st.query_params.get('recording','')
    if requested in {str(i) for i in range(1,len(paths)+1)}:
        default=int(requested)-1
    st.caption('选择原录音 → 查看或生成转写 → 核对角色工作稿 → 查看历史结果或提交文本模型')
    path = st.selectbox('本地录音',paths,index=default,format_func=lambda p:f'录音 {paths.index(p)+1} · {p.name}')
    digest = digest_of(path)
    from evaluation import locked
    if locked(digest):
        st.warning('最终盲测样本已封存。常规页面不提供试听、转写及分析。')
        return
    st.caption(f'录音编号 {digest[:12]}')
    mime = {'.mp3':'audio/mpeg','.wav':'audio/wav','.ogg':'audio/ogg','.flac':'audio/flac'}
    st.audio(str(path),format=mime[path.suffix.lower()])
    from result_view import recording_context
    recording_context(digest)
    comparison = recordings.ROOT/'private_asr'/digest[:12]
    if (comparison/'ab.wav').is_file() and (comparison/'comparison.md').is_file():
        with st.expander('试听同一片段 · 新旧转写对照'):
            st.audio(str(comparison/'ab.wav'),format='audio/wav')
            if (comparison/'aligned.json').is_file():
                st.table(json.loads((comparison/'aligned.json').read_text(encoding='utf-8')))
            else:
                st.text((comparison/'comparison.md').read_text(encoding='utf-8'))
    sample='fun-asr 小样 00:40–02:20'
    cloud_profiles=[recordings.FUN_ASR]+([sample] if recordings.runs(digest,sample) else [])
    profile = st.selectbox('转写来源',cloud_profiles+['vosk',VERSION],key=f'profile-{digest}',
                           format_func=lambda p:'本地备用 · Vosk' if p=='vosk' else '本地备用 · '+DISPLAY_NAME if p==VERSION else p)
    history = recordings.runs(digest,profile)
    row = st.selectbox('ASR 底稿',history,key=f'run-{digest}-{profile}',format_func=lambda r:f"{DISPLAY_NAME if r['engine']==VERSION else r['engine']} · {r['created_at']} UTC · {r['digest'].split(':')[-1][:12]}") if history else None
    if profile==recordings.FUN_ASR and not row:
        cloud_controls(path,digest)
        return
    repeat = profile not in cloud_profiles and row is not None and st.button('重新转写',key=f'repeat-{digest}-{profile}',help='用所选本地引擎生成新版本，旧稿和修订保留。')
    if not row or repeat:
        if not repeat and not st.button('在本机转写录音',key=f'local-{digest}-{profile}'):
            return
        try:
            with st.spinner('正在本机识别语音'):
                row = recordings.transcribe(path,profile,force=repeat)
                st.rerun()
        except Exception as exc:
            st.error(str(exc) if type(exc) is ValueError else f'本地转写失败（{type(exc).__name__}），请检查文件编码、依赖及中文模型目录。')
            return
    st.caption(f"已缓存原稿 · {DISPLAY_NAME if row['engine']==VERSION else row['engine']} · {row['duration']:.1f} 秒")
    with st.expander('查看原始识别分段'):
        for segment in json.loads(row['segments']):
            words = segment.get('result',[])
            time = f"{words[0]['start']:.1f}–{words[-1]['end']:.1f} 秒" if words else f"{segment.get('start',0):.1f}–{segment.get('end',0):.1f} 秒"
            if segment.get('review'):
                time += ' · '+segment['review']
            if segment.get('speaker_id') is not None:
                time += f" · 声源 {segment['speaker_id']}"
            if any(w.get('conf',1)<0.55 for w in words):
                time += ' · 含低置信词，建议回听'
            st.text(f"{time}　{segment['text']}")
    transcript_key = row['digest']
    if role_drafts.timed_segments(row):
        versions = recordings.revisions(transcript_key)
        latest = versions[0]['revision'] if versions else 0
        by_version = {r['revision']:r for r in versions}
        judged_versions=[v for v,r in by_version.items() if any(s.get('role_method') or
                         s.get('source','').startswith('机器初判') for s in json.loads(r['role_segments'] or '[]'))]
        selected = st.selectbox('工作稿来源版本',[*by_version,0],key=f'version-{transcript_key}-{latest}',
                                format_func=lambda v:(f'修订 v{v}' if v else '原稿 v0')+
                                (' · 已有角色初判' if v in judged_versions else '')+(' · 最新' if v==latest else ''))
        revision = by_version.get(selected)
        links = role_drafts.linked_analyses(transcript_key,digest,profile)
        st.write(f'{profile} · 当前来源 v{selected}')
        for link in links:
            original = link['analyzed']
            use = f"v{original} 用于模型分析 #{link['id']}"
            if link['current'] != original:
                use += f"，v{link['current']} 用于该线索后续人工修订"
            st.caption(use+'。')
        if not any(link['analyzed']==selected for link in links):
            st.caption('所选版本没有直接作为已保存线索的模型输入。')
        try:
            rows = role_drafts.editor_rows(row,revision,links)
        except ValueError as exc:
            st.error(str(exc))
            return
        if rows is not None:
            judged=any(r.get('role_method') or r['source'].startswith('机器初判') for r in rows)
            if judged:
                st.success('已有角色初判工作稿 · 销售 %d 段，客户 %d 段，不确定 %d 段。' %
                           tuple(sum(r['role']==name for r in rows) for name in role_drafts.ROLES))
            elif selected!=latest:
                hint=f'请选择 v{judged_versions[0]} 查看已有角色初判。' if judged_versions else f'最新工作稿是 v{latest}。'
                st.info(f'正在查看历史版本 v{selected}，此版本没有角色初判记录。'+hint)
            elif selected==latest:
                state=f'role-error-{transcript_key}-{selected}'
                if st.session_state.get(state):
                    st.error(st.session_state[state])
                else:
                    st.info('角色初判尚未执行。声源编号由 ASR 提供，销售和客户需另行判断。')
                st.caption('点击后仅将所选工作稿的分段文字和声源编号发送至配置的文本模型。单独计费；成功后保存新版本。')
                buffer=st.session_state.get(f'role-buffer-{transcript_key}-{selected}',(0,rows))[1]
                if st.button('生成并保存角色初判工作稿',key=f'infer-{transcript_key}-{selected}',disabled=buffer!=rows):
                    try:
                        with st.spinner('正在判断角色并保存工作稿'):
                            role_drafts.generate_and_save(transcript_key,selected,rows)
                    except Exception as exc:
                        detail=str(exc) if type(exc) is ValueError else type(exc).__name__
                        st.session_state[state]='角色初判失败 · '+detail+'。请检查配置、网络及版本后手动重试。'
                    else:
                        st.session_state.pop(state,None)
                    st.rerun()
            role_editor(transcript_key,selected,rows,latest)
            if not revision or not revision.get('role_segments'):
                st.caption('当前展示合并工作稿。保存为新版本后可提交这份工作稿。')
                return
            buffer = st.session_state.get(f'role-buffer-{transcript_key}-{selected}',(0,rows))[1]
            if rows != buffer:
                st.info('请先保存角色调整，再提交新版本。')
                return
            st.caption(f'模型提交读取已保存的 v{selected} 快照。')
            submit_saved(row,digest,revision['transcript'],selected,record_label,rows)
            return
        st.info('此历史修订采用自由拆行，未能逐段对齐。以下按保存的文本展示。')
        if selected != latest:
            st.text(revision['transcript'])
            return
    revision = recordings.latest_revision(transcript_key)
    version = revision['revision'] if revision else 0
    if version > 1:
        with st.expander('以前的人工修订'):
            for prior in recordings.earlier_revisions(transcript_key,version):
                st.caption(f"v{prior['revision']}")
                st.text(prior['transcript'])
    st.caption('请试听并拆分发言。将能确认的行标为「销售：」或「客户：」，其余保留「不确定：」。听不清的部分可标为〔听不清〕。切段时间用于定位，不代表换了说话人。')
    text = st.text_area('人工修订稿',value=revision['transcript'] if revision else recordings.draft(row),
                        key=f'audio-{transcript_key}-{version}',height=320)
    if st.button('保存修订版本',key=f'save-revision-{transcript_key}-{version}'):
        try:
            recordings.save_revision(transcript_key,text,version)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
    if not revision or text.strip()!=revision['transcript']:
        st.info('请先保存修订版本，再提交模型。')
        return
    st.caption(f'已保存修订 v{version}')
    if not customer_quotes(text):
        st.info('尚无已确认的客户发言。请试听并核对角色后再分析。')
        return
    submit_saved(row,digest,text,version,record_label)


def submit_saved(row,digest,text,version,record_label,roles=None):
    latest=recordings.latest_revision(row['digest'])
    if latest and latest['revision']!=version and any(
            s.get('call_membership')=='suspected_background' for s in json.loads(latest['role_segments'] or '[]')):
        st.info('最新工作稿标记了疑似背景人声，请选择最新版本进行 SQL 分析。')
        return
    excluded=[s for s in roles or [] if s.get('call_membership')=='suspected_background']
    if excluded:
        st.info('疑似背景人声，待核对：段 '+ '、'.join(str(s['segment_id']) for s in excluded)+'。这些片段暂不参与 SQL 抽取、企业查询和意向评分。')
    if not customer_quotes(text):
        st.info('所选版本尚无客户发言。')
        return
    matches = matching_leads(text,'model')
    same_source=[]
    if matches:
        st.warning('已有相同记录')
        for match in matches:
            meta=json.loads(match['metadata_json'])
            origin=meta.get('before_listening_review',{}).get('recording',meta.get('recording',{}))
            if (origin.get('sha256'),origin.get('transcript_key'),origin.get('revision'))==(digest,row['digest'],version):
                same_source.append(match)
        if same_source:
            from storage import effective,version_history
            existing=effective(version_history(same_source[0]['id'])[0])
            from result_view import summary,show_review_reasons,replay
            saved=json.loads(existing['current_json'])
            saved_meta=json.loads(existing['metadata_json'])
            saved_version=saved_meta.get('recording',{}).get('revision','未知')
            st.subheader(f"已保存的分析 · #{existing['id']} · 转写 v{saved_version}")
            st.caption('展示同一线索的当前有效结果，可能包含修订。未重新调用模型。')
            from result_view import saved_version_notice
            saved_version_notice(saved_meta)
            replay(saved_meta,f"saved-{existing['id']}")
            summary(saved,saved_meta,existing['review_status'],existing['company_verification_status'])
            show_review_reasons(saved_meta)
            with st.expander(f"当前有效 SQL · #{existing['id']}（历次结果见人工审核）"):
                st.json(saved)
        else:
            st.caption('相同文字已用于其他来源或版本。本底稿尚无对应分析。')
    st.caption('此操作会将该版转写文本发送至 .env 配置的模型服务。音频留在本机。')
    label = '重新调用模型并保存关联分析版本' if same_source else '提交真实模型并保存线索'
    protected=False
    if same_source:
        from storage import logs
        previous=json.loads(existing['metadata_json'])
        protected=bool(existing['transcript']!=text or previous.get('recording',{}).get('revision')!=version or
                       existing['review_status']=='reviewed' or existing['company_verification_status']=='verified'
                       or previous.get('listening_review') or previous.get('intent_listening_notes')
                       or (previous.get('company_identity') or {}).get('human_evidence')
                       or any(l['action'] in ('edit','batch_edit') for l in logs(existing['id'])))
        if protected:
            st.info('当前有效结果含人工核对内容或采用其他转写版本，请在人工审核查看版本差异。')
    connected=connection_panel()
    public_lookup=st.checkbox('同时查询深市公开企业候选',key=f'public-{row["digest"]}-{version}')
    independent=st.checkbox('独立复核意向与企业候选（额外一次文本调用）',key=f'judge-{digest}-{version}',
                          help='再次发送通话文本和最多六条候选资料，包括企业名称、行业与地址。交叉验证通过时可上调一级并转人工，不改变企业核实状态。')
    if st.button(label,key=f'analyze-{row["digest"]}-{version}-{bool(matches)}',disabled=not connected or protected) and connected:
        try:
            lead,meta = analyze(text,segments=roles,public_lookup=public_lookup,independent=independent)
            meta['recording'] = {'sha256':digest,'revision':version,'engine':row['engine'],'transcript_key':row['digest']}
            if roles:
                meta['segments'] = [dict(s,role_draft=s['role']) for s in roles]
                unchecked = sum(s['source']!='人工已核对' for s in roles)
                meta['notice'] += f' · 逐段角色仍待核对 {unchecked} 段'
                if unchecked:
                    lead['need_human_review'] = True
                    meta['review_reasons'].append('部分发言角色尚待核对，请核查证据归属。')
            if same_source:
                from storage import apply_version,input_hash
                from datetime import datetime,timezone
                old=json.loads(existing['current_json'])
                details=dict(input=meta['recording'],extraction=meta['extraction_version'],score=meta['score_version'],
                             method='用户明确请求重新调用文本模型',model_called=True,updated_at=datetime.now(timezone.utc).isoformat(),
                             source_hash=input_hash(json.dumps([text,meta['model_extraction']],sort_keys=True,ensure_ascii=False)),
                             diff={k:[old[k],v] for k,v in lead.items() if old[k]!=v})
                apply_version(existing,lead,meta,details)
                lead_id=existing['id']
            else:
                lead_id = save(text,'model',lead,meta,reanalyze=bool(matches))
            st.success(f'已保存真实模型线索 #{lead_id}，前往人工审核查看原文、证据和企业候选。')
            from result_view import summary,show_review_reasons
            summary(lead,meta,'pending','unverified')
            show_review_reasons(meta)
        except DuplicateLead:
            st.rerun()
        except Exception as exc:
            st.error(str(exc) if type(exc) is ValueError else f'模型分析失败（{type(exc).__name__}），未新增线索。')
