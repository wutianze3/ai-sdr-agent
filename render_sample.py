"""Generate the private comparison locally; never calls an ASR service."""
import html
import json
from importlib.metadata import version

from cloud_sample import DIR, CLIP, RATES,SHA
from recordings import audio_id,runs
from sense_asr import VERSION,DISPLAY_NAME,MODEL_DIR,MODEL_NAME
from setup_sense import file_hash


def main():
    digest=audio_id(CLIP)
    if digest!=SHA:
        raise ValueError('Sample changed')
    engines={}
    for profile,name in [('vosk','Vosk'),(VERSION,DISPLAY_NAME)]:
        # The first run was the baseline used for the original comparison.
        row=runs(digest,profile)[-1]
        lines=[]
        for segment in json.loads(row['segments']):
            words=segment.get('result',[])
            a,b=(words[0]['start'],words[-1]['end']) if words else (segment['start'],segment['end'])
            lines.append((a,b,'角色未知',segment['text'].replace(' ','')))
        engines[name]=lines
    for name in RATES:
        path=DIR/(name+'.json')
        if not path.exists():
            engines[name]=None
            continue
        result=json.loads(path.read_text(encoding='utf8'))
        if result['clip_sha256']!=digest:
            raise ValueError('Foreign result')
        lines=[]
        for track in result['transcripts']:
            for s in track['sentences']:
                who=f"说话人 {s['speaker_id']}" if 'speaker_id' in s else '角色未知'
                lines.append((s['begin_time']/1000,s['end_time']/1000,who,s['text']))
        engines[name]=lines
    rows=[]
    for start in range(0,100,10):
        row={'片段秒数':f'{start}–{start+10}'}
        for name,lines in engines.items():
            if lines is None:
                row[name]='尚无云端结果'
                continue
            row[name]='\n'.join(f'[{a:.1f}–{b:.1f}] {who}：{t}' for a,b,who,t in lines if start<=a<start+10)
            if not row[name]:
                row[name]='接上段' if any(a<start<b for a,b,_,_ in lines) else '无分段起点'
        rows.append(row)
    (DIR/'aligned.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf8')
    provenance={'upstream':'FunAudioLLM/Fun-ASR-Nano-2512','conversion':MODEL_NAME,
                'download_repo':'ZhaoChaoqun/sherpa-onnx-asr-models','file':'model.int8.onnx',
                'model_sha256':file_hash(MODEL_DIR/'model.int8.onnx'),'tokens_sha256':file_hash(MODEL_DIR/'tokens.txt'),
                'runtime':'sherpa-onnx '+version('sherpa-onnx'),'loader':'OfflineRecognizer.from_sense_voice',
                'clip_sha256':digest,'offset_seconds':40,'duration_seconds':100}
    (DIR/'model_manifest.json').write_text(json.dumps(provenance,indent=2),encoding='utf8')
    parts=['<!doctype html><html lang="zh"><meta charset="utf-8"><title>100 秒通话对照</title>',
           '<style>body{font:16px system-ui;margin:2em}td,th{border:1px solid #bbb;padding:.6em;vertical-align:top;white-space:pre-line}table{border-collapse:collapse}header{position:sticky;top:0;background:white;padding:.5em}</style>',
           '<header><b>原录音 00:40–02:20</b>　<audio id="player" controls src="ab.wav"></audio></header>',
           '<p>点时间回听。每句按起点归入十秒窗口，括号为片段内实际起止秒数。说话人编号仅在对应模型内有效。逐项核对企业称呼、数量与单位、否定的范围，以及说这句话的人。</p>',
           '<table><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in rows[0])+'</tr>']
    for i,row in enumerate(rows):
        cells=[f'<button onclick="player.currentTime={10*i};player.play()">{row["片段秒数"]} 秒</button>']
        cells.extend(html.escape(row[name]) for name in engines)
        parts.append('<tr>'+''.join('<td>'+s+'</td>' for s in cells)+'</tr>')
    (DIR/'four_way.html').write_text(''.join(parts)+'</table></html>',encoding='utf8')


if __name__=='__main__':
    main()
