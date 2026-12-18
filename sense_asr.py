"""Offline acoustic decoding. Cut at pauses without discarding quiet speech."""
import re
from pathlib import Path

import miniaudio
import numpy as np

MODEL_NAME = 'sherpa-onnx-sense-voice-funasr-nano-int8-2025-12-17'
MODEL_DIR = Path(__file__).resolve().parent / '.local-models' / MODEL_NAME
VERSION = 'SenseVoice FunASR-Nano int8 2025-12-17 · pause-v1'
# VERSION is the immutable cache key used by existing recordings.
DISPLAY_NAME = 'Fun-ASR-Nano-2512 · INT8 ONNX (2025-12-17)'
RATE = 16000


def boundaries(samples):
    frame = RATE // 50
    frames = samples[:len(samples)//frame*frame].reshape(-1,frame)
    power = np.mean(frames**2,axis=1)
    quiet = power < 10**(-40/10)
    changes = np.diff(np.r_[False,quiet,False].astype(int))
    pauses = [(a+b)//2*frame for a,b in zip(np.where(changes==1)[0],np.where(changes==-1)[0]) if b-a>=12]
    start = 0
    while len(samples)-start > 20*RATE:
        low,high = start+6*RATE,start+19*RATE
        candidates = [p for p in pauses if low<=p<=high]
        if candidates:
            end = min(candidates,key=lambda p:abs(p-start-12*RATE))
        else:
            begin = (start+15*RATE)//frame
            end = (begin+int(np.argmin(power[begin:high//frame])))*frame
        yield start,end,not candidates
        start = end
    if start<len(samples):
        yield start,len(samples),False


def recognition(path):
    import sherpa_onnx
    if not (MODEL_DIR/'model.int8.onnx').is_file():
        raise ValueError('请按 README 安装 SenseVoice 离线模型。')
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(MODEL_DIR/'model.int8.onnx'),tokens=str(MODEL_DIR/'tokens.txt'),
        language='zh',use_itn=True,num_threads=4)
    decoded = miniaudio.decode_file(str(path),nchannels=1,sample_rate=RATE,
                                    output_format=miniaudio.SampleFormat.FLOAT32)
    samples = np.asarray(decoded.samples)
    result = []
    for first,last,forced in boundaries(samples):
        stream = recognizer.create_stream()
        stream.accept_waveform(RATE,samples[first:last])
        recognizer.decode_stream(stream)
        text = re.sub(r'<\|[^|]*\|>','',stream.result.text).strip()
        result.append({'text':text or '〔未辨清或无语音〕','start':first/RATE,'end':last/RATE,
                       'review': '未辨清或无语音' if not text else ('非停顿切点，回听相邻两段' if forced else '')})
    if not any(s['text']!='〔未辨清或无语音〕' for s in result):
        raise ValueError('该文件未识别出语音。')
    return VERSION,len(samples)/RATE,result
