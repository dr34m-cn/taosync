export const JOB_PAGE_SIZES = [10, 20, 50, 100];
export const DEFAULT_JOB_PAGE_SIZE = 10;
export const JOB_PAGE_SIZE_STORAGE_KEY = "taosync.home.pageSize";

export const TASK_PAGE_SIZES = JOB_PAGE_SIZES;
export const DEFAULT_TASK_PAGE_SIZE = DEFAULT_JOB_PAGE_SIZE;
export const TASK_PAGE_SIZE_STORAGE_KEY = "taosync.task.pageSize";

export const TASK_CURRENT_PAGE_SIZES = JOB_PAGE_SIZES;
export const DEFAULT_TASK_CURRENT_PAGE_SIZE = DEFAULT_JOB_PAGE_SIZE;
export const TASK_CURRENT_PAGE_SIZE_STORAGE_KEY = "taosync.taskCurrent.pageSize";

export const TASK_DETAIL_PAGE_SIZES = JOB_PAGE_SIZES;
export const DEFAULT_TASK_DETAIL_PAGE_SIZE = DEFAULT_JOB_PAGE_SIZE;
export const TASK_DETAIL_PAGE_SIZE_STORAGE_KEY = "taosync.taskDetail.pageSize";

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

function normalizePageSize(value, allowedSizes) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  return Number.isInteger(parsed) && allowedSizes.includes(parsed) ? parsed : null;
}

function loadStoredPageSize(storageKey, allowedSizes, defaultSize, storage) {
  const target = resolveStorage(storage);
  if (!target) {
    return defaultSize;
  }
  try {
    const saved = normalizePageSize(target.getItem(storageKey), allowedSizes);
    return saved ?? defaultSize;
  } catch {
    return defaultSize;
  }
}

function saveStoredPageSize(storageKey, allowedSizes, value, storage) {
  const normalized = normalizePageSize(value, allowedSizes);
  if (normalized === null) {
    return false;
  }
  const target = resolveStorage(storage);
  if (!target) {
    return false;
  }
  try {
    target.setItem(storageKey, String(normalized));
    return true;
  } catch {
    return false;
  }
}

export function normalizeJobPageSize(value) {
  return normalizePageSize(value, JOB_PAGE_SIZES);
}

export function loadJobPageSize(storage) {
  return loadStoredPageSize(JOB_PAGE_SIZE_STORAGE_KEY, JOB_PAGE_SIZES, DEFAULT_JOB_PAGE_SIZE, storage);
}

export function saveJobPageSize(value, storage) {
  return saveStoredPageSize(JOB_PAGE_SIZE_STORAGE_KEY, JOB_PAGE_SIZES, value, storage);
}

export function normalizeTaskPageSize(value) {
  return normalizePageSize(value, TASK_PAGE_SIZES);
}

export function loadTaskPageSize(storage) {
  return loadStoredPageSize(TASK_PAGE_SIZE_STORAGE_KEY, TASK_PAGE_SIZES, DEFAULT_TASK_PAGE_SIZE, storage);
}

export function saveTaskPageSize(value, storage) {
  return saveStoredPageSize(TASK_PAGE_SIZE_STORAGE_KEY, TASK_PAGE_SIZES, value, storage);
}

export function normalizeTaskCurrentPageSize(value) {
  return normalizePageSize(value, TASK_CURRENT_PAGE_SIZES);
}

export function loadTaskCurrentPageSize(storage) {
  return loadStoredPageSize(
    TASK_CURRENT_PAGE_SIZE_STORAGE_KEY,
    TASK_CURRENT_PAGE_SIZES,
    DEFAULT_TASK_CURRENT_PAGE_SIZE,
    storage
  );
}

export function saveTaskCurrentPageSize(value, storage) {
  return saveStoredPageSize(TASK_CURRENT_PAGE_SIZE_STORAGE_KEY, TASK_CURRENT_PAGE_SIZES, value, storage);
}

export function normalizeTaskDetailPageSize(value) {
  return normalizePageSize(value, TASK_DETAIL_PAGE_SIZES);
}

export function loadTaskDetailPageSize(storage) {
  return loadStoredPageSize(
    TASK_DETAIL_PAGE_SIZE_STORAGE_KEY,
    TASK_DETAIL_PAGE_SIZES,
    DEFAULT_TASK_DETAIL_PAGE_SIZE,
    storage
  );
}

export function saveTaskDetailPageSize(value, storage) {
  return saveStoredPageSize(TASK_DETAIL_PAGE_SIZE_STORAGE_KEY, TASK_DETAIL_PAGE_SIZES, value, storage);
}
