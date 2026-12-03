<script setup>
import { computed, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { Bell } from '@element-plus/icons-vue';
import { useUpdateNoticeStore } from '@/store/useUpdateNoticeStore';

const router = useRouter();
const route = useRoute();
const { t } = useI18n();
const updateStore = useUpdateNoticeStore();

const popoverVisible = ref(false);

const popoverDesc = computed(() => (
  updateStore.currentVersion
    ? t('updateNotice.popoverDesc', {
        current: updateStore.currentVersion,
        latest: updateStore.latestVersion,
      })
    : t('updateNotice.popoverDescNoCurrent', {
        latest: updateStore.latestVersion,
      })
));

watch(
  () => updateStore.hasVisibleUpdate,
  (visible) => {
    if (!visible) {
      popoverVisible.value = false;
    }
  },
);

const handleUpdateNow = () => {
  popoverVisible.value = false;
  updateStore.requestFocusProgramUpdate();
  if (route.path !== '/setting') {
    router.push('/setting');
  }
};

const handleIgnore = () => {
  popoverVisible.value = false;
  updateStore.ignoreVersion();
};
</script>

<template>
  <div v-if="updateStore.hasVisibleUpdate" class="update-bell-box">
    <el-popover
      v-model:visible="popoverVisible"
      placement="bottom-end"
      :width="280"
      trigger="click"
    >
      <template #reference>
        <button
          type="button"
          class="update-bell-trigger"
          :aria-label="t('updateNotice.ariaLabel', { latest: updateStore.latestVersion })"
          :aria-expanded="popoverVisible"
        >
          <span class="bell-icon-wrap" aria-hidden="true">
            <el-icon class="bell-icon"><Bell /></el-icon>
            <span class="bell-dot" />
          </span>
          <span class="bell-label">{{ t('updateNotice.label') }}</span>
        </button>
      </template>

      <div class="update-popover">
        <div class="update-popover-title">
          <el-icon class="update-popover-icon" aria-hidden="true"><Bell /></el-icon>
          <span>{{ t('updateNotice.popoverTitle', { latest: updateStore.latestVersion }) }}</span>
        </div>
        <p class="update-popover-desc">{{ popoverDesc }}</p>
        <p v-if="updateStore.isOpenWrt" class="update-popover-desc">{{ t('updateNotice.openwrtHint') }}</p>
        <div class="update-popover-actions">
          <el-button size="small" text @click="handleIgnore">
            {{ t('updateNotice.ignoreVersion') }}
          </el-button>
          <el-button size="small" type="primary" @click="handleUpdateNow">
            {{ t(updateStore.isOpenWrt ? 'updateNotice.howToUpdate' : 'updateNotice.updateNow') }}
          </el-button>
        </div>
      </div>
    </el-popover>
  </div>
</template>

<style lang="scss" scoped>
.update-bell-box {
  display: flex;
  align-items: center;
  flex-shrink: 0;
}

.update-bell-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 11px 0 9px;
  border: 1px solid var(--el-color-warning-light-5);
  border-radius: 999px;
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning-dark-2);
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.2s ease, border-color 0.2s ease, transform 0.15s ease;

  &:hover {
    background: var(--el-color-warning-light-8);
    border-color: var(--el-color-warning);
  }

  &:active {
    transform: translateY(0.5px);
  }

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: 2px;
  }

  &:hover .bell-icon {
    animation: update-bell-ring 0.65s ease;
  }
}

.bell-icon-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
}

.bell-icon {
  font-size: 15px;
  color: var(--el-color-warning);
  transform-origin: top center;
  animation: update-bell-ring 0.8s ease 0.2s 1;
}

.bell-dot {
  position: absolute;
  top: 0;
  right: 0;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-danger);
  box-shadow: 0 0 0 1.5px var(--el-color-warning-light-9);

  &::after {
    content: '';
    position: absolute;
    inset: -2px;
    border-radius: 50%;
    border: 1.5px solid var(--el-color-danger);
    opacity: 0;
    animation: update-dot-pulse 2.2s ease-out infinite;
  }
}

.bell-label {
  letter-spacing: 0.01em;
}

.update-popover {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.update-popover-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.update-popover-icon {
  color: var(--el-color-warning);
  font-size: 16px;
  flex-shrink: 0;
}

.update-popover-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.update-popover-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

@keyframes update-bell-ring {
  0%, 100% {
    transform: rotate(0deg);
  }
  20% {
    transform: rotate(14deg);
  }
  40% {
    transform: rotate(-12deg);
  }
  60% {
    transform: rotate(8deg);
  }
  80% {
    transform: rotate(-5deg);
  }
}

@keyframes update-dot-pulse {
  0% {
    transform: scale(0.8);
    opacity: 0.7;
  }
  70% {
    transform: scale(1.9);
    opacity: 0;
  }
  100% {
    transform: scale(1.9);
    opacity: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .bell-icon,
  .update-bell-trigger:hover .bell-icon,
  .bell-dot::after {
    animation: none;
  }
}
</style>
