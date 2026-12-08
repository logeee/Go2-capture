"""Small persistent task list for the collection UI."""
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

class TaskStore:
    def __init__(self,path):
        self.path=Path(path);self.path.mkdir(parents=True,exist_ok=True);self.lock=threading.RLock();self._warned=set()
    def _file(self,task_id):
        if not isinstance(task_id,str) or not re.fullmatch(r'task-[a-f0-9]{16}',task_id):raise ValueError('Invalid task ID')
        return self.path/(task_id+'.json')
    def _save(self,task):
        target=self._file(task['id']);temp=target.with_suffix('.tmp')
        temp.write_text(json.dumps(task,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(str(temp),str(target))
    def list(self):
        with self.lock:
            tasks=[]
            for path in sorted(self.path.glob('task-*.json')):
                try:
                    task=json.loads(path.read_text(encoding='utf-8'))
                    if not isinstance(task,dict) or task.get('id')!=path.stem or not isinstance(task.get('order'),int):
                        raise ValueError('Invalid task record')
                    tasks.append(task)
                except (OSError,UnicodeError,json.JSONDecodeError,TypeError,ValueError) as exc:
                    if path not in self._warned:
                        print('Ignoring invalid task file %s: %s' % (path.name,exc),flush=True)
                        self._warned.add(path)
            return sorted(tasks,key=lambda t:t['order'])
    def get(self,task_id):
        with self.lock:
            path=self._file(task_id)
            if not path.is_file():raise ValueError('Task not found')
            return json.loads(path.read_text(encoding='utf-8'))
    def create(self,data):
        if not isinstance(data,dict):raise ValueError('Invalid task')
        limits={'name':80,'operator':160,'site':160,'notes':1024}
        if set(data)-set(limits):raise ValueError('Unsupported task field')
        values={}
        for key,limit in limits.items():
            value=data.get(key,'')
            if not isinstance(value,str) or len(value)>limit:raise ValueError('Invalid '+key)
            values[key]=value.strip()
        if not values['name']:raise ValueError('Please enter a task name')
        with self.lock:
            existing=self.list();task=dict(values,id='task-'+uuid.uuid4().hex[:16],
                order=max((t['order'] for t in existing),default=0)+1,
                created_wall_ns_untrusted=time.time_ns(),session_ids=[])
            self._save(task);return task
    def add_session(self,task_id,session_id):
        with self.lock:
            task=self.get(task_id)
            if session_id not in task['session_ids']:task['session_ids'].append(session_id)
            self._save(task)
