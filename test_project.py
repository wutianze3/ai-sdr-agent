import json
import os
import tempfile
import unittest
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from streamlit.testing.v1 import AppTest
import storage
from agent import analyze
from examples import EXAMPLES
from models import FIELDS, SQLLead


class ProjectTests(unittest.TestCase):
    def test_personal_introduction_is_not_a_business(self):
        from agent import assemble
        for question,name in [('您贵姓？','木字旁的杨'),('您做什么岗位？','主案设计师')]:
            lead,meta=assemble(f'销售：{question}\n客户：{name}。',dict(fields={},facts=[],
                identity_hints=[dict(name=name,line=1,relation='自称')]),'model')
            self.assertFalse(lead['company_name'])
            self.assertNotIn(name,meta['company_queries'])

    def test_conditional_purchase_keeps_quote_without_budget(self):
        from agent import assemble
        quote='测试顺利的话才会订购。'
        lead,meta=assemble('客户：'+quote,dict(fields={},facts=[dict(kind='purchase_plan',
            status='conditional',purpose='purchase',basis='purchase',summary='有条件订购',
            ref=dict(line=0,quote=quote))]),'model')
        self.assertEqual(meta['accepted_facts'][0]['kind'],'condition')
        self.assertEqual(meta['accepted_facts'][0]['quote'],quote)
        self.assertEqual(meta['scorecard']['budget']['points'],0)
        self.assertNotEqual(lead['intent_level'],'high')

    def test_choose_valid_cost_question_and_bounded_contact(self):
        from agent import assemble
        turns=['客户：免费体验是什么意思？','客户：导出另外收费吗？','销售：我可以给您发资料。','销售：先看看功能。','销售：可以吧？','客户：好的。']
        facts=[dict(kind='price_inquiry',purpose='purchase',status='explicit',basis='other',summary='咨询',
                    ref=dict(line=i,quote=turns[i][3:])) for i in (0,1)]
        facts.append(dict(kind='next_step',purpose='purchase',status='explicit',basis='other',summary='后续试用',
                     ref=dict(line=5,quote='好的'),context=[dict(line=2,quote=turns[2][3:])]))
        def run():
            return assemble('\n'.join(turns),dict(fields={},facts=facts),'model')
        lead,m=run()
        self.assertEqual(m['scorecard']['price_inquiry']['spans'][0]['segment_id'],1)
        self.assertEqual(m['scorecard']['passive_contact']['points'],1)
        self.assertEqual(m['scorecard']['next_step']['points'],0)
        turns[3]='销售：您是负责人吗？'
        self.assertFalse(run()[0]['next_action'])

    def test_tentative_trial_requires_coherent_sales_turn(self):
        from agent import assemble
        lines=['销售：您能接受收费方案吗？','客户：可以。','销售：什么时候方便？',
               '销售：可以远程演示。','销售：您可以准备一个样品。','客户：大概周四上午。','销售：届时再约。']
        facts=[dict(kind='next_step',purpose='learning',status='explicit',basis='other',summary='演示',
                    ref=dict(line=5,quote='大概周四上午'),context=[dict(line=3,quote='可以远程演示')]),
               dict(kind='purchase_plan',purpose='purchase',status='explicit',basis='purchase',summary='采购',
                    ref=dict(line=1,quote='可以'),context=[dict(line=0,quote='您能接受收费方案吗')])]
        def run(turns):
            return assemble('\n'.join(turns),dict(fields={},facts=facts),'model')
        lead,m=run(lines)
        self.assertEqual(lead['intent_level'],'medium')
        self.assertEqual([m['scorecard'][k]['points'] for k in ('budget','timeline','next_step','trial_window','paid_interest')],[0,0,0,2,1])
        self.assertEqual([s['segment_id'] for s in m['scorecard']['trial_window']['sales_spans']],[2,3,4,6])
        for other in ('销售：您的快递哪天到货？您在哪儿？','不确定：旁人说话','销售：这是培训教程。','客户：不要试用。'):
            self.assertEqual(run(lines[:4]+[other]+lines[5:])[1]['scorecard']['trial_window']['points'],0)

    def test_entity_directory_and_conflicting_readback(self):
        from agent import assemble
        path=storage.DB.parent/'directory.csv'
        path.write_text('legal_name,aliases,area,industry,entity_type,source\n'
                        '虚构甲经营部,云兴工坊,苏州,装修,经营主体,构造记录一\n',encoding='utf-8-sig')
        raw=dict(fields=dict(area='苏州',industry='装修'),facts=[],
                 evidence={k:dict(quote=q,speaker='customer') for k,q in [('area','苏州'),('industry','装修')]})
        with patch('enterprise.DIRECTORY',path):
            def run(text,name):
                return assemble(text+'\n客户：苏州。\n客户：装修。',dict(raw,company_raw=name),'model')
            lead,m=run('客户：我们公司简称是云兴工坊。','云兴工坊')
            self.assertEqual(lead['company_name'],'虚构甲经营部')
            self.assertEqual(m['evidence']['company_name']['source'],'构造记录一')
            self.assertTrue(lead['need_human_review'])
            for t,n in [('客户：我们公司简称是云星工坊。','云星工坊'),('客户：我们加盟云兴工坊。','云兴工坊')]:
                lead,m=run(t,n)
                self.assertNotEqual(lead['company_name'],'虚构甲经营部')
            lead,m=run('销售：公司叫什么？\n客户：云星工坊。\n销售：云兴工坊，在哪里？','云星工坊')
            self.assertFalse(lead['company_name'])
            self.assertEqual([a['results'] for a in m['query_audit']],[['虚构甲经营部']]*2)
            with path.open('a',encoding='utf8') as stream:
                stream.write('虚构乙经营部,云兴工坊,苏州,装修,经营主体,构造记录二\n')
            lead,m=run('客户：我们公司简称是云兴工坊。','云兴工坊')
            self.assertFalse(m['legal_name'])
            self.assertEqual(len(m['candidates']),2)

    def test_semantic_new_purchase_and_independent_service(self):
        from agent import assemble
        cases=[('pain','current_obstacle','报修后没人处理','service'),
               ('demand','capability','需要把报价同步到库存系统','purchase'),
               ('budget','funding','我们预算能接受两万元','purchase'),
               ('next_step','other','就定周四上午演示','purchase')]
        raw=dict(fields={},facts=[dict(kind=k,basis=b,purpose=p,status='explicit',summary=q,
                    ref=dict(line=i,quote=q)) for i,(k,b,q,p) in enumerate(cases)])
        text='\n'.join('客户：'+q for _,_,q,_ in cases)
        lead,m=assemble(text,raw,'model')
        self.assertEqual(lead['intent_level'],'high')
        self.assertEqual(m['scorecard']['pain']['points'],0)
        self.assertIn('报修',lead['demand_summary'])
        self.assertIn('7/10',lead['intent_reason'])
        lead,m=assemble(text+'\n客户：我们不需要采购，请不要再联系。',raw,'model')
        self.assertEqual(lead['intent_level'],'low')
        self.assertEqual(m['intent_basis'],'explicit_rejection')

    def test_intent_purpose_and_reversed_ref(self):
        from agent import assemble
        def run(sale,reply,kind='next_step',purpose='purchase',reverse=False):
            refs=[dict(line=0,quote=sale),dict(line=1,quote=reply)]
            event=dict(kind=kind,status='explicit',basis='other',purpose=purpose,summary='模型提议',
                       ref=refs[not reverse],context=[refs[reverse]])
            return assemble('销售：'+sale+'\n客户：'+reply,dict(fields={},facts=[event]),'model')
        for reverse in (True,False):
            lead,m=run('我稍后把价格表发您。','嗯，行。',reverse=reverse)
            self.assertEqual(m['scorecard']['passive_contact']['points'],1)
            self.assertEqual(m['scorecard']['passive_contact']['sales_spans'][0]['segment_id'],0)
            self.assertIn('接收资料',lead['next_action'])
            lead,m=run('明天下午安排演示吗？','可以。',reverse=reverse)
            self.assertEqual(m['scorecard']['next_step']['points'],3)
        for purpose in ('learning','service','unknown'):
            lead,m=run('我给您发资料好吗？','可以。',purpose=purpose)
            self.assertFalse(sum(row['points'] for row in m['scorecard'].values()))
            self.assertEqual(bool(lead['next_action']),purpose!='unknown')
        for kind in ('active_contact','trial_request','next_step','passive_contact'):
            lead,m=run('是在这个地区吗？','对。',kind)
            self.assertFalse(lead['next_action'])
            self.assertFalse(sum(row['points'] for row in m['scorecard'].values()))

    def test_refusal_is_not_reopened_by_negated_verb(self):
        from scoring import refusal_evidence
        from models import Evidence
        for line in ('现在不需要采购','不想继续评估','不要再联系，我不愿意试用'):
            self.assertTrue(refusal_evidence([line],Evidence())[0].quote)
        self.assertFalse(refusal_evidence(['现在不需要采购，但愿意试用'],Evidence())[0].quote)

    def test_readback_location_is_not_identity_confirmation(self):
        from agent import assemble
        text='销售：公司名称是什么？\n客户：云星工坊。\n销售：云兴工坊，在哪个城市？\n客户：苏州。'
        raw=dict(fields={'company_name':'云星工坊'},company_raw='云星工坊',facts=[],
                 identity_hints=[dict(line=1,name='云星工坊',relation='客户合同主体')])
        lead,m=assemble(text,raw,'example')
        self.assertEqual(lead['company_name'],'')
        self.assertEqual(m['company_queries'],['云星工坊','云兴工坊'])
        self.assertEqual(m['name_dispute']['names'],['云星工坊','云兴工坊'])
        self.assertEqual(m['name_dispute']['context'][-1]['turn'],3)
        lead,m=assemble(text.replace('云兴','云星'),raw,'example')
        self.assertEqual(lead['company_name'],'云星工坊')

    def test_evaluation_and_comparison_do_not_invert_or_commit(self):
        from agent import assemble
        pain='现在导出慢，高级版的格式更多。'
        timing='明年先评估一下。'
        raw=dict(fields={},facts=[
            dict(kind='pain',summary='高级版格式较少',ref=dict(line=0,quote=pain),basis='current_obstacle',status='explicit'),
            dict(kind='timeline',summary='明年购买',ref=dict(line=1,quote='明年'),basis='scheduled',status='explicit')])
        lead,m=assemble('客户：'+pain+'\n客户：'+timing,raw,'example')
        self.assertIn(pain,lead['demand_summary'])
        self.assertNotIn('较少',lead['demand_summary'])
        self.assertEqual(m['scorecard']['timeline']['points'],0)
        self.assertIn(timing,m['scorecard']['timeline']['evidence'])
        self.assertIn('仅评估',lead['intent_reason'])
        raw['facts'][1]['ref']['quote']='明年开通'
        lead,m=assemble('客户：'+pain+'\n客户：明年开通。',raw,'example')
        self.assertEqual(m['scorecard']['timeline']['points'],2)

    def test_grounded_summary_and_number_interjection(self):
        from agent import assemble
        text='客户：我需要批量画图。\n客户：旧软件不能导出。\n销售：能加微信吗，先生？\n销售：是这个尾号，1234。\n客户：可以加。\n客户：包年不太合适。'
        raw={'fields':{'phone':{},'demand_summary':'批量绘图并支持导出'},'evidence':{},
             'demand_facts':[{'speaker':'customer','quote':'我需要批量画图。','segment_id':0}],
             'signals':{'pain':{'speaker':'customer','quote':'旧软件不能导出。'}}}
        lead,m=assemble(text,raw,'example')
        self.assertIn('批量画图',lead['demand_summary'])
        self.assertIn('不能导出',lead['demand_summary'])
        self.assertEqual(lead['next_action'],'双方同意：加微信')
        self.assertEqual(m['scorecard']['passive_contact']['sales_spans'][0]['segment_id'],2)
        self.assertEqual(m['scorecard']['passive_contact']['spans'][0]['segment_id'],4)
        self.assertIn('收费异议',{f['kind'] for f in m['accepted_facts']})
        self.assertIn('fields.phone',{r['field'] for r in m['rejected_facts']})

    def test_version_is_idempotent_and_human_edit_is_protected(self):
        lead,meta=self.example()
        identifier=storage.save('版本事务隔离','example',lead,meta)
        row=next(r for r in storage.list_leads() if r['id']==identifier)
        details=dict(input='v1',extraction='facts-test',score='v-test',method='离线测试',source_hash='abc')
        self.assertTrue(storage.apply_version(row,lead,meta,details))
        self.assertFalse(storage.apply_version(row,lead,meta,details))
        storage.correct_batch([identifier],'high','人工复核',{identifier:row['current_json']})
        row=next(r for r in storage.list_leads() if r['id']==identifier)
        with self.assertRaisesRegex(ValueError,'受保护'):
            storage.apply_version(row,lead,meta,dict(details,source_hash='def'))
        self.assertEqual(len(storage.version_history(identifier)[1]),1)

    def test_trial_request_and_staff_usage_are_distinct(self):
        from agent import assemble
        text='客户：因为我们目前有三位设计师。\n客户：准备让设计师用。\n销售：大概几位呢？\n客户：大概两位。\n销售：怎么称呼您？\n客户：我姓赵。\n销售：您做家装还是工装？\n客户：工装。\n客户：给我试一下，我想看看软件功能。'
        lead,m=assemble(text,{'fields':{},'evidence':{}},'example')
        self.assertEqual((lead['contact_name'],lead['industry'],lead['shejishi']),('赵','工装','三位'))
        self.assertEqual(m['quantities']['users']['value'],'大概两位')
        self.assertEqual(m['scorecard']['trial_request']['points'],2)
        for turn in ('销售：我给你开通试用权限。\n客户：再说吧。','客户：我不是要你给我试一下软件。'):
            _,m=assemble(turn,{'fields':{},'evidence':{}},'example')
            self.assertEqual(m['scorecard']['trial_request']['points'],0)
    def test_store_search_opens_minimal_browser_query_only(self):
        from urllib.parse import parse_qs,urlsplit
        app=AppTest.from_string("from web_candidates import panel\npanel(['测试装饰'],'辽宁省大连市瓦房店市','家装','测试镇','test')").run()
        self.assertFalse(app.exception)
        link=app.get('link_button')[0].proto.url
        self.assertEqual(parse_qs(urlsplit(link).query)['q'],['测试装饰 瓦房店'])
        self.assertFalse(app.button)

    def test_rss_abnormal_results_and_snapshot_history(self):
        import hashlib
        from web_candidates import quality,cache
        q='云艺装饰 青岛'
        key=hashlib.sha256(q.encode()).hexdigest()
        old={'query':q,'time':'first','items':[{'title':'云的解释','snippet':'字典释义','url':'https://example.org/'}]}
        # Seed the previous application schema, which has no trace or diagnosis.
        with storage.connect() as c:
            c.execute('CREATE TABLE web_search_cache (key TEXT PRIMARY KEY,snapshot TEXT NOT NULL)')
            original=json.dumps(old)
            c.execute('INSERT INTO web_search_cache VALUES (?,?)',(key,original))
        new=dict(old,time='second',items=[dict(old['items'][0],title='青岛装饰企业')])
        self.assertFalse(cache(key,new)['diagnosis'].startswith('异常'))
        with storage.connect() as c:
            saved,diagnosis=c.execute('SELECT snapshot,diagnosis FROM web_search_history WHERE key=?',(key,)).fetchone()
        self.assertEqual(saved,original)
        self.assertTrue(diagnosis.startswith('异常'))
        self.assertTrue(quality(dict(new,trace={'requests':[{'url':'https://example.org/?q=x'}],
                                               'channel_link':''})).startswith('异常'))
        with self.assertRaises(ValueError):
            cache(key,dict(new,query='其他'))
    def test_web_search_keeps_source_and_rejects_untraceable_claims(self):
        from web_candidates import compare,model_comparison,queries
        company={'title':'云艺科技有限责任公司 - 公司介绍','snippet':'','url':'https://example.org/about'}
        self.assertEqual(compare(company,['云艺'],'北京','','')['name'],'云艺科技有限责任公司')
        hit={'title':'云艺装饰专卖店','url':'https://example.org/store','snippet':'门店地址：青岛市。主营家装。'}
        self.assertEqual(queries(['云艺装饰','云义装饰'],'大连市','家装','徐屯镇'),
                         ['云艺装饰 大连市 徐屯镇 家装','云义装饰 大连市 徐屯镇 家装'])
        match=compare(hit,['云艺装饰'],'大连市','家装','徐屯镇')
        self.assertEqual(match['kind'],'门店展示名')
        self.assertTrue(match['conflicts'])
        self.assertIsNone(compare(hit,['其他门店'],'青岛市','家装',''))
        proposed=[{'id':0,'type':'冲突','quote':'门店地址：青岛市','url':'https://invented.invalid'},
                  {'id':0,'type':'支持','quote':'某某有限公司'},{'id':99,'type':'支持','quote':'家装'}]
        with patch('agent.request_json',return_value={'evidence':proposed}):
            evidence=model_comparison('大连 云艺装饰',[hit])
        self.assertEqual(evidence,[{'机器判断（待核对）':'冲突','网页引文':'门店地址：青岛市','来源链接':hit['url']}])
    def test_trade_name_context_and_spelling_uncertainty(self):
        from agent import assemble
        text='销售：看您留了个云艺装饰，是在哪里啊？\n销售：江城吗？\n客户：对呀。\n销售：这个云义，不是这个义？\n客户：嗯。\n客户：青山县啊。\n销售：负责人姓方，对吧。\n客户：啊。\n销售：主要做家装吗？\n客户：对呀。'
        lead,m=assemble(text,{'fields':{},'evidence':{}},'example')
        self.assertEqual((lead['company_name'],lead['area'],lead['industry'],lead['contact_name']),('云艺装饰','青山县','家装',''))
        d=m['company_dialogue']
        self.assertEqual(d['comparison']['names'],['云艺装饰','云义装饰'])
        self.assertFalse(m['legal_name'])
        self.assertIn('方',[f['value'] for f in d['context_facts'] if f['field']=='负责人姓氏'])
        self.assertTrue(lead['need_human_review'])
    def test_historical_shop_continuity(self):
        from agent import assemble
        from company_dialogue import record_continuity_review
        turns=['销售：江城木艺门市，是这家吗？','客户：原来那个号对。','销售：原来那个号，现在营业执照还是这个，没变？','客户：没有，没有。']
        parts=[{'text':line.split('：')[1],'start':i,'end':i+1} for i,line in enumerate(turns)]
        lead,meta=assemble('\n'.join(turns),{'fields':{},'evidence':{}},'model',segments=parts)
        self.assertEqual(lead['company_name'],'')
        self.assertEqual(meta['company_identity']['historical_names'],['江城木艺门市'])
        self.assertEqual(meta['company_dialogue']['answers'][-1]['strength'],'当前延续待核对')
        meta['recording']={'sha256':'fixture','revision':0,'transcript_key':'fixture'}
        record_continuity_review(lead,meta,name='江城木艺门市',response_start=3,finding='听者确认执照未变')
        self.assertEqual(lead['company_name'],'江城木艺门市')
        self.assertFalse(meta['legal_name'])
        self.assertTrue(lead['need_human_review'])
    def test_company_confirmation_context(self):
        from company_dialogue import dialogue
        for question,reply,strength in [
            ('您是云桥家具有限公司吗？','对，就是这家。','明确确认'),
            ('您是云桥家具有限公司吗？','嗯嗯。','弱确认'),
            ('找到云桥家具有限公司。','哦哦。','仅表示听到'),
            ('您是云桥家具有限公司吗？','不是。','否认'),
            ('您是云桥家具有限公司吗？','不确定。','无法确认'),
            ('您是云桥家具有限公司还是海树家具有限公司？','对，就是这家。','指代不清')]:
            with self.subTest(reply=reply,question=question):
                _,answers=dialogue('销售：'+question+'\n客户：'+reply)
                self.assertEqual(answers[0]['strength'],strength)
        from agent import assemble
        text='销售：您是云桥家具有限公司吗？\n客户：不知道。\n销售：曾用名是青石家具有限公司。\n客户：哦哦。\n销售：就是这家是吧？\n客户：嗯嗯。'
        lead,meta=assemble(text,{'fields':{},'evidence':{}},'model')
        joint=meta['company_dialogue']
        self.assertTrue(joint['conflict'])
        self.assertEqual(joint['relations'][0]['current'],['云桥家具有限公司'])
        self.assertEqual(joint['relations'][0]['sources'],[])
        self.assertEqual(lead['company_name'],'')
        _,answers=dialogue('销售：找到云桥家具有限公司。\n客户：哦哦。\n销售：周三试用吗？\n客户：嗯嗯。')
        self.assertEqual(len(answers),1)
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = patch.object(storage, 'DB', Path(folder.name) / 'test.sqlite3')
        db.start()
        self.addCleanup(db.stop)
        directory=patch('enterprise.DIRECTORY',Path(folder.name)/'companies.csv')
        directory.start()
        self.addCleanup(directory.stop)
        storage.init()

    def example(self, i=0):
        case = EXAMPLES[i]
        return analyze(case['transcript'], case['data'])

    def test_examples(self):
        for i, expected in enumerate(('high', 'medium', 'low', 'low')):
            lead, meta = self.example(i)
            self.assertEqual(set(lead), set(FIELDS))
            self.assertEqual(lead['intent_level'], expected)
            self.assertTrue(lead['need_human_review'])
            self.assertEqual(meta['mode'], 'example')
        self.assertEqual(self.example(2)[0]['demand_summary'], '')

    def test_validation(self):
        for invalid in ({'confidence_score':1.01}, {'intent_level':'urgent'}):
            with self.assertRaises(ValidationError):
                SQLLead(**invalid)

    def test_final_intent_acceptance_matrix(self):
        from agent import assemble
        cases=[
            ('需要打通拆单。就定周三试用。',{'demand':'需要打通拆单'},'',5,'medium'),
            ('我想换软件。多少钱？你加我微信。',{'replacement':'我想换软件','price_inquiry':'多少钱'},'',4,'medium'),
            ('可以。',{},'',1,'low'),
            ('目前暂无需求，请不要再联系。',{},'',0,'low'),
            ('这个报价不接受，但是我想继续评估企业版。',{'evaluation':'想继续评估企业版'},'这个报价不接受',1,'low'),
            ('不要个人版，想看企业版。',{'evaluation':'想看企业版'},'不要个人版',1,'low'),
            ('之前不考虑采购。现在愿意试用。就定周三演示。',{},'之前不考虑采购',3,'medium'),
            ('如果没有接口，我们就不考虑采购。',{},'不考虑采购',0,'low'),
            ('目前没有需求。现在改变主意，愿意试用。就定周三演示。',{},'目前没有需求',3,'medium'),
            ('我需要再想想。',{},'',0,'low')]
        for i,(text,signals,rejected,total,level) in enumerate(cases):
            raw={'fields':{},'evidence':{},'signals':{k:{'speaker':'customer','quote':q} for k,q in signals.items()},
                 'rejection':{'speaker':'customer','quote':rejected}}
            prefix='销售：我加您微信发资料，可以吗？\n' if i==2 else ''
            lead,meta=assemble(prefix+'客户：'+text,raw,'example')
            with self.subTest(i=i):
                self.assertIn(f'评分 {total}/10',lead['intent_reason'])
                self.assertEqual(lead['intent_level'],level)
                self.assertEqual(bool(meta['rejection']['quote']),i==3)

    def test_final_grounding_and_optional_review(self):
        from agent import assemble
        line='张总，138xxxx1234，销售的报价是三万，四五个账号，下周一试用。'
        fields={'contact_title':'总','phone':'13867891234','demand_summary':'智能出图',
                'shejishi':'45','call_time':'下周一','company_name':'虚构的公司'}
        raw={'fields':fields,'evidence':{k:{'quote':line,'speaker':'customer'} for k in fields},
             'signals':{'budget':{'quote':'销售的报价是三万','speaker':'customer'}}}
        lead,meta=assemble('销售：我们支持智能出图。\n客户：'+line,raw,'example')
        self.assertTrue(all(not lead[k] for k in fields))
        self.assertEqual(meta['scorecard']['budget']['points'],0)
        case=EXAMPLES[0]
        storage.add_candidate('木里木外','杭州','全屋定制','合成测试公司','隔离测试材料',human_confirmed=True)
        lead,meta=assemble(case['transcript'],case['data'],'model')
        self.assertFalse(lead['need_human_review'])
        self.assertEqual(meta['review_reasons'],[])

    def test_scoring_and_reused_actions(self):
        from agent import assemble
        def scored(**quotes):
            raw={'fields':{},'evidence':{},'signals':{k:{'quote':v,'speaker':'customer'} for k,v in quotes.items()}}
            return assemble('\n'.join('客户：'+q for q in quotes.values()),raw,'example')
        lead,m=scored(replacement='我想换掉旧软件',pain='我想换掉旧软件',price_inquiry='一年多少钱',
                      budget='一年多少钱',scale='有80个账号')
        self.assertEqual(lead['intent_level'],'low')
        self.assertEqual([m['scorecard'][k]['points'] for k in ('replacement','pain','budget','scale','price_inquiry')],[1,0,0,0,1])
        lead,m=scored(replacement='我想换掉旧软件',price_inquiry='报价多少',next_step='把报价发给我')
        self.assertEqual(lead['intent_level'],'medium')
        self.assertEqual(sum(v['points'] for v in m['scorecard'].values()),4)
        lead,m=scored(timeline='下周安排演示',next_step='安排演示',budget='预算还没定')
        self.assertEqual(sum(v['points'] for v in m['scorecard'].values()),3)
        self.assertEqual(m['intent_basis'],'positive_evidence')

    def test_background_turns_do_not_supply_fields_or_followup(self):
        from agent import analyze
        turns=[('客户','我们叫星河装修，需要量房。下周安排试用。'),('销售','我发资料给您好吗？'),('客户','好。')]
        seg=[dict(segment_id=i,text=q,role=r,start=i,end=i+1,call_membership='suspected_background' if i<2 else '')
             for i,(r,q) in enumerate(turns)]
        ev={'speaker':'customer','quote':turns[0][1]}
        raw=dict(company_raw='星河装修',fields={'demand_summary':'需要量房'},evidence={'demand_summary':ev},
                 signals={k:ev for k in ('timeline','next_step','demand')})
        lead,meta=analyze('\n'.join(r+'：'+q for r,q in turns),raw,segments=seg,public_lookup=True)
        self.assertEqual((lead['company_name'],lead['demand_summary'],meta['szse_lookup']['status']),('','','skipped'))
        self.assertFalse(any(v['points'] for v in meta['scorecard'].values()))
        self.assertTrue(any('疑似背景人声' in r for r in meta['review_reasons']))

    def test_contact_segment_grounding(self):
        from agent import assemble
        def run(turns,excluded=()):
            seg=[dict(segment_id=f's{i}',text=t,role=r,start=i*3,end=i*3+2,
                      intent_excluded=i in excluded) for i,(r,t) in enumerate(turns)]
            raw={'fields':{},'evidence':{},'signals':{'passive_contact':{'speaker':'customer','quote':'对'}}}
            return assemble('\n'.join(r+'：'+t for r,t in turns),raw,'example',segments=seg)[1]['scorecard']
        unrelated=[('销售','您昨天留了手机号，是要了解软件吗？'),('客户','对')]
        offer=[('销售','我给您发资料，可以吗？'),('客户','对')]
        for turns in [unrelated,[('销售','外卖到了吗？'),('客户','对')],offer[:1]+[('客户','【听不清】对')]]:
            self.assertEqual(sum(v['points'] for v in run(turns).values()),0)
        self.assertEqual(run(offer,[1])['passive_contact']['points'],0)
        bound=run(unrelated+offer+unrelated)['passive_contact']
        self.assertEqual((bound['points'],[s['segment_id'] for s in bound['spans']],
                          [s['segment_id'] for s in bound['sales_spans']]),(1,['s3'],['s2']))

    def test_contact_initiative_and_agreement(self):
        from agent import assemble
        def card(text, extra=None):
            raw={'fields':{},'evidence':{},'signals':extra or {}}
            return assemble(text,raw,'example')[1]['scorecard']
        cases=[
            ('销售：我可以加您微信吗？\n客户：可以。','passive_contact',1),
            ('销售：加个微信好吗？\n客户：好，你加我微信。','passive_contact',1),
            ('销售：方便加微信吗？\n客户：可以。\n客户：你加我微信吧。','passive_contact',1),
            ('销售：我加您微信，再安排试用好吗？\n客户：可以。','passive_contact',1),
            ('客户：麻烦把联系方式发给我。','active_contact',2),
            ('客户：你的手机号是多少？','active_contact',2),
            ('客户：可以加你微信吗？','active_contact',2),
            ('客户：你加我微信吧。\n客户：加我微信聊。','active_contact',2),
            ('客户：请把报价单发给我。','active_contact',2),
            ('销售：我明早发正式报价单，可以吗？\n客户：没问题。','next_step',3),
            ('客户：就定周三下午演示。','next_step',3)]
        for text,key,expected in cases:
            with self.subTest(text=text):
                result=card(text)
                self.assertEqual(result[key]['points'],expected)
                self.assertEqual(sum(v['points'] for v in result.values()),expected)
        for text in ('销售：加个微信吧。\n客户：不要加我微信。','客户：明天能安排演示吗？','销售：下周安排试用。\n客户：再说吧。'):
            self.assertEqual(sum(v['points'] for v in card(text).values()),0)
        line='我想换软件，你加我微信，一年多少钱？'
        signals={k:{'speaker':'customer','quote':q} for k,q in
                 [('replacement','我想换软件'),('price_inquiry','一年多少钱'),('next_step','你加我微信'),('active_contact','你加我微信')]}
        result=card('客户：'+line,signals)
        self.assertEqual([result[k]['points'] for k in ('replacement','price_inquiry','active_contact','next_step')],[1,1,2,0])
        for case,points in zip(EXAMPLES[-3:],(3,4,5),strict=True):
            lead,meta=analyze(case['transcript'],case['data'])
            self.assertEqual(sum(v['points'] for v in meta['scorecard'].values()),points)
            self.assertEqual(lead['intent_level'],'medium')

    def test_sourced_short_name_and_merchant_boundary(self):
        from agent import assemble
        from enterprise import save_external
        save_external([dict(legal_name='合成云岚科技股份有限公司',names=['云岚科技'],area='江苏省南京市',industry='制造业',
                            source='测试资料',source_kind='外部检索 · 深交所')])
        for name,region,tail,expected in [('云岚科技','南京','','合成云岚科技股份有限公司'),
                                         ('云蓝科技','南京','','云蓝科技'),('云岚科技','苏州','','云岚科技'),
                                         ('云岚科技','南京','我们是加盟门店。','云岚科技')]:
            line=f'我们公司简称是{name}，在{region}，属于制造业。'+tail
            raw=dict(fields=dict(area=region,industry='制造业'),evidence={k:dict(quote=line,speaker='customer') for k in ('area','industry')})
            lead,m=assemble('客户：'+line,raw,'example')
            self.assertEqual(lead['company_name'],expected)
            self.assertTrue(m['candidates'])

    def test_contract_is_only_query_across_entry_points(self):
        from web_candidates import context_from_lead
        text='销售：您好，我是云台软件的。\n客户：我们的合同抬头是苏州市吴中区云亭家居店。\n客户：云庭家居店，家庭的庭。\n销售：对接人是叫小郑。\n客户：之前是一个叫李明的人。'
        raw=dict(fields={},evidence={},facts=[],company_raw='苏州市吴中区云亭家居店',brand_name='云台软件',
                 identity_hints=[dict(line=i,name=n,relation=r) for i,n,r in
                                 [(1,'苏州市吴中区云亭家居店','其他企业'),(3,'小郑','销售提名'),(4,'李明','其他企业')]])
        with patch('agent.lookup_szse',return_value=([],dict(status='no_match',message='无命中'))) as lookup,patch('company_dialogue.lookup_szse') as extra:
            lead,m=analyze(text,raw,public_lookup=True)
        expected='苏州市吴中区云庭家居店'
        lookup.assert_called_once_with(expected)
        extra.assert_not_called()
        self.assertEqual(lead['company_name'],expected)
        self.assertEqual(m['company_queries'],[expected])
        self.assertEqual(context_from_lead(lead,m)[0],[expected])
        self.assertEqual([h['relation'] for h in m['identity_hints'][:3]],['客户合同主体','服务人员','服务人员'])
        self.assertFalse(m['legal_name'])

    def test_contract_spelling_and_service_followup(self):
        from agent import assemble
        text='客户：我们合同上是苏州市吴中区云亭家居店。\n客户：云庭家居店，家庭的庭。\n客户：我要换客服。\n销售：我先联系主管。'
        raw=dict(fields={},evidence={},facts=[dict(kind='replacement',status='explicit',basis='switch',
            summary='要求换客服',ref=dict(line=2,quote='我要换客服。'))],
            service_followup=[dict(line=3,quote='我先联系主管。')])
        lead,m=assemble(text,raw,'model')
        self.assertEqual(lead['company_name'],'苏州市吴中区云庭家居店')
        self.assertEqual(lead['area'],'苏州市吴中区')
        self.assertFalse(m['legal_name'])
        self.assertEqual(m['scorecard']['replacement']['points'],0)
        self.assertEqual(m['evidence']['next_action']['speaker'],'sales')
        self.assertIn('我先联系主管',lead['next_action'])
        self.assertFalse(assemble(text.replace('我们合同','他们合同'),raw,'model')[0]['company_name'])
        self.assertEqual(assemble(text.replace('家庭的庭','不确定'),raw,'model')[0]['company_name'],'苏州市吴中区云亭家居店')

    def test_industry_and_role_evidence(self):
        from agent import assemble
        from enterprise import rank_results
        rows=[dict(names=['测试云桥'],legal_name=name,industry=sector,area='杭州')
              for name,sector in [('甲','建材零售'),('乙','定制家居')]]
        hits=rank_results(rows,['测试云桥'],'杭州','全屋定制')
        self.assertEqual(hits[0]['legal_name'],'乙')
        self.assertIn('行业词库关联',hits[0]['basis'])
        self.assertFalse(hits[0]['auto_match'])
        self.assertFalse(rank_results(rows,['无关字号'],'杭州','全屋定制'))
        raw=dict(fields={},evidence={},facts=[],company_raw='测试软件',
                 identity_hints=[dict(line=0,name='测试软件',relation='软件产品'),
                                 dict(line=1,name='云桥工坊',relation='门店'),
                                 dict(line=2,name='虚构全称',relation='自称')])
        lead,m=assemble('客户：我用测试软件。\n客户：我的店叫云桥工坊。\n销售：明白。',raw,'model')
        self.assertEqual(m['company_queries'],['云桥工坊'])
        self.assertEqual(lead['company_name'],'云桥工坊')
        self.assertFalse(m['legal_name'])
        self.assertTrue(lead['need_human_review'])

    def test_private_directory_and_spoken_candidates(self):
        from agent import assemble
        path=storage.DB.parent/'directory.csv'
        path.write_text('legal_name,aliases,area,industry,entity_type,source\n'
                        '测试甲经营部,合成装饰,南京,装修,经营主体,合成材料甲\n'
                        '测试乙经营部,合成装饰,苏州,装修,经营主体,合成材料乙\n',encoding='utf-8-sig')
        with patch('enterprise.DIRECTORY',path):
            text='销售：公司名称是“合成装饰”吗？\n客户：我在苏州。'
            raw=dict(facts=[],fields=dict(area='苏州'),evidence=dict(area=dict(quote='我在苏州。',speaker='customer')))
            lead,m=assemble(text,raw,'model')
            self.assertEqual([r['legal_name'] for r in m['candidates']],['测试乙经营部','测试甲经营部'])
            self.assertFalse(m['legal_name'])
            self.assertTrue(lead['need_human_review'])
            self.assertFalse(assemble(text,raw,'example')[1]['candidates'])

    def test_domestic_provider_and_resolver(self):
        from enterprise import scan_szse,external_candidates
        from agent import assemble
        # Synthetic transport fixture using publicly documented issuer identity.
        with patch('enterprise.requests.get') as get:
            get.return_value.json.side_effect=[
                {'stockList':[{'code':'300616','zwjc':'尚品宅配','category':'A股'}]},
                {'data':{'agdm':'300616','gsqc':'广州尚品宅配家居股份有限公司','zcdz':'广州','sshymc':'制造业'}}]
            profiles,hits=scan_szse('尚品宅佩')
            self.assertEqual((len(profiles),hits),(1,1))
            self.assertEqual(get.call_args.kwargs['params'],{'secCode':'300616'})
        legal='广州尚品宅配家居股份有限公司'
        for raw,expect in [(legal,legal),('尚品宅配',''),('尚品宅佩',''),('未披露样本','')]:
            lead,meta=assemble('客户：我们叫'+raw,{'company_raw':raw,'fields':{},'evidence':{}},'example')
            self.assertEqual(meta['legal_name'],expect)
            self.assertEqual(bool(meta['candidates']),raw!='未披露样本')
        self.assertIn('拼音相同',external_candidates(['尚品宅佩'],'广州','家具')[0]['basis'])
        line='我们就是尚品宅配，证券代码是300616。'
        lead,meta=assemble('客户：'+line,{'fields':{},'evidence':{},'company_raw':'尚品宅配'},'example')
        self.assertEqual(lead['company_name'],legal)
        self.assertEqual(meta['evidence']['company_name']['quote'],line)
        self.assertIn('300616',meta['evidence']['company_name']['source'])
        lead,meta=assemble('客户：我们加盟的是'+legal,{'company_raw':'尚品宅配','brand_name':'尚品宅配',
                           'legal_name':legal,'fields':{},'evidence':{}},'example')
        self.assertEqual((meta['legal_name'],lead['company_name']),('','尚品宅配'))
        self.assertTrue(lead['need_human_review'])
        with patch('enterprise.requests.get',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                scan_szse('尚品宅配')
        self.assertEqual(len(external_candidates(['尚品宅配'],'','')),1)

    def test_commercial_contract_offline(self):
        from enterprise import search_qcc,external_candidates,QCC_URL
        with patch.dict(os.environ,QCC_APP_KEY='fixture',QCC_SECRET_KEY='fixture-secret'),patch('enterprise.requests.get') as get:
            get.return_value.json.return_value={'Status':'200','Result':[{'Name':'合成家具经营部','KeyNo':'fixture',
                'Address':'合成地区','CreditCode':'仅测试'}]}
            self.assertEqual(len(search_qcc('合成家具')),1)
            self.assertEqual(get.call_args.args,(QCC_URL,))
            self.assertEqual(get.call_args.kwargs['params']['pageIndex'],1)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertEqual(len(get.call_args.kwargs['headers']['Token']),32)
            get.return_value.json.return_value={'Status':'403','Result':[]}
            with self.assertRaises(ValueError):
                search_qcc('未授权')
            self.assertFalse(external_candidates(['未授权'],'',''))

    def test_failed_tls_provenance_and_review(self):
        from requests.exceptions import SSLError
        from enterprise import save_external
        case=next(e for e in EXAMPLES if e['name'].startswith('公开企业还原'))
        cached={'security_code':'300616','legal_name':'广州尚品宅配家居股份有限公司','names':['尚品宅配'],
                'area':'广州','industry':'制造业','source':'https://www.szse.cn/certificate/individual/index.html?code=300616',
                'source_kind':'外部检索 · 深交所','retrieved_at':1700000000}
        with patch('enterprise.requests.get',side_effect=SSLError('CERTIFICATE_VERIFY_FAILED')) as get:
            for present in (False,True):
                if present:
                    save_external([cached])
                lead,meta=analyze(case['transcript'],case['data'],public_lookup=True)
                self.assertEqual(meta['szse_lookup']['status'],'failed')
                self.assertTrue(meta['szse_lookup']['attempted_at'])
                self.assertEqual(len(meta['candidates']),int(present))
                self.assertTrue(lead['need_human_review'])
                reasons=' '.join(meta['review_reasons'])
                self.assertIn('联系电话',reasons)
                self.assertIn('联网未完成',reasons)
                if present:
                    row=meta['candidates'][0]
                    self.assertEqual((row['retrieval_mode'],row['source'],row['retrieved_at']),('历史缓存',cached['source'],1700000000))
                    self.assertIn('企业主体未核实',reasons)
            self.assertEqual(get.call_count,2)
            self.assertTrue(all(call.kwargs.get('verify',True) for call in get.call_args_list))

    def test_appointment_time_is_known_once(self):
        from agent import assemble
        empty={'fields':{},'evidence':{}}
        for line in ('客户：下周安排试用。','客户：就定周三开通试用。','销售：明天安排试用可以吗？\n客户：可以。'):
            lead,meta=assemble(line,empty,'model')
            card=meta['scorecard']
            self.assertEqual((card['next_step']['points'],card['timeline']['points']),(3,0))
            self.assertIn('时间已知，按去重规则处理',lead['intent_reason'])
            self.assertNotIn('上线时间待了解',lead['intent_reason'])
            self.assertIn(card['timeline']['evidence'],line)
        lead,_=assemble('客户：试用时间还没定。',empty,'model')
        self.assertIn('上线时间待了解',lead['intent_reason'])
        lead,meta=assemble('客户：就定周三试用。下个月上线。',{**empty,'signals':{
            'timeline':{'quote':'下个月上线','speaker':'customer'}}},'model')
        self.assertEqual(meta['scorecard']['timeline']['points'],2)

    def test_batch_corrections(self):
        import csv
        import io
        import streamlit as st
        ids=[]
        for i in (0,1):
            lead,meta=self.example(i)
            ids.append(storage.save(EXAMPLES[i]['transcript'],'example',lead,meta))
        snapshots={r['id']:r['current_json'] for r in storage.list_leads()}
        with self.assertRaises(ValueError):
            storage.correct_batch(ids,'low','测试',{ids[0]:snapshots[ids[0]]})
        self.assertFalse(storage.logs(ids[0]))
        storage.correct_batch(ids,'low','隔离测试原因',snapshots)
        for row in storage.list_leads():
            self.assertEqual(row['original_json'],snapshots[row['id']])
            self.assertEqual(json.loads(row['current_json'])['intent_level'],'low')
            self.assertEqual((row['review_status'],row['company_verification_status']),('pending','unverified'))
            self.assertEqual(storage.logs(row['id'])[0]['action'],'batch_edit')
        with patch('streamlit.download_button',wraps=st.download_button) as download:
            app=AppTest.from_file('main.py',default_timeout=25).run()
            app.sidebar.radio[0].set_value('导出').run()
            self.assertFalse(app.exception)
            data=json.loads(download.call_args_list[-3].args[1])
            csv_rows=list(csv.DictReader(io.StringIO(download.call_args_list[-2].args[1].decode('utf-8-sig'))))
            self.assertEqual(len(data),len(ids))
            for obj,line in zip(data,csv_rows,strict=True):
                self.assertTrue(set(FIELDS)<=obj.keys())
                self.assertEqual(str(obj['id']),line['id'])
                self.assertEqual((obj['mode'],line['intent_level'],line['company_verification_status']),('example','low','unverified'))

    def test_three_export_formats(self):
        import codecs
        import csv
        import io
        import streamlit as st
        from openpyxl import load_workbook
        lead,meta=self.example()
        lead.update(company_name='测试企业',phone='013800001234',demand_summary='=样例,"保留引号"\n第二行')
        meta.update(legal_name='测试企业',candidates=[{'legal_name':'测试企业','security_code':'000001'}])
        reviewed=storage.save('隔离已审核','example',lead,meta)
        storage.confirm_batch([reviewed],'核对测试')
        pending=storage.save('隔离待审核','example',lead,meta)
        app=AppTest.from_file('main.py').run()
        with patch('streamlit.download_button',wraps=st.download_button) as downloads:
            app.sidebar.radio[0].set_value('导出').run()
            for scope,ids in [('全部',{pending,reviewed}),('已审核',{reviewed})]:
                app.selectbox[0].set_value(scope).run()
                self.assertFalse(app.exception)
                self.assertTrue(any(f'{len(ids)} 条' in w.value for w in app.caption))
                js,cs,xl=[c.args[1] for c in downloads.call_args_list[-3:]]
                data=json.loads(js)
                self.assertEqual({r['id'] for r in data},ids)
                self.assertTrue(cs.startswith(codecs.BOM_UTF8))
                csv_rows=list(csv.DictReader(io.StringIO(cs.decode('utf-8-sig'),newline='')))
                book=load_workbook(io.BytesIO(xl))
                sheet=book['销售线索']
                fields=[r[1] for r in list(book['字段说明'].values)[1:]]
                self.assertEqual(sheet.freeze_panes,'A2')
                self.assertEqual(sheet.auto_filter.ref,sheet.dimensions)
                for obj,line,cells in zip(data,csv_rows,list(sheet.rows)[1:],strict=True):
                    self.assertEqual(set(obj),set(fields))
                    for key,cell in zip(fields,cells,strict=True):
                        self.assertEqual(line[key],str(obj[key]))
                        expected=str(obj[key]) if key=='id' else obj[key]
                        self.assertEqual(cell.value if cell.value is not None else '',expected)
                        if key in ('phone','security_code','demand_summary'):
                            self.assertEqual(cell.data_type,'s')
                            self.assertEqual(cell.number_format,'@')
                    self.assertEqual(obj['phone'],'013800001234')
                    self.assertEqual(obj['security_code'],'000001')

    def test_insufficient_evidence_is_distinct_from_rejection(self):
        from agent import assemble
        data={'fields':{},'evidence':{}}
        low,meta=assemble('客户：先看看。',data,'model')
        self.assertEqual((low['intent_level'],meta['intent_basis']),('low','insufficient_positive_evidence'))
        self.assertTrue(low['need_human_review'])
        self.assertIn('积极证据不足',low['intent_reason'])
        denied,meta=self.example(2)
        self.assertEqual(meta['intent_basis'],'explicit_rejection')
        self.assertIn(meta['rejection']['quote'],denied['intent_reason'])

    def test_quantity_units_and_customer_attribution(self):
        from agent import assemble
        quote='我们设计部有十人，四五个使用账号，实际三个人在用。'
        sizes={'department':'十','accounts':'四五','users':'三','designers':'四五'}
        data={'fields':{'shejishi':'四五'},'evidence':{'shejishi':{'speaker':'customer','quote':quote}},
              'quantities':{k:{'value':v,'quote':quote} for k,v in sizes.items()}}
        lead,meta=assemble('客户：'+quote,data,'model')
        self.assertEqual(lead['shejishi'],'')
        self.assertEqual({k:v['value'] for k,v in meta['quantities'].items()},
                         {'department':'十','accounts':'四五','users':'三'})
        lead,meta=assemble('销售：'+quote+'\n客户：好的。',data,'model')
        self.assertEqual(meta['quantities'],{})

    def test_ambiguous_number_and_unknown_budget(self):
        from agent import assemble
        scale={'quote':'45位吧','speaker':'customer'}
        rejection={'quote':'预算还没定','speaker':'customer'}
        lead,meta=assemble('客户：45位吧。\n客户：预算还没定。',{'fields':{},'evidence':{},
                           'signals':{'scale':scale},'rejection':rejection},'model')
        self.assertEqual(meta['scorecard']['scale']['points'],0)
        self.assertEqual(meta['unresolved_scale'],scale)
        self.assertEqual(meta['intent_basis'],'insufficient_positive_evidence')
        self.assertFalse(lead['shejishi'])

    def test_domestic_brand_is_not_a_dealer_identity(self):
        from agent import assemble
        text='客户：我们店是做欧派的。'
        lead,meta=assemble(text,{'company_raw':'欧派','brand_name':'欧派','fields':{},'evidence':{}},'model')
        self.assertEqual(lead['company_name'],'欧派')
        self.assertFalse(meta['candidates'][0]['auto_match'])
        self.assertIn('oppein.com',meta['candidates'][0]['source'])
        self.assertIn('不能说明企业不存在',meta['company_search_scope'])

    def test_grounding_and_denial(self):
        case = EXAMPLES[0]
        data = dict(case['data'], fields=dict(case['data']['fields'],phone='555',contact_title='经理'),
                    evidence=dict(case['data']['evidence'],contact_title={'speaker':'customer','quote':'经理'}))
        lead, meta = analyze(case['transcript']+'\n销售：经理\n客户：不要再联系。', data)
        self.assertEqual((lead['phone'],lead['contact_title'],lead['intent_level']), ('','','low'))
        self.assertTrue(meta['rejection']['quote'])

    def test_resolution(self):
        for name in ('核验样本甲','核验样本乙'):
            storage.add_candidate('木里木外','杭州','全屋定制',name,'测试夹具',human_confirmed=True)
        self.assertEqual(storage.candidates('木里木外','苏州'), [])
        self.assertEqual(storage.candidates('木里木外','杭州','装修'), [])
        with patch.dict(os.environ, API_KEY='local-test',BASE_URL='http://localhost/v1',MODEL='fixture'), patch('agent.OpenAI') as client:
            case = EXAMPLES[0]
            client.return_value.chat.completions.create.return_value.choices[0].message.content = json.dumps(dict(case['data'],facts=[]))
            lead, meta = analyze(case['transcript'])
        self.assertEqual(len(meta['candidates']),2)
        self.assertEqual(lead['company_name'],'木里木外')
        self.assertTrue(lead['need_human_review'])

    def test_semantic_ambiguity_preserves_quotes_without_points(self):
        from agent import assemble
        rows=[('background','activity','我们经营民宿'),('benefit','desired_outcome','希望接待更快'),
              ('learning','study','先学一下排版'),('pain','desired_outcome','希望能减少返工'),
              ('purchase_plan','purchase','也许以后采购')]
        raw={'fields':{},'evidence':{},'facts':[
            dict(kind=k,basis=b,status='unclear' if k=='purchase_plan' else 'explicit',
                 summary=q,ref=dict(line=i,quote=q)) for i,(k,b,q) in enumerate(rows)]}
        lead,meta=assemble('\n'.join('客户：'+q for _,_,q in rows),raw,'model')
        self.assertEqual(sum(v['points'] for v in meta['scorecard'].values()),0)
        self.assertEqual(lead['demand_summary'],'学习兴趣：先学一下排版')
        self.assertIn('希望能减少返工',str(meta['rejected_facts']))
        self.assertIn('也许以后采购',str(meta['rejected_facts']))

    def test_area_and_disputed_timing(self):
        from agent import assemble
        turns=['客户：我们在江苏省南京市。','销售：具体在哪个区？','客户：雨花台区。','客户：希望越早越好。','客户：我要批量打印。']
        raw={'fields':{'area':'江苏省南京市雨花台区'},'evidence':{'area':{'quote':'江苏省南京市','speaker':'customer'}},
             'facts':[dict(kind=k,summary=q,status='explicit',basis=b,ref=dict(line=i,quote=q))
                      for i,k,b,q in [(3,'timeline','scheduled','希望越早越好'),(4,'demand','capability','我要批量打印')]]}
        lead,m=assemble('\n'.join(turns),raw,'model')
        self.assertEqual(lead['area'],'江苏省南京市雨花台区')
        self.assertEqual([v['segment_id'] for v in m['evidence']['area']['spans']],[0,2])
        self.assertEqual(m['scorecard']['timeline']['points'],0)
        self.assertEqual(m['scorecard']['demand']['points'],2)
        self.assertIn('批量打印',lead['demand_summary'])
        turns[2]='销售：雨花台区。'
        self.assertFalse(assemble('\n'.join(turns),raw,'model')[0]['area'])

    def test_local_compatible_endpoint(self):
        case = next(e for e in EXAMPLES if e['name'].startswith('公开企业还原'))
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path,json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                # Model supplies an explicit timing slot; the fixture omits it.
                fields=dict(case['data'],signals={**case['data']['signals'],
                    'timeline':{'quote':'下周','speaker':'customer'}})
                fields['facts']=[dict(kind='demand',status='explicit',basis='capability',summary='需要打通拆单',ref=dict(line=1,quote='需要打通拆单'),context=[]),
                                 dict(kind='trial_request',status='explicit',basis='other',summary='下周安排试用',ref=dict(line=2,quote='下周安排试用'),context=[]),
                                 dict(kind='timeline',status='explicit',basis='scheduled',summary='下周',ref=dict(line=2,quote='下周'),context=[])]
                payload={'choices':[{'index':0,'message':{'role':'assistant','content':json.dumps(fields)}}]}
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(('127.0.0.1',0),Handler) as server:
            worker = threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                with patch.dict(os.environ,API_KEY='test-only',MODEL='qwen3.8-flash',BASE_URL=f'http://127.0.0.1:{server.server_port}/compatible-mode/v1'):
                    lead,meta = analyze(case['transcript'])
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(requests[0][0],'/compatible-mode/v1/chat/completions')
        self.assertIs(requests[0][1]['enable_thinking'],False)
        self.assertEqual(requests[0][1]['response_format'],{'type':'json_object'})
        from agent import numbered_input
        self.assertEqual(requests[0][1]['messages'][-1]['content'],numbered_input(case['transcript']))
        self.assertEqual((lead['intent_level'],meta['mode']),('medium','model'))
        fixed,fixed_meta=analyze(case['transcript'],case['data'])
        self.assertEqual(fixed['intent_level'],lead['intent_level'])
        self.assertEqual(meta['scorecard']['trial_request']['points'],2)
        self.assertEqual(meta['scorecard']['timeline']['points'],0)

    def test_typo_is_candidate_only(self):
        from agent import assemble
        case = EXAMPLES[0]
        storage.add_candidate('木里木歪','杭州','全屋定制','测试登记全称','隔离测试材料',human_confirmed=True)
        lead, meta = assemble(case['transcript'],case['data'],'model')
        self.assertEqual(lead['company_name'],'木里木外')
        self.assertFalse(meta['candidates'][0]['auto_match'])
        self.assertTrue(lead['need_human_review'])
        storage.add_candidate('木里木外','杭州','全屋定制','测试登记全称','隔离测试材料',human_confirmed=True)
        lead, meta = assemble(case['transcript'],case['data'],'model')
        self.assertEqual(lead['company_name'],'测试登记全称')
        self.assertEqual(meta['evidence']['company_name']['source'],'隔离测试材料')

    def test_audit(self):
        lead, meta = self.example()
        rid = storage.save(EXAMPLES[0]['transcript'],'example',lead,meta)
        with self.assertRaises(ValueError):
            storage.update_lead(rid,lead,'   ')
        with self.assertRaises(ValueError):
            storage.confirm_batch([rid,rid+1],'核对')
        self.assertFalse(storage.logs(rid))
        storage.update_lead(rid,dict(lead,company_name='显示名称'),'仅修改抬头',True)
        self.assertFalse(storage.list_leads(True))
        item, = storage.list_leads(review_status='reviewed',company_verification_status='unverified')
        self.assertFalse(json.loads(item['current_json'])['need_human_review'])
        self.assertEqual(json.loads(item['original_json']),lead)
        for name,source,checked in [('测试核验名','材料',False),('测试核验名',' ',True),('','材料',True)]:
            with self.assertRaises(ValueError):
                storage.verify_company(rid,name,source,human_confirmed=checked)
        self.assertFalse(storage.candidates('木里木外','杭州','全屋定制','example'))
        storage.verify_company(rid,'测试核验名','演示材料 A',human_confirmed=True)
        self.assertFalse(storage.list_leads(review_status='reviewed',company_verification_status='unverified'))
        self.assertEqual(storage.logs(rid)[0]['action'],'verify_company')
        self.assertEqual(self.example()[0]['company_name'],'测试核验名')
        self.assertFalse(storage.candidates('木里木外','杭州','全屋定制'))

    def test_legacy_database(self):
        with patch.object(storage,'DB',storage.DB.with_name('legacy.sqlite3')):
            with storage.connect() as c:
                c.execute("""CREATE TABLE leads(id INTEGER PRIMARY KEY,created_at TEXT,transcript TEXT,mode TEXT,
                          original_json TEXT,current_json TEXT,metadata_json TEXT,status TEXT)""")
                for status in ('confirmed','pending','ready'):
                    lead = SQLLead(need_human_review=status=='pending').model_dump_json()
                    c.execute("INSERT INTO leads(original_json,current_json,status) VALUES(?,?,?)",(lead,lead,status))
                c.execute("""CREATE TABLE aliases(id INTEGER PRIMARY KEY,mode TEXT DEFAULT 'model',alias TEXT,area TEXT,
                          industry TEXT,legal_name TEXT,source TEXT,UNIQUE(mode,alias,area,industry,legal_name))""")
                c.execute("INSERT INTO aliases(alias,area,industry,legal_name,source) VALUES('A','B','','C','人工审核 #1')")
            storage.init()
            storage.init()
            self.assertEqual(len(storage.list_leads(True)),2)
            item, = storage.list_leads(review_status='reviewed',company_verification_status='unverified')
            self.assertEqual(item['id'],1)
            self.assertEqual(len(storage.list_leads()),3)
            self.assertFalse(storage.candidates('A','B'))
            with storage.connect() as c:
                self.assertEqual(c.execute('SELECT source FROM aliases').fetchone()[0],'人工审核 #1')

    def test_single_confirmation_page(self):
        app = AppTest.from_file('main.py',default_timeout=25).run()
        app.button[0].click().run()
        app.sidebar.radio[0].set_value('人工审核').run()
        next(w for w in app.text_input if w.label=='修改或确认原因').set_value('已核对通话')
        next(w for w in app.button if w.label=='保存并确认').click().run()
        self.assertFalse(app.selectbox)
        next(w for w in app.radio if w.label=='审核列表').set_value('已审核').run()
        next(w for w in app.checkbox if w.label=='只看未核实企业').check().run()
        self.assertEqual(app.warning[0].value,'企业主体未核实')
        self.assertFalse(app.exception)

    def test_reviewed_company_filter(self):
        ids = []
        for i in (0, 1):
            lead, meta = self.example(i)
            ids.append(storage.save(EXAMPLES[i]['transcript'], 'example', lead, meta))
        verified, unverified = ids
        storage.confirm_batch(ids, '隔离测试：完成审核')
        storage.verify_company(verified, '测试主体甲', '隔离测试材料', human_confirmed=True)

        app = AppTest.from_file('main.py', default_timeout=25).run()
        app.sidebar.radio[0].set_value('人工审核').run()
        next(w for w in app.radio if w.label == '审核列表').set_value('已审核').run()

        def displayed_ids():
            self.assertFalse(app.exception)
            records = next(w for w in app.selectbox if w.label == '查看记录')
            return [int(label.split(' · ')[0][1:]) for label in records.options]

        def only_unverified():
            return next(w for w in app.checkbox if w.label == '只看未核实企业')

        self.assertFalse(only_unverified().value)
        self.assertCountEqual(displayed_ids(), ids)
        only_unverified().check().run()
        self.assertEqual(displayed_ids(), [unverified])
        only_unverified().uncheck().run()
        self.assertCountEqual(displayed_ids(), ids)

    def test_pages(self):
        app = AppTest.from_file('main.py',default_timeout=25).run()
        app.button[0].click().run()
        self.assertEqual(len(storage.list_leads(True)),1)
        app.sidebar.radio[0].set_value('人工审核').run()
        app.multiselect[0].set_value([1])
        app.text_input[0].set_value('已核对原话')
        app.button[0].click().run()
        self.assertFalse(storage.list_leads(True))
        app.sidebar.radio[0].set_value('导出').run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get('download_button')),3)

    def test_duplicate_submission(self):
        app = AppTest.from_file('main.py',default_timeout=25).run()
        self.assertTrue(app.text_area[0].disabled)
        app.button[0].click().run()
        app.run()
        self.assertIn('已有相同记录',[w.value for w in app.warning])
        case = EXAMPLES[0]
        matches = storage.matching_leads(case['transcript'].replace('\n','\r\n')+'\n','example')
        self.assertEqual(len(matches),1)
        self.assertFalse(storage.matching_leads(case['transcript'],'model'))
        original = matches[0]
        with self.assertRaises(storage.DuplicateLead):
            storage.save(case['transcript'],'example',json.loads(original['original_json']),{})
        with patch('agent.OpenAI') as model:
            next(w for w in app.button if w.label=='查看已有记录').click().run()
            self.assertEqual(app.text[0].value,case['transcript'])
            self.assertEqual(len(storage.list_leads()),1)
            next(w for w in app.button if w.label=='重新分析并另存为新记录').click().run()
            model.assert_not_called()
        self.assertFalse(app.exception)
        self.assertEqual(len(storage.list_leads()),2)
        self.assertEqual(storage.list_leads()[-1],original)


if __name__ == '__main__':
    unittest.main()
