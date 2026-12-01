import { installDemoAdapter } from "./adapter";

export function setupDemo(service, defaultAxios) {
  return installDemoAdapter(service, defaultAxios);
}
