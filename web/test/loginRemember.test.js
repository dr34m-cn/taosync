import test from "node:test";
import assert from "node:assert/strict";

import {
  REMEMBERED_LOGIN_STORAGE_KEY,
  clearRememberedLogin,
  loadRememberedLogin,
  normalizeRememberedLogin,
  saveRememberedLogin,
  updateRememberedUserName,
} from "../src/utils/loginRemember.js";

function createMemoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return store.has(key) ? store.get(key) : null;
    },
    setItem(key, value) {
      store.set(key, String(value));
    },
    removeItem(key) {
      store.delete(key);
    },
  };
}

test("normalizes valid credentials and rejects invalid or empty passwords", () => {
  assert.deepEqual(
    normalizeRememberedLogin({ userName: "admin", passwd: "secret", extra: true }),
    { userName: "admin", passwd: "secret" },
  );
  assert.deepEqual(
    normalizeRememberedLogin({ userName: "测试用户", passwd: "密码🔐123" }),
    { userName: "测试用户", passwd: "密码🔐123" },
  );
  for (const invalid of [
    null,
    undefined,
    "string",
    {},
    { userName: "admin", passwd: "" },
    { userName: 123, passwd: "secret" },
    { userName: "admin", passwd: 123 },
  ]) {
    assert.equal(normalizeRememberedLogin(invalid), null);
  }
});

test("saves, loads, and clears remembered login in localStorage", () => {
  const storage = createMemoryStorage();
  assert.equal(loadRememberedLogin(storage), null);

  assert.equal(saveRememberedLogin({ userName: "admin", passwd: "p@ssword" }, storage), true);
  assert.equal(
    storage.getItem(REMEMBERED_LOGIN_STORAGE_KEY),
    JSON.stringify({ userName: "admin", passwd: "p@ssword" }),
  );
  assert.deepEqual(loadRememberedLogin(storage), { userName: "admin", passwd: "p@ssword" });

  assert.equal(clearRememberedLogin(storage), true);
  assert.equal(storage.getItem(REMEMBERED_LOGIN_STORAGE_KEY), null);
  assert.equal(loadRememberedLogin(storage), null);
});

test("handles corrupted JSON and storage errors safely", () => {
  const corrupted = createMemoryStorage({ [REMEMBERED_LOGIN_STORAGE_KEY]: "{bad-json" });
  assert.equal(loadRememberedLogin(corrupted), null);

  const emptyPasswd = createMemoryStorage({
    [REMEMBERED_LOGIN_STORAGE_KEY]: JSON.stringify({ userName: "admin", passwd: "" }),
  });
  assert.equal(loadRememberedLogin(emptyPasswd), null);

  assert.equal(saveRememberedLogin({ userName: "admin", passwd: "" }, createMemoryStorage()), false);

  const throwing = {
    getItem() {
      throw new Error("blocked");
    },
    setItem() {
      throw new Error("quota");
    },
    removeItem() {
      throw new Error("blocked");
    },
  };
  assert.equal(loadRememberedLogin(throwing), null);
  assert.equal(saveRememberedLogin({ userName: "admin", passwd: "secret" }, throwing), false);
  assert.equal(clearRememberedLogin(throwing), false);
});

test("updates remembered username only when matching stored login exists", () => {
  const storage = createMemoryStorage();
  assert.equal(updateRememberedUserName("admin", "newAdmin", storage), false);

  saveRememberedLogin({ userName: "admin", passwd: "secret" }, storage);
  assert.equal(updateRememberedUserName("other", "newAdmin", storage), false);
  assert.deepEqual(loadRememberedLogin(storage), { userName: "admin", passwd: "secret" });

  assert.equal(updateRememberedUserName("admin", "", storage), false);
  assert.equal(updateRememberedUserName("admin", "newAdmin", storage), true);
  assert.deepEqual(loadRememberedLogin(storage), { userName: "newAdmin", passwd: "secret" });
});
