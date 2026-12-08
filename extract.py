#!/usr/bin/env python3
"""Extract an unpacked session into preview frames; does not infer pairing."""
import argparse
import json
from pathlib import Path

def extract(session, output):
    session=Path(session);output=Path(output);output.mkdir(parents=True,exist_ok=False)
    extensions={'video':'.jpg','points':'.ply','status':'.json'}
    count=0
    with (output/'index.jsonl').open('x',encoding='utf-8') as destination:
        for index in sorted(session.glob('segment-*.jsonl')):
            with index.with_suffix('.bin').open('rb') as payload:
                for line in index.read_text(encoding='utf-8').splitlines():
                    item=json.loads(line);offset=int(item['offset']);length=int(item['length'])
                    if offset<0 or not 0<=length<=8*1024*1024:raise ValueError('Invalid payload bounds')
                    payload.seek(offset);body=payload.read(length)
                    if len(body)!=length:raise ValueError('Incomplete segment: '+index.name)
                    name='%08d-%s%s' % (int(item['record_id']),item['kind'],extensions[item['kind']])
                    with (output/name).open('xb') as frame:
                        if item['kind']=='points':
                            if len(body)%12:raise ValueError('Invalid XYZ payload')
                            frame.write(('ply\nformat binary_little_endian 1.0\ncomment sampled voxel preview in odom; not raw laser returns\nelement vertex %d\nproperty float x\nproperty float y\nproperty float z\nend_header\n'%(len(body)//12)).encode())
                        frame.write(body)
                    destination.write(json.dumps(dict(item,file=name),ensure_ascii=False)+'\n');count+=1
    return count

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('session');p.add_argument('output');args=p.parse_args()
    print('Extracted',extract(args.session,args.output),'preview records; no synchronization asserted')
