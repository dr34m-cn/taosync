import gc
import os
import tempfile
import threading
import time
import unittest
from collections import OrderedDict, deque
from types import SimpleNamespace
from unittest import mock

from common import config as app_config, sqlInit
from mapper import jobMapper
from service.alist.alistClient import AlistClient
from service.engine import engineService
from service.storage.drivers import scanState
from service.storage.drivers.aliyun import AliyunDriveDriver
from service.syncJob import jobClient, jobService, taskService


def _bare_task(**overrides):
    task = jobClient.JobTask.__new__(jobClient.JobTask)
    task.taskId = 1
    task.jobClient = SimpleNamespace(removed=False, finishRun=lambda *_args, **_kwargs: None)
    task.job = {
        'id': 1,
        'alistId': 1,
        'srcPath': '/src/',
        'dstPath': '/dst/',
        'method': 0,
        'sourceMode': 0,
        'exclude': None,
        'minFileSize': None,
        'maxFileSize': None,
        'useCacheS': 1,
        'useCacheT': 1,
        'scanIntervalS': 0,
        'scanIntervalT': 0,
    }
    task.alistClient = mock.Mock()
    task.directoryCopyLimits = False
    task.copyLimiter = None
    task.createTime = 100.0
    task.stateLock = threading.RLock()
    task.finish = []
    task.doing = {}
    task.waiting = deque()
    task.finalized = False
    task.timedOut = False
    task.timeoutSeconds = 0.0
    task.lastWatching = 0.0
    task.queueNum = 0
    task.scanFinish = False
    task.firstSync = None
    task.breakFlag = False
    task.sourceSnapshot = {}
    task.sourceScanAttempted = False
    task.sourceScanFailed = False
    task.previousSourceSnapshot = None
    task.deliveredSourceFiles = {}
    task.sourceSnapshotIdentity = 'id'
    task.currentTasks = {}
    task.syncThread = None
    task.submitThread = None
    for key, value in overrides.items():
        setattr(task, key, value)
    return task


class JobTaskMemoryAndPaginationTest(unittest.TestCase):
    def test_get_current_does_not_retain_current_tasks_and_paginates_waiting(self):
        task = _bare_task(firstSync=120.0)
        for index in range(25):
            item = jobClient.CopyItem('/src/', '/dst/', f'file_{index:02d}.bin', 100 + index, 0, task)
            item.createTime = 1000 + index
            task.waiting.append(item)
        active = jobClient.CopyItem('/src/', '/dst/', 'active.bin', 500, 0, task)
        active.status = 1
        active.progress = 50.0
        active.createTime = 2000
        task.doing[1] = active
        task.finish.append({
            'taskId': 1, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
            'fileName': 'done.bin', 'fileSize': 300, 'type': 0, 'alistTaskId': 'a1',
            'status': 2, 'rapidUpload': True, 'errMsg': None, 'createTime': 1500,
        })

        with mock.patch.object(jobClient.time, 'time', return_value=150.0):
            snapshot = task.getCurrent()

        self.assertEqual(task.currentTasks, {})
        self.assertEqual(snapshot['num'], {'wait': 25, 'running': 1, 'success': 1, 'fail': 0, 'other': 0})
        self.assertEqual(snapshot['size']['wait'], sum(100 + i for i in range(25)))
        self.assertEqual(snapshot['size']['running'], 500)
        self.assertEqual(snapshot['size']['success'], 300)
        self.assertEqual(snapshot['rapidUploadBytes'], 300)
        self.assertEqual(len(snapshot['doingTask']), 1)
        self.assertEqual(snapshot['doingTask'][0]['fileName'], 'active.bin')

        page2 = task.getCurrentByStatus(0, pageNum=2, pageSize=10)
        self.assertEqual(page2['count'], 25)
        self.assertEqual([row['fileName'] for row in page2['dataList']], [f'file_{i:02d}.bin' for i in range(10, 20)])

        unpaged = task.getCurrentByStatus(0)
        self.assertEqual(len(unpaged), 25)

    def test_waiting_backpressure_blocks_until_dequeued_or_aborted(self):
        task = _bare_task()
        entered_third = threading.Event()
        finished_third = threading.Event()

        def producer():
            task.copyFile('/src/', '/dst/', 'a.bin', 1)
            task.copyFile('/src/', '/dst/', 'b.bin', 1)
            entered_third.set()
            task.copyFile('/src/', '/dst/', 'c.bin', 1)
            finished_third.set()

        with mock.patch.object(jobClient, 'MAX_WAITING_COPY', 2):
            worker = threading.Thread(target=producer)
            worker.start()
            self.assertTrue(entered_third.wait(2))
            self.assertFalse(finished_third.wait(0.1))
            self.assertEqual(len(task.waiting), 2)

            # Dequeuing via _submitReady immediately unblocks the scanner.
            started = task._submitReady()
            self.assertEqual(len(started), 2)
            self.assertTrue(finished_third.wait(2))
            worker.join(2)
            self.assertEqual(len(task.waiting), 1)
            self.assertEqual(task.waiting[0].fileName, 'c.bin')

    def test_waiting_backpressure_unblocks_promptly_on_abort(self):
        task = _bare_task()
        blocked = threading.Event()
        exited = threading.Event()

        def producer():
            task.copyFile('/src/', '/dst/', 'a.bin', 1)
            blocked.set()
            task.copyFile('/src/', '/dst/', 'b.bin', 1)
            exited.set()

        with mock.patch.object(jobClient, 'MAX_WAITING_COPY', 1):
            worker = threading.Thread(target=producer)
            worker.start()
            self.assertTrue(blocked.wait(2))
            self.assertFalse(exited.wait(0.05))
            task.breakFlag = True
            task._wake()
            self.assertTrue(exited.wait(1))
            worker.join(2)
            self.assertEqual(len(task.waiting), 1)

    def test_incremental_finish_flush_preserves_counts_and_pagination(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'taoSync.db')
            cfg = {
                'db': {'dbname': db_path},
                'server': {
                    'passwdStr': 'secret',
                    'password': 'admin',
                    'port': 8023,
                    'expires': 2,
                    'log_level': 1,
                    'console_level': 2,
                    'log_save': 7,
                    'task_save': 0,
                    'timeout': 0,
                    'anonymous_stats': False,
                    'source_full_scan_days': 15,
                    'aliyun_auth_server': 'https://taoapi.dr34m.cn',
                },
            }
            with mock.patch.object(app_config, 'sysConfig', cfg), \
                    mock.patch.object(app_config, 'getConfig', return_value=cfg), \
                    mock.patch.object(jobClient, 'FINISH_FLUSH_BATCH', 3):
                sqlInit.init_sql()
                job_id = jobMapper.addJob({
                    'enable': 1, 'remark': 'mem', 'srcPath': '/src/', 'dstPath': '/dst/',
                    'alistId': 1, 'useCacheT': 1, 'scanIntervalT': 0, 'useCacheS': 1,
                    'scanIntervalS': 0, 'method': 0, 'sourceMode': 0, 'interval': 60,
                    'isCron': 2, 'year': None, 'month': None, 'day': None, 'week': None,
                    'day_of_week': None, 'hour': None, 'minute': None, 'second': None,
                    'start_date': None, 'end_date': None, 'exclude': None,
                    'minFileSize': None, 'maxFileSize': None, 'groupId': None,
                })
                task_id = jobMapper.addJobTask({'jobId': job_id, 'runTime': 1000})
                task = _bare_task(taskId=task_id, sourceScanAttempted=True)
                task.job['id'] = job_id

                for index in range(5):
                    task.finish.append({
                        'taskId': task_id, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
                        'fileName': f'f{index}.bin', 'fileSize': 100, 'type': 0, 'alistTaskId': f't{index}',
                        'status': 2 if index != 1 else 7, 'rapidUpload': index == 0,
                        'errMsg': None if index != 1 else 'boom', 'createTime': 1000 + index,
                    })

                self.assertTrue(task._flushFinishedBatch())
                # First 3 flushed to SQLite, 2 remain in memory
                self.assertEqual(len(task.finish), 2)
                self.assertFalse(task._allOperationsSuccessful())

                current = task.getCurrent()
                self.assertEqual(current['num']['success'], 4)
                self.assertEqual(current['num']['fail'], 1)
                self.assertEqual(current['size']['success'], 400)
                self.assertEqual(current['rapidUploadBytes'], 100)

                # Paginate across flushed SQLite + in-memory tail
                page1 = task.getCurrentByStatus(2, pageNum=1, pageSize=2)
                page2 = task.getCurrentByStatus(2, pageNum=2, pageSize=2)
                self.assertEqual(page1['count'], 4)
                self.assertEqual([r['fileName'] for r in page1['dataList']], ['f0.bin', 'f2.bin'])
                self.assertEqual([r['fileName'] for r in page2['dataList']], ['f3.bin', 'f4.bin'])

                summary = task._buildTaskSummary()
                self.assertEqual(summary['successNum'], 4)
                self.assertEqual(summary['failNum'], 1)
                self.assertEqual(summary['sumSize'], 400)
                self.assertEqual(summary['statsFiles'], 4)
                self.assertEqual(summary['statsBytes'], 400)

    def test_sync_releases_previous_snapshot_and_checkpoint_prunes_delivered(self):
        task = _bare_task()
        task.job['sourceMode'] = 1
        task.alistClient = SimpleNamespace(
            fileListDetailApi=lambda path, *args, **kwargs: (
                {'a.bin': {'isDir': 0, 'size': 10, 'fingerprint': 'fp-new'}}
                if path == '/src/' else {}
            ),
        )
        stored = {
            'meta': {'initialized': 1, 'fullScanTime': None},
            'entries': [{'path': 'a.bin', 'isDir': 0, 'size': 10, 'fingerprint': 'fp-old'}],
        }
        with mock.patch.object(jobMapper, 'getSourceSnapshot', return_value=stored), \
                mock.patch.object(jobClient.JobTask, 'fullScanDue', return_value=True):
            task.sync()

        self.assertIsNone(task.previousSourceSnapshot)
        self.assertIsInstance(task.sourceSnapshot['a.bin'], jobClient._SnapshotEntry)
        self.assertEqual(task.sourceSnapshot['a.bin']['size'], 10)

        with mock.patch.object(jobMapper, 'checkpointSourceFile') as checkpoint:
            task.checkpointSourceFile('/src/', '/dst/', 'a.bin')
        checkpoint.assert_called_once()
        self.assertEqual(task.deliveredSourceFiles, {})

    def test_move_fresh_dirs_lru_is_bounded(self):
        task = _bare_task()
        task.alistClient = SimpleNamespace(
            fileListDetailApi=lambda path, *args, **kwargs: {
                'a.bin': {'isDir': 0, 'size': 1, 'fingerprint': 'fp'}
            }
        )
        fresh = OrderedDict()
        with mock.patch.object(jobClient, 'MAX_MOVE_FRESH_DIRS', 3):
            for idx in range(6):
                detail = task.freshFileDetail(f'/dst/d{idx}/', 'a.bin', freshDirs=fresh)
                self.assertEqual(detail['size'], 1)
        self.assertEqual(len(fresh), 3)
        self.assertEqual(list(fresh.keys()), ['/dst/d3/', '/dst/d4/', '/dst/d5/'])


class AlistClientSessionPoolingTest(unittest.TestCase):
    def test_alist_client_reuses_single_session_and_closes_on_invalidate(self):
        fake_response = mock.MagicMock()
        fake_response.__enter__.return_value = fake_response
        fake_response.status_code = 200
        fake_response.json.return_value = {'code': 200, 'message': 'ok', 'data': {'username': 'admin'}}

        created_sessions = []
        original_build = AlistClient._buildSession

        def tracked_build():
            session = original_build()
            session.request = mock.MagicMock(return_value=fake_response)
            session.close = mock.MagicMock(wraps=session.close)
            created_sessions.append(session)
            return session

        with mock.patch.object(AlistClient, '_buildSession', side_effect=tracked_build):
            client = AlistClient('http://127.0.0.1:5244', 'tok', 99)
            client.get('/api/me')
            client.post('/api/fs/list', data={'path': '/'})

        self.assertEqual(len(created_sessions), 1)
        self.assertEqual(created_sessions[0].request.call_count, 3)
        # Cookies are disabled so concurrent sync calls never grow the cookie jar.
        self.assertEqual(tuple(created_sessions[0].cookies.get_policy().allowed_domains()), ())

        with mock.patch.dict(engineService.clientList, {99: client}, clear=False):
            engineService.invalidateClient(99)
        created_sessions[0].close.assert_called_once()
        self.assertIsNone(client.session)


class BuiltinEngineLeakFixesTest(unittest.TestCase):
    def test_aliyun_destination_lock_releases_entries_and_serializes(self):
        driver = AliyunDriveDriver.__new__(AliyunDriveDriver)
        driver.destination_locks_lock = threading.Lock()
        driver.destination_locks = {}

        inside = threading.Event()
        release = threading.Event()
        events = []

        def first():
            with driver._destination_lock('/folder/a.bin'):
                events.append('first-enter')
                inside.set()
                release.wait(2)
                events.append('first-exit')

        def second():
            self.assertTrue(inside.wait(2))
            with driver._destination_lock('/folder/a.bin'):
                events.append('second-enter')

        t1 = threading.Thread(target=first)
        t2 = threading.Thread(target=second)
        t1.start()
        t2.start()
        self.assertTrue(inside.wait(2))
        time.sleep(0.05)
        release.set()
        t1.join(2)
        t2.join(2)

        self.assertEqual(events, ['first-enter', 'first-exit', 'second-enter'])
        self.assertEqual(driver.destination_locks, {})

    def test_scan_state_bounds_directories_and_items(self):
        state = scanState.ScanState()
        with mock.patch.object(scanState, '_MAX_DIRECTORIES', 3), \
                mock.patch.object(scanState, '_MAX_CHILD_FOLDERS', 3), \
                mock.patch.object(scanState, '_MAX_DIRECTORY_ITEMS', 5):
            for idx in range(5):
                state.record(
                    f'/dir_{idx}',
                    {'file_id': f'p{idx}'},
                    [
                        {'name': 'sub', 'type': 'folder', 'file_id': f'f{idx}'},
                        {'name': 'a.bin', 'type': 'file', 'file_id': f'i{idx}'},
                    ],
                )
        self.assertLessEqual(len(state.directories), 3)
        self.assertLessEqual(len(state.child_folders), 3)
        self.assertLessEqual(state._item_count, 5)


if __name__ == '__main__':
    unittest.main()
