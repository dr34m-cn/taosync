import test from "node:test";
import assert from "node:assert/strict";

import {
  JOB_GROUP_ALL,
  JOB_GROUP_STORAGE_KEY,
  JOB_GROUP_UNGROUPED,
  buildJobGroupQuery,
  defaultGroupIdForNewJob,
  loadSelectedJobGroup,
  normalizeSelectedJobGroup,
  reconcileSelectedJobGroup,
  saveSelectedJobGroup,
} from "../src/utils/jobGroupFilter.js";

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

test("normalizes valid group selections and rejects corrupted values", () => {
  assert.equal(normalizeSelectedJobGroup(null), JOB_GROUP_ALL);
  assert.equal(normalizeSelectedJobGroup(""), JOB_GROUP_ALL);
  assert.equal(normalizeSelectedJobGroup("all"), JOB_GROUP_ALL);
  assert.equal(normalizeSelectedJobGroup("ungrouped"), JOB_GROUP_UNGROUPED);
  assert.equal(normalizeSelectedJobGroup("3"), 3);
  assert.equal(normalizeSelectedJobGroup(7), 7);
  for (const invalid of ["0", "-2", "abc", 1.5, true, false]) {
    assert.equal(normalizeSelectedJobGroup(invalid), JOB_GROUP_ALL);
  }
});

test("persists and restores selected group across sessions and handles storage errors", () => {
  const storage = createMemoryStorage();
  assert.equal(loadSelectedJobGroup(storage), JOB_GROUP_ALL);

  assert.equal(saveSelectedJobGroup(4, storage), true);
  assert.equal(storage.getItem(JOB_GROUP_STORAGE_KEY), "4");
  assert.equal(loadSelectedJobGroup(storage), 4);

  assert.equal(saveSelectedJobGroup(JOB_GROUP_UNGROUPED, storage), true);
  assert.equal(loadSelectedJobGroup(storage), JOB_GROUP_UNGROUPED);

  const throwing = {
    getItem() {
      throw new Error("blocked");
    },
    setItem() {
      throw new Error("quota");
    },
  };
  assert.equal(loadSelectedJobGroup(throwing), JOB_GROUP_ALL);
  assert.equal(saveSelectedJobGroup(2, throwing), false);
});

test("reconciles deleted groups back to all and builds query and new-job defaults", () => {
  const groups = [
    { id: 2, name: "Photos" },
    { id: 5, name: "Docs" },
  ];
  assert.equal(reconcileSelectedJobGroup(2, groups), 2);
  assert.equal(reconcileSelectedJobGroup(9, groups), JOB_GROUP_ALL);
  assert.equal(reconcileSelectedJobGroup(JOB_GROUP_UNGROUPED, groups), JOB_GROUP_UNGROUPED);
  assert.equal(reconcileSelectedJobGroup(JOB_GROUP_UNGROUPED, []), JOB_GROUP_ALL);

  assert.deepEqual(buildJobGroupQuery(JOB_GROUP_ALL), {});
  assert.deepEqual(buildJobGroupQuery(JOB_GROUP_UNGROUPED), { groupId: "ungrouped" });
  assert.deepEqual(buildJobGroupQuery(5), { groupId: 5 });

  assert.equal(defaultGroupIdForNewJob(JOB_GROUP_ALL), null);
  assert.equal(defaultGroupIdForNewJob(JOB_GROUP_UNGROUPED), null);
  assert.equal(defaultGroupIdForNewJob(5), 5);
});
