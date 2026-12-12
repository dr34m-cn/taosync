export const WEBDAV_PROVIDERS = [
  {
    id: "other",
    defaultUrl: "",
    urlPlaceholder: "https://dav.example.com/dav/",
    usernamePlaceholder: "",
  },
  {
    id: "jianguoyun",
    defaultUrl: "https://dav.jianguoyun.com/dav/",
    urlPlaceholder: "https://dav.jianguoyun.com/dav/",
    usernamePlaceholder: "name@example.com",
  },
  {
    id: "nextcloud",
    defaultUrl: "",
    urlPlaceholder: "https://cloud.example.com/remote.php/dav/files/<username>/",
    usernamePlaceholder: "alice",
  },
  {
    id: "owncloud",
    defaultUrl: "",
    urlPlaceholder: "https://cloud.example.com/remote.php/dav/files/<username>/",
    usernamePlaceholder: "alice",
  },
  {
    id: "synology",
    defaultUrl: "",
    urlPlaceholder: "https://192.168.1.10:5006",
    usernamePlaceholder: "admin",
  },
  {
    id: "alist",
    defaultUrl: "",
    urlPlaceholder: "http://127.0.0.1:5244/dav/",
    usernamePlaceholder: "admin",
  },
  {
    id: "koofr",
    defaultUrl: "https://app.koofr.net/dav/Koofr",
    urlPlaceholder: "https://app.koofr.net/dav/Koofr",
    usernamePlaceholder: "name@example.com",
  },
  {
    id: "infinicloud",
    defaultUrl: "",
    urlPlaceholder: "https://<server>.teracloud.jp/dav/",
    usernamePlaceholder: "username",
  },
];

const PROVIDER_MAP = Object.fromEntries(WEBDAV_PROVIDERS.map((item) => [item.id, item]));
const DNS_LABEL_PATTERN = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const IPV4_PATTERN = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const ENCODED_SEP_PATTERN = /%(?:2f|5c)/i;

const HAS_CONTROL = (value) =>
  Array.from(String(value || "")).some((char) => {
    const code = char.charCodeAt(0);
    return code < 32 || code === 127;
  });

function isValidHost(hostname) {
  if (!hostname) return false;
  if (hostname.startsWith("[") && hostname.endsWith("]")) {
    return hostname.length > 2 && hostname.includes(":");
  }
  const clean = hostname.toLowerCase().replace(/\.+$/, "");
  if (!clean || clean.length > 253) return false;
  if (IPV4_PATTERN.test(clean)) {
    return clean.split(".").every((part) => Number(part) <= 255);
  }
  return clean.split(".").every((label) => DNS_LABEL_PATTERN.test(label));
}

function encodePathSegment(segment) {
  return encodeURIComponent(segment).replace(/[!'()*]/g, (char) =>
    `%${char.charCodeAt(0).toString(16).toUpperCase()}`
  );
}

export function getWebDavProvider(id) {
  const key = String(id || "other").trim().toLowerCase();
  return PROVIDER_MAP[key] || PROVIDER_MAP.other;
}

export function applyWebDavProviderDefaults(config, nextProviderId, previousProviderId) {
  const prev = getWebDavProvider(previousProviderId || config?.provider);
  const next = getWebDavProvider(nextProviderId);
  const currentUrl = String(config?.url || "").trim();
  const prevDefault = String(prev.defaultUrl || "").trim();

  const matchesPrev =
    !currentUrl ||
    currentUrl === prevDefault ||
    (prevDefault && currentUrl.replace(/\/+$/, "") === prevDefault.replace(/\/+$/, ""));

  return {
    ...config,
    provider: next.id,
    url: matchesPrev ? next.defaultUrl : config.url,
  };
}

export function normalizeWebDavUrl(rawUrl) {
  const raw = String(rawUrl || "").trim();
  if (!raw || HAS_CONTROL(raw) || /\s/.test(raw) || raw.includes("\\") || !/^https?:\/\//i.test(raw)) {
    return null;
  }
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    return null;
  }
  const scheme = parsed.protocol.replace(":", "").toLowerCase();
  const host = parsed.hostname.toLowerCase().replace(/\.+$/, "");
  if (
    (scheme !== "http" && scheme !== "https") ||
    !isValidHost(host) ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash
  ) {
    return null;
  }
  // Reject dot segments or encoded path separators in the raw path before URL normalization.
  const rawAfterScheme = raw.slice(raw.indexOf("://") + 3);
  const slashIdx = rawAfterScheme.indexOf("/");
  const rawPath = slashIdx === -1 ? "" : rawAfterScheme.slice(slashIdx);
  if (ENCODED_SEP_PATTERN.test(rawPath)) {
    return null;
  }
  let decodedPath;
  try {
    decodedPath = decodeURIComponent(rawPath);
  } catch {
    return null;
  }
  if (HAS_CONTROL(decodedPath) || decodedPath.includes("\\")) {
    return null;
  }
  const segments = [];
  for (const part of decodedPath.split("/")) {
    if (!part) continue;
    if (part === "." || part === "..") return null;
    segments.push(part);
  }
  const defaultPort = scheme === "https" ? "443" : "80";
  const port = parsed.port && parsed.port !== defaultPort ? `:${parsed.port}` : "";
  const encodedBase = segments.length ? `/${segments.map(encodePathSegment).join("/")}` : "";
  return `${scheme}://${host}${port}${encodedBase}`;
}

export function isValidWebDavUrl(value) {
  return normalizeWebDavUrl(value) !== null;
}

export function webdavCredentialIdentity(config = {}) {
  const normalized = normalizeWebDavUrl(config.url);
  const verifyTls = config.verify_tls === undefined || config.verify_tls === null ? true : Boolean(config.verify_tls);
  return JSON.stringify({
    url: normalized === null ? String(config.url || "").trim().replace(/\/+$/, "").toLowerCase() : normalized,
    username: String(config.username || "").trim(),
    verifyTls,
  });
}
