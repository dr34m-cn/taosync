import test from "node:test";
import assert from "node:assert/strict";
import {
  ACTIVE_POLL_INTERVAL_MS,
  ERROR_ACTIVE_POLL_INTERVAL_MS,
  FAST_START_RETRY_DELAYS_MS,
  IDLE_POLL_INTERVAL_MS,
  JUST_STARTED_TTL_MS,
  STARTING_POLL_INTERVAL_MS,
  buildJustStartedState,
  getNextCurrentPollDelay,
  isRecentStartState,
  shouldRefreshTaskHistory,
} from "../src/utils/taskCurrentPolling.js";

test("recent start state matches only the same job within the freshness window", () => {
  const now = 1_700_000_000_000;
  const state = buildJustStartedState(42, now);

  assert.equal(isRecentStartState(state, 42, now), true);
  assert.equal(isRecentStartState(state, "42", now + JUST_STARTED_TTL_MS), true);
  assert.equal(isRecentStartState(state, 42, now + JUST_STARTED_TTL_MS + 1), false);
  assert.equal(isRecentStartState(state, 42, now - 6000), false);
  assert.equal(isRecentStartState(state, 99, now), false);
  assert.equal(isRecentStartState(null, 42, now), false);
  assert.equal(isRecentStartState({ justStartedJobId: "42", justStartedAt: "bad" }, 42, now), false);
});

test("poll delay uses fast intervals while starting or awaiting a just-started job", () => {
  assert.equal(
    getNextCurrentPollDelay({ current: { starting: true } }),
    STARTING_POLL_INTERVAL_MS,
  );
  assert.equal(
    getNextCurrentPollDelay({ current: { scanFinish: false } }),
    ACTIVE_POLL_INTERVAL_MS,
  );
  assert.equal(
    getNextCurrentPollDelay({ current: null, expectRunning: false }),
    IDLE_POLL_INTERVAL_MS,
  );

  FAST_START_RETRY_DELAYS_MS.forEach((expected, index) => {
    assert.equal(
      getNextCurrentPollDelay({ current: null, expectRunning: true, startRetryIndex: index }),
      expected,
    );
    assert.equal(
      getNextCurrentPollDelay({ current: null, failed: true, expectRunning: true, startRetryIndex: index }),
      expected,
    );
  });

  assert.equal(
    getNextCurrentPollDelay({
      current: null,
      expectRunning: true,
      startRetryIndex: FAST_START_RETRY_DELAYS_MS.length,
    }),
    IDLE_POLL_INTERVAL_MS,
  );
});

test("poll delay backs off gently on transient errors during an active run", () => {
  assert.equal(
    getNextCurrentPollDelay({ current: { scanFinish: false }, failed: true }),
    ERROR_ACTIVE_POLL_INTERVAL_MS,
  );
  assert.equal(
    getNextCurrentPollDelay({ current: null, failed: true, expectRunning: false }),
    IDLE_POLL_INTERVAL_MS,
  );
});

test("history refreshes on show, hide, and transition from starting to active task", () => {
  assert.equal(shouldRefreshTaskHistory(null, null), false);
  assert.equal(shouldRefreshTaskHistory(null, { starting: true }), true);
  assert.equal(shouldRefreshTaskHistory({ starting: true }, { starting: true }), false);
  assert.equal(shouldRefreshTaskHistory({ starting: true }, { scanFinish: false }), true);
  assert.equal(shouldRefreshTaskHistory({ scanFinish: false }, { scanFinish: false }), false);
  assert.equal(shouldRefreshTaskHistory({ scanFinish: false }, null), true);
  assert.equal(shouldRefreshTaskHistory({ starting: true }, null), true);
});
