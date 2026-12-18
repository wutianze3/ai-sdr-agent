"""Ground sales-proposed identities in adjacent turns; keep registry proof separate."""
import re
from enterprise import external_candidates, lookup_szse
from enterprise import NON_CUSTOMER,sounds,usable_name

LEGAL=re.compile(r'[\u4e00-\u9fffA-Za-z0-9（）()·]{2,50}?(?:股份有限公司|有限责任公司|有限公司|经营部|工作室|家具厂|门市部?)')
PREFIX=re.compile(r'(?:您|你)?(?:提交|填写|登记|留)(?:的|了|这个|那个)(?:这个|那个|一家|一个)?|曾用名(?:称)?(?:是|为|叫)?|原名(?:是|为|叫)?|(?:只)?找到(?:的|了)?(?:这个|这家|的是)?|查到(?:的|了)?(?:是)?|是不是|还是|请问(?:您|你)是|(?:您|你)们?(?:公司)?(?:是|叫)|(?:名称|名字|抬头)(?:是|叫|为)|(?:^|市)是|就是')
ASK=re.compile(r'(?:是|指)(?:这家|这一家|这个公司|这家公司)|(?:公司|经营部|工作室)(?:对吗|吗|是吧)|对吗|对吧|是吧')
TRADE=re.compile(r'(?:留了|留的|填写了?|提交了?|登记了?)(?:一个|个|这个|那个|的是|的)?[“「]?([\u4e00-\u9fff]{2,12}?)(装饰|装修|家居|家具|建材|设计工作室)(?=的话|[”」，,。？?\s]|$)')


def trade_context(text,segments):
    """Keep responses attached to the question they actually answer."""
    turns=[]
    for i,line in enumerate(text.splitlines()):
        parts=re.split('[:：]',line,maxsplit=1)
        role,q=parts if len(parts)==2 else ('',line)
        ev=dict(turn=i,speaker=role,quote=q)
        if segments and i<len(segments) and segments[i]['text']==q:
            s=segments[i]
            ev.update(segment_id=s.get('segment_id',i),start=s['start'],end=s['end'])
        turns.append(ev)
    names=[]
    facts=[]
    for n,t in enumerate(turns):
        m=TRADE.search(t['quote']) if t['speaker']=='销售' else None
        if not m or re.search(r'不是|并非|没有|没|别家|合作方|供应商|原来|之前|旧账号',t['quote'][:m.start()]):
            continue
        stem,suffix=m.groups()
        name=stem+suffix
        names.append(dict(t,name=name,kind='销售复述留资称呼',current_names=[]))
        for j in range(n+1,min(len(turns),n+22)):
            ev=turns[j]
            q=ev['quote']
            if TRADE.search(q) or re.search('另一家|另外一家|别家公司',q) or ('start' in ev and 'end' in t and ev['start']-t['end']>75):
                break
            reply=turns[j+1] if j+1<len(turns) and turns[j+1]['speaker']=='客户' else None
            yes=bool(reply and re.fullmatch(r'(?:对[啊呀的]?|是的|没错)(?:[，,。！ ]*(?:对[啊呀的]?|是的|没错))*[。！ ]*',reply['quote']))
            def add(field,value,basis,answer=None):
                facts.append(dict(field=field,value=value,basis=basis,question=ev,response=answer,name=name))
            if ev['speaker']=='客户':
                place=re.fullmatch(r'([\u4e00-\u9fff]{2,8}[市县区])(?:啊|呀)?[。！]?',q)
                if place:
                    add('地区',place[1],'客户说明')
                continue
            if ev['speaker']!='销售':
                continue
            if re.search('不是|哪个字|怎么写|没有这',q):
                for pos in range(len(q)-len(stem)+1):
                    word=q[pos:pos+len(stem)]
                    if word!=stem and re.fullmatch('[\u4e00-\u9fff]+',word) and sounds(word)==sounds(stem):
                        variant=word+suffix
                        if not any(o['name']==variant for o in names):
                            names.append(dict(ev,name=variant,kind='同音字号＋原行业后缀（仅检索词）',current_names=[name]))
                            add('名称用字',word,'纠字上下文，具体写法待核对',reply)
            place=re.fullmatch(r'([\u4e00-\u9fff]{2,8})吗[？?]',q)
            if place and yes and j==n+1 and re.search('哪里|在哪',t['quote']):
                add('地区',place[1],'客户回应销售的地点问句',reply)
            town=re.search(r'(?:^|[，,])([\u4e00-\u9fff]{2,10}(?:镇|街道))(?=[，,。])',q)
            if town:
                add('乡镇',town[1],'销售提及，未获明确确认')
            surname=re.search(r'(?:负责人|经营者)姓([\u4e00-\u9fff])',q)
            if surname:
                add('负责人姓氏',surname[1],'销售提出，姓氏不足以认定登记经营者',reply)
            industry=re.search(r'(家装|工装|全屋定制|家具制造|装修|建材)(?:吗|对吗|是吧)',q)
            if industry and yes:
                add('行业',industry[1],'客户回应销售的行业问句',reply)
            if '工商' in q:
                add('工商说法',q,'销售说法，未取得登记资料')
    return names,facts


def dialogue(text,segments=None):
    lines=[line.strip() for line in text.splitlines() if line.strip()]
    mentions=[]
    answers=[]
    active=[]
    pending=None
    historical=[]
    historical_turn=-10
    for i,line in enumerate(lines):
        role,sep,quote=line.replace(':','：',1).partition('：')
        ev={'speaker':role,'quote':quote,'turn':i}
        if segments and len(segments)==len(lines) and segments[i]['text'].strip()==quote.strip():
            ev.update(segment_id=segments[i].get('segment_id',i),start=segments[i]['start'],end=segments[i]['end'])
        if sep and role=='销售':
            previous=list(active)
            current=[]
            former=[]
            for clause in re.split('[，,。；;？！?“”「」]',quote):
                parts=PREFIX.split(clause)
                for part in parts:
                    for match in LEGAL.finditer(part):
                        name=re.sub(r'^(?:这个|那个|这家|那家|请问是|请问)','',match.group())
                        if re.search(r'(?:相当于|属于|就是|算是)(?:一个|个)?工作室$',name):
                            continue
                        old=bool(re.search(r'(?:曾用名(?:称)?|原名)(?:是|为|叫)?(?:那个|这个|那家|这家)?\s*$',clause[:clause.find(name)]))
                        (former if old else current).append(name)
                        mentions.append(dict(ev,name=name,kind='声称曾用名' if old else '销售提出的名称',
                                             current_names=list(current or previous) if old else []))
            if not current and not former:
                short=re.search(r'(?:贵司|您(?:的|们)?公司|你们公司|门店招牌)(?:的)?(?:简称|名字|名称)?(?:是|叫)[“「]?([\u4e00-\u9fffA-Za-z0-9]{2,16}?)[”」]?(?:对吗|是吗|吗|是吧)[？?。]?$',quote)
                if short:
                    current.append(short[1])
                    mentions.append(dict(ev,name=short[1],kind='销售提出的名称',current_names=[]))
            alternative=re.search(r'还是([\u4e00-\u9fff]{2,10}?)(?:吗|呢)[？?。]?$',quote)
            if current and alternative and alternative[1] not in current:
                current.append(alternative[1])
                mentions.append(dict(ev,name=alternative[1],kind='销售提出的名称',current_names=[]))
            tail=re.split('[，,。；;]',quote.rstrip('。'))[-1].strip()
            names_in_question=any(n in tail for n in current)
            ask=bool(re.search('这家|这一家|这家公司|这个公司',tail) and ASK.search(tail)) or bool(
                current and (re.fullmatch(r'(?:对吗|对吧|是吧|是吗)[？?]?',tail) or
                             names_in_question and re.search('吗|确认|是不是|是吧|对吧|？|[?]',tail)))
            if current:
                active=list(dict.fromkeys((previous if re.match(r'(?:还是|或者|或是)',quote) else [])+current))
                historical=[]
            elif not former and not (ask and re.search('这家|这家公司|这个公司',quote)):
                active=[]
            ambiguous=len(active)>1 or bool(re.search(r'还是[^，。？]{1,12}(?:吗|呢|？)',quote))
            continuity=bool(historical and i-historical_turn<=4 and '执照' in quote and
                            re.search('原来|之前|旧号|以前',quote) and re.search('现在|还是|变',quote))
            if continuity:
                active=historical.copy()
            pending=(ev,list(active),ask,ambiguous,continuity) if active and (current or former or ask or continuity) else None
        elif role=='客户' and pending:
            question,names,ask,ambiguous,continuity=pending
            reply=quote.strip('。！!?？，, ')
            if continuity:
                strength='当前延续待核对'
                if re.fullmatch(r'(?:对[，, ]*)?(?:营业执照|执照|主体)?(?:没变|没有变|没换|没有换)',reply):
                    strength='明确确认'
            elif re.search(r'(?:原来|以前|之前|旧).{0,5}(?:账号|帐号|号).{0,3}(?:对|没错)$',reply) and not re.search('不对|不确定',reply):
                strength='确认旧账号'
                historical=list(names)
                historical_turn=i
            elif re.search('不确定|不知道|说不清|不清楚',reply):
                strength='无法确认'
            elif re.search('不是|不对',reply):
                strength='否认'
            elif re.fullmatch(r'(?:对[，, ]*)?(?:就是这家|就是我们(?:公司)?|是我们公司|没错)[的了]?',reply) or (ask and reply in ('对','是的','对的')):
                strength='明确确认'
            elif ask and re.fullmatch(r'嗯+[啊嗯]*',reply):
                strength='弱确认'
            elif re.fullmatch(r'[嗯哦噢啊]+',reply):
                strength='仅表示听到'
            else:
                strength='未确认'
            if ambiguous and strength in ('明确确认','弱确认'):
                strength='指代不清'
            answers.append(dict(names=names,question=question,response=ev,strength=strength,ambiguous=ambiguous))
            if continuity:
                answers[-1]['scope']='旧账号主体是否延续至当前'
            pending=None
        else:
            pending=None
            active=[]
    # A repeated standalone name supplies a boundary in unpunctuated ASR text.
    names={m['name'] for m in mentions}
    normalized={n:next((s for s in sorted(names,key=len,reverse=True) if n.endswith('是'+s)),n) for n in names}
    for m in mentions:
        m['name']=normalized[m['name']]
        m['current_names']=[normalized[n] for n in m['current_names']]
    for a in answers:
        a['names']=[normalized[n] for n in a['names']]
    return mentions,answers


def apply_dialogue(lead,meta,text,segments=None,public_lookup=False):
    mentions,answers=dialogue(text,segments)
    trade,facts=trade_context(text,segments)
    mentions.extend(trade)
    proposed=[h for h in meta.get('identity_hints',[]) if h['relation']=='销售提名' and h['speaker']=='销售']
    for item in [*meta.get('business_mentions',[]),*proposed]:
        if not any(m['name']==item['name'] and m['turn']==item['turn'] for m in mentions):
            ev=item['spans'][0]
            mentions.append(dict(ev,turn=item['turn'],speaker='销售',quote=item['quote'],name=item['name'],
                                 kind='通话提名，未核实',current_names=[]))
    blocked={h['name'] for h in meta.get('identity_hints',[]) if h['relation'] in NON_CUSTOMER}
    blocked.update(m['name'] for m in mentions if not usable_name(m['name']))
    if meta.get('contract_title'):
        return
    mentions=[m for m in mentions if m['name'] not in blocked]
    trade=[m for m in trade if m['name'] not in blocked]
    answers=[a for a in answers if not blocked.intersection(a['names'])]
    if not mentions:
        return
    names=list(dict.fromkeys(m['name'] for m in mentions))
    def field_evidence(ev,source,joint):
        out=dict(speaker='customer' if ev['speaker']=='客户' else 'sales',quote=ev['quote'],source=source,joint_evidence=joint)
        if 'segment_id' in ev:
            out['spans']=[{k:ev[k] for k in ('segment_id','start','end')}]
        return out
    primary={m['name'] for m in trade if m['kind']=='销售复述留资称呼'}
    lines=text.splitlines()
    registrations=[]
    for m in mentions:
        i=m['turn']
        if i+1>=len(lines) or len({x['name'] for x in mentions if x['turn']==i})!=1:
            continue
        who,_,reply=lines[i+1].replace(':','：',1).partition('：')
        if (who=='客户' and m['kind'] in ('销售提出的名称','通话提名，未核实')
                and not re.search('旧|之前|曾用|原来|以前|还是|或者|电话|地址|合作方|负责人|法人|登记|加盟',m['quote'])
                and re.fullmatch(r'[，,。 ]*(?:是|就是|指的?是)?(?:这家(?:公司)?|这个|这一家)?(?:吗|对吗|对吧|是吧)[?？。 ]*',
                                 m['quote'].split(m['name'],1)[-1])
                and re.fullmatch(r'(?:[，,。！ ]*(?:对[的呀啊]?|没错|是的|是这家|是这个|就是这家))+[哦啊。！ ]*',reply)
                and not any(a['question']['turn']==i and a['strength']!='未确认' for a in answers)):
            response=dict(turn=i+1,speaker=who,quote=reply)
            if segments and len(segments)==len(lines):
                s=segments[i+1]
                response.update(segment_id=s.get('segment_id',i+1),start=s['start'],end=s['end'])
            answers[:]=[a for a in answers if a['question']['turn']!=i]
            answers.append(dict(names=[m['name']],question=m,response=response,
                                strength='明确确认',ambiguous=False))
        if (who!='客户' or m['kind']=='声称曾用名' or
                not re.search(r'登记.{0,12}[吗吧？?]',m['quote']) or
                not re.search(r'(?:就|请|可以|你).{0,5}登记(?:这|该|它)',reply)
                or re.search('不|别|没|还是|或者|[？?]',reply)):
            continue
        answer=dict(turn=i+1,speaker=who,quote=reply)
        if segments and len(segments)==len(lines):
            s=segments[i+1]
            answer.update(segment_id=s.get('segment_id',i+1),start=s['start'],end=s['end'])
        registrations.append(dict(names=[m['name']],question=m,response=answer,
                                  strength='同意登记',ambiguous=False))
    answers.extend(registrations)
    if len(primary)==1:
        for field,key in [('地区','area'),('行业','industry')]:
            usable=[f for f in facts if f['field']==field]
            if field=='地区' and any(f['basis']=='客户说明' for f in usable):
                usable=[f for f in usable if f['basis']=='客户说明']
            if len({f['value'] for f in usable})==1 and lead[key] in ('',usable[0]['value']):
                f=usable[0]
                ev=f['response'] or f['question']
                lead[key]=f['value']
                meta['evidence'][key]=field_evidence(ev,f['basis'],f)
        if not lead['company_name'] and not registrations and not any(
                a['strength'] in ('否认','无法确认') for a in answers):
            m=next(m for m in trade if m['kind']=='销售复述留资称呼')
            lead['company_name']=meta['company_raw']=m['name']
            meta['evidence']['company_name']=field_evidence(m,m['kind'],m)
    searches={}
    rows=external_candidates(names,lead['area'],lead['industry'],public_only=meta['mode']=='example')
    if public_lookup:
        fresh=set()
        for name in names:
            if name in meta.get('source_lookups',{}):
                searches[name]=meta['source_lookups'][name]
                continue
            if meta.get('szse_lookup',{}).get('query')==name:
                searches[name]=meta['szse_lookup']
                continue
            found,searches[name]=lookup_szse(name)
            fresh.update(r['source'] for r in found)
        rows=external_candidates(names,lead['area'],lead['industry'],public_only=meta['mode']=='example')
        for row in rows:
            if row['source'] in fresh:
                row['retrieval_mode']='本次联网'
    from enterprise import directory_candidates
    from registry import domestic_candidates
    from storage import candidates
    extra=[name for name in names if name not in meta.get('company_queries',[])]
    if extra:
        meta.setdefault('company_queries',[]).extend(extra)
        rows.extend(domestic_candidates(*extra,area=lead['area'],industry=lead['industry']))
        if meta['mode']=='model':
            rows.extend(directory_candidates(extra,lead['area'],lead['industry'])[0])
        for name in extra:
            rows.extend(dict(r,auto_match=False) for r in candidates(name,lead['area'],lead['industry'],meta['mode']))
    existing={(r['source'],r['legal_name']) for r in meta['candidates']}
    meta['candidates'].extend(r for r in rows if (r['source'],r['legal_name']) not in existing)
    conflict=any(set(a['names']) & set(b['names']) and a['strength'] in ('否认','无法确认')
                 and b['strength'] in ('明确确认','弱确认') for a in answers for b in answers)
    relations=[]
    for mention in mentions:
        if mention['kind']=='声称曾用名':
            proof=[r['source'] for r in rows if r['legal_name'] in mention['current_names']
                   and mention['name'] in (r.get('former_names') or [])]
            for old in rows:
                if old['legal_name']!=mention['name'] or not re.fullmatch('[0-9A-Z]{18}',old.get('credit_code') or ''):
                    continue
                for current in rows:
                    if current['legal_name'] in mention['current_names'] and current.get('credit_code')==old['credit_code']:
                        proof.extend([current['source'],old['source']])
            relations.append(dict(current=mention['current_names'],former=mention['name'],sources=proof,
                                  status='外部资料支持同一主体' if proof else '曾用名关系未核实'))
    meta['company_dialogue']=dict(mentions=mentions,answers=answers,searches=searches,relations=relations,conflict=conflict,context_facts=facts,
                                  comparison={'names':names,'area':lead['area'],'industry':lead['industry'],
                                              'surname_check':'姓氏仅供本地核对；深市公司资料不含负责人姓氏比对'})
    reasons=meta['review_reasons']
    # A possible embedded answer in a neighbouring sales/uncertain segment is a
    # listening cue only. Never reassign a speaker or certify an identity here.
    cues=[]
    for mention in mentions:
        i=mention['turn']
        if i+1>=len(lines) or not re.search('吗|对吧|是吧|[？?]',mention['quote']):
            continue
        who,_,reply=lines[i+1].replace(':','：',1).partition('：')
        if who=='客户' or not reply or not re.search(r'(?:^|[，,。 ])(?:对[呀啊的]?|是的|没错|不是|不对)(?:[，,。！ ]|$)',reply):
            continue
        loc=dict(turn=i+1,speaker=who,quote=reply)
        if segments and len(segments)==len(lines):
            s=segments[i+1]
            loc.update(segment_id=s.get('segment_id',i+1),start=s['start'],end=s['end'])
        cues.append(dict(question=mention,possible_reply=loc))
        reasons.append(f"企业提名后段 {loc.get('segment_id',i+1)} 可能混有不同发言人，请回听确认，未视为客户答复。")
    meta['company_dialogue']['speaker_cues']=cues
    if trade and any(f['field']=='名称用字' for f in facts):
        reasons.append('留资称呼与后续纠字存在同音歧义；地点和行业的回应未确认法定名称。')
    historical=[a for a in answers if a['strength']=='确认旧账号']
    if (registrations and len({a['names'][0] for a in registrations})==1 and not lead['company_name']
            and not conflict and not any(a['strength'] in ('否认','无法确认','明确确认') for a in answers)):
        registration=registrations[0]
        lead['company_name']=meta['company_raw']=registration['names'][0]
        meta['evidence']['company_name']=field_evidence(registration['response'],'同意登记，签约主体待核',registration)
        reasons.append('客户同意以该名称登记，不代表当前签约主体或登记关系已经核实。')
    if historical:
        meta['company_identity']={'historical_names':list(dict.fromkeys(n for a in historical for n in a['names'])),
                                  'historical_evidence':historical,'current_association':'待核对'}
        reasons.append('旧账号称呼已被提及，请区分旧账号主体、当前主体及工商登记名。')
    confirmed={a['names'][0] for a in answers if a['strength']=='明确确认' and len(a['names'])==1}
    if len(confirmed)==1 and not conflict and not lead['company_name'] and not any(
            a['strength']=='指代不清' for a in answers):
        lead['company_name']=next(iter(confirmed))
        if historical:
            meta['company_identity'].update(current_association='对话明确确认（机器判断）',current_name=lead['company_name'])
        answer=next(a for a in answers if a['strength']=='明确确认' and a['names']==[lead['company_name']])
        meta['evidence']['company_name']={'speaker':'customer','quote':answer['response']['quote'],
            'source':'销售提名与客户明确确认的联合证据','joint_evidence':answer}
    reasons.append('销售提出了企业候选，请核对问答指代与来电主体。')
    if trade or (lead['company_name'] and meta['evidence'].get('company_name',{}).get('joint_evidence')):
        meta['缺失字段']=[k for k in meta.get('缺失字段',[]) if not lead.get(k)]
        reasons[:]=[s for s in reasons if not s.startswith(('信息完整度 ','缺少有客户原话支持的关键信息：'))]
        missing=[label for k,label in [('company_name','企业称呼'),('area','地区'),('demand_summary','客户需求'),('phone','联系电话')] if not lead[k]]
        if missing:
            reasons.append('缺少有客户原话支持的关键信息：'+'、'.join(missing))
        lead['confidence_score']=round(.2*(4-len(missing))+.2*bool(meta.get('legal_name')),2)
        if lead['confidence_score']<.8:
            reasons.append(f"信息完整度 {lead['confidence_score']:.2f}，低于审核阈值 0.80。")
    if conflict:
        reasons.append('企业确认有冲突：同一候选既有否认或不确定回应，也有确认回应。')
    if any(a['ambiguous'] for a in answers):
        reasons.append('部分问句包含多个备选称呼，需回听确定指代。')
    if any(not r['sources'] for r in relations):
        reasons.append('销售声称的曾用名关系缺少外部登记佐证。')
    lead['need_human_review']=True


def record_continuity_review(lead,meta,*,name,response_start,finding):
    """Attach a supplied listening finding to one timestamped continuity exchange."""
    identity=meta['company_identity']
    answers=[a for a in meta['company_dialogue']['answers'] if a.get('scope')=='旧账号主体是否延续至当前'
             and a['names']==[name] and a['response'].get('start')==response_start]
    if len(answers)!=1 or name not in identity['historical_names'] or not finding.strip():
        raise ValueError('回听结论与旧账号、提名或回应片段不一致')
    answer=answers[0]
    identity.update(current_association='人工回听确认延续',current_name=name,
                    human_evidence={'source':'用户人工回听','finding':finding,'exchange':answer,
                                    'recording':dict(meta['recording'])})
    lead['company_name']=name
    meta['evidence']['company_name']={'source':'销售提名及用户回听确认的主体延续','speaker':'sales',
        'quote':next(m['quote'] for m in meta['company_dialogue']['mentions'] if m['name']==name),
        'joint_evidence':identity['human_evidence']}
    meta['缺失字段']=[k for k in meta.get('缺失字段',[]) if k!='company_name']
    reasons=[]
    for reason in meta['review_reasons']:
        if reason.startswith(('销售提出了企业候选','旧账号称呼已被提及','信息完整度 ')):
            continue
        if reason.startswith('缺少有客户原话支持的关键信息：'):
            missing=[s for s in reason.split('：',1)[1].split('、') if s!='企业称呼']
            if not missing:
                continue
            reason='缺少有客户原话支持的关键信息：'+'、'.join(missing)
        reasons.append(reason)
    lead['confidence_score']=round(.2*sum(bool(lead[k]) for k in ('company_name','area','demand_summary','phone'))+
                                   .2*bool(meta.get('legal_name')),2)
    if lead['confidence_score']<.8:
        reasons.append(f"信息完整度 {lead['confidence_score']:.2f}，低于审核阈值 0.80。")
    meta['review_reasons']=reasons+['当前门店关联已人工核对，通话称呼的工商登记写法仍需独立核验。']
