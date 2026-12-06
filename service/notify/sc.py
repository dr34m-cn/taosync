import re
from urllib.parse import quote

import requests


MAX_KEY_RE = re.compile(r'^scx-([1-9][0-9]{0,19})-(.+)\Z')
SC3_KEY_RE = re.compile(r'^sctp(\d+)t')


def _redact_key(text, key):
    result = str(text or '')
    if not key:
        return result
    encoded = quote(key, safe='')
    for needle in (key, encoded, encoded.lower()):
        if needle:
            result = result.replace(needle, '***')
    return result


def buildUrl(sendKey):
    if not isinstance(sendKey, str) or not sendKey.strip():
        raise ValueError('ServerChan SendKey is required')
    key = sendKey.strip()
    if key.startswith('scx-'):
        match = MAX_KEY_RE.match(key)
        if match:
            uid = match.group(1)
            return f'https://{uid}.max.ft07.com/{key}.send', True
        raise ValueError('Invalid ServerChan Max sendkey format')
    if key.startswith('sctp'):
        match = SC3_KEY_RE.match(key)
        if match:
            num = match.group(1)
            return f'https://{num}.push.ft07.com/send/{key}.send', True
        raise ValueError('Invalid sendkey format for sctp')
    return f'https://sctapi.ftqq.com/{key}.send', False


def send(sendKey, title, timeout, content=''):
    url, supports_tags = buildUrl(sendKey)
    key = sendKey.strip()
    params = {
        'title': title,
        'desp': content
    }
    if supports_tags:
        params['tags'] = 'TaoSync'

    headers = {
        'Content-Type': 'application/json;charset=utf-8'
    }
    try:
        r = requests.post(url, json=params, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        redacted = _redact_key(exc, key)
        raise RuntimeError(redacted or 'ServerChan request failed') from None
    if not 200 <= r.status_code < 300:
        raise Exception(_redact_key(r.text, key))
    scRs = r.json()
    if not isinstance(scRs, dict):
        raise ValueError('Invalid ServerChan response')
    if scRs.get('code') != 0:
        raise Exception(_redact_key(scRs.get('error') or scRs.get('message') or 'ServerChan delivery failed', key))
