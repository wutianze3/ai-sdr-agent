"""Download Vosk's public Chinese model. This script reads no audio or credentials."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import zipfile

NAME = 'vosk-model-small-cn-0.22'
URL = f'https://alphacephei.com/vosk/models/{NAME}.zip'
DEST = Path(__file__).resolve().parent / '.local-models'
SIZE = 43898754
BLOCK = 512 * 1024


def fetch(start):
    end = min(start+BLOCK,SIZE)-1
    part = DEST / f'cn22-{start}.part'
    if not part.exists() or part.stat().st_size != end-start+1:
        subprocess.run(['curl','--fail','--silent','--show-error','--location','--retry','3',
                        '--max-time','120','--range',f'{start}-{end}',URL,'-o',str(part)],check=True)
    if part.stat().st_size != end-start+1:
        raise ValueError('模型分片大小校验失败')
    return part


def main():
    DEST.mkdir(exist_ok=True)
    if (DEST/NAME/'am/final.mdl').is_file():
        return
    with ThreadPoolExecutor(max_workers=16) as workers:
        parts = list(workers.map(fetch,range(0,SIZE,BLOCK)))
    archive = DEST / f'{NAME}.zip'
    with archive.open('wb') as target:
        for part in parts:
            target.write(part.read_bytes())
    with zipfile.ZipFile(archive) as data:
        if data.testzip() or any(not (DEST/item).resolve().is_relative_to(DEST/NAME) for item in data.namelist()):
            raise ValueError('模型压缩包校验失败')
        data.extractall(DEST)
    for part in parts:
        part.unlink()
    print('Offline Chinese ASR model ready.')


if __name__=='__main__':
    main()
