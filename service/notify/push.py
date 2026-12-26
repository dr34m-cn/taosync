import re

import requests

from common.LNG import G

from service.notify.custom import httpUrl


PUSHPLUS_URL = 'https://www.pushplus.plus/send'
PUSHDEER_URL = 'https://api2.pushdeer.com/message/push'
WXPUSHER_URL = 'https://wxpusher.zjiecode.com/api/send/message/simple-push'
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
    value = params.get('spt')
    if not isinstance(value, str) or not re.fullmatch(r'SPT_[a-zA-Z0-9_-]+', value.strip()):
        raise ValueError(G('notify_invalid_wxpusher_spt'))
    return value.strip()


def sendWxPusher(params, message, timeout):
    data = {'spt': wxPusherSpt(params), 'content': message, 'contentType': 1}
    try:
        response = requests.post(WXPUSHER_URL, json=data, timeout=timeout, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError
        result = response.json()
    except (requests.RequestException, ValueError, RecursionError):
        # Do not include the remote response or request details in logs.
        raise ValueError(G('notify_wxpusher_request_failed')) from None

    def accepted(item):
        return isinstance(item, dict) and item.get('code') == 1000 and item.get('success', True) is True

    if not accepted(result):
        raise ValueError(G('notify_wxpusher_not_accepted'))
    targets = result.get('data')
    if not isinstance(targets, list) or len(targets) != 1 or not accepted(targets[0]):
        raise ValueError(G('notify_wxpusher_not_accepted'))
