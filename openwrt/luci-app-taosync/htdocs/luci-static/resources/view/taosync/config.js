'use strict';
'require dom';
'require form';
'require fs';
'require poll';
'require rpc';
'require uci';
'require ui';
'require view';

var callServiceList = rpc.declare({
	object: 'service',
	method: 'list',
	params: ['name'],
	expect: { '': {} }
});

var callResetPassword = rpc.declare({
	object: 'luci.taosync',
	method: 'resetPassword',
	params: ['password'],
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

function execInitScript(action) {
	return L.resolveDefault(fs.exec('/etc/init.d/taosync', [action]), null);
}

function copyTextToClipboard(text) {
	if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
		return navigator.clipboard.writeText(text).then(function () {
			return true;
		}).catch(function () {
			return fallbackCopyText(text);
		});
	}
	return Promise.resolve(fallbackCopyText(text));
}

function fallbackCopyText(text) {
	try {
		var ta = document.createElement('textarea');
		ta.value = text;
		ta.setAttribute('readonly', '');
		ta.style.position = 'fixed';
		ta.style.top = '-9999px';
		ta.style.left = '-9999px';
		document.body.appendChild(ta);
		ta.select();
		var ok = document.execCommand('copy');
		document.body.removeChild(ta);
		return Boolean(ok);
	} catch (e) {
		return false;
	}
}

function formatHostForUrl(hostname) {
	var host = hostname || '127.0.0.1';
	if (host.indexOf(':') !== -1 && host.charAt(0) !== '[') {
		return '[' + host + ']';
	}
	return host;
}

function translateResetError(res) {
	var code = res && res.code;
	if (code === 'db_not_found') {
		return _('TaoSync database has not been initialized yet. Enable and start TaoSync first.');
	}
	if (code === 'invalid_password') {
		return _('Invalid password format. Use 1 to 128 printable characters without control characters.');
	}
	if (code === 'binary_missing') {
		return _('TaoSync executable not found.');
	}
	return (res && res.error) || _('Failed to reset administrator password.');
}

function renderStatusContent(isRunning, port, onResetClick) {
	var items = [];
	if (isRunning) {
		var webUrl = 'http://' + formatHostForUrl(window.location.hostname) + ':' + port + '/';
		items.push(E('strong', { style: 'color:green;margin-right:12px;' }, [
			_('TaoSync'), ' ', _('RUNNING')
		]));
		items.push(E('a', {
			class: 'btn cbi-button cbi-button-apply',
			style: 'margin-right:8px;',
			href: webUrl,
			target: '_blank',
			rel: 'noopener noreferrer'
		}, _('Open Web Interface')));
	} else {
		items.push(E('strong', { style: 'color:red;margin-right:12px;' }, [
			_('TaoSync'), ' ', _('NOT RUNNING')
		]));
	}
	items.push(E('button', {
		type: 'button',
		class: 'btn cbi-button cbi-button-action',
		click: onResetClick
	}, _('Reset Admin Password')));
	return items;
}

return view.extend({
	load: function () {
		return Promise.all([
			uci.load('taosync'),
			getServiceStatus()
		]);
	},

	_updateStatus: function (running) {
		if (!this._statusEl || !this._statusEl.isConnected) {
			return running;
		}
		var currentPort = uci.get('taosync', 'main', 'port') || this._initialPort || '8023';
		dom.content(this._statusEl, renderStatusContent(running, currentPort, this._onResetClick));
		return running;
	},

	_openResetPasswordModal: function () {
		var self = this;
		var visible = false;
		var inputEl = E('input', {
			type: 'password',
			class: 'cbi-input-text',
			style: 'width:100%;max-width:340px;',
			autocomplete: 'new-password',
			placeholder: _('Leave blank to generate a random password')
		});
		var toggleBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button',
			style: 'margin-left:6px;',
			click: function () {
				visible = !visible;
				inputEl.type = visible ? 'text' : 'password';
				dom.content(toggleBtn, visible ? _('Hide') : _('Show'));
			}
		}, _('Show'));
		var errorEl = E('div', {
			style: 'color:#c00;margin-top:8px;display:none;'
		});
		var cancelBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button',
			click: ui.hideModal
		}, _('Cancel'));
		var confirmBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button cbi-button-negative',
			style: 'margin-left:8px;',
			click: function () {
				errorEl.style.display = 'none';
				dom.content(errorEl, '');
				inputEl.disabled = true;
				toggleBtn.disabled = true;
				cancelBtn.disabled = true;
				confirmBtn.disabled = true;
				dom.content(confirmBtn, _('Resetting...'));

				L.resolveDefault(callResetPassword(inputEl.value || ''), null).then(function (res) {
					if (!res || !res.ok) {
						inputEl.disabled = false;
						toggleBtn.disabled = false;
						cancelBtn.disabled = false;
						confirmBtn.disabled = false;
						dom.content(confirmBtn, _('Confirm Reset'));
						dom.content(errorEl, translateResetError(res));
						errorEl.style.display = 'block';
						return;
					}
					getServiceStatus().then(function (running) {
						self._updateStatus(running);
					});
					self._showResetResultModal(res);
				});
			}
		}, _('Confirm Reset'));

		ui.showModal(_('Reset Admin Password'), [
			E('p', {}, _('Reset the primary administrator password. Leave blank to generate a random password. Existing login sessions will be invalidated and a running service will restart automatically.')),
			E('div', { style: 'display:flex;align-items:center;margin:10px 0;' }, [
				inputEl,
				toggleBtn
			]),
			errorEl,
			E('div', { class: 'right', style: 'margin-top:16px;' }, [
				cancelBtn,
				confirmBtn
			])
		]);
	},

	_showResetResultModal: function (res) {
		var copyFeedbackEl = E('span', { style: 'margin-left:8px;font-size:12px;' });
		var copyBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button cbi-button-action',
			style: 'margin-left:8px;',
			click: function () {
				copyTextToClipboard(res.password || '').then(function (ok) {
					dom.content(copyFeedbackEl, ok ? _('Copied') : _('Copy failed, please copy manually.'));
				});
			}
		}, _('Copy Password'));

		ui.showModal(_('Reset Admin Password'), [
			E('p', { style: 'color:green;font-weight:bold;' }, _('Administrator password has been reset.')),
			E('p', {}, [
				E('strong', {}, _('Username') + ': '),
				E('code', {}, res.userName || 'admin')
			]),
			E('div', { style: 'display:flex;align-items:center;flex-wrap:wrap;gap:4px;margin:8px 0;' }, [
				E('strong', {}, _('New Password') + ': '),
				E('code', {
					style: 'padding:4px 8px;background:rgba(127,127,127,0.15);border-radius:4px;user-select:all;'
				}, res.password || ''),
				copyBtn,
				copyFeedbackEl
			]),
			E('p', { style: 'font-size:12px;opacity:0.85;' }, _('Save this password now. It will not be shown again after closing this dialog.')),
			E('div', { class: 'right', style: 'margin-top:16px;' }, [
				E('button', {
					type: 'button',
					class: 'btn cbi-button cbi-button-positive',
					click: ui.hideModal
				}, _('Close'))
			])
		]);
	},

	_syncServiceState: function (allowRestartWhenStopped) {
		var self = this;
		return uci.load('taosync').then(function () {
			var enabled = uci.get('taosync', 'main', 'enabled') === '1';
			return execInitScript('reload').then(function () {
				return getServiceStatus().then(function (running) {
					if (allowRestartWhenStopped && enabled && !running) {
						return execInitScript('restart').then(getServiceStatus);
					}
					return running;
				});
			});
		}).then(function (running) {
			return self._updateStatus(running);
		});
	},

	handleSaveApply: function (ev, mode) {
		var self = this;
		return this.handleSave(ev).then(function () {
			return uci.changes().then(function (changes) {
				var hasChanges = changes && Object.keys(changes).some(function (key) {
					return Array.isArray(changes[key]) && changes[key].length > 0;
				});
				if (hasChanges) {
					return ui.changes.apply(mode == '0');
				}
				return self._syncServiceState(true);
			});
		});
	},

	render: function (data) {
		var self = this;
		var isRunning = data[1];
		var port = uci.get('taosync', 'main', 'port') || '8023';
		this._initialPort = port;
		this._onResetClick = function () {
			self._openResetPasswordModal();
		};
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
				renderStatusContent(isRunning, port, self._onResetClick));
			self._statusEl = statusEl;
			poll.add(function () {
				return getServiceStatus().then(function (running) {
					self._updateStatus(running);
				});
			});
			return statusEl;
		};

		if (!this._uciAppliedHandler) {
			this._uciAppliedHandler = function () {
				self._syncServiceState(false);
			};
			document.addEventListener('uci-applied', this._uciAppliedHandler);
		}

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
