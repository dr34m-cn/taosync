"""Enforce CNB Docker image tag retention: keep stable tags forever, prune old DEV tags."""
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apiServer.trust_manifest import (
    is_stable_version,
    natural_version_key,
    parse_version,
)

API_BASE = 'https://api.cnb.cool'
KEEP_DEV = 3
PAGE_SIZE = 100
MAX_PAGES = 50
API_TIMEOUT = 60
MAX_RETRIES = 4
USER_AGENT = 'TaoSync-CNBDockerPruner/1.0'
CNB_API_ACCEPT = 'application/vnd.cnb.api+json'
RETRYABLE_STATUS_CODES = frozenset({408, 429, 499, 500, 502, 503, 504})


def normalize_repo_slug(repo):
    if not isinstance(repo, str):
        raise ValueError('CNB_REPO is required (format: org/repo)')
    cleaned = repo.strip()
    if cleaned.startswith(('https://', 'http://')):
        cleaned = urllib.parse.urlsplit(cleaned).path
    cleaned = cleaned.strip('/')
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    parts = cleaned.split('/')
    if len(parts) < 2 or any(not part or part in ('.', '..') or any(ch.isspace() for ch in part) for part in parts):
        raise ValueError(f'Invalid CNB repository slug: {repo!r}')
    return cleaned


def is_dev_docker_tag(tag):
    """Return True only for parseable pre-release/DEV version tags.

    Stable release versions (e.g. v0.5.3), `latest`, and non-version tags
    (e.g. `api-server`) return False and are retained permanently.
    """
    if not isinstance(tag, str):
        return False
    cleaned = tag.strip()
    if not cleaned:
        return False
    parsed = parse_version(cleaned)
    if parsed is None:
        return False
    return not is_stable_version(cleaned)


def _parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return 0.0
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp()


def select_pruned_dev_tags(tags, *, keep_dev=KEEP_DEV, current_tags=None):
    """Select DEV Docker tags exceeding `keep_dev`, preserving stable and non-DEV tags forever.

    Returns (pruned_tag_names, kept_dev_tag_names).
    """
    if keep_dev < 0:
        raise ValueError('keep_dev must be >= 0')

    protected = {
        tag.strip() for tag in (current_tags or []) if isinstance(tag, str) and tag.strip()
    }
    dev_entries = {}
    for item in tags:
        if not isinstance(item, dict):
            continue
        if item.get('guarded'):
            continue
        name = item.get('name')
        if not isinstance(name, str) or not is_dev_docker_tag(name):
            continue
        last_pusher = item.get('last_pusher') if isinstance(item.get('last_pusher'), dict) else {}
        push_ts = _parse_timestamp(last_pusher.get('push_at') or item.get('push_at') or item.get('updated_at'))
        prev = dev_entries.get(name)
        if prev is None or push_ts > prev:
            dev_entries[name] = push_ts

    for tag in protected:
        if is_dev_docker_tag(tag):
            dev_entries.setdefault(tag, float('inf'))

    ordered_dev = sorted(
        dev_entries,
        key=lambda name: (name in protected, dev_entries[name], natural_version_key(name), name),
        reverse=True,
    )
    kept_dev = ordered_dev[:keep_dev]
    # Never prune a tag that was just pushed in the current run, even if keep_dev == 0.
    pruned = [name for name in ordered_dev[keep_dev:] if name not in protected]
    return pruned, kept_dev


def resolve_package_candidates(packages, repo_slug, explicit_package=None):
    candidates = []

    def add(value):
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and cleaned not in candidates:
                candidates.append(cleaned)

    if explicit_package:
        add(explicit_package)
        return candidates

    repo_lower = repo_slug.lower()
    leaf_lower = repo_slug.rsplit('/', 1)[-1].lower()
    docker_packages = [
        pkg for pkg in (packages or [])
        if isinstance(pkg, dict) and str(pkg.get('package_type') or 'docker').lower() == 'docker'
    ]
    for pkg in docker_packages:
        pkg_id = str(pkg.get('package') or '').strip()
        pkg_name = str(pkg.get('name') or '').strip()
        if pkg_id.lower() in (leaf_lower, repo_lower) or pkg_name.lower() in (leaf_lower, repo_lower):
            add(pkg_id)
            add(pkg_name)
    if not candidates and len(docker_packages) == 1:
        add(docker_packages[0].get('package'))
        add(docker_packages[0].get('name'))

    add(leaf_lower)
    add(repo_lower)
    return candidates


class CnbDockerClient:
    def __init__(self, repo, token, *, api_base=API_BASE, urlopen=None, sleep_fn=None):
        self.repo = normalize_repo_slug(repo)
        self.token = (token or '').strip()
        if not self.token:
            raise ValueError('CNB_TOKEN is required')
        base = (api_base or API_BASE).strip().rstrip('/')
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme.lower() != 'https' or not parsed.netloc:
            raise ValueError(f'Refused non-HTTPS CNB API base: {api_base!r}')
        self.api_base = base
        self.urlopen = urllib.request.urlopen if urlopen is None else urlopen
        self.sleep = time.sleep if sleep_fn is None else sleep_fn

    def _api_json(self, method, path, *, query=None, allow_404=False):
        url = f'{self.api_base}/{self.repo}{path}'
        if query:
            url = f'{url}?{urllib.parse.urlencode(query)}'
        for attempt in range(1, MAX_RETRIES + 1):
            headers = {
                'Accept': CNB_API_ACCEPT,
                'Authorization': f'Bearer {self.token}',
                'User-Agent': USER_AGENT,
            }
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with self.urlopen(req, timeout=API_TIMEOUT) as resp:
                    body = resp.read()
                    return json.loads(body.decode('utf-8')) if body else {}
            except urllib.error.HTTPError as exc:
                err_body = ''
                try:
                    err_body = exc.read().decode('utf-8', errors='replace')[:500]
                except Exception:
                    pass
                if allow_404 and exc.code == 404:
                    return None
                if exc.code in RETRYABLE_STATUS_CODES and attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    detail = f': {err_body}' if err_body else ''
                    print(
                        f'CNB HTTP {exc.code} on {method} {url} (attempt {attempt}/{MAX_RETRIES}){detail}; '
                        f'retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                hint = ''
                if method == 'DELETE' and exc.code in (401, 403):
                    hint = ' (Ensure CNB_TOKEN includes registry-package-delete:rw)'
                raise RuntimeError(
                    f'CNB Docker API failed ({exc.code}) for {method} {url}: {err_body}{hint}'
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                if attempt < MAX_RETRIES:
                    delay = min(2 ** attempt, 16)
                    print(
                        f'CNB network error on {method} {url} (attempt {attempt}/{MAX_RETRIES}): {exc}; '
                        f'retrying in {delay}s...',
                        file=sys.stderr,
                        flush=True,
                    )
                    self.sleep(delay)
                    continue
                raise RuntimeError(f'CNB Docker API failed for {method} {url}: {exc}') from exc

    def list_docker_packages(self):
        packages = []
        for page in range(1, MAX_PAGES + 1):
            batch = self._api_json(
                'GET',
                '/-/packages',
                query={'type': 'docker', 'page': page, 'page_size': PAGE_SIZE},
                allow_404=True,
            )
            if not isinstance(batch, list) or not batch:
                break
            packages.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
        return packages

    def list_docker_tags(self, package_name):
        encoded = urllib.parse.quote(package_name, safe='')
        tags = []
        seen = set()
        found_package = False
        for page in range(1, MAX_PAGES + 1):
            data = self._api_json(
                'GET',
                f'/-/packages/docker/{encoded}/-/tags',
                query={'page': page, 'page_size': PAGE_SIZE, 'ordering': 'last_push_at'},
                allow_404=True,
            )
            if data is None:
                return None if not found_package else tags
            found_package = True
            batch = data.get('docker') if isinstance(data, dict) else None
            if not isinstance(batch, list) or not batch:
                break
            added = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                tag_name = item.get('name')
                if isinstance(tag_name, str) and tag_name not in seen:
                    seen.add(tag_name)
                    tags.append(item)
                    added += 1
            if len(batch) < PAGE_SIZE or added == 0:
                break
        return tags

    def delete_docker_tag(self, package_name, tag_name):
        encoded_pkg = urllib.parse.quote(package_name, safe='')
        encoded_tag = urllib.parse.quote(tag_name, safe='')
        self._api_json('DELETE', f'/-/packages/docker/{encoded_pkg}/-/tag/{encoded_tag}', allow_404=True)


def prune_cnb_docker_dev_tags(
    *,
    repo,
    token,
    keep_dev=KEEP_DEV,
    current_tags=None,
    package_name=None,
    api_base=API_BASE,
    client=None,
):
    normalized_repo = normalize_repo_slug(repo)
    cnb = client if client is not None else CnbDockerClient(normalized_repo, token, api_base=api_base)
    packages = [] if package_name else cnb.list_docker_packages()
    candidates = resolve_package_candidates(packages, normalized_repo, explicit_package=package_name)

    resolved_package = None
    tags = None
    for candidate in candidates:
        listed = cnb.list_docker_tags(candidate)
        if listed is not None:
            resolved_package = candidate
            tags = listed
            break

    if resolved_package is None or tags is None:
        raise RuntimeError(f'Unable to locate CNB Docker package for {normalized_repo} (tried: {candidates})')

    pruned, kept_dev = select_pruned_dev_tags(tags, keep_dev=keep_dev, current_tags=current_tags)
    if not pruned:
        print(f'CNB Docker package {resolved_package}: keeping {len(kept_dev)} DEV tag(s); nothing to prune.', flush=True)
        return resolved_package, [], kept_dev

    for tag in pruned:
        print(f'Pruning old CNB DEV Docker tag {resolved_package}:{tag}', flush=True)
        cnb.delete_docker_tag(resolved_package, tag)
    return resolved_package, pruned, kept_dev


def _parse_args(argv):
    args = list(argv)
    usage = (
        'Usage: prune-cnb-docker.py [--keep-dev <N>] [--current-tags "<tag1> <tag2>"] '
        '[--package <name>]'
    )
    keep_dev = KEEP_DEV
    current_tags = []
    package_name = None
    i = 0
    while i < len(args):
        flag = args[i]
        if flag == '--keep-dev':
            if i + 1 >= len(args):
                raise SystemExit(usage)
            try:
                keep_dev = int(args[i + 1])
            except ValueError as exc:
                raise SystemExit(usage) from exc
            i += 2
        elif flag == '--current-tags':
            if i + 1 >= len(args):
                raise SystemExit(usage)
            raw = args[i + 1].replace(',', ' ')
            current_tags.extend(part for part in raw.split() if part)
            i += 2
        elif flag == '--package':
            if i + 1 >= len(args):
                raise SystemExit(usage)
            package_name = args[i + 1]
            i += 2
        else:
            raise SystemExit(usage)
    return keep_dev, current_tags, package_name


def main(argv=None):
    keep_dev, current_tags, package_name = _parse_args(sys.argv[1:] if argv is None else argv)
    prune_cnb_docker_dev_tags(
        repo=os.environ.get('CNB_REPO', ''),
        token=os.environ.get('CNB_TOKEN', ''),
        keep_dev=keep_dev,
        current_tags=current_tags,
        package_name=package_name,
        api_base=os.environ.get('CNB_API_BASE', API_BASE),
    )


if __name__ == '__main__':
    main()
