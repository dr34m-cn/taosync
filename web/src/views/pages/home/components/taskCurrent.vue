<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { jobGetTaskCurrent, jobPut } from "@/api/job";
import taskCurrentEcharts from "./taskCurrentEcharts.vue";
import taskDetailTable from "./taskDetailTable.vue";
import taskProgress from "./taskProgress.vue";
import { formatDuration, parseSize, parseTime } from "@/utils/utils";
import { averageSyncSpeed } from "@/utils/syncSpeed";
import { loadTaskCurrentPageSize, saveTaskCurrentPageSize } from "@/utils/jobPagination";
import {
  FAST_START_RETRY_DELAYS_MS,
  getNextCurrentPollDelay,
  shouldRefreshTaskHistory,
} from "@/utils/taskCurrentPolling";
import { ElMessage, ElMessageBox } from "element-plus";
import { useI18n } from "vue-i18n";
import { useMediaQuery } from "@vueuse/core";

const props = defineProps({
  jobId: {
    type: String,
    default: null,
  },
  expectRunning: {
    type: Boolean,
    default: false,
  },
});
const emit = defineEmits(["currentChange"]);
const { t } = useI18n();
const isMobile = useMediaQuery("(max-width: 768px)");
const currentPanelHeight = computed(() => (isMobile.value ? 1240 : 479));

const loading = ref(false);
const loadingTask = ref(false);
const cuTaskSelect = ref(1);
const cuTaskList = ref([]);
const cuTaskCount = ref(null);
const toTableParams = ref({
  pageSize: loadTaskCurrentPageSize(),
  pageNum: 1,
});
const current = ref(null);
let pollTimer = null;
let inFlight = false;
let queuedRefresh = false;
let disposed = false;
let pollGeneration = 0;
let expectRunningActive = false;
let startRetryIndex = 0;

const summaryMetrics = computed(() => {
  const counts = current.value?.num || {};
  const sizes = current.value?.size || {};
  const statuses = ["wait", "running", "success", "fail", "other"];
  return [
    {
      key: "total",
      label: "current.totalFiles",
      count: statuses.reduce((sum, key) => sum + (counts[key] || 0), 0),
      size: statuses.reduce((sum, key) => sum + (sizes[key] || 0), 0),
    },
    ...[
      ["success", "current.completed"],
      ["running", "current.running"],
      ["wait", "current.wait"],
    ].map(([key, label]) => ({ key, label, count: counts[key] || 0, size: sizes[key] || 0 })),
  ];
});

const toTable = computed(() => {
  if (cuTaskCount.value !== null) {
    return {
      dataList: cuTaskList.value,
      count: cuTaskCount.value,
    };
  }
  const count = cuTaskList.value.length;
  let dataList = [];
  if (count !== 0) {
    const startIndex = (toTableParams.value.pageNum - 1) * toTableParams.value.pageSize;
    dataList = cuTaskList.value.slice(startIndex, startIndex + toTableParams.value.pageSize);
  }
  return {
    dataList,
    count,
  };
});

const calcSpeedAndSize = (nextCurrent) => {
  const doingSize = nextCurrent.doingTask.reduce((sum, obj) => {
    return sum + (obj.fileSize || 0) * ((obj.progress || 0) / 100.0);
  }, 0);
  const remainSize = nextCurrent.size.running - doingSize + nextCurrent.size.wait;
  const doneSize = nextCurrent.size.success + doingSize;
  let speed = 0;
  if (current.value !== null) {
    speed = current.value.speed;
    if (nextCurrent.duration - current.value.duration !== 0 && doneSize - current.value.doneSize !== 0) {
      speed = (doneSize - current.value.doneSize) / (nextCurrent.duration - current.value.duration);
    }
  }
  const speedAvg = averageSyncSpeed(nextCurrent, doneSize);
  const remainTime = speedAvg > 0 ? parseInt(remainSize / speedAvg) : 0;
  const displayRemainTime = remainTime > 24 * 3600 ? Math.ceil(remainTime / 60) * 60 : remainTime;
  const allSize = doneSize + remainSize;
  return {
    remainSize,
    doneSize,
    speedAvg,
    speed,
    remainTime,
    remainTimeText: formatDuration(displayRemainTime, t),
    allProgress: allSize > 0 ? (doneSize / allSize) * 100 : 0,
  };
};

const show = () => {
  emit("currentChange", currentPanelHeight.value);
};

const hide = () => {
  emit("currentChange", 0);
};

const clearPollTimer = () => {
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
};

const getTaskList = () => {
  if (current.value === null || loadingTask.value || cuTaskSelect.value === 1) {
    return;
  }
  if (current.value.starting) {
    cuTaskList.value = [];
    cuTaskCount.value = 0;
    return;
  }
  loadingTask.value = true;
  const status = cuTaskSelect.value;
  const pageNum = toTableParams.value.pageNum;
  const pageSize = toTableParams.value.pageSize;
  const generation = pollGeneration;
  jobGetTaskCurrent({
    id: props.jobId,
    status,
    pageNum,
    pageSize,
  })
    .then((res) => {
      if (
        !disposed &&
        generation === pollGeneration &&
        cuTaskSelect.value === status &&
        toTableParams.value.pageNum === pageNum &&
        toTableParams.value.pageSize === pageSize
      ) {
        const payload = res.data;
        if (payload && !Array.isArray(payload) && Array.isArray(payload.dataList)) {
          const total = Number(payload.count || 0);
          const maxPage = Math.max(1, Math.ceil(total / pageSize));
          if (pageNum > maxPage && total > 0) {
            toTableParams.value.pageNum = maxPage;
          } else {
            cuTaskList.value = payload.dataList;
            cuTaskCount.value = total;
          }
        } else {
          cuTaskList.value = Array.isArray(payload) ? payload : [];
          cuTaskCount.value = null;
        }
      }
    })
    .catch(() => {})
    .finally(() => {
      if (generation !== pollGeneration) return;
      loadingTask.value = false;
      if (
        !disposed &&
        (cuTaskSelect.value !== status ||
          toTableParams.value.pageNum !== pageNum ||
          toTableParams.value.pageSize !== pageSize)
      ) {
        getTaskList();
      }
    });
};

const dealWithCurrent = (nextCurrent) => {
  const prevCurrent = current.value;
  const refreshHistory = shouldRefreshTaskHistory(prevCurrent, nextCurrent);
  if (nextCurrent === null) {
    current.value = null;
    if (prevCurrent !== null) {
      expectRunningActive = false;
      startRetryIndex = 0;
      hide();
    }
    return;
  }
  expectRunningActive = false;
  startRetryIndex = 0;
  const formatted = {
    ...nextCurrent,
    doingTask: nextCurrent.doingTask || [],
    durationText: formatDuration(nextCurrent.duration, t),
  };
  const calcs = calcSpeedAndSize(formatted);
  if (cuTaskSelect.value === 1) {
    cuTaskList.value = formatted.doingTask;
    cuTaskCount.value = null;
  }
  current.value = {
    ...formatted,
    ...calcs,
  };
  if (refreshHistory) {
    show();
  }
  getTaskList();
};

const scheduleNext = (failed) => {
  if (disposed) return;
  const delay = getNextCurrentPollDelay({
    current: current.value,
    failed,
    expectRunning: expectRunningActive,
    startRetryIndex,
  });
  if (current.value === null && expectRunningActive) {
    startRetryIndex += 1;
    if (startRetryIndex >= FAST_START_RETRY_DELAYS_MS.length) {
      expectRunningActive = false;
    }
  }
  clearPollTimer();
  pollTimer = setTimeout(() => {
    pollTimer = null;
    getCurrent();
  }, delay);
};

const getCurrent = () => {
  if (disposed || inFlight || !props.jobId) {
    return;
  }
  clearPollTimer();
  inFlight = true;
  loading.value = current.value === null;
  const generation = pollGeneration;
  jobGetTaskCurrent({
    id: props.jobId,
  })
    .then((res) => {
      if (disposed || generation !== pollGeneration) return;
      dealWithCurrent(res.data ?? null);
      if (!queuedRefresh) {
        scheduleNext(false);
      }
    })
    .catch(() => {
      if (disposed || generation !== pollGeneration) return;
      if (!queuedRefresh) {
        scheduleNext(true);
      }
    })
    .finally(() => {
      if (generation !== pollGeneration) return;
      inFlight = false;
      loading.value = false;
      if (!disposed && queuedRefresh) {
        queuedRefresh = false;
        getCurrent();
      }
    });
};

const refreshNow = ({ onlyIfIdle = false, rerunIfInFlight = false, expectRunning = false } = {}) => {
  if (disposed || !props.jobId) {
    return;
  }
  if (onlyIfIdle && current.value !== null) {
    return;
  }
  if (expectRunning) {
    expectRunningActive = true;
    startRetryIndex = 0;
  }
  if (inFlight) {
    if (rerunIfInFlight) {
      queuedRefresh = true;
    }
    return;
  }
  clearPollTimer();
  getCurrent();
};

const startRefresh = () => {
  expectRunningActive = Boolean(props.expectRunning);
  startRetryIndex = 0;
  getCurrent();
};

const endRefresh = () => {
  disposed = true;
  pollGeneration += 1;
  clearPollTimer();
};

defineExpose({ refreshNow });

const changeTaskCu = (status) => {
  if (cuTaskSelect.value === status) {
    return;
  }
  cuTaskSelect.value = status;
  toTableParams.value.pageNum = 1;
  if (status === 1) {
    cuTaskList.value = current.value?.doingTask || [];
    cuTaskCount.value = null;
  } else {
    cuTaskList.value = [];
    cuTaskCount.value = 0;
    getTaskList();
  }
};

const sizeChange = (val) => {
  saveTaskCurrentPageSize(val);
};

const pageChange = (val) => {
  toTableParams.value = val;
  if (cuTaskSelect.value !== 1) {
    getTaskList();
  }
};

const abortJob = () => {
  ElMessageBox.confirm(t("current.abortConfirm"), t("common.tips"), {
    confirmButtonText: t("common.confirm"),
    cancelButtonText: t("common.cancel"),
    type: "warning",
  }).then(() => {
    jobPut({
      pause: true,
      id: Number(props.jobId),
      abort: true,
    }).then(() => {
      ElMessage({
        message: t("current.abortSent"),
        type: "success",
      });
    });
  });
};

onMounted(() => {
  startRefresh();
});

onBeforeUnmount(() => {
  endRefresh();
});

watch(
  () => props.jobId,
  (nextId, prevId) => {
    if (nextId === prevId) return;
    pollGeneration += 1;
    clearPollTimer();
    inFlight = false;
    queuedRefresh = false;
    loading.value = false;
    loadingTask.value = false;
    cuTaskSelect.value = 1;
    cuTaskList.value = [];
    cuTaskCount.value = null;
    toTableParams.value.pageNum = 1;
    const hadCurrent = current.value !== null;
    current.value = null;
    if (hadCurrent) {
      hide();
    }
    expectRunningActive = Boolean(props.expectRunning);
    startRetryIndex = 0;
    if (nextId) {
      getCurrent();
    }
  }
);

watch(
  () => props.expectRunning,
  (next) => {
    if (next && current.value === null) {
      refreshNow({ expectRunning: true });
    }
  }
);

watch(isMobile, () => {
  if (current.value !== null) {
    show();
  }
});
</script>

<template>
  <div class="task-current">
    <div class="content-none-data" v-if="current === null">
      {{ loading ? $t("loading") : $t("current.notRunning") }}
    </div>
    <div class="current-box" v-else>
      <div class="current-box-top">
        <div class="current-box-top-left">
          <div class="top-line">
            <div class="metric">
              {{ $t("current.overall") }}:
              <span v-if="current.starting">--</span>
              <span v-else-if="current.firstSync === null">{{ $t("current.noSyncFound") }}</span>
              <template v-else>
                <taskProgress
                  style="width: 130px"
                  :percentage="current.allProgress"
                  :precision="4"
                />
                <el-tooltip v-if="!current.scanFinish" effect="dark" :content="$t('current.unreliableProgress')" placement="top-end">
                  <el-icon class="hint"><QuestionFilled /></el-icon>
                </el-tooltip>
              </template>
            </div>
            <div class="metric">
              {{ $t("current.currentStatus") }}:
              {{
                current.starting
                  ? $t("current.starting")
                  : current.fileRetry
                    ? $t("current.retrying")
                    : current.scanFinish
                      ? $t("current.scanDoneSyncing")
                      : current.firstSync === null
                        ? $t("current.scanningOnly")
                        : $t("current.scanningSyncing")
              }}
            </div>
            <div class="metric">
              {{ $t("current.avgSpeed") }}:
              <span v-if="current.firstSync === null">--</span>
              <span v-else>
                {{ parseSize(current.speedAvg) }}/s
                <el-tooltip effect="dark" placement="top-end" :content="$t('current.speedTip')">
                  <el-icon class="hint"><QuestionFilled /></el-icon>
                </el-tooltip>
              </span>
            </div>
            <div class="metric">
              {{ $t("current.instantSpeed") }}:
              <span v-if="current.firstSync === null">--</span>
              <span v-else>{{ parseSize(current.speed) }}/s</span>
            </div>
          </div>
          <div class="top-line">
            <div class="metric">{{ $t("current.duration") }}: {{ current.durationText }}</div>
            <div class="metric">
              {{ $t("current.remaining") }}:
              {{ current.firstSync === null ? "--" : current.remainTimeText }}
              <el-tooltip effect="dark" placement="top-end" :content="$t('current.timeTip')">
                <el-icon class="hint"><QuestionFilled /></el-icon>
              </el-tooltip>
            </div>
            <div class="metric">{{ $t("current.startAt") }}: {{ parseTime(current.createTime) }}</div>
            <div class="metric">
              {{ $t("current.finishAt") }}:
              <span v-if="current.firstSync === null">--</span>
              <span v-else>
                {{ parseTime(current.createTime + current.duration + current.remainTime) }}
                <el-tooltip effect="dark" placement="top-end" :content="$t('current.timeTip')">
                  <el-icon class="hint"><QuestionFilled /></el-icon>
                </el-tooltip>
              </span>
            </div>
          </div>
          <div class="top-line summary-line">
            <div v-for="metric in summaryMetrics" :key="metric.key" class="metric">
              <span>{{ $t(metric.label) }}:</span>
              <span class="metric-value">{{ metric.count }} ({{ parseSize(metric.size) }})</span>
            </div>
          </div>
        </div>
        <div class="current-box-top-right">
          <el-button type="danger" @click="abortJob">{{ $t("current.abort") }}</el-button>
        </div>
      </div>
      <div class="current-box-bottom">
        <div class="content-none-data" v-if="current.firstSync === null">
          {{ current.starting ? $t("current.startingTip") : $t("current.noFilesYet") }}
        </div>
        <taskCurrentEcharts v-else class="current-echart-box" :taskCurrent="current" />
        <div class="current-box-task">
          <div class="current-box-task-left">
            <div @click="changeTaskCu(0)" :class="`task-left-item${cuTaskSelect == 0 ? ' is-current' : ''}`">
              {{ $t("current.wait") }}
            </div>
            <div @click="changeTaskCu(1)" :class="`task-left-item${cuTaskSelect == 1 ? ' is-current' : ''}`">
              {{ $t("current.running") }}
            </div>
            <div @click="changeTaskCu(2)" :class="`task-left-item${cuTaskSelect == 2 ? ' is-current' : ''}`">
              {{ $t("current.success") }}
            </div>
            <div @click="changeTaskCu(7)" :class="`task-left-item${cuTaskSelect == 7 ? ' is-current' : ''}`">
              {{ $t("current.fail") }}
            </div>
            <div @click="changeTaskCu(-1)" :class="`task-left-item${cuTaskSelect == -1 ? ' is-current' : ''}`">
              {{ $t("current.other") }}
            </div>
          </div>
          <taskDetailTable
            :key="cuTaskSelect"
            v-model:page-num="toTableParams.pageNum"
            v-model:page-size="toTableParams.pageSize"
            class="current-box-task-right"
            :taskItemData="toTable"
            @size-change="sizeChange"
            @pageChange="pageChange"
          />
        </div>
      </div>
    </div>
  </div>
</template>

<style lang="scss" scoped>
.task-current {
  .current-box {
    background-color: var(--home-item-background-color);
    border: 1px solid var(--border-color);
    border-radius: 6px;
    height: calc(100% - 12px);
    padding: 2px 10px;
    width: 100%;
    box-sizing: border-box;
    overflow-x: auto;
    display: flex;
    flex-direction: column;

    .current-box-top {
      min-width: 1120px;
      box-sizing: border-box;
      min-height: 64px;
      padding: 6px 0;
      border-bottom: 1px dotted var(--border-color);
      display: flex;
      align-items: center;
      justify-content: center;
      flex: 0 0 auto;

      .top-line {
        display: flex;
        align-items: center;
        justify-content: center;
        min-height: 28px;

        .metric {
          width: 270px;
          display: flex;
          align-items: center;
          color: var(--text-secondary);
        }
      }

      .summary-line .metric {
        gap: 4px;
        flex-wrap: wrap;
        padding: 3px 0;
        line-height: 22px;

        .metric-value {
          min-width: 0;
          overflow-wrap: anywhere;
          color: var(--text-primary);
          font-variant-numeric: tabular-nums;
        }
      }

      .current-box-top-right {
        margin-left: 16px;
      }
    }

    .current-box-bottom {
      min-width: 1120px;
      box-sizing: border-box;
      min-height: 0;
      flex: 1;
      width: 100%;
      display: flex;

      .current-echart-box,
      .content-none-data {
        height: 100%;
        width: 40%;
        min-width: 390px;
        box-sizing: border-box;
        border-right: 1px dotted var(--border-color);
      }

      .current-box-task {
        width: 60%;
        height: 100%;
        box-sizing: border-box;
        padding: 8px 0 8px 12px;
        display: flex;

        .current-box-task-left {
          width: 72px;
          height: 100%;

          .task-left-item {
            cursor: pointer;
            width: 72px;
            margin: 14px 0;
            padding: 3px 8px 3px 0;
            color: var(--text-muted);
            text-align: right;
            box-sizing: border-box;
          }

          .is-current {
            color: var(--active-color);
            border-right: 3px solid var(--active-color);
            background-color: rgba(37, 99, 235, 0.12);
          }
        }

        .current-box-task-right {
          margin-left: 8px;
          width: calc(100% - 80px);
          height: 100%;
        }
      }
    }
  }

  .hint {
    margin-left: 6px;
    color: var(--text-muted);
  }
}

@media (max-width: 768px) {
  .task-current {
    .current-box {
      height: auto;
      padding: 6px 10px;
      overflow-x: hidden;
      overflow-y: visible;

      .current-box-top {
        min-width: 0;
        min-height: 0;
        padding: 8px 0 12px;
        flex-direction: column;
        align-items: stretch;

        .current-box-top-left {
          width: 100%;
        }

        .top-line {
          display: grid;
          grid-template-columns: minmax(0, 1fr);
          justify-content: stretch;

          .metric {
            width: auto;
            min-width: 0;
            min-height: 30px;
            align-items: flex-start;
            flex-wrap: wrap;
            overflow-wrap: anywhere;
          }
        }

        .current-box-top-right {
          margin: 8px 0 0;

          .el-button {
            width: 100%;
          }
        }
      }

      .current-box-bottom {
        min-width: 0;
        height: auto;
        display: flex;
        flex-direction: column;

        .current-echart-box,
        .content-none-data {
          width: 100%;
          min-width: 0;
          height: 300px;
          flex: 0 0 300px;
          border-right: 0;
          border-bottom: 1px dotted var(--border-color);
        }

        .current-box-task {
          width: 100%;
          height: 500px;
          flex: 0 0 500px;
          padding: 8px 0 0;
          flex-direction: column;

          .current-box-task-left {
            width: 100%;
            height: 44px;
            display: flex;
            overflow-x: auto;
            overflow-y: hidden;

            .task-left-item {
              width: auto;
              min-width: 64px;
              margin: 0;
              padding: 10px 12px 8px;
              flex: 0 0 auto;
              text-align: center;
              border-right: 0;
              border-bottom: 3px solid transparent;
            }

            .is-current {
              border-right: 0;
              border-bottom-color: var(--active-color);
            }
          }

          .current-box-task-right {
            width: 100%;
            height: 448px;
            margin: 8px 0 0;
          }
        }
      }
    }
  }
}
</style>
