import gc
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from collections import OrderedDict, deque
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

from common import config as app_config, sqlBase, sqlInit
from common.snapshotEntry import SnapshotEntry
from mapper import jobMapper
from service.alist.alistClient import AlistClient
from service.engine import engineService
from service.engine.taosyncClient import TaoSyncClient
from service.storage.drivers import scanState
from service.storage.drivers.aliyun import AliyunDriveDriver, _response_json
from service.syncJob import fileRetry, jobClient, jobService, taskService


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

    def test_snapshot_entry_packs_sha1_bytes_and_preserves_mapping_equality(self):
        sha1 = '0123456789abcdef' * 2 + '01234567'
        entry = SnapshotEntry('a/b.bin', 0, 123, fingerprint='aliyun:sha256:abc', contentHashes={'sha1': sha1})
        self.assertIsInstance(entry._hashes, bytes)
        self.assertEqual(len(entry._hashes), 20)
        self.assertEqual(entry['contentHashes'], {'sha1': sha1})
        self.assertEqual(entry.get('contentHashes'), {'sha1': sha1})
        self.assertEqual(entry, {
            'path': 'a/b.bin', 'isDir': 0, 'size': 123,
            'fingerprint': 'aliyun:sha256:abc', 'contentHashes': {'sha1': sha1},
        })
        plain = SnapshotEntry('dir', 1, None)
        self.assertIsNone(plain._hashes)
        self.assertEqual(plain, {'path': 'dir', 'isDir': 1, 'size': None})

    def test_sqlite_status_index_single_query_counts_and_streaming_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'taoSync.db')
            cfg = {
                'db': {'dbname': db_path},
                'server': {
                    'passwdStr': 'secret', 'password': 'admin', 'port': 8023, 'expires': 2,
                    'log_level': 1, 'console_level': 2, 'log_save': 7, 'task_save': 0,
                    'timeout': 0, 'anonymous_stats': False, 'source_full_scan_days': 15,
                    'aliyun_auth_server': 'https://taoapi.dr34m.cn',
                },
            }
            with mock.patch.object(app_config, 'sysConfig', cfg), \
                    mock.patch.object(app_config, 'getConfig', return_value=cfg):
                sqlInit.init_sql()
                job_id = jobMapper.addJob({
                    'enable': 1, 'remark': 'idx', 'srcPath': '/src/', 'dstPath': '/dst/',
                    'alistId': 1, 'useCacheT': 1, 'scanIntervalT': 0, 'useCacheS': 1,
                    'scanIntervalS': 0, 'method': 0, 'sourceMode': 1, 'interval': 60,
                    'isCron': 2, 'year': None, 'month': None, 'day': None, 'week': None,
                    'day_of_week': None, 'hour': None, 'minute': None, 'second': None,
                    'start_date': None, 'end_date': None, 'exclude': None,
                    'minFileSize': None, 'maxFileSize': None, 'groupId': None,
                })
                task_id = jobMapper.addJobTask({'jobId': job_id, 'runTime': 1000})
                jobMapper.addJobTaskItemMany([
                    {'taskId': task_id, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
                     'fileName': 'ok.bin', 'fileSize': 10, 'type': 0, 'alistTaskId': 'a',
                     'status': 2, 'errMsg': None, 'createTime': 1001},
                    {'taskId': task_id, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
                     'fileName': 'bad.bin', 'fileSize': 10, 'type': 0, 'alistTaskId': 'b',
                     'status': 7, 'errMsg': 'err', 'createTime': 1002},
                    {'taskId': task_id, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
                     'fileName': 'cancel.bin', 'fileSize': 10, 'type': 0, 'alistTaskId': 'c',
                     'status': 4, 'errMsg': 'cancelled', 'createTime': 1003},
                ])
                with closing(sqlite3.connect(db_path)) as conn:
                    plan = conn.execute(
                        "explain query plan select * from job_task_item "
                        "where taskId=? and status=? order by id asc limit 20 offset 0",
                        (task_id, 7),
                    ).fetchall()
                plan_text = ' '.join(str(row) for row in plan)
                self.assertIn('idx_job_task_item_task_status', plan_text)

                counts = taskService.getCuTaskNum(task_id)
                self.assertEqual(counts, {
                    'waitNum': 0, 'runningNum': 0, 'successNum': 1,
                    'failNum': 1, 'otherNum': 1, 'allNum': 3,
                })

                jobMapper.replaceSourceSnapshot(job_id, [
                    {'path': 'dir', 'isDir': 1, 'size': None},
                    {'path': 'dir/f.bin', 'isDir': 0, 'size': 42, 'fingerprint': 'fp1'},
                ])
                loaded = jobMapper.getSourceSnapshot(job_id)
                self.assertEqual(len(loaded['entries']), 2)
                self.assertTrue(all(isinstance(item, SnapshotEntry) for item in loaded['entries']))
                self.assertEqual(loaded['entries'], [
                    {'path': 'dir', 'isDir': 1, 'size': None},
                    {'path': 'dir/f.bin', 'isDir': 0, 'size': 42, 'fingerprint': 'fp1'},
                ])

    def test_multi_target_full_compare_scans_source_once_and_interleaves_under_backpressure(self):
        list_calls = []
        listings = {
            '/src/': {
                'a.bin': {'isDir': 0, 'size': 10, 'fingerprint': 'fa'},
                'b.bin': {'isDir': 0, 'size': 20, 'fingerprint': 'fb'},
                'sub/': {'isDir': 1, 'size': None, 'fingerprint': None},
            },
            '/src/sub/': {
                'c.bin': {'isDir': 0, 'size': 30, 'fingerprint': 'fc'},
            },
            '/dst-a/': {},
            '/dst-b/': {'sub/': {'isDir': 1, 'size': None, 'fingerprint': None}},
            '/dst-b/sub/': {},
        }
        mkdir_calls = []

        def file_list_detail(path, *args, **kwargs):
            list_calls.append(path)
            return dict(listings[path])

        task = _bare_task()
        task.job['dstPath'] = '/dst-a/:/dst-b/'
        task.alistClient = SimpleNamespace(
            fileListDetailApi=file_list_detail,
            mkdir=lambda path, *_args: mkdir_calls.append(path),
        )
        enqueued = []
        stored = {'meta': {'initialized': 0, 'fullScanTime': None}, 'entries': []}

        def drain_worker():
            while not task.scanFinish or task.waiting:
                started = task._submitReady()
                if started is None:
                    break
                for item in started:
                    enqueued.append((item.dstPath, item.fileName))
                    with task._stateLock():
                        task.doing.pop(item.doingKey, None)
                time.sleep(0.005)

        with mock.patch.object(jobClient, 'MAX_WAITING_COPY', 2), \
                mock.patch.object(jobMapper, 'getSourceSnapshot', return_value=stored):
            consumer = threading.Thread(target=drain_worker)
            consumer.start()
            task.sync()
            consumer.join(5)

        self.assertEqual(list_calls.count('/src/'), 1)
        self.assertEqual(list_calls.count('/src/sub/'), 1)
        self.assertEqual(mkdir_calls, ['/dst-a/sub/'])
        # Each file is interleaved across both targets rather than draining dst-a before dst-b.
        self.assertEqual(enqueued[:4], [
            ('/dst-a/', 'a.bin'),
            ('/dst-b/', 'a.bin'),
            ('/dst-a/', 'b.bin'),
            ('/dst-b/', 'b.bin'),
        ])
        self.assertEqual(enqueued[4:], [
            ('/dst-a/sub/', 'c.bin'),
            ('/dst-b/sub/', 'c.bin'),
        ])

    def test_multi_target_incremental_interleaves_changed_files(self):
        task = _bare_task()
        task.job['sourceMode'] = 1
        task.job['dstPath'] = '/dst-a/:/dst-b/'
        task.sourceSnapshot = {
            'a.bin': SnapshotEntry('a.bin', 0, 10, 'fa'),
            'b.bin': SnapshotEntry('b.bin', 0, 20, 'fb'),
        }
        queued = []

        def fake_copy(srcPath, dstPath, fileName, fileSize, canVerify=False):
            queued.append((dstPath, fileName))

        with mock.patch.object(task, 'copyFile', side_effect=fake_copy):
            task.syncFromSourceSnapshot({}, ['/dst-a/', '/dst-b/'])

        self.assertEqual(queued, [
            ('/dst-a/', 'a.bin'),
            ('/dst-b/', 'a.bin'),
            ('/dst-a/', 'b.bin'),
            ('/dst-b/', 'b.bin'),
        ])

    def test_checkpoint_runs_outside_state_lock_and_blocks_premature_finalization(self):
        task = _bare_task(sourceScanAttempted=True, scanFinish=True)
        task.job['sourceMode'] = 1
        task.sourceSnapshot = {'a.bin': SnapshotEntry('a.bin', 0, 10, 'fp1')}
        item = jobClient.CopyItem('/src/', '/dst/', 'a.bin', 10, 0, task)
        item.status = 2
        item.doingKey = 1
        task.doing[1] = item

        entered_checkpoint = threading.Event()
        release_checkpoint = threading.Event()
        lock_acquired_by_other_thread = threading.Event()

        def slow_checkpoint(*_args, **_kwargs):
            entered_checkpoint.set()
            release_checkpoint.wait(2)
            raise RuntimeError('db busy')

        with mock.patch.object(jobMapper, 'checkpointSourceFile', side_effect=slow_checkpoint):
            worker = threading.Thread(target=task.completeCopy, args=(item,))
            worker.start()
            self.assertTrue(entered_checkpoint.wait(2))

            # stateLock must NOT be held while SQLite checkpoint is executing.
            def probe_lock():
                if task.stateLock.acquire(timeout=1):
                    try:
                        lock_acquired_by_other_thread.set()
                    finally:
                        task.stateLock.release()

            prober = threading.Thread(target=probe_lock)
            prober.start()
            prober.join(2)
            self.assertTrue(lock_acquired_by_other_thread.is_set())

            # _submitReady must not signal completion while checkpoint is still in flight.
            self.assertIsNotNone(task._submitReady())
            release_checkpoint.set()
            worker.join(2)

        self.assertIsNone(task._submitReady())
        self.assertFalse(task._allOperationsSuccessful())
        self.assertTrue(any(row['status'] == 7 and row['errMsg'] == 'db busy' for row in task.finish))

    def test_run_transfers_drains_multiple_finish_batches_without_sleeping(self):
        task = _bare_task(scanFinish=False, createTime=time.time())
        for index in range(7):
            task.finish.append({
                'taskId': 1, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
                'fileName': f'f{index}.bin', 'fileSize': 10, 'type': 0, 'alistTaskId': None,
                'status': 2, 'errMsg': None, 'createTime': 1000 + index,
            })
        flushed_sizes = []
        waits = []

        def fake_add_many(batch):
            flushed_sizes.append(len(batch))
            if len(flushed_sizes) >= 2:
                task.scanFinish = True

        with mock.patch.object(jobClient, 'taskTimeoutSeconds', return_value=0), \
                mock.patch.object(jobClient, 'FINISH_FLUSH_BATCH', 3), \
                mock.patch.object(jobMapper, 'addJobTaskItemMany', side_effect=fake_add_many), \
                mock.patch.object(task, '_waitWake', side_effect=lambda timeout: waits.append(timeout)):
            task.runTransfers()

        self.assertEqual(flushed_sizes, [3, 3])
        self.assertEqual(len(task.finish), 1)
        # First batch saw 4 remaining (>= 3) and skipped _waitWake; only the final pass waited once.
        self.assertEqual(len(waits), 1)

    def test_file_retry_paginates_pending_and_releases_memory(self):
        retry = fileRetry.FileRetryTask.__new__(fileRetry.FileRetryTask)
        retry.stateLock = threading.RLock()
        retry.waiting = deque()
        retry.doing = {}
        retry.finish = []
        retry.pendingSize = 0
        retry.pending = deque([
            {'id': idx, 'srcPath': '/src/', 'dstPath': '/dst/', 'fileName': f'r{idx}.bin',
             'fileSize': 10, 'type': 0, 'createTime': 1000 + idx}
            for idx in range(5)
        ])
        retry.item = retry.pending[0]
        retry.moved = {(1, '/src/', 'r0.bin')}
        retry.previousSourceSnapshot = None
        retry.deliveredSourceFiles = {}
        retry.syncThread = None
        retry.submitThread = None

        page2 = retry.getCurrentByStatus(0, pageNum=2, pageSize=2)
        self.assertEqual(page2['count'], 5)
        self.assertEqual([row['fileName'] for row in page2['dataList']], ['r2.bin', 'r3.bin'])

        retry._releaseRunMemory()
        self.assertEqual(len(retry.pending), 0)
        self.assertEqual(retry.pendingSize, 0)
        self.assertEqual(len(retry.moved), 0)
        self.assertIsNone(retry.item)

    def test_file_retry_current_uses_incremental_pending_size(self):
        class NoIterDeque(deque):
            def __iter__(self):
                raise AssertionError('pending queue must not be scanned for progress')

        retry = fileRetry.FileRetryTask.__new__(fileRetry.FileRetryTask)
        retry.__dict__.update(_bare_task().__dict__)
        retry.pending = deque()
        retry.pendingSize = 0
        retry.enqueue([
            {'id': 1, 'type': 0, 'fileSize': 12},
            {'id': 2, 'type': 1, 'fileSize': 99},
            {'id': 3, 'type': 2, 'fileSize': 8},
        ])
        self.assertEqual(retry.pendingSize, 20)
        retry.pending = NoIterDeque(retry.pending)

        with mock.patch.object(fileRetry.FileRetryTask, '_pendingItemSize',
                               side_effect=AssertionError('progress recalculated pending size')):
            current = retry.getCurrent()

        self.assertEqual(current['num']['wait'], 3)
        self.assertEqual(current['size']['wait'], 20)

    def test_file_retry_releases_persisted_item_records_into_summary(self):
        retry = fileRetry.FileRetryTask.__new__(fileRetry.FileRetryTask)
        retry.__dict__.update(_bare_task().__dict__)
        retry.itemStart = 0
        retry.finish = [
            {'status': 2, 'fileSize': 10, 'type': 0, 'isPath': 0, 'rapidUpload': True},
            {'status': 7, 'fileSize': 20, 'type': 0, 'isPath': 0, 'rapidUpload': False},
        ]

        retry._releasePersistedItemRecords(list(retry.finish))

        self.assertEqual(retry.finish, [])
        self.assertEqual(retry._buildTaskSummary(), {
            'successNum': 1, 'failNum': 1, 'otherNum': 0,
            'sumSize': 10, 'statsFiles': 1, 'statsBytes': 10,
        })
        self.assertEqual(retry._flushed['rapidUploadBytes'], 10)
        self.assertFalse(retry._allOperationsSuccessful())

    def test_copy_thread_start_failure_releases_all_reserved_permits(self):
        task = _bare_task(scanFinish=True)

        class Limiter:
            def __init__(self):
                self.releases = 0

            def release(self):
                self.releases += 1

        items = []
        limiters = []
        for index in range(2):
            item = jobClient.CopyItem('/src/', '/dst/', f'f{index}.bin', 10, 0, task)
            item.doingKey = index + 1
            item.copyLimiter = Limiter()
            task.doing[item.doingKey] = item
            items.append(item)
            limiters.append(item.copyLimiter)
        task._submitReady = mock.Mock(return_value=items)

        with mock.patch.object(jobClient.CopyItem, 'doByThread',
                               side_effect=RuntimeError('thread start failed')) as start_worker, \
                mock.patch.object(jobClient, 'taskTimeoutSeconds', return_value=0), \
                mock.patch.object(task, '_waitWake') as wait_wake, \
                mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update_status:
            task.runTransfers()
            task.updateTaskStatus()

        self.assertEqual(task.doing, {})
        self.assertTrue(task.breakFlag)
        self.assertTrue(task.internalAbort)
        self.assertEqual(task.fatalError, 'thread start failed')
        self.assertEqual([row['status'] for row in task.finish], [7, 7])
        self.assertEqual([limiter.releases for limiter in limiters], [1, 1])
        self.assertEqual(start_worker.call_count, 1)
        wait_wake.assert_not_called()
        update_status.assert_called_once()
        self.assertEqual(update_status.call_args[0][1], 6)
        self.assertEqual(update_status.call_args[0][2], 'thread start failed')

    def test_manual_abort_is_not_overwritten_by_unstarted_copy_cleanup(self):
        task = _bare_task(scanFinish=True)
        task.breakFlag = True
        item = jobClient.CopyItem('/src/', '/dst/', 'f0.bin', 10, 0, task)
        item.doingKey = 1
        task.doing[1] = item

        with mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update_status:
            task._failUnstartedCopies([item], RuntimeError('thread start failed'))
            task.updateTaskStatus()

        self.assertFalse(getattr(task, 'internalAbort', False))
        self.assertEqual(update_status.call_args[0][1], 7)
        self.assertIsNone(update_status.call_args[0][2])

    def test_taosync_directory_details_are_reused_without_normalization_copy(self):
        raw_details = {
            'file.bin': {
                'isDir': 0, 'size': 12, 'fingerprint': 'local:version',
                'contentHashes': {'sha1': 'a' * 40},
                'modified_at': 123,
            },
            'folder/': {'isDir': 1, 'size': None, 'fingerprint': None},
        }
        client = object.__new__(engineService.TaoSyncClient)
        client.fileListDetailApi = lambda *_args: raw_details
        task = _bare_task()
        task.alistClient = client

        entries, details = task.readDirectory('/src/', entryView=True)

        self.assertIs(details, raw_details)
        self.assertIsInstance(entries, jobClient._DirectoryEntryView)
        self.assertIs(type(entries.keys()), type({}.keys()))
        self.assertEqual(entries, {'file.bin': 12, 'folder/': {}})
        self.assertEqual(entries.keys() - {'folder/'}, {'file.bin'})
        self.assertEqual(list(entries.items()), [('file.bin', 12), ('folder/', {})])
        self.assertEqual(len(entries.items()), 2)
        self.assertIn(('file.bin', 12), entries.items())
        self.assertEqual(entries.get('file.bin'), 12)
        self.assertEqual(entries.get('folder/'), {})
        self.assertEqual(entries.get('missing.bin', -1), -1)
        with mock.patch.object(jobClient._DirectoryEntryView, '__getitem__',
                               side_effect=AssertionError('membership check must not call __getitem__')):
            self.assertIn('file.bin', entries)
            self.assertNotIn('missing.bin', entries)
        source_entries, source_details = task.readDirectory('/src/')
        self.assertIs(type(source_entries), dict)
        self.assertIs(source_details, raw_details)
        self.assertEqual(source_entries, dict(entries.items()))
        self.assertEqual(details, {
            'file.bin': {
                'isDir': 0, 'size': 12, 'fingerprint': 'local:version',
                'contentHashes': {'sha1': 'a' * 40}, 'modified_at': 123,
            },
            'folder/': {'isDir': 1, 'size': None, 'fingerprint': None},
        })

    def test_taosync_source_listing_compacts_details_after_snapshotting(self):
        raw_details = {
            'file.bin': {
                'isDir': 0, 'size': 12, 'fingerprint': 'local:version',
                'contentHashes': {'sha1': 'a' * 40},
            },
            'folder/': {'isDir': 1, 'size': None, 'fingerprint': None},
        }
        client = object.__new__(engineService.TaoSyncClient)
        client.fileListDetailApi = lambda *_args: raw_details
        task = _bare_task()
        task.alistClient = client

        entries = task.listDir('/src/', True, None, '/src/')

        self.assertIsInstance(entries, jobClient._DirectoryEntryView)
        self.assertEqual(list(entries.items()), [('file.bin', 12), ('folder/', {})])
        self.assertEqual(raw_details, {'file.bin': 12, 'folder/': None})
        self.assertEqual(task.sourceSnapshot['file.bin'].get('fingerprint'), 'local:version')
        self.assertEqual(task.sourceSnapshot['file.bin'].get('contentHashes'), {'sha1': 'a' * 40})

    def test_list_dir_does_not_mutate_details_when_read_directory_returns_plain_dict(self):
        raw_details = {
            'file.bin': {'isDir': 0, 'size': 12, 'fingerprint': 'fp'},
        }
        client = object.__new__(engineService.TaoSyncClient)
        task = _bare_task()
        task.alistClient = client
        task.readDirectory = mock.Mock(return_value=({'file.bin': 12}, raw_details))

        entries = task.listDir('/src/', True, None, '/src/')

        self.assertEqual(entries, {'file.bin': 12})
        self.assertEqual(raw_details, {'file.bin': {'isDir': 0, 'size': 12, 'fingerprint': 'fp'}})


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

    def test_scan_state_compacts_items_and_put_refreshes_lru_and_trims(self):
        state = scanState.ScanState()
        with mock.patch.object(scanState, '_MAX_DIRECTORY_ITEMS', 3):
            state.record('/hot', {'file_id': 'p-hot', 'thumbnail': 'x' * 5000}, [
                {'name': 'a.bin', 'type': 'file', 'file_id': 'fa', 'size': 1,
                 'thumbnail': 'huge-thumb', 'video_media_metadata': {'k': 'v'}},
            ])
            state.record('/cold', {'file_id': 'p-cold'}, [
                {'name': 'b.bin', 'type': 'file', 'file_id': 'fb', 'size': 1},
            ])
            # Stored item must strip unused API blobs.
            parent, items = state.get('/hot')
            self.assertNotIn('thumbnail', parent)
            self.assertNotIn('thumbnail', items[0])
            self.assertNotIn('video_media_metadata', items[0])

            # put() refreshes /hot to MRU and trims /cold once over _MAX_DIRECTORY_ITEMS.
            state.put('/hot/c.bin', {'file_id': 'fc', 'type': 'file', 'size': 2, 'url': 'signed'})
            state.put('/hot/d.bin', {'file_id': 'fd', 'type': 'file', 'size': 3})
            self.assertIn('/hot', state.directories)
            self.assertNotIn('/cold', state.directories)
            self.assertEqual(state._item_count, 3)

    def test_scan_state_take_child_folder_refreshes_parent_lru(self):
        state = scanState.ScanState()
        with mock.patch.object(scanState, '_MAX_CHILD_FOLDERS', 2):
            state.record('/root', {'file_id': 'r'}, [
                {'name': 'sub1', 'type': 'folder', 'file_id': 'f1'},
                {'name': 'sub2', 'type': 'folder', 'file_id': 'f2'},
            ])
            state.record('/other', {'file_id': 'o'}, [
                {'name': 'x', 'type': 'folder', 'file_id': 'fx'},
            ])
            # Taking sub1 keeps /root hot because sub2 is still pending.
            self.assertEqual(state.take_child_folder('/root/sub1')['file_id'], 'f1')
            state.record('/third', {'file_id': 't'}, [
                {'name': 'y', 'type': 'folder', 'file_id': 'fy'},
            ])
            self.assertIn('/root', state.child_folders)
            self.assertNotIn('/other', state.child_folders)
            self.assertEqual(state.take_child_folder('/root/sub2')['file_id'], 'f2')

    def test_taosync_client_close_closes_all_drivers_and_aliyun_disables_cookies(self):
        aliyun = AliyunDriveDriver({
            'auth_mode': 'direct', 'client_id': 'cid', 'client_secret': 'csec', 'refresh_token': 'rt',
        })
        self.addCleanup(aliyun.close)
        self.assertEqual(tuple(aliyun.session.cookies.get_policy().allowed_domains()), ())

        from service.storage.drivers.webdav import WebDavDriver

        webdav_driver = WebDavDriver({'url': 'https://dav.example.test/dav'})
        self.addCleanup(webdav_driver.close)
        webdav_session = webdav_driver._session()
        self.assertEqual(tuple(webdav_session.cookies.get_policy().allowed_domains()), ())
        webdav_driver.close = mock.Mock(wraps=webdav_driver.close)

        s3_driver = mock.Mock(spec=['close'])
        smb_driver = mock.Mock(spec=['close'])
        legacy_driver = SimpleNamespace(session=mock.Mock())
        crypt_driver = SimpleNamespace(backing=aliyun)
        aliyun.session.close = mock.Mock(wraps=aliyun.session.close)

        client = TaoSyncClient.__new__(TaoSyncClient)
        client.mounts = {
            'aliyun': {'driver': aliyun},
            'crypt': {'driver': crypt_driver},
            's3': {'driver': s3_driver},
            'smb': {'driver': smb_driver},
            'webdav': {'driver': webdav_driver},
            'legacy': {'driver': legacy_driver},
        }
        client.close()

        aliyun.session.close.assert_called_once()
        s3_driver.close.assert_called_once()
        smb_driver.close.assert_called_once()
        webdav_driver.close.assert_called_once()
        legacy_driver.session.close.assert_called_once()

    def test_scan_state_unrelated_directory_write_does_not_discard_concurrent_listing(self):
        state = scanState.ScanState()
        state.record('/dir_a', {'file_id': 'pa'}, [])
        rev = state.revision
        # A concurrent upload to /dir_a bumps state.revision, but must NOT discard /dir_b's listing.
        state.put('/dir_a/uploaded.bin', {'file_id': 'fa', 'type': 'file', 'size': 10})
        state.record('/dir_b', {'file_id': 'pb'}, [
            {'name': 'b.bin', 'type': 'file', 'file_id': 'fb', 'size': 20},
        ], revision=rev)
        self.assertIsNotNone(state.get('/dir_b'))
        self.assertEqual(state.get('/dir_b')[1][0]['file_id'], 'fb')

        # However, a write to /dir_b itself or an ancestor invalidation MUST still reject stale listings.
        rev_b = state.revision
        state.put('/dir_b/new.bin', {'file_id': 'fnew', 'type': 'file', 'size': 30})
        state.record('/dir_b', {'file_id': 'pb'}, [], revision=rev_b)
        self.assertEqual(len(state.get('/dir_b')[1]), 2)

        rev_child = state.revision
        state.invalidate('/dir_b')
        state.record('/dir_b/sub', {'file_id': 'psub'}, [
            {'name': 's.bin', 'type': 'file', 'file_id': 'fs', 'size': 5},
        ], revision=rev_child)
        self.assertIsNone(state.get('/dir_b/sub'))

    def test_get_current_by_status_skips_waiting_queue_for_non_wait_status(self):
        class FailOnIterDeque(deque):
            def __iter__(self):
                raise AssertionError('waiting deque should not be iterated for status=7 or status=2')

        task = _bare_task()
        task.waiting = FailOnIterDeque([
            jobClient.CopyItem('/src/', '/dst/', 'queued.bin', 10, 0, task),
        ])
        task.finish.append({
            'taskId': 1, 'srcPath': '/src/', 'dstPath': '/dst/', 'isPath': 0,
            'fileName': 'failed.bin', 'fileSize': 10, 'type': 0, 'alistTaskId': None,
            'status': 7, 'errMsg': 'boom', 'createTime': 1000,
        })
        res = task.getCurrentByStatus(7, pageNum=1, pageSize=20)
        self.assertEqual(res['count'], 1)
        self.assertEqual(res['dataList'][0]['fileName'], 'failed.bin')

    def test_directory_cache_disabled_mount_skips_sqlite_and_listing_change(self):
        from common.directoryCache import DirectoryCache

        cache = DirectoryCache(persistent=True)
        disabled_mount = {'id': 42, 'name': 'ali', 'driverType': 'aliyun', 'cacheDays': 0, 'cacheEpoch': 1, 'config': {}}

        with mock.patch.object(sqlBase, 'connect_sql', side_effect=AssertionError('SQLite should not be touched')):
            self.assertIsNone(cache.read(disabled_mount, '/'))
            with cache.scan(disabled_mount, '/') as token:
                self.assertIsNone(token)
                cache.record(disabled_mount, '/', [], True, token)
            cache.change(disabled_mount, '/a/b.bin', 'file', 12)

            client = TaoSyncClient.__new__(TaoSyncClient)
            client.listings = cache
            client.mounts = {
                'ali': disabled_mount,
                'ali2': {'id': 43, 'name': 'ali2', 'driverType': 'aliyun', 'cacheDays': 0, 'cacheEpoch': 1, 'config': {}},
            }
            client._listingChange(disabled_mount, '/a/b.bin', 'file', 12)

    def test_directory_cache_in_memory_index_skips_uncached_change_and_enforces_cap(self):
        from common.directoryCache import DirectoryCache
        from mapper import storageMapper

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        db_cfg = {'db': {'dbname': str(Path(tmp) / 'dc.db')}, 'server': {'password': 'test'}}
        self.enterContext(mock.patch.object(sqlBase, 'getConfig', return_value=db_cfg))
        self.enterContext(mock.patch.object(sqlInit, 'getConfig', return_value=db_cfg))
        sqlInit.init_sql()

        mid = storageMapper.addMount({'engineId': 1, 'name': 'cloud', 'driverType': 'aliyun', 'config': {}, 'cacheDays': 30})
        mount = storageMapper.getMountById(mid)
        cache = DirectoryCache(persistent=True)
        cache.record(mount, '/', [{'name': 'dir_00', 'is_dir': True, 'size': None}], True, cache.revision)

        # Uploads into uncached /dir_00 (with dir_00 already recorded under '/') must skip SQLite completely.
        with mock.patch.object(sqlBase, 'connect_sql', side_effect=AssertionError('unexpected SQLite open')):
            cache.change(mount, '/dir_00/f1.bin', 'file', 10)
            cache.change(mount, '/dir_00/f2.bin', 'file', 20)

        # Changes directly inside cached '/' MUST still hit SQLite and patch '/'.
        cache.change(mount, '/root_file.bin', 'file', 99)
        entries = cache.read(mount, '/')
        self.assertEqual({e['name'] for e in entries}, {'dir_00', 'root_file.bin'})

        # Deleting dir_00 MUST patch '/' and remove dir_00 from cached entries.
        cache.change(mount, '/dir_00', 'delete')
        self.assertEqual([e['name'] for e in cache.read(mount, '/')], ['root_file.bin'])

        # Respect _MAX_INDEX_PATHS cap without leaking unbounded paths in memory.
        cache._MAX_INDEX_PATHS = 2
        cache.record(mount, '/p1', [], True, cache.revision)
        cache.record(mount, '/p2', [], True, cache.revision)
        self.assertIsNone(cache._cached_paths[mid])
        self.assertEqual(cache.read(mount, '/p2'), [])

    def test_aliyun_singleflight_download_url_deduplicates_concurrent_targets(self):
        driver = AliyunDriveDriver({
            'auth_mode': 'direct', 'client_id': 'cid', 'client_secret': 'csec',
            'refresh_token': 'rt', 'access_token': 'tok', 'expires_at': time.time() + 3600,
            'drive_id': 'drv-src',
        })
        self.addCleanup(driver.close)
        state = scanState.ScanState()
        state.record('/dir', {'file_id': 'p1'}, [
            {'name': 'movie.mkv', 'type': 'file', 'file_id': 'fid-99', 'size': 1024},
        ])

        entered = threading.Event()
        release = threading.Event()
        calls = []

        def fake_request(endpoint, payload):
            calls.append((endpoint, payload['file_id']))
            entered.set()
            release.wait(2)
            return {'url': 'https://oss.example.test/fid-99'}

        results = []

        def worker():
            with driver.scan_scope(state):
                results.append(driver._get_download_url('/dir/movie.mkv'))

        with mock.patch.object(driver, '_request', side_effect=fake_request):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            self.assertTrue(entered.wait(2))
            t2.start()
            time.sleep(0.05)
            release.set()
            t1.join(2)
            t2.join(2)

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        self.assertEqual({r[1] for r in results}, {'https://oss.example.test/fid-99'})
        self.assertEqual(sorted(r[2] for r in results), [False, True])
        self.assertEqual(state._inflight_urls, {})

    def test_sqlbase_connection_scope_reuses_and_closes_connection(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        db_cfg = {'db': {'dbname': str(Path(tmp) / 'pool.db')}, 'server': {'password': 'test'}}
        self.enterContext(mock.patch.object(sqlBase, 'getConfig', return_value=db_cfg))
        self.enterContext(mock.patch.object(sqlInit, 'getConfig', return_value=db_cfg))
        sqlInit.init_sql()

        seen_conns = []

        @sqlBase.connect_sql
        def probe(conn):
            seen_conns.append(id(conn))
            return conn.execute('select 1').fetchone()[0]

        with sqlBase.connection_scope():
            self.assertEqual(probe(), 1)
            self.assertEqual(probe(), 1)
            self.assertEqual(len(set(seen_conns)), 1)
            self.assertIsNotNone(sqlBase._POOLED_CONN)
        self.assertIsNone(sqlBase._POOLED_CONN)
        self.assertEqual(sqlBase._POOL_DEPTH, 0)

    def test_scan_state_handles_duplicate_names_and_packed_storage(self):
        state = scanState.ScanState()
        state.record('/dup', {'file_id': 'p1'}, [
            {'name': 'same.bin', 'type': 'file', 'file_id': 'old', 'size': 1, 'updated_at': '2026-01-01T00:00:00Z'},
            {'name': 'same.bin', 'type': 'file', 'file_id': 'new', 'size': 2, 'updated_at': '2026-02-01T00:00:00Z'},
            {'name': 'only.bin', 'type': 'file', 'file_id': 'one', 'size': 3},
        ])
        self.assertEqual(state._item_count, 3)
        self.assertEqual(state.lookup_source('/dup/same.bin')['file_id'], 'new')
        self.assertEqual(len(state.lookup('/dup', 'same.bin')[1]), 2)
        self.assertEqual(len(state.lookup('/dup', 'only.bin')[1]), 1)
        state.put('/dup/same.bin', {'file_id': 'replaced', 'type': 'file', 'size': 4})
        self.assertEqual(state._item_count, 2)
        self.assertEqual(state.lookup_source('/dup/same.bin')['file_id'], 'replaced')
        state.remove('/dup/same.bin')
        self.assertEqual(state._item_count, 1)

    def test_copy_item_direct_taosync_copy_respects_mocks_and_pool_cleanup(self):
        client = object.__new__(engineService.TaoSyncClient)
        task = _bare_task()
        task.alistClient = client
        item = jobClient.CopyItem('/src/', '/dst/', 'a.bin', 5, 0, task)
        self.assertTrue(item._canDirectTaoSyncCopy())

        with mock.patch.object(engineService.TaoSyncClient, 'copyFile', return_value='tid'):
            self.assertFalse(item._canDirectTaoSyncCopy())

        with mock.patch.object(client, 'copyFile', return_value='tid'):
            self.assertFalse(item._canDirectTaoSyncCopy())

        ran = threading.Event()
        task._submitCopyWorker(ran.set)
        self.assertTrue(ran.wait(5))
        self.assertIn('_copyExecutor', task.__dict__)
        task._releaseRunMemory()
        self.assertNotIn('_copyExecutor', task.__dict__)

    def test_sqlbase_connection_scope_rolls_back_uncommitted_isolates_nested_and_recovers_errors(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        db_cfg = {'db': {'dbname': str(Path(tmp) / 'edge.db')}, 'server': {'password': 'test'}}
        self.enterContext(mock.patch.object(sqlBase, 'getConfig', return_value=db_cfg))
        self.enterContext(mock.patch.object(sqlInit, 'getConfig', return_value=db_cfg))
        sqlInit.init_sql()
        sqlBase.execute_update('create table _edge_tmp (id integer primary key, v text)')

        @sqlBase.connect_sql
        def early_return_after_begin(conn):
            conn.execute('begin immediate')
            conn.execute("insert into _edge_tmp (v) values ('uncommitted')")
            return 'early'

        @sqlBase.connect_sql
        def commit_row(conn, value):
            conn.execute('insert into _edge_tmp (v) values (?)', (value,))
            conn.commit()

        @sqlBase.connect_sql
        def inner_fail(conn):
            conn.execute("insert into _edge_tmp (v) values ('inner_fail')")
            raise RuntimeError('inner boom')

        @sqlBase.connect_sql
        def outer_nested(conn):
            outer_id = id(conn)
            first = conn.execute('select v from _edge_tmp').fetchone()
            with self.assertRaises(RuntimeError):
                inner_fail()
            conn.execute("insert into _edge_tmp (v) values ('outer_ok')")
            conn.commit()
            return outer_id, first

        @sqlBase.connect_sql
        def break_conn(conn):
            conn.close()
            conn.execute('select 1')

        with sqlBase.connection_scope():
            self.assertEqual(early_return_after_begin(), 'early')
            commit_row('committed')
            self.assertEqual(sqlBase.fetchall('select v from _edge_tmp'), [('committed',)])

            _, first = outer_nested()
            self.assertEqual(first, ('committed',))
            self.assertEqual(
                sqlBase.fetchall('select v from _edge_tmp order by id'),
                [('committed',), ('outer_ok',)],
            )

            with self.assertRaises(sqlite3.ProgrammingError):
                break_conn()
            self.assertIsNone(sqlBase._POOLED_CONN)
            self.assertEqual(sqlBase.fetch_first_val('select count(*) from _edge_tmp'), 2)

        self.assertIsNone(sqlBase._POOLED_CONN)
        self.assertEqual(sqlBase._POOL_DEPTH, 0)
        self.assertEqual(sqlBase._POOLED_IN_USE, 0)

    def test_copy_worker_limit_tracks_live_limiters_and_submit_race_preserves_started_item(self):
        client = object.__new__(engineService.TaoSyncClient)
        client.mounts = {
            'src': {'id': 10, 'copyConcurrency': 2},
            'dst': {'id': 20, 'copyConcurrency': 2},
        }
        task = _bare_task()
        task.alistClient = client
        task.directoryCopyLimits = True

        live_limiter = engineService.CopyLimiter(9)
        with mock.patch.dict(engineService.copyLimiters, {('mount', 20): live_limiter}, clear=False):
            # Must reflect live limiter (9 + 2 = 11), not stale mount['copyConcurrency'] (2 + 2 = 4).
            self.assertEqual(task._copyWorkerLimit(), 11)
            # Dynamic mid-run increase must retire the smaller executor and expand workers.
            task._submitCopyWorker(lambda: None)
            self.assertEqual(task.__dict__['_copyExecutorLimit'], 11)
            live_limiter.limit = 16
            task.doing = {idx: object() for idx in range(12)}
            task._submitCopyWorker(lambda: None)
            self.assertEqual(task.__dict__['_copyExecutorLimit'], 18)
            self.assertEqual(len(task.__dict__.get('_retiredCopyExecutors') or []), 1)
            task.doing.clear()
            task._releaseRunMemory()
            self.assertNotIn('_copyExecutor', task.__dict__)
            self.assertNotIn('_retiredCopyExecutors', task.__dict__)

        # If a pool worker already started an item before submit() raised, _failUnstartedCopies
        # must leave it in task.doing and not double-release its copyLimiter permit.
        limiter = engineService.CopyLimiter(2)
        self.assertTrue(limiter.tryAcquire())
        self.assertTrue(limiter.tryAcquire())
        started_item = jobClient.CopyItem('/src/', '/dst/', 'started.bin', 10, 0, task)
        started_item.doingKey = 1
        started_item.copyLimiter = limiter
        started_item.started = True
        pending_item = jobClient.CopyItem('/src/', '/dst/', 'pending.bin', 10, 0, task)
        pending_item.doingKey = 2
        pending_item.copyLimiter = limiter
        task.doing = {1: started_item, 2: pending_item}

        task._failUnstartedCopies([started_item, pending_item], RuntimeError("can't start new thread"))
        self.assertIn(1, task.doing)
        self.assertNotIn(2, task.doing)
        self.assertEqual(limiter.active, 1)
        self.assertIs(started_item.copyLimiter, limiter)
        self.assertIsNone(pending_item.copyLimiter)
        self.assertTrue(task.internalAbort)
        self.assertEqual(task.fatalError, "can't start new thread")

    def test_aliyun_response_json_handles_bom_and_non_utf8_encoding(self):
        def make_resp(raw_bytes, encoding='utf-8'):
            resp = requests.Response()
            resp.status_code = 200
            resp._content = raw_bytes
            resp.encoding = encoding
            return resp

        self.assertEqual(_response_json(make_resp(b'{"items": []}')), {'items': []})
        self.assertEqual(_response_json(make_resp(b'')), {})
        self.assertEqual(_response_json(make_resp(b'[1, 2]')), {})
        self.assertEqual(
            _response_json(make_resp(b'\xef\xbb\xbf{"code": "Invalid"}')),
            {'code': 'Invalid'},
        )
        gbk_bytes = '{"code": "ProxyErr", "message": "代理错误"}'.encode('gbk')
        self.assertEqual(
            _response_json(make_resp(gbk_bytes, encoding='gbk')),
            {'code': 'ProxyErr', 'message': '代理错误'},
        )

    def test_taosync_file_list_detail_handles_non_list_entries(self):
        client = object.__new__(engineService.TaoSyncClient)
        client.mounts = {'src': {'id': 1, 'name': 'src', 'driverType': 'local'}}
        tuple_entries = ({'name': 'a.txt', 'is_dir': False, 'size': 7, 'fingerprint': 'fp'},)
        with mock.patch.object(client, '_entries', return_value=tuple_entries):
            result = client.fileListDetailApi('/src/')
        self.assertEqual(result['a.txt']['size'], 7)
        self.assertEqual(tuple_entries[0]['name'], 'a.txt')


if __name__ == '__main__':
    unittest.main()
