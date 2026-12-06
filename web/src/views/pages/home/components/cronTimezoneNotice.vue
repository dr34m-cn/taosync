<script setup>
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { cronTimezoneDifference } from "@/utils/apschedulerCron";

const props = defineProps({ serverZone: String });
const { t } = useI18n();
const zones = computed(() => cronTimezoneDifference(props.serverZone));
</script>

<template>
  <el-text v-if="zones" type="warning" size="small">{{ t("cronGen.timezoneNotice", zones) }}</el-text>
</template>
