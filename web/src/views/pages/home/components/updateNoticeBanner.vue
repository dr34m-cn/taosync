<script setup>
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { Bell } from '@element-plus/icons-vue';
import { useUpdateNoticeStore } from '@/store/useUpdateNoticeStore';

const router = useRouter();
const { t } = useI18n();
const updateStore = useUpdateNoticeStore();

const handleUpdateNow = () => {
  updateStore.requestFocusProgramUpdate();
  router.push('/setting');
};

const handleIgnore = () => {
  updateStore.ignoreVersion();
};
</script>

<template>
  <section
    v-if="updateStore.hasVisibleUpdate"
    class="mobile-update-banner"
    role="status"
    :aria-label="t('updateNotice.bannerAria')"
  >
    <div class="banner-info">
      <el-icon class="banner-icon" aria-hidden="true"><Bell /></el-icon>
      <span class="banner-text">
        {{ t('updateNotice.bannerText', { latest: updateStore.latestVersion }) }}
      </span>
    </div>
    <div class="banner-actions">
      <button type="button" class="banner-action is-primary" @click="handleUpdateNow">
        {{ t(updateStore.isOpenWrt ? 'updateNotice.howToUpdate' : 'updateNotice.updateNow') }}
      </button>
      <button type="button" class="banner-action is-muted" @click="handleIgnore">
        {{ t('updateNotice.ignoreVersion') }}
      </button>
    </div>
  </section>
</template>

<style lang="scss" scoped>
.mobile-update-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-bottom: 10px;
  padding: 8px 10px;
  border: 1px solid var(--el-color-warning-light-7);
  border-radius: 8px;
  background: var(--el-color-warning-light-9);
}

.banner-info {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.banner-icon {
  font-size: 14px;
  color: var(--el-color-warning);
  flex-shrink: 0;
}

.banner-text {
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
  color: var(--text-primary);
  overflow-wrap: anywhere;
}

.banner-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
  flex-shrink: 0;
}

.banner-action {
  padding: 2px 4px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  font-family: inherit;
  font-size: 12px;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;

  &.is-primary {
    font-weight: 600;
    color: var(--el-color-primary);
  }

  &.is-muted {
    font-weight: 400;
    color: var(--text-secondary);
  }

  &:active {
    background: var(--el-fill-color-light);
  }

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: 1px;
  }
}
</style>
