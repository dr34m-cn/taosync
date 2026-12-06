'use strict';
'require dom';
'require poll';
'require rpc';
'require view';

var callGetLogs = rpc.declare({
	object: 'luci.taosync',
	method: 'getLogs',
	params: ['source', 'file', 'lines'],
	expect: { '': {} }
});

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

return view.extend({
	handleSave: null,
	handleSaveApply: null,
	handleReset: null,

	load: function () {
		return L.resolveDefault(callGetLogs('file', '', 200), {
			ok: false,
			source: 'file',
			files: [],
			file: '',
			path: '',
			content: ''
		});
	},

	render: function (initialData) {
		var requestId = 0;
		var state = {
			source: (initialData && initialData.source) || 'file',
			file: (initialData && initialData.file) || '',
			lines: (initialData && initialData.lines) || 200,
			content: (initialData && initialData.content) || ''
		};

		var sourceSelect = E('select', {
			class: 'cbi-input-select',
			style: 'width:auto;min-width:160px;',
			change: function () {
				state.source = sourceSelect.value;
				fileWrap.style.display = state.source === 'file' ? '' : 'none';
				refreshLogs(true, true);
			}
		}, [
			E('option', { value: 'file', selected: state.source === 'file' ? 'selected' : null }, _('Application Log (Data Directory)')),
			E('option', { value: 'syslog', selected: state.source === 'syslog' ? 'selected' : null }, _('System Log (logread)'))
		]);

		var fileSelect = E('select', {
			class: 'cbi-input-select',
			style: 'width:auto;min-width:170px;',
			change: function () {
				state.file = fileSelect.value;
				refreshLogs(true, true);
			}
		});

		var fileWrap = E('span', {
			style: 'display:' + (state.source === 'file' ? '' : 'none') + ';'
		}, [
			E('label', { style: 'margin-right:6px;' }, _('Log File')),
			fileSelect
		]);

		var linesSelect = E('select', {
			class: 'cbi-input-select',
			style: 'width:auto;min-width:90px;',
			change: function () {
				state.lines = parseInt(linesSelect.value, 10) || 200;
				refreshLogs(true, true);
			}
		}, [
			E('option', { value: '100', selected: state.lines === 100 ? 'selected' : null }, '100'),
			E('option', { value: '200', selected: state.lines === 200 ? 'selected' : null }, '200'),
			E('option', { value: '500', selected: state.lines === 500 ? 'selected' : null }, '500')
		]);

		var autoRefreshCheckbox = E('input', {
			type: 'checkbox',
			style: 'margin-right:4px;vertical-align:middle;'
		});

		var copyFeedbackEl = E('span', {
			style: 'font-size:12px;margin-left:4px;'
		});

		var refreshBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button cbi-button-action',
			click: function () {
				refreshLogs(true);
			}
		}, _('Refresh'));

		var copyBtn = E('button', {
			type: 'button',
			class: 'btn cbi-button',
			click: function () {
				copyTextToClipboard(state.content || '').then(function (ok) {
					dom.content(copyFeedbackEl, ok ? _('Copied') : _('Copy failed, please copy manually.'));
				});
			}
		}, _('Copy Logs'));

		var pathInfoEl = E('div', {
			style: 'font-size:12px;opacity:0.8;margin:6px 0 8px 0;word-break:break-all;'
		});

		var textareaEl = E('textarea', {
			id: 'taosync_log_view',
			readonly: 'readonly',
			wrap: 'off',
			rows: 26,
			style: 'width:100%;font-family:monospace;font-size:12px;line-height:1.45;resize:vertical;box-sizing:border-box;'
		});

		function populateFiles(files, selectedFile) {
			var list = Array.isArray(files) ? files : [];
			var opts = [];
			if (!list.length) {
				opts.push(E('option', { value: '' }, _('No log files found')));
				fileSelect.disabled = true;
			} else {
				fileSelect.disabled = false;
				for (var i = 0; i < list.length; i++) {
					opts.push(E('option', {
						value: list[i],
						selected: list[i] === selectedFile ? 'selected' : null
					}, list[i]));
				}
			}
			dom.content(fileSelect, opts);
		}

		function applyLogData(data, scrollToBottom) {
			var res = data || {};
			var files = Array.isArray(res.files) ? res.files : [];
			state.file = res.file || (files.length ? files[0] : '');
			state.content = res.content || '';
			populateFiles(files, state.file);
			fileWrap.style.display = state.source === 'file' ? '' : 'none';
			pathInfoEl.textContent = _('Current Log Path') + ': ' + (res.path || res.logDir || '-');
			textareaEl.value = state.content || _('No log entries available.');
			if (scrollToBottom) {
				textareaEl.scrollTop = textareaEl.scrollHeight;
			}
		}

		function refreshLogs(scrollToBottom, selectionChanged) {
			var current = ++requestId;
			if (selectionChanged) {
				state.content = '';
				textareaEl.value = '';
			}
			dom.content(copyFeedbackEl, '');
			return L.resolveDefault(callGetLogs(state.source, state.file, state.lines), null).then(function (res) {
				if (current !== requestId) return;
				if (res && res.ok) {
					applyLogData(res, scrollToBottom);
				} else {
					state.content = '';
					textareaEl.value = _('Failed to load logs.');
				}
			});
		}

		applyLogData(initialData, true);

		poll.add(function () {
			if (!autoRefreshCheckbox.checked || !textareaEl.isConnected) {
				return;
			}
			var nearBottom = (textareaEl.scrollHeight - textareaEl.scrollTop - textareaEl.clientHeight) < 40;
			return refreshLogs(nearBottom);
		});

		return E('div', { class: 'cbi-map' }, [
			E('h2', {}, _('TaoSync') + ' - ' + _('Logs')),
			E('div', { class: 'cbi-map-descr' }, _('View TaoSync application logs in the configured data directory or system service logs.')),
			E('div', { class: 'cbi-section' }, [
				E('div', {
					style: 'display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:8px;'
				}, [
					E('span', {}, [
						E('label', { style: 'margin-right:6px;' }, _('Log Source')),
						sourceSelect
					]),
					fileWrap,
					E('span', {}, [
						E('label', { style: 'margin-right:6px;' }, _('Lines')),
						linesSelect
					]),
					E('label', { style: 'cursor:pointer;user-select:none;' }, [
						autoRefreshCheckbox,
						_('Auto Refresh')
					]),
					refreshBtn,
					copyBtn,
					copyFeedbackEl
				]),
				pathInfoEl,
				textareaEl
			])
		]);
	}
});
