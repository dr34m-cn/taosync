<script setup>
import { parseSize, parseTime } from "@/utils/utils";
import taskItemStatus from "@/utils/taskItemStatus";
import { DEFAULT_TASK_DETAIL_PAGE_SIZE, TASK_DETAIL_PAGE_SIZES } from "@/utils/jobPagination";
import { useMediaQuery } from "@vueuse/core";
import taskProgress from "./taskProgress.vue";
import fileRetry from "./fileRetry.vue";

defineProps({
  submitting: Set,
  taskItemData: {
    type: Object,
    default: () => ({
      dataList: [],
      count: 0,
    }),
  },
  loading: {
    type: Boolean,
    default: false,
  },
});
const emit = defineEmits(["pageChange", "sizeChange", "retry"]);
const isMobile = useMediaQuery("(max-width: 768px)");
const pageNum = defineModel("pageNum", { type: Number, default: 1 });
const pageSize = defineModel("pageSize", { type: Number, default: DEFAULT_TASK_DETAIL_PAGE_SIZE });

// Live records can share directories and timestamps; file names distinguish each row across polls.
const rowKey = (row) => row.id != null ? `id:${row.id}` : JSON.stringify([
  row.createTime, row.type, row.isPath, row.srcPath, row.dstPath, row.fileName,
]);

const pageChange = () => emit("pageChange", { pageNum: pageNum.value, pageSize: pageSize.value });
const sizeChange = (val) => emit("sizeChange", val);
</script>

<template>
  <div class="task-detail-table">
    <el-table class="detail-table table-fill" :data="taskItemData.dataList" :row-key="rowKey" height="100%" v-loading="loading" :empty-text="$t('empty')">
      <el-table-column type="expand">
        <template #default="props">
          <div class="form-box">
            <div class="form-box-item" v-if="props.row.type != 1">
              <div class="form-box-item-label">{{ $t("taskDetail.sourcePath") }}</div>
              <div class="form-box-item-value">{{ props.row.srcPath }}</div>
            </div>
            <div class="form-box-item">
              <div class="form-box-item-label">{{ $t("taskDetail.targetPath") }}</div>
              <div class="form-box-item-value">{{ props.row.dstPath }}</div>
            </div>
            <div class="form-box-item">
              <div class="form-box-item-label">{{ $t("common.createdAt") }}</div>
              <div class="form-box-item-value">{{ parseTime(props.row.createTime) }}</div>
            </div>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="fileName" :label="$t('taskDetail.fileName')">
        <template #default="scope">
          {{ scope.row.fileName || scope.row.dstPath }}
          <el-tag v-if="scope.row.rapidUpload" size="small" type="success">{{ $t("taskDetail.instantUpload") }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="fileSize" :label="$t('taskDetail.fileSize')" width="120">
        <template #default="scope">
          {{ parseSize(scope.row.fileSize) }}
        </template>
      </el-table-column>
      <el-table-column prop="type" :label="$t('taskDetail.operateType')" width="110">
        <template #default="scope">
          <div :class="`bg-status bg-${scope.row.type ? '3' : '8'}`">
            {{
              scope.row.type == 0
                ? scope.row.isPath
                  ? $t("taskDetail.create")
                  : $t("taskDetail.copy")
                : scope.row.type == 1
                  ? $t("taskDetail.delete")
                  : $t("taskDetail.move")
            }}
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="status" :label="$t('task.status')" width="140">
        <template #default="scope">
          <div :class="`bg-status bg-${scope.row.status}`" v-if="scope.row.status != 1">
            <span v-if="scope.row.status != 7">{{ taskItemStatus(scope.row.status) }}</span>
            <el-popover v-else placement="top-end" :title="$t('common.reason')" width="240" trigger="hover" :content="scope.row.errMsg">
              <template #reference>
                <span>{{ $t("taskDetail.failedReason") }}</span>
              </template>
            </el-popover>
          </div>
          <taskProgress
            v-else
            style="width: 96px"
            :percentage="Number(scope.row.progress || 0)"
          />
          <fileRetry v-if="submitting" :row="scope.row" :submitting="submitting.has(scope.row.id)" @retry="emit('retry', $event)" />
        </template>
      </el-table-column>
    </el-table>
    <div class="page-box">
      <el-pagination
        v-model:current-page="pageNum"
        v-model:page-size="pageSize"
        :page-sizes="TASK_DETAIL_PAGE_SIZES"
        :layout="isMobile ? 'prev, pager, next' : 'total, sizes, prev, pager, next, jumper'"
        :total="taskItemData.count"
        @size-change="sizeChange"
        @change="pageChange"
      />
    </div>
  </div>
</template>

<style lang="scss" scoped>
.task-detail-table {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
}

@media (max-width: 768px) {
  .task-detail-table {
    min-width: 0;

    .detail-table {
      width: 100%;
    }

    .page-box {
      margin-top: 10px;
    }
  }
}
</style>
