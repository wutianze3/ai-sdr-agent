"""Produce a local, private 100-second listening comparison; no remote calls."""
import json
import re
import wave
import argparse
from pathlib import Path

import miniaudio
from dotenv import load_dotenv
from recordings import ROOT, audio_files, audio_id, cached, init_audio, transcribe
from sense_asr import VERSION


CHECKS = {'企业名或称呼线索':r'公司|品牌|酷家乐|全屋定制|我们叫',
          '数量':r'\d+|[一二三四五六七八九十两]+[个人家套年月万千百]',
          '预算':r'预算|价格|费用|[万元块钱]|收费',
          '日期或时间':r'今天|明天|[年月周号]|小时|分钟',
    '否定':r'不|没|拒绝|不用|无需'}


def main(prefix):
    load_dotenv(ROOT/'.env')
    init_audio()
    sources = [p for p in audio_files() if audio_id(p).startswith(prefix)]
    if len(sources)!=1:
        raise ValueError('请指定唯一的录音摘要前缀')
    path = sources[0]
    digest = audio_id(path)
    baseline = cached(digest) or transcribe(path)
    old = json.loads(baseline['segments'])
    # Choose before examining new results; prioritize coverage of business cues.
    def score(start):
        words = ''.join(w['word'] for s in old for w in s.get('result',[])
                        if start<=w['start']<start+100)
        return sum(bool(re.search(pattern,words)) for pattern in CHECKS.values())
    start = max(range(0,max(1,int(baseline['duration'])-99),10),key=score)
    info = miniaudio.get_file_info(str(path))
    sr = info.sample_rate
    pcm = miniaudio.decode_file(str(path),sample_rate=sr,nchannels=1)
    folder = ROOT/'private_asr'/digest[:12]
    folder.mkdir(parents=True,exist_ok=True)
    clip = folder/'ab.wav'
    with wave.open(str(clip),'wb') as out:
        out.setparams((1,2,sr,0,'NONE','NONE'))
        out.writeframes(pcm.samples[start*sr:(start+100)*sr].tobytes())
    report = [f'# 本机声学转写对照 · 原录音 {start}–{start+100} 秒',
              '两组引擎直接解码同一段 WAV。下方时间相对片段起点，词形提示用于安排回听。没有人工参考稿。']
    evidence = {}
    for profile in ('vosk',VERSION):
        row = transcribe(clip,profile)
        report.append('## '+row['engine'])
        evidence[profile] = {category:[] for category in CHECKS}
        for s in json.loads(row['segments']):
            ws = s.get('result',[])
            a,b = (ws[0]['start'],ws[-1]['end']) if ws else (s['start'],s['end'])
            text = s['text'].replace(' ','')
            report.append(f'- {a:.1f}–{b:.1f}s　{text}')
            for category,pattern in CHECKS.items():
                match = re.search(pattern,text)
                if match:
                    snippet = text[max(0,match.start()-6):match.end()+8]
                    evidence[profile][category].append(f'{a:.1f}–{b:.1f}s「{snippet}」')
    report.append('## 业务词核对索引')
    for category in CHECKS:
        report.append('### '+category)
        for p,h in evidence.items():
            report.append(f'- {p}：{", ".join(h[category]) or "未检出提示词"}')
    (folder/'comparison.md').write_text('\n\n'.join(report),encoding='utf-8')
    print('interval',start,start+100,'seconds. Local comparison ready.')


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('prefix')
    main(parser.parse_args().prefix)
