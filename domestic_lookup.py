"""Explicit domestic lookups. Only a reviewed keyword goes to the selected API."""
import hashlib
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from filelock import FileLock
import storage
from enterprise import (qcc_configured, search_qcc, save_external, external_candidates,
                        rank_results, usable_name, name_match)

JUHE_URL='https://japi.juhe.cn/enterprise/simpleList'
JUHE_DOC='https://www.juhe.cn/docs/api/id/192'
QCC='企查查 886'
JUHE='聚合数据 192'
MANUAL='手工录入公开资料'


def keyword_ok(word):
    return (usable_name(word) and not re.search(r'\d{7,}|https?://|[\r\n@：:]',word)
            and not re.fullmatch(r'.{1,3}(先生|女士|经理|总)|.*设计师',word))


def parse_juhe(body, word):
    if not isinstance(body,dict):
        raise ValueError('聚合数据响应格式错误')
    code=str(body.get('error_code'))
    if code=='219201':
        return []
    if code!='0':
        raise ValueError('聚合数据请求未成功，请核对企业权限、余额及接口密钥。')
    try:
        items=body['result']['data']['items']
    except (TypeError,KeyError):
        raise ValueError('聚合数据未返回列表字段') from None
    if not isinstance(items,list):
        raise ValueError('聚合数据列表格式错误')
    rows=[]
    for item in items[:20]:
        if not isinstance(item,dict) or not all(isinstance(item.get(k),str) and item[k].strip() for k in ('name','id')):
            raise ValueError('候选没有可追溯的名称或编号，未写入缓存')
        ref=item['id'].strip()
        rows.append(dict(legal_name=item['name'].strip(),names=[],query=word,area='',industry='',
                         credit_code=item.get('credit_no') or '',entity_type='企业列表候选，主体类型待核',
                         source_kind='外部检索 · '+JUHE,source=JUHE_DOC,source_id=ref,
                         cache_id='juhe192:'+ref,retrieved_at=int(time.time())))
    return rows


def query(provider,word):
    word=word.strip()
    if not keyword_ok(word):
        raise ValueError('请仅填写企业名称或字号，不要提交电话号码、网址或通话原文')
    if provider==QCC:
        return search_qcc(word)
    key=os.getenv('JUHE_ENTERPRISE_KEY','').strip()
    if provider!=JUHE or not key:
        raise ValueError('缺少聚合数据企业接口凭据')
    try:
        response=requests.post(JUHE_URL,data=dict(key=key,keyword=word,pageNum=1,pageSize=20),
                               timeout=12,allow_redirects=False)
        if response.status_code!=200:
            raise ValueError()
        body=response.json()
    except (ValueError,requests.RequestException):
        raise ValueError('聚合数据未取得有效响应，未重试，请检查网络和接口权限。') from None
    rows=parse_juhe(body,word)
    save_external(rows)
    return rows


def manual_candidate(name,area,industry,source,entity,word,storefront='',excerpt=''):
    name,area,industry,source=(v.strip() for v in (name,area,industry,source))
    storefront,excerpt=storefront.strip(),excerpt.strip()
    if not usable_name(name) or not area or not source:
        raise ValueError('请填写来源所列全称、地区及可回查的资料出处')
    if storefront and (not keyword_ok(storefront) or not all(t in excerpt for t in (name,storefront,area))):
        raise ValueError('请摘录同一条公开资料中的门店名、主体全称和所在地区。')
    if not name_match(word,name)[0] and not (storefront and name_match(word,storefront)[0]):
        raise ValueError('名称与查询词缺少可比对的字面或近音依据，请先核对查询词')
    url=urlparse(source)
    if url.scheme!='https' or not url.hostname or url.username or url.password:
        raise ValueError('请使用可公开回查的 HTTPS 来源链接，不含登录凭据')
    uid=hashlib.sha256((name+'\n'+source+'\n'+area+'\n'+storefront).encode()).hexdigest()
    row=dict(legal_name=name,names=[storefront] if storefront else [],area=area,industry=industry,
             source=source,manual=True,excerpt=excerpt,
             source_kind='人工摘录 · 待核实',entity_type=entity,cache_id='manual:'+uid,
             retrieved_at=int(time.time()))
    save_external([row])
    return row


def previous_call(provider,word):
    with storage.connect() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registry_calls'").fetchone():
            return None
        return c.execute('SELECT id, state, stamp FROM registry_calls WHERE provider=? AND word=? ORDER BY id DESC LIMIT 1',
                         (provider,word)).fetchone()


def once(provider,word,previous):
    # Reject a second click that was rendered before another session populated the cache.
    with FileLock(str(storage.DB)+'.registry.lock',timeout=18):
        last=previous_call(provider,word)
        if (last['id'] if last else 0)!=previous:
            raise ValueError('查询缓存已更新，请查看已有结果')
        with storage.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS registry_calls(
                id INTEGER PRIMARY KEY,provider TEXT,word TEXT,state TEXT,stamp TEXT DEFAULT CURRENT_TIMESTAMP)''')
            ident=c.execute('INSERT INTO registry_calls(provider,word,state) VALUES(?,?,?)',
                            (provider,word,'未完成，请核对账单')).lastrowid
        rows=query(provider,word)
        with storage.connect() as c:
            c.execute('UPDATE registry_calls SET state=? WHERE id=?',(f'成功返回 {len(rows)} 条',ident))
        return rows


def panel(names,area,industry,widget):
    import streamlit as st
    with st.expander('全国工商候选 · 门店及非上市主体'):
        st.markdown('可在[国家企业信用信息公示系统](https://www.gsxt.gov.cn/)人工查证。候选缓存供后续分析复用，不会修改历史 SQL 或建立已核实别名。')
        choices=list(dict.fromkeys(n.strip() for n in names if n and keyword_ok(n.strip())))
        mode=st.radio('查询方式',[MANUAL,QCC,JUHE],key=widget+'mode',horizontal=True)
        options_id=hashlib.sha256('\n'.join(choices).encode()).hexdigest()[:16]
        pick=st.selectbox('通话称呼或拼字候选',choices+['手填查询词'],key=widget+'pick-'+options_id)
        word=st.text_input('仅输入企业名称或字号',key=widget+'word').strip() if pick=='手填查询词' else pick
        if not keyword_ok(word):
            st.caption('请选择或填写可识别的企业称呼，至少两个字。')
            return
        terms=list(dict.fromkeys([word,*choices]))
        live=None
        if mode==MANUAL:
            st.caption('仅本机保存。请按公开资料原文填写，品牌官网运营者不能直接等同于门店经营者。')
            with st.form(widget+'entry-'+word):
                name=st.text_input('来源所列企业全称')
                place=st.text_input('来源地区')
                sector=st.text_input('来源行业（未提供留空）')
                entity=st.selectbox('资料中的主体类型',['类型待核','个体工商户','企业法人','分支机构','品牌运营主体'])
                source=st.text_input('公开来源链接（HTTPS）')
                storefront=st.text_input('同一来源列出的门店展示名（可选）')
                excerpt=st.text_input('关联引文（如填门店名，需含全称、地区和门店名，不填个人信息）')
                if st.form_submit_button('保存待核候选'):
                    try:
                        item=manual_candidate(name,place,sector,source,entity,word,storefront,excerpt)
                        live=[dict(item,retrieval_mode='本次人工录入')]
                        st.success('已存入候选缓存，未核实企业。')
                        if storefront:
                            st.caption('按门店展示名复用时，需提供相符地区。缺失或冲突时不会自动关联。')
                    except ValueError as exc:
                        st.error(str(exc))
        else:
            ready=qcc_configured() if mode==QCC else bool(os.getenv('JUHE_ENTERPRISE_KEY','').strip())
            if mode==QCC:
                st.markdown('[企查查 886](https://openapi.qcc.com/dataApi/886) · 企业实名和场景审核，标价 ¥0.10/次，最多五条。')
            else:
                st.markdown('[聚合数据 192](https://www.juhe.cn/docs/api/id/192) · 企业专用，按账户套餐扣费，一页最多二十条。来源链接为接口说明，凭企业编号回查。此列表没有地区和行业字段。')
            if not ready:
                st.info('接口未配置。请按 README 配置对应凭据，或使用手工录入公开资料。')
            st.text(f'发送给 {mode} 的唯一业务参数：{word}')
            last=previous_call(mode,word)
            prior=last['id'] if last else 0
            if last:
                st.caption(f"上次请求 UTC {last['stamp']} · {last['state']}。下方可能包含更早的快照。")
            checked=st.checkbox('我已核对查询词和套餐，允许单次发送并可能扣费',key=f'{widget}-{mode}-{word}-{prior}')
            if st.button('重新付费查询一页' if prior else '查询一页（可能扣费）',
                         key=f'{widget}-lookup-{mode}-{word}-{prior}',disabled=not ready or not checked):
                try:
                    live=once(mode,word,prior)
                    st.info(f'本次返回 {len(live)} 条。未命中只代表本页没有候选。')
                except ValueError as exc:
                    st.error(str(exc))
                except Exception:
                    st.error('本次查询或缓存写入失败，请先核对服务商账单，未自动重试。')
        local=external_candidates(terms,area,industry)
        rows=rank_results(live,terms,area,industry) if live is not None else []
        keys={r.get('cache_id',r['source']) for r in rows}
        rows.extend(r for r in local if r.get('cache_id',r['source']) not in keys)
        if not rows:
            st.caption('没有匹配资料。保留通话称呼，不能推断企业不存在。')
            return
        if len({r['legal_name'] for r in rows})>1:
            st.warning('存在多个主体，请核对门店、法人及地区。排序不代表已核实。')
        st.dataframe([{'企业全称':r['legal_name'],'方式':r.get('retrieval_mode','本次联网'),
                       '来源':r['source_kind'],'地区或地址':r.get('area',''),'行业':r.get('industry',''),
                       '类型':r.get('entity_type',''),'信用代码':r.get('credit_code',''),
                       '状态':r.get('entity_status',''),'匹配依据':r['basis'],'链接':r['source'],
                       '来源编号':r.get('source_id',''),'人工摘录':r.get('excerpt',''),'取得时间 UTC':datetime.fromtimestamp(
                           r['retrieved_at'],timezone.utc).isoformat() if r.get('retrieved_at') else '未记录'}
                      for r in rows],hide_index=True,column_config={'链接':st.column_config.LinkColumn(display_text='来源')})
