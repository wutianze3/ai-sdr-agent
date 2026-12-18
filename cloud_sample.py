"""Beijing asynchronous ASR transport, also used by the historical sample CLI."""
import json
import re
from time import sleep
import uuid
import wave
from pathlib import Path
from urllib.parse import urlsplit,parse_qs

import requests
from dotenv import dotenv_values
from filelock import FileLock

ROOT = Path(__file__).resolve().parent
DIR = ROOT/'private_asr/eaae43960a4e'
CLIP = DIR/'ab.wav'
SHA = '92f9eb58e379e61e6513f74388bf04bc4f5ed79ad754c51d5b58973a11fbd81c'
RATES = {'paraformer-8k-v2':0.00008,'fun-asr':0.00022}
LEDGER = DIR/'cloud_state.json'


def store(path,data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
    temp.replace(path)


def read_json(response):
    if not response.ok:
        try:
            code = str(response.json().get('code',''))
        except ValueError:
            code = ''
        raise RuntimeError(f'HTTP {response.status_code} '+(code if re.fullmatch(r'[A-Za-z.0-9_-]{1,80}',code) else ''))
    return response.json()


def execute(full_call=False):
    clip,sha,directory,prices,seconds = CLIP,SHA,DIR,RATES,100
    if full_call:
        from recordings import audio_files,audio_id
        from dotenv import load_dotenv
        load_dotenv(ROOT/'.env')
        sha='eaae43960a4e42c1793ee9d6d3210589564a9870d2e5ef8d0ce8f92b7718e7a3'
        clip=next(p for p in audio_files() if audio_id(p)==sha)
        directory=DIR/'full'
        directory.mkdir(exist_ok=True)
        prices={'fun-asr':RATES['fun-asr']}
        seconds=694
    if not full_call:
        with wave.open(str(clip)) as w:
            if (w.getframerate(),w.getnchannels(),w.getnframes())!=(8000,1,800000):
                raise RuntimeError('Expected one 100-second mono 8 kHz clip')
    if seconds*sum(prices.values())>1:
        raise RuntimeError('Budget exceeded')
    if not process_cloud(clip,sha,directory,prices,seconds):
        raise RuntimeError('任务仍在执行，可按原任务 ID 继续查询。')


def cloud_config():
    cfg = dotenv_values(ROOT/'.env')
    base = urlsplit(cfg.get('BASE_URL') or '')
    host = base.hostname or ''
    if (not cfg.get('API_KEY') or base.scheme!='https' or
            not (host=='dashscope.aliyuncs.com' or host.endswith('.cn-beijing.maas.aliyuncs.com'))):
        raise ValueError('云端转写需要北京百炼的 API_KEY 和相同地域的 BASE_URL，账号需开通 fun-asr 及文件服务。')
    return 'https://'+host+'/api/v1', {'Authorization':'Bearer '+cfg['API_KEY']}


def process_cloud(clip,sha,directory,prices,seconds,polls=120):
    from recordings import audio_id
    if audio_id(clip)!=sha:
        raise ValueError('所选录音已变化，请刷新并重新核对费用。')
    ledger=directory/'cloud_state.json'
    state = json.loads(ledger.read_text(encoding='utf8')) if ledger.exists() else {
        'sha256':sha,'filename':f'sdr-{uuid.uuid4().hex}{clip.suffix.lower()}','jobs':{}}
    if state['sha256']!=sha:
        raise RuntimeError('Sample does not match ledger')
    complete=all((directory/(m+'.json')).exists() for m in prices)
    if complete and state.get('deleted'):
        return True
    api,headers=cloud_config()
    files = 'https://dashscope.aliyuncs.com/api/v1/files'
    def record():
        store(ledger,state)
    def delete_file():
        fid = state.get('file_id')
        if not fid or state.get('deleted'):
            return
        url = files+'/'+fid
        resp = requests.delete(url,headers=headers,timeout=30,allow_redirects=False)
        if resp.status_code not in (400,404):
            read_json(resp)
        check = requests.get(url,headers=headers,timeout=30,allow_redirects=False)
        gone = check.status_code==400 and check.json().get('code')=='InvalidParameter' and 'not found' in check.json().get('message','').lower()
        if not gone and check.status_code!=404 and check.json().get('code') not in ('NotFound','File.NotFound','InvalidFileId','DataNotExists'):
            raise RuntimeError(f'Deletion unverified: lookup HTTP {check.status_code}')
        state['deleted']=True
        record()
    if complete:
        delete_file()
        return True
    terminal={'FAILED','CANCELED','CANCELLED','request_rejected'}
    if any(j['status'] in terminal for j in state['jobs'].values()):
        delete_file()
        raise ValueError('上次任务失败，临时文件已清理。请核对账号权限及费用后再重试。')
    try:
        for model in prices:
            dest = directory/(model+'.json')
            if dest.exists():
                continue
            job = state['jobs'].get(model)
            if job and not job.get('task_id'):
                raise ValueError('上次提交没有可核对的任务编号。请在百炼核对任务与账单，已阻止重复提交。')
            if not job:
                if not state.get('file_id'):
                    if state.get('upload_attempted'):
                        raise ValueError('上次上传未取得文件编号，请先在百炼文件管理中核对。')
                    state['upload_attempted']=True
                    record()
                    with clip.open('rb') as f:
                        mime={'.mp3':'audio/mpeg','.wav':'audio/wav','.flac':'audio/flac','.ogg':'audio/ogg'}
                        upload=requests.post(files,headers=headers,
                            files={'files':(state['filename'],f,mime[clip.suffix.lower()])},timeout=180,allow_redirects=False)
                        if 400<=upload.status_code<500:
                            state['upload_attempted']=False
                            record()
                        payload=read_json(upload)
                    uploaded=payload['data']['uploaded_files']
                    if not uploaded:
                        raise RuntimeError('File upload rejected')
                    state['file_id']=uploaded[0]['file_id']
                    record()
                meta=read_json(requests.get(files+'/'+state['file_id'],headers=headers,timeout=30,allow_redirects=False))
                url=meta['data']['url']
                u=urlsplit(url)
                q={k.lower() for k in parse_qs(u.query)}
                if not (u.hostname or '').endswith('.aliyuncs.com') or not (q & {'expires','x-oss-expires'}) or not (q & {'signature','x-oss-signature'}):
                    raise RuntimeError('Storage did not supply an expiring signed URL')
                signed=u._replace(scheme='https').geturl()
                state['jobs'][model]={'status':'submitting','estimated_cny':seconds*prices[model]}
                record()
                reply=requests.post(api+'/services/audio/asr/transcription',
                    headers={**headers,'X-DashScope-Async':'enable'},timeout=45,allow_redirects=False,
                    json={'model':model,'input':{'file_urls':[signed]},'parameters':{'diarization_enabled':True,'channel_id':[0]}})
                if reply.status_code in (400,401,403,404,413,415,422,429):
                    state['jobs'][model].update(status='request_rejected',http=reply.status_code)
                    record()
                data=read_json(reply)
                job=state['jobs'][model]
                job.update(task_id=data['output']['task_id'],status='submitted')
                record()
            for attempt in range(polls):
                data=read_json(requests.get(api+'/tasks/'+job['task_id'],headers=headers,timeout=30,allow_redirects=False))
                out=data['output']
                job['status']=out['task_status']
                record()
                if job['status']=='SUCCEEDED':
                    result=out['results'][0]
                    if result.get('subtask_status','SUCCEEDED')!='SUCCEEDED':
                        job['status']='FAILED'
                        record()
                        raise ValueError('云端文件识别失败，请核对格式和音质。')
                    remote=urlsplit(result['transcription_url'])
                    if not (remote.hostname or '').endswith('.aliyuncs.com'):
                        raise RuntimeError('Unexpected result host')
                    raw=read_json(requests.get(remote._replace(scheme='https').geturl(),timeout=30,allow_redirects=False))
                    store(dest,{'model':model,'clip_sha256':sha,'transcripts':raw['transcripts']})
                    job['usage']=data.get('usage',{})
                    record()
                    print(model,'saved',flush=True)
                    break
                if job['status'] not in ('PENDING','RUNNING'):
                    raise RuntimeError(model+' '+job['status'])
                if attempt+1<polls:
                    sleep(3)
            else:
                return False
    finally:
        # An accepted or ambiguous submission can still need the signed input.
        if all((directory/(m+'.json')).exists() for m in prices) or any(
                j['status'] in terminal for j in state['jobs'].values()):
            delete_file()
    return True


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--current-full-call',action='store_true')
    args=parser.parse_args()
    try:
        with FileLock(str(LEDGER)+'.lock',timeout=0):
            execute(args.current_full_call)
    except Exception as exc:
        print('Stopped:',str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        raise SystemExit(1)
