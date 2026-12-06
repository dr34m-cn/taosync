<script setup>
import { computed, onUnmounted, ref, watch } from "vue";
import { Clock, RefreshLeft } from "@element-plus/icons-vue";
import CronTimezoneNotice from "./cronTimezoneNotice.vue";
import { useI18n } from "vue-i18n";
import {
  CRON_ALL_KEYS,
  CRON_FIELD_NAMES,
  CRON_PRESETS,
  MAX_VALUES,
  MIN_VALUES,
  WEEKDAY_POSITIONS,
  WEEKDAYS,
  compareParts,
  evaluateCronSchedule,
  hydrateGeneratorState,
  incompleteGeneratorField,
  parseApsDateTime,
  serializeFieldStateToExpr,
  serializeGeneratorState,
} from "@/utils/apschedulerCron";

const emit = defineEmits(["apply"]);
const props = defineProps({ serverZone: String });
const { t } = useI18n();

const TAB_FIELDS = [
  "second",
  "minute",
  "hour",
  "day",
  "month",
  "day_of_week",
  "year",
  "week",
];

const visible = ref(false);
const activeTab = ref("hour");
const now = ref(new Date());
const state = ref(hydrateGeneratorState({}, now.value));

let refreshTimer = null;

const stopTimer = () => {
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = null;
  }
};

watch(visible, (open) => {
  if (open) {
    now.value = new Date();
    stopTimer();
    refreshTimer = setInterval(() => {
      now.value = new Date();
    }, 10000);
  } else {
    stopTimer();
  }
});

onUnmounted(stopTimer);

const rangeNumbers = (min, max) => {
  const list = [];
  for (let i = min; i <= max; i += 1) {
    list.push(i);
  }
  return list;
};

const FIELD_OPTIONS = {
  second: rangeNumbers(0, 59),
  minute: rangeNumbers(0, 59),
  hour: rangeNumbers(0, 23),
  day: rangeNumbers(1, 31),
  month: rangeNumbers(1, 12),
  week: rangeNumbers(1, 53),
};

const open = (currentFields = {}) => {
  now.value = new Date();
  state.value = hydrateGeneratorState(currentFields, now.value);
  const f = state.value.fields;
  if (f.hour.mode !== "every") {
    activeTab.value = "hour";
  } else if (f.minute.mode !== "every") {
    activeTab.value = "minute";
  } else if (f.day_of_week.mode !== "every") {
    activeTab.value = "day_of_week";
  } else if (f.day.mode !== "every") {
    activeTab.value = "day";
  } else {
    activeTab.value = "hour";
  }
  visible.value = true;
};

const applyPreset = (preset) => {
  now.value = new Date();
  state.value = hydrateGeneratorState(
    {
      ...preset.fields,
      start_date: state.value.start_date,
      end_date: state.value.end_date,
    },
    now.value,
  );
};

const resetDefaults = () => {
  now.value = new Date();
  state.value = hydrateGeneratorState({}, now.value);
  activeTab.value = "hour";
};

const generatedFields = computed(() => serializeGeneratorState(state.value));

const isPresetActive = (preset) => {
  const current = generatedFields.value;
  if (!current) return false;
  const target = serializeGeneratorState(hydrateGeneratorState(preset.fields, now.value));
  return CRON_FIELD_NAMES.every((name) => (current[name] ?? null) === (target[name] ?? null));
};

const isTabConstrained = (fieldName) => {
  const expr = serializeFieldStateToExpr(fieldName, state.value.fields[fieldName]);
  return expr !== "*";
};

const showDayAndWeekdayHint = computed(() => isTabConstrained("day") && isTabConstrained("day_of_week"));

const formError = computed(() => {
  const field = incompleteGeneratorField(state.value);
  if (field) return t("cronGen.incomplete", { field: t(`cronGen.tabs.${field}`) });
  const startRaw = state.value.start_date;
  const endRaw = state.value.end_date;
  if (!startRaw || !endRaw) return null;
  try {
    const startParsed = parseApsDateTime(startRaw, props.serverZone);
    const endParsed = parseApsDateTime(endRaw, props.serverZone);
    if (startParsed && endParsed && compareParts(startParsed.parts, endParsed.parts) > 0) {
      return t("cronGen.dateRangeInvalid");
    }
  } catch {
    return t("cronGen.invalidExpression");
  }
  return null;
});

const schedulePreview = computed(() => {
  if (formError.value) {
    return {
      valid: false,
      runs: [],
    };
  }
  return evaluateCronSchedule(generatedFields.value, {
    count: 10,
    now: now.value,
    timeZone: props.serverZone,
  });
});

const previewError = computed(() => {
  const { errorCode, params } = schedulePreview.value;
  if (!errorCode) return "";
  const field = params.fieldName ? t(`cronGen.tabs.${params.fieldName}`) : "";
  return t(`cronGen.errors.${errorCode}`, { ...params, field });
});

const populatedEntries = computed(() =>
  !generatedFields.value ? [] :
  CRON_ALL_KEYS.filter((key) => generatedFields.value[key] !== null && generatedFields.value[key] !== "").map((key) => ({
    key,
    value: generatedFields.value[key],
  })),
);

const maxStepForField = (fieldName) => {
  const min = MIN_VALUES[fieldName];
  const max = MAX_VALUES[fieldName];
  const start = Number(state.value.fields[fieldName]?.intervalStart);
  if (fieldName === "year") {
    return 100;
  }
  if (Number.isInteger(start) && start >= min && start < max) {
    return Math.max(1, max - start);
  }
  return Math.max(1, max - min);
};

const selectAllValues = (fieldName) => {
  if (fieldName === "day_of_week") {
    state.value.fields[fieldName].values = [...WEEKDAYS];
  } else if (FIELD_OPTIONS[fieldName]) {
    state.value.fields[fieldName].values = [...FIELD_OPTIONS[fieldName]];
  }
};

const clearValues = (fieldName) => {
  state.value.fields[fieldName].values = [];
};

const formatOptionNumber = (fieldName, value) => {
  if (fieldName === "second" || fieldName === "minute" || fieldName === "hour") {
    return String(value).padStart(2, "0");
  }
  return String(value);
};

const weekdayLabel = (day) => t(`cronGen.weekdays.${day}`);
const weekdayShort = (weekdayIndex) => {
  const key = WEEKDAYS[weekdayIndex];
  return key ? t(`cronGen.weekdaysShort.${key}`) : "";
};

const confirm = () => {
  if (!schedulePreview.value.valid) return;
  emit("apply", { ...generatedFields.value });
  visible.value = false;
};

defineExpose({ open });
</script>

<template>
  <el-dialog
    v-model="visible"
    class="cron-generator-dialog"
    top="4vh"
    width="880px"
    :append-to-body="true"
    :close-on-click-modal="false"
    :title="t('cronGen.title')"
  >
    <div class="cron-gen-body">
      <section class="cron-presets-section">
        <div class="section-label">{{ t("cronGen.presets") }}</div>
        <div class="preset-chips">
          <button
            v-for="preset in CRON_PRESETS"
            :key="preset.id"
            type="button"
            class="preset-chip"
            :class="{ 'is-active': isPresetActive(preset) }"
            @click="applyPreset(preset)"
          >
            {{ t(`cronGen.presetLabels.${preset.id}`) }}
          </button>
        </div>
      </section>

      <div class="cron-gen-main">
        <div class="cron-gen-left">
          <el-tabs v-model="activeTab" class="cron-field-tabs" type="border-card">
            <el-tab-pane v-for="fieldName in TAB_FIELDS" :key="fieldName" :name="fieldName">
              <template #label>
                <span class="tab-label-inner">
                  <span>{{ t(`cronGen.tabs.${fieldName}`) }}</span>
                  <span v-if="isTabConstrained(fieldName)" class="tab-active-dot" aria-hidden="true" />
                </span>
              </template>

              <div v-if="activeTab === fieldName" class="field-editor-panel">
                <el-radio-group v-model="state.fields[fieldName].mode" class="mode-radio-list">
                  <div class="mode-row">
                    <el-radio value="every">
                      {{ t(`cronGen.every.${fieldName}`) }}
                    </el-radio>
                  </div>

                  <div v-if="fieldName !== 'day_of_week'" class="mode-row mode-row-inline">
                    <el-radio value="interval">{{ t("cronGen.modeInterval") }}</el-radio>
                    <div class="inline-rule" @click="state.fields[fieldName].mode = 'interval'">
                      <span>{{ t("cronGen.intervalFrom") }}</span>
                      <el-input-number
                        v-model="state.fields[fieldName].intervalStart"
                        size="small"
                        class="compact-num"
                        :controls="false"
                        :precision="0"
                        :min="MIN_VALUES[fieldName]"
                        :max="fieldName === 'year' ? MAX_VALUES.year : MAX_VALUES[fieldName] - 1"
                        @focus="state.fields[fieldName].mode = 'interval'"
                      />
                      <span>{{ t(`cronGen.units.${fieldName}`) }}{{ t("cronGen.intervalEvery") }}</span>
                      <el-input-number
                        v-model="state.fields[fieldName].intervalStep"
                        size="small"
                        class="compact-num"
                        :controls="false"
                        :precision="0"
                        :min="1"
                        :max="maxStepForField(fieldName)"
                        @focus="state.fields[fieldName].mode = 'interval'"
                      />
                      <span>{{ t(`cronGen.units.${fieldName}`) }}{{ t("cronGen.intervalSuffix") }}</span>
                    </div>
                  </div>

                  <div class="mode-row mode-row-inline">
                    <el-radio value="range">{{ t("cronGen.modeRange") }}</el-radio>
                    <div
                      v-if="fieldName === 'day_of_week'"
                      class="inline-rule"
                      @click="state.fields[fieldName].mode = 'range'"
                    >
                      <span>{{ t("cronGen.rangeFrom") }}</span>
                      <el-select
                        v-model="state.fields[fieldName].rangeStart"
                        size="small"
                        class="compact-select"
                        @focus="state.fields[fieldName].mode = 'range'"
                      >
                        <el-option v-for="day in WEEKDAYS" :key="day" :label="weekdayLabel(day)" :value="day" />
                      </el-select>
                      <span>{{ t("cronGen.rangeTo") }}</span>
                      <el-select
                        v-model="state.fields[fieldName].rangeEnd"
                        size="small"
                        class="compact-select"
                        @focus="state.fields[fieldName].mode = 'range'"
                      >
                        <el-option v-for="day in WEEKDAYS" :key="day" :label="weekdayLabel(day)" :value="day" />
                      </el-select>
                    </div>
                    <div v-else class="inline-rule" @click="state.fields[fieldName].mode = 'range'">
                      <span>{{ t("cronGen.rangeFrom") }}</span>
                      <el-input-number
                        v-model="state.fields[fieldName].rangeStart"
                        size="small"
                        class="compact-num"
                        :controls="false"
                        :precision="0"
                        :min="MIN_VALUES[fieldName]"
                        :max="MAX_VALUES[fieldName]"
                        @focus="state.fields[fieldName].mode = 'range'"
                      />
                      <span>{{ t("cronGen.rangeTo") }}</span>
                      <el-input-number
                        v-model="state.fields[fieldName].rangeEnd"
                        size="small"
                        class="compact-num"
                        :controls="false"
                        :precision="0"
                        :min="MIN_VALUES[fieldName]"
                        :max="MAX_VALUES[fieldName]"
                        @focus="state.fields[fieldName].mode = 'range'"
                      />
                      <span>{{ t(`cronGen.units.${fieldName}`) }}</span>
                    </div>
                  </div>

                  <template v-if="fieldName === 'day'">
                    <div class="mode-row">
                      <el-radio value="last">
                        {{ t("cronGen.lastDayOfMonth") }}
                      </el-radio>
                    </div>
                    <div class="mode-row mode-row-inline">
                      <el-radio value="weekdayPos">{{ t("cronGen.nthWeekdayPrefix") }}</el-radio>
                      <div class="inline-rule" @click="state.fields[fieldName].mode = 'weekdayPos'">
                        <el-select
                          v-model="state.fields[fieldName].weekdayPos"
                          size="small"
                          class="compact-select"
                          @focus="state.fields[fieldName].mode = 'weekdayPos'"
                        >
                          <el-option
                            v-for="pos in WEEKDAY_POSITIONS"
                            :key="pos"
                            :label="t(`cronGen.positions.${pos}`)"
                            :value="pos"
                          />
                        </el-select>
                        <el-select
                          v-model="state.fields[fieldName].weekdayName"
                          size="small"
                          class="compact-select"
                          @focus="state.fields[fieldName].mode = 'weekdayPos'"
                        >
                          <el-option v-for="day in WEEKDAYS" :key="day" :label="weekdayLabel(day)" :value="day" />
                        </el-select>
                      </div>
                    </div>
                  </template>

                  <div v-if="fieldName === 'year'" class="mode-row mode-row-inline">
                    <el-radio value="specific">{{ t("cronGen.specificYear") }}</el-radio>
                    <div class="inline-rule" @click="state.fields[fieldName].mode = 'specific'">
                      <el-input-number
                        v-model="state.fields[fieldName].specificYear"
                        size="small"
                        class="year-num"
                        :controls="false"
                        :precision="0"
                        :min="MIN_VALUES.year"
                        :max="MAX_VALUES.year"
                        @focus="state.fields[fieldName].mode = 'specific'"
                      />
                    </div>
                  </div>

                  <div v-else class="mode-row mode-row-specific">
                    <div class="specific-header">
                      <el-radio value="specific">
                        {{ t("cronGen.specific") }}
                      </el-radio>
                      <div v-if="state.fields[fieldName].mode === 'specific'" class="specific-actions">
                        <el-link type="primary" :underline="false" @click="selectAllValues(fieldName)">
                          {{ t("cronGen.selectAll") }}
                        </el-link>
                        <el-link type="info" :underline="false" @click="clearValues(fieldName)">
                          {{ t("cronGen.clear") }}
                        </el-link>
                      </div>
                    </div>

                    <template v-if="fieldName === 'day_of_week'">
                      <el-checkbox-group
                        v-model="state.fields[fieldName].values"
                        class="weekday-checkbox-grid"
                        @change="state.fields[fieldName].mode = 'specific'"
                      >
                        <el-checkbox v-for="day in WEEKDAYS" :key="day" :value="day">
                          {{ weekdayLabel(day) }}
                        </el-checkbox>
                      </el-checkbox-group>
                    </template>
                    <template v-else-if="FIELD_OPTIONS[fieldName]">
                      <el-checkbox-group
                        v-model="state.fields[fieldName].values"
                        class="number-checkbox-grid"
                        :class="`grid-${fieldName}`"
                        @change="state.fields[fieldName].mode = 'specific'"
                      >
                        <el-checkbox v-for="num in FIELD_OPTIONS[fieldName]" :key="num" :value="num">
                          {{ formatOptionNumber(fieldName, num) }}
                        </el-checkbox>
                      </el-checkbox-group>
                    </template>
                    <div
                      v-if="state.fields[fieldName].mode === 'specific' && state.fields[fieldName].values.length === 0"
                      class="specific-empty-tip"
                    >
                      {{ t("cronGen.specificEmptyTip") }}
                    </div>
                  </div>

                  <div class="mode-row mode-row-inline">
                    <el-radio value="custom">{{ t("cronGen.custom") }}</el-radio>
                    <div class="inline-rule custom-inline-rule" @click="state.fields[fieldName].mode = 'custom'">
                      <el-input
                        v-model="state.fields[fieldName].raw"
                        size="small"
                        class="custom-input"
                        :placeholder="t(`cronGen.customPlaceholders.${fieldName}`)"
                        @focus="state.fields[fieldName].mode = 'custom'"
                      />
                    </div>
                  </div>
                </el-radio-group>
              </div>
            </el-tab-pane>
          </el-tabs>

          <section class="cron-date-range-card">
            <div class="section-label">{{ t("cronGen.effectiveRange") }}</div>
            <div class="date-range-grid">
              <div class="date-range-item">
                <label class="date-range-label">{{ t("cronGen.startDate") }}</label>
                <el-date-picker
                  v-model="state.start_date"
                  type="datetime"
                  value-format="YYYY-MM-DD HH:mm:ss"
                  format="YYYY-MM-DD HH:mm:ss"
                  clearable
                  :placeholder="t('cronGen.startDatePlaceholder')"
                />
              </div>
              <div class="date-range-item">
                <label class="date-range-label">{{ t("cronGen.endDate") }}</label>
                <el-date-picker
                  v-model="state.end_date"
                  type="datetime"
                  value-format="YYYY-MM-DD HH:mm:ss"
                  format="YYYY-MM-DD HH:mm:ss"
                  clearable
                  :placeholder="t('cronGen.endDatePlaceholder')"
                />
              </div>
            </div>
            <div class="date-range-tip">{{ t("cronGen.effectiveRangeTip") }}</div>
          </section>
        </div>

        <aside class="cron-gen-right">
          <section class="preview-card">
            <div class="preview-card-header">
              <span>{{ t("cronGen.fieldSummary") }}</span>
            </div>
            <div class="field-summary-chips">
              <div v-for="entry in populatedEntries" :key="entry.key" class="field-chip">
                <span class="field-chip-key">{{ entry.key }}</span>
                <span class="field-chip-val">{{ entry.value }}</span>
              </div>
            </div>
            <el-alert
              v-if="showDayAndWeekdayHint"
              type="info"
              :closable="false"
              show-icon
              :description="t('cronGen.dayAndWeekdayHint')"
              class="preview-alert"
            />
          </section>

          <section class="preview-card runs-card">
            <CronTimezoneNotice :server-zone="serverZone" />
            <div class="preview-card-header">
              <span class="runs-title">
                <el-icon><Clock /></el-icon>
                <span>{{ t("cronGen.nextRunsTitle") }}</span>
              </span>
              <el-tag
                size="small"
                :type="!schedulePreview.valid ? 'danger' : schedulePreview.runs.length > 0 ? 'primary' : 'info'"
                effect="light"
              >
                {{ schedulePreview.valid ? t("cronGen.runsCountBadge", { count: schedulePreview.runs.length }) : t("cronGen.invalidBadge") }}
              </el-tag>
            </div>

            <el-alert
              v-if="!schedulePreview.valid"
              type="error"
              :closable="false"
              show-icon
              :title="formError || t('cronGen.invalidExpression')"
              :description="previewError"
              class="preview-alert"
            />
            <div v-else-if="schedulePreview.runs.length === 0" class="runs-empty">
              {{ t("cronGen.noRunsInWindow") }}
            </div>
            <template v-else>
              <ol class="runs-list">
                <li v-for="(run, index) in schedulePreview.runs" :key="`${index}-${run.formatted}`" class="runs-item">
                  <span class="runs-index">{{ index + 1 }}</span>
                  <span class="runs-datetime">{{ run.formatted }}</span>
                  <span class="runs-weekday">{{ weekdayShort(run.weekday) }}</span>
                </li>
              </ol>
              <div v-if="schedulePreview.runs.length < 10" class="runs-fewer-tip">
                {{ t("cronGen.fewerRunsTip", { count: schedulePreview.runs.length }) }}
              </div>
            </template>
          </section>
        </aside>
      </div>
    </div>

    <template #footer>
      <div class="cron-gen-footer">
        <el-button :icon="RefreshLeft" @click="resetDefaults">
          {{ t("cronGen.reset") }}
        </el-button>
        <div class="cron-gen-footer-right">
          <el-button @click="visible = false">{{ t("common.cancel") }}</el-button>
          <el-button type="primary" :disabled="!schedulePreview.valid" @click="confirm">
            {{ t("common.confirm") }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style lang="scss" scoped>
.cron-gen-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.section-label {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.cron-presets-section {
  padding: 10px 12px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--home-item-background-color);
}

.preset-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.preset-chip {
  padding: 4px 10px;
  border: 1px solid var(--border-color);
  border-radius: 999px;
  background: var(--tag-bg);
  color: var(--text-secondary);
  font-size: 12.5px;
  line-height: 1.4;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--active-color);
    color: var(--active-color);
  }

  &.is-active {
    border-color: var(--el-color-primary);
    background: var(--el-color-primary-light-9);
    color: var(--el-color-primary);
    font-weight: 600;
  }
}

.cron-gen-main {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(260px, 1fr);
  gap: 12px;
  align-items: start;
}

.cron-gen-left,
.cron-gen-right {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.cron-field-tabs {
  border-radius: 8px;
  overflow: hidden;

  :deep(.el-tabs__header) {
    margin: 0;
  }

  :deep(.el-tabs__item) {
    padding: 0 11px;
    font-size: 13px;
  }

  :deep(.el-tabs__content) {
    padding: 12px 14px;
  }
}

.tab-label-inner {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.tab-active-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-primary);
}

.field-editor-panel {
  min-height: 224px;
}

.mode-radio-list {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
  width: 100%;

  :deep(.el-radio) {
    height: auto;
    margin-right: 0;
    align-items: center;
    white-space: normal;
  }
}

.mode-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mode-row-inline {
  flex-direction: row;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}

.inline-rule {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
  color: var(--text-secondary);
}

.custom-inline-rule {
  flex: 1;
  min-width: 160px;
}

.compact-num {
  width: 64px;
}

.year-num {
  width: 88px;
}

.compact-select {
  width: 106px;
}

.custom-input {
  width: 220px;
  max-width: 100%;
}

.specific-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.specific-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}

.weekday-checkbox-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  padding: 6px 0 2px 22px;

  :deep(.el-checkbox) {
    margin-right: 0;
    height: 26px;
  }
}

.number-checkbox-grid {
  display: grid;
  grid-template-columns: repeat(10, minmax(0, 1fr));
  gap: 4px 6px;
  padding: 6px 0 2px 22px;

  &.grid-hour {
    grid-template-columns: repeat(8, minmax(0, 1fr));
  }

  &.grid-month {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }

  &.grid-day,
  &.grid-week {
    grid-template-columns: repeat(8, minmax(0, 1fr));
  }

  :deep(.el-checkbox) {
    margin-right: 0;
    height: 24px;
  }

  :deep(.el-checkbox__label) {
    padding-left: 4px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }
}

.specific-empty-tip {
  padding-left: 22px;
  font-size: 12px;
  color: var(--text-muted);
}

.cron-date-range-card,
.preview-card {
  padding: 12px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--home-item-background-color);
}

.date-range-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.date-range-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;

  :deep(.el-date-editor.el-input) {
    width: 100%;
  }
}

.date-range-label {
  font-size: 12px;
  color: var(--text-secondary);
}

.date-range-tip {
  margin-top: 8px;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.45;
}

.preview-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.runs-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.field-summary-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.field-chip {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--border-color);
  border-radius: 6px;
  overflow: hidden;
  font-size: 12px;
  line-height: 1.4;
}

.field-chip-key {
  padding: 2px 6px;
  background: var(--tag-bg);
  color: var(--text-muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.field-chip-val {
  padding: 2px 7px;
  color: var(--text-primary);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  word-break: break-all;
}

.preview-alert {
  margin-top: 4px;
}

.runs-empty {
  padding: 20px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--text-muted);
}

.runs-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.runs-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  border-radius: 6px;
  font-size: 12.5px;

  &:nth-child(odd) {
    background: var(--tag-bg);
  }
}

.runs-index {
  flex: none;
  width: 19px;
  height: 19px;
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

.runs-datetime {
  flex: 1;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
}

.runs-weekday {
  flex: none;
  font-size: 12px;
  color: var(--text-muted);
}

.runs-fewer-tip {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--border-color);
  font-size: 12px;
  color: var(--text-muted);
}

.cron-gen-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.cron-gen-footer-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

:global(.cron-generator-dialog) {
  max-width: calc(100vw - 24px);
}

:global(.cron-generator-dialog .el-dialog__body) {
  max-height: calc(90vh - 138px);
  overflow-y: auto;
  padding: 12px 18px;
}

@media (max-width: 820px) {
  .cron-gen-main {
    grid-template-columns: minmax(0, 1fr);
  }

  .date-range-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .number-checkbox-grid,
  .number-checkbox-grid.grid-day,
  .number-checkbox-grid.grid-week,
  .number-checkbox-grid.grid-hour {
    grid-template-columns: repeat(6, minmax(0, 1fr));
    padding-left: 8px;
  }

  .weekday-checkbox-grid {
    padding-left: 8px;
  }

  .custom-input {
    width: 180px;
  }
}
</style>
