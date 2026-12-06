import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from service.syncJob import jobClient, jobService


def _make_client(job_id=101, alist_id=1):
    client = jobClient.JobClient.__new__(jobClient.JobClient)
    client.jobId = job_id
    client.job = {
        'id': job_id,
        'enable': 1,
        'alistId': alist_id,
        'srcPath': '/src/',
        'dstPath': '/dst/',
        'exclude': None,
        'method': 0,
        'sourceMode': 0,
    }
    client.scheduled = None
    client.scheduledJob = None
    client.jobDoing = False
    client.runStartTime = None
    client.abortPending = False
    client.runLock = threading.Lock()
    client.removed = False
    client.currentJobTask = None
    return client


class JobCurrentStartupTest(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.patch_clients = mock.patch.dict(jobService.jobClientList, {101: self.client}, clear=True)
        self.patch_clients.start()
        self.addCleanup(self.patch_clients.stop)

    def test_get_job_current_returns_starting_snapshot_before_task_initializes(self):
        entered_init = threading.Event()
        release_init = threading.Event()
        started_task = threading.Event()
        real_snapshot = {
            'scanFinish': False,
            'doingTask': [],
            'createTime': 1700000000,
            'duration': 2,
            'firstSync': None,
            'syncDuration': 0.0,
            'rapidUploadBytes': 0,
            'num': {'wait': 1, 'running': 0, 'success': 0, 'fail': 0, 'other': 0},
            'size': {'wait': 128, 'running': 0, 'success': 0, 'fail': 0, 'other': 0},
        }
        fake_task = SimpleNamespace(
            breakFlag=False,
            start=lambda: started_task.set(),
            getCurrent=lambda: real_snapshot,
            getCurrentByStatus=lambda status: [{'status': status}],
        )

        def slow_task_factory(task_id, owner):
            entered_init.set()
            release_init.wait(5)
            return fake_task

        with mock.patch.object(jobClient.jobMapper, 'addJobTask', return_value=55), \
                mock.patch.object(jobClient, 'JobTask', side_effect=slow_task_factory):
            jobService.doJobManual(101)
            try:
                self.assertTrue(entered_init.wait(5))
                snapshot = jobService.getJobCurrent(101)
                self.assertIsNotNone(snapshot)
                self.assertTrue(snapshot['starting'])
                self.assertFalse(snapshot['scanFinish'])
                self.assertIsNone(snapshot['firstSync'])
                self.assertEqual(snapshot['doingTask'], [])
                self.assertEqual(snapshot['num'], {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0})
                self.assertEqual(snapshot['size'], {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0})
                self.assertGreaterEqual(snapshot['duration'], 0)
                self.assertEqual(jobService.getJobCurrent(101, 0), [])
            finally:
                release_init.set()
            self.assertTrue(started_task.wait(5))

        self.assertEqual(jobService.getJobCurrent(101), real_snapshot)
        self.assertEqual(jobService.getJobCurrent(101, 2), [{'status': 2}])

        self.client.finishRun(fake_task)
        self.assertIsNone(jobService.getJobCurrent(101))
        self.assertFalse(self.client.runLock.locked())

    def test_job_task_inherits_run_start_time_for_continuous_duration(self):
        self.client.runStartTime = 1700000123.5
        fake_engine = SimpleNamespace()
        with mock.patch.object(jobClient.engineService, 'getClientById', return_value=fake_engine), \
                mock.patch.object(jobClient.engineService, 'getCopyLimiter', return_value=None), \
                mock.patch.object(jobClient, 'taskTimeoutSeconds', return_value=0.0), \
                mock.patch.object(jobClient.jobMapper, 'sourceSnapshotIdentity', return_value='sig'), \
                mock.patch.object(jobClient.time, 'time', return_value=1700000128.0):
            task = jobClient.JobTask(77, self.client)
            current = task.getCurrent()

        self.assertEqual(task.createTime, 1700000123.5)
        self.assertEqual(current['createTime'], 1700000123)
        self.assertEqual(current['duration'], 4)
        self.assertNotIn('starting', current)

    def test_abort_before_add_job_task_cancels_without_db_row(self):
        self.assertTrue(jobClient.acquireRun(self.client.runLock))
        self.client._markRunStarting()
        self.client.abortJob()

        with mock.patch.object(jobClient.jobMapper, 'addJobTask') as add_task, \
                mock.patch.object(jobClient, 'JobTask') as task_cls:
            result = self.client.doJob(lockAcquired=True)

        self.assertFalse(result)
        add_task.assert_not_called()
        task_cls.assert_not_called()
        self.assertFalse(self.client.jobDoing)
        self.assertFalse(self.client.abortPending)
        self.assertFalse(self.client.runLock.locked())
        self.assertIsNone(jobService.getJobCurrent(101))

    def test_abort_after_add_job_task_marks_manual_abort_and_skips_task_init(self):
        self.assertTrue(jobClient.acquireRun(self.client.runLock))
        self.client._markRunStarting()

        def insert_then_abort(_payload):
            self.client.abortJob()
            return 88

        with mock.patch.object(jobClient.jobMapper, 'addJobTask', side_effect=insert_then_abort), \
                mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update_status, \
                mock.patch.object(jobClient, 'JobTask') as task_cls:
            result = self.client.doJob(lockAcquired=True)

        self.assertFalse(result)
        task_cls.assert_not_called()
        update_status.assert_called_once()
        args, kwargs = update_status.call_args
        self.assertEqual(args, (88, 7))
        self.assertEqual(kwargs['taskList'], {2: [], 7: [], -1: []})
        self.assertIsInstance(kwargs['createTime'], float)
        self.assertFalse(self.client.jobDoing)
        self.assertFalse(self.client.runLock.locked())

    def test_abort_during_task_construction_sets_break_flag_before_start(self):
        self.assertTrue(jobClient.acquireRun(self.client.runLock))
        self.client._markRunStarting()
        observed_break_at_start = []

        class FakeTask:
            def __init__(self):
                self.breakFlag = False

            def start(self):
                observed_break_at_start.append(self.breakFlag)

        def build_while_aborting(_task_id, _owner):
            self.client.abortJob()
            return FakeTask()

        with mock.patch.object(jobClient.jobMapper, 'addJobTask', return_value=89), \
                mock.patch.object(jobClient, 'JobTask', side_effect=build_while_aborting):
            result = self.client.doJob(lockAcquired=True)

        self.assertTrue(result)
        self.assertEqual(observed_break_at_start, [True])
        self.client.finishRun()

    def test_startup_failure_persists_status_before_clearing_running_state(self):
        self.assertTrue(jobClient.acquireRun(self.client.runLock))
        self.client._markRunStarting()
        events = []

        def record_status(task_id, status, err_msg):
            events.append(('status', task_id, status, self.client.jobDoing))

        original_finish = self.client.finishRun

        def record_finish(task=None):
            events.append(('finish',))
            original_finish(task)

        with mock.patch.object(jobClient.jobMapper, 'addJobTask', return_value=90), \
                mock.patch.object(jobClient, 'JobTask', side_effect=RuntimeError('engine offline')), \
                mock.patch.object(jobClient.taskService, 'updateJobTaskStatus', side_effect=record_status), \
                mock.patch.object(jobClient, 'G', side_effect=lambda key: 'err:{}' if key == 'do_job_err' else key), \
                mock.patch.object(self.client, 'finishRun', side_effect=record_finish), \
                mock.patch.object(jobClient.logging, 'getLogger', return_value=mock.Mock()):
            self.client.doJob(lockAcquired=True)

        self.assertEqual(events, [('status', 90, 6, True), ('finish',)])
        self.assertFalse(self.client.jobDoing)
        self.assertFalse(self.client.runLock.locked())

    def test_removed_job_deletes_task_row_on_startup_abort(self):
        self.assertTrue(jobClient.acquireRun(self.client.runLock))
        self.client._markRunStarting()

        def insert_then_remove(_payload):
            self.client.removed = True
            self.client.stopJob(remove=True)
            return 91

        with mock.patch.object(jobClient.jobMapper, 'addJobTask', side_effect=insert_then_remove), \
                mock.patch.object(jobClient.jobMapper, 'deleteJobTaskByTaskId') as delete_task, \
                mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update_status, \
                mock.patch.object(jobClient, 'G', side_effect=lambda key: 'err:{}' if key == 'do_job_err' else key), \
                mock.patch.object(jobClient.logging, 'getLogger', return_value=mock.Mock()):
            self.client.doJob(lockAcquired=True)

        delete_task.assert_called_once_with(91)
        update_status.assert_not_called()
        self.assertFalse(self.client.jobDoing)
        self.assertFalse(self.client.runLock.locked())

    def test_do_manual_releases_lock_if_thread_start_fails(self):
        with mock.patch.object(jobClient.threading.Thread, 'start', side_effect=RuntimeError('thread limit')):
            with self.assertRaises(RuntimeError):
                self.client.doManual()

        self.assertFalse(self.client.jobDoing)
        self.assertFalse(self.client.runLock.locked())
        self.assertIsNone(jobService.getJobCurrent(101))


if __name__ == '__main__':
    unittest.main()
