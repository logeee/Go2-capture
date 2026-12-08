import unittest
from unittest.mock import patch

import recovery as R


class Clock:
    def __init__(self):
        self.value=0
    def monotonic(self):
        self.value+=1
        return self.value
    def ns(self):
        return self.value*1_000_000_000


class Backend:
    def __init__(self,active=True):
        self.active=active
        self.started=False
        self.calls=[]
    def json(self,path,data=None,timeout=15):
        self.calls.append((path,data))
        if path=='/api/status':
            session={'id':'old','state':'recording'} if self.active else None
            if self.started:
                session={'id':'20261208T100000-12345678','state':'recording','video':3,'points':2}
            return {'session':session,'source_readiness':{'state':'ready'}}
        if path=='/api/stop':
            self.active=False
            return {'ok':True}
        if path=='/api/tasks':
            return {'id':'task-1234567890abcdef'}
        if path=='/api/tasks/task-1234567890abcdef/start':
            self.started=True
            return {'id':'20261208T100000-12345678'}
        raise AssertionError(path)


class SystemRecoveryTests(unittest.TestCase):
    def controller(self,backend,viewer,services,statuses,clock):
        return R.RecoveryController(
            backend_factory=lambda:backend,
            viewer_reader=viewer,
            service_runner=lambda action,service:services.append((action,service)),
            status_writer=lambda value:statuses.append(value),
            monotonic=clock.monotonic,
            monotonic_ns=clock.ns,
            sleep=lambda _:None,
            boot_id_reader=lambda:'test-boot')

    def test_full_recovery_preserves_old_data_and_starts_new_session(self):
        backend=Backend(active=True);services=[];statuses=[];clock=Clock()
        samples=iter([
            {'connected':True,'video':{'frames':10},'lidar':{'point_version':20}},
            {'connected':True,'video':{'frames':11},'lidar':{'point_version':21}},
            {'connected':True,'video':{'frames':12},'lidar':{'point_version':22}},
        ])
        result=self.controller(backend,lambda:next(samples),services,statuses,clock).run()
        self.assertEqual(services,[('restart',R.VIEWER),('restart',R.RECORDER)])
        self.assertIn(('/api/stop',{}),backend.calls)
        self.assertIn(('/api/tasks/task-1234567890abcdef/start',{}),backend.calls)
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(result['session_id'],'20261208T100000-12345678')
        self.assertEqual(statuses[-1]['step'],'complete')

    def test_stalled_viewer_fails_and_leaves_recorder_started_idle(self):
        backend=Backend(active=False);services=[];statuses=[];clock=Clock()
        stalled=lambda:{'connected':True,'video':{'frames':10},'lidar':{'point_version':20}}
        with self.assertRaises(TimeoutError):
            self.controller(backend,stalled,services,statuses,clock).run()
        self.assertEqual(services[0],('restart',R.VIEWER))
        self.assertEqual(services[-1],('start',R.RECORDER))
        self.assertNotIn(('restart',R.RECORDER),services)
        self.assertEqual(statuses[-1]['state'],'failed')

    def test_service_runner_rejects_browser_selected_targets(self):
        with patch.object(R.subprocess,'run') as run:
            with self.assertRaises(ValueError):R.service_action('restart','ssh.service')
            with self.assertRaises(ValueError):R.service_action('stop',R.RECORDER)
            run.assert_not_called()


if __name__=='__main__':
    unittest.main()
