import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_JOB_PAGE_SIZE,
  DEFAULT_TASK_CURRENT_PAGE_SIZE,
  DEFAULT_TASK_DETAIL_PAGE_SIZE,
  DEFAULT_TASK_PAGE_SIZE,
  JOB_PAGE_SIZES,
  JOB_PAGE_SIZE_STORAGE_KEY,
  TASK_CURRENT_PAGE_SIZES,
  TASK_CURRENT_PAGE_SIZE_STORAGE_KEY,
  TASK_DETAIL_PAGE_SIZES,
  TASK_DETAIL_PAGE_SIZE_STORAGE_KEY,
  TASK_PAGE_SIZES,
  TASK_PAGE_SIZE_STORAGE_KEY,
  loadJobPageSize,
  loadTaskCurrentPageSize,
  loadTaskDetailPageSize,
  loadTaskPageSize,
  normalizeJobPageSize,
  normalizeTaskCurrentPageSize,
  normalizeTaskDetailPageSize,
  normalizeTaskPageSize,
  saveJobPageSize,
  saveTaskCurrentPageSize,
  saveTaskDetailPageSize,
  saveTaskPageSize,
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
  assert.equal(loadTaskPageSize(throwingStorage), DEFAULT_TASK_PAGE_SIZE);
  assert.equal(saveTaskPageSize(20, throwingStorage), false);
  assert.equal(loadTaskCurrentPageSize(throwingStorage), DEFAULT_TASK_CURRENT_PAGE_SIZE);
  assert.equal(saveTaskCurrentPageSize(20, throwingStorage), false);
  assert.equal(loadTaskDetailPageSize(throwingStorage), DEFAULT_TASK_DETAIL_PAGE_SIZE);
  assert.equal(saveTaskDetailPageSize(20, throwingStorage), false);
});

test("persists and restores job detail, current task, and task detail page sizes independently", () => {
  const storage = createMemoryStorage();
  const keys = [
    JOB_PAGE_SIZE_STORAGE_KEY,
    TASK_PAGE_SIZE_STORAGE_KEY,
    TASK_CURRENT_PAGE_SIZE_STORAGE_KEY,
    TASK_DETAIL_PAGE_SIZE_STORAGE_KEY,
  ];
  assert.equal(new Set(keys).size, keys.length);

  assert.equal(loadTaskPageSize(storage), DEFAULT_TASK_PAGE_SIZE);
  assert.equal(loadTaskPageSize(null), DEFAULT_TASK_PAGE_SIZE);
  assert.equal(loadTaskCurrentPageSize(storage), DEFAULT_TASK_CURRENT_PAGE_SIZE);
  assert.equal(loadTaskCurrentPageSize(null), DEFAULT_TASK_CURRENT_PAGE_SIZE);
  assert.equal(loadTaskDetailPageSize(storage), DEFAULT_TASK_DETAIL_PAGE_SIZE);
  assert.equal(loadTaskDetailPageSize(null), DEFAULT_TASK_DETAIL_PAGE_SIZE);

  assert.equal(saveJobPageSize(20, storage), true);
  assert.equal(saveTaskPageSize(50, storage), true);
  assert.equal(saveTaskCurrentPageSize(100, storage), true);
  assert.equal(saveTaskDetailPageSize(10, storage), true);

  assert.equal(loadJobPageSize(storage), 20);
  assert.equal(loadTaskPageSize(storage), 50);
  assert.equal(loadTaskCurrentPageSize(storage), 100);
  assert.equal(loadTaskDetailPageSize(storage), 10);

  for (const size of TASK_PAGE_SIZES) {
    assert.equal(saveTaskPageSize(size, storage), true);
    assert.equal(storage.getItem(TASK_PAGE_SIZE_STORAGE_KEY), String(size));
    assert.equal(loadTaskPageSize(storage), size);
  }
  for (const size of TASK_CURRENT_PAGE_SIZES) {
    assert.equal(saveTaskCurrentPageSize(size, storage), true);
    assert.equal(storage.getItem(TASK_CURRENT_PAGE_SIZE_STORAGE_KEY), String(size));
    assert.equal(loadTaskCurrentPageSize(storage), size);
  }
  for (const size of TASK_DETAIL_PAGE_SIZES) {
    assert.equal(saveTaskDetailPageSize(size, storage), true);
    assert.equal(storage.getItem(TASK_DETAIL_PAGE_SIZE_STORAGE_KEY), String(size));
    assert.equal(loadTaskDetailPageSize(storage), size);
  }
  assert.equal(loadJobPageSize(storage), 20);
});

test("ignores unsupported or corrupted page sizes for job detail, current task, and task detail", () => {
  const cases = [
    {
      key: TASK_PAGE_SIZE_STORAGE_KEY,
      defaultSize: DEFAULT_TASK_PAGE_SIZE,
      normalize: normalizeTaskPageSize,
      load: loadTaskPageSize,
      save: saveTaskPageSize,
    },
    {
      key: TASK_CURRENT_PAGE_SIZE_STORAGE_KEY,
      defaultSize: DEFAULT_TASK_CURRENT_PAGE_SIZE,
      normalize: normalizeTaskCurrentPageSize,
      load: loadTaskCurrentPageSize,
      save: saveTaskCurrentPageSize,
    },
    {
      key: TASK_DETAIL_PAGE_SIZE_STORAGE_KEY,
      defaultSize: DEFAULT_TASK_DETAIL_PAGE_SIZE,
      normalize: normalizeTaskDetailPageSize,
      load: loadTaskDetailPageSize,
      save: saveTaskDetailPageSize,
    },
  ];

  for (const entry of cases) {
    const storage = createMemoryStorage({ [entry.key]: "50" });
    for (const invalid of [null, undefined, "", "abc", -10, 0, 15, 25.5, 200]) {
      assert.equal(entry.normalize(invalid), null);
      assert.equal(entry.save(invalid, storage), false);
    }
    assert.equal(entry.load(storage), 50);

    for (const corrupted of ["", "NaN", "15", "-1", "999"]) {
      const brokenStorage = createMemoryStorage({ [entry.key]: corrupted });
      assert.equal(entry.load(brokenStorage), entry.defaultSize);
    }
  }
});
