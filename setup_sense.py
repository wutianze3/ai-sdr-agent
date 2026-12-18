"""Download two published acoustic model files; check repository SHA256s."""
import hashlib
from pathlib import Path
import requests
from sense_asr import MODEL_DIR, MODEL_NAME

REPO = 'ZhaoChaoqun/sherpa-onnx-asr-models'


def main():
    MODEL_DIR.mkdir(parents=True,exist_ok=True)
    listing = requests.get(f'https://modelscope.cn/api/v1/models/{REPO}/repo/files',
                           params={'Revision':'master','Recursive':'true'},timeout=45)
    listing.raise_for_status()
    files = {f['Path']:f for f in listing.json()['Data']['Files']}
    for name in ('model.int8.onnx','tokens.txt'):
        info = files[f'{MODEL_NAME}/{name}']
        target = MODEL_DIR/name
        if target.is_file() and file_hash(target)==info['Sha256']:
            continue
        part = target.with_suffix('.download')
        with requests.get(f"https://modelscope.cn/models/{REPO}/resolve/master/{info['Path']}",
                          stream=True,timeout=(15,90)) as response:
            response.raise_for_status()
            with part.open('wb') as out:
                for chunk in response.iter_content(262144):
                    out.write(chunk)
        if file_hash(part)!=info['Sha256']:
            raise ValueError('离线模型文件 SHA256 校验失败')
        part.replace(target)
    print('Model files verified.')


def file_hash(path: Path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


if __name__=='__main__':
    main()
