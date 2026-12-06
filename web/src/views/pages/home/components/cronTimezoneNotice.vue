<script setup>
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { cronTimezoneDifference, isSupportedTimeZone } from "@/utils/apschedulerCron";

const props = defineProps({ serverZone: String });
const { t } = useI18n();
const zones = computed(() => cronTimezoneDifference(props.serverZone));
const noticeKey = computed(() =>
  zones.value && isSupportedTimeZone(zones.value.server)
    ? "cronGen.timezoneNotice"
    : "cronGen.timezoneNoticeFallback",
);
</script>

<template>
  <el-text v-if="zones" type="warning" size="small">{{ t(noticeKey, zones) }}</el-text>
</template>
