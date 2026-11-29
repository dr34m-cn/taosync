export const JOB_PAGE_SIZES = [10, 20, 50, 100];
export const DEFAULT_JOB_PAGE_SIZE = 10;
export const JOB_PAGE_SIZE_STORAGE_KEY = "taosync.home.pageSize";

function resolveStorage(storage) {
  if (storage !== undefined) {
    return storage;
  }
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

export function normalizeJobPageSize(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  return Number.isInteger(parsed) && JOB_PAGE_SIZES.includes(parsed) ? parsed : null;
}

export function loadJobPageSize(storage) {
  const target = resolveStorage(storage);
  if (!target) {
    return DEFAULT_JOB_PAGE_SIZE;
  }
  try {
    const saved = normalizeJobPageSize(target.getItem(JOB_PAGE_SIZE_STORAGE_KEY));
    return saved ?? DEFAULT_JOB_PAGE_SIZE;
  } catch {
    return DEFAULT_JOB_PAGE_SIZE;
  }
}

export function saveJobPageSize(value, storage) {
  const normalized = normalizeJobPageSize(value);
  if (normalized === null) {
    return false;
  }
  const target = resolveStorage(storage);
  if (!target) {
    return false;
  }
  try {
    target.setItem(JOB_PAGE_SIZE_STORAGE_KEY, String(normalized));
    return true;
  } catch {
    return false;
  }
}
