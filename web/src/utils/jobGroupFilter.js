export const JOB_GROUP_ALL = "all";
export const JOB_GROUP_UNGROUPED = "ungrouped";
export const JOB_GROUP_STORAGE_KEY = "taosync.home.selectedGroup";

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

export function normalizeSelectedJobGroup(value) {
  if (value === null || value === undefined || value === "" || value === JOB_GROUP_ALL) {
    return JOB_GROUP_ALL;
  }
  if (value === JOB_GROUP_UNGROUPED) {
    return JOB_GROUP_UNGROUPED;
  }
  if (typeof value === "boolean") {
    return JOB_GROUP_ALL;
  }
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : JOB_GROUP_ALL;
}

export function loadSelectedJobGroup(storage) {
  const target = resolveStorage(storage);
  if (!target) {
    return JOB_GROUP_ALL;
  }
  try {
    return normalizeSelectedJobGroup(target.getItem(JOB_GROUP_STORAGE_KEY));
  } catch {
    return JOB_GROUP_ALL;
  }
}

export function saveSelectedJobGroup(value, storage) {
  const normalized = normalizeSelectedJobGroup(value);
  const target = resolveStorage(storage);
  if (!target) {
    return false;
  }
  try {
    target.setItem(JOB_GROUP_STORAGE_KEY, String(normalized));
    return true;
  } catch {
    return false;
  }
}

export function reconcileSelectedJobGroup(selected, groups) {
  const normalized = normalizeSelectedJobGroup(selected);
  const list = Array.isArray(groups) ? groups : [];
  if (normalized === JOB_GROUP_ALL) {
    return JOB_GROUP_ALL;
  }
  if (normalized === JOB_GROUP_UNGROUPED) {
    return list.length > 0 ? JOB_GROUP_UNGROUPED : JOB_GROUP_ALL;
  }
  return list.some((group) => group && Number(group.id) === normalized) ? normalized : JOB_GROUP_ALL;
}

export function buildJobGroupQuery(selected) {
  const normalized = normalizeSelectedJobGroup(selected);
  if (normalized === JOB_GROUP_ALL) {
    return {};
  }
  return { groupId: normalized };
}

export function defaultGroupIdForNewJob(selected) {
  const normalized = normalizeSelectedJobGroup(selected);
  return typeof normalized === "number" ? normalized : null;
}
