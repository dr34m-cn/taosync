export const LATEST_STABLE_OPTION = 'latest';
export const AUTO_SOURCE_OPTION = 'auto';
export const IGNORED_UPDATE_VERSION_STORAGE_KEY = 'taosync.update.ignoredVersion';

function resolveStorage(storage) {
  if (storage !== undefined) {
    return storage;
  }
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null;
  }
}

export function normalizeIgnoredUpdateVersion(value) {
  if (typeof value !== 'string') return '';
  return value.trim();
}

export function loadIgnoredUpdateVersion(storage) {
  const target = resolveStorage(storage);
  if (!target) return '';
  try {
    return normalizeIgnoredUpdateVersion(target.getItem(IGNORED_UPDATE_VERSION_STORAGE_KEY));
  } catch {
    return '';
  }
}

export function saveIgnoredUpdateVersion(version, storage) {
  const normalized = normalizeIgnoredUpdateVersion(version);
  const target = resolveStorage(storage);
  if (!target) return false;
  try {
    if (normalized) {
      target.setItem(IGNORED_UPDATE_VERSION_STORAGE_KEY, normalized);
    } else {
      target.removeItem(IGNORED_UPDATE_VERSION_STORAGE_KEY);
    }
    return true;
  } catch {
    return false;
  }
}

export function isUpdateVersionIgnored(latestVersion, ignoredVersion = '') {
  const latest = normalizeIgnoredUpdateVersion(latestVersion);
  const ignored = normalizeIgnoredUpdateVersion(ignoredVersion);
  return Boolean(latest && ignored && latest === ignored);
}

export function shouldShowUpdateNotice(checkResult, ignoredVersion = '') {
  if (!checkResult || !checkResult.hasUpdate) return false;
  const latest = normalizeIgnoredUpdateVersion(checkResult.latestVersion);
  if (!latest) return false;
  return !isUpdateVersionIgnored(latest, ignoredVersion);
}

const VERSION_CORE_RE = /^[vV]?(\d+(?:\.\d+)*)(?:-(.+))?$/;
const DEV_BUILD_RE = /(?:^|[-_.])build(\d+)$/i;
const TRAILING_DIGITS_RE = /(\d+)$/;

export function parseVersion(version) {
  if (typeof version !== 'string') return null;
  const text = version.trim();
  if (!text) return null;
  const match = VERSION_CORE_RE.exec(text);
  if (!match) return null;
  const core = match[1].split('.').map(part => Number.parseInt(part, 10));
  const suffix = match[2];
  if (suffix === undefined) {
    return { core, isStable: true, build: null };
  }
  const buildMatch = DEV_BUILD_RE.exec(suffix);
  if (buildMatch) {
    return { core, isStable: false, build: Number.parseInt(buildMatch[1], 10) };
  }
  const trailingMatch = TRAILING_DIGITS_RE.exec(suffix);
  if (trailingMatch) {
    return { core, isStable: false, build: Number.parseInt(trailingMatch[1], 10) };
  }
  return { core, isStable: false, build: -1 };
}

export function compareVersions(left, right) {
  const parsedLeft = parseVersion(left);
  const parsedRight = parseVersion(right);
  if (!parsedLeft || !parsedRight) return null;
  const width = Math.max(parsedLeft.core.length, parsedRight.core.length);
  for (let i = 0; i < width; i += 1) {
    const a = parsedLeft.core[i] ?? 0;
    const b = parsedRight.core[i] ?? 0;
    if (a !== b) return a > b ? 1 : -1;
  }
  if (parsedLeft.isStable !== parsedRight.isStable) {
    return parsedLeft.isStable ? 1 : -1;
  }
  if (parsedLeft.isStable) return 0;
  if (parsedLeft.build !== parsedRight.build) {
    return parsedLeft.build > parsedRight.build ? 1 : -1;
  }
  return 0;
}

export function isNewerVersion(candidate, current = '') {
  if (!parseVersion(candidate)) return false;
  const cur = String(current || '').trim();
  if (!cur || !parseVersion(cur)) return true;
  const cmp = compareVersions(candidate, cur);
  return cmp !== null && cmp > 0;
}

export function isDevVersionEntry(item) {
  if (!item) return false;
  if (item.channel === 'dev') return true;
  const parsed = parseVersion(item.version);
  return Boolean(parsed && !parsed.isStable);
}

function getNewerVersions(releases, currentVersion = '', { includeDev = false } = {}) {
  const versions = Array.isArray(releases?.versions) ? releases.versions : [];
  const current = String(currentVersion || releases?.currentVersion || '').trim();
  return versions.filter(item => {
    if (!includeDev && isDevVersionEntry(item)) return false;
    return isNewerVersion(item?.version, current);
  });
}

export function buildVersionOptions(releases, currentVersion = '', options = {}) {
  const versions = getNewerVersions(releases, currentVersion, options);
  const latestAvailable = Boolean(releases?.latestAvailable);
  const latestEntry = versions.find(item => item.isLatestStable) || null;
  const optionList = [];
  if (latestEntry) {
    optionList.push({
      value: LATEST_STABLE_OPTION,
      isLatestOption: true,
      version: latestEntry.version,
      available: latestAvailable || Boolean(latestEntry),
      channel: 'stable',
      publishedAt: latestEntry.publishedAt || null,
      filename: latestEntry.filename || null,
      sources: Array.isArray(latestEntry.sources) ? latestEntry.sources : [],
    });
  }
  for (const item of versions) {
    optionList.push({
      value: item.version,
      isLatestOption: false,
      version: item.version,
      available: true,
      channel: item.channel,
      isLatestStable: Boolean(item.isLatestStable),
      publishedAt: item.publishedAt || null,
      filename: item.filename || null,
      sources: Array.isArray(item.sources) ? item.sources : [],
    });
  }
  return optionList;
}

export function resolveSelectedVersionEntry(releases, selectedVersion = LATEST_STABLE_OPTION, currentVersion = '', options = {}) {
  const versions = getNewerVersions(releases, currentVersion, options);
  if (!selectedVersion || selectedVersion === LATEST_STABLE_OPTION) {
    return versions.find(item => item.isLatestStable) || null;
  }
  return versions.find(item => item.version === selectedVersion) || null;
}

export function isCurrentVersionSelected(releases, selectedVersion = LATEST_STABLE_OPTION, currentVersion = '') {
  const current = String(currentVersion || releases?.currentVersion || '').trim();
  if (!current) return false;
  const versions = Array.isArray(releases?.versions) ? releases.versions : [];
  const entry = (!selectedVersion || selectedVersion === LATEST_STABLE_OPTION)
    ? (versions.find(item => item.isLatestStable) || null)
    : (versions.find(item => item.version === selectedVersion) || null);
  return Boolean(entry?.version && entry.version === current);
}

export function resolveCurrentVersionStatus(currentVersion = '', updateCheck = null, releases = null) {
  const latest = String(releases?.latestVersion || updateCheck?.latestVersion || '').trim();
  if (!latest) return null;
  const current = String(currentVersion || releases?.currentVersion || updateCheck?.currentVersion || '').trim();
  return {
    isLatest: Boolean(current && current === latest),
    latestVersion: latest,
  };
}

export function resolveUpdateCheckFeedback(updateCheck = null, currentVersion = '') {
  const current = String(currentVersion || updateCheck?.currentVersion || '').trim();
  const latest = String(updateCheck?.latestVersion || '').trim();
  if (!updateCheck || !updateCheck.checked || !latest) {
    return {
      status: 'error',
      currentVersion: current,
      latestVersion: null,
    };
  }
  if (updateCheck.hasUpdate || (current && isNewerVersion(latest, current))) {
    return {
      status: 'update_available',
      currentVersion: current,
      latestVersion: latest,
    };
  }
  const cmp = current ? compareVersions(current, latest) : null;
  if (cmp !== null && cmp > 0) {
    return {
      status: 'ahead',
      currentVersion: current,
      latestVersion: latest,
    };
  }
  return {
    status: 'up_to_date',
    currentVersion: current || latest,
    latestVersion: latest,
  };
}

export function resolveOpenWrtCheckAlert(checkFeedback = null, updateCheck = null, currentVersion = '') {
  if (checkFeedback) {
    if (checkFeedback.status === 'update_available') {
      return {
        type: 'warning',
        key: checkFeedback.currentVersion
          ? 'programUpdate.checkAlertUpdateAvailable'
          : 'programUpdate.checkResultUpdateAvailable',
        params: {
          latest: checkFeedback.latestVersion,
          ...(checkFeedback.currentVersion ? { current: checkFeedback.currentVersion } : {}),
        },
      };
    }
    if (checkFeedback.status === 'up_to_date') {
      return {
        type: 'success',
        key: 'programUpdate.checkResultUpToDate',
        params: {
          current: checkFeedback.currentVersion || checkFeedback.latestVersion,
        },
      };
    }
    if (checkFeedback.status === 'ahead') {
      return {
        type: 'success',
        key: 'programUpdate.checkResultAhead',
        params: {
          current: checkFeedback.currentVersion,
          latest: checkFeedback.latestVersion,
        },
      };
    }
    return {
      type: 'error',
      key: 'programUpdate.checkResultFailed',
      params: {},
    };
  }
  if (updateCheck?.checked && updateCheck?.hasUpdate && updateCheck?.latestVersion) {
    const current = String(currentVersion || updateCheck.currentVersion || '').trim();
    return {
      type: 'warning',
      key: current
        ? 'programUpdate.checkAlertUpdateAvailable'
        : 'programUpdate.checkResultUpdateAvailable',
      params: {
        latest: updateCheck.latestVersion,
        ...(current ? { current } : {}),
      },
    };
  }
  return null;
}

export function buildUpdateCheckFromReleases(releases, currentVersion = '') {
  if (!releases || typeof releases !== 'object') return null;
  const releaseCurrent = String(releases.currentVersion || '').trim();
  const current = String(currentVersion || releaseCurrent).trim();
  const latest = String(releases.latestVersion || '').trim() || null;
  const sameCurrent = !currentVersion || current === releaseCurrent;
  const hasUpdate = sameCurrent && typeof releases.hasUpdate === 'boolean'
    ? releases.hasUpdate
    : Boolean(latest && current && isNewerVersion(latest, current));
  return {
    currentVersion: current,
    latestVersion: latest,
    hasUpdate,
    checked: true,
  };
}

export function resolveOnlinePollAction(state, activeId = null, mode = 'executable') {
  const phase = state?.phase || 'idle';
  if (phase === 'restarting') {
    if (mode === 'android') {
      return { action: 'idle', message: state?.message || '' };
    }
    return { action: 'wait_restart', receiptId: state?.id || activeId || null, alreadyRestarted: false };
  }
  if (phase === 'ready_to_install') {
    return {
      action: 'ready_to_install',
      installStatus: state?.installStatus || 'prompted',
      message: state?.message || '',
    };
  }
  if (phase === 'idle') {
    if (activeId && mode !== 'android') {
      return { action: 'wait_restart', receiptId: activeId, alreadyRestarted: true };
    }
    return { action: 'idle', message: state?.message || '' };
  }
  if (phase === 'error') {
    return { action: 'error', message: state?.message || '' };
  }
  if (phase === 'cancelled') {
    return { action: 'cancelled', message: state?.message || '' };
  }
  return { action: 'continue' };
}

export function resolveOnlinePollErrorAction(
  lastPhase,
  error,
  activeId = null,
  consecutiveNetworkErrors = 1,
  maxReconnectAttempts = 15,
  mode = 'executable',
) {
  if (error?.response || error?.isApiError || !activeId) {
    return { action: 'error' };
  }
  if (mode !== 'android' && ['verifying', 'restarting'].includes(lastPhase)) {
    return { action: 'wait_restart', receiptId: activeId };
  }
  if (
    (mode === 'android' ? ['downloading', 'verifying', 'installing'] : ['downloading']).includes(lastPhase)
    && consecutiveNetworkErrors <= maxReconnectAttempts
  ) {
    return { action: 'retry' };
  }
  return { action: 'error' };
}

export function buildSourceOptions(releases, selectedVersion = LATEST_STABLE_OPTION, currentVersion = '', options = {}) {
  const entry = resolveSelectedVersionEntry(releases, selectedVersion, currentVersion, options);
  const sources = Array.isArray(entry?.sources) ? entry.sources : [];
  return [
    { value: AUTO_SOURCE_OPTION, isAutoOption: true, id: AUTO_SOURCE_OPTION },
    ...sources.map(source => ({ ...source, value: source.id, isAutoOption: false })),
  ];
}

export function reconcileSelectedSource(releases, selectedVersion, currentSource, currentVersion = '', options = {}) {
  if (!currentSource || currentSource === AUTO_SOURCE_OPTION) {
    return AUTO_SOURCE_OPTION;
  }
  const sourceList = buildSourceOptions(releases, selectedVersion, currentVersion, options);
  return sourceList.some(item => item.value === currentSource) ? currentSource : AUTO_SOURCE_OPTION;
}

export function formatSourceLabel(source, locale = 'zh-CN') {
  if (!source) return '';
  const labels = source.labels;
  if (labels && typeof labels === 'object') {
    if (labels[locale]) return labels[locale];
    const normalized = String(locale || '').toLowerCase().startsWith('zh') ? 'zh-CN' : 'en';
    if (labels[normalized]) return labels[normalized];
  }
  return source.name || source.id || '';
}

export function formatByteSize(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value < 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let unit = 0;
  let scaled = value;
  while (unit < units.length - 1 && scaled >= 1024) {
    scaled /= 1024;
    unit += 1;
  }
  return unit === 0 ? `${Math.round(scaled)} B` : `${scaled.toFixed(scaled >= 100 ? 0 : 1)} ${units[unit]}`;
}

export const OPENWRT_FEED_MIRRORS = [
  {
    id: 'esa',
    baseUrl: 'https://tao-release.dr34m.cn/taosync-release/openwrt',
  },
  {
    id: 'r2',
    baseUrl: 'https://cdn.20240303.xyz/taosync-release/openwrt',
  },
];

export function buildOpenWrtUpdateGuide({
  target = '',
  currentVersion = '',
  latestVersion = '',
  channel = 'stable',
  mirror = 'esa',
} = {}) {
  const normalizedTarget = String(target || '').trim();
  const safeTarget = normalizedTarget.startsWith('openwrt-') ? normalizedTarget : 'openwrt-amd64';
  const arch = safeTarget.slice('openwrt-'.length) || 'amd64';
  const safeChannel = channel === 'dev' ? 'dev' : 'stable';
  const mirrorEntry = OPENWRT_FEED_MIRRORS.find(item => item.id === mirror) || OPENWRT_FEED_MIRRORS[0];
  const latest = String(latestVersion || '').trim();
  const current = String(currentVersion || '').trim();
  const version = latest || current || 'latest';
  const archiveName = `taoSync-${version}-${safeTarget}.tar.gz`;
  const githubReleasesUrl = latest
    ? `https://github.com/dr34m-cn/taosync/releases/tag/${encodeURIComponent(latest)}`
    : 'https://github.com/dr34m-cn/taosync/releases/latest';
  const cnbReleasesUrl = latest
    ? `https://cnb.cool/dr34m/taosync/-/releases/tag/${encodeURIComponent(latest)}`
    : 'https://cnb.cool/dr34m/taosync/-/releases';
  const feedUrl = `${mirrorEntry.baseUrl}/${safeChannel}/${arch}`;
  const publicKeyUrl = `${mirrorEntry.baseUrl}/taosync.pub`;
  const feedLine = `src/gz taosync ${feedUrl}`;
  const feedSetupCommand = [
    "sed -i '/^src\\/gz taosync /d' /etc/opkg/customfeeds.conf",
    `echo '${feedLine}' >> /etc/opkg/customfeeds.conf`,
  ].join('\n');
  const feedKeyCommand = [
    `wget -O /tmp/taosync.pub ${publicKeyUrl}`,
    'opkg-key add /tmp/taosync.pub',
    'rm -f /tmp/taosync.pub',
  ].join('\n');
  const feedUpgradeCommand = [
    'opkg update',
    'opkg upgrade taosync luci-app-taosync luci-i18n-taosync-zh-cn',
  ].join('\n');
  const opkgCommand = [
    `tar -xzf ${archiveName} &&`,
    `set -- ./taosync-abi-${arch}_1_*.ipk &&`,
    'if [ -f "$1" ]; then',
    '  abi=""',
    '  for cpu in $(opkg print-architecture | awk \'$2 != "all" && $2 != "noarch" {print $3, $2}\' | sort -nr | awk \'{print $2}\'); do',
    `    [ -f "./taosync-abi-${arch}_1_$cpu.ipk" ] && abi="./taosync-abi-${arch}_1_$cpu.ipk" && break`,
    '  done',
    `  [ -n "$abi" ] || { echo "No matching taosync-abi-${arch} package found" >&2; false; } && opkg install "$abi"`,
    'fi &&',
    'opkg install ./taosync_*.ipk ./luci-app-taosync_*.ipk ./luci-i18n-taosync-zh-cn_*.ipk &&',
    '/etc/init.d/taosync restart',
  ].join('\n');
  return {
    target: safeTarget,
    arch,
    channel: safeChannel,
    mirror: mirrorEntry.id,
    version,
    archiveName,
    feedUrl,
    publicKeyUrl,
    feedLine,
    feedSetupCommand,
    feedKeyCommand,
    feedUpgradeCommand,
    githubReleasesUrl,
    cnbReleasesUrl,
    opkgCommand,
  };
}
