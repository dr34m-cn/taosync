import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_JOB_PAGE_SIZE,
  JOB_PAGE_SIZES,
  JOB_PAGE_SIZE_STORAGE_KEY,
  loadJobPageSize,
  normalizeJobPageSize,
  saveJobPageSize,
} from "../src/utils/jobPagination.js";

function createMemoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return store.has(key) ? store.get(key) : null;
    },
    setItem(key, value) {
      store.set(key, String(value));
    },
  };
}

test("defaults to 10 when no saved page size exists or storage is unavailable", () => {
  assert.equal(loadJobPageSize(createMemoryStorage()), DEFAULT_JOB_PAGE_SIZE);
  assert.equal(loadJobPageSize(null), DEFAULT_JOB_PAGE_SIZE);
});

test("persists and restores every supported page size option", () => {
  const storage = createMemoryStorage();
  for (const size of JOB_PAGE_SIZES) {
    assert.equal(saveJobPageSize(size, storage), true);
    assert.equal(storage.getItem(JOB_PAGE_SIZE_STORAGE_KEY), String(size));
    assert.equal(loadJobPageSize(storage), size);
  }
});

test("ignores unsupported or corrupted values and falls back to default", () => {
  const storage = createMemoryStorage({ [JOB_PAGE_SIZE_STORAGE_KEY]: "20" });
  for (const invalid of [null, undefined, "", "abc", -10, 0, 15, 25.5, 200]) {
    assert.equal(normalizeJobPageSize(invalid), null);
    assert.equal(saveJobPageSize(invalid, storage), false);
  }
  assert.equal(loadJobPageSize(storage), 20);

  for (const corrupted of ["", "NaN", "15", "-1", "999"]) {
    const brokenStorage = createMemoryStorage({ [JOB_PAGE_SIZE_STORAGE_KEY]: corrupted });
    assert.equal(loadJobPageSize(brokenStorage), DEFAULT_JOB_PAGE_SIZE);
  }
});

test("handles storage access exceptions without throwing", () => {
  const throwingStorage = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("quota exceeded");
    },
  };
  assert.equal(loadJobPageSize(throwingStorage), DEFAULT_JOB_PAGE_SIZE);
  assert.equal(saveJobPageSize(20, throwingStorage), false);
});
