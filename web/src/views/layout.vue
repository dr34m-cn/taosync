<script setup>
import { onMounted, ref } from 'vue';
import { useRoute } from 'vue-router';
import { useMediaQuery } from '@vueuse/core';
import appHeader from '@/views/components/appHeader.vue';
import appLeft from './components/appAside.vue';
import { useAppStore } from '@/store/useAppStore';
import { useUpdateNoticeStore } from '@/store/useUpdateNoticeStore';

let isCollapse = ref(false);
const isMobile = useMediaQuery('(max-width: 768px)');
const route = useRoute();
const appStore = useAppStore();
const updateNoticeStore = useUpdateNoticeStore();
const changeCollapse = function changeCollapse(val) {
    isCollapse.value = val;
};

onMounted(() => {
    if (route.path !== '/setting') {
        updateNoticeStore.checkUpdate();
    }
});
</script>

<template>
    <div class="app-main">
        <appHeader class="app-header" />
        <appLeft :isCollapse="isMobile ? false : isCollapse" :isMobile="isMobile" @changeCollapse="changeCollapse"
            :class="`app-left${isCollapse ? ' left-collapse' : ''}`" />
        <div v-loading="appStore.loading" :class="`app-content${isCollapse ? ' content-collapse' : ''}`">
            <router-view />
        </div>
    </div>
</template>

<style lang="scss" scoped>
.app-main {
    width: 100%;
    height: 100vh;
    height: 100dvh;
    box-sizing: border-box;
    position: relative;
    overflow-y: auto;

    .app-header {
        // Stay inside the scrollport so the native scrollbar keeps its full-height gutter.
        position: sticky;
        z-index: 2;
        top: 0;
        height: 50px;
        width: 100%;
        box-sizing: border-box;
        box-shadow: 0 5px 10px var(--app-header-shadow-color);

        background: var(--app-header-background-color);
        backdrop-filter: blur(4px);
    }

    .app-left {
        position: fixed;
        left: 0;
        top: 50px;
        bottom: 0;
        transition: all .3s ease-in-out;
        width: 201px;
        box-sizing: border-box;
        background: var(--app-left-background-color);
    }

    .left-collapse {
        width: 65px;
    }

    .app-content {
        width: 100%;
        height: calc(100% - 50px);
        padding-left: 201px;
        transition: all .3s ease-in-out;
        box-sizing: border-box;
    }

    .content-collapse {
        padding-left: 65px;
    }


}

@media (max-width: 768px) {
    .app-main {
        overflow-x: hidden;
        overflow-y: auto;
        overscroll-behavior-y: contain;
        -webkit-overflow-scrolling: touch;

        .app-header {
            z-index: 20;
        }

        .app-left,
        .left-collapse {
            z-index: 20;
            top: auto;
            right: 0;
            bottom: 0;
            width: 100%;
            height: calc(64px + env(safe-area-inset-bottom));
            padding-bottom: env(safe-area-inset-bottom);
        }

        .app-content,
        .content-collapse {
            height: auto;
            min-height: calc(100vh - 50px);
            min-height: calc(100dvh - 50px);
            padding-left: 0;
            padding-bottom: calc(64px + env(safe-area-inset-bottom));
        }
    }
}
</style>
