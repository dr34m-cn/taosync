"""Upload release artifacts to CNB Releases and enforce per-channel version retention."""
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apiServer.trust_manifest import (
    DEV_DOWNLOAD_RETENTION,
    LABEL,
    STABLE_DOWNLOAD_RETENTION,
    is_stable_version,
    natural_version_key,
    parse_version,
    stable_version_key,
)

API_BASE = 'https://api.cnb.cool'
KEEP_STABLE = STABLE_DOWNLOAD_RETENTION
KEEP_DEV = DEV_DOWNLOAD_RETENTION
PAGE_SIZE = 100
MAX_PAGES = 50
API_TIMEOUT = 60
UPLOAD_TIMEOUT = 300
MAX_RETRIES = 4
USER_AGENT = 'TaoSync-CNBPublisher/1.0'
CNB_API_ACCEPT = 'application/vnd.cnb.api+json'
REPO_SLUG = re.compile(r'^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+$')
RETRYABLE_STATUS_CODES = frozenset({408, 429, 499, 500, 502, 503, 504})


def normalize_repo_slug(repo):
    if not isinstance(repo, str):
        raise ValueError('CNB_REPO is required (format: org/repo)')
    cleaned = repo.strip()
    if cleaned.startswith(('https://', 'http://')):
        parsed = urllib.parse.urlsplit(cleaned)
        cleaned = parsed.path
    cleaned = cleaned.strip('/')
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    parts = cleaned.split('/')
    if not REPO_SLUG.fullmatch(cleaned) or any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'Invalid CNB repository slug: {repo!r}')
    return cleaned


def classify_version(version):
    if (
        not isinstance(version, str)
        or not LABEL.fullmatch(version)
        or version.lower() == 'dev'
        or '..' in version
        or parse_version(version) is None
    ):
        raise ValueError(f'Invalid release version: {version!r}')
    return 'stable' if is_stable_version(version) else 'dev'


def select_retention_state(
    releases,
    *,
    current_version=None,
    keep_stable=KEEP_STABLE,
    keep_dev=KEEP_DEV,
):
    stable_versions = {}
    dev_versions = {}

    for item in releases:
        if not isinstance(item, dict) or item.get('draft'):
            continue
        tag = item.get('tag_name')
        if (
            not isinstance(tag, str)
            or not LABEL.fullmatch(tag)
            or tag.lower() == 'dev'
            or '..' in tag
            or parse_version(tag) is None
        ):
            continue
        stamp = str(item.get('published_at') or item.get('created_at') or item.get('updated_at') or '')
        release_id = str(item.get('id') or '').strip()
        bucket = stable_versions if is_stable_version(tag) else dev_versions
        entry = bucket.setdefault(tag, {'stamp': '', 'ids': []})
        if stamp > entry['stamp']:
            entry['stamp'] = stamp
        if release_id and release_id not in entry['ids']:
            entry['ids'].append(release_id)

    if current_version:
        classify_version(current_version)
        if is_stable_version(current_version):
            stable_versions.setdefault(current_version, {'stamp': '', 'ids': []})
        else:
            dev_versions.setdefault(current_version, {'stamp': '', 'ids': []})

    stable_ordered = sorted(
        stable_versions,
        key=lambda ver: (stable_version_key(ver), stable_versions[ver]['stamp'], ver),
        reverse=True,
    )
    current_dev = current_version if current_version and not is_stable_version(current_version) else None
    dev_ordered = sorted(
        dev_versions,
        key=lambda ver: (ver == current_dev, dev_versions[ver]['stamp'], natural_version_key(ver), ver),
        reverse=True,
    )

    kept_stable = stable_ordered[:keep_stable]
    kept_dev = dev_ordered[:keep_dev]
    pruned = []
    for ver in stable_ordered[keep_stable:]:
        for release_id in stable_versions[ver]['ids']:
            pruned.append({'id': release_id, 'tag_name': ver, 'channel': 'stable'})
    for ver in dev_ordered[keep_dev:]:
        for release_id in dev_versions[ver]['ids']:
            pruned.append({'id': release_id, 'tag_name': ver, 'channel': 'dev'})

    present_versions = kept_stable + kept_dev
    return pruned, present_versions


def _ensure_https_url(url, *, allowed_netlocs=None):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != 'https' or not parsed.netloc:
        raise ValueError(f'Refused non-HTTPS URL: {url!r}')
    if allowed_netlocs is not None:
        allowed = {host.lower() for host in allowed_netlocs}
        if parsed.netloc.lower() not in allowed:
            raise ValueError(f'Refused unexpected host in URL: {parsed.netloc!r}')
    return url


def _build_verify_url(api_base, verify_url):
    if not isinstance(verify_url, str) or not verify_url.strip():
        raise ValueError('CNB asset upload response missing verify_url')
    base_netloc = urllib.parse.urlsplit(api_base).netloc.lower()
    allowed_netlocs = {base_netloc}
    if base_netloc.startswith('api.'):
        allowed_netlocs.add(base_netloc[4:])
    resolved = urllib.parse.urljoin(api_base.rstrip('/') + '/', verify_url.strip())
    _ensure_https_url(resolved, allowed_netlocs=allowed_netlocs)
    parsed = urllib.parse.urlsplit(resolved)
    params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if not any(key == 'ttl' for key, _val in params):
        params.append(('ttl', '0'))
    return urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urllib.parse.urlencode(params),
        '',
    ))


class CnbClient:
    def __init__(self, repo, token, *, api_base=API_BASE, urlopen=None, sleep_fn=None):
        self.repo = normalize_repo_slug(repo)
        self.token = (token or '').strip()
        if not self.token:
            raise ValueError('CNB_TOKEN is required')
        self.api_base = _ensure_https_url((api_base or API_BASE).strip().rstrip('/'))
        self.urlopen = urllib.request.urlopen if urlopen is None else urlopen
        self.sleep = time.sleep if sleep_fn is None else sleep_fn

    def _api_url(self, path, query=None):
        url = f'{self.api_base}/{self.repo}{path}'
        if query:
            url = f'{url}?{urllib.parse.urlencode(query)}'
        return url

    def _request_with_retry(self, make_request, *, timeout=API_TIMEOUT, allow_404=False):
        for attempt in range(1, MAX_RETRIES + 1):
            req = make_request()
            try:
                with self.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, 'status', resp.getcode())
                    body = resp.read()
                    return status, body
            except urllib.error.HTTPError as exc:
                err_body = ''
                try:
                    err_body = exc.read().decode('utf-8', errors='replace')[:500]
                except Exception:
                    pass
                if allow_404 and exc.code == 404:
                    return 404, b''
                if exc.code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    detail = f': {err_body}' if err_body else ''
                    print(
                        f'CNB HTTP {exc.code} on {req.get_method()} {req.full_url} '
                        f'(attempt {attempt}/{MAX_RETRIES}){detail}; retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                raise RuntimeError(f'CNB request failed ({exc.code}) for {req.get_method()} {req.full_url}: {err_body}') from exc
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                if attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    print(
                        f'CNB network error on {req.get_method()} {req.full_url} '
                        f'(attempt {attempt}/{MAX_RETRIES}): {exc}; retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                raise RuntimeError(f'CNB request failed for {req.get_method()} {req.full_url}: {exc}') from exc

    def _api_json(self, method, path_or_url, payload=None, *, query=None, allow_404=False, absolute=False):
        url = path_or_url if absolute else self._api_url(path_or_url, query=query)
        if payload is not None:
            raw_payload = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        elif method in ('POST', 'PATCH', 'PUT'):
            raw_payload = b''
        else:
            raw_payload = None

        def build():
            headers = {
                'Accept': CNB_API_ACCEPT,
                'Authorization': f'Bearer {self.token}',
                'User-Agent': USER_AGENT,
            }
            if payload is not None:
                headers['Content-Type'] = 'application/json'
            if raw_payload is not None:
                headers['Content-Length'] = str(len(raw_payload))
            return urllib.request.Request(url, data=raw_payload, headers=headers, method=method)

        status, body = self._request_with_retry(build, timeout=API_TIMEOUT, allow_404=allow_404)
        if status == 404:
            return None
        if not body:
            return {}
        return json.loads(body.decode('utf-8'))

    def get_release_by_tag(self, tag):
        encoded = urllib.parse.quote(tag, safe='')
        return self._api_json('GET', f'/-/releases/tags/{encoded}', allow_404=True)

    def create_release(self, *, tag_name, name, body, prerelease, make_latest, target_commitish=None):
        payload = {
            'tag_name': tag_name,
            'name': name,
            'body': body,
            'draft': False,
            'prerelease': bool(prerelease),
            'make_latest': 'true' if make_latest else 'false',
        }
        if target_commitish:
            payload['target_commitish'] = target_commitish
        return self._api_json('POST', '/-/releases', payload=payload)

    def patch_release(self, release_id, *, name, body, prerelease, make_latest):
        payload = {
            'name': name,
            'body': body,
            'draft': False,
            'prerelease': bool(prerelease),
            'make_latest': 'true' if make_latest else 'false',
        }
        encoded = urllib.parse.quote(str(release_id), safe='')
        return self._api_json('PATCH', f'/-/releases/{encoded}', payload=payload)

    def list_releases(self):
        releases = []
        seen_ids = set()
        for page in range(1, MAX_PAGES + 1):
            batch = self._api_json('GET', '/-/releases', query={'page': page, 'page_size': PAGE_SIZE})
            if not isinstance(batch, list) or not batch:
                break
            added = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                rid = str(item.get('id') or '')
                key = rid or f"tag:{item.get('tag_name')}"
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                releases.append(item)
                added += 1
            if len(batch) < PAGE_SIZE or added == 0:
                break
        return releases

    def delete_release(self, release_id):
        encoded = urllib.parse.quote(str(release_id), safe='')
        self._api_json('DELETE', f'/-/releases/{encoded}', allow_404=True)

    def delete_asset(self, release_id, asset_id):
        rel = urllib.parse.quote(str(release_id), safe='')
        aid = urllib.parse.quote(str(asset_id), safe='')
        self._api_json('DELETE', f'/-/releases/{rel}/assets/{aid}', allow_404=True)

    def delete_tag(self, tag):
        encoded = urllib.parse.quote(tag, safe='')
        self._api_json('DELETE', f'/-/git/tags/{encoded}', allow_404=True)

    def upload_asset(self, release_id, file_path):
        path = Path(file_path)
        size = path.stat().st_size
        encoded_id = urllib.parse.quote(str(release_id), safe='')
        info = self._api_json(
            'POST',
            f'/-/releases/{encoded_id}/asset-upload-url',
            payload={
                'asset_name': path.name,
                'size': size,
                'overwrite': True,
                'ttl': 0,
            },
        )
        upload_url = _ensure_https_url(str((info or {}).get('upload_url') or '').strip())
        verify_url = _build_verify_url(self.api_base, (info or {}).get('verify_url'))

        for attempt in range(1, MAX_RETRIES + 1):
            try:
                if size == 0:
                    req = urllib.request.Request(
                        upload_url,
                        data=b'',
                        headers={
                            'Content-Type': 'application/octet-stream',
                            'Content-Length': '0',
                            'User-Agent': USER_AGENT,
                        },
                        method='PUT',
                    )
                    with self.urlopen(req, timeout=UPLOAD_TIMEOUT) as resp:
                        resp.read()
                else:
                    with path.open('rb') as fp:
                        req = urllib.request.Request(
                            upload_url,
                            data=fp,
                            headers={
                                'Content-Type': 'application/octet-stream',
                                'Content-Length': str(size),
                                'User-Agent': USER_AGENT,
                            },
                            method='PUT',
                        )
                        with self.urlopen(req, timeout=UPLOAD_TIMEOUT) as resp:
                            resp.read()
                break
            except urllib.error.HTTPError as exc:
                err_body = ''
                try:
                    err_body = exc.read().decode('utf-8', errors='replace')[:500]
                except Exception:
                    pass
                if exc.code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    detail = f': {err_body}' if err_body else ''
                    print(
                        f'CNB asset upload HTTP {exc.code} for {path.name} '
                        f'(attempt {attempt}/{MAX_RETRIES}){detail}; retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                raise RuntimeError(f'CNB asset upload failed ({exc.code}) for {path.name}: {err_body}') from exc
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                if attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    print(
                        f'CNB asset upload network error for {path.name} '
                        f'(attempt {attempt}/{MAX_RETRIES}): {exc}; retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                raise RuntimeError(f'CNB asset upload failed for {path.name}: {exc}') from exc

        self._api_json('POST', verify_url, absolute=True)


def publish_to_cnb(
    dist_dir,
    version,
    *,
    repo,
    token,
    api_base=API_BASE,
    target_commitish=None,
    body=None,
    keep_stable=KEEP_STABLE,
    keep_dev=KEEP_DEV,
    receipt_path=None,
    client=None,
):
    dist_path = Path(dist_dir)
    if not dist_path.is_dir():
        raise ValueError(f'No release files found in {dist_dir}')
    files = sorted(item for item in dist_path.iterdir() if item.is_file())
    if not files:
        raise ValueError(f'No release files found in {dist_dir}')

    channel = classify_version(version)
    is_dev = channel == 'dev'
    release_body = body if body is not None else version
    cnb = client if client is not None else CnbClient(repo, token, api_base=api_base)

    existing = cnb.get_release_by_tag(version)
    existing_assets = []
    if existing and existing.get('id'):
        release_id = str(existing['id'])
        existing_assets = [asset for asset in (existing.get('assets') or []) if isinstance(asset, dict)]
        print(f'Updating existing CNB release {version} (id={release_id})')
        cnb.patch_release(
            release_id,
            name=version,
            body=release_body,
            prerelease=is_dev,
            make_latest=not is_dev,
        )
    else:
        print(f'Creating CNB release {version} ({channel})')
        created = cnb.create_release(
            tag_name=version,
            name=version,
            body=release_body,
            prerelease=is_dev,
            make_latest=not is_dev,
            target_commitish=target_commitish,
        )
        release_id = str((created or {}).get('id') or '').strip()
        if not release_id:
            raise RuntimeError(f'CNB create_release returned no id for {version}')

    uploaded_names = set()
    for artifact in files:
        print(f'Uploading {artifact.name} ({artifact.stat().st_size} bytes) to CNB release {version}')
        cnb.upload_asset(release_id, artifact)
        uploaded_names.add(artifact.name)

    for asset in existing_assets:
        asset_name = asset.get('name')
        asset_id = asset.get('id')
        if asset_name and asset_id and asset_name not in uploaded_names:
            print(f'Removing stale asset {asset_name} from CNB release {version}')
            cnb.delete_asset(release_id, asset_id)

    releases = cnb.list_releases()
    pruned, present_versions = select_retention_state(
        releases,
        current_version=version,
        keep_stable=keep_stable,
        keep_dev=keep_dev,
    )
    for item in pruned:
        print(f"Pruning old CNB {item['channel']} release {item['tag_name']} (id={item['id']})")
        cnb.delete_release(item['id'])
        if item['channel'] == 'dev':
            try:
                cnb.delete_tag(item['tag_name'])
            except Exception as exc:
                print(f"Warning: failed to delete pruned dev tag {item['tag_name']}: {exc}", file=sys.stderr)

    if receipt_path:
        target = Path(receipt_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        receipt = {
            'source': 'cnb',
            'version': version,
            'presentVersions': present_versions,
        }
        target.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    return release_id, [item['tag_name'] for item in pruned]


def _parse_args(argv):
    args = list(argv)
    receipt_path = None
    target_commitish = None
    body_file = None
    positional = []
    i = 0
    while i < len(args):
        flag = args[i]
        if flag in ('--receipt', '--target', '--body-file'):
            if i + 1 >= len(args):
                raise SystemExit(
                    'Usage: publish-cnb.py <dist_dir> <version> '
                    '[--receipt <path>] [--target <commitish>] [--body-file <path>]'
                )
            value = args[i + 1]
            if flag == '--receipt':
                receipt_path = value
            elif flag == '--target':
                target_commitish = value
            else:
                body_file = value
            i += 2
        else:
            positional.append(flag)
            i += 1
    if len(positional) != 2:
        raise SystemExit(
            'Usage: publish-cnb.py <dist_dir> <version> '
            '[--receipt <path>] [--target <commitish>] [--body-file <path>]'
        )
    return positional[0], positional[1], receipt_path, target_commitish, body_file


def main(argv=None):
    dist_dir, version, receipt_path, target_commitish, body_file = _parse_args(
        sys.argv[1:] if argv is None else argv
    )
    body = None
    if body_file and Path(body_file).is_file():
        body = Path(body_file).read_text(encoding='utf-8')
    publish_to_cnb(
        dist_dir,
        version,
        repo=os.environ.get('CNB_REPO', ''),
        token=os.environ.get('CNB_TOKEN', ''),
        api_base=os.environ.get('CNB_API_BASE', API_BASE),
        target_commitish=target_commitish,
        body=body,
        receipt_path=receipt_path,
    )


if __name__ == '__main__':
    main()
