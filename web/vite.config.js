import { fileURLToPath, URL } from "node:url";
import fs from "node:fs";
import path from "node:path";
import process from "node:process";

import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import yaml from "@modyfi/vite-plugin-yaml";
import vueDevTools from "vite-plugin-vue-devtools";

const backendTarget = process.env.TAO_DEV_PROXY_TARGET || "http://127.0.0.1:8023";

function readRepoVersion() {
  if (process.env.VITE_DEMO_VERSION) {
    return process.env.VITE_DEMO_VERSION.trim();
  }
  try {
    const versionFile = path.resolve(fileURLToPath(new URL("..", import.meta.url)), "version.txt");
    const firstLine = fs.readFileSync(versionFile, "utf-8").split(/\r?\n/)[0] || "";
    const version = firstLine.split(",")[0].trim();
    if (version) return version;
  } catch {
    // Fall back when version.txt is absent.
  }
  return "v0.5.4";
}

function demoVersionPlaceholderPlugin(version) {
  return {
    name: "taosync-demo-version-placeholder",
    enforce: "pre",
    transform(code, id) {
      if (id.endsWith(".yaml") && code.includes("__version_placeholder__")) {
        return {
          code: code.replaceAll("__version_placeholder__", version),
          map: null,
        };
      }
      return null;
    },
  };
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const isDemo = mode === "demo" || process.env.VITE_DEMO_MODE === "true";
  const demoVersion = isDemo ? readRepoVersion() : "";

  return {
    plugins: [
      ...(isDemo ? [demoVersionPlaceholderPlugin(demoVersion)] : []),
      vue(),
      yaml(),
      vueDevTools(),
    ],
    define: {
      "import.meta.env.VITE_DEMO_MODE": JSON.stringify(isDemo ? "true" : "false"),
      "import.meta.env.VITE_DEMO_VERSION": JSON.stringify(demoVersion),
    },
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
        "@demo-bootstrap": fileURLToPath(
          new URL(isDemo ? "./src/demo/bootstrap.demo.js" : "./src/demo/bootstrap.noop.js", import.meta.url),
        ),
      },
    },
    build: {
      outDir: isDemo ? "dist-demo" : "dist",
    },
    server: {
      port: 18023,
      open: true,
      proxy: isDemo
        ? undefined
        : {
            "/svr": {
              target: backendTarget,
              changeOrigin: true,
            },
          },
    },
  };
});
