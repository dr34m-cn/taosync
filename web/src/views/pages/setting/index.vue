<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { getSettings, updateSettings } from "@/api/settings";
import { parseTime } from "@/utils/utils";
import { useAppStore } from "@/store/useAppStore";
import { useUpdateNoticeStore } from "@/store/useUpdateNoticeStore";
import { resolveUpdateCheckFeedback } from "@/utils/programUpdate";
import { ElMessage } from "element-plus";
import { Check, Link, Operation, QuestionFilled, Refresh, User } from "@element-plus/icons-vue";
import { useI18n } from "vue-i18n";
import ProgramUpdate from './ProgramUpdate.vue';
import ApiKey from './ApiKey.vue';
import HttpsSettings from './HttpsSettings.vue';

const appStore = useAppStore();
const updateNoticeStore = useUpdateNoticeStore();
const { t } = useI18n();
const form = ref({});
const formRef = ref();
const loading = ref(false);
const saving = ref(false);
const ready = ref(false);
const programUpdateReady = ref(false);
const highlightProgramUpdate = ref(false);
const dismissedUpdateVersion = ref('');
const manualCheckFeedback = ref(null);
let highlightTimer = null;
let focusClearTimer = null;
let unmounted = false;
const numericFields = ["task_save", "timeout", "source_full_scan_days"];
const rules = Object.fromEntries(numericFields.map(key => [key, [{ type: "number", required: true, min: 0, message: t(`setting.${key}`), trigger: "blur" }]]));

const updateNotice = computed(() => (
  updateNoticeStore.hasVisibleUpdate && dismissedUpdateVersion.value !== updateNoticeStore.latestVersion
    ? updateNoticeStore.checkResult
    : null
));

const load = async () => {
  loading.value = true;
  try {
    const { data } = await getSettings();
    form.value = { ...data };
    ready.value = true;
  } catch {
    ready.value = false;
  } finally {
    loading.value = false;
  }
};

const save = async () => {
  if (saving.value || !await formRef.value.validate().catch(() => false)) return;
  saving.value = true;
  try {
    const { data } = await updateSettings({ ...form.value });
    form.value = { ...data };
    ElMessage.success(t("setting.saved"));
  } catch {
    // Keep the draft available for retry after a failed save.
  } finally {
    saving.value = false;
  }
};

const applyUpdateCheck = (result) => {
  updateNoticeStore.applyCheckResult(result);
};

const dismissUpdateNotice = () => {
  dismissedUpdateVersion.value = updateNotice.value?.latestVersion || '';
};

const checkUpdate = async (options = {}) => {
  const manual = Boolean(options?.manual);
  const channel = options?.channel === 'dev' ? 'dev' : 'stable';
  const result = await updateNoticeStore.checkUpdate({ force: manual, channel });
  if (!manual || unmounted) {
    return result;
  }
  const feedback = resolveUpdateCheckFeedback(result, updateNoticeStore.updateInfo?.version || result?.currentVersion);
  manualCheckFeedback.value = feedback;
  if (feedback.status === 'unauthorized') {
    ElMessage.warning(feedback.message || t('network.loginExpired'));
  } else if (feedback.status === 'no_preview') {
    ElMessage.info(t('programUpdate.checkResultNoPreview'));
  } else if (feedback.status === 'update_available') {
    dismissedUpdateVersion.value = '';
    ElMessage.warning(t('programUpdate.checkResultUpdateAvailable', {
      latest: feedback.latestVersion,
    }));
  } else if (feedback.status === 'up_to_date') {
    ElMessage.success(t('programUpdate.checkResultUpToDate', {
      current: feedback.currentVersion || feedback.latestVersion,
    }));
  } else if (feedback.status === 'ahead') {
    ElMessage.info(t(
      feedback.channel === 'dev' ? 'programUpdate.checkResultAheadPreview' : 'programUpdate.checkResultAhead',
      {
        current: feedback.currentVersion,
        latest: feedback.latestVersion,
      },
    ));
  } else {
    ElMessage.error(t('programUpdate.checkResultFailed'));
  }
  return result;
};

const clearCheckFeedback = () => {
  manualCheckFeedback.value = null;
};

const triggerProgramUpdateHighlight = () => {
  highlightProgramUpdate.value = false;
  clearTimeout(highlightTimer);
  nextTick(() => {
    highlightProgramUpdate.value = true;
    highlightTimer = setTimeout(() => {
      highlightProgramUpdate.value = false;
    }, 2000);
  });
};

const scrollToProgramUpdate = ({ highlight = false } = {}) => {
  const target = document.getElementById("program-update-section") || document.getElementById("program-update-title");
  target?.scrollIntoView({ behavior: "smooth", block: "start" });
  if (highlight) {
    triggerProgramUpdateHighlight();
  }
};

const focusProgramUpdateIfPending = ({ highlight = false } = {}) => {
  if (!updateNoticeStore.pendingFocusProgramUpdate) return;
  nextTick(() => {
    scrollToProgramUpdate({ highlight });
  });
  if (ready.value && programUpdateReady.value) {
    clearTimeout(focusClearTimer);
    focusClearTimer = null;
    updateNoticeStore.clearPendingFocusProgramUpdate();
  } else if (!focusClearTimer) {
    focusClearTimer = setTimeout(() => {
      focusClearTimer = null;
      if (updateNoticeStore.pendingFocusProgramUpdate) {
        scrollToProgramUpdate({ highlight: false });
        updateNoticeStore.clearPendingFocusProgramUpdate();
      }
    }, 1500);
  }
};

const handleProgramUpdateReady = () => {
  programUpdateReady.value = true;
  focusProgramUpdateIfPending({ highlight: false });
};

watch(
  () => updateNoticeStore.focusProgramUpdateTick,
  () => {
    focusProgramUpdateIfPending({ highlight: true });
  },
);

watch(ready, (isReady) => {
  if (isReady) {
    focusProgramUpdateIfPending({ highlight: false });
  }
});

onMounted(() => {
  load();
  focusProgramUpdateIfPending({ highlight: true });
});
onBeforeUnmount(() => {
  unmounted = true;
  clearTimeout(highlightTimer);
  clearTimeout(focusClearTimer);
});
</script>

<template>
  <main class="setting" aria-labelledby="settings-title">
    <header class="page-heading">
      <h1 id="settings-title">{{ $t('setting.title') }}</h1>
      <div v-if="appStore.user" class="account-info">
        <span><el-icon aria-hidden="true"><User /></el-icon>{{ $t('setting.username') }}: {{ appStore.user.userName }}</span>
        <span>{{ $t('common.createdAt') }}: {{ parseTime(appStore.user.createTime) }}</span>
      </div>
    </header>

    <el-alert
      v-if="updateNotice"
      class="update-banner"
      type="warning"
      show-icon
      :title="$t('setting.updateAvailableTitle', { latest: updateNotice.latestVersion })"
      @close="dismissUpdateNotice"
    >
      <div class="update-banner-body">
        <span>{{ $t('setting.updateAvailableDesc', { current: updateNotice.currentVersion, latest: updateNotice.latestVersion }) }}</span>
        <div class="update-banner-links">
          <a href="https://github.com/dr34m-cn/taosync/releases/latest" target="_blank" rel="noopener noreferrer">
            {{ $t('setting.downloadLatest') }}
          </a>
          <a href="#program-update-title" @click.prevent="scrollToProgramUpdate">
            {{ $t(updateNoticeStore.isOpenWrt ? 'setting.viewUpdateGuide' : 'setting.goToProgramUpdate') }}
          </a>
        </div>
      </div>
    </el-alert>

    <section class="settings-section policy-section" aria-labelledby="policy-title" v-loading="loading" :aria-busy="loading">
      <h2 id="policy-title" class="section-heading"><el-icon aria-hidden="true"><Operation /></el-icon>{{ $t("setting.syncSettings") }}</h2>
      <el-form v-if="ready" ref="formRef" :model="form" :rules="rules" label-position="left" hide-required-asterisk :disabled="saving" @submit.prevent="save">
        <div class="settings-fields">
          <el-form-item v-for="key in numericFields" :key="key" :prop="key" :label="$t(`setting.${key}`)" class="setting-row policy-field">
            <template #label>
              <span class="field-label">{{ $t(`setting.${key}`) }}</span>
              <span :id="`${key}-hint`" class="field-note">{{ $t(`setting.${key}Hint`) }}</span>
            </template>
            <div class="number-control">
              <el-input-number v-model="form[key]" :min="0" :step="1" :precision="key === 'source_full_scan_days' ? undefined : 0"
                :aria-label="$t(`setting.${key}`)" :aria-describedby="`${key}-hint`" :controls="false" />
              <span class="field-unit">{{ $t(key === 'timeout' ? 'setting.hours' : 'setting.days') }}</span>
            </div>
          </el-form-item>
          <el-form-item class="setting-row" :label="$t('setting.anonymous_stats')">
            <template #label>
              <span class="field-label">{{ $t('setting.anonymous_stats') }}
                <el-tooltip :content="$t('setting.statsHint')" placement="top" :popper-style="{ maxWidth: 'min(360px, 85vw)' }">
                  <el-button link :icon="QuestionFilled" :aria-label="$t('setting.statsHint')" />
                </el-tooltip>
              </span>
            </template>
            <el-switch v-model="form.anonymous_stats" :aria-label="$t('setting.anonymous_stats')" />
          </el-form-item>
          <el-form-item class="setting-row auth-server" :label="$t('setting.aliyun_auth_server')">
            <template #label>
              <span class="field-label">{{ $t('setting.aliyun_auth_server') }}</span>
            </template>
            <el-input v-model="form.aliyun_auth_server" :aria-label="$t('setting.aliyun_auth_server')" :prefix-icon="Link" />
          </el-form-item>
        </div>
        <div class="form-actions">
          <details class="field-reference">
            <summary>{{ $t("setting.configKeys") }}</summary>
            <dl>
              <template v-for="key in [...numericFields, 'anonymous_stats', 'aliyun_auth_server']" :key="key">
                <dt>{{ $t(`setting.${key}`) }}</dt><dd><code>{{ key }}</code></dd>
              </template>
            </dl>
          </details>
          <el-button type="primary" native-type="submit" :icon="Check" :loading="saving">{{ $t('setting.saveAndApply') }}</el-button>
        </div>
      </el-form>
      <el-button v-else-if="!loading" @click="load" :icon="Refresh">{{ $t('retry') }}</el-button>
    </section>

    <HttpsSettings class="settings-section" />
    <ApiKey class="settings-section" />
    <ProgramUpdate
      id="program-update-section"
      class="settings-section"
      :class="{ 'is-highlighted': highlightProgramUpdate }"
      :update-check="updateNoticeStore.checkResult"
      :latest-dev-version="updateNoticeStore.latestDevVersion"
      :checking-update="updateNoticeStore.checking"
      :check-feedback="manualCheckFeedback"
      @update-check="applyUpdateCheck"
      @check-update="checkUpdate"
      @clear-check-feedback="clearCheckFeedback"
      @ready="handleProgramUpdateReady"
    />
    <footer class="setting-footer">
      <span>{{ $t('setting.version') }}</span>
      <a href="https://github.com/dr34m-cn/taosync/issues" target="_blank" rel="noopener noreferrer">{{ $t('setting.issues') }}</a>
    </footer>
  </main>
</template>

<style scoped>
.setting {
  max-width: 1120px;
  margin-inline: auto;
  padding: 32px clamp(16px, 3.5%, 40px) 16px;
  box-sizing: border-box;
  color: var(--text-primary);
  font-family: var(--el-font-family);
  container-type: inline-size;
}
.page-heading, .account-info, .form-actions, .setting-footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}
.page-heading { gap: 12px 24px; justify-content: space-between; margin-bottom: 24px; }
.update-banner { margin-bottom: 20px; border-radius: 12px; }
.update-banner-body { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 16px; margin-top: 4px; }
.update-banner-links { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.update-banner-links a { color: var(--el-color-primary); font-weight: 500; text-underline-offset: 3px; }
h1 { margin: 0; font-size: 26px; font-weight: 650; line-height: 1.4; }
.account-info { gap: 4px 16px; }
.account-info span { min-width: 0; overflow-wrap: anywhere; }
.account-info .el-icon { margin-right: 6px; vertical-align: -2px; }
.account-info, .setting-footer { font-size: 12px; line-height: 1.6; color: var(--text-secondary); }
.settings-section {
  margin-bottom: 20px;
  padding: 24px;
  border: 1px solid var(--border-color);
  border-radius: 12px;
  background: var(--home-item-background-color);
  transition: border-color 0.3s ease, box-shadow 0.3s ease;
}
.settings-section.is-highlighted {
  border-color: var(--el-color-primary);
  box-shadow: 0 0 0 3px var(--el-color-primary-light-8);
}
.setting :deep(.section-heading) { display: flex; align-items: center; gap: 10px; margin: 0; font-size: 17px; font-weight: 600; line-height: 1.5; }
.setting :deep(.settings-section > .section-heading) { margin-bottom: 16px; }
.setting :deep(.section-toolbar) { display: flex; align-items: center; gap: var(--toolbar-gap, 12px); }
.setting :deep(.section-heading > .el-icon) { width: 32px; height: 32px; border-radius: 9px; background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.setting-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(160px, 42%);
  align-items: center;
  column-gap: 32px;
  margin: 0;
  padding-block: 20px;
}
.setting-row + .setting-row { border-top: 1px solid var(--border-color); }
.setting-row :deep(.el-form-item__label) { display: block; height: auto; padding: 0; line-height: 1.5; text-align: start; }
.setting-row :deep(.el-form-item__content) { min-width: 0; justify-content: flex-end; }
.field-label { display: block; color: var(--text-primary); font-size: 14px; font-weight: 500; overflow-wrap: anywhere; }
.field-note { display: block; margin-top: 5px; color: var(--text-secondary); font-size: 12px; line-height: 1.6; }
.number-control { display: flex; align-items: center; gap: 12px; }
.number-control .el-input-number { width: 120px; }
.field-unit { min-width: 28px; color: var(--text-secondary); font-size: 13px; }
.setting-row :deep(.el-input__wrapper) { min-height: 36px; box-sizing: border-box; border-radius: 7px; }
.setting-row :deep(input[type='number']) { -moz-appearance: textfield; appearance: textfield; }
.setting-row :deep(input[type='number']::-webkit-inner-spin-button),
.setting-row :deep(input[type='number']::-webkit-outer-spin-button) { -webkit-appearance: none; margin: 0; }
.form-actions {
  gap: 12px 24px;
  justify-content: space-between;
  align-items: flex-start;
  margin: 4px -24px -24px;
  padding: 16px 24px;
  border-top: 1px solid var(--border-color);
  border-radius: 0 0 12px 12px;
  background: var(--background-color);
}
.field-reference { min-width: 0; font-size: 12px; color: var(--text-secondary); }
.field-reference summary { line-height: 32px; cursor: pointer; }
.field-reference dl { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 6px 16px; margin: 8px 0 0; }
.field-reference dt, .field-reference dd { margin: 0; overflow-wrap: anywhere; }
.setting-footer { gap: 8px 20px; justify-content: space-between; padding-top: 0; }
.setting-footer a { color: inherit; text-underline-offset: 3px; }
.setting-footer a:hover, .field-reference summary:hover { color: var(--el-color-primary); }
@container (max-width: 600px) {
  .setting-row { grid-template-columns: minmax(0, 1fr); gap: 12px; padding-block: 16px; }
  .setting-row :deep(.el-form-item__content) { justify-content: flex-start; }
  .setting-row.is-error { padding-bottom: 28px; }
  .number-control { width: 100%; }
  .number-control .el-input-number { flex: 1; width: auto; }
}
@media (max-width: 768px) {
  .setting { padding: 20px 16px 16px; }
  .page-heading { display: grid; gap: 10px; margin-bottom: 20px; }
  h1 { font-size: 23px; }
  .account-info { gap: 4px 12px; }
  .settings-section { padding: 20px 16px; margin-bottom: 16px; }
  .form-actions { margin: 4px -16px -20px; padding: 16px; }
}
</style>
