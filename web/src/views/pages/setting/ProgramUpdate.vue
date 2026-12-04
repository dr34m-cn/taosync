<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { Close, CopyDocument, Download, Refresh, Upload, UploadFilled, Warning } from '@element-plus/icons-vue';
import axios from 'axios';
import { useI18n } from 'vue-i18n';
import { useUpdateNoticeStore } from '@/store/useUpdateNoticeStore';
import {
  AUTO_SOURCE_OPTION,
  LATEST_STABLE_OPTION,
  buildOpenWrtUpdateGuide,
  buildSourceOptions,
  buildUpdateCheckFromReleases,
  buildVersionOptions,
  formatByteSize,
  formatSourceLabel,
  isCurrentVersionSelected,
  reconcileSelectedSource,
  resolveCurrentVersionStatus,
  resolveDefaultOpenWrtChannel,
  resolveOnlinePollAction,
  resolveOnlinePollErrorAction,
  resolveSelectedVersionEntry,
} from '@/utils/programUpdate';

const props = defineProps({
  updateCheck: {
    type: Object,
    default: null,
  },
  checkingUpdate: {
    type: Boolean,
    default: false,
  },
  checkFeedback: {
    type: Object,
    default: null,
  },
});

const emit = defineEmits(['update-check', 'check-update', 'ready']);

const { t, locale } = useI18n();
const updateNoticeStore = useUpdateNoticeStore();
const endpoint = '/svr/settings/update';
const info = ref(null);
const releases = ref(null);
const releasesLoading = ref(false);
const releasesError = ref('');
const selectedVersion = ref(LATEST_STABLE_OPTION);
const selectedSource = ref(AUTO_SOURCE_OPTION);
const includeDev = ref(false);
const onlineState = ref(null);
const cancelingOnline = ref(false);

const files = ref([]);
const file = computed(() => files.value[0]?.raw);
const phase = ref('loading');
const message = ref('');
const progress = ref(0);
const controller = new AbortController();
const receiptKey = 'taosync-program-update';
const signal = controller.signal;
let refreshTimer;

const openwrtMirror = ref(String(locale.value || '').toLowerCase().startsWith('zh') ? 'esa' : 'r2');
const openwrtChannel = ref('stable');
const openwrtChannelTouched = ref(false);
const openwrtFeedMethod = ref('ssh');
const openwrtOfflineExpanded = ref([]);

const onlineSupported = computed(() => Boolean(info.value?.onlineSupported ?? info.value?.supported));
const manualSupported = computed(() => Boolean(info.value?.manualSupported ?? info.value?.supported));
const isAndroidMode = computed(() => info.value?.mode === 'android');
const isOpenWrtMode = computed(() => info.value?.mode === 'openwrt');
const openwrtGuide = computed(() => buildOpenWrtUpdateGuide({
  target: info.value?.target,
  currentVersion: info.value?.version,
  latestVersion: props.updateCheck?.latestVersion,
  channel: openwrtChannel.value,
  mirror: openwrtMirror.value,
}));
const openwrtCheckAlert = computed(() => {
  const feedback = props.checkFeedback;
  if (feedback) {
    if (feedback.status === 'update_available') {
      return {
        type: 'warning',
        text: feedback.currentVersion
          ? t('programUpdate.checkAlertUpdateAvailable', {
              latest: feedback.latestVersion,
              current: feedback.currentVersion,
            })
          : t('programUpdate.checkResultUpdateAvailable', { latest: feedback.latestVersion }),
      };
    }
    if (feedback.status === 'up_to_date') {
      return {
        type: 'success',
        text: t('programUpdate.checkResultUpToDate', {
          current: feedback.currentVersion || feedback.latestVersion,
        }),
      };
    }
    if (feedback.status === 'ahead') {
      return {
        type: 'success',
        text: t('programUpdate.checkResultAhead', {
          current: feedback.currentVersion,
          latest: feedback.latestVersion,
        }),
      };
    }
    return {
      type: 'error',
      text: t('programUpdate.checkResultFailed'),
    };
  }
  if (props.updateCheck?.checked && props.updateCheck?.hasUpdate && props.updateCheck?.latestVersion) {
    const current = info.value?.version || props.updateCheck.currentVersion || '';
    return {
      type: 'warning',
      text: current
        ? t('programUpdate.checkAlertUpdateAvailable', {
            latest: props.updateCheck.latestVersion,
            current,
          })
        : t('programUpdate.checkResultUpdateAvailable', { latest: props.updateCheck.latestVersion }),
    };
  }
  return null;
});

watch(() => info.value?.version, (version) => {
  if (!openwrtChannelTouched.value && version) {
    openwrtChannel.value = resolveDefaultOpenWrtChannel(version);
  }
}, { immediate: true });
const versionOptions = computed(() => buildVersionOptions(releases.value, info.value?.version, { includeDev: includeDev.value }));
const selectedVersionEntry = computed(() => resolveSelectedVersionEntry(releases.value, selectedVersion.value, info.value?.version, { includeDev: includeDev.value }));
const isDevSelected = computed(() => selectedVersionEntry.value?.channel === 'dev');
const isCurrentSelected = computed(() => isCurrentVersionSelected(releases.value, selectedVersion.value, info.value?.version));
const versionStatus = computed(() => resolveCurrentVersionStatus(info.value?.version, props.updateCheck, releases.value));
const sourceOptions = computed(() => buildSourceOptions(releases.value, selectedVersion.value, info.value?.version, { includeDev: includeDev.value }));
const onlineBusy = computed(() => ['probing', 'downloading', 'verifying', 'restarting', 'installing'].includes(onlineState.value?.phase));
const onlineCanCancel = computed(() => ['probing', 'downloading'].includes(onlineState.value?.phase));
const busy = computed(() => ['confirm', 'upload', 'restart'].includes(phase.value) || onlineBusy.value);
const androidPackageReady = computed(() => isAndroidMode.value && Boolean(onlineState.value?.packageReady));
const androidInstallAlertType = computed(() => {
  const currentStatus = onlineState.value?.installStatus;
  if (currentStatus === 'installed' || currentStatus === 'prompted') return 'success';
  if (currentStatus === 'permission_required' || currentStatus === 'background_blocked') return 'warning';
  return 'info';
});
const canStartOnline = computed(() => {
  if (busy.value || phase.value === 'unknown' || releasesLoading.value || isCurrentSelected.value) return false;
  return Boolean(selectedVersionEntry.value && selectedVersionEntry.value.sources?.length);
});

const onlineProgressPercent = computed(() => {
  const current = onlineState.value;
  if (!current) return 0;
  if (['verifying', 'restarting', 'installing'].includes(current.phase)) return 100;
  if (current.phase === 'downloading' && current.totalBytes > 0) {
    return Math.min(100, Math.round((100 * current.downloadedBytes) / current.totalBytes));
  }
  return 0;
});

const onlineIndeterminate = computed(() => {
  const current = onlineState.value;
  if (!current) return false;
  return current.phase === 'probing' || current.phase === 'installing' || (current.phase === 'downloading' && !current.totalBytes);
});

const onlineStatusText = computed(() => {
  const current = onlineState.value;
  if (!current) return '';
  if (current.phase === 'probing') return t('programUpdate.probing');
  if (current.phase === 'downloading') {
    const sourceName = formatSourceLabel(current.source, locale.value) || current.source?.id || '';
    const loaded = formatByteSize(current.downloadedBytes || 0);
    if (current.totalBytes > 0) {
      return t('programUpdate.downloadingTotal', {
        source: sourceName,
        loaded,
        total: formatByteSize(current.totalBytes),
      });
    }
    return t('programUpdate.downloading', { source: sourceName, loaded });
  }
  if (current.phase === 'verifying') return t(isAndroidMode.value ? 'programUpdate.androidVerifying' : 'programUpdate.verifying');
  if (current.phase === 'installing') return t('programUpdate.androidInstalling');
  if (current.phase === 'restarting') return t('programUpdate.restarting');
  return current.message || '';
});

watch([releases, selectedVersion, includeDev, () => info.value?.version], () => {
  if (releases.value) {
    if (!versionOptions.value.length) {
      if (selectedVersion.value !== '') {
        selectedVersion.value = '';
      }
    } else {
      const validVersions = new Set(versionOptions.value.map(item => item.value));
      if (!validVersions.has(selectedVersion.value)) {
        selectedVersion.value = versionOptions.value[0].value;
      }
    }
  }
  selectedSource.value = reconcileSelectedSource(
    releases.value,
    selectedVersion.value,
    selectedSource.value,
    info.value?.version,
    { includeDev: includeDev.value },
  );
});

function reloadFrontend(id) {
  const url = new URL(window.location.href);
  url.searchParams.set('tao-update', id);
  // Change the document URL (before the hash route), not just the Vue route.
  window.location.replace(url.href);
}

async function status() {
  // Restart polling is deliberately quiet: a closed socket is expected here.
  const { data } = await axios.get(endpoint, { signal, timeout: 3500 });
  if (data.code !== 200) throw new Error(data.msg || t('programUpdate.readError'));
  return data.data;
}

async function fetchOnlineState() {
  const { data } = await axios.get(endpoint + '/online', {
    signal,
    timeout: 5000,
    headers: { 'Accept-Language': locale.value },
  });
  if (data.code !== 200) {
    const error = new Error(data.msg || t('programUpdate.readError'));
    error.isApiError = true;
    error.response = { status: data.code, data };
    throw error;
  }
  return data.data;
}

async function loadReleases() {
  if (!onlineSupported.value || releasesLoading.value) return;
  releasesLoading.value = true;
  releasesError.value = '';
  try {
    const { data } = await axios.get(endpoint + '/releases', {
      signal,
      timeout: 25000,
      headers: { 'Accept-Language': locale.value },
    });
    if (data.code !== 200) throw new Error(data.msg || t('programUpdate.releasesError'));
    releases.value = data.data;
    const checkSummary = buildUpdateCheckFromReleases(data.data, info.value?.version);
    if (checkSummary) emit('update-check', checkSummary);
  } catch (error) {
    if (!signal.aborted) {
      releasesError.value = error.response?.data?.msg || error.message || t('programUpdate.releasesError');
    }
  } finally {
    releasesLoading.value = false;
  }
}

async function waitForStart(id, { alreadyRestarted = false } = {}) {
  phase.value = 'restart';
  message.value = t('programUpdate.restarting');
  onlineState.value = null;
  const deadline = Date.now() + 180000;
  let unmatchedHealthyPolls = 0;
  while (!signal.aborted && Date.now() < deadline) {
    try {
      info.value = await status();
      if (info.value?.mode === 'android' || !info.value?.supported) {
        sessionStorage.removeItem(receiptKey);
        phase.value = 'idle';
        message.value = '';
        if (onlineSupported.value) loadReleases();
        return;
      }
      const result = info.value.result;
      if (result?.id === id && ['started', 'rollback'].includes(result.status)) {
        sessionStorage.removeItem(receiptKey);
        phase.value = result.status;
        message.value = t(result.status === 'started' ? 'programUpdate.started' : 'programUpdate.rollback');
        files.value = [];
        if (result.status === 'started') refreshTimer = setTimeout(() => reloadFrontend(id), 1000);
        return;
      }
      if (alreadyRestarted) {
        unmatchedHealthyPolls += 1;
        if (unmatchedHealthyPolls >= 4) {
          sessionStorage.removeItem(receiptKey);
          phase.value = 'error';
          message.value = t('programUpdate.onlineFailed');
          return;
        }
      }
    } catch { /* Service may be between processes. */ }
    await new Promise(resolve => setTimeout(resolve, 1500));
  }
  if (!signal.aborted) {
    phase.value = 'unknown';
    message.value = t('programUpdate.unknown');
  }
}

async function pollOnlineUpdate(activeId) {
  let lastPhase = onlineState.value?.phase || 'probing';
  let consecutiveNetworkErrors = 0;
  while (!signal.aborted) {
    try {
      const current = await fetchOnlineState();
      consecutiveNetworkErrors = 0;
      const decision = resolveOnlinePollAction(current, activeId, isAndroidMode.value ? 'android' : 'executable');
      onlineState.value = current;
      if (decision.action === 'wait_restart') {
        if (decision.receiptId) {
          sessionStorage.setItem(receiptKey, decision.receiptId);
          await waitForStart(decision.receiptId, { alreadyRestarted: decision.alreadyRestarted });
        }
        return;
      }
      lastPhase = current.phase;
      if (decision.action === 'ready_to_install') {
        phase.value = 'idle';
        message.value = '';
        return;
      }
      if (decision.action === 'error') {
        phase.value = 'error';
        message.value = decision.message || t('programUpdate.onlineFailed');
        return;
      }
      if (decision.action === 'cancelled' || decision.action === 'idle') {
        phase.value = 'idle';
        message.value = decision.message || '';
        if (decision.action === 'idle' && isAndroidMode.value) {
          try {
            info.value = await status();
          } catch { /* Keep current info if status refresh fails transiently. */ }
          loadReleases();
        }
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      consecutiveNetworkErrors += 1;
      const errorDecision = resolveOnlinePollErrorAction(
        lastPhase,
        error,
        activeId,
        consecutiveNetworkErrors,
        15,
        isAndroidMode.value ? 'android' : 'executable',
      );
      if (errorDecision.action === 'wait_restart') {
        sessionStorage.setItem(receiptKey, errorDecision.receiptId);
        await waitForStart(errorDecision.receiptId);
        return;
      }
      if (errorDecision.action === 'retry') {
        await new Promise(resolve => setTimeout(resolve, 1000));
        continue;
      }
      phase.value = 'error';
      message.value = error.response?.data?.msg || error.message;
      onlineState.value = null;
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 600));
  }
}

async function load() {
  const id = sessionStorage.getItem(receiptKey);
  if (id) return waitForStart(id);
  phase.value = 'loading';
  try {
    info.value = await status();
    updateNoticeStore.setUpdateInfo(info.value);
    phase.value = 'idle';
    emit('ready');
    const url = new URL(window.location.href);
    const refreshed = url.searchParams.get('tao-update');
    message.value = refreshed && refreshed === info.value.result?.id && info.value.result.status === 'started'
      ? t('programUpdate.complete') : '';
    if (refreshed) {
      url.searchParams.delete('tao-update');
      window.history.replaceState(window.history.state, '', url.href);
    }
    if (onlineSupported.value) {
      loadReleases();
      try {
        const current = await fetchOnlineState();
        if (['probing', 'downloading', 'verifying', 'restarting', 'installing'].includes(current.phase)) {
          onlineState.value = current;
          if (current.phase === 'restarting' && current.id) {
            sessionStorage.setItem(receiptKey, current.id);
            await waitForStart(current.id);
          } else {
            await pollOnlineUpdate(current.id);
          }
        } else if (current.phase === 'ready_to_install' && current.packageReady) {
          onlineState.value = current;
        }
      } catch { /* Online update status is optional during initial load. */ }
    } else {
      emit('check-update');
    }
  } catch (error) {
    phase.value = 'error';
    message.value = error.message;
    emit('ready');
  }
}

function stopWaiting() {
  sessionStorage.removeItem(receiptKey);
  load();
}

function select(uploadFile) {
  message.value = '';
  if (!uploadFile.size || uploadFile.size > info.value.maxBytes) {
    files.value = [];
    message.value = t('programUpdate.fileSize');
  } else {
    files.value = [uploadFile];
  }
}

function sourceDisplayName(option) {
  if (option.isAutoOption) return t('programUpdate.autoSource');
  return formatSourceLabel(option, locale.value);
}

function versionDisplayName(option) {
  if (option.isLatestOption) {
    return option.version
      ? t('programUpdate.latestStableWithVersion', { version: option.version })
      : t('programUpdate.latestStable');
  }
  return option.version;
}

async function startOnlineUpdate() {
  if (!canStartOnline.value) return;
  const targetVersion = selectedVersionEntry.value?.version;
  if (!targetVersion) return;
  const chosenSourceObj = sourceOptions.value.find(item => item.value === selectedSource.value);
  const chosenSourceLabel = chosenSourceObj ? sourceDisplayName(chosenSourceObj) : t('programUpdate.autoSource');
  const confirmTarget = selectedVersion.value === LATEST_STABLE_OPTION
    ? t('programUpdate.latestStableWithVersion', { version: targetVersion })
    : targetVersion;

  phase.value = 'confirm';
  const confirmKey = isAndroidMode.value
    ? (isDevSelected.value ? 'programUpdate.androidOnlineConfirmDev' : 'programUpdate.androidOnlineConfirm')
    : (isDevSelected.value ? 'programUpdate.onlineConfirmDev' : 'programUpdate.onlineConfirm');
  const confirmButtonText = t(isAndroidMode.value ? 'programUpdate.androidStartOnline' : 'programUpdate.startOnline');
  try {
    await ElMessageBox.confirm(
      t(confirmKey, {
        version: confirmTarget,
        source: chosenSourceLabel,
      }),
      t('programUpdate.confirmTitle'),
      { type: 'warning', confirmButtonText, cancelButtonText: t('common.cancel') },
    );
  } catch {
    phase.value = 'idle';
    return;
  }

  phase.value = 'idle';
  message.value = '';
  try {
    const { data } = await axios.post(
      endpoint + '/online',
      { version: selectedVersion.value, source: selectedSource.value },
      {
        signal,
        timeout: 30000,
        headers: { 'X-TaoSync-Update': '1', 'Accept-Language': locale.value },
      },
    );
    if (data.code !== 200 || !data.data?.id) {
      throw new Error(data.msg || t('programUpdate.noReceipt'));
    }
    onlineState.value = data.data;
    await pollOnlineUpdate(data.data.id);
  } catch (error) {
    if (!signal.aborted) {
      phase.value = 'error';
      message.value = error.response?.data?.msg || error.message;
      onlineState.value = null;
    }
  }
}

async function triggerAndroidInstall() {
  if (busy.value || !androidPackageReady.value) return;
  phase.value = 'idle';
  message.value = '';
  try {
    const { data } = await axios.post(
      endpoint + '/online/install',
      {},
      {
        signal,
        timeout: 20000,
        headers: { 'X-TaoSync-Update': '1', 'Accept-Language': locale.value },
      },
    );
    if (data.code !== 200 || !data.data?.id) {
      throw new Error(data.msg || t('programUpdate.onlineFailed'));
    }
    onlineState.value = data.data;
    await pollOnlineUpdate(data.data.id);
  } catch (error) {
    if (!signal.aborted) {
      phase.value = 'error';
      message.value = error.response?.data?.msg || error.message;
    }
  }
}

async function cancelOnlineUpdate() {
  if (!onlineCanCancel.value || cancelingOnline.value) return;
  cancelingOnline.value = true;
  try {
    await axios.delete(endpoint + '/online', {
      signal,
      timeout: 10000,
      headers: { 'X-TaoSync-Update': '1', 'Accept-Language': locale.value },
    });
  } catch { /* Poll loop will observe final state. */ } finally {
    cancelingOnline.value = false;
  }
}

async function install() {
  if (busy.value || !file.value) return;
  phase.value = 'confirm';
  try {
    await ElMessageBox.confirm(t('programUpdate.confirm', { name: file.value.name }), t('programUpdate.confirmTitle'),
      { type: 'warning', confirmButtonText: t('programUpdate.install'), cancelButtonText: t('common.cancel') });
  } catch { phase.value = 'idle'; return; }
  progress.value = 0;
  phase.value = 'upload';
  message.value = '';
  onlineState.value = null;
  try {
    const { data } = await axios.post(endpoint + '/upload', file.value, {
      signal, timeout: 600000,
      headers: { 'Content-Type': 'application/octet-stream', 'X-TaoSync-Update': '1', 'Accept-Language': locale.value },
      onUploadProgress: event => { progress.value = Math.round(100 * event.loaded / file.value.size); },
    });
    if (!data.data?.id) throw new Error(data.msg || t('programUpdate.noReceipt'));
    sessionStorage.setItem(receiptKey, data.data.id);
    await waitForStart(data.data.id);
  } catch (error) {
    phase.value = 'error';
    message.value = error.response?.data?.msg || error.message;
  }
}

async function copyOpenWrtText(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      const copied = document.execCommand('copy');
      document.body.removeChild(textarea);
      if (!copied) throw new Error('copy_failed');
    }
    ElMessage.success(t('programUpdate.openwrtCopied'));
  } catch {
    ElMessage.error(t('programUpdate.openwrtCopyFailed'));
  }
}

onMounted(load);
onBeforeUnmount(() => { clearTimeout(refreshTimer); controller.abort(); });
</script>

<template>
  <section class="program-update" aria-labelledby="program-update-title" :aria-busy="busy">
    <h2 id="program-update-title" class="section-heading"><el-icon aria-hidden="true"><Upload /></el-icon>{{ t('programUpdate.title') }}</h2>
    <p v-if="phase === 'loading'">{{ t('programUpdate.loading') }}</p>
    <div v-if="info" class="update-body">
      <div class="deployment">
        <dl class="platform-info">
          <div class="platform-item"><dt>{{ t('programUpdate.target') }}</dt><dd><code>{{ info.target }}</code></dd></div>
          <div class="platform-item"><dt>{{ t('programUpdate.arch') }}</dt><dd><code>{{ info.architecture || '—' }}</code></dd></div>
          <div class="platform-item">
            <dt>{{ t('programUpdate.currentVersion') }}</dt>
            <dd class="version-value">
              <code>{{ info.version || '—' }}</code>
              <el-tag
                v-if="versionStatus"
                size="small"
                :type="versionStatus.isLatest ? 'success' : 'warning'"
                effect="plain"
                class="version-status-tag"
              >
                {{ versionStatus.isLatest
                  ? t('programUpdate.upToDateTag')
                  : t('programUpdate.latestVersionTag', { version: versionStatus.latestVersion }) }}
              </el-tag>
            </dd>
          </div>
        </dl>
        <el-alert
          v-if="info.supported && info.container"
          type="warning"
          :closable="false"
          show-icon
          class="deployment-alert"
          :description="t('programUpdate.container')"
        />
        <el-alert
          v-else-if="isOpenWrtMode"
          type="info"
          :closable="false"
          show-icon
          class="deployment-alert"
          :description="t('programUpdate.openwrtNotice')"
        />
        <p v-else-if="!onlineSupported && !manualSupported" class="deployment-note">{{ t('programUpdate.unsupported') }}</p>
      </div>

      <div v-if="isOpenWrtMode" class="update-panel openwrt-guide-panel">
        <div class="panel-header">
          <h3 class="panel-title"><el-icon aria-hidden="true"><Download /></el-icon>{{ t('programUpdate.openwrtTitle') }}</h3>
          <el-button link size="small" :icon="Refresh" :loading="checkingUpdate" @click="emit('check-update')">
            {{ t('programUpdate.checkNow') }}
          </el-button>
        </div>

        <el-alert
          v-if="openwrtCheckAlert"
          :type="openwrtCheckAlert.type"
          :closable="false"
          show-icon
          class="panel-alert"
          :description="openwrtCheckAlert.text"
        />

        <div class="openwrt-feed-controls">
          <div class="openwrt-control-item">
            <span class="openwrt-control-label">{{ t('programUpdate.openwrtChannelLabel') }}</span>
            <el-radio-group
              v-model="openwrtChannel"
              size="small"
              :aria-label="t('programUpdate.openwrtChannelLabel')"
              @change="openwrtChannelTouched = true"
            >
              <el-radio-button value="stable">{{ t('programUpdate.stableTag') }}</el-radio-button>
              <el-radio-button value="dev">{{ t('programUpdate.previewChannel') }}</el-radio-button>
            </el-radio-group>
          </div>
          <div class="openwrt-control-item">
            <span class="openwrt-control-label">{{ t('programUpdate.openwrtMirrorLabel') }}</span>
            <el-radio-group
              v-model="openwrtMirror"
              size="small"
              :aria-label="t('programUpdate.openwrtMirrorLabel')"
            >
              <el-radio-button value="esa">{{ t('programUpdate.openwrtMirrorEsa') }}</el-radio-button>
              <el-radio-button value="r2">{{ t('programUpdate.openwrtMirrorR2') }}</el-radio-button>
            </el-radio-group>
          </div>
        </div>

        <el-alert
          v-if="openwrtGuide.channel === 'dev'"
          type="warning"
          :closable="false"
          show-icon
          class="panel-alert"
          :description="t('programUpdate.devWarning')"
        />

        <div class="openwrt-section-title">
          <span>{{ t('programUpdate.openwrtFeedTitle') }}</span>
          <el-tag size="small" type="success" effect="plain">{{ t('programUpdate.openwrtRecommendedTag') }}</el-tag>
        </div>

        <ol class="openwrt-steps">
          <li>
            <p class="openwrt-step-text">{{ t('programUpdate.openwrtFeedStepAddTitle') }}</p>
            <el-tabs v-model="openwrtFeedMethod" type="border-card" class="openwrt-method-tabs">
              <el-tab-pane name="ssh" :label="t('programUpdate.openwrtMethodSsh')">
                <p class="openwrt-step-text">{{ t('programUpdate.openwrtFeedStepAddSsh') }}</p>
                <div class="openwrt-command-box">
                  <pre class="openwrt-command"><code>{{ openwrtGuide.feedSetupCommand }}</code></pre>
                  <div class="openwrt-command-actions">
                    <el-button size="small" plain :icon="CopyDocument" @click="copyOpenWrtText(openwrtGuide.feedSetupCommand)">
                      {{ t('programUpdate.openwrtCopyCommand') }}
                    </el-button>
                  </div>
                </div>
              </el-tab-pane>
              <el-tab-pane name="luci" :label="t('programUpdate.openwrtMethodLuci')">
                <p class="openwrt-step-text">{{ t('programUpdate.openwrtFeedStepAddLuci') }}</p>
                <div class="openwrt-command-box">
                  <pre class="openwrt-command"><code>{{ openwrtGuide.feedLine }}</code></pre>
                  <div class="openwrt-command-actions">
                    <el-button size="small" plain :icon="CopyDocument" @click="copyOpenWrtText(openwrtGuide.feedLine)">
                      {{ t('programUpdate.openwrtCopyFeedLine') }}
                    </el-button>
                  </div>
                </div>
              </el-tab-pane>
            </el-tabs>
          </li>
          <li>
            <i18n-t keypath="programUpdate.openwrtFeedStepKey" tag="p" class="openwrt-step-text">
              <template #pubkey>
                <a :href="openwrtGuide.publicKeyUrl" target="_blank" rel="noopener noreferrer" class="openwrt-inline-link">taosync.pub</a>
              </template>
            </i18n-t>
            <div class="openwrt-command-box">
              <pre class="openwrt-command"><code>{{ openwrtGuide.feedKeyCommand }}</code></pre>
              <div class="openwrt-command-actions">
                <el-button size="small" plain :icon="CopyDocument" @click="copyOpenWrtText(openwrtGuide.feedKeyCommand)">
                  {{ t('programUpdate.openwrtCopyCommand') }}
                </el-button>
              </div>
            </div>
          </li>
          <li>
            <p class="openwrt-step-text">{{ t('programUpdate.openwrtFeedStepUpgrade') }}</p>
            <div class="openwrt-command-box">
              <pre class="openwrt-command"><code>{{ openwrtGuide.feedUpgradeCommand }}</code></pre>
              <div class="openwrt-command-actions">
                <el-button size="small" plain :icon="CopyDocument" @click="copyOpenWrtText(openwrtGuide.feedUpgradeCommand)">
                  {{ t('programUpdate.openwrtCopyCommand') }}
                </el-button>
              </div>
            </div>
          </li>
        </ol>

        <el-collapse v-model="openwrtOfflineExpanded" class="openwrt-offline-collapse">
          <el-collapse-item name="offline" :title="t('programUpdate.openwrtOfflineTitle')">
            <ol class="openwrt-steps">
              <li>
                <i18n-t keypath="programUpdate.openwrtStepDownload" tag="p" class="openwrt-step-text">
                  <template #archive><code class="openwrt-inline-code">{{ openwrtGuide.archiveName }}</code></template>
                </i18n-t>
                <div class="openwrt-links">
                  <a :href="openwrtGuide.githubReleasesUrl" target="_blank" rel="noopener noreferrer">
                    {{ t('programUpdate.openwrtGithubReleases') }}
                  </a>
                  <a :href="openwrtGuide.cnbReleasesUrl" target="_blank" rel="noopener noreferrer">
                    {{ t('programUpdate.openwrtCnbReleases') }}
                  </a>
                </div>
              </li>
              <li>
                <p class="openwrt-step-text">{{ t('programUpdate.openwrtStepCommand') }}</p>
                <div class="openwrt-command-box">
                  <pre class="openwrt-command"><code>{{ openwrtGuide.opkgCommand }}</code></pre>
                  <div class="openwrt-command-actions">
                    <el-button size="small" plain :icon="CopyDocument" @click="copyOpenWrtText(openwrtGuide.opkgCommand)">
                      {{ t('programUpdate.openwrtCopyCommand') }}
                    </el-button>
                  </div>
                </div>
              </li>
              <li>
                <p class="openwrt-step-text">{{ t('programUpdate.openwrtStepLuci') }}</p>
              </li>
            </ol>
          </el-collapse-item>
        </el-collapse>
      </div>

      <div v-if="onlineSupported || manualSupported" class="update-panels" :class="{ 'is-single': !(onlineSupported && manualSupported) }">
        <div v-if="onlineSupported" class="update-panel online-panel">
          <div class="panel-header">
            <h3 class="panel-title"><el-icon aria-hidden="true"><Download /></el-icon>{{ t('programUpdate.onlineTitle') }}</h3>
            <el-button link size="small" :icon="Refresh" :loading="releasesLoading" :disabled="busy" @click="loadReleases">
              {{ t('programUpdate.refreshReleases') }}
            </el-button>
          </div>
          <p class="panel-desc">{{ t(isAndroidMode ? 'programUpdate.androidOnlineDesc' : 'programUpdate.onlineDesc') }}</p>

          <div class="online-fields">
            <div class="online-field">
              <div class="field-label-row">
                <label for="update-version-select" class="field-label">{{ t('programUpdate.versionLabel') }}</label>
                <el-checkbox v-model="includeDev" :disabled="busy" class="preview-checkbox">
                  {{ t('programUpdate.previewChannel') }}
                </el-checkbox>
              </div>
              <el-select
                id="update-version-select"
                v-model="selectedVersion"
                :disabled="busy || releasesLoading || (Boolean(releases) && !versionOptions.length)"
                :placeholder="releases && !versionOptions.length ? t('programUpdate.noNewerVersion') : undefined"
                :aria-label="t('programUpdate.versionLabel')"
                class="full-select"
              >
                <el-option
                  v-for="option in versionOptions"
                  :key="option.value"
                  :value="option.value"
                  :label="versionDisplayName(option)"
                >
                  <div class="select-option-row">
                    <span>{{ option.isLatestOption ? t('programUpdate.latestStable') : option.version }}</span>
                    <span class="select-option-meta">
                      <el-tag v-if="!option.isLatestOption && option.channel === 'dev'" size="small" type="warning" effect="plain">DEV</el-tag>
                      <el-tag v-else-if="!option.isLatestOption" size="small" type="success" effect="plain">{{ t('programUpdate.stableTag') }}</el-tag>
                      <span v-if="option.isLatestOption && option.version" class="option-version-note">{{ option.version }}</span>
                      <span v-else-if="!option.isLatestOption && option.version === info.version" class="option-current-note">{{ t('programUpdate.currentTag') }}</span>
                    </span>
                  </div>
                </el-option>
              </el-select>
            </div>

            <div class="online-field">
              <label for="update-source-select" class="field-label">{{ t('programUpdate.sourceLabel') }}</label>
              <el-select
                id="update-source-select"
                v-model="selectedSource"
                :disabled="busy || releasesLoading || (Boolean(releases) && !versionOptions.length)"
                :aria-label="t('programUpdate.sourceLabel')"
                class="full-select"
              >
                <el-option
                  v-for="option in sourceOptions"
                  :key="option.value"
                  :value="option.value"
                  :label="sourceDisplayName(option)"
                >
                  <div class="select-option-row">
                    <span>{{ sourceDisplayName(option) }}</span>
                    <span v-if="option.isAutoOption" class="option-version-note">{{ t('programUpdate.autoSourceHint') }}</span>
                  </div>
                </el-option>
              </el-select>
            </div>
          </div>

          <el-alert
            v-if="isDevSelected"
            type="warning"
            :closable="false"
            show-icon
            class="panel-alert"
            :description="t('programUpdate.devWarning')"
          />

          <el-alert
            v-if="isCurrentSelected && selectedVersionEntry"
            type="info"
            :closable="false"
            show-icon
            class="panel-alert"
            :description="t('programUpdate.alreadyCurrent', { version: selectedVersionEntry.version })"
          />

          <p v-if="releasesError" class="panel-error">{{ releasesError }}</p>
          <el-alert
            v-else-if="releases && !versionOptions.length"
            type="info"
            :closable="false"
            show-icon
            class="panel-alert"
            :description="t('programUpdate.noNewerVersionHint')"
          />
          <p v-else-if="releases && !selectedVersionEntry" class="panel-hint">{{ t('programUpdate.noVersionForPlatform') }}</p>
          <p v-else-if="selectedVersionEntry && !selectedVersionEntry.sources?.length" class="panel-hint">{{ t('programUpdate.noSourceAvailable') }}</p>

          <div v-if="onlineBusy" class="online-progress" role="status" aria-live="polite">
            <el-progress :percentage="onlineProgressPercent" :indeterminate="onlineIndeterminate" :duration="2" />
            <p class="progress-text">
              {{ onlineStatusText }}
              <span v-if="onlineState?.latencyMs" class="latency-note">({{ onlineState.latencyMs }} ms)</span>
            </p>
          </div>

          <el-alert
            v-if="!onlineBusy && isAndroidMode && onlineState?.phase === 'ready_to_install' && onlineState?.message"
            :type="androidInstallAlertType"
            :closable="false"
            show-icon
            class="panel-alert"
            :description="onlineState.message"
          />

          <div class="panel-actions">
            <el-button
              v-if="onlineCanCancel"
              :icon="Close"
              :loading="cancelingOnline"
              @click="cancelOnlineUpdate"
            >
              {{ t('common.cancel') }}
            </el-button>
            <el-button
              v-if="!onlineBusy && androidPackageReady"
              type="success"
              :icon="Upload"
              :disabled="busy"
              @click="triggerAndroidInstall"
            >
              {{ onlineState?.version
                ? t('programUpdate.installNowVersion', { version: onlineState.version })
                : t('programUpdate.installNow') }}
            </el-button>
            <el-button
              v-if="!onlineBusy && androidPackageReady"
              tag="a"
              plain
              :icon="Download"
              :href="endpoint + '/online/package'"
              :download="onlineState?.packageFilename || 'taoSync-update.apk'"
              class="apk-download-link"
            >
              {{ t('programUpdate.downloadApk') }}
            </el-button>
            <el-button
              type="primary"
              :icon="Download"
              :loading="onlineBusy"
              :disabled="!canStartOnline"
              @click="startOnlineUpdate"
            >
              {{ t(isAndroidMode ? 'programUpdate.androidStartOnline' : 'programUpdate.startOnline') }}
            </el-button>
          </div>
        </div>

        <div v-if="manualSupported" class="update-panel manual-panel">
          <div class="panel-header">
            <h3 class="panel-title"><el-icon aria-hidden="true"><Upload /></el-icon>{{ t('programUpdate.manualTitle') }}</h3>
          </div>
          <i18n-t keypath="programUpdate.online" tag="p" class="panel-desc">
            <template #registry><a href="https://taoapi.dr34m.cn/" target="_blank" rel="noopener noreferrer">{{ t('programUpdate.registry') }}</a></template>
          </i18n-t>
          <p class="source-warning"><el-icon aria-hidden="true"><Warning /></el-icon><span>{{ t('programUpdate.source') }} <a href="https://github.com/dr34m-cn/taosync/releases" target="_blank" rel="noopener noreferrer">GitHub Releases</a></span></p>
          <el-alert
            type="warning"
            :closable="false"
            show-icon
            class="panel-alert"
            :description="t('programUpdate.manualDowngradeWarning')"
          />
          <div class="update-controls">
            <el-upload :file-list="files" drag :auto-upload="false" :disabled="busy" :on-change="select" :on-remove="() => files = []">
              <el-icon :size="28" class="upload-icon" aria-hidden="true"><UploadFilled /></el-icon>
              <div class="el-upload__text">{{ t('programUpdate.drop') }} <em>{{ t('programUpdate.select') }}</em></div>
              <div class="upload-hint">{{ t('programUpdate.hint') }}</div>
            </el-upload>
            <div class="panel-actions">
              <el-button plain :icon="Refresh" :loading="phase === 'upload' || phase === 'restart'" :disabled="!file || busy || phase === 'unknown'" @click="install">{{ t('programUpdate.install') }}</el-button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div role="status" aria-live="polite" class="update-status" :class="{ 'is-error': phase === 'error' || phase === 'rollback' }">
      <el-progress v-if="phase === 'upload'" :percentage="progress" />
      <p v-if="phase === 'upload'">{{ t(progress < 100 ? 'programUpdate.uploading' : 'programUpdate.verifying') }}</p>
      <p v-if="message">{{ message }}</p>
    </div>
    <div v-if="phase === 'unknown' || phase === 'started' || (!info && phase === 'error')" class="recovery-actions">
      <el-button v-if="phase === 'unknown' || (!info && phase === 'error')" :icon="Refresh" @click="load">{{ t('retry') }}</el-button>
      <el-button v-if="phase === 'unknown'" @click="stopWaiting">{{ t('programUpdate.stopWait') }}</el-button>
      <el-button v-if="phase === 'started'" :icon="Refresh" @click="reloadFrontend(info.result.id)">{{ t('programUpdate.reload') }}</el-button>
    </div>
  </section>
</template>

<style scoped>
.program-update,
#program-update-title {
  scroll-margin-top: 66px;
}
.update-body { display: grid; gap: 16px; }
.platform-info {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px 20px;
  margin: 0;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--background-color);
}
.platform-item { min-width: 0; }
.platform-info dt, .program-update p, .upload-hint { color: var(--text-secondary); font-size: 13px; line-height: 1.6; }
.platform-info dd { margin: 4px 0 0; font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
.version-value { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; }
.version-status-tag { font-weight: 500; }
.deployment-note { margin: 10px 0 0; }
.deployment-alert { margin-top: 12px; border-radius: 8px; }
.panel-alert { border-radius: 8px; }
.deployment-alert :deep(.el-alert__description),
.panel-alert :deep(.el-alert__description) { margin-top: 0; font-size: 13px; line-height: 1.6; }
.update-panels { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 16px; align-items: stretch; }
.update-panels.is-single { grid-template-columns: minmax(0, 1fr); }
.apk-download-link { text-decoration: none; }
.update-panel {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--border-color);
  border-radius: 10px;
  background: var(--background-color);
}
.panel-header { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.panel-title { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 15px; font-weight: 600; color: var(--text-primary); }
.panel-title .el-icon { color: var(--el-color-primary); }
.panel-desc { margin: 0; }
.panel-desc a { color: var(--el-color-primary); text-underline-offset: 3px; }
.online-fields { display: grid; gap: 12px; }
.online-field { display: grid; gap: 6px; }
.field-label-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.field-label { font-size: 13px; font-weight: 500; color: var(--text-primary); }
.preview-checkbox { height: auto; margin-right: 0; font-weight: 400; color: var(--text-secondary); }
.full-select { width: 100%; }
.select-option-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; width: 100%; }
.select-option-meta { display: inline-flex; align-items: center; gap: 6px; }
.option-version-note, .option-current-note { font-size: 12px; color: var(--text-secondary); }
.panel-error { margin: 0; color: var(--el-color-danger) !important; }
.panel-hint { margin: 0; color: var(--el-color-warning) !important; }
.online-progress { display: grid; gap: 6px; }
.progress-text { margin: 0; font-size: 12px; }
.latency-note { margin-left: 4px; color: var(--text-secondary); }
.panel-actions { margin-top: auto; display: flex; justify-content: flex-end; gap: 8px; flex-wrap: wrap; }
.program-update .source-warning { display: flex; align-items: baseline; gap: 7px; margin: 0; }
.source-warning .el-icon { align-self: flex-start; margin-top: 3px; color: var(--el-color-warning); }
.source-warning a { color: var(--text-primary); text-underline-offset: 3px; }
.update-controls { min-width: 0; display: flex; flex-direction: column; gap: 10px; flex: 1; }
.update-controls :deep(.el-upload-dragger) { padding: 20px 14px; border-radius: 8px; background: var(--home-item-background-color); }
.update-controls :deep(.el-upload:focus-visible .el-upload-dragger) { outline: 2px solid var(--el-color-primary); }
.update-controls :deep(.el-upload-dragger.is-dragover) { background: var(--el-color-primary-light-9); }
.update-controls :deep(.el-upload-list:empty) { display: none; }
.upload-icon { color: var(--el-color-primary); }
.el-upload__text { margin: 3px 0; }
.upload-hint { font-size: 12px; }
.update-status:not(:empty) { margin-top: 14px; }
.update-status p { margin: 8px 0 0; }
.update-status.is-error p { color: var(--el-color-danger); }
.recovery-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.recovery-actions .el-button { margin: 0; }
.openwrt-guide-panel { gap: 14px; }
.openwrt-feed-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 20px;
}
.openwrt-control-item {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.openwrt-control-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-secondary);
}
.openwrt-section-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}
.openwrt-method-tabs {
  margin-top: 8px;
  border-radius: 8px;
  overflow: hidden;
  border-color: var(--border-color);
  background: var(--background-color);
}
.openwrt-method-tabs :deep(.el-tabs__header) {
  margin: 0;
  background: var(--home-item-background-color);
  border-bottom-color: var(--border-color);
}
.openwrt-method-tabs :deep(.el-tabs__item) {
  height: 36px;
  line-height: 36px;
  font-size: 13px;
}
.openwrt-method-tabs :deep(.el-tabs__content) {
  padding: 12px 14px;
}
.openwrt-inline-link {
  color: var(--el-color-primary);
  font-weight: 500;
  text-underline-offset: 3px;
}
.openwrt-offline-collapse {
  border-radius: 8px;
  border: 1px solid var(--border-color);
  overflow: hidden;
  --el-collapse-header-bg-color: var(--home-item-background-color);
  --el-collapse-content-bg-color: var(--background-color);
  --el-collapse-border-color: var(--border-color);
}
.openwrt-offline-collapse :deep(.el-collapse-item__header) {
  padding: 0 14px;
  height: 42px;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}
.openwrt-offline-collapse :deep(.el-collapse-item__content) {
  padding: 14px;
}
.openwrt-steps {
  margin: 0;
  padding-left: 20px;
  display: grid;
  gap: 12px;
  color: var(--text-primary);
  font-size: 13px;
  line-height: 1.65;
}
.openwrt-step-text { margin: 0; color: var(--text-primary) !important; }
.openwrt-inline-code {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--home-item-background-color);
  border: 1px solid var(--border-color);
  font-size: 12px;
  word-break: break-all;
}
.openwrt-links { display: flex; flex-wrap: wrap; gap: 8px 18px; margin-top: 6px; }
.openwrt-links a { color: var(--el-color-primary); font-weight: 500; text-underline-offset: 3px; }
.openwrt-command-box { display: grid; gap: 8px; margin-top: 8px; }
.openwrt-command {
  margin: 0;
  padding: 12px 14px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--home-item-background-color);
  color: var(--text-primary);
  font-size: 12px;
  line-height: 1.6;
  overflow-x: auto;
  white-space: pre;
}
.openwrt-command-actions { display: flex; justify-content: flex-end; }
@container (max-width: 760px) {
  .update-panels { grid-template-columns: minmax(0, 1fr); }
}
@container (max-width: 540px) {
  .platform-info { grid-template-columns: minmax(0, 1fr); gap: 10px; }
}
</style>
