import configparser
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, unquote

from common import LNG, config, sqlInit
from service.notify import custom, notifyService, push, sc
from service.syncJob import jobClient, taskService


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.temp = tempfile.TemporaryDirectory()
        os.chdir(self.temp.name)
        Path('data').mkdir()
        self.previous = config.sysConfig
        config.sysConfig = None
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.secret = mock.patch.object(config, 'getPasswordStr', return_value='test-secret')
        self.secret.start()

    def tearDown(self):
        config.sysConfig = self.previous
        self.secret.stop()
        self.env.stop()
        os.chdir(self.cwd)
        self.temp.cleanup()

    def test_common_notification_fields_are_independent_of_channel_params(self):
        sqlInit.init_sql()
        configBody = {'method': 1, 'enable': 1, 'params': '{"sendKey":"test"}'}
        notifyService.addNewNotify(configBody.copy())
        row, = notifyService.getNotifyList()
        self.assertEqual(row['onlyFailed'], 0)
        self.assertIsNone(row['remark'])
        notifyService.editNotify({**row, 'onlyFailed': 1, 'remark': '  值班  '})
        notifyService.editNotify({**configBody, 'id': row['id']})  # legacy client
        row, = notifyService.getNotifyList()
        self.assertEqual((row['onlyFailed'], row['remark'], row['params']), (1, '值班', configBody['params']))
        notifyService.editNotify({**row, 'remark': '  '})
        row, = notifyService.getNotifyList(True)
        self.assertEqual((row['onlyFailed'], row['remark']), (1, None))
        notifyService.updateNotifyStatus(row['id'], 0)
        self.assertEqual(notifyService.getNotifyList(True), [])

    def test_invalid_common_fields_do_not_write(self):
        notify = dict(enable=1, method=1, params='{}')
        with mock.patch.object(notifyService, 'notifyMapper') as mapper:
            for lang, switch, remark in (('en', 'on or off', 'must be text'), ('zh_CN', '开关值', '必须是文本')):
                with mock.patch.object(LNG, 'get_context_lang', return_value=lang):
                    for fields, message in (({'onlyFailed': 2}, switch), ({'onlyFailed': '0'}, switch), ({'remark': 123}, remark)):
                        for save in (notifyService.addNewNotify, notifyService.editNotify):
                            with self.subTest(lang=lang, fields=fields, save=save), self.assertRaisesRegex(ValueError, message):
                                save({**notify, **fields})
            self.assertFalse(mapper.mock_calls)

    def test_manual_channel_test_bypasses_failure_and_empty_filters(self):
        notify = dict(onlyFailed=1, method=1, params='{"sendKey":"test","notSendNull":true}', remark='internal')
        with mock.patch.object(notifyService, 'G', return_value='test message'), \
                mock.patch.object(notifyService.sc, 'send') as send:
            notifyService.testNotify(notify)
        send.assert_called_once_with('test', 'TaoSync Test', (10, 30), 'test message')

    def test_wxpusher_list_hides_token_and_edits_keep_or_replace_it(self):
        sqlInit.init_sql()
        notifyService.addNewNotify(dict(enable=1, method=9, params='{"spt":"  SPT_demo  ","sptConfigured":true,"notSendNull":true}'))
        row, = notifyService.getNotifyList()
        self.assertEqual(json.loads(row['params']), {'spt': '', 'sptConfigured': True, 'notSendNull': True})
        notifyService.editNotify({**row, 'remark': 'updated'})
        with mock.patch.object(LNG, 'get_context_lang', return_value='en'), \
                mock.patch.object(push.requests, 'post') as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {'code': 1000, 'data': [{'code': 1000}]}
            notifyService.testNotify(row)
            payload = post.call_args.kwargs['json']
            self.assertEqual(payload['spt'], 'SPT_demo')
            self.assertEqual(payload['summary'], 'TaoSync Test')
            self.assertIn('TaoSync Test', payload['content'])
            self.assertIn('test message', payload['content'])
            with self.assertRaises(ValueError):
                notifyService.testNotify({**row, 'id': row['id'] + 1})
            post.assert_called_once()
        self.assertNotIn('SPT_demo', row['params'])
        notifyService.editNotify({**row, 'params': '{"spt":"  SPT_new  ","sptConfigured":true}'})
        enabled, = notifyService.getNotifyList(True)
        self.assertEqual(json.loads(enabled['params']), {'spt': 'SPT_new'})

    def test_notification_filter_is_per_channel(self):
        channels = [{'onlyFailed': 1}, {'onlyFailed': 0}]
        self.enterContext(mock.patch.object(notifyService, 'getNotifyList', return_value=channels))
        send = self.enterContext(mock.patch.object(notifyService, 'sendNotify'))
        mapper = self.enterContext(mock.patch.object(taskService, 'jobMapper'))
        mapper.getJobByTaskId.return_value = dict(remark='', srcPath='/a', dstPath='/b')
        self.enterContext(mock.patch.object(taskService, 'G', side_effect=lambda k: [''] * 9 if k == 'task_status' else ''))
        for status, failed, success, alert in ((2, 0, 0, False), (2, 0, 2, False), (3, 1, 1, True),
                                               (3, 0, 0, True), (4, 0, 0, False), (4, 1, 0, True),
                                               (6, 0, 0, True), (5, 0, 0, True), (7, 0, 0, False), (7, 1, 0, True)):
            with self.subTest(status=status, failed=failed, success=success):
                counts = dict(allNum=failed+success, successNum=success, failNum=failed)
                with mock.patch.object(taskService, 'getCuTaskNum', return_value=counts):
                    taskService.updateJobTaskStatus(4, status)
                self.assertEqual([call.args[0] for call in send.call_args_list], channels if alert else channels[1:])
                send.reset_mock()

    def test_default_is_15_days_and_old_hours_are_converted(self):
        self.assertEqual(config.getSettings()['source_full_scan_days'], 15)
        for hours, days in ((24, 1), (1, 1 / 24), (0, 0)):
            Path('data/config.ini').write_text(f'[tao]\nsource_full_scan_hours={hours}\n', encoding='utf-8')
            config.sysConfig = None
            self.assertEqual(config.getSettings()['source_full_scan_days'], days)
        config.updateSettings({'timeout': 10})
        self.assertNotIn('source_full_scan_hours', Path('data/config.ini').read_text())

    def test_new_environment_days_win_over_legacy_hours(self):
        with mock.patch.dict(os.environ, {'TAO_SOURCE_FULL_SCAN_DAYS': '15', 'TAO_SOURCE_FULL_SCAN_HOURS': '24'}):
            self.assertEqual(config.getSettings()['source_full_scan_days'], 15)
        config.sysConfig = None
        with mock.patch.dict(os.environ, {'TAO_SOURCE_FULL_SCAN_HOURS': '48'}):
            self.assertEqual(config.getSettings()['source_full_scan_days'], 2)

    def test_partial_ini_uses_environment_for_missing_keys_and_default_last(self):
        Path('data/config.ini').write_text('[tao]\ntask_save=0\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'TAO_TASK_SAVE': '9', 'TAO_TASK_TIMEOUT': '8',
                                         'TAO_ALIYUN_AUTH_SERVER': 'https://env.example'}):
            self.assertEqual(config.getSettings(), {'task_save': 0, 'timeout': 8, 'anonymous_stats': True,
                             'aliyun_auth_server': 'https://env.example', 'source_full_scan_days': 15})

    def test_file_values_override_environment_after_save_and_restart(self):
        Path('data/config.ini').write_text('[tao]\nport=9000\n', encoding='utf-8')
        env = {'TAO_TASK_SAVE': '9', 'TAO_TASK_TIMEOUT': '8', 'TAO_SOURCE_FULL_SCAN_DAYS': '2',
               'TAO_ALIYUN_AUTH_SERVER': 'https://env.example'}
        expected = {'task_save': 3, 'timeout': 4, 'anonymous_stats': False, 'source_full_scan_days': 15,
                    'aliyun_auth_server': 'https://file.example'}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(config.updateSettings(expected), expected)
            config.sysConfig = None
            self.assertEqual(config.getSettings(), expected)
            self.assertEqual(config.getConfig()['server']['port'], 9000)

    def test_legacy_file_values_override_new_environment_names(self):
        Path('data/config.ini').write_text('[tao]\ntask_timeout=5\nsource_full_scan_hours=48\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'TAO_TASK_TIMEOUT': '8', 'TAO_SOURCE_FULL_SCAN_DAYS': '15'}):
            self.assertEqual(config.getSettings()['timeout'], 5)
            self.assertEqual(config.getSettings()['source_full_scan_days'], 2)

    def test_invalid_value_does_not_skip_other_higher_priority_settings(self):
        Path('data/config.ini').write_text('[tao]\nport=invalid\ntask_save=3\ntimeout=4\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'TAO_PORT': '9001', 'TAO_TASK_SAVE': 'invalid', 'TAO_TASK_TIMEOUT': '8'}), \
                self.assertLogs(level='ERROR'):
            self.assertEqual(config.getSettings()['task_save'], 3)
            self.assertEqual(config.getSettings()['timeout'], 4)
            self.assertEqual(config.getConfig()['server']['port'], 9001)

    def test_save_preserves_other_sections_percent_values_and_timeout_alias(self):
        Path('data/config.ini').write_text('[tao]\nport=9001\npassword=a%password\ntask_timeout=72\n'
                                          'custom=keep\n[other]\nvalue=original\n', encoding='utf-8')
        config.updateSettings({'timeout': 12, 'task_save': 7, 'source_full_scan_days': 15,
                               'aliyun_auth_server': 'https://auth.example/path%20name/'})
        self.assertEqual(config.getSettings()['timeout'], 12)
        config.sysConfig = None
        self.assertEqual(config.getSettings()['timeout'], 12)
        server = config.getConfig()['server']
        self.assertEqual(server['port'], 9001)
        self.assertEqual(server['password'], 'a%password')
        parser = configparser.ConfigParser(interpolation=None)
        parser.read('data/config.ini', encoding='utf-8')
        self.assertEqual(parser['tao']['custom'], 'keep')
        self.assertEqual(parser['other']['value'], 'original')
        self.assertNotIn('passwdStr', parser['tao'])

    def test_first_save_only_persists_editable_settings_and_keeps_environment_fallback(self):
        with mock.patch.dict(os.environ, {'TAO_PORT': '9002', 'TAO_PASSWORD': 'a%secret', 'TAO_EXPIRES': '7'}):
            config.updateSettings({'task_save': 3})
            config.sysConfig = None
            server = config.getConfig()['server']
            self.assertEqual((server['port'], server['password'], server['expires']), (9002, 'a%secret', 7))
            parser = configparser.ConfigParser(interpolation=None)
            parser.read('data/config.ini', encoding='utf-8')
            self.assertEqual(set(parser['tao']), set(config.EDITABLE_SETTINGS))
            os.environ['TAO_PORT'] = '9003'
            config.sysConfig = None
            self.assertEqual(config.getConfig()['server']['port'], 9003)

    def test_failed_disk_write_does_not_change_runtime_or_original_file(self):
        Path('data/config.ini').write_text('[tao]\ntimeout=72\n', encoding='utf-8')
        original = Path('data/config.ini').read_bytes()
        with mock.patch.object(config.os, 'replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                config.updateSettings({'timeout': 1})
        self.assertEqual(config.getSettings()['timeout'], 72)
        self.assertEqual(Path('data/config.ini').read_bytes(), original)
        self.assertEqual(list(Path('data').glob('config-*.ini')), [])

    def test_invalid_values_leave_config_untouched(self):
        for values in ({'timeout': -1}, {'timeout': 1.5}, {'task_save': True}, {'source_full_scan_days': float('nan')},
                       {'anonymous_stats': 'false'}, {'anonymous_stats': 1}, {'port': 5}, {'aliyun_auth_server': 'file:///tmp'}, {'aliyun_auth_server': ''}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                config.updateSettings(values)
        self.assertFalse(Path('data/config.ini').exists())

    def test_scan_interval_and_running_timeout_use_updated_settings(self):
        meta = {'fullScanTime': time.time() - 2 * 86400}
        self.assertFalse(jobClient.JobTask.fullScanDue(meta))
        config.updateSettings({'source_full_scan_days': 1})
        self.assertTrue(jobClient.JobTask.fullScanDue(meta))
        config.updateSettings({'source_full_scan_days': 0})
        self.assertFalse(jobClient.JobTask.fullScanDue(meta))
        task = SimpleNamespace(timeoutSeconds=72 * 3600, timedOut=False, breakFlag=False,
                               createTime=time.time() - 2 * 3600, taskId=1)
        self.assertFalse(jobClient.JobTask.checkTimeout(task))
        config.updateSettings({'timeout': 1})
        self.assertTrue(jobClient.JobTask.checkTimeout(task))


class NotificationTest(unittest.TestCase):
    def setUp(self):
        self.params = {'url': 'https://notify.example/$title?content=$content', 'method': 'POST',
                       'contentType': 'application/json', 'headers': 'Authorization: Bearer abc\nX-Version: 1',
                       'body': '{"title":"$title","nested":{"text":"$content"},"enabled":true}'}
        self.response = mock.Mock(status_code=200)
        self.title = 'Title / & 中文'
        self.content = 'quotes " backslash \\ newline\n $title $content'

    def test_nested_json_and_url_are_encoded_without_recursive_substitution(self):
        with mock.patch.object(custom.requests, 'request', return_value=self.response) as request:
            custom.send(self.params, self.title, self.content, (10, 30))
        args, kwargs = request.call_args
        self.assertEqual(args[0], 'POST')
        self.assertIn(self.title, unquote(args[1]))
        self.assertNotIn(' ', args[1])
        body = json.loads(kwargs['data'])
        self.assertEqual(body['nested']['text'], self.content)
        self.assertTrue(body['enabled'])
        self.assertEqual(kwargs['headers']['authorization'], 'Bearer abc')
        self.assertEqual(kwargs['headers']['x-version'], '1')
        self.assertEqual(kwargs['timeout'], (10, 30))

    def test_qinglong_lines_form_and_raw_text(self):
        for kind in ('application/json', 'application/x-www-form-urlencoded', 'text/plain'):
            params = dict(self.params, contentType=kind, body='title: $title\ncontent: $content')
            with self.subTest(kind=kind), mock.patch.object(custom.requests, 'request', return_value=self.response) as request:
                custom.send(params, self.title, self.content, (10, 30))
                body = request.call_args.kwargs['data'].decode('utf-8')
                if kind == 'application/json':
                    self.assertEqual(json.loads(body)['content'], self.content)
                elif kind == 'text/plain':
                    self.assertIn(self.content, body)
                else:
                    self.assertEqual(parse_qs(body)['content'], [self.content])

    def test_invalid_templates_fail_before_save_or_network(self):
        for change in ({'url': 'file:///tmp'}, {'method': 'INVALID'}, {'body': '{bad json'},
                       {'headers': 'invalid header'}, {'headers': '{"test": "a\\nb"}'}):
            notify = {'method': 5, 'params': json.dumps(dict(self.params, **change))}
            with self.subTest(change=change), mock.patch.object(notifyService.notifyMapper, 'addNotify') as save:
                with self.assertRaises(ValueError):
                    notifyService.addNewNotify(notify)
                save.assert_not_called()

    def test_bark_device_key_custom_server_options_and_response_failure(self):
        for push, url in (('key123', 'https://api.day.app/key123'), ('https://bark.example/key', 'https://bark.example/key')):
            params = {'push': push, 'isArchive': 0, 'group': 'TaoSync', 'sound': 'bell',
                      'level': 'timeSensitive', 'icon': 'https://example/icon.png', 'url': 'https://example/'}
            self.response.json.return_value = {'code': 200}
            with mock.patch.object(custom.requests, 'post', return_value=self.response) as post:
                custom.sendBark(params, self.title, self.content, (10, 30))
                self.assertEqual(post.call_args.args, (url,))
                self.assertEqual(post.call_args.kwargs['json']['isArchive'], 0)
                self.assertEqual(post.call_args.kwargs['json']['body'], self.content)
                self.response.json.return_value = {'code': 400, 'message': 'invalid key'}
                with self.assertRaisesRegex(ValueError, 'invalid key'):
                    custom.sendBark(params, self.title, self.content, (10, 30))

    def test_non_success_http_and_empty_sync_handling(self):
        self.response.status_code = 503
        with mock.patch.object(custom.requests, 'request', return_value=self.response):
            with self.assertRaisesRegex(ValueError, '503'):
                custom.send(self.params, 'title', 'content', (10, 30))
        for method in (5, 6, 7, 8, 9):
            notify = {'method': method, 'params': json.dumps({'notSendNull': True})}
            with mock.patch.object(custom.requests, 'request') as request, mock.patch.object(custom.requests, 'post') as post:
                notifyService.sendNotify(notify, 'title', 'content', needNotSync=True)
                request.assert_not_called()
                post.assert_not_called()


class PushNotificationTest(unittest.TestCase):
    def setUp(self):
        self.title = 'Title / & 中文'
        self.content = 'quotes " backslash \\ newline\n $title $content'
        self.response = mock.Mock(status_code=200)

    def send(self, method, params):
        notifyService.sendNotify({'method': method, 'params': json.dumps(params)}, self.title, self.content)

    def test_pushplus_default_and_optional_parameters(self):
        for extra in ({}, {'topic': 'group123', 'template': 'markdown', 'channel': 'webhook',
                           'webhook': 'hook-code', 'callbackUrl': 'https://callback.example', 'to': 'recipient'}):
            with self.subTest(extra=extra), mock.patch.object(push.requests, 'post', return_value=self.response) as post:
                self.response.json.return_value = {'code': 200, 'data': 'message-id'}
                self.send(7, dict(token=' test-token ', **extra))
                post.assert_called_once_with(push.PUSHPLUS_URL, json={
                    'token': 'test-token', 'title': self.title, 'content': self.content,
                    'template': 'html', 'channel': 'wechat', **extra,
                }, timeout=(10, 30))

    def test_pushdeer_default_and_custom_api_use_markdown_form_data(self):
        for url, endpoint in ((None, push.PUSHDEER_URL), ('', push.PUSHDEER_URL),
                              (' https://deer.example/message/push ', 'https://deer.example/message/push')):
            with self.subTest(url=url), mock.patch.object(push.requests, 'post', return_value=self.response) as post:
                self.response.json.return_value = {'code': 0, 'content': {'result': ['accepted']}}
                self.send(8, {'pushkey': ' test-key ', 'url': url})
                post.assert_called_once_with(endpoint, data={
                    'pushkey': 'test-key', 'text': self.title, 'desp': self.content, 'type': 'markdown',
                }, timeout=(10, 30))

    def test_invalid_settings_are_rejected_before_save_edit_or_send(self):
        cases = [(7, params) for params in ({}, {'token': ' '}, {'token': 123},
                 {'token': 'test', 'template': 'invalid'}, {'token': 'test', 'channel': 'invalid'},
                 {'token': 'test', 'callbackUrl': 'file:///tmp'}, {'token': 'test', 'topic': []})]
        cases += [(8, params) for params in ({}, {'pushkey': ' '}, {'pushkey': 123},
                  {'pushkey': 'test', 'url': 'file:///tmp'}, {'pushkey': 'test', 'url': 123})]
        cases += [(9, {'spt': token}) for token in (None, 123, 'SPT_', 'bad', 'SPT_a SPT_b', ['SPT_demo'])]
        cases += [(9, []), (9, None)]
        for method, params in cases:
            with self.subTest(method=method, params=params), \
                    mock.patch.object(LNG, 'get_context_lang', return_value='en'), \
                    mock.patch.object(notifyService.notifyMapper, 'addNotify') as add, \
                    mock.patch.object(notifyService.notifyMapper, 'editNotify') as edit, \
                    mock.patch.object(push.requests, 'post') as post:
                notify = {'method': method, 'params': json.dumps(params)}
                for action in (notifyService.addNewNotify, notifyService.editNotify):
                    with self.assertRaises(ValueError):
                        action(notify)
                with self.assertRaises(ValueError):
                    self.send(method, params)
                add.assert_not_called()
                edit.assert_not_called()
                post.assert_not_called()

    def test_wxpusher_sends_full_notification_matching_other_channels(self):
        notify = {'method': 9, 'params': '{"spt":"SPT_demo"}'}
        self.response.json.return_value = {'code': 1000, 'data': [{'code': 1000}]}
        counts = dict(allNum=5, successNum=4, failNum=1)
        with mock.patch.object(notifyService, 'getNotifyList', return_value=[notify]), \
                mock.patch.object(taskService, 'jobMapper') as mapper, \
                mock.patch.object(taskService, 'getCuTaskNum', return_value=counts), \
                mock.patch.object(push.requests, 'post', return_value=self.response) as post:
            mapper.getJobByTaskId.return_value = dict(remark='nightly backup', srcPath='/source', dstPath='/targetA:/targetB')
            with mock.patch.object(LNG, 'get_context_lang', return_value='en'):
                taskService.updateJobTaskStatus(4, 6, errMsg='disk full')
                payload = post.call_args.kwargs['json']
                self.assertEqual(post.call_args.args, (push.WXPUSHER_URL,))
                self.assertEqual(post.call_args.kwargs['timeout'], (10, 30))
                self.assertIs(post.call_args.kwargs['allow_redirects'], False)
                self.assertEqual(payload['spt'], 'SPT_demo')
                self.assertEqual(payload['contentType'], 1)
                self.assertEqual(payload['summary'], 'nightly backup: failed - TaoSync')
                self.assertTrue(payload['content'].startswith('nightly backup: failed - TaoSync\n\n'))
                self.assertIn('/source', payload['content'])
                self.assertIn('/targetA、/targetB', payload['content'])
                self.assertIn('disk full', payload['content'])
                post.reset_mock()

            with mock.patch.object(LNG, 'get_context_lang', return_value='zh_CN'):
                taskService.updateJobTaskStatus(4, 3)
                payload = post.call_args.kwargs['json']
                self.assertEqual(payload['summary'], 'nightly backup: 完成（部分失败） - TaoSync')
                self.assertIn('共 5 个需要同步的文件，成功 4 个，失败 1 个。', payload['content'])
                post.reset_mock()

        with mock.patch.object(push.requests, 'post', return_value=self.response) as post:
            long_title = '长备注' * 50
            long_content = '详' * 25000
            notifyService.sendNotify(notify, long_title, long_content)
            payload = post.call_args.kwargs['json']
            self.assertEqual(len(payload['summary']), push.WXPUSHER_SUMMARY_MAX_CHARS)
            self.assertTrue(payload['summary'].endswith('…'))
            self.assertLessEqual(len(payload['content']), push.WXPUSHER_CONTENT_MAX_CHARS)
            self.assertLessEqual(len(payload['content'].encode('utf-8')), push.WXPUSHER_CONTENT_MAX_BYTES)
            self.assertTrue(payload['content'].endswith('…'))

    def test_wxpusher_preserves_redacted_error_details_for_troubleshooting(self):
        cases = [
            (None, 'did not confirm', None),
            ([], 'did not confirm', None),
            ({'code': 1001, 'msg': 'invalid SPT_demo and SPT_other'}, 'code=1001', 'invalid *** and SPT_***'),
            ({'code': 1000, 'success': False, 'data': [{'code': 1000}]}, 'success=false', None),
            ({'code': 1000}, 'did not confirm', None),
            ({'code': 1000, 'data': [], 'msg': 'no recipients for SPT_demo'}, 'targets=0', 'no recipients for ***'),
            ({'code': 1000, 'data': [{'code': 1000}] * 2}, 'targets=2', None),
            ({'code': 1000, 'data': [{'code': 1000, 'success': False, 'status': 'blocked SPT_demo'}]}, 'success=false', 'blocked ***'),
            ({'code': 1000, 'data': [{'code': 1005, 'status': 'rate limit for SPT_demo'}]}, 'code=1005', 'rate limit for ***'),
        ]
        with mock.patch.object(LNG, 'get_context_lang', return_value='en'), \
                mock.patch.object(push.requests, 'post', return_value=self.response) as post:
            for result, expected_code, expected_msg in cases:
                self.response.json.return_value = result
                with self.subTest(result=result), self.assertRaises(ValueError) as error:
                    self.send(9, {'spt': 'SPT_demo'})
                text = str(error.exception)
                self.assertIn('did not confirm', text)
                self.assertIn(expected_code, text)
                if expected_msg:
                    self.assertIn(expected_msg, text)
                self.assertNotIn('SPT_demo', text)
                self.assertNotIn('SPT_other', text)

            self.response.json.side_effect = ValueError('bad json near SPT_demo')
            with self.assertRaises(ValueError) as error:
                self.send(9, {'spt': 'SPT_demo'})
            self.assertIn('invalid response', str(error.exception))
            self.assertIn('bad json near ***', str(error.exception))
            self.assertNotIn('SPT_demo', str(error.exception))
            self.assertIsNone(error.exception.__cause__)
            self.assertTrue(error.exception.__suppress_context__)

            self.response.json.reset_mock()
            self.response.status_code = 307
            self.response.text = 'redirect to SPT_demo'
            with self.assertRaises(ValueError) as error:
                self.send(9, {'spt': 'SPT_demo'})
            self.assertIn('HTTP 307', str(error.exception))
            self.assertNotIn('redirect to', str(error.exception))
            self.assertNotIn('SPT_demo', str(error.exception))
            self.response.json.assert_not_called()

            self.response.status_code = 502
            self.response.text = 'Bad Gateway for SPT_demo'
            with self.assertRaises(ValueError) as error:
                self.send(9, {'spt': 'SPT_demo'})
            self.assertIn('HTTP 502: Bad Gateway for ***', str(error.exception))
            self.assertNotIn('SPT_demo', str(error.exception))

            post.side_effect = push.requests.Timeout('timed out sending SPT_demo')
            with self.assertRaises(ValueError) as error:
                self.send(9, {'spt': 'SPT_demo'})
            self.assertIn('request failed', str(error.exception))
            self.assertIn('timed out sending ***', str(error.exception))
            self.assertNotIn('SPT_demo', str(error.exception))
            self.assertIsNone(error.exception.__cause__)
            self.assertTrue(error.exception.__suppress_context__)

    def test_service_errors_and_empty_pushdeer_targets_are_failures(self):
        cases = [(7, {'token': 'test'}, {'code': 400, 'msg': 'invalid token'}, 'invalid token'),
                 (8, {'pushkey': 'test'}, {'code': 1, 'error': 'invalid pushkey'}, 'invalid pushkey'),
                 (8, {'pushkey': 'test'}, {'code': 0, 'content': {'result': []}}, 'PushDeer delivery failed'),
                 (8, {'pushkey': 'test'}, {'code': 0}, 'PushDeer delivery failed'),
                 (8, {'pushkey': 'test'}, {'code': 0, 'content': {'result': 'invalid'}}, 'PushDeer delivery failed')]
        for method, params, response, message in cases:
            with self.subTest(response=response), mock.patch.object(push.requests, 'post', return_value=self.response):
                self.response.json.return_value = response
                with self.assertRaisesRegex(ValueError, message):
                    self.send(method, params)

    def test_http_malformed_response_and_timeout_failures(self):
        for method, params in ((7, {'token': 'test'}), (8, {'pushkey': 'test'})):
            with self.subTest(method=method), mock.patch.object(push.requests, 'post', return_value=self.response) as post:
                self.response.status_code = 503
                with self.assertRaisesRegex(ValueError, 'HTTP 503'):
                    self.send(method, params)
                self.response.status_code = 200
                self.response.json.return_value = []
                with self.assertRaisesRegex(ValueError, 'Invalid push service response'):
                    self.send(method, params)
                post.side_effect = push.requests.Timeout('request timed out')
                with self.assertRaises(push.requests.Timeout):
                    self.send(method, params)


class ServerChanNotificationTest(unittest.TestCase):
    def setUp(self):
        self.title = 'TaoSync 同步完成'
        self.content = '同步详情：成功 3，失败 0'
        self.response = mock.Mock(status_code=200)
        self.response.json.return_value = {'code': 0, 'message': '', 'data': {}}

    def send(self, send_key):
        notifyService.sendNotify(
            {'method': 1, 'params': json.dumps({'sendKey': send_key})},
            self.title,
            self.content,
        )

    def test_serverchan_max_routing_preserves_case_and_trims_whitespace(self):
        cases = (
            (
                'scx-12345-AbCdEfGhIjKlMnOpQrStUvWx',
                'https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send',
            ),
            (
                '  scx-12345-AbCdEfGhIjKlMnOpQrStUvWx \n',
                'https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send',
            ),
            (
                'scx-12345678901234567890-XyZ',
                'https://12345678901234567890.max.ft07.com/scx-12345678901234567890-XyZ.send',
            ),
        )
        for key, expected_url in cases:
            with self.subTest(key=key), mock.patch.object(sc.requests, 'post', return_value=self.response) as post:
                self.send(key)
                post.assert_called_once_with(
                    expected_url,
                    json={'title': self.title, 'desp': self.content, 'tags': 'TaoSync'},
                    headers={'Content-Type': 'application/json;charset=utf-8'},
                    timeout=(10, 30),
                )

    def test_serverchan_sc3_and_turbo_routing(self):
        cases = (
            (
                'sctp12345tAbCdEf',
                'https://12345.push.ft07.com/send/sctp12345tAbCdEf.send',
                {'title': self.title, 'desp': self.content, 'tags': 'TaoSync'},
            ),
            (
                '  sctp12345tAbCdEf  ',
                'https://12345.push.ft07.com/send/sctp12345tAbCdEf.send',
                {'title': self.title, 'desp': self.content, 'tags': 'TaoSync'},
            ),
            (
                'SCT12345TAbCdEf',
                'https://sctapi.ftqq.com/SCT12345TAbCdEf.send',
                {'title': self.title, 'desp': self.content},
            ),
            (
                '  SCT12345TAbCdEf  ',
                'https://sctapi.ftqq.com/SCT12345TAbCdEf.send',
                {'title': self.title, 'desp': self.content},
            ),
            (
                'SCX-12345-AbCdEf',
                'https://sctapi.ftqq.com/SCX-12345-AbCdEf.send',
                {'title': self.title, 'desp': self.content},
            ),
        )
        for key, expected_url, expected_payload in cases:
            with self.subTest(key=key), mock.patch.object(sc.requests, 'post', return_value=self.response) as post:
                self.send(key)
                post.assert_called_once_with(
                    expected_url,
                    json=expected_payload,
                    headers={'Content-Type': 'application/json;charset=utf-8'},
                    timeout=(10, 30),
                )

    def test_invalid_serverchan_keys_fail_without_fallback_or_key_leak(self):
        invalid_keys = (
            'scx-0-abc',
            'scx-01-abc',
            'scx-abc-def',
            'scx-1-',
            'scx-1',
            'scx-',
            'scx-123456789012345678901-abc',
            '  scx-0-abc  ',
            'sctpabc',
            'sctp12345',
            '',
            '   ',
            None,
            123,
        )
        for key in invalid_keys:
            notify = {'method': 1, 'params': json.dumps({'sendKey': key})}
            with self.subTest(key=key), \
                    mock.patch.object(notifyService.notifyMapper, 'addNotify') as add, \
                    mock.patch.object(notifyService.notifyMapper, 'editNotify') as edit, \
                    mock.patch.object(sc.requests, 'post') as post:
                for action in (notifyService.addNewNotify, notifyService.editNotify):
                    with self.assertRaises(ValueError) as save_ctx:
                        action(notify)
                    msg = str(save_ctx.exception)
                    if isinstance(key, str) and key.strip():
                        self.assertNotIn(key.strip(), msg)
                    self.assertNotIn('sctapi.ftqq.com', msg)
                with self.assertRaises(ValueError) as send_ctx:
                    self.send(key)
                msg = str(send_ctx.exception)
                if isinstance(key, str) and key.strip():
                    self.assertNotIn(key.strip(), msg)
                self.assertNotIn('sctapi.ftqq.com', msg)
                add.assert_not_called()
                edit.assert_not_called()
                post.assert_not_called()

    def test_serverchan_response_errors_handle_message_and_error_fields(self):
        with mock.patch.object(sc.requests, 'post', return_value=self.response):
            self.response.json.return_value = {'code': 10001, 'message': 'invalid max key'}
            with self.assertRaisesRegex(Exception, 'invalid max key'):
                self.send('scx-12345-AbCdEfGhIjKlMnOpQrStUvWx')
            self.response.json.return_value = {'code': 20001, 'error': 'bad turbo key'}
            with self.assertRaisesRegex(Exception, 'bad turbo key'):
                self.send('SCT12345TAbCdEf')
            self.response.status_code = 502
            self.response.text = 'Bad Gateway'
            with self.assertRaisesRegex(Exception, 'Bad Gateway'):
                self.send('scx-12345-AbCdEfGhIjKlMnOpQrStUvWx')

    def test_serverchan_network_and_http_errors_redact_sendkey(self):
        secret = 'scx-12345-TOPSECRETKEY999'
        conn_err = sc.requests.ConnectionError(
            f"HTTPSConnectionPool(host='12345.max.ft07.com', port=443): "
            f"Max retries exceeded with url: /{secret}.send (Caused by TimeoutError)"
        )
        with mock.patch.object(sc.requests, 'post', side_effect=conn_err):
            with self.assertRaises(RuntimeError) as ctx:
                self.send(secret)
            self.assertNotIn(secret, str(ctx.exception))
            self.assertIn('/***.send', str(ctx.exception))
            self.assertIsNone(ctx.exception.__cause__)
            self.assertTrue(ctx.exception.__suppress_context__)

        with mock.patch.object(sc.requests, 'post', return_value=self.response):
            self.response.status_code = 500
            self.response.text = f'upstream rejected {secret}'
            with self.assertRaises(Exception) as http_ctx:
                self.send(secret)
            self.assertNotIn(secret, str(http_ctx.exception))
            self.assertIn('***', str(http_ctx.exception))

            self.response.status_code = 200
            self.response.json.return_value = {'code': 1, 'message': f'bad token {secret}'}
            with self.assertRaises(Exception) as api_ctx:
                self.send(secret)
            self.assertNotIn(secret, str(api_ctx.exception))
            self.assertIn('***', str(api_ctx.exception))


if __name__ == '__main__':
    unittest.main()
