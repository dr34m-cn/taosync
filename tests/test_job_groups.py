import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from apscheduler.schedulers.background import BackgroundScheduler

from common import LNG, locales
from common.sqlInit import init_sql
from mapper import jobGroupMapper, jobMapper
from service.syncJob import jobClient, jobGroups, jobService


class JobGroupDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / 'groups.db'
        self.config = {
            'db': {'dbname': str(self.database)},
            'server': {'password': 'test-password'},
        }
        self.enterContext(mock.patch('common.sqlBase.getConfig', return_value=self.config))
        self.enterContext(mock.patch('common.sqlInit.getConfig', return_value=self.config))
        self.enterContext(mock.patch.object(LNG, '_local', threading.local()))
        self.enterContext(mock.patch.object(LNG, 'language', return_value='zh_CN'))
        locales.initLang()
        init_sql()

        self.originalClients = jobService.jobClientList
        jobService.jobClientList = {}
        self.addCleanup(self._restoreClients)

        scheduler = BackgroundScheduler()
        scheduler.start(paused=True)
        self.addCleanup(scheduler.shutdown)
        self.enterContext(mock.patch.object(jobClient, 'getScheduler', return_value=scheduler))
        self.enterContext(
            mock.patch.object(jobService.storageService, 'getEngineById', return_value={'engineType': 'alist'})
        )

    def _restoreClients(self):
        jobService.jobClientList = self.originalClients

    def _jobPayload(self, idx, **overrides):
        data = {
            'enable': 1,
            'remark': f'Job {idx}',
            'srcPath': f'/src/{idx}/',
            'dstPath': f'/dst/{idx}/',
            'alistId': 1,
            'useCacheT': 1,
            'scanIntervalT': 1,
            'useCacheS': 0,
            'scanIntervalS': 0,
            'method': 0,
            'sourceMode': 0,
            'interval': 60,
            'isCron': 0,
            'year': None,
            'month': None,
            'day': None,
            'week': None,
            'day_of_week': None,
            'hour': None,
            'minute': None,
            'second': None,
            'start_date': None,
            'end_date': None,
            'exclude': None,
            'minFileSize': None,
            'maxFileSize': None,
            'groupId': None,
        }
        data.update(overrides)
        return data

    def _addJob(self, idx, **overrides):
        before = set(jobService.jobClientList)
        payload = self._jobPayload(idx, **overrides)
        jobService.addJobClient(payload)
        added = set(jobService.jobClientList) - before
        self.assertEqual(len(added), 1)
        return next(iter(added))

    def test_legacy_upgrade_adds_group_table_and_clears_dangling_references(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.executescript('''
                drop trigger if exists clean_job_group;
                drop index if exists idx_job_group;
                drop table if exists job_group;
                alter table job drop column groupId;
            ''')

        init_sql()
        init_sql()

        with closing(sqlite3.connect(self.database)) as conn:
            columns = {row[1] for row in conn.execute('pragma table_info(job)')}
            tables = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
            self.assertIn('groupId', columns)
            self.assertIn('job_group', tables)

        # Simulate a stale groupId left behind and verify init_sql cleans it.
        jobId = self._addJob(1)
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute('update job set groupId=999 where id=?', (jobId,))
        init_sql()
        self.assertIsNone(jobMapper.getJobById(jobId)['groupId'])

    def test_group_crud_validation_and_safe_delete(self):
        photos = jobGroups.create({'name': '  照片备份  '})
        docs = jobGroups.create({'name': '工作文档'})
        self.assertEqual(photos['name'], '照片备份')
        self.assertEqual(photos['jobCount'], 0)

        for bad in ('', '   ', None, 123, 'a' * 65, 'bad\nname', 'bad\x00name'):
            with self.assertRaises(ValueError):
                jobGroups.create({'name': bad})
        with self.assertRaises(ValueError):
            jobGroups.create({'name': '照片备份'})

        renamed = jobGroups.rename({'id': photos['id'], 'name': '家庭照片'})
        self.assertEqual(renamed['name'], '家庭照片')
        with self.assertRaises(ValueError):
            jobGroups.rename({'id': photos['id'], 'name': '工作文档'})
        with self.assertRaises(ValueError):
            jobGroups.rename({'id': 9999, 'name': '不存在'})

        job1 = self._addJob(1, groupId=photos['id'])
        job2 = self._addJob(2, groupId=docs['id'])
        job3 = self._addJob(3)

        overview = jobGroups.overview(includeJobs=True)
        self.assertEqual(overview['totalCount'], 3)
        self.assertEqual(overview['ungroupedCount'], 1)
        self.assertEqual([(g['name'], g['jobCount']) for g in overview['groups']], [('家庭照片', 1), ('工作文档', 1)])
        self.assertEqual(len(overview['jobs']), 3)

        # Deleting a group must NOT delete its jobs; it moves them to ungrouped and syncs memory.
        removed = jobGroups.remove({'id': photos['id']})
        self.assertEqual(removed, {'id': photos['id'], 'ungroupedJobs': 1})
        self.assertIsNone(jobMapper.getJobById(job1)['groupId'])
        self.assertIsNone(jobService.jobClientList[job1].job['groupId'])
        self.assertEqual(jobMapper.getJobById(job2)['groupId'], docs['id'])
        self.assertIsNone(jobMapper.getJobById(job3)['groupId'])
        with self.assertRaises(ValueError):
            jobGroups.remove({'id': photos['id']})

    def test_edit_group_only_preserves_source_snapshot(self):
        groupA = jobGroups.create({'name': 'A'})
        groupB = jobGroups.create({'name': 'B'})
        jobId = self._addJob(1, sourceMode=1, groupId=groupA['id'])
        jobMapper.replaceSourceSnapshot(
            jobId, [{'path': 'file.txt', 'isDir': 0, 'size': 12}]
        )

        saved = jobMapper.getJobById(jobId)
        jobService.editJobClient({**saved, 'groupId': groupB['id']})

        updated = jobMapper.getJobById(jobId)
        self.assertEqual(updated['groupId'], groupB['id'])
        snapshot = jobMapper.getSourceSnapshot(jobId)
        self.assertEqual(snapshot['meta']['entryCount'], 1)

        with self.assertRaises(ValueError):
            jobService.editJobClient({**updated, 'groupId': 99999})
        self.assertEqual(jobMapper.getJobById(jobId)['groupId'], groupB['id'])

    def test_assign_and_set_group_jobs_update_db_and_memory(self):
        groupA = jobGroups.create({'name': 'Group A'})
        groupB = jobGroups.create({'name': 'Group B'})
        job1 = self._addJob(1)
        job2 = self._addJob(2)
        job3 = self._addJob(3)

        jobGroups.assignJobs({'groupId': groupA['id'], 'jobIds': [job1, job2, job1]})
        self.assertEqual(jobMapper.getJobById(job1)['groupId'], groupA['id'])
        self.assertEqual(jobMapper.getJobById(job2)['groupId'], groupA['id'])
        self.assertEqual(jobService.jobClientList[job1].job['groupId'], groupA['id'])

        # setGroupJobs replaces membership of Group A without touching Group B.
        jobGroups.assignJobs({'groupId': groupB['id'], 'jobIds': [job3]})
        changed = jobGroups.setGroupJobs({'id': groupA['id'], 'jobIds': [job2]})
        self.assertEqual(changed['added'], [])
        self.assertEqual(changed['removed'], [job1])
        self.assertIsNone(jobMapper.getJobById(job1)['groupId'])
        self.assertIsNone(jobService.jobClientList[job1].job['groupId'])
        self.assertEqual(jobMapper.getJobById(job2)['groupId'], groupA['id'])
        self.assertEqual(jobMapper.getJobById(job3)['groupId'], groupB['id'])

        # Move job2 back to ungrouped.
        jobGroups.assignJobs({'groupId': None, 'jobIds': [job2]})
        self.assertIsNone(jobMapper.getJobById(job2)['groupId'])

        with self.assertRaises(ValueError):
            jobGroups.assignJobs({'groupId': groupA['id'], 'jobIds': [99999]})
        with self.assertRaises(ValueError):
            jobGroups.assignJobs({'groupId': 99999, 'jobIds': [job1]})
        with self.assertRaises(ValueError):
            jobGroups.assignJobs({'groupId': groupA['id'], 'jobIds': []})

    def test_get_job_list_filtering_pagination_and_enrichment(self):
        groupA = jobGroups.create({'name': 'Photos'})
        groupB = jobGroups.create({'name': 'Docs'})
        j1 = self._addJob(1, groupId=groupA['id'])
        j2 = self._addJob(2, groupId=groupA['id'])
        j3 = self._addJob(3, groupId=groupB['id'])
        j4 = self._addJob(4, groupId=None)

        allPage = jobService.getJobList({'pageSize': 10, 'pageNum': 1})
        self.assertEqual(allPage['count'], 4)
        byId = {row['id']: row for row in allPage['dataList']}
        self.assertEqual(byId[j1]['groupName'], 'Photos')
        self.assertEqual(byId[j3]['groupName'], 'Docs')
        self.assertIsNone(byId[j4]['groupName'])

        groupAPage = jobService.getJobList({'pageSize': 1, 'pageNum': 1, 'groupId': str(groupA['id'])})
        self.assertEqual(groupAPage['count'], 2)
        self.assertEqual(len(groupAPage['dataList']), 1)
        self.assertIn(groupAPage['dataList'][0]['id'], {j1, j2})

        ungroupedPage = jobService.getJobList({'pageSize': 10, 'pageNum': 1, 'groupId': 'ungrouped'})
        self.assertEqual(ungroupedPage['count'], 1)
        self.assertEqual([row['id'] for row in ungroupedPage['dataList']], [j4])

        with self.assertRaises(ValueError):
            jobService.getJobList({'pageSize': 10, 'pageNum': 1, 'groupId': 'invalid'})

    def test_batch_run_pause_continue_respect_group_scope(self):
        groupA = jobGroups.create({'name': 'Alpha'})
        groupB = jobGroups.create({'name': 'Beta'})
        jA = self._addJob(1, enable=1, groupId=groupA['id'])
        jB = self._addJob(2, enable=1, groupId=groupB['id'])
        jU = self._addJob(3, enable=1, groupId=None)

        # Run only Group A.
        triggered = []
        for jid in (jA, jB, jU):
            jobService.jobClientList[jid].doManual = lambda j=jid: triggered.append(j)
        jobService.doAllJobManual(groupA['id'])
        self.assertEqual(triggered, [jA])

        # Run only ungrouped.
        triggered.clear()
        jobService.doAllJobManual('ungrouped')
        self.assertEqual(triggered, [jU])

        # Pause only Group A -> Group B and ungrouped stay enabled.
        jobService.pauseAllJob(groupA['id'])
        self.assertEqual(jobMapper.getJobById(jA)['enable'], 0)
        self.assertEqual(jobMapper.getJobById(jB)['enable'], 1)
        self.assertEqual(jobMapper.getJobById(jU)['enable'], 1)

        # Pause ungrouped, then enable only Group A.
        jobService.pauseAllJob('ungrouped')
        self.assertEqual(jobMapper.getJobById(jU)['enable'], 0)
        jobService.continueAllJob(groupA['id'])
        self.assertEqual(jobMapper.getJobById(jA)['enable'], 1)
        self.assertEqual(jobMapper.getJobById(jU)['enable'], 0)

    def test_locale_keys_exist_in_zh_and_en(self):
        for key in (
            'job_group_invalid_name',
            'job_group_name_exists',
            'job_group_not_found',
            'job_group_invalid',
            'job_group_invalid_action',
            'job_group_invalid_jobs',
            'job_group_job_missing',
        ):
            self.assertNotEqual(locales.t(key, 'zh_CN'), key)
            self.assertNotEqual(locales.t(key, 'en'), key)

    def test_clean_job_input_normalizes_and_validates_group_id(self):
        job = self._jobPayload(1, groupId='5')
        jobService.cleanJobInput(job)
        self.assertEqual(job['groupId'], 5)

        jobEmpty = self._jobPayload(2, groupId='')
        jobService.cleanJobInput(jobEmpty)
        self.assertIsNone(jobEmpty['groupId'])

        for bad in (0, -2, 'abc', True, 1.5):
            with self.assertRaises(ValueError):
                jobService.cleanJobInput(self._jobPayload(3, groupId=bad))

    def test_execution_api_key_cannot_pass_group_id(self):
        from controller.jobController import Job

        handler = Job.__new__(Job)
        handler.request = SimpleNamespace(
            headers={'Authorization': 'tx-test-key'},
            method='PUT',
            body=b'{"pause": null, "groupId": 1}',
            arguments={},
        )
        with mock.patch('controller.jobController.apiKey.resolveUser', return_value={'id': 1}) as resolve:
            self.assertIsNone(handler.authenticated_user())
            resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
