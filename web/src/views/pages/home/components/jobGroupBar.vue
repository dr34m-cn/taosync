<script setup>
import { useI18n } from "vue-i18n";
import { Plus } from "@element-plus/icons-vue";
import { JOB_GROUP_ALL, JOB_GROUP_UNGROUPED } from "@/utils/jobGroupFilter";

defineProps({
  modelValue: {
    type: [String, Number],
    default: JOB_GROUP_ALL,
  },
  groups: {
    type: Array,
    default: () => [],
  },
  totalCount: {
    type: Number,
    default: 0,
  },
  ungroupedCount: {
    type: Number,
    default: 0,
  },
  mobile: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits(["update:modelValue", "create"]);
const { t } = useI18n();

const selectGroup = (value) => {
  emit("update:modelValue", value);
};
</script>

<template>
  <div v-if="groups.length > 0" class="job-group-bar" :class="{ 'is-mobile': mobile }" role="tablist" :aria-label="t('jobGroups.title')">
    <button
      type="button"
      role="tab"
      class="group-pill"
      :class="{ 'is-active': modelValue === JOB_GROUP_ALL }"
      :aria-selected="modelValue === JOB_GROUP_ALL"
      @click="selectGroup(JOB_GROUP_ALL)"
    >
      <span class="group-pill-name">{{ t("jobGroups.all") }}</span>
      <span class="group-pill-count">{{ totalCount }}</span>
    </button>

    <button
      v-for="group in groups"
      :key="group.id"
      type="button"
      role="tab"
      class="group-pill"
      :class="{ 'is-active': modelValue === group.id }"
      :aria-selected="modelValue === group.id"
      :title="group.name"
      @click="selectGroup(group.id)"
    >
      <span class="group-pill-name">{{ group.name }}</span>
      <span class="group-pill-count">{{ group.jobCount }}</span>
    </button>

    <button
      type="button"
      role="tab"
      class="group-pill"
      :class="{ 'is-active': modelValue === JOB_GROUP_UNGROUPED }"
      :aria-selected="modelValue === JOB_GROUP_UNGROUPED"
      @click="selectGroup(JOB_GROUP_UNGROUPED)"
    >
      <span class="group-pill-name">{{ t("jobGroups.ungrouped") }}</span>
      <span class="group-pill-count">{{ ungroupedCount }}</span>
    </button>

    <el-tooltip :content="t('jobGroups.create')" placement="top">
      <el-button
        class="group-add-btn"
        :icon="Plus"
        size="small"
        circle
        :aria-label="t('jobGroups.create')"
        @click="emit('create')"
      />
    </el-tooltip>
  </div>
</template>

<style lang="scss" scoped>
.job-group-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.job-group-bar.is-mobile {
  flex-wrap: nowrap;
  overflow-x: auto;
  padding-bottom: 4px;
  scrollbar-width: none;

  &::-webkit-scrollbar {
    display: none;
  }
}

.group-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 220px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--border-color);
  border-radius: 999px;
  background: var(--home-item-background-color);
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  flex-shrink: 0;
  transition: color 0.15s ease, border-color 0.15s ease, background-color 0.15s ease;

  &:hover {
    color: var(--el-color-primary);
    border-color: var(--el-color-primary-light-5);
  }

  &:focus-visible {
    outline: 2px solid var(--el-color-primary-light-5);
    outline-offset: 1px;
  }

  &.is-active {
    color: var(--el-color-primary);
    border-color: var(--el-color-primary);
    background: var(--el-color-primary-light-9);
    font-weight: 600;

    .group-pill-count {
      background: var(--el-color-primary);
      color: var(--el-color-white);
    }
  }
}

.group-pill-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-pill-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--tag-bg);
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 600;
  box-sizing: border-box;
}

.group-add-btn {
  flex-shrink: 0;
}
</style>
