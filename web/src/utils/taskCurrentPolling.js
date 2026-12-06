export const ACTIVE_POLL_INTERVAL_MS = 610;
export const STARTING_POLL_INTERVAL_MS = 250;
export const ERROR_ACTIVE_POLL_INTERVAL_MS = 2000;
export const IDLE_POLL_INTERVAL_MS = 9973;
export const FAST_START_RETRY_DELAYS_MS = [250, 250, 500, 500, 1000, 1000];
export const JUST_STARTED_TTL_MS = 15000;
const CLOCK_SKEW_TOLERANCE_MS = 5000;

export function buildJustStartedState(jobId, now = Date.now()) {
  return {
    justStartedJobId: String(jobId),
    justStartedAt: now,
  };
}

export function isRecentStartState(state, jobId, now = Date.now()) {
  if (!state || jobId == null || jobId === "") {
    return false;
  }
  if (String(state.justStartedJobId) !== String(jobId)) {
    return false;
  }
  const startedAt = Number(state.justStartedAt);
  if (!Number.isFinite(startedAt)) {
    return false;
  }
  const age = now - startedAt;
  return age >= -CLOCK_SKEW_TOLERANCE_MS && age <= JUST_STARTED_TTL_MS;
}

export function getNextCurrentPollDelay({
  current = null,
  failed = false,
  expectRunning = false,
  startRetryIndex = 0,
} = {}) {
  const canFastRetry =
    expectRunning &&
    startRetryIndex >= 0 &&
    startRetryIndex < FAST_START_RETRY_DELAYS_MS.length;

  if (failed) {
    if (canFastRetry) {
      return FAST_START_RETRY_DELAYS_MS[startRetryIndex];
    }
    return current !== null ? ERROR_ACTIVE_POLL_INTERVAL_MS : IDLE_POLL_INTERVAL_MS;
  }

  if (current !== null) {
    return current.starting ? STARTING_POLL_INTERVAL_MS : ACTIVE_POLL_INTERVAL_MS;
  }

  return canFastRetry ? FAST_START_RETRY_DELAYS_MS[startRetryIndex] : IDLE_POLL_INTERVAL_MS;
}

export function shouldRefreshTaskHistory(prevCurrent, nextCurrent) {
  if (prevCurrent === null && nextCurrent !== null) {
    return true;
  }
  if (prevCurrent !== null && nextCurrent === null) {
    return true;
  }
  return Boolean(prevCurrent?.starting) && nextCurrent !== null && !nextCurrent.starting;
}
