'use strict';
'require dom';
'require form';
'require poll';
'require rpc';
'require uci';
'require view';

var callServiceList = rpc.declare({
	object: 'service',
	method: 'list',
	params: ['name'],
	expect: { '': {} }
});

function getServiceStatus() {
	return L.resolveDefault(callServiceList('taosync'), {}).then(function (res) {
		try {
			return res.taosync.instances.taosync.running === true;
		} catch (e) {
			return false;
		}
	});
}

function formatHostForUrl(hostname) {
	var host = hostname || '127.0.0.1';
	if (host.indexOf(':') !== -1 && host.charAt(0) !== '[') {
		return '[' + host + ']';
	}
	return host;
}

function renderStatusContent(isRunning, port) {
	if (isRunning) {
		var webUrl = 'http://' + formatHostForUrl(window.location.hostname) + ':' + port + '/';
		return [
			E('strong', { style: 'color:green;margin-right:12px;' }, [
				_('TaoSync'), ' ', _('RUNNING')
			]),
			E('a', {
				class: 'btn cbi-button cbi-button-apply',
				href: webUrl,
				target: '_blank',
				rel: 'noopener noreferrer'
			}, _('Open Web Interface'))
		];
	}
	return [
		E('strong', { style: 'color:red;' }, [
			_('TaoSync'), ' ', _('NOT RUNNING')
		])
	];
}

return view.extend({
	load: function () {
		return Promise.all([
			uci.load('taosync'),
			getServiceStatus()
		]);
	},

	render: function (data) {
		var isRunning = data[1];
		var port = uci.get('taosync', 'main', 'port') || '8023';
		var m, s, o;

		m = new form.Map('taosync', _('TaoSync'),
			_('Multi-cloud and local file synchronization service with built-in WebUI.'));

		s = m.section(form.TypedSection, '_status');
		s.anonymous = true;
		s.cfgsections = function () {
			return ['_status'];
		};
		o = s.option(form.DummyValue, '_status');
		o.render = function () {
			var statusEl = E('div', { id: 'taosync_status', style: 'padding: 6px 0;' },
				renderStatusContent(isRunning, port));
			poll.add(function () {
				return getServiceStatus().then(function (running) {
					var currentPort = uci.get('taosync', 'main', 'port') || port;
					dom.content(statusEl, renderStatusContent(running, currentPort));
				});
			});
			return statusEl;
		};

		s = m.section(form.NamedSection, 'main', 'taosync', _('Settings'));
		s.addremove = false;
		s.anonymous = false;

		s.tab('basic', _('Basic Settings'));
		s.tab('advanced', _('Advanced Settings'));

		o = s.taboption('basic', form.Flag, 'enabled', _('Enable'));
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'port', _('HTTP Port'),
			_('Listening port for the TaoSync WebUI (default: 8023).'));
		o.datatype = 'port';
		o.default = '8023';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'data_dir', _('Data Directory'),
			_('Directory storing database, keys, config and logs (TAO_DATA_DIR). Placing this on external storage (e.g. /mnt/sda1/taosync) is recommended to preserve router flash.'));
		o.default = '/etc/taosync';
		o.rmempty = false;

		o = s.taboption('basic', form.Value, 'password', _('Initial Admin Password'),
			_('Optional initial password for the first database initialization. Leave blank to generate a random password (check system log via logread -e taosync or the log file inside Data Directory).'));
		o.password = true;
		o.rmempty = true;

		o = s.taboption('advanced', form.Value, 'expires', _('Session Expiry (days)'),
			_('Login session validity in days (default: 2).'));
		o.datatype = 'uinteger';
		o.default = '2';

		o = s.taboption('advanced', form.ListValue, 'log_level', _('File Log Level'));
		o.value('0', 'DEBUG (0)');
		o.value('1', 'INFO (1)');
		o.value('2', 'WARNING (2)');
		o.value('3', 'ERROR (3)');
		o.value('4', 'CRITICAL (4)');
		o.default = '1';

		o = s.taboption('advanced', form.ListValue, 'console_level', _('Console Log Level'));
		o.value('0', 'DEBUG (0)');
		o.value('1', 'INFO (1)');
		o.value('2', 'WARNING (2)');
		o.value('3', 'ERROR (3)');
		o.value('4', 'CRITICAL (4)');
		o.default = '2';

		o = s.taboption('advanced', form.Value, 'log_save', _('Log Retention (days)'),
			_('Number of days to keep log files. 0 keeps all logs.'));
		o.datatype = 'uinteger';
		o.default = '7';

		o = s.taboption('advanced', form.Value, 'task_save', _('Task Record Retention (days)'),
			_('Number of days to keep sync task records. 0 keeps all records.'));
		o.datatype = 'uinteger';
		o.default = '0';

		o = s.taboption('advanced', form.Value, 'task_timeout', _('Task Timeout (hours)'),
			_('Maximum execution time per sync task in hours. 0 means unlimited.'));
		o.datatype = 'uinteger';
		o.default = '72';

		o = s.taboption('advanced', form.Value, 'tz', _('Timezone'),
			_('IANA timezone name used for scheduled jobs and logs (default: Asia/Shanghai).'));
		o.default = 'Asia/Shanghai';

		return m.render();
	}
});
