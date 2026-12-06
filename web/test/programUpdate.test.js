import test from 'node:test';
import assert from 'node:assert/strict';

import {
  AUTO_SOURCE_OPTION,
  IGNORED_UPDATE_VERSION_STORAGE_KEY,
  LATEST_STABLE_OPTION,
  OPENWRT_FEED_MIRRORS,
  buildDevUpdateCheckFromReleases,
  buildOpenWrtUpdateGuide,
  buildSourceOptions,
  buildUpdateCheckFromReleases,
  buildVersionOptions,
  compareVersions,
  formatByteSize,
  formatSourceLabel,
  isCurrentVersionSelected,
  isNewerVersion,
  isUpdateVersionIgnored,
  loadIgnoredUpdateVersion,
  normalizeIgnoredUpdateVersion,
  parseVersion,
  reconcileSelectedSource,
  resolveCurrentVersionStatus,
  resolveOnlinePollAction,
  resolveOnlinePollErrorAction,
  resolveOpenWrtCheckAlert,
  resolveUpdateCheckFeedback,
  saveIgnoredUpdateVersion,
  shouldShowUpdateNotice,
} from '../src/utils/programUpdate.js';

const sampleReleases = {
  currentVersion: 'v0.5.1',
  latestVersion: 'v0.5.2',
  latestAvailable: true,
  target: 'linux-amd64',
  versions: [
    {
      version: 'v0.5.2',
      channel: 'stable',
      isLatestStable: true,
      filename: 'taoSync-v0.5.2-linux-amd64.tar.gz',
      sources: [
        { id: 'github', name: 'GitHub Release', labels: { 'zh-CN': 'GitHub Release', en: 'GitHub Release' } },
        { id: 'r2', name: 'Cloudflare R2', labels: { 'zh-CN': 'Cloudflare R2', en: 'Cloudflare R2' } },
      ],
    },
    {
      version: 'v0.5.3-dev1',
      channel: 'dev',
      isLatestStable: false,
      filename: 'taoSync-v0.5.3-dev1-linux-amd64.tar.gz',
      sources: [
        { id: 'r2', name: 'Cloudflare R2', labels: { 'zh-CN': 'Cloudflare R2', en: 'Cloudflare R2' } },
      ],
    },
  ],
};

test('parseVersion and compareVersions follow TaoSync stable and DEV build ordering', () => {
  assert.deepEqual(parseVersion('v1.2.3'), { core: [1, 2, 3], isStable: true, build: null });
  assert.deepEqual(parseVersion('v0.5.3-pre-build2'), { core: [0, 5, 3], isStable: false, build: 2 });
  assert.deepEqual(parseVersion('v0.5.3-dev-test-build10'), { core: [0, 5, 3], isStable: false, build: 10 });
  assert.equal(parseVersion('invalid'), null);

  assert.equal(compareVersions('v2.0.0', 'v1.9.9'), 1);
  assert.equal(compareVersions('v0.10.0', 'v0.5.9'), 1);
  assert.equal(compareVersions('v0.5.3', 'v0.5.2'), 1);
  assert.equal(compareVersions('v0.5.3', 'v0.5.3-dev-build99'), 1);
  assert.equal(compareVersions('v0.5.3-dev-test-build0', 'v0.5.2'), 1);
  assert.equal(compareVersions('v0.5.3-dev-build10', 'v0.5.3-dev-build2'), 1);
  assert.equal(compareVersions('v0.5.3-pre-build2', 'v0.5.3-dev-test-build2'), 0);
  assert.equal(compareVersions('v0.5.2', 'v0.5.3-dev-test-build0'), -1);

  assert.equal(isNewerVersion('v0.5.3', 'v0.5.3-pre-build9'), true);
  assert.equal(isNewerVersion('v0.5.3-pre-build3', 'v0.5.3-dev-test-build2'), true);
  assert.equal(isNewerVersion('v0.5.2', 'v0.5.3-dev-test-build0'), false);
  assert.equal(isNewerVersion('v0.5.3-dev-build2', 'v0.5.3-dev-test-build2'), false);
  assert.equal(isNewerVersion('v0.5.3-dev-build9', 'v0.5.3'), false);
});

test('version options hide DEV builds by default and include them only when includeDev is enabled', () => {
  // Default (includeDev: false): only newer stable versions are shown.
  const stableOnly = buildVersionOptions(sampleReleases);
  assert.equal(stableOnly[0].value, LATEST_STABLE_OPTION);
  assert.equal(stableOnly[0].isLatestOption, true);
  assert.equal(stableOnly[0].version, 'v0.5.2');
  assert.deepEqual(stableOnly.slice(1).map(item => item.value), ['v0.5.2']);

  // On v0.5.2 (latest stable), newer DEV v0.5.3-dev1 is hidden unless includeDev is checked.
  assert.deepEqual(buildVersionOptions(sampleReleases, 'v0.5.2'), []);

  // With includeDev: true, newer DEV builds are included.
  const withDev = buildVersionOptions(sampleReleases, 'v0.5.1', { includeDev: true });
  assert.deepEqual(withDev.map(item => item.value), [LATEST_STABLE_OPTION, 'v0.5.2', 'v0.5.3-dev1']);

  const onLatestStableWithDev = buildVersionOptions(sampleReleases, 'v0.5.2', { includeDev: true });
  assert.deepEqual(onLatestStableWithDev.map(item => item.value), ['v0.5.3-dev1']);

  // On v0.5.3-dev1, no versions in sampleReleases are newer even with includeDev.
  assert.deepEqual(buildVersionOptions(sampleReleases, 'v0.5.3-dev1', { includeDev: true }), []);

  // Null catalog returns no options.
  assert.deepEqual(buildVersionOptions(null), []);
});

test('source options always place auto source at top and follow selected version dynamically', () => {
  const latestSources = buildSourceOptions(sampleReleases, LATEST_STABLE_OPTION);
  assert.deepEqual(latestSources.map(item => item.value), [AUTO_SOURCE_OPTION, 'github', 'r2']);

  // Without includeDev, a DEV version resolves no sources.
  assert.deepEqual(buildSourceOptions(sampleReleases, 'v0.5.3-dev1').map(item => item.value), [AUTO_SOURCE_OPTION]);

  const devSources = buildSourceOptions(sampleReleases, 'v0.5.3-dev1', '', { includeDev: true });
  assert.deepEqual(devSources.map(item => item.value), [AUTO_SOURCE_OPTION, 'r2']);

  const extended = {
    ...sampleReleases,
    versions: [
      {
        ...sampleReleases.versions[0],
        sources: [
          ...sampleReleases.versions[0].sources,
          { id: 'cnb', name: 'CNB', labels: { 'zh-CN': 'CNB 镜像', en: 'CNB Mirror' } },
        ],
      },
    ],
  };
  const dynamicSources = buildSourceOptions(extended, LATEST_STABLE_OPTION);
  assert.deepEqual(dynamicSources.map(item => item.value), [AUTO_SOURCE_OPTION, 'github', 'r2', 'cnb']);
  assert.equal(formatSourceLabel(dynamicSources[3], 'zh-CN'), 'CNB 镜像');
  assert.equal(formatSourceLabel(dynamicSources[3], 'en'), 'CNB Mirror');
});

test('reconcileSelectedSource resets to auto when chosen source disappears on version change', () => {
  assert.equal(reconcileSelectedSource(sampleReleases, 'v0.5.2', 'github'), 'github');
  assert.equal(reconcileSelectedSource(sampleReleases, 'v0.5.3-dev1', 'github', '', { includeDev: true }), AUTO_SOURCE_OPTION);
  assert.equal(reconcileSelectedSource(sampleReleases, 'v0.5.3-dev1', 'r2', '', { includeDev: true }), 'r2');
  assert.equal(reconcileSelectedSource(sampleReleases, 'v0.5.3-dev1', 'r2', '', { includeDev: false }), AUTO_SOURCE_OPTION);
  assert.equal(reconcileSelectedSource(sampleReleases, 'v0.5.3-dev1', AUTO_SOURCE_OPTION, '', { includeDev: true }), AUTO_SOURCE_OPTION);
});

test('formatByteSize formats readable binary units', () => {
  assert.equal(formatByteSize(512), '512 B');
  assert.equal(formatByteSize(2048), '2.0 KB');
  assert.equal(formatByteSize(15.5 * 1024 * 1024), '15.5 MB');
});

test('isCurrentVersionSelected detects when selected target matches running version', () => {
  assert.equal(isCurrentVersionSelected(sampleReleases, LATEST_STABLE_OPTION, 'v0.5.1'), false);
  assert.equal(isCurrentVersionSelected(sampleReleases, LATEST_STABLE_OPTION, 'v0.5.2'), true);
  assert.equal(isCurrentVersionSelected(sampleReleases, 'v0.5.2', 'v0.5.2'), true);
  assert.equal(isCurrentVersionSelected(sampleReleases, 'v0.5.3-dev1', 'v0.5.2'), false);
  assert.equal(isCurrentVersionSelected(sampleReleases, 'v0.5.3-dev1', 'v0.5.3-dev1'), true);
  assert.equal(isCurrentVersionSelected({ ...sampleReleases, currentVersion: 'v0.5.2' }, LATEST_STABLE_OPTION), true);
  assert.equal(isCurrentVersionSelected({ ...sampleReleases, currentVersion: '' }, LATEST_STABLE_OPTION, ''), false);
});

test('resolveCurrentVersionStatus reports up-to-date or latest version from check and releases', () => {
  assert.equal(resolveCurrentVersionStatus('v0.5.2', null, null), null);
  assert.equal(
    resolveCurrentVersionStatus('v0.5.2', { currentVersion: 'v0.5.2', latestVersion: null, hasUpdate: false, checked: false }, null),
    null,
  );
  assert.deepEqual(
    resolveCurrentVersionStatus('v0.5.2', { currentVersion: 'v0.5.2', latestVersion: 'v0.5.2', hasUpdate: false, checked: true }, null),
    { isLatest: true, isAhead: false, latestVersion: 'v0.5.2' },
  );
  assert.deepEqual(
    resolveCurrentVersionStatus('v0.5.1', { currentVersion: 'v0.5.1', latestVersion: 'v0.5.2', hasUpdate: true, checked: true }, null),
    { isLatest: false, isAhead: false, latestVersion: 'v0.5.2' },
  );
  assert.deepEqual(
    resolveCurrentVersionStatus('v0.5.3-dev-test-build0', { currentVersion: 'v0.5.3-dev-test-build0', latestVersion: 'v0.5.2', hasUpdate: false, checked: true }, null),
    { isLatest: false, isAhead: true, latestVersion: 'v0.5.2' },
  );
  assert.deepEqual(
    resolveCurrentVersionStatus('', { currentVersion: '', latestVersion: 'v0.5.2', hasUpdate: false, checked: true }, null),
    { isLatest: false, isAhead: false, latestVersion: 'v0.5.2' },
  );
  assert.deepEqual(
    resolveCurrentVersionStatus(
      'v0.5.2',
      { currentVersion: 'v0.5.2', latestVersion: 'v0.5.2', hasUpdate: false, checked: true },
      { ...sampleReleases, latestVersion: 'v0.5.3' },
    ),
    { isLatest: false, isAhead: false, latestVersion: 'v0.5.3' },
  );
  assert.deepEqual(
    resolveCurrentVersionStatus('', null, { ...sampleReleases, currentVersion: 'v0.5.2', latestVersion: 'v0.5.2' }),
    { isLatest: true, isAhead: false, latestVersion: 'v0.5.2' },
  );
});

test('buildUpdateCheckFromReleases derives check state without a duplicate check request', () => {
  assert.equal(buildUpdateCheckFromReleases(null), null);
  assert.deepEqual(
    buildUpdateCheckFromReleases({ ...sampleReleases, hasUpdate: true }),
    { currentVersion: 'v0.5.1', latestVersion: 'v0.5.2', hasUpdate: true, checked: true },
  );
  assert.deepEqual(
    buildUpdateCheckFromReleases(sampleReleases, 'v0.5.1'),
    { currentVersion: 'v0.5.1', latestVersion: 'v0.5.2', hasUpdate: true, checked: true },
  );
  assert.deepEqual(
    buildUpdateCheckFromReleases(sampleReleases, 'v0.5.2'),
    { currentVersion: 'v0.5.2', latestVersion: 'v0.5.2', hasUpdate: false, checked: true },
  );
  assert.deepEqual(
    buildUpdateCheckFromReleases(sampleReleases, 'v0.5.3-dev-test-build0'),
    { currentVersion: 'v0.5.3-dev-test-build0', latestVersion: 'v0.5.2', hasUpdate: false, checked: true },
  );
  assert.deepEqual(
    buildUpdateCheckFromReleases(sampleReleases, 'v0.5.2-pre-build1'),
    { currentVersion: 'v0.5.2-pre-build1', latestVersion: 'v0.5.2', hasUpdate: true, checked: true },
  );
  assert.deepEqual(
    buildUpdateCheckFromReleases({ currentVersion: 'v0.5.2', latestVersion: null }),
    { currentVersion: 'v0.5.2', latestVersion: null, hasUpdate: false, checked: true },
  );
});

test('resolveOnlinePollAction handles restarting and already-restarted idle processes', () => {
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'restarting' }, 'abc'),
    { action: 'wait_restart', receiptId: 'abc', alreadyRestarted: false },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: null, phase: 'idle', message: '' }, 'abc'),
    { action: 'wait_restart', receiptId: 'abc', alreadyRestarted: true },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: null, phase: 'idle', message: '' }, 'abc', 'android'),
    { action: 'idle', message: '' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'restarting', message: '' }, 'abc', 'android'),
    { action: 'idle', message: '' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: null, phase: 'idle', message: '' }, null),
    { action: 'idle', message: '' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'cancelled', message: 'canceled' }, 'abc'),
    { action: 'cancelled', message: 'canceled' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'error', message: 'boom' }, 'abc'),
    { action: 'error', message: 'boom' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'downloading' }, 'abc'),
    { action: 'continue' },
  );
  assert.deepEqual(
    resolveOnlinePollAction({ id: 'abc', phase: 'installing' }, 'abc'),
    { action: 'continue' },
  );
  assert.deepEqual(
    resolveOnlinePollAction(
      { id: 'abc', phase: 'ready_to_install', installStatus: 'prompted', message: 'installer opened' },
      'abc',
    ),
    { action: 'ready_to_install', installStatus: 'prompted', message: 'installer opened' },
  );
});

test('resolveOnlinePollErrorAction retries transient drops during download and waits on restart errors', () => {
  const networkError = new Error('Network Error');
  const httpError = Object.assign(new Error('Unauthorized'), { response: { status: 401 } });
  const apiError = Object.assign(new Error('Login expired'), { isApiError: true });

  assert.deepEqual(resolveOnlinePollErrorAction('verifying', networkError, 'abc', 1), {
    action: 'wait_restart',
    receiptId: 'abc',
  });
  assert.deepEqual(resolveOnlinePollErrorAction('restarting', networkError, 'abc', 1), {
    action: 'wait_restart',
    receiptId: 'abc',
  });
  assert.deepEqual(resolveOnlinePollErrorAction('downloading', networkError, 'abc', 1), { action: 'retry' });
  assert.deepEqual(resolveOnlinePollErrorAction('downloading', networkError, 'abc', 15), { action: 'retry' });
  assert.deepEqual(resolveOnlinePollErrorAction('downloading', networkError, 'abc', 16), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('verifying', networkError, 'abc', 1, 15, 'android'), { action: 'retry' });
  assert.deepEqual(resolveOnlinePollErrorAction('installing', networkError, 'abc', 1, 15, 'android'), { action: 'retry' });
  assert.deepEqual(resolveOnlinePollErrorAction('installing', networkError, 'abc', 16, 15, 'android'), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('downloading', httpError, 'abc', 1), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('verifying', httpError, 'abc', 1), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('downloading', apiError, 'abc', 1), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('verifying', apiError, 'abc', 1), { action: 'error' });
  assert.deepEqual(resolveOnlinePollErrorAction('probing', networkError, 'abc', 1), { action: 'error' });
});

test('ignored update version helpers persist, match exact version, and re-show on newer releases', () => {
  const store = new Map();
  const memoryStorage = {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => { store.set(key, String(value)); },
    removeItem: (key) => { store.delete(key); },
  };

  assert.equal(normalizeIgnoredUpdateVersion(' v0.5.5 '), 'v0.5.5');
  assert.equal(normalizeIgnoredUpdateVersion(null), '');
  assert.equal(loadIgnoredUpdateVersion(memoryStorage), '');

  assert.equal(saveIgnoredUpdateVersion(' v0.5.5 ', memoryStorage), true);
  assert.equal(store.get(IGNORED_UPDATE_VERSION_STORAGE_KEY), 'v0.5.5');
  assert.equal(loadIgnoredUpdateVersion(memoryStorage), 'v0.5.5');

  assert.equal(isUpdateVersionIgnored('v0.5.5', 'v0.5.5'), true);
  assert.equal(isUpdateVersionIgnored('v0.5.6', 'v0.5.5'), false);
  assert.equal(isUpdateVersionIgnored('v0.5.5', ''), false);

  const checkV5 = { currentVersion: 'v0.5.4', latestVersion: 'v0.5.5', hasUpdate: true, checked: true };
  const checkV6 = { currentVersion: 'v0.5.4', latestVersion: 'v0.5.6', hasUpdate: true, checked: true };
  const checkUpToDate = { currentVersion: 'v0.5.5', latestVersion: 'v0.5.5', hasUpdate: false, checked: true };

  assert.equal(shouldShowUpdateNotice(checkV5, ''), true);
  assert.equal(shouldShowUpdateNotice(checkV5, 'v0.5.5'), false);
  assert.equal(shouldShowUpdateNotice(checkV6, 'v0.5.5'), true);
  assert.equal(shouldShowUpdateNotice(checkUpToDate, ''), false);
  assert.equal(shouldShowUpdateNotice(null, ''), false);

  assert.equal(saveIgnoredUpdateVersion('', memoryStorage), true);
  assert.equal(store.has(IGNORED_UPDATE_VERSION_STORAGE_KEY), false);
  assert.equal(loadIgnoredUpdateVersion(null), '');
  assert.equal(saveIgnoredUpdateVersion('v0.5.5', null), false);
});

test('buildOpenWrtUpdateGuide generates target-matched opkg feed URLs, release links, and upgrade commands', () => {
  assert.deepEqual(OPENWRT_FEED_MIRRORS.map(item => item.id), ['esa', 'r2']);

  const withUpdate = buildOpenWrtUpdateGuide({
    target: 'openwrt-arm64',
    currentVersion: 'v0.5.4',
    latestVersion: 'v0.5.5',
  });
  assert.equal(withUpdate.target, 'openwrt-arm64');
  assert.equal(withUpdate.arch, 'arm64');
  assert.equal(withUpdate.channel, 'stable');
  assert.equal(withUpdate.mirror, 'esa');
  assert.equal(withUpdate.version, 'v0.5.5');
  assert.equal(withUpdate.archiveName, 'taoSync-v0.5.5-openwrt-arm64.tar.gz');
  assert.equal(withUpdate.feedUrl, 'https://tao-release.dr34m.cn/taosync-release/openwrt/stable/arm64');
  assert.equal(withUpdate.publicKeyUrl, 'https://tao-release.dr34m.cn/taosync-release/openwrt/taosync.pub');
  assert.equal(withUpdate.feedLine, 'src/gz taosync https://tao-release.dr34m.cn/taosync-release/openwrt/stable/arm64');
  assert.match(withUpdate.feedSetupCommand, /mkdir -p \/etc\/opkg &&/);
  assert.match(withUpdate.feedSetupCommand, /\/etc\/opkg\/customfeeds\.conf/);
  assert.match(withUpdate.feedSetupCommand, /tail -c 1 \/etc\/opkg\/customfeeds\.conf/);
  assert.match(withUpdate.feedSetupCommand, /'src\/gz taosync https:\/\/tao-release\.dr34m\.cn\/taosync-release\/openwrt\/stable\/arm64'/);
  assert.equal(
    withUpdate.feedKeyCommand,
    "(trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub 'https://tao-release.dr34m.cn/taosync-release/openwrt/taosync.pub' && opkg-key add /tmp/taosync.pub)",
  );
  assert.match(withUpdate.feedUpgradeCommand, /^opkg update &&/m);
  assert.match(withUpdate.feedUpgradeCommand, /opkg list-installed/);
  assert.match(withUpdate.feedUpgradeCommand, /opkg upgrade \$\{pkgs:-taosync\}/);
  assert.equal(withUpdate.githubReleasesUrl, 'https://github.com/dr34m-cn/taosync/releases/tag/v0.5.5');
  assert.equal(withUpdate.cnbReleasesUrl, 'https://cnb.cool/dr34m/taosync/-/releases/tag/v0.5.5');
  assert.match(withUpdate.opkgCommand, /mktemp -d \/tmp\/taosync-up\.XXXXXX/);
  assert.match(withUpdate.opkgCommand, /trap 'rm -rf "\$dir"' EXIT/);
  assert.match(withUpdate.opkgCommand, /tar -xzf 'taoSync-v0\.5\.5-openwrt-arm64\.tar\.gz' -C "\$dir" &&/);
  assert.match(withUpdate.opkgCommand, /\$1 == "arch"/);
  assert.doesNotMatch(withUpdate.opkgCommand, /sort -k/);
  assert.match(withUpdate.opkgCommand, /sort -nr/);
  assert.match(withUpdate.opkgCommand, /opkg install "\$dir"\/taosync_\*\.ipk "\$dir"\/luci-app-taosync_\*\.ipk "\$dir"\/luci-i18n-taosync-zh-cn_\*\.ipk &&/);
  assert.match(withUpdate.opkgCommand, /\/etc\/init\.d\/taosync restart/);

  // Defaults to stable even when currently running a DEV build, without pointing offline bundle at an older stable tag.
  const devCurrentDefault = buildOpenWrtUpdateGuide({
    target: 'openwrt-amd64',
    currentVersion: 'v0.5.5-dev-test-build3',
    latestVersion: 'v0.5.4',
  });
  assert.equal(devCurrentDefault.channel, 'stable');
  assert.equal(devCurrentDefault.feedUrl, 'https://tao-release.dr34m.cn/taosync-release/openwrt/stable/amd64');
  assert.equal(devCurrentDefault.version, '<version>');
  assert.equal(devCurrentDefault.archiveName, 'taoSync-<version>-openwrt-amd64.tar.gz');
  assert.equal(devCurrentDefault.githubReleasesUrl, 'https://github.com/dr34m-cn/taosync/releases/latest');
  assert.equal(devCurrentDefault.cnbReleasesUrl, 'https://cnb.cool/dr34m/taosync/-/releases');

  const devR2 = buildOpenWrtUpdateGuide({
    target: 'openwrt-amd64',
    currentVersion: 'v0.5.5-dev-test-build3',
    latestVersion: 'v0.5.4',
    channel: 'dev',
    mirror: 'r2',
  });
  assert.equal(devR2.channel, 'dev');
  assert.equal(devR2.mirror, 'r2');
  assert.equal(devR2.feedUrl, 'https://cdn.20240303.xyz/taosync-release/openwrt/dev/amd64');
  assert.equal(devR2.publicKeyUrl, 'https://cdn.20240303.xyz/taosync-release/openwrt/taosync.pub');
  assert.equal(devR2.githubReleasesUrl, null);
  assert.equal(devR2.cnbReleasesUrl, 'https://cnb.cool/dr34m/taosync/-/releases');
  assert.equal(devR2.archiveName, 'taoSync-<version>-openwrt-amd64.tar.gz');
  assert.equal(
    devR2.feedKeyCommand,
    "(trap 'rm -f /tmp/taosync.pub' EXIT; wget -O /tmp/taosync.pub 'https://cdn.20240303.xyz/taosync-release/openwrt/taosync.pub' && opkg-key add /tmp/taosync.pub)",
  );

  const devWithNewer = buildOpenWrtUpdateGuide({
    target: 'openwrt-arm64',
    currentVersion: 'v0.5.5-dev-test-build3',
    latestVersion: 'v0.5.4',
    latestDevVersion: 'v0.5.5-dev-build8',
    channel: 'dev',
  });
  assert.equal(devWithNewer.version, 'v0.5.5-dev-build8');
  assert.equal(devWithNewer.archiveName, 'taoSync-v0.5.5-dev-build8-openwrt-arm64.tar.gz');
  assert.equal(devWithNewer.githubReleasesUrl, null);
  assert.equal(devWithNewer.cnbReleasesUrl, 'https://cnb.cool/dr34m/taosync/-/releases/tag/v0.5.5-dev-build8');

  const fallback = buildOpenWrtUpdateGuide({
    target: 'invalid-target',
    currentVersion: 'v0.5.4',
    latestVersion: '',
    mirror: 'unknown',
  });
  assert.equal(fallback.target, 'openwrt-amd64');
  assert.equal(fallback.arch, 'amd64');
  assert.equal(fallback.mirror, 'esa');
  assert.equal(fallback.archiveName, 'taoSync-v0.5.4-openwrt-amd64.tar.gz');
  assert.equal(fallback.githubReleasesUrl, 'https://github.com/dr34m-cn/taosync/releases/latest');
});

test('resolveUpdateCheckFeedback classifies newer release, up-to-date, ahead dev build, dev channel, unauthorized, and failed checks', () => {
  assert.deepEqual(
    resolveUpdateCheckFeedback({ currentVersion: 'v0.5.4', latestVersion: 'v0.5.5', hasUpdate: true, checked: true }),
    { status: 'update_available', channel: 'stable', currentVersion: 'v0.5.4', latestVersion: 'v0.5.5' },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback({ currentVersion: 'v0.5.5', latestVersion: 'v0.5.5', hasUpdate: false, checked: true }),
    { status: 'up_to_date', channel: 'stable', currentVersion: 'v0.5.5', latestVersion: 'v0.5.5' },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback({ currentVersion: 'v0.5.5-dev-test-build4', latestVersion: 'v0.5.4', hasUpdate: false, checked: true }),
    { status: 'ahead', channel: 'stable', currentVersion: 'v0.5.5-dev-test-build4', latestVersion: 'v0.5.4' },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback({ unauthorized: true, channel: 'stable', message: 'Expired' }, 'v0.5.4'),
    { status: 'unauthorized', channel: 'stable', currentVersion: 'v0.5.4', latestVersion: null, message: 'Expired' },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback({ currentVersion: 'v0.5.4', latestVersion: null, hasUpdate: false, checked: true, channel: 'dev' }),
    { status: 'no_preview', channel: 'dev', currentVersion: 'v0.5.4', latestVersion: null },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback({ currentVersion: 'v0.5.4', latestVersion: null, hasUpdate: false, checked: false }),
    { status: 'error', channel: 'stable', currentVersion: 'v0.5.4', latestVersion: null },
  );
  assert.deepEqual(
    resolveUpdateCheckFeedback(null, 'v0.5.4'),
    { status: 'error', channel: 'stable', currentVersion: 'v0.5.4', latestVersion: null },
  );

  const devCheck = buildDevUpdateCheckFromReleases({
    currentVersion: 'v0.5.5-dev-test-build3',
    latestVersion: 'v0.5.4',
    versions: [
      { version: 'v0.5.4', channel: 'stable' },
      { version: 'v0.5.5-dev-test-build5', channel: 'dev' },
      { version: 'v0.5.5-dev-build9', channel: 'dev' },
    ],
  });
  assert.deepEqual(devCheck, {
    currentVersion: 'v0.5.5-dev-test-build3',
    latestVersion: 'v0.5.5-dev-build9',
    latestDevVersion: 'v0.5.5-dev-build9',
    hasUpdate: true,
    checked: true,
    channel: 'dev',
  });
});

test('resolveOpenWrtCheckAlert stays silent on passive non-update checks and renders manual check feedback', () => {
  const aheadPassive = {
    currentVersion: 'v0.5.5-dev-test-build5',
    latestVersion: 'v0.5.4',
    hasUpdate: false,
    checked: true,
  };
  const upToDatePassive = {
    currentVersion: 'v0.5.4',
    latestVersion: 'v0.5.4',
    hasUpdate: false,
    checked: true,
  };
  const failedPassive = {
    currentVersion: 'v0.5.5-dev-test-build5',
    latestVersion: null,
    hasUpdate: false,
    checked: false,
  };
  const updateAvailablePassive = {
    currentVersion: 'v0.5.4',
    latestVersion: 'v0.5.5',
    hasUpdate: true,
    checked: true,
  };

  assert.equal(resolveOpenWrtCheckAlert(null, aheadPassive, 'v0.5.5-dev-test-build5'), null);
  assert.equal(resolveOpenWrtCheckAlert(null, upToDatePassive, 'v0.5.4'), null);
  assert.equal(resolveOpenWrtCheckAlert(null, failedPassive, 'v0.5.5-dev-test-build5'), null);
  assert.deepEqual(
    resolveOpenWrtCheckAlert(null, updateAvailablePassive, 'v0.5.4'),
    {
      type: 'warning',
      key: 'programUpdate.checkAlertUpdateAvailable',
      params: { latest: 'v0.5.5', current: 'v0.5.4' },
    },
  );

  assert.deepEqual(
    resolveOpenWrtCheckAlert(resolveUpdateCheckFeedback(aheadPassive), aheadPassive, 'v0.5.5-dev-test-build5'),
    {
      type: 'info',
      key: 'programUpdate.checkResultAhead',
      params: { current: 'v0.5.5-dev-test-build5', latest: 'v0.5.4' },
    },
  );
  assert.deepEqual(
    resolveOpenWrtCheckAlert(
      resolveUpdateCheckFeedback({ currentVersion: 'v0.5.5', latestVersion: 'v0.5.5-dev-build7', hasUpdate: false, checked: true, channel: 'dev' }),
      null,
      'v0.5.5',
    ),
    {
      type: 'info',
      key: 'programUpdate.checkResultAheadPreview',
      params: { current: 'v0.5.5', latest: 'v0.5.5-dev-build7' },
    },
  );
  assert.deepEqual(
    resolveOpenWrtCheckAlert(
      resolveUpdateCheckFeedback({ unauthorized: true, message: 'Session expired' }, 'v0.5.4'),
      null,
      'v0.5.4',
    ),
    {
      type: 'warning',
      key: 'network.loginExpired',
      params: {},
      message: 'Session expired',
    },
  );
  assert.deepEqual(
    resolveOpenWrtCheckAlert(resolveUpdateCheckFeedback(upToDatePassive), upToDatePassive, 'v0.5.4'),
    {
      type: 'success',
      key: 'programUpdate.checkResultUpToDate',
      params: { current: 'v0.5.4' },
    },
  );
  assert.deepEqual(
    resolveOpenWrtCheckAlert(resolveUpdateCheckFeedback(null, 'v0.5.5-dev-test-build5'), null, 'v0.5.5-dev-test-build5'),
    {
      type: 'error',
      key: 'programUpdate.checkResultFailed',
      params: {},
    },
  );
});
