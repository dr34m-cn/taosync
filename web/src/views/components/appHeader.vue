<script setup>
import { useMediaQuery } from '@vueuse/core';
import githubLink from './githubLink.vue';
import lightDark from './lightDark.vue';
import locale from './locale.vue';
import logo from './logo.vue';
import updateBell from './updateBell.vue';
import user from './user.vue';
import { RefreshRight } from '@element-plus/icons-vue';
import { IS_DEMO_MODE } from '@/demo/mode';
import { useUpdateNoticeStore } from '@/store/useUpdateNoticeStore';

const isMobile = useMediaQuery('(max-width: 768px)');
const updateNoticeStore = useUpdateNoticeStore();

const resetDemo = () => {
    window.location.reload();
};
</script>

<template>
    <div class="header-box">
        <div class="header-left">
            <logo class="logo" @click="$router.push('/')" />
            <el-popover
                v-if="IS_DEMO_MODE"
                placement="bottom-start"
                :width="300"
                trigger="click"
            >
                <template #reference>
                    <el-tag
                        class="demo-badge"
                        type="warning"
                        effect="light"
                        round
                        size="small"
                        role="button"
                        tabindex="0"
                        :aria-label="$t('demo.badgeAria')"
                    >
                        {{ $t('demo.badge') }}
                    </el-tag>
                </template>
                <div class="demo-popover">
                    <div class="demo-popover-title">{{ $t('demo.title') }}</div>
                    <p class="demo-popover-desc">{{ $t('demo.description') }}</p>
                    <el-button
                        type="primary"
                        size="small"
                        plain
                        :icon="RefreshRight"
                        @click="resetDemo"
                    >
                        {{ $t('demo.reset') }}
                    </el-button>
                </div>
            </el-popover>
        </div>
        <div class="header-right">
            <updateBell v-if="!isMobile && updateNoticeStore.hasVisibleUpdate" class="header-item" />
            <githubLink class="header-item" />
            <locale class="header-item" />
            <lightDark class="header-item" />
            <user class="header-item" />
        </div>
    </div>
</template>

<style lang="scss" scoped>
.header-box {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 16px;

    .header-left {
        display: flex;
        align-items: center;
        gap: 10px;
        min-width: 0;
    }

    .logo {
        cursor: pointer;
    }

    .demo-badge {
        cursor: pointer;
        user-select: none;
        font-weight: 600;
        flex-shrink: 0;
    }

    .header-right {
        display: flex;
        align-items: center;
        margin-right: -6px;
    }

    .header-item {
        margin: 0 12px;
    }
}

.demo-popover {
    display: flex;
    flex-direction: column;
    gap: 8px;

    .demo-popover-title {
        font-size: 14px;
        font-weight: 600;
        color: var(--text-primary);
    }

    .demo-popover-desc {
        margin: 0;
        font-size: 12px;
        line-height: 1.6;
        color: var(--text-secondary);
    }
}

@media (max-width: 768px) {
    .header-box {
        padding: 0 10px;

        .header-left {
            gap: 6px;
        }

        .header-right {
            min-width: 0;
            margin-right: -2px;
        }

        .header-item {
            margin: 0 6px;
        }
    }
}

@media (max-width: 420px) {
    .header-box {
        :deep(.logo-title) {
            margin-left: 8px;
            font-size: 20px;
        }
    }
}
</style>
