"""Local UI authentication, intended only inside an existing SSH tunnel."""
import hmac
import hashlib
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path

class Auth:
    def __init__(self,path):
        path=Path(path)
        if not path.exists():
            fd=os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as file:file.write(secrets.token_urlsafe(32)+'\n')
        self.token=path.read_text().strip()
        if len(self.token)<32:raise ValueError('Access token file is invalid')
        self.sessions={};self.attempts={};self.lock=threading.RLock();self.pairings={}
        self.path=path.with_name('authorized-devices.json');self.persisted={}
        if self.path.exists():
            try:self.persisted=json.loads(self.path.read_text())
            except (OSError,ValueError):pass
        if not isinstance(self.persisted,dict):self.persisted={}

    def _save(self):
        now=time.time()
        self.persisted={k:v for k,v in self.persisted.items() if isinstance(v,dict) and
            v.get('created',float('inf'))-60<=now<v.get('expires',0)}
        while len(self.persisted)>32:self.persisted.pop(next(iter(self.persisted)))
        temp=self.path.with_suffix('.tmp')
        fd=os.open(str(temp),os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as f:json.dump(self.persisted,f);f.flush();os.fsync(f.fileno())
        os.replace(str(temp),str(self.path))

    def _issue(self,seconds):
        key=secrets.token_urlsafe(32);self.sessions[key]=time.monotonic()+seconds
        self.persisted[hashlib.sha256(key.encode()).hexdigest()]={'created':time.time(),'expires':time.time()+seconds}
        self._save();return key

    def login(self,value,peer):
        with self.lock:
            now=time.monotonic()
            attempts=[x for x in self.attempts.get(peer,[]) if now-x<60]
            self.attempts[peer]=attempts
            if len(attempts)>=5:return None
            if not isinstance(value,str) or not hmac.compare_digest(value,self.token):
                attempts.append(now);return None
            self.sessions={k:v for k,v in self.sessions.items() if v>now}
            if len(self.sessions)>=32:self.sessions.pop(next(iter(self.sessions)))
            return self._issue(12*3600)

    def pairing(self):
        with self.lock:
            value=secrets.token_urlsafe(32)
            self.pairings={hashlib.sha256(value.encode()).hexdigest():time.monotonic()+90}
            return value

    def pair(self,value,peer):
        with self.lock:
            now=time.monotonic();attempts=[t for t in self.attempts.get(peer,[]) if now-t<60]
            self.attempts[peer]=attempts
            if len(attempts)>=5:return None
            digest=hashlib.sha256(value.encode()).hexdigest() if isinstance(value,str) and len(value)<=100 else ''
            if self.pairings.pop(digest,0)<=now:attempts.append(now);return None
            return self._issue(7*86400)

    def key(self,header):
        try:
            cookie=SimpleCookie();cookie.load(header or '')
            return cookie['go2_recorder'].value if 'go2_recorder' in cookie else ''
        except Exception:return ''

    def authorized(self,header):
        with self.lock:
            key=self.key(header)
            if key in self.sessions:return self.sessions[key]>time.monotonic()
            entry=self.persisted.get(hashlib.sha256(key.encode()).hexdigest(),{})
            return isinstance(entry,dict) and entry.get('created',float('inf'))-60<=time.time()<entry.get('expires',0)

    def logout(self,header):
        with self.lock:
            key=self.key(header);self.sessions.pop(key,None)
            self.persisted.pop(hashlib.sha256(key.encode()).hexdigest(),None);self._save()
