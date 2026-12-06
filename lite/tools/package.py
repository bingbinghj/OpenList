#!/usr/bin/env python3
"""Build the independent Lite module and package Linux release assets."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

def main():
    args=argparse.ArgumentParser()
    args.add_argument('--output',default='dist')
    args=args.parse_args()
    root=Path(__file__).resolve().parent.parent
    output=Path(args.output).resolve()
    output.mkdir(parents=True,exist_ok=True)
    assets=[]
    for arch in ('amd64','arm64'):
        binary=output/('openlist-lite-linux-'+arch)
        env=dict(os.environ,CGO_ENABLED='0',GOOS='linux',GOARCH=arch)
        subprocess.run(['go','build','-trimpath','-ldflags=-s -w','-o',str(binary),'.'],cwd=root,env=env,check=True)
        archive=output/(binary.name+'.tar.gz')
        files=[('openlist-lite',binary,0o755),('LICENSE',root/'LICENSE',0o644),('THIRD_PARTY_NOTICES.md',root/'THIRD_PARTY_NOTICES.md',0o644)]
        files += [('third-party/'+source.name,source,0o644) for source in sorted((root/'third-party').iterdir()) if source.is_file()]
        with archive.open('wb') as dest,gzip.GzipFile(fileobj=dest,mode='wb',mtime=0) as compressed,tarfile.open(fileobj=compressed,mode='w') as tar:
            for name,source,mode in files:
                content=source.read_bytes()
                item=tarfile.TarInfo(name)
                item.size=len(content)
                item.mode=mode
                item.mtime=0
                tar.addfile(item,io.BytesIO(content))
        assets.append({'name':archive.name,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'bytes':archive.stat().st_size,'binary_bytes':binary.stat().st_size})
    (output/'sha256sums.txt').write_text(''.join(item['sha256']+'  '+item['name']+'\n' for item in assets),encoding='utf-8')
    (output/'manifest.json').write_text(json.dumps({'assets':assets},indent=2)+'\n',encoding='utf-8')
    print(json.dumps(assets,indent=2))

if __name__=='__main__':
    main()
