import { defineStore } from "pinia";
import { IS_DEMO_MODE } from "@/demo/mode";

export const useAppStore = defineStore("app", {
  state: () => ({
    user: IS_DEMO_MODE
      ? {
          id: 1,
          userName: "demo",
          createTime: Math.floor(Date.now() / 1000) - 48 * 86400,
        }
      : null,
    login: null,
    leftIndex: "/home",
    loading: false,
    onRequest: false,
    cookieName: "tao_sync",
  }),

  actions: {
    set(key, value) {
      this[key] = value;
    },
    setLegacy(key, value) {
      const map = {
        vuex_userInfo: "user",
        vuex_loading: "loading",
        vuex_onRequest: "onRequest",
        vuex_letfIndex: "leftIndex",
        vuex_cookieName: "cookieName",
      };
      this[map[key] || key] = value;
    },
  },

  // 持久化配置（演示模式下仅存内存，刷新即重置）
  persist: IS_DEMO_MODE
    ? false
    : {
        storage: localStorage,
        pick: ["user", "login"],
      },
});
