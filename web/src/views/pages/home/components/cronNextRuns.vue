<script setup>
import { computed, onUnmounted, ref } from "vue";
import { Clock } from "@element-plus/icons-vue";
import CronTimezoneNotice from "./cronTimezoneNotice.vue";
import { useI18n } from "vue-i18n";
import { WEEKDAYS, evaluateCronSchedule } from "@/utils/apschedulerCron";

const props = defineProps({
  serverZone: String,
  job: {
    type: Object,
    required: true,
  },
  mobile: {
    type: Boolean,
    default: false,
  },
});

const { t } = useI18n();
const now = ref(new Date());

const refreshNow = () => {
  now.value = new Date();
};

const timer = setInterval(refreshNow, 30000);
onUnmounted(() => {
  clearInterval(timer);
});

const schedule = computed(() =>
  evaluateCronSchedule(props.job, {
    count: 10,
    now: now.value,
    timeZone: props.serverZone,
  }),
);

const isDisabledJob = computed(() => Number(props.job?.enable) === 0);
const nextRun = computed(() => (schedule.value.valid && schedule.value.runs.length > 0 ? schedule.value.runs[0] : null));

const weekdayShort = (weekdayIndex) => {
  const key = WEEKDAYS[weekdayIndex];
  return key ? t(`cronGen.weekdaysShort.${key}`) : "";
};
</script>

<template>
  <div class="cron-next-runs" :class="{ 'is-mobile': mobile }">
    <template v-if="!schedule.valid">
      <span class="cron-next-muted">--</span>
    </template>
    <template v-else-if="!nextRun">
      <span class="cron-next-muted">{{ t("home.cronNoNextRun") }}</span>
    </template>
    <el-popover
      v-else
      :trigger="mobile ? 'click' : 'hover'"
      placement="bottom-start"
      :width="304"
      popper-class="cron-next-runs-popover"
      @before-enter="refreshNow"
    >
      <template #reference>
        <button
          type="button"
          class="cron-next-trigger"
          :class="{ 'is-disabled-job': isDisabledJob }"
          :aria-label="t('home.cronNextRunsTitle', { count: schedule.runs.length })"
        >
          <el-icon class="cron-next-icon"><Clock /></el-icon>
          <span class="cron-next-time">{{ nextRun.formatted }}</span>
          <span v-if="isDisabledJob" class="cron-next-disabled-tag">{{ t("common.disabled") }}</span>
        </button>
      </template>

      <div class="cron-popover-body">
        <div class="cron-popover-header">
          <span>{{ t("home.cronNextRunsTitle", { count: schedule.runs.length }) }}</span>
        </div>
        <div v-if="isDisabledJob" class="cron-popover-disabled-tip">
          {{ t("home.cronNextDisabledTip") }}
        </div>
        <ol class="cron-popover-list">
          <li v-for="(run, index) in schedule.runs" :key="`${index}-${run.formatted}`" class="cron-popover-item">
            <span class="cron-popover-index">{{ index + 1 }}</span>
            <span class="cron-popover-datetime">{{ run.formatted }}</span>
            <span class="cron-popover-weekday">{{ weekdayShort(run.weekday) }}</span>
          </li>
        </ol>
        <div v-if="schedule.runs.length < 10" class="cron-popover-footer">
          {{ t("cronGen.fewerRunsTip", { count: schedule.runs.length }) }}
        </div>
      </div>
    </el-popover>
    <CronTimezoneNotice v-if="schedule.valid" :server-zone="serverZone" />
  </div>
</template>

<style lang="scss" scoped>
.cron-next-runs {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  align-items: center;
  min-width: 0;
  max-width: 100%;
}

.cron-next-muted {
  color: var(--text-muted);
  font-size: 13px;
}

.cron-next-trigger {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  padding: 1px 0;
  border: none;
  border-bottom: 1px dashed var(--border-color);
  background: transparent;
  color: var(--text-primary);
  font-size: inherit;
  font-family: inherit;
  cursor: pointer;
  text-align: left;
  transition: color 0.15s ease, border-color 0.15s ease;

  &:hover,
  &:focus-visible {
    color: var(--active-color);
    border-bottom-color: var(--active-color);
    outline: none;
  }

  &.is-disabled-job {
    color: var(--text-muted);
  }
}

.cron-next-runs.is-mobile .cron-next-trigger {
  margin-top: 3px;
  font-size: 13px;
  font-weight: 600;
}

.cron-next-icon {
  flex: none;
  font-size: 14px;
  color: var(--active-color);
}

.cron-next-trigger.is-disabled-job .cron-next-icon {
  color: var(--text-muted);
}

.cron-next-time {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.cron-next-disabled-tag {
  padding: 0 5px;
  border-radius: 4px;
  background: var(--tag-bg);
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 500;
  line-height: 18px;
}

.cron-popover-body {
  color: var(--text-primary);
}

.cron-popover-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.cron-popover-disabled-tip {
  margin-bottom: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--tag-bg);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.cron-popover-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.cron-popover-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 3px 6px;
  border-radius: 6px;
  font-size: 12.5px;
  line-height: 1.4;

  &:nth-child(odd) {
    background: var(--tag-bg);
  }
}

.cron-popover-index {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 11px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-variant-numeric: tabular-nums;
}

.cron-popover-datetime {
  flex: 1;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
}

.cron-popover-weekday {
  flex: none;
  font-size: 12px;
  color: var(--text-muted);
}

.cron-popover-footer {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--border-color);
  color: var(--text-muted);
  font-size: 12px;
}
</style>
