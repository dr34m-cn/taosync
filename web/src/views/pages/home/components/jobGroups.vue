<script setup>
import { computed, nextTick, ref } from "vue";
import { useI18n } from "vue-i18n";
import { ElMessage, ElMessageBox } from "element-plus";
import { Back, Check, Close, CollectionTag, Delete, Edit, List, Plus, Search } from "@element-plus/icons-vue";
import { addJobGroup, deleteJobGroup, getJobGroups, updateJobGroup } from "@/api/job";

defineProps({
  size: String,
});

const emit = defineEmits(["changed"]);
const { t, locale } = useI18n();
const operateColumnWidth = computed(() => (String(locale.value || "").toLowerCase().startsWith("zh") ? 268 : 308));

const visible = ref(false);
const busy = ref(false);
const view = ref("list");
const groups = ref([]);
const jobs = ref([]);
const totalCount = ref(0);
const ungroupedCount = ref(0);

const newGroupName = ref("");
const createInputRef = ref();
const editingId = ref(null);
const editingName = ref("");

const activeGroup = ref(null);
const selectedJobIds = ref(new Set());
const jobKeyword = ref("");

const groupNameMap = computed(() => new Map(groups.value.map((group) => [group.id, group.name])));

const filteredJobs = computed(() => {
  const keyword = jobKeyword.value.trim().toLowerCase();
  if (!keyword) {
    return jobs.value;
  }
  return jobs.value.filter((job) => {
    const haystack = [job.remark, `#${job.id}`, String(job.id), job.srcPath, job.dstPath]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(keyword);
  });
});

const allFilteredSelected = computed(() => {
  return filteredJobs.value.length > 0 && filteredJobs.value.every((job) => selectedJobIds.value.has(job.id));
});

const someFilteredSelected = computed(() => {
  return filteredJobs.value.some((job) => selectedJobIds.value.has(job.id)) && !allFilteredSelected.value;
});

const jobDisplayName = (job) => {
  return job.remark ? `${job.remark} (#${job.id})` : `#${job.id}`;
};

async function run(action) {
  if (busy.value) return;
  busy.value = true;
  try {
    await action();
  } catch {
    /* request interceptor displays backend errors */
  } finally {
    busy.value = false;
  }
}

async function loadData(includeJobs = false) {
  const { data } = await getJobGroups(includeJobs ? { includeJobs: 1 } : undefined);
  groups.value = data.groups || [];
  totalCount.value = data.totalCount ?? 0;
  ungroupedCount.value = data.ungroupedCount ?? 0;
  if (includeJobs) {
    jobs.value = data.jobs || [];
  }
}

function open(options = {}) {
  view.value = "list";
  editingId.value = null;
  editingName.value = "";
  newGroupName.value = "";
  visible.value = true;
  run(async () => {
    await loadData(false);
    if (options.focusCreate) {
      await nextTick();
      createInputRef.value?.focus();
    }
  });
}

function createGroup() {
  const name = newGroupName.value.trim();
  if (!name) return;
  run(async () => {
    await addJobGroup({ name });
    newGroupName.value = "";
    ElMessage.success(t("jobGroups.created"));
    await loadData(false);
    emit("changed");
  });
}

function startRename(group) {
  editingId.value = group.id;
  editingName.value = group.name;
}

function cancelRename() {
  editingId.value = null;
  editingName.value = "";
}

function saveRename(group) {
  const name = editingName.value.trim();
  if (!name) {
    ElMessage.warning(t("jobGroups.nameRequired"));
    return;
  }
  if (name === group.name) {
    cancelRename();
    return;
  }
  run(async () => {
    await updateJobGroup({ action: "rename", id: group.id, name });
    cancelRename();
    ElMessage.success(t("jobGroups.renamed"));
    await loadData(false);
    emit("changed");
  });
}

async function removeGroup(group) {
  try {
    await ElMessageBox.confirm(t("jobGroups.confirmRemove", { name: group.name }), t("jobGroups.confirmTitle"), {
      type: "warning",
      confirmButtonText: t("common.confirm"),
      cancelButtonText: t("common.cancel"),
    });
  } catch {
    return;
  }
  run(async () => {
    await deleteJobGroup({ id: group.id });
    if (editingId.value === group.id) {
      cancelRename();
    }
    ElMessage.success(t("jobGroups.removed"));
    await loadData(false);
    emit("changed");
  });
}

function openAssignJobs(group) {
  activeGroup.value = group;
  jobKeyword.value = "";
  view.value = "jobs";
  run(async () => {
    await loadData(true);
    selectedJobIds.value = new Set(jobs.value.filter((job) => job.groupId === group.id).map((job) => job.id));
  });
}

function toggleJobSelection(jobId, checked) {
  const next = new Set(selectedJobIds.value);
  if (checked) {
    next.add(jobId);
  } else {
    next.delete(jobId);
  }
  selectedJobIds.value = next;
}

function toggleAllFiltered(checked) {
  const next = new Set(selectedJobIds.value);
  filteredJobs.value.forEach((job) => {
    if (checked) {
      next.add(job.id);
    } else {
      next.delete(job.id);
    }
  });
  selectedJobIds.value = next;
}

function saveGroupJobs() {
  if (!activeGroup.value) return;
  run(async () => {
    await updateJobGroup({
      action: "setGroupJobs",
      id: activeGroup.value.id,
      jobIds: [...selectedJobIds.value],
    });
    ElMessage.success(t("jobGroups.jobsUpdated"));
    view.value = "list";
    await loadData(false);
    emit("changed");
  });
}

defineExpose({ open });
</script>

<template>
  <el-button :size="size" :icon="CollectionTag" @click="open()">{{ t("jobGroups.title") }}</el-button>
  <el-dialog
    v-model="visible"
    append-to-body
    :width="view === 'jobs' ? 'min(820px, 94vw)' : 'min(720px, 94vw)'"
    top="6vh"
    :title="view === 'jobs' && activeGroup ? t('jobGroups.manageJobsTitle', { name: activeGroup.name }) : t('jobGroups.title')"
  >
    <div v-loading="busy" class="group-content" :aria-busy="busy">
      <template v-if="view === 'list'">
        <div class="create-row">
          <el-input
            ref="createInputRef"
            v-model="newGroupName"
            maxlength="64"
            clearable
            :placeholder="t('jobGroups.namePlaceholder')"
            :aria-label="t('jobGroups.name')"
            @keyup.enter="createGroup"
          />
          <el-button type="primary" :icon="Plus" :disabled="!newGroupName.trim()" :loading="busy" @click="createGroup">
            {{ t("jobGroups.create") }}
          </el-button>
        </div>

        <el-table :data="groups" row-key="id" stripe :empty-text="t('jobGroups.empty')" max-height="50vh">
          <el-table-column :label="t('jobGroups.name')" min-width="130" show-overflow-tooltip>
            <template #default="{ row }">
              <el-input
                v-if="editingId === row.id"
                v-model="editingName"
                size="small"
                maxlength="64"
                :aria-label="t('jobGroups.name')"
                @keyup.enter="saveRename(row)"
                @keyup.esc="cancelRename"
              />
              <span v-else>{{ row.name }}</span>
            </template>
          </el-table-column>
          <el-table-column :label="t('jobGroups.jobCount')" width="96" align="center">
            <template #default="{ row }">
              <el-tag size="small" type="info" effect="plain">{{ row.jobCount }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('common.operate')" :width="operateColumnWidth">
            <template #default="{ row }">
              <div class="tools">
                <template v-if="editingId === row.id">
                  <el-button link type="primary" :icon="Check" @click="saveRename(row)">{{ t("common.confirm") }}</el-button>
                  <el-button link :icon="Close" @click="cancelRename">{{ t("common.cancel") }}</el-button>
                </template>
                <template v-else>
                  <el-button link type="primary" :icon="List" @click="openAssignJobs(row)">{{ t("jobGroups.manageJobs") }}</el-button>
                  <el-button link type="primary" :icon="Edit" @click="startRename(row)">{{ t("jobGroups.rename") }}</el-button>
                  <el-button link type="danger" :icon="Delete" @click="removeGroup(row)">{{ t("common.delete") }}</el-button>
                </template>
              </div>
            </template>
          </el-table-column>
        </el-table>

        <div class="summary-note">
          {{ t("jobGroups.summary", { total: totalCount, ungrouped: ungroupedCount }) }}
        </div>
      </template>

      <template v-else>
        <div class="jobs-toolbar">
          <el-input
            v-model="jobKeyword"
            clearable
            :prefix-icon="Search"
            :placeholder="t('jobGroups.searchJobs')"
            :aria-label="t('jobGroups.searchJobs')"
          />
          <span class="selected-count">{{ t("jobGroups.selectedCount", { count: selectedJobIds.size }) }}</span>
        </div>

        <el-table :data="filteredJobs" row-key="id" stripe :empty-text="t('jobGroups.noMatchingJobs')" max-height="50vh">
          <el-table-column width="48" align="center">
            <template #header>
              <el-checkbox
                :model-value="allFilteredSelected"
                :indeterminate="someFilteredSelected"
                :disabled="filteredJobs.length === 0"
                :aria-label="t('jobGroups.selectAll')"
                @change="toggleAllFiltered"
              />
            </template>
            <template #default="{ row }">
              <el-checkbox
                :model-value="selectedJobIds.has(row.id)"
                :aria-label="jobDisplayName(row)"
                @change="(checked) => toggleJobSelection(row.id, checked)"
              />
            </template>
          </el-table-column>
          <el-table-column :label="t('home.jobName')" min-width="150">
            <template #default="{ row }">
              <div class="job-name-cell">{{ jobDisplayName(row) }}</div>
            </template>
          </el-table-column>
          <el-table-column :label="t('home.sourcePath')" min-width="180">
            <template #default="{ row }">
              <div class="job-path-cell">{{ row.srcPath }}</div>
            </template>
          </el-table-column>
          <el-table-column :label="t('jobGroups.currentGroup')" width="170">
            <template #default="{ row }">
              <div class="current-group-cell">
                <el-tag size="small" :type="row.groupId ? 'info' : ''" effect="plain">
                  {{ row.groupId ? groupNameMap.get(row.groupId) || t("jobGroups.ungrouped") : t("jobGroups.ungrouped") }}
                </el-tag>
                <span
                  v-if="activeGroup && row.groupId && row.groupId !== activeGroup.id && selectedJobIds.has(row.id)"
                  class="move-hint"
                >
                  {{ t("jobGroups.willMoveHere") }}
                </span>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </div>

    <template #footer>
      <el-button v-if="view === 'jobs'" :disabled="busy" :icon="Back" @click="view = 'list'">
        {{ t("jobGroups.back") }}
      </el-button>
      <el-button v-if="view === 'jobs'" type="primary" :loading="busy" @click="saveGroupJobs">
        {{ t("jobGroups.saveJobs") }}
      </el-button>
      <el-button v-if="view === 'list'" @click="visible = false">{{ t("jobGroups.close") }}</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.group-content {
  max-height: 66vh;
  overflow-y: auto;
  overflow-wrap: anywhere;
}

.create-row,
.jobs-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.create-row .el-input,
.jobs-toolbar .el-input {
  flex: 1;
  min-width: 0;
}

.tools {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  white-space: nowrap;
  gap: 10px;
}

.tools .el-button {
  margin-left: 0;
  flex-shrink: 0;
}

.summary-note {
  margin-top: 10px;
  color: var(--text-muted);
  font-size: 12px;
}

.selected-count {
  flex-shrink: 0;
  color: var(--text-secondary);
  font-size: 13px;
}

.job-name-cell {
  font-weight: 500;
}

.job-path-cell {
  color: var(--text-secondary);
  font-size: 12px;
  word-break: break-all;
}

.current-group-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.move-hint {
  color: var(--el-color-warning);
  font-size: 11px;
}
</style>
