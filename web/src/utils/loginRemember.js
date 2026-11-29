export const REMEMBERED_LOGIN_STORAGE_KEY = "taosync.login.remembered";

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

export function normalizeRememberedLogin(value) {
  if (!value || typeof value !== "object") {
    return null;
  }
  const { userName, passwd } = value;
  if (typeof userName !== "string" || typeof passwd !== "string" || passwd.length === 0) {
    return null;
  }
  return { userName, passwd };
}

export function loadRememberedLogin(storage) {
  const target = resolveStorage(storage);
  if (!target) {
    return null;
  }
  try {
    const raw = target.getItem(REMEMBERED_LOGIN_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    return normalizeRememberedLogin(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function saveRememberedLogin(credentials, storage) {
  const normalized = normalizeRememberedLogin(credentials);
  if (!normalized) {
    return false;
  }
  const target = resolveStorage(storage);
  if (!target) {
    return false;
  }
  try {
    target.setItem(REMEMBERED_LOGIN_STORAGE_KEY, JSON.stringify(normalized));
    return true;
  } catch {
    return false;
  }
}

export function clearRememberedLogin(storage) {
  const target = resolveStorage(storage);
  if (!target) {
    return false;
  }
  try {
    target.removeItem(REMEMBERED_LOGIN_STORAGE_KEY);
    return true;
  } catch {
    return false;
  }
}

export function updateRememberedUserName(previousUserName, nextUserName, storage) {
  if (typeof nextUserName !== "string" || nextUserName.length === 0) {
    return false;
  }
  const remembered = loadRememberedLogin(storage);
  if (!remembered) {
    return false;
  }
  if (previousUserName && remembered.userName !== previousUserName) {
    return false;
  }
  return saveRememberedLogin({ userName: nextUserName, passwd: remembered.passwd }, storage);
}
