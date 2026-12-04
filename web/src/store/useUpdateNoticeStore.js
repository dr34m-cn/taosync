import axios from 'axios';
import { defineStore } from 'pinia';
import { IS_DEMO_MODE } from '@/demo/mode';
import {
  loadIgnoredUpdateVersion,
  normalizeIgnoredUpdateVersion,
  saveIgnoredUpdateVersion,
  shouldShowUpdateNotice,
} from '@/utils/programUpdate';

let inFlightCheckPromise = null;
let inFlightInfoPromise = null;

export const useUpdateNoticeStore = defineStore('updateNotice', {
  state: () => ({
    checkResult: null,
    updateInfo: null,
    ignoredVersion: IS_DEMO_MODE ? '' : loadIgnoredUpdateVersion(),
    checking: false,
    pendingFocusProgramUpdate: false,
    focusProgramUpdateTick: 0,
  }),

  getters: {
    currentVersion: (state) => state.checkResult?.currentVersion || '',
    latestVersion: (state) => state.checkResult?.latestVersion || '',
    hasUpdate: (state) => Boolean(state.checkResult?.hasUpdate && state.checkResult?.latestVersion),
    hasVisibleUpdate: (state) => shouldShowUpdateNotice(state.checkResult, state.ignoredVersion),
    deploymentMode: (state) => state.updateInfo?.mode || '',
    isOpenWrt: (state) => state.updateInfo?.mode === 'openwrt',
  },

  actions: {
    setUpdateInfo(info) {
      if (!info || typeof info !== 'object') return;
      this.updateInfo = { ...info };
    },

    async ensureUpdateInfo() {
      if (this.updateInfo) {
        return this.updateInfo;
      }
      if (inFlightInfoPromise) {
        return inFlightInfoPromise;
      }
      inFlightInfoPromise = (async () => {
        try {
          const { data } = await axios.get('/svr/settings/update', {
            timeout: 5000,
          });
          if (data?.code === 200 && data.data) {
            this.setUpdateInfo(data.data);
          }
          return this.updateInfo;
        } catch {
          return this.updateInfo;
        } finally {
          inFlightInfoPromise = null;
        }
      })();
      return inFlightInfoPromise;
    },

    applyCheckResult(result) {
      if (!result || typeof result !== 'object') return;
      this.checkResult = {
        currentVersion: String(result.currentVersion || '').trim(),
        latestVersion: result.latestVersion ? String(result.latestVersion).trim() : null,
        hasUpdate: Boolean(result.hasUpdate),
        checked: Boolean(result.checked),
      };
    },

    ignoreVersion(version = this.latestVersion) {
      const normalized = normalizeIgnoredUpdateVersion(version);
      if (!normalized) return;
      this.ignoredVersion = normalized;
      if (!IS_DEMO_MODE) {
        saveIgnoredUpdateVersion(normalized);
      }
    },

    requestFocusProgramUpdate() {
      this.pendingFocusProgramUpdate = true;
      this.focusProgramUpdateTick += 1;
    },

    clearPendingFocusProgramUpdate() {
      this.pendingFocusProgramUpdate = false;
    },

    resetCheckResult() {
      this.checkResult = null;
      this.updateInfo = null;
      this.pendingFocusProgramUpdate = false;
    },

    async checkUpdate({ force = false } = {}) {
      if (!force && this.checkResult?.checked) {
        return this.checkResult;
      }
      if (inFlightCheckPromise) {
        return inFlightCheckPromise;
      }
      this.checking = true;
      inFlightCheckPromise = (async () => {
        try {
          const { data } = await axios.get('/svr/settings/update/check', {
            timeout: 25000,
          });
          if (data?.code === 200 && data.data) {
            this.applyCheckResult(data.data);
            if (this.hasUpdate && !this.updateInfo) {
              await this.ensureUpdateInfo();
            }
            return this.checkResult;
          }
          return force ? null : this.checkResult;
        } catch {
          // Ignore offline, unauthorized, or aborted checks during passive startup.
          return force ? null : this.checkResult;
        } finally {
          this.checking = false;
          inFlightCheckPromise = null;
        }
      })();
      return inFlightCheckPromise;
    },
  },
});
