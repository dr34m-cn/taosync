import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

import tornado.testing

import main as desktopMain
from common import LNG, commonUtils, config, locales, sqlBase, sqlInit
from common.intervalGate import IntervalGate
from controller import baseController, systemController
from mapper import userMapper
from service.alist.alistClient import AlistClient
from service.storage import storageService
from service.syncJob import jobClient
from service.syncJob.jobClient import CopyItem, JobClient, JobTask
from service.system import userService


def _key(key, *_args, **_kwargs):
    return key


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class IntervalGateTest(unittest.TestCase):
    def test_sequential_requests_are_spaced_by_the_full_interval(self):
        clock = FakeClock()
        gate = IntervalGate(clock=clock, sleep=clock.sleep)
        fired = []
        for _ in range(4):
            gate.wait('root', 5)
            fired.append(clock.now)
        self.assertEqual(fired, [100.0, 105.0, 110.0, 115.0])

    def test_idle_time_longer_than_interval_does_not_wait(self):
        clock = FakeClock()
        gate = IntervalGate(clock=clock, sleep=clock.sleep)
        gate.wait('root', 5)
        clock.now += 30
        self.assertEqual(gate.wait('root', 5), 0.0)

    def test_zero_interval_and_other_keys_are_independent(self):
        clock = FakeClock()
        gate = IntervalGate(clock=clock, sleep=clock.sleep)
        gate.wait('a', 5)
        self.assertEqual(gate.wait('b', 5), 0.0)
        self.assertEqual(gate.wait('a', 0), 0.0)

    def test_concurrent_threads_get_distinct_slots(self):
        gate = IntervalGate()
        delays = []
        lock = threading.Lock()

        def worker():
            delay = gate.wait('root', 0.05)
            with lock:
                delays.append(delay)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        delays.sort()
        # Each thread reserves its own slot: the n-th waits about n intervals.
        for index, delay in enumerate(delays):
            self.assertGreaterEqual(delay, index * 0.05 - 0.02, delays)

    def test_alist_client_throttles_per_top_level_directory(self):
        clock = FakeClock()
        client = AlistClient.__new__(AlistClient)
        client.waitGate = IntervalGate(clock=clock, sleep=clock.sleep)
        client.checkWait('/mnt/a/', 3)
        client.checkWait('/mnt/b/', 3)
        self.assertEqual(clock.now, 103.0)
        client.checkWait('/other/x/', 3)
        self.assertEqual(clock.now, 103.0)
        client.checkWait('/mnt/c/', 3)
        self.assertEqual(clock.now, 106.0)


class TaskTimeoutConfigTest(unittest.TestCase):
    def setUp(self):
        self.original_cwd = os.getcwd()
        self.original_config = config.sysConfig
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        Path('data').mkdir()
        config.sysConfig = None

    def tearDown(self):
        config.sysConfig = self.original_config
        os.chdir(self.original_cwd)
        self.temp_dir.cleanup()

    def _load(self, ini):
        Path('data/config.ini').write_text('[tao]\n' + ini, encoding='utf-8')
        config.sysConfig = None
        with mock.patch.object(config, 'getPasswordStr', return_value='secret'):
            return config.getConfig()['server']['timeout']

    def test_documented_task_timeout_key_is_read(self):
        self.assertEqual(self._load('task_timeout=5\n'), 5)

    def test_legacy_timeout_key_still_works(self):
        self.assertEqual(self._load('timeout=7\n'), 7)

    def test_timeout_hours_convert_to_seconds_and_zero_disables(self):
        with mock.patch.object(jobClient, 'getConfig', return_value={'server': {'timeout': 2}}):
            self.assertEqual(jobClient.taskTimeoutSeconds(), 7200)
        with mock.patch.object(jobClient, 'getConfig', return_value={'server': {'timeout': 0}}):
            self.assertEqual(jobClient.taskTimeoutSeconds(), 0)


def _bare_task(**attrs):
    task = JobTask.__new__(JobTask)
    task.taskId = 1
    task.job = {'method': 0, 'srcPath': '/src/', 'dstPath': '/dst/', 'scanIntervalT': 0,
                'minFileSize': None, 'maxFileSize': None}
    task.finish = []
    task.doing = {}
    task.waiting = deque()
    task.breakFlag = False
    task.finalized = False
    task.timedOut = False
    task.timeoutSeconds = 0
    task.createTime = time.time()
    task.lastWatching = time.time()
    task.scanFinish = True
    task.firstSync = None
    task.queueNum = 0
    task.sourceScanAttempted = False
    task.sourceScanFailed = False
    task.alistClient = mock.Mock()
    for key, value in attrs.items():
        setattr(task, key, value)
    return task


class SyncDurationTest(unittest.TestCase):
    def test_initial_scan_does_not_count_toward_sync_duration(self):
        task = _bare_task(createTime=100.25, scanFinish=False)
        with mock.patch.object(jobClient.time, 'time', return_value=700.5):
            self.assertEqual(task.getCurrent()['syncDuration'], 0)
            task.waiting.append(CopyItem('/src/', '/dst/', 'a.bin', 100, 0, task))
            task._submitReady()
        self.assertEqual(task.firstSync, 700.5)
        with mock.patch.object(jobClient.time, 'time', return_value=710.75):
            current = task.getCurrent()
        self.assertEqual(current['duration'], 610)
        self.assertEqual(current['syncDuration'], 10.25)


class CopyItemStatusTest(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(jobClient, 'G', side_effect=_key),
            mock.patch('service.syncJob.jobClient.time.sleep'),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.task = _bare_task()
        self.item = CopyItem('/src/', '/dst/', 'a.bin', 10, 0, self.task)
        self.item.alistTaskId = 'tid'

    def test_transient_status_errors_are_retried(self):
        self.task.alistClient.taskInfo.side_effect = [
            Exception('read timeout'), Exception('connection reset'),
            {'state': 2, 'progress': 100, 'error': ''},
        ]
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 2)
        self.assertFalse(self.item.toRecord()['rapidUpload'])
        self.task.alistClient.copyTaskDelete.assert_called_once_with('tid')

    def test_only_confirmed_successes_contribute_rapid_bytes_to_live_progress(self):
        for state, rapid in ((2, True), (2, False), (7, True)):
            item = CopyItem('/src/', '/dst/', 'a.bin', 100, 0, self.task)
            self.task.alistClient.taskInfo.return_value = {'state': state, 'progress': 100, 'rapidUpload': rapid}
            item.checkAndGetStatus()
            self.task.finish.append(item.toRecord())
        current = self.task.getCurrent()
        self.assertEqual(current['rapidUploadBytes'], 100)
        self.assertEqual(current['size']['success'], 200)
        self.assertEqual(current['num']['success'], 2)

    def test_persistent_status_errors_fail_after_retry_limit(self):
        events = []
        self.task.alistClient.taskInfo.side_effect = Exception('engine down')
        self.task.alistClient.copyTaskCancel.side_effect = lambda tid: events.append(('cancel', tid))
        self.task.alistClient.copyTaskDelete.side_effect = lambda tid: events.append(('delete', tid))
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 7)
        self.assertEqual(self.item.errMsg, 'engine down')
        self.assertEqual(self.task.alistClient.taskInfo.call_count, jobClient.MAX_TASK_INFO_FAILURES)
        self.assertEqual(events, [('cancel', 'tid'), ('delete', 'tid')])

    def test_persistent_status_errors_still_attempt_delete_once_when_cancel_fails(self):
        self.task.alistClient.taskInfo.side_effect = Exception('read timeout')
        self.task.alistClient.copyTaskCancel.side_effect = Exception('cancel timeout')
        self.task.alistClient.copyTaskDelete.side_effect = Exception('delete timeout')
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 7)
        self.assertEqual(self.item.errMsg, 'read timeout')
        self.task.alistClient.copyTaskCancel.assert_called_once_with('tid')
        self.task.alistClient.copyTaskDelete.assert_called_once_with('tid')

    def test_persistent_status_errors_skip_delete_when_cancel_returns_404(self):
        self.task.alistClient.taskInfo.side_effect = Exception('read timeout')
        self.task.alistClient.copyTaskCancel.side_effect = Exception('404 task not found')
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 7)
        self.assertEqual(self.item.errMsg, 'read timeout')
        self.task.alistClient.copyTaskCancel.assert_called_once_with('tid')
        self.task.alistClient.copyTaskDelete.assert_not_called()

    def test_missing_task_fails_immediately(self):
        self.task.alistClient.taskInfo.side_effect = Exception('404 not found')
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 7)
        self.assertEqual(self.item.errMsg, 'task_may_delete')
        self.assertEqual(self.task.alistClient.taskInfo.call_count, 1)
        self.task.alistClient.copyTaskCancel.assert_not_called()
        self.task.alistClient.copyTaskDelete.assert_not_called()

    def test_finished_task_retries_transient_delete_error_once(self):
        waited = []
        fake_event = mock.Mock()
        fake_event.wait.side_effect = lambda delay: waited.append(delay) or False
        self.task._cancelEvent = mock.Mock(return_value=fake_event)
        self.task.alistClient.taskInfo.return_value = {'state': 2, 'progress': 100, 'error': ''}
        self.task.alistClient.copyTaskDelete.side_effect = [Exception('connection reset'), None]
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 2)
        self.assertIsNone(self.item.errMsg)
        self.assertEqual(waited, [0.2])
        self.task.alistClient.copyTaskCancel.assert_not_called()
        self.assertEqual(self.task.alistClient.copyTaskDelete.call_count, 2)

    def test_finished_task_delete_failure_preserves_success_and_404_skips_retry(self):
        fake_event = mock.Mock()
        fake_event.wait.return_value = False
        self.task._cancelEvent = mock.Mock(return_value=fake_event)
        self.task.alistClient.taskInfo.return_value = {'state': 2, 'progress': 100, 'error': ''}
        self.task.alistClient.copyTaskDelete.side_effect = Exception('engine busy')
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 2)
        self.assertEqual(self.task.alistClient.copyTaskDelete.call_count, 2)
        self.task.alistClient.copyTaskCancel.assert_not_called()

        item_404 = CopyItem('/src/', '/dst/', 'b.bin', 10, 0, self.task)
        item_404.alistTaskId = 'tid2'
        self.task.alistClient.copyTaskDelete.reset_mock()
        self.task.alistClient.copyTaskDelete.side_effect = Exception('404 not found')
        item_404.checkAndGetStatus()
        self.assertEqual(item_404.status, 2)
        self.task.alistClient.copyTaskDelete.assert_called_once_with('tid2')

    def test_abort_before_submission_never_marks_a_copy_successful(self):
        self.task.breakFlag = True
        self.item.alistTaskId = None
        self.item.doingKey = 1
        self.task.doing[1] = self.item
        self.item.doIt()
        self.assertEqual(self.item.status, 4)
        self.assertEqual(self.task.finish[0]['status'], 4)
        self.task.alistClient.copyFile.assert_not_called()

    def test_abort_preserves_copies_already_committed_by_the_engine(self):
        self.task.breakFlag = True
        self.task.alistClient.taskInfo.return_value = {'state': 2, 'progress': 100, 'error': '', 'rapidUpload': True}
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 2)
        self.assertTrue(self.item.toRecord()['rapidUpload'])
        self.assertFalse(self.item.toRecord(status=7)['rapidUpload'])
        self.task.alistClient.copyTaskCancel.assert_not_called()

    def test_abort_still_cancels_when_the_last_status_query_fails(self):
        self.task.breakFlag = True
        self.task.alistClient.taskInfo.side_effect = OSError('temporary network failure')
        self.item.checkAndGetStatus()
        self.assertEqual(self.item.status, 4)
        self.task.alistClient.copyTaskCancel.assert_called_once_with(self.item.alistTaskId)


class JobTaskStateTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(jobClient, 'G', side_effect=_key)
        patcher.start()
        self.addCleanup(patcher.stop)
        config_patcher = mock.patch.object(jobClient, 'getConfig', return_value={'server': {'timeout': 0}})
        config_patcher.start()
        self.addCleanup(config_patcher.stop)

    def test_hooks_use_call_time_instead_of_import_time(self):
        task = _bare_task()
        with mock.patch('service.syncJob.jobClient.time.time', return_value=12345.6):
            task.copyHook('/src/', '/dst/', None, None, isPath=1)
            task.delHook('/dst/', 'x', 1)
        self.assertEqual([item['createTime'] for item in task.finish], [12345, 12345])

    def test_results_after_finalization_are_ignored(self):
        task = _bare_task(finalized=True)
        task.copyHook('/src/', '/dst/', 'late', 1)
        self.assertEqual(task.finish, [])

    def test_unfinished_copies_are_recorded_once_after_abort_drain(self):
        task = _bare_task(breakFlag=True)
        item = CopyItem('/src/', '/dst/', 'stuck.bin', 5, 0, task)
        item.doingKey = 1
        task.doing[1] = item
        with mock.patch.object(jobClient, 'ABORT_DRAIN_SECONDS', 0):
            task._drainAfterBreak()
        self.assertEqual(task.doing, {})
        self.assertEqual([(i['fileName'], i['status'], i['errMsg']) for i in task.finish],
                         [('stuck.bin', 7, 'copy_interrupted')])
        task.completeCopy(item)
        self.assertEqual(len(task.finish), 1)

    def test_abort_preserves_all_waiting_items_as_cancelled(self):
        task = _bare_task(breakFlag=True)
        for index in range(80):
            task.waiting.append(CopyItem('/src/', '/dst/', str(index), 10, 0, task))
        completed = CopyItem('/src/', '/dst/', 'done', 10, 0, task)
        task.finish.append(completed.toRecord(status=2))
        task._drainAfterBreak()
        current = task.getCurrent()
        self.assertEqual(current['num']['success'], 1)
        self.assertEqual(current['num']['other'], 80)
        self.assertEqual(current['num']['wait'], 0)
        self.assertEqual(len(task.finish), 81)
        self.assertTrue(all(item['status'] == 4 for item in task.finish[1:]))

    def test_jobs_share_the_engine_limit_and_release_capacity_on_completion(self):
        from service.engine.engineService import CopyLimiter

        limiter = CopyLimiter(5)
        first = _bare_task(scanFinish=False, copyLimiter=limiter)
        second = _bare_task(scanFinish=False, copyLimiter=limiter)
        for task in (first, second):
            for index in range(10):
                task.waiting.append(CopyItem('/src/', '/dst/', str(index), 10, 0, task))
        started = first._submitReady()
        self.assertEqual(len(started), 5)
        self.assertEqual(second._submitReady(), [])
        first.breakFlag = True
        started[0].doIt()
        self.assertEqual(len(second._submitReady()), 1)
        limiter.limit = 8
        self.assertEqual(len(second._submitReady()), 3)
        limiter.limit = 2
        self.assertEqual(second._submitReady(), [])

    def test_configured_limit_can_exceed_the_default(self):
        from service.engine.engineService import CopyLimiter

        task = _bare_task(scanFinish=False, copyLimiter=CopyLimiter(8))
        for index in range(10):
            task.waiting.append(CopyItem('/src/', '/dst/', str(index), 10, 0, task))
        self.assertEqual(len(task._submitReady()), 8)

    def test_directory_limits_are_shared_across_jobs_but_independent_between_targets(self):
        from service.engine.engineService import CopyLimiter

        limiters = {1: CopyLimiter(2), 2: CopyLimiter(4)}
        first = _bare_task(scanFinish=False, directoryCopyLimits=True)
        second = _bare_task(scanFinish=False, directoryCopyLimits=True)
        for task in (first, second):
            task.alistClient.resolve.side_effect = lambda path: ({'id': 1 if path.startswith('/A/') else 2}, '/')
            for destination in ('/A/sub/', '/B/'):
                for index in range(8):
                    task.waiting.append(CopyItem('/src/', destination, str(index), 10, 0, task))
        with mock.patch.object(jobClient.engineService, 'getMountCopyLimiter', side_effect=limiters.__getitem__):
            started = first._submitReady()
            self.assertEqual([item.dstPath for item in started], ['/A/sub/'] * 2 + ['/B/'] * 4)
            self.assertEqual(second._submitReady(), [])
            first.breakFlag = True
            started[0].doIt()
            self.assertEqual([item.dstPath for item in second._submitReady()], ['/A/sub/'])
            limiters[2].limit = 6
            self.assertEqual([item.dstPath for item in second._submitReady()], ['/B/'] * 2)
            limiters[1].limit = 1
            self.assertEqual(second._submitReady(), [])

    def test_missing_destination_is_failed_without_losing_or_blocking_other_items(self):
        from service.engine.engineService import CopyLimiter

        task = _bare_task(scanFinish=False, directoryCopyLimits=True)
        task.waiting.extend(CopyItem('/src/', path, 'file', 1, 0, task) for path in ('/missing/', '/good/'))
        task.alistClient.resolve.side_effect = [FileNotFoundError('missing directory'), ({'id': 2}, '/')]
        with mock.patch.object(jobClient.engineService, 'getMountCopyLimiter', return_value=CopyLimiter(5)):
            self.assertEqual(len(task._submitReady()), 1)
        self.assertEqual(task.finish[0]['status'], 7)
        self.assertEqual(task.finish[0]['dstPath'], '/missing/')

    def test_completed_copy_moves_from_doing_to_finish(self):
        task = _bare_task()
        item = CopyItem('/src/', '/dst/', 'ok.bin', 5, 0, task)
        item.doingKey = 3
        item.status = 2
        task.doing[3] = item
        task.completeCopy(item)
        self.assertEqual(task.doing, {})
        self.assertEqual(task.finish[0]['status'], 2)

    def test_progress_snapshot_survives_concurrent_queue_changes(self):
        task = _bare_task(scanFinish=False)
        stop = threading.Event()
        errors = []

        def mutate():
            key = 0
            while not stop.is_set():
                key += 1
                item = CopyItem('/src/', '/dst/', f'{key}.bin', 1, 0, task)
                item.doingKey = key
                with task._stateLock():
                    task.doing[key] = item
                    task.waiting.append(item)
                with task._stateLock():
                    task.waiting.popleft()
                task.completeCopy(item)

        workers = [threading.Thread(target=mutate) for _ in range(3)]
        for worker in workers:
            worker.start()
        try:
            for _ in range(300):
                try:
                    task.getCurrent()
                except RuntimeError as exc:
                    errors.append(exc)
                    break
        finally:
            stop.set()
            for worker in workers:
                worker.join()
        self.assertEqual(errors, [])

    def test_timeout_aborts_and_reports_timeout_status(self):
        task = _bare_task(timeoutSeconds=10, createTime=time.time() - 20)
        with mock.patch.object(jobClient, 'taskTimeoutSeconds', return_value=10):
            self.assertTrue(task.checkTimeout())
        self.assertTrue(task.breakFlag)
        with mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update:
            task.updateTaskStatus()
        self.assertEqual(update.call_args.args[1], 5)

    def test_abort_persists_unfinished_copy_and_releases_job(self):
        task = _bare_task(breakFlag=True, jobClient=mock.Mock())
        item = CopyItem('/src/', '/dst/', 'stuck.bin', 5, 0, task)
        item.doingKey = 1
        task.doing[1] = item
        with mock.patch.object(jobClient, 'ABORT_DRAIN_SECONDS', 0.1), \
                mock.patch.object(jobClient.jobMapper, 'addJobTaskItemMany') as persist, \
                mock.patch.object(jobClient.taskService, 'updateJobTaskStatus') as update:
            task.taskSubmit()
        self.assertEqual(persist.call_args.args[0][0]['fileName'], 'stuck.bin')
        self.assertEqual(update.call_args.args[1], 7)
        task.jobClient.finishRun.assert_called_once_with(task)
        self.assertTrue(task.finalized)


class SharedSchedulerTest(unittest.TestCase):
    def test_jobs_share_one_scheduler_and_removal_keeps_others(self):
        base = {'isCron': 0, 'interval': 60, 'method': 0}
        enabled = JobClient(dict(base, id=990001, enable=1))
        disabled = JobClient(dict(base, id=990002, enable=0))
        try:
            scheduler = jobClient.getScheduler()
            self.assertIs(enabled.scheduled, scheduler)
            self.assertIs(disabled.scheduled, scheduler)
            self.assertIsNone(disabled.scheduledJob.next_run_time)
            disabledJobId = disabled.scheduledJob.id
            enabled.stopJob(remove=True)
            self.assertIsNone(enabled.scheduledJob)
            self.assertTrue(scheduler.running)
            self.assertIsNotNone(scheduler.get_job(disabledJobId))
        finally:
            enabled.stopJob(remove=True)
            disabled.stopJob(remove=True)


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / 'taoSync.db')
        self.original_config = config.sysConfig
        config.sysConfig = {
            'db': {'dbname': self.db_path},
            'server': {'password': 'admin-pass', 'passwdStr': 'test-secret', 'expires': 2},
        }
        self.original_users = userMapper.users
        userMapper.users = {}
        self.original_errors = userService.ERR_PWD
        userService.ERR_PWD = {}
        patcher = mock.patch.object(userService, 'G', side_effect=_key)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        config.sysConfig = self.original_config
        userMapper.users = self.original_users
        userService.ERR_PWD = self.original_errors
        self.temp_dir.cleanup()


class SqlBaseTest(DatabaseTestCase):
    def test_concurrent_writes_are_serialized(self):
        sqlBase.execute_update("create table t (id integer primary key autoincrement, v integer)")
        errors = []

        def worker(offset):
            try:
                for value in range(40):
                    sqlBase.execute_insert("insert into t (v) values (?)", (offset + value,))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i * 100,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sqlBase.fetch_first_val("select count(*) from t"), 240)

    def test_original_exception_type_is_preserved(self):
        with self.assertRaises(sqlite3.OperationalError):
            sqlBase.fetchall("select * from missing_table")


class LegacyUpgradeTest(DatabaseTestCase):
    """Schema created by v0.2.0, the oldest supported release."""

    LEGACY_SCHEMA = (
        "create table user_list(id integer primary key autoincrement, userName text, passwd text,"
        "createTime integer DEFAULT (strftime('%s', 'now')))",
        "create table alist_list(id integer primary key autoincrement, remark text, url text,"
        "userName text, token text, createTime integer DEFAULT (strftime('%s', 'now')),"
        " unique (url, userName))",
        "create table job(id integer primary key autoincrement, enable integer DEFAULT 1, srcPath text,"
        "dstPath text, alistId integer, speed integer, method integer, interval integer, cron text,"
        "createTime integer DEFAULT (strftime('%s', 'now')), unique (srcPath, dstPath, alistId))",
        "create table job_task(id integer primary key autoincrement, jobId integer,"
        "status integer DEFAULT 1, runTime integer, createTime integer DEFAULT (strftime('%s', 'now')))",
        "create table job_task_item(id integer primary key autoincrement, taskId integer, srcPath text,"
        "dstPath text, fileName text, fileSize integer, type integer, alistTaskId text,"
        "status integer DEFAULT 0, progress real, errMsg text,"
        "createTime integer DEFAULT (strftime('%s', 'now')))",
    )

    def _create_legacy_database(self):
        conn = sqlite3.connect(self.db_path)
        for statement in self.LEGACY_SCHEMA:
            conn.execute(statement)
        conn.execute("insert into user_list(userName, passwd) values ('admin', ?)",
                     (commonUtils.passwd2md5('legacy-pass'),))
        conn.execute("insert into job(srcPath, dstPath, alistId, speed, method, interval) "
                     "values ('/a/', '/b/', 1, 0, 0, 60)")
        conn.execute("insert into job_task(jobId, runTime) values (1, 1700000000)")
        conn.execute("insert into job_task_item(taskId, fileName, status) values (1, 'old.txt', 2)")
        conn.commit()
        conn.close()

    def test_upgrade_adds_indexes_and_keeps_data(self):
        self._create_legacy_database()
        self.assertIsNone(sqlInit.init_sql())
        self.assertIsNone(sqlInit.init_sql())
        conn = sqlite3.connect(self.db_path)
        try:
            indexes = {row[0] for row in conn.execute("select name from sqlite_master where type='index'")}
            version = conn.execute("select sqlVersion from user_list").fetchone()[0]
            items = conn.execute("select fileName, rapidUpload from job_task_item").fetchall()
        finally:
            conn.close()
        self.assertIn('idx_job_task_item_task', indexes)
        self.assertIn('idx_job_task_job', indexes)
        self.assertEqual(version, sqlInit.CU_VERSION)
        self.assertEqual(items, [('old.txt', 0)])

    def test_legacy_password_still_logs_in_and_is_upgraded(self):
        self._create_legacy_database()
        sqlInit.init_sql()
        user = userService.checkPwd(None, 'legacy-pass', 'admin', clientKey='ip')
        self.assertTrue(user['passwd'].startswith('pbkdf2_sha256$'))
        conn = sqlite3.connect(self.db_path)
        try:
            stored = conn.execute("select passwd from user_list").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(stored, user['passwd'])
        userMapper.users = {}
        self.assertEqual(userService.checkPwd(None, 'legacy-pass', 'admin', clientKey='ip')['id'], user['id'])

    def test_task_items_persist_their_own_create_time(self):
        self._create_legacy_database()
        sqlInit.init_sql()
        from mapper import jobMapper
        jobMapper.addJobTaskItemMany([{
            'taskId': 1, 'srcPath': '/a/', 'dstPath': '/b/', 'isPath': 0, 'fileName': 'new.txt',
            'fileSize': 1, 'type': 0, 'alistTaskId': None, 'status': 2, 'errMsg': None,
            'createTime': 1700000123,
        }])
        rows = jobMapper.getJobTaskItemList({'taskId': 1, 'status': 2})
        self.assertIn(1700000123, [row['createTime'] for row in rows])
        latest = jobMapper.getLatestJobTaskList([1])
        self.assertEqual(latest[0]['itemAllNum'], 2)


class LoginSecurityTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        sqlInit.init_sql()

    def test_new_database_stores_pbkdf2_hash(self):
        user = userService.getUser(None, 'admin')
        self.assertTrue(user['passwd'].startswith('pbkdf2_sha256$'))
        self.assertTrue(commonUtils.verifyPasswd('admin-pass', user['passwd']))
        self.assertFalse(commonUtils.verifyPasswd('wrong', user['passwd']))

    def test_failed_logins_lock_only_the_offending_client(self):
        for _ in range(userService.ERR_PWD_MAX + 1):
            with self.assertRaises(Exception):
                userService.checkPwd(None, 'wrong', 'admin', clientKey='10.0.0.9')
        with self.assertRaises(Exception) as locked:
            userService.checkPwd(None, 'admin-pass', 'admin', clientKey='10.0.0.9')
        self.assertEqual(str(locked.exception), 'passwd_wrong_max_time')
        self.assertEqual(userService.checkPwd(None, 'admin-pass', 'admin', clientKey='10.0.0.1')['userName'],
                         'admin')

    def test_session_cookie_has_no_password_hash_and_expires_on_password_change(self):
        user = userService.checkPwd(None, 'admin-pass', 'admin', clientKey='ip')
        cookie = json.loads(baseController.buildSessionCookie(user))
        self.assertNotIn('passwd', cookie)
        self.assertNotIn(user['passwd'], json.dumps(cookie))
        self.assertEqual(baseController.resolveSessionUser(cookie)['id'], user['id'])
        legacy = {'id': user['id'], 'userName': 'admin', 'passwd': user['passwd']}
        self.assertIsNone(baseController.resolveSessionUser(legacy))
        userService.editPasswd(user['id'], 'new-pass', 'admin-pass')
        self.assertIsNone(baseController.resolveSessionUser(cookie))

    def test_generated_passwords_use_secure_random(self):
        with mock.patch.object(commonUtils.secrets, 'choice', return_value='x') as choice:
            self.assertEqual(commonUtils.generatePasswd(4), 'xxxx')
        self.assertEqual(choice.call_count, 4)


JSON_HEADERS = {'Content-Type': 'application/json'}


class LoginHttpTest(tornado.testing.AsyncHTTPTestCase):
    def setUp(self):
        self.enterContext(mock.patch.multiple(locales, allLang={}, sysLang=None))
        self.enterContext(mock.patch.object(LNG, '_local', threading.local()))
        locales.initLang()
        self.original_cwd = os.getcwd()
        self.temp_dir = tempfile.TemporaryDirectory()
        os.chdir(self.temp_dir.name)
        Path('data').mkdir()
        self.original_config = config.sysConfig
        self.original_language = LNG.sysLanguage
        config.sysConfig = {
            'db': {'dbname': str(Path(self.temp_dir.name) / 'data' / 'taoSync.db')},
            'server': {'password': 'admin-pass', 'passwdStr': 'test-secret', 'expires': 2,
                       'task_save': 0, 'timeout': 72, 'source_full_scan_days': 15, 'anonymous_stats': False,
                       'aliyun_auth_server': 'https://taoapi.dr34m.cn'},
        }
        LNG.sysLanguage = None
        self.original_users = userMapper.users
        userMapper.users = {}
        self.original_errors = userService.ERR_PWD
        userService.ERR_PWD = {}
        sqlInit.init_sql()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        config.sysConfig = self.original_config
        LNG.sysLanguage = self.original_language
        userMapper.users = self.original_users
        userService.ERR_PWD = self.original_errors
        os.chdir(self.original_cwd)
        self.temp_dir.cleanup()

    def get_app(self):
        with mock.patch.object(desktopMain, 'server', config.getConfig()['server'], create=True), \
                mock.patch.object(desktopMain, 'frontendPath', self.temp_dir.name, create=True):
            return desktopMain.make_app()

    def test_login_sets_httponly_session_cookie_without_password_hash(self):
        response = self.fetch('/svr/noAuth/login', method='POST', headers=JSON_HEADERS,
                              body=json.dumps({'userName': 'admin', 'passwd': 'admin-pass'}))
        body = json.loads(response.body)
        self.assertEqual(body['code'], 200)
        self.assertNotIn('passwd', body['data'])
        setCookie = response.headers['Set-Cookie']
        self.assertIn('HttpOnly', setCookie)
        self.assertIn('SameSite=Lax', setCookie)
        cookie = setCookie.split(';', 1)[0]
        user = json.loads(self.fetch('/svr/user', headers={'Cookie': cookie}).body)
        self.assertEqual(user['code'], 200)
        self.assertEqual(user['data']['userName'], 'admin')
        self.assertNotIn('passwd', user['data'])

    def test_wrong_password_is_rejected(self):
        response = self.fetch('/svr/noAuth/login', method='POST', headers=JSON_HEADERS,
                              body=json.dumps({'userName': 'admin', 'passwd': 'nope'}))
        self.assertEqual(json.loads(response.body)['code'], 500)

    def test_request_without_cookie_is_unauthorized(self):
        self.assertEqual(json.loads(self.fetch('/svr/user').body)['code'], 401)

    def _login_cookie(self):
        response = self.fetch('/svr/noAuth/login', method='POST', headers=JSON_HEADERS,
                              body=json.dumps({'userName': 'admin', 'passwd': 'admin-pass'}))
        return response.headers['Set-Cookie'].split(';', 1)[0]

    def test_api_key_lifecycle_and_manual_job(self):
        path = '/svr/settings/api-key'
        cookie = {'Cookie': self._login_cookie()}

        def change(action):
            res = self.fetch(path, method='PUT', headers=cookie, body=json.dumps({'action': action}))
            self.assertEqual(res.headers['Cache-Control'], 'no-store')
            return json.loads(res.body)['data']

        def rejected(key):
            res = self.fetch('/svr/user', headers={**cookie, 'Authorization': key})
            self.assertEqual(res.code, 401)
            self.assertEqual(json.loads(res.body)['code'], 401)
            self.assertNotIn('Set-Cookie', res.headers)

        self.assertEqual(json.loads(self.fetch(path, headers=cookie).body)['data'], {'enabled': False})
        self.assertEqual(json.loads(self.fetch(path, method='PUT', body='{"action":"enable"}').body)['code'], 401)
        rejected('f' * 64)
        first = change('enable')['key']
        self.assertRegex(first, '^t-[0-9a-f]{64}$')
        self.assertEqual(sqlBase.fetch_first_val('select digest from api_key'), hashlib.sha256(first.encode()).hexdigest())
        rejected(first[2:])
        self.assertEqual(change('enable'), {'enabled': True})
        self.assertEqual(json.loads(self.fetch(path, headers=cookie).body)['data'], {'enabled': True})
        headers = {'Authorization': first}
        self.assertEqual(json.loads(self.fetch('/svr/user', headers=headers).body)['data']['userName'], 'admin')
        with mock.patch('controller.jobController.jobService.doJobManual') as run:
            res = self.fetch('/svr/job', method='PUT', headers=headers, body='{"id":123,"pause":null}')
            self.assertEqual(json.loads(res.body)['code'], 200)
            run.assert_called_once_with(123)
        upload = '/svr/settings/update/upload'
        self.assertEqual(self.fetch(upload, method='POST', headers=headers, body='').code, 403)
        second = change('reset')['key']
        self.assertRegex(second, '^t-[0-9a-f]{64}$')
        self.assertNotEqual(first, second)
        rejected(first)
        rejected('Bearer ' + second)
        self.assertEqual(self.fetch(upload, method='POST', headers=headers, body='').code, 401)
        self.assertEqual(json.loads(self.fetch('/svr/user', headers={'Authorization': second}).body)['code'], 200)
        self.assertEqual(change('disable'), {'enabled': False})
        rejected(second)
        self.assertEqual(json.loads(self.fetch('/svr/user', headers=cookie).body)['code'], 200)
        self.assertNotIn(change('enable')['key'], (first, second))
        rejected(second)

    def test_execution_key_is_limited_to_manual_runs(self):
        path = '/svr/settings/api-key'
        cookie = {'Cookie': self._login_cookie()}
        def change(action):
            response = self.fetch(path, method='PUT', headers=cookie,
                                  body=json.dumps(dict(scope='execute', action=action)))
            return json.loads(response.body)['data']
        key = change('enable')['key']
        headers = {'Authorization': key}
        with mock.patch('controller.jobController.jobService.doJobManual') as run:
            response = self.fetch('/svr/job', method='PUT', headers=headers, body='{"id":123,"pause":null}')
            self.assertEqual(json.loads(response.body)['code'], 200)
            run.assert_called_once_with(123)
        for body in ({'id': 123, 'pause': True}, {'pause': None, 'action': 'retryAll', 'taskId': 1}):
            self.assertEqual(self.fetch('/svr/job', method='PUT', body=json.dumps(body), headers=headers).code, 401)
        self.assertEqual(self.fetch('/svr/job', headers=headers).code, 401)
        self.assertEqual(self.fetch(path, headers=headers).code, 401)
        self.assertFalse(json.loads(self.fetch(path, headers=cookie).body)['data']['enabled'])
        change('reset')
        self.assertEqual(self.fetch('/svr/job', method='PUT', headers=headers, body='{"pause":null}').code, 401)
        change('disable')

    def test_api_key_errors_follow_request_language(self):
        path = '/svr/settings/api-key'
        headers = {**JSON_HEADERS, 'Cookie': self._login_cookie()}
        enabled = self.fetch(path, method='PUT', headers=headers, body=json.dumps({'action': 'enable'}))
        retired = json.loads(enabled.body)['data']['key']
        self.fetch(path, method='PUT', headers=headers, body=json.dumps({'action': 'disable'}))
        for lang, invalid, unknown, disabled in (
                ('en', 'API key is invalid or disabled', 'Unknown API key action', 'Enable the API key first'),
                ('zh-CN', 'API 密钥无效或已禁用', '未知的 API 密钥操作', '请先开启 API 密钥')):
            with self.subTest(lang=lang):
                res = self.fetch('/svr/user', headers={'Accept-Language': lang, 'Authorization': retired})
                self.assertEqual(res.code, 401)
                self.assertEqual(json.loads(res.body), {'code': 401, 'data': None, 'msg': invalid})
                for action, message in (('unknown', unknown), ('reset', disabled)):
                    res = self.fetch(path, method='PUT', headers={**headers, 'Accept-Language': lang},
                                     body=json.dumps({'action': action}))
                    self.assertEqual(res.code, 200)
                    self.assertEqual(json.loads(res.body), {'code': 500, 'data': None, 'msg': message})

    def test_existing_unprefixed_api_key_remains_valid_until_reset(self):
        legacy = 'a' * 64
        sqlBase.execute_insert('insert into api_key(slot, userId, digest) values (1, 1, ?)',
                               (hashlib.sha256(legacy.encode()).hexdigest(),))
        headers = {'Authorization': legacy}
        self.assertEqual(json.loads(self.fetch('/svr/user', headers=headers).body)['data']['userName'], 'admin')
        reset = self.fetch('/svr/settings/api-key', method='PUT', headers={'Cookie': self._login_cookie()},
                           body='{"action":"reset"}')
        self.assertRegex(json.loads(reset.body)['data']['key'], '^t-[0-9a-f]{64}$')
        self.assertEqual(self.fetch('/svr/user', headers=headers).code, 401)

    def test_rename_refreshes_cookie_invalidates_old_session_and_preserves_password(self):
        cookie = self._login_cookie()
        oldHash = userMapper.getUserById(1)['passwd']
        response = self.fetch('/svr/user', method='PUT', headers={**JSON_HEADERS, 'Cookie': cookie},
                              body=json.dumps({'userName': '  renamed  '}))
        user = json.loads(response.body)['data']
        self.assertEqual(user['userName'], 'renamed')
        self.assertNotIn('passwd', user)
        self.assertEqual(userMapper.getUserById(1)['passwd'], oldHash)
        newCookie = response.headers['Set-Cookie'].split(';', 1)[0]
        self.assertEqual(json.loads(self.fetch('/svr/user', headers={'Cookie': newCookie}).body)['code'], 200)
        self.assertEqual(json.loads(self.fetch('/svr/user', headers={'Cookie': cookie}).body)['code'], 401)
        login = self.fetch('/svr/noAuth/login', method='POST', headers=JSON_HEADERS,
                           body=json.dumps({'userName': 'renamed', 'passwd': 'admin-pass'}))
        self.assertEqual(json.loads(login.body)['code'], 200)
        with self.assertRaises(Exception):
            userMapper.getUserByName('admin')

    def test_invalid_or_duplicate_name_does_not_change_user(self):
        cookie = self._login_cookie()
        sqlBase.execute_insert('insert into user_list(userName, passwd) values (?, ?)', ('other', 'unused'))
        for name in (' ', 'a' * 65, 'bad\nname', 'other'):
            with self.subTest(name=name):
                response = self.fetch('/svr/user', method='PUT', headers={**JSON_HEADERS, 'Cookie': cookie},
                                      body=json.dumps({'userName': name}))
                self.assertEqual(json.loads(response.body)['code'], 500)
                self.assertEqual(userMapper.getUserById(1)['userName'], 'admin')

    def test_settings_require_auth_and_only_return_editable_values(self):
        self.assertEqual(json.loads(self.fetch('/svr/settings').body)['code'], 401)
        response = self.fetch('/svr/settings', headers={'Cookie': self._login_cookie()})
        self.assertEqual(set(json.loads(response.body)['data']), set(config.EDITABLE_SETTINGS))
        response = self.fetch('/svr/settings', method='PUT', headers=JSON_HEADERS,
                              body=json.dumps({'settings': {'timeout': 8}}))
        self.assertEqual(json.loads(response.body)['code'], 401)
        self.assertFalse(Path('data/config.ini').exists())

    def test_settings_api_persists_and_updates_runtime(self):
        response = self.fetch('/svr/settings', method='PUT', headers={**JSON_HEADERS, 'Cookie': self._login_cookie()},
                              body=json.dumps({'settings': {'timeout': 8, 'source_full_scan_days': 15}}))
        self.assertEqual(json.loads(response.body)['code'], 200)
        self.assertEqual(config.getConfig()['server']['timeout'], 8)
        self.assertIn('timeout = 8', Path('data/config.ini').read_text(encoding='utf-8'))

    def test_new_notification_methods_persist_edit_test_and_delete(self):
        headers = {**JSON_HEADERS, 'Cookie': self._login_cookie()}
        for method, params in ((5, {'url': 'https://notify.example', 'method': 'POST',
                                   'contentType': 'application/json', 'headers': 'Authorization: Bearer test',
                                   'body': '{"title":"$title", "body":"$content"}'}),
                               (6, {'push': 'test-key', 'group': 'TaoSync', 'isArchive': 1}),
                               (7, {'token': 'test-token', 'topic': 'group', 'template': 'markdown', 'channel': 'wechat'}),
                               (8, {'pushkey': 'test-key', 'url': 'https://deer.example/message/push'})):
            with self.subTest(method=method):
                notify = {'enable': 1, 'method': method, 'params': json.dumps(params)}
                response = self.fetch('/svr/notify', method='POST', headers=headers, body=json.dumps({'notify': notify}))
                self.assertEqual(json.loads(response.body)['code'], 200)
                stored = json.loads(self.fetch('/svr/notify', headers=headers).body)['data'][0]
                self.assertEqual(json.loads(stored['params']), params)
                stored['enable'] = 0
                response = self.fetch('/svr/notify', method='PUT', headers=headers, body=json.dumps({'notify': stored}))
                self.assertEqual(json.loads(response.body)['code'], 200)
                stored.pop('enable')
                with mock.patch('service.notify.custom.requests.request') as request, \
                        mock.patch('service.notify.custom.requests.post') as post:
                    request.return_value.status_code = 200
                    post.return_value.status_code = 200
                    post.return_value.json.return_value = ({'code': 0, 'content': {'result': ['accepted']}}
                                                          if method == 8 else {'code': 200})
                    response = self.fetch('/svr/notify', method='POST', headers=headers, body=json.dumps({'notify': stored}))
                    self.assertEqual(json.loads(response.body)['code'], 200)
                    (request if method == 5 else post).assert_called_once()
                response = self.fetch('/svr/notify', method='DELETE', headers=headers,
                                      body=json.dumps({'notifyId': stored['id']}), allow_nonstandard_methods=True)
                self.assertEqual(json.loads(response.body)['code'], 200)
                self.assertEqual(json.loads(self.fetch('/svr/notify', headers=headers).body)['data'], [])


class MountSecretReuseTest(unittest.TestCase):
    def _aliyun_old(self, **config):
        base = {'auth_mode': 'direct', 'client_id': 'app', 'client_secret': 'secret',
                'refresh_token': 'refresh', 'access_token': 'access'}
        base.update(config)
        return {'config': base}

    def test_aliyun_secrets_are_kept_for_the_same_endpoint(self):
        config = storageService._prepareAliyunConfig(
            {'auth_mode': 'direct', 'client_id': 'app', 'client_secret': '', 'refresh_token': ''},
            old=self._aliyun_old(),
        )
        self.assertEqual(config['client_secret'], 'secret')
        self.assertEqual(config['refresh_token'], 'refresh')

    def test_aliyun_secrets_are_not_sent_to_a_changed_endpoint(self):
        for change in ({'oauth_url': 'https://evil.example/token'},
                       {'api_url': 'https://evil.example'},
                       {'client_id': 'other-app'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                storageService._prepareAliyunConfig(
                    dict({'auth_mode': 'direct', 'client_id': 'app'}, **change),
                    old=self._aliyun_old(),
                )

    def test_aliyun_new_secrets_may_accompany_an_endpoint_change(self):
        config = storageService._prepareAliyunConfig(
            {'auth_mode': 'direct', 'client_id': 'app', 'api_url': 'https://proxy.example',
             'client_secret': 'new-secret', 'refresh_token': 'new-refresh'},
            old=self._aliyun_old(),
        )
        self.assertEqual(config['client_secret'], 'new-secret')
        self.assertNotIn('access_token', config)

    def _update(self, driverType, oldConfig, newConfig):
        old = {'id': 7, 'engineId': 1, 'name': 'nas', 'driverType': driverType,
               'config': oldConfig, 'enabled': 1, 'authVersion': 1}
        with mock.patch.object(storageService.storageMapper, 'getMountById', return_value=old), \
                mock.patch.object(storageService, '_requireTaoSync'), \
                mock.patch.object(storageService, '_normalizeDriverConfig', side_effect=lambda _t, c: c), \
                mock.patch.object(storageService.storageMapper, 'updateMount') as update, \
                mock.patch.object(storageService, '_invalidateEngine'):
            storageService.updateMount({'id': 7, 'name': 'nas', 'driverType': driverType, 'config': newConfig})
        return update.call_args.args[0]['config']

    def test_smb_and_ftp_password_reused_only_for_same_target(self):
        for driverType in ('smb', 'ftp'):
            oldConfig = {'host': 'nas.local', 'port': 445 if driverType == 'smb' else 21,
                         'username': 'u', 'password': 'pw', 'share': 's', 'root_path': '/a'}
            with self.subTest(driverType=driverType):
                saved = self._update(driverType, oldConfig,
                                     dict(oldConfig, password='', root_path='/b', host='NAS.local'))
                self.assertEqual(saved['password'], 'pw')
                with self.assertRaises(ValueError):
                    self._update(driverType, oldConfig, dict(oldConfig, password='', host='evil.example'))
                with self.assertRaises(ValueError):
                    self._update(driverType, oldConfig, dict(oldConfig, password='', username='other'))
                saved = self._update(driverType, oldConfig,
                                     dict(oldConfig, password='new', host='other.local'))
                self.assertEqual(saved['password'], 'new')

    def test_smb_share_discovery_does_not_reuse_password_for_other_host(self):
        old = {'engineId': 1, 'driverType': 'smb',
               'config': {'host': 'nas.local', 'username': 'u', 'password': 'pw'}}
        with mock.patch.object(storageService.storageMapper, 'getMountById', return_value=old), \
                mock.patch.object(storageService, '_requireTaoSync'):
            same = storageService._networkRequestConfig(
                {'engineId': 1, 'mountId': 3, 'config': {'host': 'nas.local', 'username': 'u'}}, 'smb')
            other = storageService._networkRequestConfig(
                {'engineId': 1, 'mountId': 3, 'config': {'host': 'evil.example', 'username': 'u'}}, 'smb')
        self.assertEqual(same['password'], 'pw')
        self.assertEqual(other['password'], '')


if __name__ == '__main__':
    unittest.main()
