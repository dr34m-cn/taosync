import base64
import hashlib
import threading
import unittest
from unittest.mock import Mock, patch

from service.engine.taosyncClient import TaoSyncClient
from service.storage.drivers.aliyun import AliyunAPIError, AliyunDriveDriver
from service.storage.drivers.base import StorageDriver
from service.storage.drivers.crypt import CryptDriver
from service.storage.drivers.scanState import ScanState
from service.syncJob.jobClient import JobTask


class Source(StorageDriver):
    def file_metadata(self, path):
        return {'size': 3}

    def download(self, path, target, progress=None, cancel=None):
        target.write(b'abc')


class ScannedUploadTests(unittest.TestCase):
    def test_comparable_hash_must_be_explicitly_identified_by_aliyun(self):
        raw = dict(name='sample', type='file', file_id='file', size=3, content_hash='A' * 40)
        for algorithm in (None, 'md5', 'sha1'):
            with self.subTest(algorithm=algorithm):
                item = dict(raw, content_hash_name=algorithm)
                self.entries['root'] = [item]
                for detail in (self.client.fileListDetailApi('/D/', useCache=0)['sample'],
                               self.client.fileDetail('/D/', 'sample')):
                    expected = {'sha1': 'a' * 40} if algorithm == 'sha1' else {}
                    self.assertEqual(detail.get('contentHashes', {}), expected)

    def setUp(self):
        self.driver = AliyunDriveDriver({
            'client_id': 'client', 'client_secret': 'secret',
            'refresh_token': 'refresh', 'drive_id': 'drive',
        })
        self.addCleanup(self.driver.session.close)
        self.folder = {'name': 'folder', 'file_id': 'parent', 'type': 'folder'}
        self.entries = {'root': [self.folder], 'parent': []}
        self.pending = {}
        self.api_lock = threading.Lock()
        self.driver._request = Mock(side_effect=self.request)
        self.driver.session.put = Mock(side_effect=self.put)
        rows = [dict(id=1, name='S', driverType='local', config={}),
                dict(id=2, name='D', driverType='aliyun', config={})]
        with patch('service.engine.taosyncClient.storageMapper.getMountList', return_value=rows), \
                patch('service.engine.taosyncClient.createDriver', side_effect=[Source(), self.driver]):
            self.base = TaoSyncClient(1)
        self.client = self.base.forSync()

    def request(self, endpoint, data):
        with self.api_lock:
            if endpoint.endswith('/list'):
                if data['parent_file_id'] not in self.entries:
                    raise AliyunAPIError('directory removed', 'NotFound.ParentFile')
                return {'items': list(self.entries[data['parent_file_id']])}
            if endpoint.endswith('/search'):
                parent, name = data['query'].split("'")[1::2]
                return {'items': [item for item in self.entries[parent] if item['name'] == name]}
            if endpoint.endswith('/create'):
                parent = data['parent_file_id']
                if parent not in self.entries:
                    raise AliyunAPIError('parent missing', 'NotFound.ParentFile')
                matches = [item for item in self.entries[parent] if item['name'] == data['name']]
                if data['check_name_mode'] == 'refuse' and matches:
                    return dict(matches[0], exist=True)
                item = {'file_id': 'new-' + data['name'], 'name': data['name'],
                        'type': data['type'], 'size': data.get('size', 0)}
                if data['type'] == 'folder':
                    self.entries[parent].append(item)
                    self.entries[item['file_id']] = []
                    return item
                self.pending[item['file_id']] = (parent, item)
                return dict(item, upload_id='upload', part_info_list=[
                    {'part_number': 1, 'upload_url': 'https://example.test/part'}])
            if endpoint.endswith('/complete'):
                parent, item = self.pending.pop(data['file_id'])
                self.entries[parent].append(item)
                return item
            if endpoint.endswith('/trash') or endpoint.endswith('/delete'):
                for entries in self.entries.values():
                    entries[:] = [item for item in entries if item['file_id'] != data['file_id']]
                return {}
            raise AssertionError(endpoint)

    def put(self, url, data, **kwargs):
        self.assertEqual(data.read(), b'abc')
        return Mock(status_code=200)

    def scan(self):
        self.client.fileListApi('/D/folder')
        self.driver._request.reset_mock()

    def upload(self, name='a', directory='/D/folder'):
        task_id = self.client.copyFile('/S', directory, name)
        self.client.waitTask(task_id, 5)
        info = self.client.taskInfo(task_id)
        self.assertEqual(info['state'], 2, info['error'])
        return task_id

    def endpoints(self):
        return [call.args[0].rsplit('/', 1)[-1] for call in self.driver._request.call_args_list]

    def scan_task(self, method=0):
        vm = Mock(job={'alistId': 1, 'method': method, 'useCacheS': 0, 'scanIntervalS': 0})
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0):
            return JobTask(1, vm)

    def listed_ids(self):
        return [call.args[1]['parent_file_id'] for call in self.driver._request.call_args_list]

    def test_recursive_scan_lists_each_folder_once_and_keeps_verification_fresh(self):
        self.entries['parent'] = [dict(name='deep', type='folder', file_id='child')]
        self.entries['child'] = [dict(name='a', type='file', file_id='file', size=3)]
        task = self.scan_task()
        self.assertTrue(task.scanSourceTree('/D/', None, '/D/'))
        self.assertEqual(self.listed_ids(), ['root', 'parent', 'child'])
        self.assertEqual(task.sourceSnapshot['folder/deep/a']['size'], 3)

        task.listDir('/D/', True, None, '/D/')  # Offer a new, unconsumed hint for verification.
        self.entries['root'] = [dict(self.folder, file_id='replacement')]
        self.entries['replacement'] = []  # The old ID still exists elsewhere.
        self.driver._request.reset_mock()
        self.assertEqual(task.readDirectory('/D/folder/')[0], {})
        self.assertEqual(self.listed_ids(), ['root', 'replacement'])

    def test_paginated_parent_supplies_child_id_from_its_last_page(self):
        def request(endpoint, data):
            if data['parent_file_id'] == 'root' and not data['marker']:
                return {'items': [dict(name='a', type='file', file_id='file')], 'next_marker': 'page2'}
            return self.request(endpoint, data)

        self.driver._request.side_effect = request
        task = self.scan_task()
        self.assertTrue(task.scanSourceTree('/D/', None, '/D/'))
        self.assertEqual(self.listed_ids(), ['root', 'root', 'parent'])

    def test_stale_scan_id_re_resolves_path_once_and_records_replacement(self):
        task = self.scan_task()
        task.listDir('/D/', True, None, '/D/')
        self.entries['root'] = [dict(self.folder, file_id='replacement')]
        self.entries['replacement'] = [dict(name='new', type='file', file_id='new', size=1)]
        del self.entries['parent']
        self.driver._request.reset_mock()
        self.assertEqual(task.listDir('/D/folder/', True, None, '/D/'), {'new': 1})
        self.assertEqual(self.listed_ids(), ['parent', 'root', 'replacement'])
        self.assertEqual(task.alistClient.scan_states[2].get('/folder')[0]['file_id'], 'replacement')

    def test_scan_id_does_not_retry_rate_limit_as_missing_directory(self):
        task = self.scan_task()
        task.listDir('/D/', True, None, '/D/')
        self.driver._request.reset_mock()
        self.driver._request.side_effect = AliyunAPIError('rate limited', 'TooManyRequests')
        with self.assertRaisesRegex(AliyunAPIError, 'rate limited'):
            task.listDir('/D/folder/', True, None, '/D/', recordError=False)
        self.assertEqual(self.listed_ids(), ['parent'])

    def test_mirror_planning_observes_replacement_even_if_the_old_id_is_readable(self):
        task = self.scan_task(method=1)
        task.listDir('/D/', True, None, '/D/')
        self.entries['root'] = [dict(self.folder, file_id='replacement')]
        self.entries['replacement'] = [dict(name='keep', type='file', file_id='keep', size=1)]
        self.driver._request.reset_mock()
        self.assertEqual(task.listDir('/D/folder/', True, None, '/D/'), {'keep': 1})
        self.assertEqual(self.listed_ids(), ['root', 'replacement'])

    def test_scan_hint_cannot_direct_an_upload_into_a_moved_folder(self):
        task = self.scan_task()
        task.listDir('/D/', True, None, '/D/')
        self.entries['root'] = [dict(self.folder, name='moved'), dict(self.folder, file_id='replacement')]
        self.entries['replacement'] = []
        task.listDir('/D/folder/', True, None, '/D/')
        self.client = task.alistClient
        self.upload()
        self.assertEqual(self.entries['parent'], [])
        self.assertEqual([item['name'] for item in self.entries['replacement']], ['a'])

    def test_missing_scan_folder_is_not_recorded_as_empty(self):
        task = self.scan_task()
        task.listDir('/D/', True, None, '/D/')
        self.entries['root'] = []
        del self.entries['parent']
        with self.assertRaises(FileNotFoundError):
            task.listDir('/D/folder/', True, None, '/D/', recordError=False)
        self.assertTrue(task.sourceScanFailed)
        self.assertIsNone(task.alistClient.scan_states[2].get('/folder'))

    def test_ambiguous_invalidated_and_other_run_ids_are_not_used(self):
        for case in ('ambiguous', 'invalidated', 'new_run'):
            with self.subTest(case=case):
                self.entries['root'] = [self.folder]
                if case == 'ambiguous':
                    self.entries['root'].append(dict(self.folder, file_id='older'))
                task = self.scan_task()
                task.listDir('/D/', True, None, '/D/')
                if case == 'invalidated':
                    task.alistClient.scan_states[2].invalidate('/folder')
                elif case == 'new_run':
                    task = self.scan_task()
                self.entries['root'] = [dict(self.folder, file_id='replacement')]
                self.entries['replacement'] = []
                self.driver._request.reset_mock()
                task.listDir('/D/folder/', True, None, '/D/')
                self.assertEqual(self.listed_ids(), ['root', 'replacement'])

    def test_scan_reaches_copy_thread_and_new_files_need_only_create_complete(self):
        self.scan()
        task_id = self.upload()
        self.assertEqual(self.endpoints(), ['create', 'complete'])
        self.assertEqual(self.base.taskInfo(task_id)['state'], 2)
        self.assertIs(self.base.taskInfo(task_id)['rapidUpload'], False)
        state = self.client.scan_states[2].get('/folder')
        self.assertEqual(state[1][0]['file_id'], 'new-a')
        self.assertIsNone(self.driver.scan_state.get())

    def test_encrypted_batch_shares_one_listing_and_refuses_unseen_cloud_object(self):
        view = CryptDriver(self.driver, '/folder', 'test passphrase', False)
        self.client.mounts['C'] = dict(id=3, name='C', driverType='crypt',
                                       config={'target_mount_id': 2, 'target_path': '/folder'}, driver=view)
        def accept_part(url, data, **kwargs):
            self.assertEqual(len(data.read()), int(kwargs['headers']['Content-Length']))
            return Mock(status_code=200)
        self.driver.session.put.side_effect = accept_part
        for index in range(24):
            self.upload(name='long-' + str(index) + 'x' * 145, directory='/C')
        endpoints = self.endpoints()
        # Once to resolve /folder, once to load its contents. Each long name
        # needs exactly two new cloud objects (mapping and ciphertext).
        self.assertEqual(endpoints.count('list'), 2)
        self.assertEqual(endpoints.count('search'), 0)
        self.assertEqual((endpoints.count('create'), endpoints.count('complete')), (48, 48))
        physical, _ = view.cipher.storage_name('external')
        self.entries['parent'].append({'name': physical, 'file_id': 'outside', 'type': 'file', 'size': 5})
        self.driver._request.reset_mock()
        self.driver.session.put.reset_mock()
        task = self.client.copyFile('/S', '/C', 'external')
        self.client.waitTask(task, 5)
        for lang, fragment in [('en', 'already exists'), ('zh_CN', '同名')]:
            with patch('service.storage.localAccess.get_context_lang', return_value=lang):
                info = self.client.taskInfo(task)
                self.assertEqual(info['state'], 7)
                self.assertEqual(info['localError'], ('crypt_name_conflict',))
                self.assertIn(fragment, info['error'])
        self.assertEqual(self.endpoints(), ['create'])
        self.driver.session.put.assert_not_called()
        self.assertEqual(self.entries['parent'][-1]['file_id'], 'outside')
        self.assertIsNone(self.client.scan_states[2].get('/folder'))

    def test_parallel_copies_share_scan_but_keep_all_completed_entries(self):
        self.scan()
        tasks = [self.client.copyFile('/S', '/D/folder', str(index)) for index in range(8)]
        for task in tasks:
            self.client.waitTask(task, 5)
            self.assertEqual(self.client.taskInfo(task)['state'], 2)
        self.assertEqual(len(self.endpoints()), 16)
        self.assertEqual(set(self.endpoints()), {'create', 'complete'})
        self.assertEqual(len(self.client.scan_states[2].get('/folder')[1]), 8)

    def test_new_run_has_no_scan_state_from_previous_run(self):
        self.scan()
        other = self.base.forSync()
        self.assertIsNone(other.scan_states[2].get('/folder'))
        self.assertIs(other.listings, self.base.listings)

    def test_job_queue_uses_the_same_scoped_client_as_scanning(self):
        vm = Mock(job={'alistId': 1, 'method': 0})
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0), \
                patch('service.syncJob.jobClient.jobMapper.sourceSnapshotIdentity', return_value={}):
            task = JobTask(1, vm)
        self.assertIsNot(task.alistClient, self.base)
        task.alistClient.fileListApi('/D/folder')
        task.copyFile('/S', '/D/folder', 'a', 3)
        self.assertIs(task.waiting[0].alistClient, task.alistClient)
        self.assertIsNotNone(task.waiting[0].alistClient.scan_states[2].get('/folder'))

    def test_successful_copy_patches_shared_listing_without_exposing_cloud_ids(self):
        self.base.fileListApi('/D/folder')
        self.scan()
        self.upload()
        self.driver._request.reset_mock()
        self.assertEqual(self.base.fileListApi('/D/folder', useCache=1), {'a': 3})
        self.driver._request.assert_not_called()

    def test_new_directory_immediately_supports_query_free_upload(self):
        self.client.fileListApi('/D')
        self.client.mkdir('/D/newdir')
        self.driver._request.reset_mock()
        self.upload(directory='/D/newdir')
        self.assertEqual(self.endpoints(), ['create', 'complete'])

    def test_conflicting_folder_after_scan_is_not_uploaded_or_deleted(self):
        self.scan()
        self.entries['parent'].append({'name': 'a', 'file_id': 'external-folder', 'type': 'folder'})
        task = self.client.copyFile('/S', '/D/folder', 'a')
        self.client.waitTask(task, 5)
        self.assertEqual(self.client.taskInfo(task)['state'], 7)
        self.driver.session.put.assert_not_called()
        self.assertNotIn('delete', self.endpoints())
        self.assertNotIn('trash', self.endpoints())
        self.assertIsNone(self.client.scan_states[2].get('/folder'))

    def test_stale_parent_refreshes_before_reading_source(self):
        self.scan()
        self.entries['replacement'] = self.entries.pop('parent')
        self.entries['root'] = [dict(self.folder, file_id='replacement')]
        self.upload()
        creates = [call.args[1] for call in self.driver._request.call_args_list if call.args[0].endswith('/create')]
        self.assertEqual([item['parent_file_id'] for item in creates], ['parent', 'replacement'])
        self.driver.session.put.assert_called_once()

    def test_stale_parent_still_refreshes_above_threshold_when_rapid_upload_is_off(self):
        self.driver.rapid_upload = False
        self.driver.rapid_upload_min_bytes = 0
        self.scan()
        self.entries['replacement'] = self.entries.pop('parent')
        self.entries['root'] = [dict(self.folder, file_id='replacement')]
        self.upload()
        creates = [call.args[1] for call in self.driver._request.call_args_list if call.args[0].endswith('/create')]
        self.assertEqual([item['parent_file_id'] for item in creates], ['parent', 'replacement'])
        self.driver.session.put.assert_called_once()

    def test_overwrite_keeps_old_file_until_complete_and_checks_conflicts(self):
        old = {'name': 'a', 'file_id': 'old', 'type': 'file', 'size': 1}
        self.entries['parent'].append(old)
        self.scan()
        original = self.put

        def put(*args, **kwargs):
            self.assertIn(old, self.entries['parent'])
            return original(*args, **kwargs)

        self.driver.session.put.side_effect = put
        self.upload()
        self.assertEqual(self.endpoints(), ['create', 'complete', 'search', 'trash'])
        self.assertEqual([item['file_id'] for item in self.entries['parent']], ['new-a'])

    def test_failed_complete_preserves_old_file_and_invalidates_scan(self):
        old = {'name': 'a', 'file_id': 'old', 'type': 'file', 'size': 1}
        self.entries['parent'].append(old)
        self.scan()

        def request(endpoint, data):
            if endpoint.endswith('/complete'):
                raise AliyunAPIError('complete failed', 'Error')
            return self.request(endpoint, data)

        self.driver._request.side_effect = request
        task = self.client.copyFile('/S', '/D/folder', 'a')
        self.client.waitTask(task, 5)
        self.assertEqual(self.client.taskInfo(task)['state'], 7)
        self.assertIn(old, self.entries['parent'])
        self.assertIsNone(self.client.scan_states[2].get('/folder'))

    def test_rapid_commit_updates_scan_without_complete_or_duplicate_query(self):
        self.scan()
        self.driver.rapid_upload_min_bytes = 0
        source = Source()
        source.supports_random_read = True
        source.file_metadata = Mock(return_value={'size': 3, 'sha1': 'A' * 40})
        source.read_range = Mock(return_value=b'abc')
        self.client.mounts['S'] = dict(self.client.mounts['S'], driver=source)
        self.driver._request.side_effect = lambda endpoint, data: {
            'file_id': 'rapid-a', 'rapid_upload': True}
        # A poll between driver commit and engine success must not see ordinary transferred bytes.
        def check_before_finish(*_):
            self.assertEqual(self.client.copyTaskUnDone()[0]['progress'], 0)

        with patch.object(self.client, '_rememberHash', side_effect=check_before_finish):
            task_id = self.upload()
        self.assertIs(self.client.taskInfo(task_id)['rapidUpload'], True)
        self.assertEqual(self.endpoints(), ['create'])
        self.driver.session.put.assert_not_called()
        self.assertEqual(self.client.scan_states[2].lookup('/folder', 'a')[1][0]['file_id'], 'rapid-a')

    def test_delete_updates_scan_for_subsequent_new_upload(self):
        self.entries['parent'].append({'name': 'a', 'file_id': 'old', 'type': 'file'})
        self.scan()
        self.client.deleteFile('/D/folder', ['a'])
        self.driver._request.reset_mock()
        self.upload()
        self.assertEqual(self.endpoints(), ['create', 'complete'])

    def test_source_only_run_loads_directory_once_for_following_uploads(self):
        self.upload()
        self.driver._request.reset_mock()
        self.upload('b')
        self.assertEqual(self.endpoints(), ['create', 'complete'])


class ScanStateTests(unittest.TestCase):
    def test_late_listing_cannot_erase_concurrent_completed_upload(self):
        state = ScanState()
        parent = {'file_id': 'parent'}
        state.record('/folder', parent, [])
        revision = state.revision
        state.put('/folder/new', {'file_id': 'new', 'type': 'file'})
        state.record('/folder', parent, [], revision)
        self.assertEqual(state.get('/folder')[1][0]['file_id'], 'new')

    def test_deleting_directory_invalidates_descendant_records(self):
        state = ScanState()
        state.record('/folder', {'file_id': 'parent'}, [])
        state.record('/folder/child', {'file_id': 'child'}, [])
        state.remove('/folder')
        self.assertIsNone(state.get('/folder/child'))


class _FakeAliyunCloud:
    """In-memory multi-drive Aliyun OpenAPI simulator with proof verification."""

    def __init__(self):
        self.lock = threading.Lock()
        self.drives = {}
        self.payloads = {}
        self.pending = {}
        self.rapid_hits = set()
        self.seq = 0
        self.expired_urls = set()

    def init_drive(self, drive_id):
        self.drives[drive_id] = {'root': []}

    def add_folder(self, drive_id, parent_id, name, file_id=None):
        file_id = file_id or self._next_id('folder')
        item = {'file_id': file_id, 'name': name, 'type': 'folder', 'updated_at': '2026-01-01T00:00:00Z'}
        self.drives[drive_id][parent_id].append(item)
        self.drives[drive_id][file_id] = []
        return item

    def add_file(self, drive_id, parent_id, name, content, file_id=None, updated_at='2026-01-01T00:00:00Z'):
        file_id = file_id or self._next_id('file')
        sha1 = hashlib.sha1(content).hexdigest().upper()
        item = {
            'file_id': file_id,
            'name': name,
            'type': 'file',
            'size': len(content),
            'content_hash': sha1,
            'content_hash_name': 'sha1',
            'updated_at': updated_at,
        }
        self.drives[drive_id][parent_id].append(item)
        self.payloads[file_id] = content
        self.rapid_hits.add(sha1)
        return item

    def _next_id(self, prefix):
        self.seq += 1
        return f'{prefix}-{self.seq}'

    def find_by_id(self, drive_id, file_id):
        for parent_id, entries in self.drives[drive_id].items():
            for item in entries:
                if item['file_id'] == file_id:
                    return parent_id, item
        return None, None

    def bind(self, driver):
        driver.access_token = 'token-' + driver.drive_id
        driver._wait_rate = Mock()
        driver._refresh_access_token = Mock()

        def request(endpoint, data=None, **_kwargs):
            payload = data(driver.access_token) if callable(data) else (data or {})
            return self._handle(driver, endpoint, payload)

        driver._request = Mock(side_effect=request)
        driver.session.get = Mock(side_effect=self._http_get)
        driver.session.put = Mock(side_effect=self._http_put)
        return driver

    def _handle(self, driver, endpoint, data):
        drive_id = data.get('drive_id') or driver.drive_id
        with self.lock:
            entries = self.drives[drive_id]
            if endpoint.endswith('/list'):
                parent = data['parent_file_id']
                if parent not in entries:
                    raise AliyunAPIError('directory missing', 'NotFound.ParentFile')
                return {'items': [dict(item) for item in entries[parent]]}
            if endpoint.endswith('/search'):
                parent, name = data['query'].split("'")[1::2]
                if parent not in entries:
                    return {'items': []}
                return {'items': [dict(item) for item in entries[parent] if item['name'] == name]}
            if endpoint.endswith('/copy'):
                src_parent, src_item = self.find_by_id(drive_id, data['file_id'])
                if src_item is None:
                    raise AliyunAPIError('source missing', 'NotFound.File')
                dst_parent = data['to_parent_file_id']
                if dst_parent not in entries:
                    raise AliyunAPIError('parent missing', 'NotFound.ParentFile')
                copied_id = self._next_id('copy')
                copied = dict(src_item, file_id=copied_id, updated_at='2026-01-02T00:00:00Z')
                entries[dst_parent].append(copied)
                self.payloads[copied_id] = self.payloads[src_item['file_id']]
                return {'file_id': copied_id}
            if endpoint.endswith('/create'):
                parent = data['parent_file_id']
                if parent not in entries:
                    raise AliyunAPIError('parent missing', 'NotFound.ParentFile')
                matches = [item for item in entries[parent] if item['name'] == data['name']]
                if data.get('check_name_mode') == 'refuse' and matches:
                    return dict(matches[0], exist=True)
                if data['type'] == 'folder':
                    fid = self._next_id('folder')
                    folder = {'file_id': fid, 'name': data['name'], 'type': 'folder'}
                    entries[parent].append(folder)
                    entries[fid] = []
                    return dict(folder)
                fid = self._next_id('upload')
                sha1 = data.get('content_hash')
                if sha1 and sha1 in self.rapid_hits and data.get('proof_code'):
                    sample = next(raw for raw in self.payloads.values()
                                  if hashlib.sha1(raw).hexdigest().upper() == sha1)
                    offset = int(hashlib.md5(driver.access_token.encode()).hexdigest()[:16], 16) % len(sample)
                    expected = base64.b64encode(sample[offset:offset + 8]).decode('ascii')
                    if data['proof_code'] == expected:
                        item = {
                            'file_id': fid, 'name': data['name'], 'type': 'file', 'size': len(sample),
                            'content_hash': sha1, 'content_hash_name': 'sha1', 'updated_at': '2026-01-02T00:00:00Z',
                        }
                        entries[parent].append(item)
                        self.payloads[fid] = sample
                        return {'file_id': fid, 'rapid_upload': True}
                self.pending[fid] = (drive_id, parent, data['name'], bytearray())
                return {
                    'file_id': fid, 'upload_id': 'up-' + fid,
                    'part_info_list': [{'part_number': 1, 'upload_url': 'https://oss.test/put/' + fid}],
                }
            if endpoint.endswith('/complete'):
                fid = data['file_id']
                d_id, parent, name, buf = self.pending.pop(fid)
                raw = bytes(buf)
                sha1 = hashlib.sha1(raw).hexdigest().upper()
                item = {
                    'file_id': fid, 'name': name, 'type': 'file', 'size': len(raw),
                    'content_hash': sha1, 'content_hash_name': 'sha1', 'updated_at': '2026-01-02T00:00:00Z',
                }
                self.drives[d_id][parent].append(item)
                self.payloads[fid] = raw
                return dict(item)
            if endpoint.endswith('/getDownloadUrl'):
                _, item = self.find_by_id(drive_id, data['file_id'])
                if item is None:
                    raise AliyunAPIError('file missing', 'NotFound.File')
                token = self._next_id('url')
                return {'url': f"https://oss.test/get/{data['file_id']}/{token}"}
            if endpoint.endswith('/trash') or endpoint.endswith('/delete'):
                parent, item = self.find_by_id(drive_id, data['file_id'])
                if item is None:
                    raise AliyunAPIError('file missing', 'NotFound.File')
                entries[parent] = [row for row in entries[parent] if row['file_id'] != data['file_id']]
                return {}
            raise AssertionError('unexpected endpoint: ' + endpoint)

    def _http_get(self, url, headers=None, **_kwargs):
        if url in self.expired_urls:
            return Mock(status_code=403, headers={}, raise_for_status=Mock(side_effect=RuntimeError('403')))
        file_id = url.split('/get/', 1)[1].split('/', 1)[0]
        raw = self.payloads[file_id]
        if headers and 'Range' in headers:
            spec = headers['Range'].removeprefix('bytes=')
            start, end = (int(part) for part in spec.split('-'))
            chunk = raw[start:end + 1]
            return Mock(
                status_code=206,
                headers={'Content-Range': f'bytes {start}-{end}/{len(raw)}'},
                iter_content=Mock(return_value=[chunk]),
            )
        return Mock(
            status_code=200,
            headers={'Content-Length': str(len(raw))},
            iter_content=Mock(return_value=[raw]),
        )

    def _http_put(self, url, data, **_kwargs):
        fid = url.rsplit('/', 1)[-1]
        self.pending[fid][3].extend(data.read())
        return Mock(status_code=200)


class AliyunToAliyunSyncTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('common.LNG.language', return_value='en'))
        self.cloud = _FakeAliyunCloud()
        self.cloud.init_drive('drive-a')
        self.cloud.init_drive('drive-b')
        self.driver_a1 = self._make_driver('drive-a', 'refresh-a')
        self.driver_a2 = self._make_driver('drive-a', 'refresh-a')
        self.driver_b = self._make_driver('drive-b', 'refresh-b')
        rows = [
            dict(id=1, name='A', driverType='aliyun', config={'drive_id': 'drive-a'}),
            dict(id=2, name='A2', driverType='aliyun', config={'drive_id': 'drive-a'}),
            dict(id=3, name='B', driverType='aliyun', config={'drive_id': 'drive-b'}),
        ]
        with patch('service.engine.taosyncClient.storageMapper.getMountList', return_value=rows), \
                patch('service.engine.taosyncClient.createDriver',
                      side_effect=[self.driver_a1, self.driver_a2, self.driver_b]):
            self.base = TaoSyncClient(1)
        self.client = self.base.forSync()

    def _make_driver(self, drive_id, refresh_token):
        driver = AliyunDriveDriver({
            'client_id': 'client', 'client_secret': 'secret',
            'refresh_token': refresh_token, 'drive_id': drive_id,
        })
        self.addCleanup(driver.session.close)
        return self.cloud.bind(driver)

    def _endpoints(self, driver):
        return [call.args[0].rsplit('/', 1)[-1] for call in driver._request.call_args_list]

    def _run_copy(self, src_dir, dst_dir, name):
        task_id = self.client.copyFile(src_dir, dst_dir, name)
        self.client.waitTask(task_id, 5)
        return self.client.taskInfo(task_id)

    def test_same_mount_copy_reuses_scan_state_and_needs_only_copy_call(self):
        src_folder = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        sub = self.cloud.add_folder('drive-a', src_folder['file_id'], 'sub', 'sub-id')
        self.cloud.add_file('drive-a', sub['file_id'], 'one.bin', b'first-file')
        self.cloud.add_file('drive-a', sub['file_id'], 'two.bin', b'second-file')
        dst_folder = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')

        # Scan source via traversal hint (path_resolved=False) and create dst/sub via mkdir.
        vm = Mock(job={'alistId': 1, 'method': 0, 'useCacheS': 0, 'scanIntervalS': 0})
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0):
            task = JobTask(1, vm)
        self.client = task.alistClient
        task.listDir('/A/src/', True, None, '/A/src/')
        task.listDir('/A/src/sub/', True, None, '/A/src/')
        self.client.fileListApi('/A/dst/')
        self.client.mkdir('/A/dst/sub')
        self.driver_a1._request.reset_mock()

        for name in ('one.bin', 'two.bin'):
            info = self._run_copy('/A/src/sub', '/A/dst/sub', name)
            self.assertEqual(info['state'], 2, info['error'])
            self.assertIs(info['rapidUpload'], False)

        self.assertEqual(self._endpoints(self.driver_a1), ['copy', 'search', 'copy', 'search'])
        dst_sub_id = self.cloud.drives['drive-a'][dst_folder['file_id']][0]['file_id']
        self.assertEqual([item['name'] for item in self.cloud.drives['drive-a'][dst_sub_id]], ['one.bin', 'two.bin'])
        self.assertIsNotNone(self.client.scan_states[1].get('/dst/sub'))

    def test_same_mount_copy_overwrite_cleans_old_file_and_rejects_folder_conflict(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'a.bin', b'new-bytes')
        self.cloud.add_file('drive-a', dst['file_id'], 'a.bin', b'old-bytes', file_id='old-a')
        self.cloud.add_file('drive-a', src['file_id'], 'clash', b'file-data')
        self.cloud.add_folder('drive-a', dst['file_id'], 'clash', 'clash-dir')

        self.client.fileListApi('/A/src')
        self.client.fileListApi('/A/dst')
        self.driver_a1._request.reset_mock()

        info = self._run_copy('/A/src', '/A/dst', 'a.bin')
        self.assertEqual(info['state'], 2, info['error'])
        self.assertEqual(self._endpoints(self.driver_a1), ['copy', 'search', 'trash'])
        remaining = [item for item in self.cloud.drives['drive-a'][dst['file_id']] if item['name'] == 'a.bin']
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]['file_id'], 'old-a')

        self.driver_a1._request.reset_mock()
        failed = self._run_copy('/A/src', '/A/dst', 'clash')
        self.assertEqual(failed['state'], 7)
        self.assertEqual(self._endpoints(self.driver_a1), [])

    def test_same_mount_copy_recovers_from_stale_scanned_id(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'a.bin', b'data', file_id='stale-src')
        self.client.fileListApi('/A/src')
        self.client.fileListApi('/A/dst')
        # Replace source file externally so cached file_id returns NotFound.File.
        self.cloud.drives['drive-a'][src['file_id']].clear()
        self.cloud.add_file('drive-a', src['file_id'], 'a.bin', b'fresh-data', file_id='fresh-src')
        self.driver_a1._request.reset_mock()

        info = self._run_copy('/A/src', '/A/dst', 'a.bin')
        self.assertEqual(info['state'], 2, info['error'])
        copies = [call.args[1]['file_id'] for call in self.driver_a1._request.call_args_list
                  if call.args[0].endswith('/copy')]
        self.assertEqual(copies, ['stale-src', 'fresh-src'])

    def test_two_mounts_on_same_drive_use_native_copy_without_download(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'video.mp4', b'small-content')
        self.client.fileListApi('/A/src')
        self.client.fileListApi('/A2/dst')
        self.driver_a1._request.reset_mock()
        self.driver_a2._request.reset_mock()

        info = self._run_copy('/A/src', '/A2/dst', 'video.mp4')
        self.assertEqual(info['state'], 2, info['error'])
        self.assertEqual(self._endpoints(self.driver_a1), ['copy'])
        self.assertEqual(self._endpoints(self.driver_a2), ['search'])
        self.driver_a1.session.get.assert_not_called()
        self.driver_a2.session.put.assert_not_called()
        self.assertIsNotNone(self.client.scan_states[2].lookup('/dst', 'video.mp4'))

    def test_cross_account_small_file_uses_rapid_upload_without_list_or_put(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        payload = b'small-aliyun-file' * 100  # well below default 10 MB rapid threshold
        self.cloud.add_file('drive-a', src['file_id'], 'photo.jpg', payload)

        self.client.fileListApi('/A/src')
        self.client.fileListApi('/B/dst')
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        info = self._run_copy('/A/src', '/B/dst', 'photo.jpg')
        self.assertEqual(info['state'], 2, info['error'])
        self.assertIs(info['rapidUpload'], True)
        self.assertEqual(self._endpoints(self.driver_a1), ['getDownloadUrl'])
        self.assertEqual(self._endpoints(self.driver_b), ['create'])
        self.driver_b.session.put.assert_not_called()
        self.assertEqual(self.driver_a1.session.get.call_count, 1)
        self.assertIn('Range', self.driver_a1.session.get.call_args.kwargs.get('headers', {}))

    def test_cross_account_rapid_disabled_streams_without_source_re_resolve(self):
        self.driver_b.rapid_upload = False
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'doc.txt', b'hello-world')

        self.client.fileListApi('/A/src')
        self.client.fileListApi('/B/dst')
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        info = self._run_copy('/A/src', '/B/dst', 'doc.txt')
        self.assertEqual(info['state'], 2, info['error'])
        self.assertIs(info['rapidUpload'], False)
        self.assertEqual(self._endpoints(self.driver_a1), ['getDownloadUrl'])
        self.assertEqual(self._endpoints(self.driver_b), ['create', 'complete'])

    def test_cross_account_rapid_miss_reuses_cached_download_url(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        payload = b'miss-payload' * 100
        self.cloud.add_file('drive-a', src['file_id'], 'miss.bin', payload)
        self.cloud.rapid_hits.clear()  # force rapid upload miss -> streaming fallback

        self.client.fileListApi('/A/src')
        self.client.fileListApi('/B/dst')
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        info = self._run_copy('/A/src', '/B/dst', 'miss.bin')
        self.assertEqual(info['state'], 2, info['error'])
        self.assertIs(info['rapidUpload'], False)
        # getDownloadUrl is fetched once for read_range and reused for download().
        self.assertEqual(self._endpoints(self.driver_a1), ['getDownloadUrl'])
        self.assertEqual(self._endpoints(self.driver_b), ['create', 'complete'])
        copied_id = self.cloud.drives['drive-b'][dst['file_id']][0]['file_id']
        self.assertEqual(self.cloud.payloads[copied_id], payload)

    def test_cached_download_url_refreshes_on_403_and_stale_file_id_recovers(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        item = self.cloud.add_file('drive-a', src['file_id'], 'f.bin', b'0123456789', file_id='fid-1')
        self.client.fileListApi('/A/src')
        self.driver_a1._request.reset_mock()

        with self.client._scanScope(self.client.mounts['A']):
            first = self.driver_a1.read_range('/src/f.bin', 0, 4)
            self.assertEqual(first, b'0123')
            cached_url = self.client.scan_states[1].get_download_url(item['file_id'])
            self.cloud.expired_urls.add(cached_url)
            second = self.driver_a1.read_range('/src/f.bin', 4, 4)
            self.assertEqual(second, b'4567')
        self.assertEqual(self._endpoints(self.driver_a1), ['getDownloadUrl', 'getDownloadUrl'])

        # Stale source file_id replaced externally -> recovers via fresh resolve.
        self.cloud.drives['drive-a'][src['file_id']].clear()
        self.cloud.add_file('drive-a', src['file_id'], 'f.bin', b'abcdefghij', file_id='fid-2')
        self.client.scan_states[1].forget_download_url('fid-1')
        self.driver_a1._request.reset_mock()
        with self.client._scanScope(self.client.mounts['A']):
            data = self.driver_a1.read_range('/src/f.bin', 0, 4)
        self.assertEqual(data, b'abcd')

    def test_hint_listed_destination_promotes_without_relisting_siblings(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        dst_sub = self.cloud.add_folder('drive-a', dst['file_id'], 'sub', 'dst-sub-id')
        self.cloud.add_file('drive-a', src['file_id'], 'a.bin', b'aaa')
        self.cloud.add_file('drive-a', src['file_id'], 'b.bin', b'bbb')
        self.cloud.add_file('drive-a', dst_sub['file_id'], 'existing.bin', b'old')

        vm = Mock(job={'alistId': 1, 'method': 0, 'useCacheS': 0, 'useCacheT': 0,
                       'scanIntervalS': 0, 'scanIntervalT': 0})
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0):
            task = JobTask(1, vm)
        self.client = task.alistClient
        task.listDir('/A/src/', True, None, '/A/src/')
        task.listDir('/A/dst/', True, None, '/A/dst/', isSrc=False)
        # Hint-listed destination subdirectory (path_resolved=False -> stored in observed).
        task.listDir('/A/dst/sub/', True, None, '/A/dst/', isSrc=False)
        self.assertIsNone(self.client.scan_states[1].get('/dst/sub'))
        self.driver_a1._request.reset_mock()

        self.assertEqual(self._run_copy('/A/src', '/A/dst/sub', 'a.bin')['state'], 2)
        self.assertEqual(self._run_copy('/A/src', '/A/dst/sub', 'b.bin')['state'], 2)
        endpoints = self._endpoints(self.driver_a1)
        # Verifies /dst/sub path via search once, promotes without calling /list, then copies both.
        self.assertNotIn('list', endpoints)
        self.assertEqual(endpoints.count('copy'), 2)

    def test_delete_uses_scan_state_and_recovers_from_stale_id(self):
        folder = self.cloud.add_folder('drive-a', 'root', 'dir', 'dir-id')
        self.cloud.add_file('drive-a', folder['file_id'], 'one.bin', b'1', file_id='f-1')
        self.cloud.add_file('drive-a', folder['file_id'], 'two.bin', b'2', file_id='f-2')
        self.client.fileListApi('/A/dir')
        self.driver_a1._request.reset_mock()

        self.client.deleteFile('/A/dir', ['one.bin'])
        self.assertEqual(self._endpoints(self.driver_a1), ['trash'])

        # Replace two.bin externally -> stale ID triggers NotFound.File -> fresh resolve deletes new ID.
        self.cloud.drives['drive-a'][folder['file_id']] = []
        self.cloud.add_file('drive-a', folder['file_id'], 'two.bin', b'22', file_id='f-2-new')
        self.driver_a1._request.reset_mock()
        self.client.deleteFile('/A/dir', ['two.bin'])
        self.assertEqual(self.cloud.drives['drive-a'][folder['file_id']], [])
        self.assertEqual(self._endpoints(self.driver_a1).count('trash'), 2)

    def test_finalize_move_batches_fresh_listings_and_deletes_via_scan_state(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        names = [f'f{i}.bin' for i in range(5)]
        for name in names:
            self.cloud.add_file('drive-a', src['file_id'], name, name.encode())
            self.cloud.add_file('drive-b', dst['file_id'], name, name.encode())

        vm = Mock(job={
            'id': 1, 'alistId': 1, 'method': 2, 'srcPath': '/A/src/', 'dstPath': '/B/dst/',
            'useCacheS': 0, 'useCacheT': 0, 'scanIntervalS': 0, 'scanIntervalT': 0,
            'minFileSize': None, 'maxFileSize': None,
        })
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0), \
                patch('service.syncJob.jobClient.jobMapper.sourceSnapshotIdentity', return_value={}):
            task = JobTask(1, vm)

        task.listDir('/A/src/', True, None, '/A/src/')
        task.finish = [
            {
                'taskId': 1, 'srcPath': '/A/src/', 'dstPath': '/B/dst/', 'isPath': 0,
                'fileName': name, 'fileSize': len(name), 'type': 2, 'status': 2,
                'rapidUpload': True, 'errMsg': None, 'createTime': 1,
            }
            for name in names
        ]
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        task.finalizeMove()

        # Target /dst/ listed freshly once (root + dst = 2 /list calls), NOT 5 times.
        self.assertEqual(self._endpoints(self.driver_b), ['list', 'list'])
        # Source /src/ listed freshly once (root + src = 2 /list calls), then 5 /trash calls with 0 extra /list.
        src_endpoints = self._endpoints(self.driver_a1)
        self.assertEqual(src_endpoints.count('list'), 2)
        self.assertEqual(src_endpoints.count('trash'), 5)
        self.assertEqual(self.cloud.drives['drive-a'][src['file_id']], [])
        self.assertTrue(all(item['status'] == 2 for item in task.finish))

    def test_finalize_move_keeps_source_on_mismatch_while_deleting_verified_siblings(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'good.bin', b'good')
        self.cloud.add_file('drive-b', dst['file_id'], 'good.bin', b'good')
        self.cloud.add_file('drive-a', src['file_id'], 'bad.bin', b'expected')
        self.cloud.add_file('drive-b', dst['file_id'], 'bad.bin', b'short')

        vm = Mock(job={
            'id': 1, 'alistId': 1, 'method': 2, 'srcPath': '/A/src/', 'dstPath': '/B/dst/',
            'useCacheS': 0, 'useCacheT': 0, 'scanIntervalS': 0, 'scanIntervalT': 0,
            'minFileSize': None, 'maxFileSize': None,
        })
        with patch('service.syncJob.jobClient.engineService.getClientById', return_value=self.base), \
                patch('service.syncJob.jobClient.taskTimeoutSeconds', return_value=0), \
                patch('service.syncJob.jobClient.jobMapper.sourceSnapshotIdentity', return_value={}):
            task = JobTask(1, vm)

        task.listDir('/A/src/', True, None, '/A/src/')
        task.finish = [
            {
                'taskId': 1, 'srcPath': '/A/src/', 'dstPath': '/B/dst/', 'isPath': 0,
                'fileName': name, 'fileSize': size, 'type': 2, 'status': 2,
                'rapidUpload': False, 'errMsg': None, 'createTime': 1,
            }
            for name, size in (('good.bin', 4), ('bad.bin', 8))
        ]
        task.finalizeMove()

        remaining = [item['name'] for item in self.cloud.drives['drive-a'][src['file_id']]]
        self.assertEqual(remaining, ['bad.bin'])
        statuses = {item['fileName']: item['status'] for item in task.finish}
        self.assertEqual(statuses, {'good.bin': 2, 'bad.bin': 7})

    def test_cross_account_empty_file_and_stale_dest_parent_with_direct_rapid(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'empty.bin', b'')
        self.cloud.add_file('drive-a', src['file_id'], 'tiny.bin', b'hello-rapid')

        self.client.fileListApi('/A/src')
        self.client.fileListApi('/B/dst')
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        empty_info = self._run_copy('/A/src', '/B/dst', 'empty.bin')
        self.assertEqual(empty_info['state'], 2, empty_info['error'])
        self.assertIs(empty_info['rapidUpload'], False)

        # Replace destination folder externally before copying tiny.bin via direct cloud rapid.
        self.cloud.drives['drive-b'].pop(dst['file_id'])
        self.cloud.drives['drive-b']['root'] = []
        new_dst = self.cloud.add_folder('drive-b', 'root', 'dst', 'dst-new-id')
        self.driver_a1._request.reset_mock()
        self.driver_b._request.reset_mock()

        tiny_info = self._run_copy('/A/src', '/B/dst', 'tiny.bin')
        self.assertEqual(tiny_info['state'], 2, tiny_info['error'])
        self.assertIs(tiny_info['rapidUpload'], True)
        # Source download URL is fetched once and reused across the destination parent retry.
        self.assertEqual(self._endpoints(self.driver_a1), ['getDownloadUrl'])
        self.assertEqual([item['name'] for item in self.cloud.drives['drive-b'][new_dst['file_id']]], ['tiny.bin'])

    def test_standalone_copy_and_duplicate_name_delete_keep_full_safety_checks(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'dup.bin', b'old', file_id='src-old',
                            updated_at='2025-01-01T00:00:00Z')
        self.cloud.add_file('drive-a', src['file_id'], 'dup.bin', b'newest', file_id='src-new',
                            updated_at='2026-01-01T00:00:00Z')
        self.cloud.add_file('drive-a', dst['file_id'], 'dup.bin', b'dst-old', file_id='dst-old')

        # Outside forSync() (no ScanState): standalone copy still resolves, checks conflicts, and cleans duplicates.
        self.driver_a1._request.reset_mock()
        self.driver_a1.copy('/src/dup.bin', '/dst/dup.bin')
        remaining = [item for item in self.cloud.drives['drive-a'][dst['file_id']] if item['name'] == 'dup.bin']
        self.assertEqual(len(remaining), 1)
        self.assertEqual(self.cloud.payloads[remaining[0]['file_id']], b'newest')
        self.assertIn('trash', self._endpoints(self.driver_a1))

        # Duplicate same-name items in ScanState: lookup_source picks newest; delete falls back to _resolve.
        self.client.fileListApi('/A/src')
        self.assertEqual(self.client.scan_states[1].lookup_source('/src/dup.bin')['file_id'], 'src-new')
        self.driver_a1._request.reset_mock()
        self.client.deleteFile('/A/src', ['dup.bin'])
        self.assertIn('list', self._endpoints(self.driver_a1))
        self.assertEqual([item['file_id'] for item in self.cloud.drives['drive-a'][src['file_id']]], ['src-old'])

    def test_same_mount_copy_cleans_post_scan_external_file_and_rolls_back_folder_conflict(self):
        src = self.cloud.add_folder('drive-a', 'root', 'src', 'src-id')
        dst = self.cloud.add_folder('drive-a', 'root', 'dst', 'dst-id')
        self.cloud.add_file('drive-a', src['file_id'], 'race.bin', b'from-src')
        self.cloud.add_file('drive-a', src['file_id'], 'dirclash', b'from-src')

        # Scan destination while empty so ScanState believes both targets are new files.
        self.client.fileListApi('/A/src')
        self.client.fileListApi('/A/dst')

        # External actor creates a same-name file and a same-name folder after the scan.
        self.cloud.add_file('drive-a', dst['file_id'], 'race.bin', b'external-old', file_id='ext-file')
        self.cloud.add_folder('drive-a', dst['file_id'], 'dirclash', 'ext-folder')
        self.driver_a1._request.reset_mock()

        # Copying race.bin must detect and trash the post-scan external duplicate.
        ok_info = self._run_copy('/A/src', '/A/dst', 'race.bin')
        self.assertEqual(ok_info['state'], 2, ok_info['error'])
        self.assertEqual(self._endpoints(self.driver_a1), ['copy', 'search', 'trash'])
        race_items = [item for item in self.cloud.drives['drive-a'][dst['file_id']] if item['name'] == 'race.bin']
        self.assertEqual(len(race_items), 1)
        self.assertNotEqual(race_items[0]['file_id'], 'ext-file')
        self.assertEqual(self.cloud.payloads[race_items[0]['file_id']], b'from-src')

        # Copying dirclash must detect the post-scan external folder, roll back the new copy, and fail.
        self.driver_a1._request.reset_mock()
        fail_info = self._run_copy('/A/src', '/A/dst', 'dirclash')
        self.assertEqual(fail_info['state'], 7)
        self.assertEqual(self._endpoints(self.driver_a1), ['copy', 'search', 'delete'])
        clash_items = [item for item in self.cloud.drives['drive-a'][dst['file_id']] if item['name'] == 'dirclash']
        self.assertEqual(len(clash_items), 1)
        self.assertEqual(clash_items[0]['file_id'], 'ext-folder')
        self.assertEqual(clash_items[0]['type'], 'folder')

    def test_scan_state_put_evicts_stale_download_urls_for_directories_and_observed(self):
        state = ScanState()
        dir_item = {'file_id': 'dir-1', 'name': 'd', 'type': 'folder'}
        old_a = {'file_id': 'fid-old-a', 'name': 'a.bin', 'type': 'file', 'size': 1}
        keep_b = {'file_id': 'fid-keep-b', 'name': 'b.bin', 'type': 'file', 'size': 2}
        new_a = {'file_id': 'fid-new-a', 'name': 'a.bin', 'type': 'file', 'size': 3}

        state.record('/d', dir_item, [old_a, keep_b], path_resolved=True)
        state.remember_download_url('fid-old-a', 'https://example.test/old-a', ttl=300)
        state.remember_download_url('fid-keep-b', 'https://example.test/keep-b', ttl=300)
        state.put('/d/a.bin', new_a)
        state.put('/d/b.bin', keep_b)
        self.assertIsNone(state.get_download_url('fid-old-a'))
        self.assertEqual(state.get_download_url('fid-keep-b'), 'https://example.test/keep-b')

        obs_old = {'file_id': 'obs-old', 'name': 'x.bin', 'type': 'file', 'size': 1}
        obs_new = {'file_id': 'obs-new', 'name': 'x.bin', 'type': 'file', 'size': 2}
        state.record('/obs', {'file_id': 'obs-dir', 'name': 'obs', 'type': 'folder'}, [obs_old], path_resolved=False)
        state.remember_download_url('obs-old', 'https://example.test/obs-old', ttl=300)
        state.put('/obs/x.bin', obs_new)
        self.assertIsNone(state.get_download_url('obs-old'))
