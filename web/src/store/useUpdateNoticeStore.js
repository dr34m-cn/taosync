import axios from 'axios';
import { defineStore } from 'pinia';
import { IS_DEMO_MODE } from '@/demo/mode';
import {
  buildDevUpdateCheckFromReleases,
  buildUpdateCheckFromReleases,
  loadIgnoredUpdateVersion,
  normalizeIgnoredUpdateVersion,
  saveIgnoredUpdateVersion,
  shouldShowUpdateNotice,
} from '@/utils/programUpdate';

let inFlightCheckPromise = null;
let inFlightInfoPromise = null;
let requestEpoch = 0;

export const useUpdateNoticeStore = defineStore('updateNotice', {
  state: () => ({
    checkResult: null,
    latestDevVersion: '',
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
      const epoch = requestEpoch;
      inFlightInfoPromise = (async () => {
        try {
          const { data } = await axios.get('/svr/settings/update', {
            timeout: 5000,
          });
          if (epoch !== requestEpoch) return null;
          if (data?.code === 200 && data.data) {
            this.setUpdateInfo(data.data);
          }
          return this.updateInfo;
        } catch {
          return epoch === requestEpoch ? this.updateInfo : null;
        } finally {
          if (epoch === requestEpoch) {
            inFlightInfoPromise = null;
          }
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
      requestEpoch += 1;
      inFlightCheckPromise = null;
      inFlightInfoPromise = null;
      this.checking = false;
      this.checkResult = null;
      this.latestDevVersion = '';
      this.updateInfo = null;
      this.pendingFocusProgramUpdate = false;
    },

    async checkUpdate({ force = false, channel = 'stable' } = {}) {
      const targetChannel = channel === 'dev' ? 'dev' : 'stable';
      if (targetChannel === 'dev') {
        const epoch = requestEpoch;
        this.checking = true;
        try {
          const { data } = await axios.get('/svr/settings/update/releases', {
            timeout: 25000,
          });
          if (epoch !== requestEpoch) return null;
          if (data?.code === 401) {
            this.resetCheckResult();
            return force ? { unauthorized: true, channel: 'dev', message: data.msg || '' } : null;
          }
          if (data?.code === 200 && data.data) {
            const stableSummary = buildUpdateCheckFromReleases(data.data, this.updateInfo?.version);
            if (stableSummary?.checked) {
              this.applyCheckResult(stableSummary);
            }
            const devSummary = buildDevUpdateCheckFromReleases(data.data, this.updateInfo?.version);
            if (devSummary?.latestDevVersion) {
              this.latestDevVersion = devSummary.latestDevVersion;
            }
            return devSummary;
          }
          return force ? { checked: false, channel: 'dev' } : null;
        } catch (error) {
          if (epoch !== requestEpoch) return null;
          if (error?.response?.status === 401 || error?.response?.data?.code === 401) {
            this.resetCheckResult();
            return force
              ? { unauthorized: true, channel: 'dev', message: error?.response?.data?.msg || '' }
              : null;
          }
          return force ? { checked: false, channel: 'dev' } : null;
        } finally {
          if (epoch === requestEpoch) {
            this.checking = false;
          }
        }
      }

      if (!force && this.checkResult?.checked) {
        return this.checkResult;
      }
      if (inFlightCheckPromise) {
        return inFlightCheckPromise;
      }
      const epoch = requestEpoch;
      this.checking = true;
      inFlightCheckPromise = (async () => {
        try {
          const { data } = await axios.get('/svr/settings/update/check', {
            timeout: 25000,
          });
          if (epoch !== requestEpoch) return null;
          if (data?.code === 401) {
            this.resetCheckResult();
            return force ? { unauthorized: true, channel: 'stable', message: data.msg || '' } : null;
          }
          if (data?.code === 200 && data.data) {
            const incoming = data.data;
            if (incoming.checked) {
              if (incoming.hasUpdate && !this.updateInfo) {
                await this.ensureUpdateInfo();
                if (epoch !== requestEpoch) return null;
              }
              this.applyCheckResult(incoming);
              return this.checkResult;
            }
            // Do not overwrite a previously confirmed update notice when an
            // upstream mirror check transiently fails (checked: false).
            if (!this.checkResult?.checked) {
              this.applyCheckResult(incoming);
            }
            return force ? incoming : this.checkResult;
          }
          return force ? null : this.checkResult;
        } catch (error) {
          if (epoch !== requestEpoch) return null;
          if (error?.response?.status === 401 || error?.response?.data?.code === 401) {
            this.resetCheckResult();
            return force
              ? { unauthorized: true, channel: 'stable', message: error?.response?.data?.msg || '' }
              : null;
          }
          // Ignore offline, unauthorized, or aborted checks during passive startup.
          return force ? null : this.checkResult;
        } finally {
          if (epoch === requestEpoch) {
            this.checking = false;
            inFlightCheckPromise = null;
          }
        }
      })();
      return inFlightCheckPromise;
    },
  },
});
