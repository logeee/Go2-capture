"""Read-only acceptance check for the isolated mobile capture gateway."""
import json
from pathlib import Path
import socket


ROOT=Path('/home/unitree/go2-preview-recorder')
ADDRESS=('192.168.50.1',18891)


def request(path):
    token=(ROOT/'access-token').read_text().strip()
    client=socket.socket();client.settimeout(6);client.bind(('127.0.0.1',0))
    try:
        client.connect(ADDRESS)
        request=('GET '+path+' HTTP/1.1\r\nHost: 192.168.50.1:18891\r\n'
            'X-Go2-Local-Diagnostic: '+token+'\r\nConnection: close\r\n\r\n')
        client.sendall(request.encode());body=b''
        while True:
            block=client.recv(65536)
            if not block:break
            body+=block
    finally:client.close()
    headers,payload=body.split(b'\r\n\r\n',1)
    status=headers.split(b'\r\n',1)[0].decode()
    if status!='HTTP/1.0 200 OK':raise RuntimeError(status)
    return payload


def main():
    page=request('/')
    script=request('/app.js')
    status=json.loads(request('/api/status'))
    recovery=json.loads(request('/api/recovery/status'))
    result={
        'duration_text_in_page':'采集时长'.encode() in script,
        'recovery_button_in_page':b'id="recover"' in page,
        'source_readiness':(status.get('source_readiness') or {}).get('state'),
        'session':(status.get('session') or {}).get('state'),
        'summaries_with_duration':sum(isinstance(item.get('duration_seconds'),(int,float))
            for item in status.get('session_summaries',[])),
        'recovery_status':recovery.get('state'),
    }
    print(json.dumps(result,ensure_ascii=False,sort_keys=True))
    if not result['duration_text_in_page'] or not result['recovery_button_in_page']:
        raise RuntimeError('mobile page is not the expected release')
    if result['source_readiness']!='ready' or not result['summaries_with_duration']:
        raise RuntimeError('capture backend is not ready with duration data')


if __name__=='__main__':main()
