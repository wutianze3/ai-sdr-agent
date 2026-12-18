import re

from models import Evidence

VERSION = 'v3.7.1-dev'
ASSESSMENT='仅评估时间，未承诺试用、开通或上线'

def assessment_only(text):
    if re.search(r'不考虑|不再考虑|没考虑|没打算',text):
        return False
    return bool(re.search(r'考虑|评估|再研究|再商量|再决定|再看(?:看)?是否',text)) and not re.search(
        r'(?:已经约好|确定|约定|如期|定于|已安排|先在|先)[^，。；]{0,8}(?:开通|试用|上线|采购)',text)

MAX_SCORE = 10
# Follow-up is a single ordinal group. A separate price question may add one point.
DIMENSIONS = {
    'next_step': ('明确约定的推进动作',3,'跟进'),
    'trial_window': ('提供体验时段，具体安排待确认',2,'跟进'),
    'trial_request': ('客户主动要求试用或演示',2,'跟进'),
    'active_contact': ('客户主动要求联系或跟进',2,'跟进'),
    'passive_contact': ('同意联系或接收资料',1,'跟进'),
    'budget': ('可接受预算',2,'预算'), 'timeline': ('计划试用、使用或上线时间',2,'时间'),
    'pain': ('具体痛点',2,'动机'), 'demand': ('明确业务需求',2,'动机'),
    'replacement': ('更换意愿',1,'动机'), 'evaluation': ('主动评估',1,'动机'),
    'paid_interest': ('接受付费模式，金额未定',1,'动机'),
    'price_inquiry': ('主动询价',1,'询价'),
    'scale': ('使用规模',0,'背景'),
}


_CHANNEL = re.compile(r'微信|联系方式|联系方法|电话|手机号|二维码|名片|好友|怎么联系|加我(?:吧|啊|一下|$)|我加你')
_REQUEST = re.compile(r'加|留|给我|给您|给你|发我|发您|发你|发个|发一下|交换|扫|怎么联系|(?:电话|手机号|微信号)(?:码)?(?:是)?多少|联系方式.{0,2}(?:有吗|是什么)')
_DELIVERABLE = re.compile(r'演示|试用|报价(?:单)?')
_TRIAL_REQUEST = re.compile(r'(?:给我|让我)(?:先)?(?:试一下|试试|试用|体验一下|演示一下)|(?:帮我|请)(?:先)?(?:安排|开通|开一个)(?:一下|个)?(?:测试权限|试用|体验账号|演示)|我要申请试用')
_AGREED = re.compile(r'约好|约定|就定|定在|说定|商定|确认安排|按.{0,8}(?:约定|说的)|届时|到时我|准时')
_WHEN = re.compile(r'明天|今天|后天|(?:周|星期|礼拜)[一二三四五六日天]|\d+[点号日月]|[上下]午|月底|(?:这|本|下)(?:周|星期|个月|月)')
TIME_DEDUP = '时间已知，按去重规则处理'


def same_dated_event(first, second):
    dates=set(_WHEN.findall(first)) & set(_WHEN.findall(second))
    return bool(dates and any(word in first and word in second for word in ('试用','演示','上线')))
_ACCEPT = re.compile(r'^(?:嗯[，, ]*)?(?:行|好的?|可以(?:加|发)?|没问题|同意|对)[啊呀嘞的吧，,。！!\s]*$')
_UNCERTAIN = re.compile(r'不要|别加|不用|不想|不方便|不加|先不|不需要|不一定|再说|还没定|如果|假如|有机会|以后再|暂时不|不考虑|不必|别发|不留|没有微信|没微信|没打算|不约|不试用|不演示')
_QUOTE_REQUEST = re.compile(r'报价.{0,6}发|发.{0,8}报价')
_MATERIALS = re.compile(r'发.{0,5}(?:资料|介绍)|(?:资料|介绍).{0,4}发')

# Only a current, overall refusal caps the score. Keep scoped or superseded
# objections as evidence without applying that cap.
_STOP = re.compile(r'(?:暂无|没有|没|无)(?:采购)?需求|不(?:再)?(?:考虑|打算|需要|想|愿意)(?:继续)?(?:购买|采购|推进|评估|跟进)|(?:拒绝|停止|暂缓)(?:采购|购买|推进)|不要再联系|别再联系|明确拒绝购买|暂时不需要[了。！!]*$')
_LIMIT = re.compile(r'个人版|标准版|当前报价|这个报价|这[个种]价格|这个方案|这一版|如果|除非|假如')
_REOPEN = re.compile(r'(?:继续|愿意|想|需要|可以|我们再|就定|改为|决定).{0,7}(?:评估|试用|看企业版|演示|采购|比较|了解|对比)|(?:请|麻烦).{0,6}(?:发.*报价|安排演示)')


def refusal_evidence(lines, proposed):
    active=Evidence()
    observations=[]
    for line in lines:
        conditional=False
        # Preserve ordering when a customer changes position in one turn.
        for clause in re.split(r'[，,。；;！？!?]|但是|不过',line):
            clause=clause.strip()
            if not clause:
                continue
            reopen=any(not re.search(r'(?:不|没|不再|不想|不愿意|不能|不打算|不需要|不想再)$',clause[:hit.start()])
                       for hit in _REOPEN.finditer(clause))
            # Stop words in a decision clause outrank a generic intention verb.
            if _STOP.search(clause):
                reopen=False
            if reopen and active.quote and not conditional and not re.search('如果|假如|除非',clause):
                observations.append({'quote':active.quote,'status':'后续表态重新开放评估','later_quote':clause})
                active=Evidence()
            proposed_here=bool(proposed.quote and (clause in proposed.quote or proposed.quote in clause))
            conditional=conditional or bool(re.search('如果|假如|除非',clause))
            limited_objection=bool(_LIMIT.search(clause) and re.search('不|拒绝|太贵',clause))
            if not (_STOP.search(clause) or proposed_here or limited_objection):
                continue
            if (conditional or _LIMIT.search(clause) or re.search(r'^(?:以前|之前|曾经)|并非|不是不|竞品|友商|另一款|别家|原来的软件|旧软件',clause)
                    or not _STOP.search(clause) or reopen):
                observations.append({'quote':clause,'status':'限定对象、条件或语义待核；未触发整单拒绝'})
            else:
                active=Evidence(quote=clause,speaker='customer')
    return active,observations


_OFFER = re.compile(r'(?:加|交换|留|扫|发|给|打)(?:一下|个|下|一通|一下子)?(?:您|你|我|您的|你的|我的|个|的|一个|一下|这边){0,4}(?:微信|联系方式|好友|电话|二维码|名片|手机号)|(?:给您|给你|我来|我想|我可以)?发.{0,5}(?:资料|介绍)')
_PAST = re.compile(r'昨天|之前|刚才|已经|上次|留了|加了|发了|加过|发过|留过|是不是.{0,8}过')
_NOISE = re.compile(r'[【\[（(](?:噪[声音]|嘈杂|听不清|无法辨认|无关对话|背景音)[^】\]）)]*[】\]）)]|^(?:噪声|听不清|无关对话|嘈杂)[。！]?$')


def price_evidence(quote):
    """A free trial or the ability to make quotations is not a question about the selling price."""
    if re.search('免费试用|试用期|免费体验',quote) and re.search('什么意思|什么含义|如何使用|怎么用|怎么申请',quote) and not re.search('费用|收费|多少钱|计费|加钱',quote):
        return False
    if re.search('不需要收费|不想问|不问|不想知道|不关心|不用报价',quote):
        return False
    if re.search(r'(收费|费用|单价|价格|资费)(标准|方式)?是什[么麽][呢啊呀吗？?。 ]*$',quote):
        return True
    if re.search(r'多少钱|什么价|怎么收|怎么卖|怎么计费|加钱|多付|要钱|什么费用|另付|多少[元块]|要多少(?!人|个|位|天|次|张|分钟)|价位|几块钱|收费[吗呢？?]|如何收费|是否收费|咋收费|额外收费',quote):
        return True
    return bool(re.search('价格|费用|年费|报价|价钱|成本|价目|收费|单价|优惠|折扣',quote)
                and re.search('多少|怎么|几[千百万块元]|便宜|贵吗|报个|报一下|给我|发我|有吗|能否|能不能|看[看下]',quote)
                and not re.search('做报价|生成报价|报价功能|自动报价',quote))


def material_proposal(turn):
    # Only assent to receipt. A generic price list is not a negotiated quote.
    return (not _PAST.search(turn) and not re.search(r'还是|或者|如果|别发|不发|不方便|不用|是否收到|收到.{0,3}吗',turn)
            and bool(re.search(r'(?:我|我们|同事|业务|稍后|给您|给你).{0,22}(?:发|寄).{0,10}(?:资料|价目表|价格表|介绍|手册)|(?:资料|价目表|价格表|介绍|手册).{0,8}(?:发给|发您|发你)',turn)))


def contact_proposal(turn):
    if material_proposal(turn):
        return True
    clauses=re.split('[，,。；;！？!?]',turn)
    clauses=[c.strip() for c in clauses if c.strip()]
    if clauses and re.fullmatch(r'(?:[\u4e00-\u9fff])?(?:先生|女士|老师)',clauses[-1]):
        clauses.pop()
    if re.search(r'(?:手机)?号.{0,6}(?:能|可以)加到.{0,3}微信',turn) and not _PAST.search(turn) and not _UNCERTAIN.search(turn):
        return True
    if clauses and re.fullmatch(r'可以吗|可以吧|好吗|行吗|方便吗|怎么样|好不好',clauses[-1]):
        clauses.pop()
        if any(re.search(r'(?:我让|我安排|我叫).{0,8}加.{0,3}微信',c) and not _UNCERTAIN.search(c) and not _PAST.search(c) for c in clauses) and not re.search('还是|或者',turn):
            return True
    if not clauses or _PAST.search(clauses[-1]) or _UNCERTAIN.search(clauses[-1]):
        return False
    def offers(clause):
        return bool(_OFFER.search(clause) and not re.search(
            r'收到|收到了|发的|加的|有没有|是否已经|谁|为什么|不是|不用|没有|不想|快递|外卖|取餐',clause))
    return bool(offers(clauses[-1]) or (len(clauses)>1 and offers(clauses[-2])
                and not _PAST.search(clauses[-2]) and re.match('再安排',clauses[-1])))


def followup_evidence(transcript, signals, anchors=None,events=None):
    """Ground follow-up in a customer turn and, for assent, the preceding sales proposal."""
    keys=('next_step','trial_request','active_contact','passive_contact')
    for k in keys:
        signals[k]=Evidence()
    contexts={}
    previous_sales=''
    sales_index=None
    previous_assent=-2
    for i,line in enumerate(transcript.splitlines()):
        role,_,turn=line.strip().replace(':','：',1).partition('：')
        if role=='销售':
            if sales_index==i-1 and contact_proposal(previous_sales) and re.search(r'号码|尾号|\d',turn) and re.fullmatch(r'(?:这个|那个|是|呃|嗯|号(?:码)?|尾号|手机|电话|[，,。啊吧\s\d零一二三四五六七八九])+(?:对吗[？?])?',turn):
                continue
            previous_sales=turn
            sales_index=i
            continue
        offer=previous_sales
        previous_sales=''
        if role!='客户' or not turn.strip() or _NOISE.search(turn):
            continue
        for clause in re.findall(r'[^。！？!?；;]+[？?]?',turn):
            clause=clause.strip()
            if not clause or _UNCERTAIN.search(clause):
                continue
            key=None
            context=''
            assent=bool(_ACCEPT.fullmatch(turn.strip(' 。！!；;')))
            contact=bool(_CHANNEL.search(clause) and _REQUEST.search(clause))
            contact_offer=contact_proposal(offer) and not _NOISE.search(offer)
            action=bool(_DELIVERABLE.search(clause))
            concrete_offer=bool(_DELIVERABLE.search(offer) and (re.search(r'安排|约|发|启动|开通|开始|定在',offer) or _WHEN.search(offer))
                                and not re.search(r'随时|有需要|如果|假如|有机会|不安排|不提供|不支持|还是',offer))
            tentative=re.search(r'[？?]|吗|想|希望|能否|能不能|要不要|可不可以|考虑|要不|有空|到时候看|看情况|能安排|可以安排',clause)
            if action and not tentative and (_AGREED.search(clause) or
                           (_WHEN.search(clause) and re.search(r'安排|约|参加|开始|开通|给我发|发给我',clause))):
                key='next_step'
            elif concrete_offer and not tentative and ((assent and not contact_offer) or (action and re.match(r'^(好的?|行|可以|就按)',clause))):
                key,context='next_step',offer
            elif (_TRIAL_REQUEST.search(clause) and not re.search(
                    r'不要|别给|没说|不给|不让|没让|不是要|不用|能不能|是否|会不会|不必|[？?]',clause)
                    and re.search(r'软件|账号|测试|功能|体验|试用|演示',clause+offer+turn)):
                key='trial_request'
            elif '微信' in offer and re.search(r'微信(?:也)?(?:行|可以|方便)',clause) and not _PAST.search(offer):
                key,context='passive_contact',offer
            elif contact_offer and (assent or contact):
                key,context='passive_contact',offer
            elif contact:
                merely_agrees=re.match(r'^(?:好[的啊]?|行|同意|可以)[，, ]*(?:你|您)?加我',clause)
                key='passive_contact' if (merely_agrees or previous_assent==i-1) and not clause.endswith(('？','?')) else 'active_contact'
            elif _QUOTE_REQUEST.search(clause):
                key='active_contact'
            elif re.search('找个人.{0,22}(?:教|告诉我)|请.{0,6}教我',clause) and not tentative:
                key='active_contact'
            elif _MATERIALS.search(clause):
                key='passive_contact'
            if context and key=='passive_contact':
                previous_assent=i
            if key and events is not None:
                events.append(dict(key=key,turn=i,quote=clause,sales_turn=sales_index if context else None,sales_context=context))
            if key and not signals[key].quote:
                excerpt=clause
                if key=='trial_request':
                    excerpt=_TRIAL_REQUEST.search(clause)[0]
                if key in ('active_contact','passive_contact'):
                    excerpt=next((s for s in re.split('[，,]',clause)
                                  if (_CHANNEL.search(s) and _REQUEST.search(s)) or _MATERIALS.search(s) or _QUOTE_REQUEST.search(s)),clause)
                signals[key]=Evidence(quote=excerpt,speaker='customer')
                if anchors is not None:
                    anchors[key]=i
                    if context:
                        anchors[key+'_sales']=sales_index
                if context:
                    contexts[key]=context
    # Derive timing from the already grounded commitment even when the extractor
    # omitted the separate timeline slot. Keep sales wording in its own column.
    step=signals['next_step']
    extracted=signals.get('timeline',Evidence()).quote
    if step.quote and (not extracted or extracted in step.quote or extracted in contexts.get('next_step','')):
        source=contexts.get('next_step',step.quote)
        for clause in re.split(r'[，,。；;！？!?]',source):
            if extracted and extracted!=step.quote and extracted not in clause:
                continue
            if _WHEN.search(clause) and re.search('试用|上线',clause) and not _UNCERTAIN.search(clause):
                signals['timeline']=Evidence(quote=step.quote if 'next_step' in contexts else clause.strip(),speaker='customer')
                if 'next_step' in contexts:
                    contexts['timeline']=source
                if anchors is not None and 'next_step' in anchors:
                    anchors['timeline']=anchors['next_step']
                    if 'next_step_sales' in anchors:
                        anchors['timeline_sales']=anchors['next_step_sales']
                break
    return contexts


def score(signals, rejection, contexts=None):
    card, used, groups = {}, [], set()
    for key,(label,weight,group) in DIMENSIONS.items():
        ev = signals.get(key,Evidence())
        quote = ev.quote.strip() if ev.speaker=='customer' else ''
        points = 0
        why = '缺少正向证据'
        if quote:
            compact = re.sub(r'[\W_]+','',quote)
            if _NOISE.search(quote):
                why='引文标记为听不清，待核对'
            elif key=='passive_contact' and _ACCEPT.fullmatch(quote.strip('。！')) and not contact_proposal((contexts or {}).get(key,'')):
                why='缺少相邻的联系或收资料提议，待核对'
            elif not weight:
                why = '规模仅作业务背景'
            elif key=='budget' and (re.search(r'多少钱|什么价|怎么收费|价格多少|[？?]',quote) or
                                    re.search(r'超过预算|超预算|预算不够|不能接受|接受不了|太贵|你们.{0,4}报价',quote) or
                                    not re.search(r'预算|能接受|可以接受|能出|可支配|承担得起|可以批',quote)):
                why = '询价或转述报价，缺少客户可用预算证据'
            elif key=='next_step' and re.search(r'多少钱|什么价|怎么收费|价格多少',quote) and not re.search(r'发给我|发我|接受|约演示',quote):
                why = '询问价格尚未形成预算或推进承诺'
            elif key=='pain' and signals.get('replacement',Evidence()).quote and quote in signals['replacement'].quote:
                why = '该引文表达更换意愿，具体痛点待确认'
            elif key=='timeline' and re.search('不考虑|不再考虑|没考虑|没打算',quote):
                why='尚未确定'
            elif key=='timeline' and assessment_only(quote):
                why=ASSESSMENT
            elif key in ('budget','timeline') and re.search(r'没(?:有)?(?:定|确定|预算|计划|想好)|不确定|尚未|未定|说不准|还没',quote):
                why = '尚未确定'
            elif group in groups:
                why = '同组取较强信号，已计分'
            elif key=='timeline' and not (contexts or {}).get('timeline') and re.fullmatch(
                    r'(?:我们|确认|约好|约定|就定|安排|开始|开通|准备|要)*(?:试用|上线|演示)[了。！!]*',quote):
                why = '尚未确定'
            elif key=='timeline' and card['trial_window']['points'] and (quote in card['trial_window']['evidence']
                    or same_dated_event(quote,card['trial_window']['evidence'])):
                why='体验时段尚未约定，不作独立使用时间'
            elif key=='timeline' and card['next_step']['points'] and same_dated_event(
                    quote,card['next_step']['evidence']+(contexts or {}).get('next_step','')):
                why = TIME_DEDUP
            elif not compact or any(compact in q or q in compact for q in used):
                why = TIME_DEDUP if key=='timeline' else '与已计分引文重复'
            else:
                points,why = weight,'客户正向原话'
                used.append(compact)
                groups.add(group)
        card[key] = {'points':points,'max':weight,'group':group,'evidence':quote,'basis':why}
        if contexts and key in contexts:
            card[key]['sales_context']=contexts[key]
    total = sum(item['points'] for item in card.values())
    denied = rejection.speaker=='customer' and bool(rejection.quote)
    final = min(total,2) if denied else total
    level = 'high' if final>=7 else 'medium' if final>=3 else 'low'
    reasons = [f'{DIMENSIONS[k][0]} +{v["points"]}（{v["evidence"]}）' for k,v in card.items() if v['points']]
    if card['timeline']['basis']==ASSESSMENT:
        reasons.append(ASSESSMENT+'（'+card['timeline']['evidence']+'），时间维度 +0')
    if card['timeline']['basis']==TIME_DEDUP:
        timing=card['timeline'].get('sales_context') or card['timeline']['evidence']
        reasons.append(f'{TIME_DEDUP}（{timing}），时间维度 +0')
    for k in ('next_step','trial_window','passive_contact','paid_interest'):
        if card[k]['points'] and card[k].get('sales_context'):
            reasons.append('对应销售提议「'+card[k]['sales_context'].rstrip('。')+'」')
    if denied:
        reasons.append(f'客户明确拒绝（{rejection.quote}），总分最高 2 分')
    elif level=='low':
        reasons.append('积极证据不足，暂列低意向，尚无明确拒绝证据')
    unknown=[DIMENSIONS[k][0] for k in ('budget','timeline') if not card[k]['evidence'] or card[k]['basis']=='尚未确定']
    if unknown:
        reasons.append('、'.join(unknown)+'待了解，不扣分')
    return level,f'评分 {final}/{MAX_SCORE}。'+'。'.join(reasons)+'。',card
