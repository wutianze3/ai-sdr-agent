import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import evaluation as ev
import judgement
import storage
from agent import assemble
from scoring import refusal_evidence
from models import Evidence


class IndependentTests(unittest.TestCase):
    def test_material_offer_is_not_purchase(self):
        for q,keep in [('我们会把价格明细发给您。',True),('之前已经把价格明细发给您了吗？',False)]:
            raw=dict(fields={},facts=[dict(kind='passive_contact',status='explicit',basis='other',
                purpose='purchase',summary='接收资料',ref=dict(line=1,quote='好。'),
                context=[dict(line=0,quote=q)])])
            lead,m=assemble(f'销售：{q}\n客户：好。',raw,'model')
            self.assertEqual(bool(lead['next_action']),keep)
            self.assertEqual(m['scorecard']['next_step']['points'],0)

    def test_nominated_short_name_requires_identity_question(self):
        for q,keep in [('海棠建材，是这家吗？',True),('海棠建材，是在浦东吗？',False)]:
            lead,m=assemble(f'销售：{q}\n客户：对，对。',dict(fields={},facts=[],
                     identity_hints=[dict(line=0,name='海棠建材',relation='销售提名')]),'model')
            self.assertEqual(bool(lead['company_name']),keep)
            self.assertFalse(m['legal_name'])
    def test_unclassified_request_preserved_without_purchase_points(self):
        for q,keep in [('请你帮我加一下微信。',True),('不要给我加微信。',False),('对。',False)]:
            text=f'客户：{q}\n销售：好的，稍后我加您。'
            raw=dict(fields={},facts=[dict(kind='passive_contact',status='explicit',basis='other',
                purpose='unknown',summary='联系',ref=dict(line=0,quote=q),
                context=[dict(line=1,quote='好的，稍后我加您。')])])
            lead,m=assemble(text,raw,'model')
            self.assertEqual(bool(lead['next_action']),keep)
            self.assertFalse(sum(r['points'] for r in m['scorecard'].values()))

    def test_sales_mixed_response_does_not_confirm(self):
        text='销售：是清风家具有限公司吗？\n销售：我看了一下，对呀，您是负责人。\n客户：稍等。'
        lead,m=assemble(text,dict(fields={},facts=[]),'model')
        self.assertFalse(lead['company_name'])
        self.assertEqual(m['company_dialogue']['speaker_cues'][0]['possible_reply']['turn'],1)
    def test_registry_lookup_explicit_reuse(self):
        import os
        import domestic_lookup as dl
        body={'error_code':0,'result':{'data':{'items':[
            dict(id='sample-1',name='松云建材经营部'),dict(id='sample-2',name='松云建材有限公司')]}}}
        with patch.dict(os.environ,JUHE_ENTERPRISE_KEY='fixture'),patch('domestic_lookup.requests.post') as post:
            post.return_value.status_code=200
            post.return_value.json.return_value=body
            self.assertEqual(len(dl.once(dl.JUHE,'松云建材',0)),2)
            with self.assertRaises(ValueError):dl.once(dl.JUHE,'松云建材',0)
            self.assertEqual(post.call_count,1)
            self.assertFalse(post.call_args.kwargs['allow_redirects'])
            self.assertEqual(post.call_args.kwargs['data']['keyword'],'松云建材')
            text='客户：我们公司是松云建材。'
            lead,m=assemble(text,dict(fields={},company_raw='松云建材',facts=[]),'model')
            self.assertEqual(len([c for c in m['candidates'] if c.get('source_id')]),2)
            self.assertTrue(lead['need_human_review'])
            self.assertFalse(m['legal_name'])
            post.return_value.json.return_value={'error_code':219201}
            self.assertEqual(dl.once(dl.JUHE,'无结果测试',0),[])
            with self.assertRaises(ValueError):dl.once(dl.JUHE,'无结果测试',0)
            self.assertEqual(post.call_count,2)
            post.return_value.json.return_value={'error_code':10002}
            with self.assertRaises(ValueError):dl.once(dl.JUHE,'权限测试',0)
            self.assertIn('未完成',dl.previous_call(dl.JUHE,'权限测试')['state'])

    def test_manual_registry_is_not_verified_alias(self):
        import domestic_lookup as dl
        url='https://example.org/public'
        for area in ('甲市','乙市'):
            dl.manual_candidate(area+'松云建材经营部',area,'建材',url,'个体工商户','松云建材')
        rows=dl.external_candidates(['松云建材'],'乙市','建材')
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['area'],'乙市')
        self.assertFalse(any(r['auto_match'] for r in rows))
        self.assertEqual(storage.candidates('松云建材','乙市','建材'),[])
        with self.assertRaises(ValueError):
            dl.manual_candidate('丙市某商店','丙市','','file:///doc','未知','松云建材')
        with self.assertRaises(ValueError):
            dl.manual_candidate('新城商贸有限公司','青森区','',url,'企业法人','虹桥家居','虹桥家居','只有店名虹桥家居')
        dl.manual_candidate('新城商贸有限公司','青森区','',url,'企业法人','虹桥家居','虹桥家居',
                            '新城商贸有限公司 青森区 虹桥家居')
        self.assertFalse(dl.external_candidates(['虹桥家居'],'红林区',''))
        self.assertFalse(dl.external_candidates(['虹桥家居'],'',''))
        self.assertIn('门店展示名',dl.external_candidates(['虹桥家居'],'青森区','')[0]['basis'])

    def test_registration_scope_and_spelling(self):
        import enterprise
        for response,expected in [('请登记这家。','青川商贸有限公司'),('别登记这家。','')]:
            sql,m=assemble('销售：青川商贸有限公司，登记这个行吗？\n客户：'+response,
                           dict(fields={},facts=[]),'model')
            self.assertEqual(sql['company_name'],expected)
            self.assertFalse(m['legal_name'])
            self.assertTrue(sql['need_human_review'])
        lines=['客户：天新清庭','客户：新年的新。']
        self.assertEqual(list(enterprise.spelling_chars('三个木')) ,['森'])
        self.assertEqual(list(enterprise.spelling_chars('木字旁，白色的白')),['柏'])
        self.assertFalse(enterprise.spelling_variants(['天新清庭'],[
            dict(kind='拼字',speaker='客户',quote='新年的新',turn=1)],lines))

    def test_review_requires_distinct_purchase_evidence(self):
        import copy
        text='客户：我们需要跨端同步数据。\n客户：请开通试用账号。\n客户：验收通过后就下单。'
        quotes=[line[3:] for line in text.splitlines()]
        facts=[dict(kind=k,ref=dict(line=i,quote=quotes[i]),summary=quotes[i],
                    basis=b,purpose='purchase',status='conditional' if i==2 else 'explicit')
               for i,(k,b) in enumerate([('demand','capability'),('trial_request','other'),('purchase_plan','purchase')])]
        sql,meta=assemble(text,dict(fields={},facts=facts),'model')
        def result(**kw):
            return dict(level='high',signals=[dict(type=t,line=i,quote=quotes[i]) for i,t in enumerate(['需求','试用','购买意愿'])])
        for block in ('none','risk','denied','missing'):
            lead,m=copy.deepcopy((sql,meta))
            if block=='risk':m['accepted_facts'].append(dict(kind='risk'))
            if block=='denied':m['rejection']['quote']='不采购'
            if block=='missing':m['accepted_facts']=m['accepted_facts'][:2]
            judgement.compare(lead,m,text,None,lambda *args,**kwargs:result())
            self.assertEqual(lead['intent_level'],'high' if block=='none' else 'medium')
            self.assertEqual(m['scorecard'],meta['scorecard'])

    def test_development_history_and_visibility(self):
        import dev_labels as labels
        root=storage.DB.parent
        with patch.object(ev,'OUT',root):
            ev.write(root/'manifest.json',[dict(id=1,sha256='fixture',group='dev'),
                                           dict(id=2,sha256='held',group='blind')])
            ev.write(root/'lock.json',dict(manifest=ev.fingerprint((root/'manifest.json').read_bytes())))
            p=root/'dev'/'1'
            p.mkdir(parents=True)
            ev.write(p/'segments.json',[dict(segment_id=8,start=2,end=4,text='想了解。')])
            data=dict(reviewer='test',intent='medium',company_status='unknown',spoken='',
                      corrected='',legal_name='',source='',risks=[],notes='',
                      selected=dict(company=[],intent=[8],risk=[]))
            with self.assertRaises(ValueError):labels.folder(2)
            labels.save(1,data,False,0)
            with self.assertRaises(ValueError):list(labels.compare(1))
            with self.assertRaises(ValueError):labels.save(1,data,True,0)
            labels.save(1,data,True,1)
            confirmed=labels.latest(1)
            self.assertEqual(confirmed['evidence'][0]['quote'],'想了解。')
            labels.save(1,data,False,2)
            self.assertEqual(len(labels.history(1)),3)
            self.assertTrue(ev.read(labels.history(1)[1])['human_confirmed'])
            self.assertFalse(labels.latest(1)['human_confirmed'])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db=patch.object(storage,'DB',Path(tmp.name)/'isolated.sqlite3')
        db.start()
        self.addCleanup(db.stop)
        storage.init()

    def test_seal_and_paired_metrics(self):
        root=storage.DB.parent
        digest='abc'
        folder=root/'validation'/'4'
        folder.mkdir(parents=True)
        ev.write(root/'manifest.json',[dict(id=4,sha256=digest,group='validation')])
        ev.write(root/'lock.json',dict(manifest=ev.fingerprint((root/'manifest.json').read_bytes())))
        (root/'baseline.zip').write_bytes(b'fixture')
        rows=[dict(text='着急试用',start=1,end=2,segment_id=7)]
        ev.write(folder/'segments.json',rows)
        ev.write(folder/'reference.json',dict(sha256=digest,reviewer='fixture',human_confirmed=True,
                 intent='medium',company_status='absent',spoken='',legal_name='',source='',risks=[],notes='',
                 evidence=[dict(field='intent',segment_id=7,quote='着急试用',start=1,end=2)]))
        with patch.object(ev,'OUT',root):
            ev.seal('validation')
            ev.record_prediction(digest,'baseline',rows,dict(failure='timeout'))
            with self.assertRaises(ValueError):
                ev.record_prediction(digest,'candidate',[dict(rows[0],role='销售')],dict(failure='timeout'))
            from models import SQLLead
            result=dict(sql=SQLLead(intent_level='medium',confidence_score=.5,need_human_review=True).model_dump())
            ev.record_prediction(digest,'candidate',rows,result)
            self.assertEqual(ev.report('validation','baseline')['failed'],1)
            self.assertEqual(ev.report('validation','candidate')['confusion']['medium']['medium'],1)
            with self.assertRaises(FileExistsError):
                ev.record_prediction(digest,'candidate',rows,result)

    def test_human_only(self):
        ref=ev.Reference(sha256='x',reviewer='reviewer',human_confirmed=False,intent='high',
             company_status='unknown',spoken='',legal_name='',source='',risks=[],notes='',
             evidence=[dict(field='intent',segment_id=3,quote='急用',start=1,end=2)])
        rows=[dict(segment_id=3,text='急用',start=1,end=2)]
        with self.assertRaises(ValueError):ref.check('x',rows)
        ref.human_confirmed=True
        ref.check('x',rows)
        with self.assertRaises(ValueError):ref.check('y',rows)
        with self.assertRaises(ValueError):ref.check('x',[dict(rows[0],end=9)])
        result=ev.metrics([(ref,dict(sql={'intent_level':'low'})),(ref,None)])
        self.assertEqual((result['high_to_low'],result['failed'],result['high_recall']),(1,1,[0,2]))

    def test_disagreement_and_source_integrity(self):
        text='客户：想换设备。'
        lead,m=assemble(text,dict(fields={},facts=[]),'model')
        m['candidates']=[dict(legal_name='示例商贸公司',source='核实资料A',area='广州')]
        ev1=dict(type='购买意愿',line=0,quote='想换设备')
        ref=dict(id=0,field='area',quote='广州',line=0,call_quote='想换设备',relation='不足')
        def fixture(system,user,max_tokens):
            self.assertNotIn('scorecard',user)
            self.assertNotIn('intent_level',user)
            return dict(level='high',signals=[ev1,dict(ev1,line=2)],comparisons=[ref,dict(ref,id=2),dict(ref,quote='杭州')])
        judgement.compare(lead,m,text,None,fixture)
        result=m['independent']
        self.assertEqual([r['source'] for r in result['comparisons']],['核实资料A'])
        self.assertEqual(len(result['rejected']),3)
        self.assertEqual(lead['intent_level'],'low')
        self.assertTrue(any('高低意向' in s for s in m['review_reasons']))
        judgement.compare(lead,m,text,None,lambda *a,**kw:None)
        self.assertIn('error',m['independent'])

    def test_spelling_and_address(self):
        import enterprise
        path=storage.DB.parent/'test.csv'
        path.write_text('legal_name,aliases,area,industry,entity_type,source,address\n测试甲,南辰画社,泉州,家装,经营主体,资料甲,东海路26号\n测试乙,南辰画社,泉州,家装,经营主体,资料乙,秋风路11号',encoding='utf8')
        text='销售：单位叫什么呢？\n客户：南晨画社。\n客户：星辰的辰。\n客户：东海路26号。'
        raw=dict(fields={},company_raw='南晨画社',facts=[],entity_clues=[
          dict(line=2,kind='拼字',value='星辰的辰'),dict(line=3,kind='地址',value='东海路26号')])
        with patch.object(enterprise,'DIRECTORY',path):
            lead,m=assemble(text,raw,'model')
        self.assertEqual(m['company_queries'],['南晨画社','南辰画社'])
        self.assertEqual(m['candidates'][0]['source'],'资料甲')
        self.assertIn('通话地址',m['candidates'][0]['basis'])
        self.assertFalse(m['legal_name'])
        self.assertTrue(lead['need_human_review'])

    def test_scope_and_stop(self):
        self.assertTrue(refusal_evidence(['我们决定停止采购'],Evidence())[0].quote)
        self.assertFalse(refusal_evidence(['我们决定停止采购','改为试用企业版'],Evidence())[0].quote)
        text='客户：明年计划开到八家店。'
        lead,m=assemble(text,dict(fields={'mendian':'八家店'},facts=[],
            evidence={'mendian':dict(quote='八家店',speaker='customer')}),'model')
        self.assertEqual(lead['mendian'],'')
        self.assertTrue(any('现状' in s for s in m['review_reasons']))

    def test_trial_and_commitment_do_not_replace_score(self):
        events=[('demand','capability','需要同步源文件'),('trial_request','other','请安排一次演示'),
                ('purchase_plan','purchase','我们已经决定采购五套')]
        raw=dict(fields={},facts=[dict(kind=k,basis=b,purpose='purchase',summary=q,status='explicit',
                 ref=dict(line=i,quote=q)) for i,(k,b,q) in enumerate(events)])
        lead,m=assemble('\n'.join('客户：'+q for k,b,q in events),raw,'model')
        self.assertEqual((lead['intent_level'],m['business_profile']['candidate']),('medium','high'))
        self.assertTrue(lead['need_human_review'])
