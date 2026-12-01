export const DEMO_READONLY_CODE = 40301;

export const IS_DEMO_MODE = import.meta.env?.VITE_DEMO_MODE === "true";

export function isDemoMode() {
  return IS_DEMO_MODE;
}

export function getDemoVersion() {
  return import.meta.env?.VITE_DEMO_VERSION || "v0.5.4";
}
