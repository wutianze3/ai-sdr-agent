import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
import recordings
import storage


class RecordingTests(unittest.TestCase):
    def test_role_basis_uses_segment_id_and_quoted_turn(self):
        from role_drafts import apply_proposal,apply_mapping
        rows=[{'segment_id':9,'text':'您需要几位账号','speaker_id':1},
              {'segment_id':4,'text':'两位','speaker_id':2},
              {'segment_id':8,'text':'对','role':'客户','source':'人工已核对','speaker_id':1}]
        result=apply_proposal(rows,{'sales':[8,9],'customer':[4],'basis':{
            '4':{'quote':'账号','reason':'错误引用邻段'},
            '9':{'quote':'几位账号','reason':'询问使用规模'}}})
        self.assertEqual(result[0]['basis_segment_id'],9)
        self.assertEqual(result[0]['basis_quote'],'几位账号')
        self.assertNotIn('basis_quote',result[1])
        self.assertEqual(result[2],rows[2])
        apply_mapping(result,{1:'客户'})
        self.assertNotIn('basis',result[0])
        self.assertEqual(result[2],rows[2])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch.object(storage,'DB',root/'isolated.sqlite3'))
        self.enterContext(patch.dict(os.environ,AUDIO_DIR=str(root),API_KEY='',BASE_URL='',MODEL=''))
        storage.init()
        recordings.init_audio()
        self.path = root/'call.wav'
        with wave.open(str(self.path),'wb') as audio:
            audio.setparams((1,2,16000,0,'NONE','NONE'))
            audio.writeframes(bytes(32000))
        (root/'__MACOSX').mkdir()
        (root/'__MACOSX'/'call.wav').touch()
        (root/'._call.wav').touch()
        self.asr = self.enterContext(patch('recordings.recognition',return_value=(
            'isolated-test',1,[{'text':'您好'},{'text':'暂时不需要'}])))

    def test_cache_and_versions(self):
        self.assertEqual(recordings.audio_files(),[self.path])
        row = recordings.transcribe(self.path)
        self.assertEqual(recordings.transcribe(self.path),row)
        self.asr.assert_called_once()
        digest = row['digest']
        original = recordings.draft(row)
        self.assertTrue(all(s.startswith('不确定：') for s in original.splitlines()))
        self.assertEqual(recordings.save_revision(digest,original,0),1)
        revised = '销售：您好\n客户：暂时不需要'
        self.assertEqual(recordings.save_revision(digest,revised,1),2)
        with self.assertRaises(ValueError):
            recordings.save_revision(digest,original,1)
        self.assertEqual(recordings.latest_revision(digest)['transcript'],revised)
        self.assertEqual(recordings.cached(digest),row)
        with storage.connect() as c:
            self.assertEqual(c.execute('SELECT transcript FROM transcript_revisions WHERE revision=1').fetchone()[0],original)

    def test_audio_page_to_review_and_export(self):
        app = AppTest.from_file('main.py',default_timeout=30).run()
        app.sidebar.radio[0].set_value('真实录音').run()
        next(w for w in app.selectbox if w.label=='转写来源').set_value('vosk').run()
        next(w for w in app.button if w.label=='在本机转写录音').click().run()
        app.text_area[0].set_value('销售：您好\n客户：暂时不需要')
        next(w for w in app.button if w.label=='保存修订版本').click().run()
        submit = '提交真实模型并保存线索'
        self.assertTrue(next(w for w in app.button if w.label==submit).disabled)
        next(w for w in app.button if w.label=='测试模型连接').click().run()
        self.assertTrue(app.error)
        self.assertEqual(storage.list_leads(),[])
        with patch.dict(os.environ,API_KEY='fixture',BASE_URL='http://localhost/v1',MODEL='fixture'), patch('agent.OpenAI') as api:
            response = api.return_value.chat.completions.create.return_value
            response.choices[0].message.content = '{"ok":false}'
            next(w for w in app.button if w.label=='测试模型连接').click().run()
            self.assertTrue(next(w for w in app.button if w.label==submit).disabled)
            response.choices[0].message.content = '{"ok":true}'
            next(w for w in app.button if w.label=='测试模型连接').click().run()
            messages = api.return_value.chat.completions.create.call_args.kwargs['messages']
            self.assertNotIn('暂时不需要',json.dumps(messages,ensure_ascii=False))
            self.assertFalse(next(w for w in app.button if w.label==submit).disabled)
            response.choices[0].message.content = json.dumps({'fields':{},'evidence':{},'facts':[],
                'rejection':{'quote':'暂时不需要','speaker':'customer'}})
            next(w for w in app.button if w.label==submit).click().run()
            self.assertEqual(api.return_value.chat.completions.create.call_args.kwargs['messages'][-1]['content'],'0 销售：您好\n1 客户：暂时不需要')
        item, = storage.list_leads(True)
        self.assertEqual(item['mode'],'model')
        self.assertEqual(json.loads(item['metadata_json'])['recording']['revision'],1)
        self.assertTrue(any('联系电话' in reason for reason in json.loads(item['metadata_json'])['review_reasons']))
        self.assertEqual(json.loads(item['current_json'])['intent_level'],'low')
        app.sidebar.radio[0].set_value('人工审核').run()
        next(w for w in app.text_input if w.label=='企业名称').set_value('人工示例简称')
        next(w for w in app.text_input if w.label=='修改或确认原因').set_value('测试人工修订')
        next(w for w in app.button if w.label=='保存并确认').click().run()
        reviewed, = storage.list_leads(review_status='reviewed',company_verification_status='unverified')
        self.assertEqual(json.loads(reviewed['current_json'])['company_name'],'人工示例简称')
        app.sidebar.radio[0].set_value('导出').run()
        app.selectbox[0].set_value('已审核').run()
        self.assertEqual(len(app.get('download_button')),3)
        self.assertFalse(app.exception)

    def test_engine_history_and_revision_isolation(self):
        from sense_asr import VERSION
        original = recordings.transcribe(self.path)
        with patch('sense_asr.recognition',return_value=(VERSION,1,[{'start':0,'end':1,'text':'测试'}])) as new:
            first = recordings.transcribe(self.path,VERSION)
            self.assertEqual(first,recordings.transcribe(self.path,VERSION))
            second = recordings.transcribe(self.path,VERSION,force=True)
            self.assertEqual(new.call_count,2)
        self.assertNotEqual(first['digest'],second['digest'])
        recordings.save_revision(first['digest'],'客户：测试',0)
        self.assertIsNone(recordings.latest_revision(second['digest']))
        self.assertEqual(recordings.cached(original['digest']),original)
        self.assertEqual(len(recordings.runs(recordings.audio_id(self.path),VERSION)),2)

    def test_cloud_page_switch_submit_resume_and_cache(self):
        import requests
        root=self.path.parent
        second=root/'second.wav'
        with wave.open(str(second),'wb') as audio:
            audio.setparams((1,2,8000,0,'NONE','NONE'))
            audio.writeframes(bytes(32000))
        first_hash,second_hash=map(recordings.audio_id,(self.path,second))
        first_key='fun-asr:'+first_hash
        with storage.connect() as c:
            parts=[{'start':0,'end':1,'speaker_id':0,'text':'第一条测试'}]
            c.execute('INSERT INTO recordings(digest,engine,duration,segments) VALUES(?,?,?,?)',
                      (first_key,recordings.FUN_ASR,1,json.dumps(parts)))
            c.execute('INSERT INTO asr_runs VALUES(?,?,?)',(first_key,first_hash,recordings.FUN_ASR))
        recordings.save_revision(first_key,'客户：第一条测试',0)
        self.enterContext(patch.object(recordings,'ROOT',root))
        self.enterContext(patch('cloud_sample.cloud_config',return_value=('https://test.invalid/api/v1',{})))
        self.enterContext(patch('cloud_sample.sleep'))
        def response(payload,status=200):
            result=requests.Response()
            result.status_code=status
            result._content=json.dumps(payload).encode()
            return result
        post=self.enterContext(patch('cloud_sample.requests.post',side_effect=[
            response({'data':{'uploaded_files':[{'file_id':'f2'}]}}),response({'output':{'task_id':'j2'}})]))
        success={'task_status':'SUCCEEDED','results':[{'transcription_url':'https://result.aliyuncs.com/private'}]}
        get=self.enterContext(patch('cloud_sample.requests.get',side_effect=[
            response({'data':{'url':'https://sample.aliyuncs.com/input?Expires=9&Signature=fixture'}}),
            *[response({'output':{'task_status':'RUNNING'}}) for _ in range(4)],
            response({'output':success}),response({'transcripts':[{'sentences':[
                {'begin_time':100,'end_time':900,'speaker_id':1,'text':'第二条测试'}]}]}),
            response({},404)]))
        delete=self.enterContext(patch('cloud_sample.requests.delete',return_value=response({})))
        app=AppTest.from_file('main.py',default_timeout=30).run()
        app.sidebar.radio[0].set_value('真实录音').run()
        def select(label):
            return next(w for w in app.selectbox if w.label==label)
        def button(label):
            return next(w for w in app.button if w.label==label)
        def grid_text():
            self.assertFalse(app.exception)
            return next(w.value['text'].tolist() for w in app.dataframe if 'source' in w.value.columns)
        self.assertEqual(grid_text(),['第一条测试'])
        select('转写来源').set_value('vosk').run()
        select('本地录音').set_value(second).run()
        self.assertEqual(select('转写来源').value,recordings.FUN_ASR)
        self.assertTrue(any('尚未转写' in w.value for w in app.info))
        self.assertTrue(any('2.000 秒' in w.value and '¥0.0004' in w.value for w in app.caption))
        self.assertFalse(app.dataframe)
        post.assert_not_called()
        get.assert_not_called()
        button('云端转写').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(post.call_count,2)
        self.assertEqual(post.call_args_list[0].kwargs['files']['files'][1].name,str(second))
        self.assertEqual(post.call_args_list[1].kwargs['json']['model'],'fun-asr')
        delete.assert_not_called()
        app.run()
        self.assertEqual(get.call_count,5)
        button('继续查询云端任务').click().run()
        self.assertEqual(grid_text(),['第二条测试'])
        cloud_key=recordings.runs(second_hash,recordings.FUN_ASR)[0]['digest']
        self.assertIsNone(recordings.latest_revision(cloud_key))
        self.assertEqual(recordings.latest_revision(first_key)['revision'],1)
        self.assertEqual(recordings.cloud_status(second_hash),'cached')
        self.assertTrue(json.loads((recordings.cloud_folder(second_hash)/'cloud_state.json').read_text())['deleted'])
        app.run()
        self.assertFalse(any(w.label=='云端转写' for w in app.button))
        self.assertEqual(post.call_count,2)
        delete.assert_called_once()
        self.asr.assert_not_called()
        # Simulate stopping after local download/cleanup but before SQLite import.
        with storage.connect() as c:
            c.execute('DELETE FROM asr_runs WHERE transcript_key=?',(cloud_key,))
            c.execute('DELETE FROM recordings WHERE digest=?',(cloud_key,))
        with patch('cloud_sample.process_cloud',side_effect=AssertionError('cache must stay offline')):
            app.run()
            self.assertEqual(grid_text(),['第二条测试'])

    def test_ambiguous_cloud_submit_is_not_repeated(self):
        import requests
        from unittest.mock import Mock
        digest=recordings.audio_id(self.path)
        self.enterContext(patch.object(recordings,'ROOT',self.path.parent))
        self.enterContext(patch('cloud_sample.cloud_config',return_value=('https://test.invalid/api/v1',{})))
        uploaded=Mock(ok=True,status_code=200)
        uploaded.json.return_value={'data':{'uploaded_files':[{'file_id':'test-file'}]}}
        info=Mock(ok=True)
        info.json.return_value={'data':{'url':'https://test.aliyuncs.com/a?Expires=9&Signature=test'}}
        self.enterContext(patch('cloud_sample.requests.get',return_value=info))
        post=self.enterContext(patch('cloud_sample.requests.post',side_effect=[uploaded,requests.Timeout()]))
        with self.assertRaises(requests.Timeout):
            recordings.transcribe_cloud(self.path,digest,1)
        self.assertEqual(recordings.cloud_status(digest),'unknown')
        with self.assertRaisesRegex(ValueError,'阻止'):
            recordings.transcribe_cloud(self.path,digest,1)
        self.assertEqual(post.call_count,2)

    def test_full_call_editor_preserves_role_provenance_and_history(self):
        from models import SQLLead
        from role_drafts import linked_analyses
        digest=recordings.audio_id(self.path)
        key='fun-asr:'+digest
        profile='fun-asr 全通话'
        parts=[{'start':i,'end':i+1,'speaker_id':speaker,'text':word}
               for i,(speaker,word) in enumerate([(0,'需要几位'),(1,'45位'),(1,'可以')])]
        segments=[dict(s,role_draft=role) for s,role in zip(parts,['销售','客户','不确定'])]
        machine='销售：需要几位\n客户：45位\n不确定：可以'
        partial='不确定：需要几位\n客户：四五位\n不确定：可以'
        with storage.connect() as c:
            c.execute('INSERT INTO recordings(digest,engine,duration,segments) VALUES(?,?,?,?)',
                      (key,profile,3,json.dumps(parts)))
            c.execute('INSERT INTO asr_runs VALUES(?,?,?)',(key,digest,profile))
        origin={'sha256':digest,'transcript_key':key,'engine':profile,'revision':0}
        meta={'recording':dict(origin,revision=1),'before_listening_review':{'recording':origin},
              'segments':segments,'listening_review':[{'evidence':{'quote':'四五位','speaker':'customer','spans':[{'start':1,'end':2}]}}]}
        storage.save(machine,'model',SQLLead().model_dump(),meta)
        recordings.save_revision(key,partial,0)
        app=AppTest.from_file('main.py',default_timeout=30).run()
        app.sidebar.radio[0].set_value('真实录音').run()
        def grid():
            self.assertFalse(app.exception)
            return next(w.value for w in app.dataframe if 'source' in w.value.columns)
        def button(label):
            return next(w for w in app.button if w.label==label)
        self.assertEqual(grid()['source'].tolist(),['机器初判，待核对','人工已核对','角色待定'])
        self.assertEqual(grid()['text'].tolist(),['需要几位','四五位','可以'])
        next(w for w in app.selectbox if w.label=='speaker_id 1 的角色映射').set_value('销售')
        button('应用角色映射到工作稿').click().run()
        self.assertEqual(grid()['role'].tolist(),['销售','客户','销售'])
        self.assertEqual(grid()['checked'].tolist(),[False,True,False])
        self.assertEqual(recordings.latest_revision(key)['revision'],1)
        button('保存修订版本').click().run()
        self.assertEqual(grid()['source'].tolist(),['机器初判，待核对','人工已核对','映射调整，待核对'])
        self.assertEqual(grid()['speaker_id'].tolist(),[0,1,1])
        self.assertEqual(recordings.latest_revision(key)['revision'],2)
        self.assertEqual(recordings.earlier_revisions(key,2)[0]['transcript'],partial)
        self.assertEqual(linked_analyses(key,digest,profile)[0]['current'],1)
        next(w for w in app.selectbox if w.label=='工作稿来源版本').set_value(0).run()
        self.assertFalse(grid()['checked'].any())
        self.assertEqual(grid()['text'].tolist(),[s['text'] for s in parts])
        self.asr.assert_not_called()
