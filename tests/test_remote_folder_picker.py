import unittest
from unittest.mock import patch

from service.storage import storageService as storage


class FolderPickerTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(storage, '_requireTaoSync'))
        self.create = self.enterContext(patch.object(storage, 'createDriver'))
        self.list_shares = self.enterContext(patch.object(
            storage.discoveryService, 'list_smb_shares',
            side_effect=AssertionError('remoteFolder should not enumerate SMB shares via IPC$'),
        ))
        self.driver = self.create.return_value
        self.client = self.enterContext(patch('service.engine.engineService.getClientById')).return_value

    def test_each_network_picker_lists_and_creates_under_configured_root(self):
        for kind in ('smb', 'ftp', 'sftp', 'webdav'):
            with self.subTest(kind=kind):
                req = dict(engineId=1, driverType=kind, path='/parent', config=dict(
                    root_path='/base', share='Share', host='server', url='https://dav.example.test/dav',
                    username='person', password='test'))
                self.driver.list_filtered.return_value = [dict(name='child', is_dir=True)]
                self.assertEqual(storage.remoteFolder(req), {'directories': [{'path': '/parent/child', 'name': 'child'}]})
                self.assertEqual(self.create.call_args.args[1]['root_path'], '/base')
                self.assertEqual(self.driver.list_filtered.call_args.args[0], '/parent')
                self.assertEqual(storage.remoteFolder(dict(req, name='new'), create=True),
                                 {'directory': {'name': 'new', 'path': '/parent/new'}})
                self.driver.mkdir.assert_called_with('/parent/new')
                self.assertEqual(self.client._listingChange.call_args.args[1:], ('/parent/new', 'directory'))
                with self.assertRaises(FileExistsError):
                    storage.remoteFolder(dict(req, name='child'), create=True)
        self.assertEqual(self.driver.close.call_count, 6)

    def test_invalid_parent_or_child_is_rejected_before_connect(self):
        req = dict(engineId=1, driverType='ftp', path='/', config={})
        for fields in ({'path': 'relative'}, {'path': '/../other'}, {'name': '..'}, {'name': 'a/b'}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                storage.remoteFolder(dict(req, **fields), create='name' in fields)
        self.create.assert_not_called()

    def test_ftp_password_is_not_reused_across_tls_downgrade(self):
        old = dict(engineId=1, driverType='ftp', config=dict(host='server', username='user', tls=True, password='old'))
        with patch.object(storage.storageMapper, 'getMountById', return_value=old):
            cfg = storage._networkRequestConfig(dict(engineId=1, mountId=2, config={'tls': False}), 'ftp')
        self.assertEqual(cfg['password'], '')

    def test_unavailable_smb_share_returns_localized_error(self):
        class BadNetworkName(Exception):
            status = 0xC00000CC

        req = dict(engineId=1, driverType='smb', path='/', config=dict(host='server', share='Missing'))
        self.driver.list_filtered.side_effect = BadNetworkName('STATUS_BAD_NETWORK_NAME')
        for lang, fragment in (('en', 'unavailable'), ('zh_CN', '不可用')):
            with self.subTest(lang=lang), patch.object(storage, 'get_context_lang', return_value=lang):
                with self.assertRaises(ValueError) as caught:
                    storage.remoteFolder(req)
                self.assertIn(fragment, str(caught.exception))
                self.assertNotIn('picker_smb_share_unavailable', str(caught.exception))
        self.list_shares.assert_not_called()

    def test_smb_picker_allows_hidden_share_and_rejects_ipc_share(self):
        self.driver.list_filtered.return_value = [dict(name='docs', is_dir=True)]
        hidden = dict(engineId=1, driverType='smb', path='/', config=dict(host='server', share='Backup$'))
        self.assertEqual(storage.remoteFolder(hidden), {'directories': [{'name': 'docs', 'path': '/docs'}]})
        self.list_shares.assert_not_called()

        self.create.reset_mock()
        for share in ('IPC$', '/IPC$/', '\\IPC$\\'):
            with self.subTest(share=share), patch.object(storage, 'get_context_lang', return_value='en'):
                ipc = dict(engineId=1, driverType='smb', path='/', config=dict(host='server', share=share))
                with self.assertRaises(ValueError) as caught:
                    storage.remoteFolder(ipc)
                self.assertIn('unavailable', str(caught.exception))
        self.create.assert_not_called()

    def test_existing_mount_can_browse_from_root_while_reusing_stored_credentials(self):
        for kind, extra in (
            ('smb', dict(share='Share', host='server', port=445, username='person', password='secret')),
            ('ftp', dict(host='server', port=21, username='person', password='secret', tls=False)),
            ('sftp', dict(host='server', port=22, username='person', auth_type='password', password='secret')),
            ('webdav', dict(url='https://dav.example.test/dav', username='person', password='secret', verify_tls=True)),
        ):
            with self.subTest(kind=kind):
                old = dict(engineId=1, driverType=kind, config=dict(root_path='/photos/2026', **extra))
                self.driver.list_filtered.return_value = [dict(name='videos', is_dir=True)]
                req = dict(engineId=1, mountId=7, driverType=kind, path='/',
                           config=dict({k: v for k, v in extra.items() if k != 'password'}, password='', root_path='/'))
                with patch.object(storage.storageMapper, 'getMountById', return_value=old):
                    result = storage.remoteFolder(req)
                self.assertEqual(result, {'directories': [{'name': 'videos', 'path': '/videos'}]})
                used_cfg = self.create.call_args.args[1]
                self.assertEqual(used_cfg['root_path'], '/')
                self.assertEqual(used_cfg['password'], 'secret')
