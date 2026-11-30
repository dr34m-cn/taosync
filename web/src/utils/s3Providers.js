export const S3_PROVIDERS = [
  {
    id: "oss",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://oss-cn-hangzhou.aliyuncs.com",
    regionPlaceholder: "cn-hangzhou",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "cos",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://cos.ap-guangzhou.myqcloud.com",
    regionPlaceholder: "ap-guangzhou",
    bucketPlaceholder: "my-bucket-1250000000",
  },
  {
    id: "obs",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://obs.cn-north-4.myhuaweicloud.com",
    regionPlaceholder: "cn-north-4",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "bos",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://s3.bj.bcebos.com",
    regionPlaceholder: "bj",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "qiniu",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://s3.cn-east-1.qiniucs.com",
    regionPlaceholder: "cn-east-1",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "aws",
    defaultRegion: "us-east-1",
    defaultEndpoint: "",
    endpointOptional: true,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://s3.us-east-1.amazonaws.com",
    regionPlaceholder: "us-east-1",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "gcp",
    defaultRegion: "auto",
    defaultEndpoint: "https://storage.googleapis.com",
    endpointOptional: true,
    regionOptional: true,
    defaultPathStyle: true,
    endpointPlaceholder: "https://storage.googleapis.com",
    regionPlaceholder: "auto",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "oci",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: true,
    endpointPlaceholder: "https://<namespace>.compat.objectstorage.ap-tokyo-1.oraclecloud.com",
    regionPlaceholder: "ap-tokyo-1",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "ibm",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://s3.us-south.cloud-object-storage.appdomain.cloud",
    regionPlaceholder: "us-south",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "r2",
    defaultRegion: "auto",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: true,
    defaultPathStyle: true,
    endpointPlaceholder: "https://<account_id>.r2.cloudflarestorage.com",
    regionPlaceholder: "auto",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "b2",
    defaultRegion: "",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: false,
    defaultPathStyle: false,
    endpointPlaceholder: "https://s3.us-west-004.backblazeb2.com",
    regionPlaceholder: "us-west-004",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "minio",
    defaultRegion: "us-east-1",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: true,
    defaultPathStyle: true,
    endpointPlaceholder: "http://192.168.1.10:9000",
    regionPlaceholder: "us-east-1",
    bucketPlaceholder: "my-bucket",
  },
  {
    id: "other",
    defaultRegion: "us-east-1",
    defaultEndpoint: "",
    endpointOptional: false,
    regionOptional: true,
    defaultPathStyle: true,
    endpointPlaceholder: "https://s3.example.com",
    regionPlaceholder: "us-east-1",
    bucketPlaceholder: "my-bucket",
  },
];

const PROVIDER_MAP = Object.fromEntries(S3_PROVIDERS.map((item) => [item.id, item]));
const SINGLE_LABEL_PROVIDERS = new Set(["minio", "other"]);
const REGION_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;
const DNS_LABEL_PATTERN = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const IPV4_PATTERN = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const HAS_CONTROL = (value) =>
  Array.from(String(value || "")).some((char) => {
    const code = char.charCodeAt(0);
    return code < 32 || code === 127;
  });

function isValidHost(hostname, allowSingleLabel) {
  if (!hostname) return false;
  if (hostname.startsWith("[") && hostname.endsWith("]")) {
    return hostname.length > 2 && hostname.includes(":");
  }
  const clean = hostname.toLowerCase().replace(/\.+$/, "");
  if (!clean || clean.length > 253) return false;
  if (IPV4_PATTERN.test(clean)) {
    return clean.split(".").every((part) => Number(part) <= 255);
  }
  const labels = clean.split(".");
  if (labels.length === 1 && !allowSingleLabel) return false;
  return labels.every((label) => DNS_LABEL_PATTERN.test(label));
}

export function getS3Provider(id) {
  const key = String(id || "other").trim().toLowerCase();
  return PROVIDER_MAP[key] || PROVIDER_MAP.other;
}

export function applyS3ProviderDefaults(config, nextProviderId, previousProviderId) {
  const prev = getS3Provider(previousProviderId || config?.provider);
  const next = getS3Provider(nextProviderId);
  const currentRegion = String(config?.region || "").trim();
  const currentEndpoint = String(config?.endpoint || "").trim();

  const region = !currentRegion || currentRegion === prev.defaultRegion ? next.defaultRegion : config.region;
  const endpoint = !currentEndpoint || currentEndpoint === prev.defaultEndpoint ? next.defaultEndpoint : config.endpoint;

  return {
    ...config,
    provider: next.id,
    region,
    endpoint,
    force_path_style: next.defaultPathStyle,
  };
}

export function normalizeS3Endpoint(config = {}) {
  const provider = getS3Provider(config.provider).id;
  const raw = String(config.endpoint || "").trim();
  if (!raw) {
    if (provider === "aws") {
      const region = String(config.region || "").trim() || "us-east-1";
      return `https://s3.${region.toLowerCase()}.amazonaws.com`;
    }
    if (provider === "gcp") {
      return "https://storage.googleapis.com";
    }
    return "";
  }
  if (HAS_CONTROL(raw) || /\s/.test(raw) || raw.includes("\\") || !/^https?:\/\//i.test(raw)) {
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
    !isValidHost(host, SINGLE_LABEL_PROVIDERS.has(provider)) ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash ||
    parsed.pathname.replace(/^\/+|\/+$/g, "")
  ) {
    return null;
  }
  const defaultPort = scheme === "https" ? "443" : "80";
  const port = parsed.port && parsed.port !== defaultPort ? `:${parsed.port}` : "";
  return `${scheme}://${host}${port}`;
}

export function isValidS3Endpoint(value, providerId) {
  const provider = getS3Provider(providerId);
  const raw = String(value || "").trim();
  if (!raw) return provider.endpointOptional;
  return normalizeS3Endpoint({ provider: provider.id, endpoint: raw }) !== null;
}

export function isValidS3Region(value, providerId) {
  const provider = getS3Provider(providerId);
  const raw = String(value || "").trim();
  if (!raw) return provider.regionOptional;
  return REGION_PATTERN.test(raw);
}

export function isValidS3Bucket(value, forcePathStyle = true) {
  const bucket = String(value || "").trim();
  const maxLength = forcePathStyle ? 255 : 63;
  return Boolean(bucket) && bucket.length <= maxLength && !HAS_CONTROL(bucket) && !/[\s/\\?#]/.test(bucket);
}

export function s3CredentialIdentity(config = {}) {
  const provider = getS3Provider(config.provider).id;
  const endpoint = normalizeS3Endpoint(config);
  return JSON.stringify({
    provider,
    endpoint: endpoint === null ? String(config.endpoint || "").trim().toLowerCase() : endpoint,
    accessKeyId: String(config.access_key_id || "").trim(),
  });
}
