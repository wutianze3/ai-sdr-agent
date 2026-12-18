"""Domestic company discovery. Public stock codes and commercial searches have separate entry points."""
import csv
from pathlib import Path
import hashlib
import json
import os
import re
import time
import unicodedata
from difflib import SequenceMatcher
from datetime import datetime, timezone
from functools import lru_cache
from urllib.parse import quote

import requests
from pypinyin import lazy_pinyin

from storage import connect

INDEX_URL = 'https://www.cninfo.com.cn/new/data/szse_stock.json'
PROFILE_URL = 'https://www.szse.cn/api/report/index/companyGeneralization'
QCC_URL = 'https://api.qichacha.com/FuzzySearch/GetList'
SCOPE = '预置、别名、授权名录和外部缓存分开显示。深交所仅覆盖深市上市主体。工商查询需单独发起，企查查最多 5 条、聚合数据最多 20 条。未命中不能说明企业不存在。'


def normalize(name):
    return re.sub(r'[\s（）()·-]', '', unicodedata.normalize('NFKC', name)).casefold()


@lru_cache(maxsize=16000)
def sounds(name):
    return tuple(lazy_pinyin(name))


def name_match(raw, name):
    a,b = normalize(raw),normalize(name)
    if not a or not b:
        return 0,''
    if a == b:
        return 100,'名称完全一致'
    if min(len(a),len(b)) >= 2 and (a in b or b in a):
        return 80,'简称包含匹配'
    if min(len(a),len(b)) < 2:
        return 0,''
    if sounds(a)==sounds(b):
        return 75,'拼音相同，可能为转写错字'
    if len(a)>=3 and len(a)<len(b) and any(sounds(a)==sounds(b)[i:i+len(a)] for i in range(len(b)-len(a)+1)):
        return 65,'登记名称含同音片段，需核对字号'
    # Spoken names often omit both the city and the legal suffix.
    if 4<=len(a)<len(b):
        syllables=sounds(a)
        full=sounds(b)
        for i in range(len(full)-len(a)+1):
            if sum(x!=y for x,y in zip(syllables,full[i:i+len(a)]))==1:
                return 55,'字号片段有一个音节不同，需核对原文'
    if abs(len(a)-len(b))>1:
        return 0,''
    if min(len(a),len(b)) >= 3 and SequenceMatcher(None,sounds(a),sounds(b)).ratio()>=0.75:
        return 60,'音节近似，需回听'
    return 0,''


# Related activities are weak ranking evidence only. Broad sectors do not imply a specific trade.
INDUSTRIES={
    '定制家居':('全屋定制','定制家具','定制家居','橱柜定制','衣柜定制','柜体定制'),
    '室内装饰':('家装','整装','室内装修','住宅装饰','装饰装修','室内装饰'),
    '门窗建材':('防盗门','门窗','铝合金窗','系统窗','入户门'),
    '家具生产':('家具厂','家具制造','家具生产','家具加工'),
    '板材加工':('人造板','饰面板','板材加工','装饰板材','胶合板'),
    '商业装修':('工装设计','商业空间装修','商业装修','办公装修'),
}


def industry_groups(text):
    return {group for group,terms in INDUSTRIES.items() if any(term in text for term in terms)}


def usable_name(name):
    """A question slot, pronoun or entity type is not a proper name."""
    return bool(isinstance(name,str) and 2<=len(name.strip())<=60 and
                not re.fullmatch(r'(?:有开|自己开|开了)?(?:个人|私人|自己的)?工作室|(?:我|让我|我先)(?:看|查|找|确认)(?:一下|一眼)?[啊呀吧哦]?',name) and
                not re.search(r'^(?:微信名|昵称|姓名|手机号|电话号码)$|[，,]|(?:您现在|我看有|是属于|的话是)',name) and
                not re.search(r'什么|怎么|哪[家个里]|[？?]|^啥|^叫啥',name) and
                not re.fullmatch(r'(?:这|那|我|贵|您|你|咱)?(?:们|个|家|边|的)*(?:公司|企业|店|门店|工作室|名字|名称|品牌|营业执照|经营部|单位|法人|老板|客户|自己|这个|那个)(?:呢|吗|啊|呀|吧|的)*',name))


def query_evidence(raw,turns,span):
    """Use contiguous address/identity words and explicit spelling explanations only."""
    terms=[]
    errors=[]
    items=raw.get('entity_clues',[])
    for item in items[:20] if isinstance(items,list) else []:
        try:
            i,k,v=item['line'],item['kind'],item['value']
            if type(i)!=int or not 0<=i<len(turns) or k not in ('地址','执照字号','拼字','门店名'):
                raise ValueError()
            who,_,q=turns[i].replace(':','：',1).partition('：')
            if (who not in ('客户','销售') or not isinstance(v,str) or v not in q or
                    not (2<=len(v)<=100 if k=='拼字' else usable_name(v))):
                raise ValueError()
            if k=='拼字':
                if not re.search('字|的|怎么写|偏旁|[两二三23]个',q):raise ValueError()
            terms.append(dict(kind=k,name=v,turn=i,quote=q,speaker=who,spans=[span(i)]))
        except (KeyError,TypeError,ValueError):
            errors.append('地址或企业线索缺有效段号和原文，未采信')
    return terms,errors


_STACK={'木':'森','火':'焱','水':'淼','土':'垚','金':'鑫','石':'磊','日':'晶','口':'品','人':'众','牛':'犇','力':'劦','白':'皛'}
# Small, intentionally partial component lexicon. Never used as registry evidence.
_PARTS={'木':dict(zip('风华东乔各寸白才','枫桦栋桥格村柏材')),
        '火':dict(zip('华宣丁皇良山尧','烨煊灯煌烺灿烧')),
        '金':dict(zip('名令同中开艮','铭铃铜钟钘银')),
        '氵':dict(zip('青可工每白羊告','清河江海泊洋浩'))}


def spelling_chars(q):
    for char in re.findall(r'(?:三|3)个([一-鿿])',q):
        if char in _STACK:
            yield _STACK[char]
    for word,char in re.findall(r'([一-鿿]{2,8})的([一-鿿])',q):
        if char not in word:continue
        radicals=re.findall(r'([一-鿿])字旁|(?:三点水)',q)
        if radicals:
            combined=_PARTS.get(radicals[-1] or '氵',{}).get(char)
            if combined:yield combined
        else:
            yield char


def spelling_variants(names,clues,turns):
    """Combine non-conflicting corrections only within a nearby naming exchange."""
    changes={}
    for c in clues:
        if c['kind']!='拼字' or c['speaker']!='客户':continue
        for char in spelling_chars(c['quote']):
            for n in names:
                window=turns[max(0,c['turn']-10):c['turn']+1]
                start=max((j for j,line in enumerate(window) if n in line),default=-1)
                if start<0 or any(re.search('贵姓|姓名|称呼您|您姓|法人姓|负责人姓|联系人',line)
                                  for line in window[start+1:]):continue
                positions=[j for j,sound in enumerate(sounds(n)) if sound==sounds(char)[0]]
                if len(positions)==1 and len(sounds(n))==len(n):
                    changes.setdefault(n,{}).setdefault(positions[0],set()).add(char)
    variants=[]
    for n,positions in changes.items():
        alt=list(n)
        for j,letters in positions.items():
            if len(letters)==1:alt[j]=next(iter(letters))
        alt=''.join(alt)
        if alt!=n and usable_name(alt):variants.append(alt)
    return list(dict.fromkeys(variants))[:4]


def identity_hints(raw,turns,span):
    """Bind model relationship judgements to named turns. Never accept a model-supplied registry match."""
    items=raw.get('identity_hints',[])
    valid=[]
    rejected=[]
    for item in items if isinstance(items,list) else []:
        if not isinstance(item,dict):
            rejected.append('企业线索格式错误')
            continue
        i,name,role=item.get('line'),item.get('name'),item.get('relation')
        if type(i)!=int or not 0<=i<len(turns) or not usable_name(name):
            rejected.append('企业称呼或段号无效')
            continue
        speaker,_,text=turns[i].replace(':','：',1).partition('：')
        if name not in text or speaker not in ('客户','销售'):
            rejected.append(f'段 {i} 无该称呼或角色不明')
            continue
        if role not in ('客户合同主体','销售公司','服务人员','自称','经营品牌','门店','销售提名','曾用名','其他企业','软件产品','指代不清'):
            rejected.append(f'段 {i} 企业关系未知')
            continue
        if speaker=='销售' and role not in ('销售公司','服务人员','销售提名','其他企业','软件产品','曾用名','指代不清'):
            rejected.append(f'段 {i} 销售发言不能证明客户归属')
            continue
        valid.append(dict(name=name,relation=role,speaker=speaker,quote=text,turn=i,spans=[span(i)]))
    return valid,rejected


NON_CUSTOMER={'软件产品','服务人员','销售公司','其他企业','个人称谓'}


def personal_reference(name,turns,i):
    """A personal introduction needs independent company evidence before lookup."""
    if re.search(r'公司|工作室|商行|经营部|门市|店$',name):
        return False
    if re.fullmatch(r'[\u4e00-\u9fff]{1,3}(?:总|先生|女士|老师|经理)|(?:首席|主案|资深|高级|室内|全案)?(?:设计师|工程师|业务员|店长|负责人)',name):
        return True
    previous=next((t for t in reversed(turns[max(0,i-3):i]) if t.startswith('销售')), '')
    if (turns[i].startswith('销售') and len(name)<=4 and
            any(re.search('昵称|微信名',t) for t in turns[i:i+2]) and
            not re.search('公司|店名|企业|执照|单位|抬头',turns[i])):
        return True
    return (turns[i].startswith('客户') and len(name)<=12 and
            bool(re.search(r'贵姓|姓名|怎么称呼|您姓|你姓',previous)) and
            not re.search(r'公司|店名|企业|执照|单位|抬头',previous+turns[i]))


def disputed_name(name, turns, hints, span):
    """Check a customer's answer against an immediate sales read-back, never autocorrect ASR."""
    if not name:
        return {}
    def evidence(i):
        speaker,_,quote=turns[i].replace(':','：',1).partition('：')
        return dict(turn=i,speaker=speaker,quote=quote,spans=[span(i)])
    for i in range(len(turns)-1):
        answer,echo=evidence(i),evidence(i+1)
        if answer['speaker']!='客户' or name not in answer['quote'] or echo['speaker']!='销售':
            continue
        q=echo['quote']
        if name in q or not re.search('哪里|在哪|省份|地区|城市|地址|对吗|是吗|是吧|对吧',q):
            continue
        head=re.sub(r'^(?:[嗯啊哦呃哎，, ]|那就是|您说的是)+','',q)
        other=re.split(r'[，,。？?]|对吗|是吗|是吧|对吧',head)[0].rstrip('哦啊嗯呀')
        if not 2<=len(other)<=len(name)+2 or other in name or name in other:
            continue
        if SequenceMatcher(None,''.join(sounds(name)),''.join(sounds(other))).ratio()<.56:
            continue
        # A reply to a location question does not disambiguate the spelling.
        if any(evidence(j)['speaker']=='客户' and name in evidence(j)['quote']
               and not re.search('不|没|错|[？?]',evidence(j)['quote'])
               for j in range(i+2,len(turns))):
            continue
        for n,row,role in [(name,answer,'客户称呼待核'),(other,echo,'销售复述待核')]:
            hit=next((h for h in hints if h['name']==n and h['turn']==row['turn']),None)
            if hit:
                hit['relation']=role
            else:
                hints.append(dict(row,name=n,relation=role))
        return dict(names=[name,other],context=[evidence(j) for j in range(max(i-1,0),min(len(turns),i+3))],
                    reason='客户称呼与销售复述不一致（'+name+' / '+other+'），后文未明确确认名称用字，请回听核对。')
    return {}


def resolve_roles(hints,turns,span,names,contract):
    """Apply speaker and relationship evidence before constructing any search term."""
    result=[]
    for item in hints:
        name=item['name']
        text=item['quote']
        token=re.escape(name)
        role=item['relation']
        if contract and name in (contract['original'],contract['name']):
            role='客户合同主体'
        elif (role=='其他企业' and item['speaker']=='销售' and
              re.search(r'(?:您|你)(?:们)?(?:之前|当时)?(?:留|填|提交|登记)(?:了|的)?(?:一个|这个|那个|个)?'+token,text)
              and not re.search('合作|供应商|别家|以前|旧账号|不是|品牌',text)):
            role='销售提名'
        elif role in ('自称','销售提名','门店','指代不清') and personal_reference(name,turns,item['turn']):
            role='个人称谓'
        result.append(dict(item,model_relation=item['relation'],relation=role))
    for name in dict.fromkeys([*names,*(h['name'] for h in hints)]):
        if not name or (contract and name in (contract['original'],contract['name'])):
            continue
        for i,line in enumerate(turns):
            speaker,_,text=line.replace(':','：',1).partition('：')
            if speaker not in ('销售','客户') or name not in text:
                continue
            token=re.escape(name)
            if re.search(r'(?:运营|客服|业务员|销售人员|对接人|经理|顾问)(?:是|叫|为|名叫){1,2}'+token+r'(?=[，。！, ]|$)|'+token+r'(?:这个人|的人|是他的花名|是她的花名)',text):
                role='服务人员'
            elif speaker=='销售' and re.search(r'(?:我是|我这边是|这边是|我)'+token+r'(?:的|这边|公司|客服|[，。])',text):
                role='销售公司'
            elif re.search(token+r'(?:软件|平台|系统|账号|两个平台)|(?:用的是|用过|使用|推销你们)'+token,text):
                role='软件产品'
            else:
                continue
            for hint in result:
                if hint['name']==name and hint['turn']==i:
                    hint['relation']=role
            if not any(h['name']==name and h['relation']==role for h in result):
                result.append(dict(name=name,turn=i,spans=[span(i)],speaker=speaker,quote=text,relation=role))
    if contract and not any(h['relation']=='客户合同主体' and h['name']==contract['original'] for h in result):
        ref=contract['evidence']['facts'][0]
        result.append(dict(ref,name=contract['original'],relation='客户合同主体',speaker='客户'))
    if contract and contract['name']!=contract['original']:
        result.append(dict(name=contract['name'],relation='客户合同主体（拼字修正）',speaker='联合证据',
                           quote=contract['evidence']['quote'],spans=contract['evidence']['spans']))
    return result


def region_key(value):
    # Retain the hierarchy; never merge cities merely because their districts share a name.
    return re.sub(r'[省市区县\s,，]', '', value)


def directory_match(raw, lines, rows, area, industry):
    """Expand only a declared alias with corroborating, unambiguous operating-entity data."""
    if not raw or len(region_key(area))<2 or len(industry)<2 or len({r['legal_name'] for r in rows})!=1:
        return ''
    if not any(re.search(r'(?:我司|我们公司|本公司)(?:的)?(?:简称|名称)?(?:叫|是|为)[“「]?'
                         +re.escape(raw)+r'[”」]?(?=$|[，。；,; ])',line) for line in lines):
        return ''
    if any(re.search(r'加盟|经销|代理|不确定|好像|记不清|曾用名|不是我们|分店|门店|以前',line) for line in lines):
        return ''
    if any(row.get('area') and area not in row['area'] and row['area'] not in area for row in rows):
        return ''
    for row in rows:
        if (row.get('source_kind')=='本地经营主体名录' and row.get('entity_type') in ('经营主体','企业法人','个体工商户')
                and raw in row['names'] and area==row['area']
                and industry==row['industry'] and row.get('source')):
            return row['legal_name']
    return ''


def context(row, area, industry):
    """Rank comparisons only inside the set of supported name hits."""
    place = row.get('area','')
    sector = row.get('industry','')
    area_fit = bool(area and place and (area in place or place in area))
    normalized_area=not area_fit and len(region_key(area))>=2 and region_key(area)==region_key(place)
    sector_fit = bool(industry and sector and (industry in sector or sector in industry))
    comparisons = [('地区',area,place,area_fit),('行业',industry,sector,sector_fit)]
    basis = '；'.join(f'{label}：{actual or "来源未提供"}（'+
                     ('未提供查询条件' if not query else '字面相符' if fit else '待核对')+'）'
                     for label,query,actual,fit in comparisons)
    groups=industry_groups(industry) & industry_groups(sector)
    related=bool(groups and not sector_fit)
    if related:
        basis+='；行业词库关联：'+'、'.join(sorted(groups))+'（仅排序）'
    if normalized_area:
        basis+='；地区去行政后缀一致'
    return 5*(area_fit or normalized_area) + 3*sector_fit + 2*related,basis


def public_get(url, **kwargs):
    try:
        return requests.get(url,**kwargs)
    except requests.exceptions.SSLError as exc:
        # A peer closing the handshake can be transient. Never retry a bad certificate.
        message=str(exc).upper()
        if 'EOF' not in message or 'CERTIFICATE' in message:
            raise
        return requests.get(url,**kwargs)


def network_issue(exc):
    if isinstance(exc,requests.exceptions.SSLError):
        detail=str(exc).upper()
        if 'CERTIFICATE_VERIFY_FAILED' in detail or 'CERTIFICATE VERIFY FAILED' in detail:
            return 'TLS 证书校验失败，请核对系统时间、域名和可信 CA 链'
        return 'TLS 握手失败，请核对网络和 HTTPS 代理'
    if isinstance(exc,requests.exceptions.ProxyError):
        return '代理连接失败，请核对代理配置'
    if isinstance(exc,(TimeoutError,requests.exceptions.Timeout)):
        return '网络请求超时'
    return '请求或来源响应异常（'+type(exc).__name__+'）'


def refresh_index():
    response=public_get(INDEX_URL,timeout=15)
    response.raise_for_status()
    rows=[(r['code'],r['zwjc']) for r in response.json()['stockList']
          if r.get('category')=='A股' and re.fullmatch(r'(?:00|30)\d{4}',r.get('code','')) and r.get('zwjc')]
    if not rows:
        raise ValueError('公开简称索引为空或格式已变。')
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('DELETE FROM public_stock_index')
        c.executemany('INSERT INTO public_stock_index(code,short_name) VALUES(?,?)',rows)
    return len(rows)


def stock_hits(alias):
    with connect() as c:
        rows=c.execute('SELECT code,short_name FROM public_stock_index ORDER BY code').fetchall()
    hits=[]
    for row in rows:
        rank,basis=name_match(alias,row['short_name'])
        if rank:
            hits.append((rank,row['code'],row['short_name'],basis))
    return sorted(hits,key=lambda r:-r[0])


def save_external(rows):
    with connect() as c:
        c.executemany("""INSERT INTO external_companies(source,row_json) VALUES(?,?)
                         ON CONFLICT(source) DO UPDATE SET row_json=excluded.row_json""",
                      [(r.get('cache_id') or r['source'],json.dumps(r,ensure_ascii=False)) for r in rows])


def scan_szse(alias):
    if len(alias.strip())<2:
        raise ValueError('请输入至少两个字的称呼。')
    with connect() as c:
        ready=c.execute('SELECT 1 FROM public_stock_index LIMIT 1').fetchone()
    if not ready:
        refresh_index()
    hits=stock_hits(alias)
    rows=[]
    for _,code,short,_ in hits[:5]:
        response=public_get(PROFILE_URL,params={'secCode':code},timeout=10)
        response.raise_for_status()
        item=response.json().get('data')
        if not isinstance(item,dict) or item.get('agdm')!=code or not item.get('gsqc'):
            raise ValueError('深交所资料格式或证券代码与索引不符。')
        rows.append({'legal_name':item['gsqc'],'names':[short], 'security_code':code,'area':item.get('zcdz') or '',
                     'industry':item.get('sshymc') or '', 'source_kind':'外部检索 · 深交所',
                     'entity_type':'上市主体','source':f'https://www.szse.cn/certificate/individual/index.html?code={code}',
                     'index_source':INDEX_URL,'retrieved_at':int(time.time())})
    save_external(rows)
    return rows,len(hits)


def lookup_szse(alias):
    attempted=datetime.now(timezone.utc).isoformat(timespec='seconds')
    try:
        rows,total=scan_szse(alias)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        return [],{'status':'failed','attempted_at':attempted,
                   'message':'本次深市联网检索失败：'+network_issue(exc)+'。仅使用已有来源。'}
    message=(f'索引命中 {total} 个简称，本次联网取得 {len(rows)} 份深交所资料。' if rows
             else '本地简称索引无匹配，本次未请求深交所公司资料。')
    return rows,{'status':'live' if rows else 'no_match','attempted_at':attempted,'message':message}


def qcc_configured():
    return all(os.getenv(k,'').strip() for k in ('QCC_APP_KEY','QCC_SECRET_KEY'))


def search_qcc(keyword):
    if not qcc_configured() or len(keyword.strip())<2:
        raise ValueError('需要企业查询词、QCC_APP_KEY 和 QCC_SECRET_KEY。')
    key=os.environ['QCC_APP_KEY'].strip()
    timestamp=str(int(time.time()))
    token=hashlib.md5((key+timestamp+os.environ['QCC_SECRET_KEY'].strip()).encode()).hexdigest().upper()
    try:
        response=requests.get(QCC_URL,params={'key':key,'searchKey':keyword.strip(),'pageIndex':1},
                              headers={'Timespan':timestamp,'Token':token},timeout=12,allow_redirects=False)
        response.raise_for_status()
        body=response.json()
    except (requests.RequestException,ValueError):
        raise ValueError('企查查请求失败，请检查网络、额度及权限。') from None
    if not isinstance(body,dict) or str(body.get('Status'))!='200' or not isinstance(body.get('Result'),list):
        raise ValueError('企查查未返回成功列表，请检查 886 权限及账户状态。')
    rows=[]
    for item in body['Result'][:5]:
        if not isinstance(item,dict) or not all(isinstance(item.get(k),str) and item[k].strip() for k in ('Name','KeyNo')):
            raise ValueError('企查查候选缺少名称或来源标识，未写入缓存。')
        rows.append({'legal_name':item['Name'],'names':[],'query':keyword.strip(),'area':item.get('Address') or '',
                     'industry':'','credit_code':item.get('CreditCode') or '', 'entity_status':item.get('Status') or '',
                     'entity_type':'工商登记主体（经营关系待核）','source_kind':'外部检索 · 企查查 886',
                     'source':'https://www.qcc.com/firm/'+quote(item['KeyNo'],safe='')+'.html','retrieved_at':int(time.time())})
    save_external(rows)
    return rows


def external_candidates(names,area,industry,*,public_only=False):
    if not any(names):
        return []
    with connect() as c:
        rows=[json.loads(r[0]) for r in c.execute('SELECT row_json FROM external_companies')]
    if public_only:
        rows=[r for r in rows if r.get('source_kind')=='外部检索 · 深交所']
    # A directory listing ties a storefront to one place, not to every franchisee.
    def in_scope(row):
        if not row.get('manual') or not row.get('names'):
            return True
        if row['legal_name'] in names:
            return True
        a,b=region_key(area),region_key(row['area'])
        return min(len(a),len(b))>=2 and (a in b or b in a)
    rows=[r for r in rows if in_scope(r)]
    return [dict(row,retrieval_mode='历史缓存') for row in rank_results(rows,names,area,industry)]


def rank_results(rows,names,area,industry):
    results=[]
    for row in rows:
        matches=[(*name_match(q,n),n,q) for q in names for n in [row['legal_name'],*row['names']]]
        rank,basis,matched,query=max(matches,key=lambda hit:hit[0],default=(0,'','',''))
        supported=list(dict.fromkeys(q for weight,_,_,q in matches if weight))
        if not rank and row.get('query') in names and not row.get('manual'):
            query=row['query']
            rank,basis=30,'服务商关键词命中，名称关系待核实'
        if rank:
            extra,comparison=context(row,area,industry)
            field='全称' if matched==row['legal_name'] else '简称'
            if row.get('manual') and field=='简称':
                field='门店展示名'
            evidence=f'来源{field}「{matched}」：{basis}' if matched and rank!=30 else basis
            results.append(dict(row,rank=rank+extra,matched_query=query,matched_queries=supported or [query],auto_match=False,
                                basis=f'通话称呼「{query}」；'+evidence+'；'+comparison))
    return sorted(results,key=lambda r:-r['rank'])


def identified_companies(rows, raw, lines):
    """A quoted self-identification plus a matching issuer/credit code supports restoration."""
    matches={}
    if not raw:
        return matches
    for r in rows:
        for code in (r.get('security_code'),r.get('credit_code')):
            if not code:
                continue
            for line in lines:
                own=re.search(r'(?:我们|我司|本公司)(?:公司)?(?:就是|是|叫|简称是|简称叫)\s*[“「]?'+re.escape(raw)+r'[”」]?(?=[，。；、,;\s]|$)',line)
                identifier=re.search(r'(?:股票代码|证券代码|统一社会信用代码|信用代码)(?:是|为)?[：:\s]*'+re.escape(code)+r'(?![0-9A-Za-z])',line,re.I)
                if own and identifier:
                    matches[r['legal_name']]=line
    return matches


DIRECTORY=Path(__file__).parent/'data'/'companies.csv'


def directory_candidates(names,area,industry):
    if not DIRECTORY.is_file():
        return [],'未配置本地经营主体名录'
    rows=[]
    try:
        with DIRECTORY.open(encoding='utf-8-sig',newline='') as stream:
            reader=csv.DictReader(stream)
            required={'legal_name','aliases','area','industry','entity_type','source'}
            if not required.issubset(reader.fieldnames or []):
                return [],'本地名录缺列，请按 README 配置'
            for line in reader:
                row={k:(line.get(k) or '').strip() for k in required}
                if not all(row[k] for k in ('legal_name','area','source','entity_type')):
                    return [],f'本地名录第 {reader.line_num} 行缺少主体、地区、主体类型或来源，整份暂停使用'
                row['address']=(line.get('address') or '').strip()
                aliases=[n.strip() for n in row.pop('aliases').split('|') if n.strip()]
                rows.append(dict(row,names=aliases,source_kind='本地经营主体名录',retrieval_mode='本地文件'))
    except (OSError,UnicodeError,csv.Error):
        return [],'本地名录读取失败，检查权限和 UTF-8 编码'
    return rank_results(rows,[n for n in names if len(n.strip())>=2],area,industry),f'本地经营主体名录共 {len(rows)} 条'


def issuer_match(raw,lines,rows,area,industry):
    # Only an issuer's own declared short name can expand automatically.
    if not raw or not area or not industry or len(area)<2 or len(industry)<2:
        return ''
    if any(re.search(r'加盟|分店|门店|经销|代理|合作品牌|不确定|可能是|不是我们',line) and raw in line for line in lines):
        return ''
    declared=any(re.search(r'(?:我司|我们公司|本公司)(?:的)?(?:证券|股票|公司)?简称(?:叫|是|为)?[“「]?'
                           +re.escape(raw)+r'[”」]?(?=$|[，。；,; ])',line) for line in lines)
    if not declared or len({r['legal_name'] for r in rows})!=1:
        return ''
    for row in rows:
        if (row.get('source_kind')=='外部检索 · 深交所' and raw in row.get('names',[])
                and area in row.get('area','') and industry in row.get('industry','')):
            return row['legal_name']
    return ''
