import { createDemoEngine } from "./simulator.js";

let sharedEngine = null;

function detectDemoUpdateMode() {
  try {
    if (typeof window === "undefined" || !window.location) return "executable";
    const params = new URLSearchParams(window.location.search);
    const mode = String(params.get("demoUpdateMode") || "").trim().toLowerCase();
    return mode === "openwrt" ? "openwrt" : "executable";
  } catch {
    return "executable";
  }
}

export function getDemoEngine() {
  if (!sharedEngine) {
    sharedEngine = createDemoEngine({ updateMode: detectDemoUpdateMode() });
  }
  return sharedEngine;
}

export function resetDemoEngine() {
  if (sharedEngine) {
    sharedEngine.reset();
  }
}

export function createDemoAxiosAdapter(engine = getDemoEngine(), { delayMs = 60 } = {}) {
  return async function demoAxiosAdapter(config) {
    if (config.signal?.aborted) {
      const err = new Error("canceled");
      err.name = "CanceledError";
      err.code = "ERR_CANCELED";
      throw err;
    }

    const rawHeaders = config.headers || {};
    const headers = typeof rawHeaders.toJSON === "function" ? rawHeaders.toJSON() : { ...rawHeaders };
    const url = config.url || "";
    const payload = engine.handleRequest({
      method: config.method || "get",
      url,
      params: config.params || {},
      data: config.data,
      headers,
    });

    if (delayMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }

    if (config.signal?.aborted) {
      const err = new Error("canceled");
      err.name = "CanceledError";
      err.code = "ERR_CANCELED";
      throw err;
    }

    return {
      data: payload,
      status: 200,
      statusText: "OK",
      headers: {
        "content-type": "application/json; charset=UTF-8",
      },
      config,
      request: {},
    };
  };
}

export function installDemoAdapter(service, defaultAxios) {
  const engine = getDemoEngine();
  const adapter = createDemoAxiosAdapter(engine, { delayMs: 55 });
  service.defaults.adapter = adapter;

  if (defaultAxios) {
    const fallbackSpec = defaultAxios.defaults.adapter;
    defaultAxios.defaults.adapter = async (config) => {
      const targetUrl = String(config.url || "");
      if (targetUrl.startsWith("/svr/") || targetUrl === "/svr") {
        return adapter(config);
      }
      if (typeof defaultAxios.getAdapter === "function") {
        return defaultAxios.getAdapter(fallbackSpec)(config);
      }
      if (typeof fallbackSpec === "function") {
        return fallbackSpec(config);
      }
      return adapter(config);
    };
  }
  return engine;
}
