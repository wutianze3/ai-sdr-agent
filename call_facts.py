"""Project accepted turn evidence into SQL fields without treating model prose as proof."""
import re
from models import Evidence,FACT_FIELDS

VERSION='facts-4.4-replay'
LABELS={'decision':'决策权限','urgency':'紧迫性','risk':'采购风险','assessment_window':'评估时间（非开通承诺）','background':'业务背景','benefit':'期望收益','learning':'学习兴趣','purchase_plan':'采购计划',
        'condition':'购买条件','pain':'现有痛点','demand':'功能需求','service':'售后','renewal':'续费',
        'replacement':'更换意愿','objection':'异议','uncertain':'待核对','sales_offer':'销售建议'}
BASIS={'background':'activity','benefit':'desired_outcome','learning':'study','purchase_plan':'purchase',
       'condition':'prerequisite','demand':'capability','pain':'current_obstacle','timeline':'scheduled',
       'replacement':'switch','evaluation':'comparison','budget':'funding'}
_CHARGE=re.compile(r'太贵|贵了|贵啊|嫌贵|接受不了|超预算|不划算|还要收费|还得.*钱|每年.{0,8}(?:交|付|收).{0,10}(?:贵|不|啊|吗)|年费.{0,5}(?:贵|接受不了)')
_LEGACY=re.compile(r'到期|过期')
_PURCHASE=re.compile(r'(?:到期后|到期就|到期再).{0,8}(?:购买|换|续费|开通)')


def sanitized(raw):
    clean=dict(raw)
    rejected=[]
    for group in ('fields','signals','evidence'):
        data=raw.get(group,{})
        clean[group]={}
        if not isinstance(data,dict):
            rejected.append(dict(field=group,reason='字段组格式错误'))
            continue
        for k,v in data.items():
            try:
                if group=='fields':
                    if k not in FACT_FIELDS or not isinstance(v,str):
                        raise ValueError()
                else:
                    segment_id=v.get('segment_id') if isinstance(v,dict) else None
                    v=Evidence.model_validate(v).model_dump()
                    if type(segment_id) is int:
                        v['segment_id']=segment_id
                clean[group][k]=v
            except ValueError:
                rejected.append(dict(field=group+'.'+k,reason='字段类型、引文或角色格式无效'))
    for k in ('brand_name','company_raw','legal_name'):
        if not isinstance(clean.get(k,''),str):
            clean[k]=''
            rejected.append(dict(field=k,reason='名称不是文本'))
    try:
        clean['rejection']=Evidence.model_validate(raw.get('rejection',{})).model_dump()
    except ValueError:
        clean['rejection']={}
        rejected.append(dict(field='rejection',reason='否定证据格式无效'))
    return clean,rejected


def project(turns,signals,fields,evidence,raw,events,span,rejected):
    parts=[re.split('[:：]',line,maxsplit=1) for line in turns.splitlines()]
    facts=[]
    actions=[]
    def bind(i,quote):
        return dict(segment_id=span(i)['segment_id'],quote=quote,spans=[span(i)],
                    speaker='customer' if parts[i][0]=='客户' else 'sales')
    def locate(q,segment_id=None):
        hits=[i for i,p in enumerate(parts) if len(p)==2 and p[0]=='客户' and q and q in p[1]]
        if segment_id is not None:
            hits=[i for i in hits if span(i)['segment_id']==segment_id]
        elif len(hits)>1 and len(q)>=5 and all(parts[i][1].strip()==q for i in hits):
            hits=hits[:1]
        return hits[0] if len(hits)==1 else None
    def add(kind,i,q):
        if (kind,i,q) not in {(f['kind'],f['turn'],f['quote']) for f in facts}:
            facts.append(dict(kind=kind,turn=i,**bind(i,q)))
    for key,signal in signals.items():
        i=locate(signal.quote,raw['signals'].get(key,{}).get('segment_id'))
        if i is not None:
            add(key,i,signal.quote)
    for item in raw.get('demand_facts',[]) if isinstance(raw.get('demand_facts'),list) else []:
        q=item.get('quote') if isinstance(item,dict) else ''
        i=locate(q,item.get('segment_id')) if isinstance(q,str) else None
        if i is None or item.get('speaker')!='customer' or re.fullmatch(r'[哦嗯对行好可啊以的，。！ ]+',q):
            rejected.append(dict(field='demand_facts',reason='需求引文缺少唯一客户句段'))
        else:
            add('demand',i,q)
    for i,p in enumerate(parts):
        if len(p)!=2:continue
        role,q=p
        if role=='客户' and (_CHARGE.search(q) or re.search(r'(?:按年|年费|包年|收费).{0,16}(?:不太|不大|不)(?:合适|划算|接受)',q)):
            add('收费异议',i,q)
        if role=='客户' and _LEGACY.search(q) and not _PURCHASE.search(q):
            add('既有账号期限',i,q)
        if role=='客户' and i and len(parts[i-1])==2 and parts[i-1][0]=='客户' and signals['pain'].quote and signals['pain'].quote in q and re.search(r'竞品|友商|别家|旧软件|另一款|用.{1,10}出来',parts[i-1][1]):
            add('前文谈及其他方案，痛点对象待核',i,q)
            facts[-1]['context']=bind(i-1,parts[i-1][1])
        if role=='销售' and re.search(r'报价|价格|收费|一年|年费',q) and re.search(r'元|块|千|万',q):
            add('销售报价',i,q)
        if role=='销售' and re.search(r'加.{0,5}微信|发.{0,6}(?:资料|报价)|安排.{0,12}(?:试用|演示)',q):
            actions.append(dict(kind='销售建议',**bind(i,q)))
    accepted=[]
    for event in events:
        i,q=event['turn'],event['quote']
        j=event['sales_turn']
        category='双方同意' if j is not None or event['key']=='next_step' and re.search('约好|约定|说定|商定',q) else '客户请求'
        obj=dict(kind=category,signal=event['key'],**bind(i,q))
        if j is not None:
            obj['proposal']=bind(j,event['sales_context'])
        actions.append(obj)
        action=q
        if j is not None:
            offer=event['sales_context']
            if event['key']=='passive_contact':
                action=next((v for word,v in [('微信','加微信'),('资料','发送资料'),('电话','电话联系')] if word in offer),offer)
            else:
                action=offer
        label=category+'：'+action.strip('。 ')
        if label not in accepted:accepted.append(label)
    # Fold validated atoms into one readable summary; every clause retains its own source.
    atoms=[f for f in facts if f['kind'] in ('demand','pain','replacement') and not
           (f['kind']=='replacement' and not re.search('换|替代|重[新办]',f['quote']))]
    old=evidence.get('demand_summary',{})
    summary_ev=raw['evidence'].get('demand_summary',{})
    q=summary_ev.get('quote','')
    i=locate(q)
    if i is not None and summary_ev.get('speaker')=='customer' and re.search(r'我.{0,6}(?:需要|想要|想用|希望)|用来|要解决|满足不了|做不了',q):
        add('demand',i,q)
        atoms.append(dict(kind='demand',**bind(i,q)))
    if fields['demand_summary'] and locate(old.get('quote','')) is not None and not re.fullmatch(r'[\d一二两三四五六七八九十]+[位人个]吧?[。！]?',fields['demand_summary']):
        atoms.insert(0,dict(kind='demand',**bind(locate(old['quote']),old['quote'])))
    clauses=list(dict.fromkeys(('使用困难：' if f['kind']=='pain' else '更换意愿：' if f['kind']=='replacement' else '需求：')+f['quote'].strip('。 ') for f in atoms))
    fields['demand_summary']='；'.join(clauses)
    evidence['demand_summary']=dict(quote=atoms[0]['quote'] if atoms else '',speaker='customer' if atoms else 'unknown',
                                    facts=atoms,spans=[s for f in atoms for s in f['spans']])
    fields['next_action']='；'.join(accepted)
    if raw['fields'].get('next_action') and not accepted:
        rejected.append(dict(field='next_action',value=raw['fields']['next_action'],reason='未定位客户请求或相邻同意问答，销售建议单列'))
    chosen=[a for a in actions if a['kind']!='销售建议']
    evidence['next_action']=dict(quote=chosen[0]['quote'] if chosen else '',speaker='customer' if chosen else 'unknown',
                                 facts=chosen,spans=[s for a in chosen for s in a['spans']])
    if not chosen:
        actions.append(dict(kind='系统建议',quote='核对是否愿意约定下一步',spans=[]))
    return facts,actions

def followup_pair(kind, fact, refs, rows, span):
    """Bind the requested act to the actual full exchange, independent of model ref order."""
    from scoring import _ACCEPT, _UNCERTAIN, _DELIVERABLE, _AGREED, _WHEN, contact_proposal, material_proposal
    if fact['speaker']=='sales':
        responses=[r for r in refs if r['speaker']=='customer' and r['turn']==fact['turn']+1]
        if len(responses)!=1:
            raise ValueError('销售提议缺少相邻客户回应')
        reply=responses[0]
        refs=[fact]
        fact=reply
    answer=rows[fact['turn']][2].strip()
    sale=next((r for r in refs if r['speaker']=='sales' and r['turn']==fact['turn']-1),None)
    if _UNCERTAIN.search(answer) or re.search(r'不行|不对|拒绝|没同意|不可以|不安排|不接受',answer):
        raise ValueError('回应有否定或附带条件，不能确认行动')
    # A proposal can span several ASR segments. A closing assent supports only
    # the unconditional contact, never a subsequent conditional purchase.
    i=fact['turn']
    if (_ACCEPT.fullmatch(answer.strip(' 。！!；;')) and i and rows[i-1][0]=='销售'
            and re.fullmatch(r'(?:好吧|好吗|行吗|可以吗|可以吧|行吧)[？?。！]*',rows[i-1][2])):
        offers=[r for r in refs if r['speaker']=='sales' and 2<=i-r['turn']<=5
                and contact_proposal(rows[r['turn']][2])]
        if len(offers)==1:
            start=offers[0]['turn']
            between=rows[start:i-1]
            if (all(role=='销售' for role,_,_ in between)
                    and not any(re.search(r'[?？]|还是|或者|取消|不用|不要|不加|是否|请问|对吗|在哪|哪位',q) for _,_,q in between)
                    and not re.search('如果|假如|有需要',between[0][2])):
                block=[dict(turn=j,quote=rows[j][2],speaker='sales',segment_id=span(j)['segment_id'],spans=[span(j)])
                       for j in range(start,i)]
                return 'passive_contact',dict(fact,quote=answer,scope_review=True),block,'同意联系或收取资料，其他条件待确认'
    if not sale:
        if kind=='next_step' and _AGREED.search(answer) and _DELIVERABLE.search(answer) and not re.search('[？?]',answer):
            return kind,dict(fact,quote=answer),[],answer
        raise ValueError('双方约定缺相邻销售提议证据')
    proposal=rows[sale['turn']][2].strip()
    sale=dict(sale,quote=proposal)
    short=bool(_ACCEPT.fullmatch(answer.strip(' 。！!；;')))
    if short and (re.search('还是|或者|如果|是否已经|有没有|请问.*(?:哪|谁|几)|(?:在哪|哪个|多少|什么|对吗|是吧)[^，。？]*[？?]$',proposal) or len(re.findall('[？?]',proposal))>1):
        raise ValueError('短答涉及多个选项或条件，承诺对象待核')
    if not short and not re.search(r'可以|同意|没问题|好的|就按|就定|约好|安排|发我|发给我|加我',answer):
        raise ValueError('未找到对具体提议的肯定回应')
    contact=contact_proposal(proposal)
    if (kind=='passive_contact' and short and not contact and
            re.search(r'(?:报价|费用|价格)(?:表|清单|明细)?.{0,6}发(?:送)?(?:给)?[您你]',proposal)
            and not re.search('已经|收到|上次|发过|如果|还是|不发|不能|别发|不要|未发|没发|是否',proposal)):
        return kind,dict(fact,quote=answer),[sale],'同意接收价格资料，未确认采购'
    concrete=(_DELIVERABLE.search(proposal) and (re.search(r'安排|约|发|开通|开始|定在',proposal) or _WHEN.search(proposal))
              and not re.search(r'有需要|如果|假如|不安排|不提供|不支持|不约|不发|上次|已经',proposal))
    if contact and (short or not concrete):
        kind='passive_contact'
        label='接收资料' if material_proposal(proposal) else '同意联系或接收资料'
    elif concrete and kind=='next_step':
        label='销售提议「'+proposal+'」客户回应「'+answer+'」'
    else:
        raise ValueError('销售前问不足以证明联系或具体推进安排')
    return kind,dict(fact,quote=answer),[sale],label


def proposal_window(fact, rows, span):
    """Recover a bounded sales turn split by ASR. Reject unrelated questions or uncertain speakers."""
    from scoring import _WHEN, _UNCERTAIN
    i=fact['turn']
    reply=rows[i][2]
    if fact['speaker']!='customer' or not _WHEN.search(reply) or _UNCERTAIN.search(reply) or re.search('不行|没空|没时间|取消|不可以|不能|不用',reply):
        return None
    parts=[]
    for j in range(i-1,max(-1,i-5),-1):
        role,_,text=rows[j]
        if role!='销售':
            break
        if re.search('还是|或者|培训|教程|售后|已经|上次|以前|取消|不安排',text):
            return None
        if len(re.findall('[？?]',text))>1:
            return None
        if re.search('[？?]',text) and not re.search('时间|方便|哪天|什么时候|几点|演示|试用|体验',text):
            return None
        parts.insert(0,j)
        if re.search('哪天|什么时候|什么时间|几点|何时|时间.*方便',text):
            break
    proposal=''.join(rows[j][2] for j in parts)
    if not (re.search('试用|演示|体验',proposal) and re.search('哪天|什么时候|什么时间|几点|何时|时间.*方便',proposal)):
        return None
    after=rows[i+1][2] if i+1<len(rows) and rows[i+1][0]=='销售' else ''
    if not re.search('应该|可能|大概|暂定|再约|再定|再确认',reply+after):
        return None
    if re.search('再约|再定|再确认',after):
        parts.append(i+1)
    return [dict(turn=j,speaker='sales',quote=rows[j][2],spans=[span(j)],segment_id=span(j)['segment_id']) for j in parts]


def semantic_projection(items, turns, span, rejected):
    """Validate references independently. Model supplies meaning, rules bind it to speakers."""
    from scoring import DIMENSIONS,_NOISE,assessment_only,ASSESSMENT
    rows=[line.replace(':','：',1).partition('：') for line in turns.splitlines()]
    facts=[]
    signals={key:Evidence() for key in DIMENSIONS}
    anchors={}
    contexts={}
    events=[]
    def reference(ref):
        if not isinstance(ref,dict):raise ValueError('证据不是对象')
        i,q=ref.get('line'),ref.get('quote')
        if type(i)!=int or not 0<=i<len(rows):raise ValueError('段号越界')
        role,_,text=rows[i]
        if role not in ('客户','销售') or _NOISE.search(text):raise ValueError('角色或主通话归属待核')
        if not isinstance(q,str) or not q.strip() or q not in text:raise ValueError('引文与指定段不符')
        return dict(turn=i,quote=q,speaker='customer' if role=='客户' else 'sales',spans=[span(i)],segment_id=span(i)['segment_id'])
    def position(item):
        ref=item.get('ref') if isinstance(item,dict) else None
        return ref['line'] if isinstance(ref,dict) and type(ref.get('line')) is int else -1
    for item in sorted(items,key=position):
        try:
            if not isinstance(item,dict):raise ValueError('事实格式错误')
            kind=item.get('kind')
            if kind not in (*DIMENSIONS,*LABELS,'condition','objection','service','renewal','sales_offer','uncertain'):raise ValueError('未知事实类型')
            fact=reference(item.get('ref'))
            refs=[]
            for ref in item.get('context',[]):
                try:
                    refs.append(reference(ref))
                except ValueError as exc:
                    rejected.append(dict(field='facts.context',value=str(ref),reason=str(exc)))
            # A later turn may clarify a fact. Only an earlier sales turn can be its proposal.
            status=item.get('status')
            basis=item.get('basis')
            quote=fact['quote']
            direct_request=False
            if status=='explicit' and fact['speaker']=='customer':
                from scoring import _UNCERTAIN, _REQUEST, _CHANNEL, contact_proposal
                i=fact['turn']
                full=rows[i][2]
                prior=rows[i-1][2] if i and rows[i-1][0]=='销售' else ''
                # Reconcile the speech act only within a model-cited customer fact.
                # A direct request stands alone. Assent still requires a proposal.
                if (kind in ('passive_contact','active_contact') and not contact_proposal(prior) and
                        not _UNCERTAIN.search(full) and not re.search('拒绝|不发|不让|别给|不方便|发过|已经|收到|同意|可以加|不要|别再|没让|不用|不能加|不愿|不方便|他说|她说',full)
                        and re.search(r'(?:请|麻烦|你|您|帮我|给我|发我|加我).{0,8}(?:加|发|给|提供|联系|打电话)|(?:发我|加我|给我)',quote)
                        and ((_REQUEST.search(quote) and _CHANNEL.search(quote)) or
                             re.search(r'(?:发|给|提供).{0,10}(?:费用|价目|报价|价格|方案|资料)',quote))):
                    kind='active_contact'
                    direct_request=True
                    refs=[r for r in refs if r['speaker']=='sales' and r['turn']==i+1]
                    item=dict(item,summary=quote)
                if (kind=='demand' and item.get('purpose')=='purchase' and basis=='other' and not _UNCERTAIN.search(full)
                        and re.search(r'(?:我|我们)(?:想|希望|要|打算)(?:先)?(?:试一下|试试|试用|体验)',quote)
                        and not re.search('如果|还不|没想|不想|[？?]',quote)):
                    kind='trial_request'
                    item=dict(item,summary=quote)
            if kind=='replacement' and re.search(r'换(?:个|一下|一位|其他)?(?:人|销售|客服|对接人|业务员)',quote):
                kind='service'
                basis='other'
                rejected.append(dict(field='replacement',value=quote,reason='更换服务人员不构成更换产品的证据'))
            if (kind in ('timeline','assessment_window','purchase_plan') and fact['speaker']=='customer'
                    and status!='negated' and assessment_only(rows[fact['turn']][2])):
                if kind!='assessment_window':
                    rejected.append(dict(field=kind,value=item.get('summary'),reason=ASSESSMENT))
                facts.append(dict(fact,kind='assessment_window',summary=rows[fact['turn']][2],
                                  quote=rows[fact['turn']][2],context_refs=refs,status='uncertain',basis='assessment'))
                continue
            if kind=='assessment_window':
                raise ValueError('评估语气或角色未核实')
            if kind=='timeline' and not re.search(r'(?:[一二三四五六七八九十两几半\d]+|今|明|昨|后|这|本|下|当|上|近)(?:个)?(?:年|季度|月|周|星期|礼拜|日|号|天|小时|分钟|点)|(?:周|星期|礼拜)[一二三四五六日天末]|今晚|明早|月底|月初|年底|节前|节后|[0-9]+[:/.-][0-9]+',quote):
                raise ValueError('客户时间引文缺少可定位的日期或时间范围，紧迫程度单独待核')
            if kind=='demand' and refs and any(rows[i][0]=='销售' and re.search('[？?]',rows[i][2])
                    for i in range(max(r['turn'] for r in refs)+1,fact['turn'])):
                raise ValueError('提议后还有其他问题，回应指代待核')
            if kind=='demand' and re.search(r'没有特定|没有要求|不需要|无要求',quote):
                raise ValueError('否定或无限定要求，不计正向需求')
            if kind=='demand' and not status and not basis and not refs and len(quote.strip('。！'))>=5 and not re.search(r'[？?]|不|没有|可能|如果',quote):
                # Old schemas have no certainty labels. Allow only a standalone extractive clause.
                label=item.get('summary','')
                if isinstance(label,str) and quote.strip('。！') in label:
                    status,basis='explicit','capability'
                    item=dict(item,summary=quote)
            if status=='negated':
                facts.append(dict(fact,kind='否定表态',proposed_kind=kind,context_refs=refs))
                continue
            if status=='conditional' and fact['speaker']=='customer':
                if kind in ('purchase_plan','paid_interest') and item.get('purpose')=='purchase':
                    facts.append(dict(fact,kind='condition',proposed_kind=kind,summary=quote,
                                      context_refs=refs,status=status,basis='prerequisite'))
                    continue
                if (kind=='price_inquiry' and fact['speaker']=='customer' and re.search('[？?]',quote)
                        and not re.search('如果|假如|要是|才问',quote)):
                    # Validate the question itself independently from the purchase condition.
                    status='explicit'
                    item=dict(item,summary=quote)
            if (kind=='uncertain' or status not in ('explicit','conditional') or
                    (status=='conditional' and kind!='condition') or
                    (kind in BASIS and basis!=BASIS[kind])):
                rejected.append(dict(field='facts',value=str(item),reason='分类或证据类型不明确，保留原话待核'))
                continue
            if kind=='price_inquiry':
                from scoring import price_evidence
                if not price_evidence(quote):
                    raise ValueError('询问含义或功能，缺少收费、金额或计价问题')
            if kind in ('paid_interest','purchase_plan') and fact['speaker']=='customer':
                response=rows[fact['turn']][2].strip(' 。！')
                if re.fullmatch(r'(?:啊|哦|嗯)?[，, ]*(?:可以|行|能接受|接受|对|没问题)[啊呀]?',response):
                    sale=next((r for r in refs if r['speaker']=='sales' and r['turn']==fact['turn']-1),None)
                    if not sale or not re.search('付费|收费',sale['quote']) or not re.search('接受|愿意|可以',sale['quote']):
                        raise ValueError('短答未指向明确的付费方式，不能认定采购计划')
                    kind='paid_interest'
                    refs=[sale]
                    item=dict(item,summary='接受付费模式，金额和采购决定未确认')
                elif kind=='paid_interest' and (re.search('不|没|如果|假如|[?？]',response) or not re.search(r'(?:接受|可以|愿意).{0,6}(?:付费|收费)',quote)):
                    raise ValueError('缺少客户接受付费模式的证据')
            if kind in ('trial_window','next_step','trial_request'):
                window=proposal_window(fact,rows,span)
                if window:
                    refs=window
                    kind='trial_window'
                    item=dict(item,summary='客户提供体验时段「'+quote+'」，具体时间待确认')
                elif kind=='trial_window':
                    raise ValueError('体验意向与时段缺少连续问答支持')
            if kind in ('active_contact','trial_request') and fact['speaker']=='customer':
                from scoring import _ACCEPT,contact_proposal
                answer=rows[fact['turn']][2].strip()
                if (kind=='active_contact' and any(r['speaker']=='sales' and 0<fact['turn']-r['turn']<=3
                        and re.search(r'(微信号|手机号|电话号码).{0,6}(多少|哪个|哪一个|什么)',r['quote']) for r in refs)
                        and not re.search('联系我|加我|发我|给我',answer)):
                    raise ValueError('回答联系方式不代表主动要求跟进')
                if _ACCEPT.fullmatch(answer.strip(' 。！!；;')):
                    if not any(r['speaker']=='sales' and r['turn']==fact['turn']-1 and
                               contact_proposal(rows[r['turn']][2]) for r in refs):
                        raise ValueError('单独肯定答复不能证明主动要求联系或试用')
                    kind='passive_contact'
            if kind in ('next_step','passive_contact'):
                kind,fact,refs,action_label=followup_pair(kind,fact,refs,rows,span)
                if kind!=item['kind']:
                    rejected.append(dict(field=item['kind'],value=item.get('summary'),reason='仅同意联系或收取资料，未确认具体推进'))
                item=dict(item,summary=action_label)
                quote=fact['quote']
            if fact['speaker']!=('sales' if kind=='sales_offer' else 'customer'):raise ValueError('证据角色不符')
            if len(re.sub(r'[^\w]','',fact['quote']))<=2 and not refs:raise ValueError('短答缺上下文')
            label=item.get('summary')
            if not isinstance(label,str) or not label.strip():raise ValueError('缺少独立事实描述')
            sale=next((r for r in reversed(refs) if r['speaker']=='sales' and r['turn']<fact['turn']),None)
            if sale and kind in ('next_step','passive_contact'):
                if kind=='next_step' and len([c for c in re.split('[，,、。；;！？?]',sale['quote']) if c.strip()])>2:
                    raise ValueError('回应对应多分句提议，具体承诺对象待核')
                cited={r['turn'] for r in refs}
                if any(i not in cited for i in range(sale['turn']+1,fact['turn'])):
                    raise ValueError('回应与提议之间有未解释的发言')
            if kind=='demand' and sale and quote.endswith(('？','?')):
                raise ValueError('疑问句涉及销售提议，待确认具体功能边界')
            if kind in ('pain','demand','replacement','service','renewal','learning'):
                # A matching substring does not validate the direction or subject of a comparison.
                original=rows[fact['turn']][2]
                if ('版' in original+label and re.search('比较|相比|不如|更多|更少|较[多少大小高低]|丰富|不足',original+label)
                        and label.strip('。')!=original.strip('。')):
                    rejected.append(dict(field='demand_summary',value=label,reason='版本比较的对象与方向需核对，改用客户完整原话'))
                    label='客户原话「'+original+'」'
            fact.update(kind=kind,summary=label,context_refs=refs,status=status,basis=basis)
            facts.append(fact)
            if kind not in DIMENSIONS:continue
            sale=next((r for r in reversed(refs) if r['speaker']=='sales' and r['turn']<fact['turn']),None)
            purpose=item.get('purpose','legacy')
            if purpose not in ('purchase','service','learning','legacy'):
                purpose='unknown'
            fact['purpose']=purpose
            if kind=='trial_window' and purpose=='learning':
                nearby=[f for f in facts if f.get('kind')=='paid_interest' and f.get('purpose')=='purchase'
                        and 0<fact['turn']-f['turn']<=10]
                if nearby and not any(re.search('教程|培训|自学|售后',row[2]) for row in rows[nearby[-1]['turn']:fact['turn']+1]):
                    fact['purpose_conflict']='模型判为学习，近期付费意愿与体验排期支持售前评估，需复核'
                    purpose=fact['purpose']='purchase'
            if purpose not in ('purchase','legacy') and kind!='scale':
                fact['excluded_from_score']={'service':'仅售后处理','learning':'仅学习操作','unknown':'是否涉及采购待核'}[purpose]
            elif not signals[kind].quote:
                signals[kind]=Evidence(quote=fact['quote'],speaker='customer')
                anchors[kind]=fact['turn']
                if sale:
                    contexts[kind]=sale['quote']
                    anchors[kind+'_sales']=sale['turn']
                    if fact.get('scope_review'):
                        contexts[kind]=refs[0]['quote']
                        anchors[kind+'_turns']=[q['turn'] for q in refs]
                    if kind=='trial_window':
                        anchors[kind+'_turns']=[q['turn'] for q in refs]
                        contexts[kind]=' / '.join(q['quote'] for q in refs)
            if kind in ('active_contact','trial_request','passive_contact','next_step','trial_window'):
                if (purpose=='unknown' and not direct_request and kind=='active_contact'
                        and re.search('微信|电话|邮件',quote) and re.search('联系|对接|沟通',quote)
                        and re.search('[吗嘛？?]',quote) and not _UNCERTAIN.search(quote)):
                    events.append(dict(kind='联系渠道待确认',signal=kind,proposal={},
                                       **{k:v for k,v in fact.items() if k not in ('kind','summary')},summary=quote))
                    continue
                if purpose=='unknown' and not direct_request:
                    rejected.append(dict(field='next_action',value=label,reason='跟进对象待核，未写入确定行动'))
                    continue
                if purpose=='unknown':
                    fact['summary']=label+'（联系用途待核，不计购买意向）'
                if fact.get('scope_review'):
                    sale=dict(refs[0],quote=' / '.join(q['quote'] for q in refs),spans=[s for q in refs for s in q['spans']])
                if not any(e['turn']==fact['turn'] and e['signal']==kind for e in events):
                    events.append(dict(kind='待约时间' if kind=='trial_window' else '双方同意' if sale and kind in ('passive_contact','next_step') else '客户请求',**{k:v for k,v in fact.items() if k!='kind'},signal=kind,proposal=sale or {}))
        except (ValueError,TypeError) as exc:
            rejected.append(dict(field='facts',value=str(item),reason=str(exc)))
    return facts,signals,anchors,contexts,events


def location_evidence(raw,turns,span):
    value=raw['fields'].get('area','')
    ev=raw['evidence'].get('area',{})
    if not value or ev.get('speaker')!='customer':
        return None
    pieces=re.split(r'…+|[.]{3,}',ev['quote'])
    if len(pieces)==1:
        prefix=ev['quote'].strip()
        suffix=value[len(prefix):]
        if not prefix or not value.startswith(prefix) or len(suffix)<2:
            return None
        pieces=[prefix,suffix]
    bound=[]
    remaining=value
    for piece in pieces:
        piece=piece.strip()
        hits=[i for i,line in enumerate(turns) if line.startswith(('客户：','客户:')) and piece and piece in line[3:]]
        if len(hits)!=1 or (bound and hits[0]<=bound[-1]['turn']):
            return None
        match=next((remaining[:n] for n in range(len(remaining),1,-1) if remaining[:n] in piece
                    and remaining[n-1] in '省市区县州镇乡旗'),None)
        if not match or re.search('不是|不在|还是|或者|[?？]',turns[hits[0]]):
            return None
        remaining=remaining[len(match):]
        bound.append(dict(turn=hits[0],quote=piece,speaker='customer',spans=[span(hits[0])]))
    if not remaining:
        return dict(speaker='customer',quote=' / '.join(f['quote'] for f in bound),facts=bound,
                    spans=[f['spans'][0] for f in bound])


def business_mentions(raw,turns,span):
    # Retain literal sales mentions and the response separately, without asserting registration.
    names=[]
    for i,line in enumerate(turns):
        if not line.startswith(('销售：','销售:')):
            continue
        text=line[3:]
        for match in re.finditer(r'(?:[“「]|(?:是|有一个)?叫)([一-鿿A-Za-z0-9]{2,24})(?=[”」，,。？?])',text):
            if re.search('公司|名称|登记|查到|工商|看到|门店',text):
                names.append((i,match[1]))
        for proposed in (raw.get('company_raw',''),raw.get('legal_name','')):
            if proposed and proposed in text:
                names.append((i,proposed))
    result=[]
    for i,name in dict.fromkeys(names):
        reply=next((j for j in range(i+1,min(i+5,len(turns))) if turns[j].startswith(('客户：','客户:'))),None)
        result.append(dict(turn=i,name=name,quote=turns[i][3:],spans=[span(i)],speaker='sales',
                           response=dict(quote=turns[reply][3:],spans=[span(reply)]) if reply is not None else {}))
    return result

def contract_title(lines, span):
    """Keep a self-reported contract title separate from a verified legal entity."""
    from enterprise import sounds
    claims=[]
    for i,line in enumerate(lines):
        if not line.startswith('客户：'):
            continue
        match=re.search(r'(?:我们|我司|本公司|我方)(?:的|那个|这个|这边)*合同(?:上面|上|抬头|名称|的话|写的|的)*[是叫为][： ]*([一-鿿A-Za-z0-9（）()]{3,50})(?=[，。；,;]|$)',line)
        if match and not re.search('不是|不确定|可能|好像|以前',line):
            claims.append((i,match[1]))
    if len({v for _,v in claims})!=1:
        return None
    start,original=claims[0]
    area_match=re.match(r'(?:[一-鿿]{2,5}省)?[一-鿿]{2,6}?市[一-鿿]{2,6}?[区县]',original)
    area=area_match[0] if area_match else ''
    base=original[len(area):]
    bound=[start]
    variants=set()
    for i in range(start+1,min(len(lines),start+7)):
        if not lines[i].startswith('客户：') or re.search('不是|不确定|另外',lines[i]):
            continue
        for word in re.split('[，。？！,；; ]',lines[i][3:]):
            if len(word)!=len(base) or word==base or sounds(word)!=sounds(base):
                continue
            changed={b for a,b in zip(base,word) if a!=b}
            proof=[]
            for j in range(i,min(i+3,len(lines))):
                role,_,text=lines[j].partition('：')
                if role not in ('销售','客户') or re.search('不是|不对',text):
                    continue
                if role=='销售' and (j+1>=len(lines) or not re.match('客户：[嗯啊， ]*(?:对|是的|没错)',lines[j+1])):
                    continue
                letters={m[2] for m in re.finditer(r'([一-鿿]{2,6})的([一-鿿])',text) if m[2] in m[1]}
                if letters & changed:
                    proof.extend([j,j+1] if role=='销售' else [j])
                    changed-=letters
            if not changed:
                variants.add(word)
                bound.extend([i,*proof])
    name=area+next(iter(variants)) if len(variants)==1 else original
    def evidence(indices):
        refs=[dict(turn=i,quote=lines[i][3:],speaker='customer' if lines[i].startswith('客户：') else 'sales',spans=[span(i)]) for i in sorted(set(indices))]
        return dict(quote=' / '.join(r['quote'] for r in refs),speaker='customer',facts=refs,spans=[r['spans'][0] for r in refs],source='客户自报合同抬头及通话拼字，登记待核')
    return dict(original=original,name=name,area=area,evidence=evidence(bound),area_evidence=evidence([start]))
