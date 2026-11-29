<script setup>
import RetryAllButton from "./components/RetryAllButton.vue";
import { useRouter } from "vue-router";
import { useTaskDetail } from "./useTaskDetail";
import { saveTaskDetailPageSize } from "@/utils/jobPagination";
import { taskItemStatusKeys } from "@/utils/taskItemStatus";
import menuRefresh from "./components/menuRefresh.vue";
import taskDetailTable from "./components/taskDetailTable.vue";
import { Back } from "@element-plus/icons-vue";
import { useI18n } from "vue-i18n";

const router = useRouter();
const { t } = useI18n();
const { params, taskItemData, loading, getTaskItemList, filterChange, submitting, retryFile } = useTaskDetail();

const goback = () => {
  router.go(-1);
};

const sizeChange = (val) => {
  saveTaskDetailPageSize(val);
};

const pageChange = (val) => {
  params.value.pageSize = val.pageSize;
  params.value.pageNum = val.pageNum;
  getTaskItemList();
};
</script>

<template>
  <div class="task-detail table-page">
    <div class="top-box">
      <div class="top-left">
        <el-button type="primary" :icon="Back" @click="goback" size="small">{{ $t("common.back") }}</el-button>
        <el-select v-model="params.status" :placeholder="$t('taskDetail.filterStatus')" @change="filterChange" clearable class="filter-select">
          <el-option :label="$t(item)" :value="index" v-for="(item, index) in taskItemStatusKeys" :key="item" />
        </el-select>
        <el-select v-model="params.type" :placeholder="$t('taskDetail.filterType')" @change="filterChange" clearable class="type-select">
          <el-option :label="$t('taskDetail.copyCreate')" :value="0" />
          <el-option :label="$t('taskDetail.delete')" :value="1" />
          <el-option :label="$t('taskDetail.move')" :value="2" />
        </el-select>
        <el-select v-model="params.rapidUpload" :aria-label="$t('taskDetail.transferMethod')" class="type-select" @change="filterChange">
          <el-option :label="$t('taskDetail.allTransfers')" value="all" />
          <el-option :label="$t('taskDetail.rapidOnly')" :value="1" />
        </el-select>
        <RetryAllButton v-if="params.status === 7 && !loading && taskItemData.count > 0" :task-id="params.taskId" @submitted="getTaskItemList(true)" />
      </div>
      <div class="top-box-title">{{ t("taskDetail.title") }}</div>
      <menuRefresh :freshInterval="9973" :autoRefresh="false" :loading="loading" :needShow="1" @getData="getTaskItemList" />
    </div>
    <taskDetailTable
      v-model:page-num="params.pageNum"
      v-model:page-size="params.pageSize"
      class="table-page-box table-fill"
      :loading="loading"
      :taskItemData="taskItemData"
      :submitting="submitting"
      @retry="retryFile"
      @size-change="sizeChange"
      @pageChange="pageChange"
    />
  </div>
</template>

<style lang="scss" scoped>
.task-detail {
  .top-left {
    display: flex;
    align-items: center;
    gap: 12px;
  }

  .filter-select {
    width: 170px;
  }

  .type-select {
    width: 150px;
  }

}

@media (max-width: 768px) {
  .task-detail {
    height: auto;
    min-height: 100%;

    .top-box {
      align-items: stretch;

      .top-box-title {
        order: 0;
      }

      :deep(.menu-refresh) {
        order: 2;
        align-self: center;
        margin-left: auto;
      }
    }

    .top-left {
      order: 1;
      width: 100%;
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;

      > .el-button {
        grid-column: 1 / -1;
        justify-self: start;
      }
    }

    .filter-select,
    .type-select {
      width: 100%;
    }

    .table-page-box {
      height: 520px;
      min-height: 520px;
    }
  }
}

@media (max-width: 420px) {
  .task-detail {
    .top-left {
      grid-template-columns: minmax(0, 1fr);

      > .el-button {
        grid-column: auto;
      }
    }
  }
}
</style>
