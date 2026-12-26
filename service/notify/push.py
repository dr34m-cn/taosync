import re
from urllib.parse import quote

import requests

from common.LNG import G

from service.notify.custom import httpUrl


PUSHPLUS_URL = 'https://www.pushplus.plus/send'
PUSHDEER_URL = 'https://api2.pushdeer.com/message/push'
WXPUSHER_URL = 'https://wxpusher.zjiecode.com/api/send/message/simple-push'
WXPUSHER_SPT_RE = re.compile(r'SPT_[a-zA-Z0-9_-]+')
WXPUSHER_SUMMARY_MAX_CHARS = 100
WXPUSHER_CONTENT_MAX_CHARS = 40000
WXPUSHER_CONTENT_MAX_BYTES = 60000
WXPUSHER_ERROR_DETAIL_MAX_CHARS = 300
PUSHPLUS_TEMPLATES = ('html', 'txt', 'json', 'markdown', 'cloudMonitor', 'jenkins', 'route', 'pay')
PUSHPLUS_CHANNELS = ('wechat', 'webhook', 'cp', 'mail', 'sms')


def requiredText(params, key, label):
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} is required')
    return value.strip()


def pushPlusData(params, title='', content=''):
    data = {
        'token': requiredText(params, 'token', 'pushPlus Token'),
        'title': title,
        'content': content,
        'template': params.get('template') or 'html',
        'channel': params.get('channel') or 'wechat',
    }
    if data['template'] not in PUSHPLUS_TEMPLATES:
        raise ValueError('Unsupported pushPlus template')
    if data['channel'] not in PUSHPLUS_CHANNELS:
        raise ValueError('Unsupported pushPlus channel')
    for key in ('topic', 'webhook', 'callbackUrl', 'to'):
        value = params.get(key)
        if value not in (None, ''):
            if not isinstance(value, str):
                raise ValueError(f'pushPlus {key} must be text')
            if value.strip():
                data[key] = value.strip()
    if data.get('callbackUrl'):
        httpUrl(data['callbackUrl'])
    return data


def pushDeerUrl(params):
    requiredText(params, 'pushkey', 'PushDeer PushKey')
    url = params.get('url') or PUSHDEER_URL
    if not isinstance(url, str):
        raise ValueError('An HTTP(S) URL is required')
    return httpUrl(url.strip() or PUSHDEER_URL)


def responseResult(response):
    if not 200 <= response.status_code < 300:
        raise ValueError(f'HTTP {response.status_code}: {response.text}')
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError('Invalid push service response')
    return result


def sendPushPlus(params, title, content, timeout):
    data = pushPlusData(params, title, content)
    result = responseResult(requests.post(PUSHPLUS_URL, json=data, timeout=timeout))
    if result.get('code') != 200:
        raise ValueError(result.get('msg') or 'pushPlus delivery failed')


def sendPushDeer(params, title, content, timeout):
    url = pushDeerUrl(params)
    data = {'pushkey': requiredText(params, 'pushkey', 'PushDeer PushKey'),
            'text': title, 'desp': content, 'type': 'markdown'}
    result = responseResult(requests.post(url, data=data, timeout=timeout))
    details = result.get('content')
    targets = details.get('result') if isinstance(details, dict) else None
    if result.get('code') != 0 or not isinstance(targets, list) or not targets:
        raise ValueError(result.get('error') or result.get('msg') or 'PushDeer delivery failed')


def wxPusherSpt(params):
    value = params.get('spt') if isinstance(params, dict) else None
    if not isinstance(value, str) or not WXPUSHER_SPT_RE.fullmatch(value.strip()):
        raise ValueError(G('notify_invalid_wxpusher_spt'))
    return value.strip()


def _redactWxPusherText(text, spt=''):
    result = str(text or '').strip()
    if not result:
        return ''
    if spt:
        encoded = quote(spt, safe='')
        for needle in (spt, encoded, encoded.lower()):
            if needle:
                result = result.replace(needle, '***')
    result = WXPUSHER_SPT_RE.sub('SPT_***', result)
    result = re.sub(r'\s+', ' ', result).strip()
    if len(result) > WXPUSHER_ERROR_DETAIL_MAX_CHARS:
        result = result[:WXPUSHER_ERROR_DETAIL_MAX_CHARS - 1].rstrip() + '…'
    return result


def _truncateText(text, maxChars, maxBytes=None):
    text = str(text or '')
    suffix = '…'
    truncated = False
    if len(text) > maxChars:
        text = text[:maxChars - len(suffix)]
        truncated = True
    if maxBytes is not None:
        suffixBytes = len(suffix.encode('utf-8'))
        limit = maxBytes - suffixBytes if truncated else maxBytes
        encoded = text.encode('utf-8')
        if len(encoded) > limit:
            text = encoded[:maxBytes - suffixBytes].decode('utf-8', errors='ignore')
            truncated = True
    return (text.rstrip() + suffix) if truncated else text


def _wxPusherError(baseKey, detail=''):
    base = G(baseKey)
    return f'{base}: {detail}' if detail else base


def _wxPusherResultDetail(item, spt):
    if not isinstance(item, dict):
        return ''
    parts = []
    if item.get('code') is not None:
        parts.append(f"code={item['code']}")
    if item.get('success') is False:
        parts.append('success=false')
    for key in ('msg', 'status'):
        message = _redactWxPusherText(item.get(key), spt)
        if message:
            parts.append(message)
            break
    return ', '.join(parts)


def sendWxPusher(params, title, content, timeout):
    spt = wxPusherSpt(params)
    titleText = str(title or '').strip()
    contentText = str(content or '').strip()
    if titleText and contentText:
        body = f'{titleText}\n\n{contentText}'
    else:
        body = contentText or titleText
    body = _truncateText(body, WXPUSHER_CONTENT_MAX_CHARS, WXPUSHER_CONTENT_MAX_BYTES)
    data = {'spt': spt, 'content': body, 'contentType': 1}
    if titleText:
        data['summary'] = _truncateText(titleText, WXPUSHER_SUMMARY_MAX_CHARS)

    try:
        response = requests.post(WXPUSHER_URL, json=data, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        detail = _redactWxPusherText(exc, spt)
        raise ValueError(_wxPusherError('notify_wxpusher_request_failed', detail)) from None

    if response.status_code != 200:
        rawBody = '' if 300 <= response.status_code < 400 else (
            response.text if isinstance(getattr(response, 'text', None), str) else ''
        )
        bodyDetail = _redactWxPusherText(rawBody, spt)
        detail = f'HTTP {response.status_code}: {bodyDetail}' if bodyDetail else f'HTTP {response.status_code}'
        raise ValueError(_wxPusherError('notify_wxpusher_request_failed', detail))

    try:
        result = response.json()
    except (ValueError, RecursionError) as exc:
        detail = _redactWxPusherText(exc, spt)
        raise ValueError(_wxPusherError('notify_wxpusher_request_failed', detail)) from None

    def accepted(item):
        return isinstance(item, dict) and item.get('code') == 1000 and item.get('success', True) is True

    if not accepted(result):
        detail = _wxPusherResultDetail(result, spt)
        raise ValueError(_wxPusherError('notify_wxpusher_not_accepted', detail))
    targets = result.get('data')
    if not isinstance(targets, list) or len(targets) != 1 or not accepted(targets[0]):
        if isinstance(targets, list) and len(targets) == 1:
            detail = _wxPusherResultDetail(targets[0], spt)
        else:
            parts = []
            if isinstance(targets, list):
                parts.append(f'targets={len(targets)}')
            msg = _redactWxPusherText(result.get('msg'), spt)
            if msg:
                parts.append(msg)
            detail = ', '.join(parts)
        raise ValueError(_wxPusherError('notify_wxpusher_not_accepted', detail))
