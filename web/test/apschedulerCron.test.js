import test from "node:test";
import assert from "node:assert/strict";
import {
  CRON_PRESETS,
  cronTimezoneDifference,
  incompleteGeneratorField,
  buildCronFormFields,
  evaluateCronSchedule,
  getNextCronRuns,
  hydrateGeneratorState,
  normalizePickerDateTime,
  resolveEffectiveCronFields,
  serializeGeneratorState,
} from "../src/utils/apschedulerCron.js";

const BASE_NOW = new Date(2026, 11, 3, 16, 30, 15, 0); // 2026-12-03 16:30:15 (Thu)

test("detects different server zones and incomplete generator rules", () => {
  assert.equal(cronTimezoneDifference("Etc/UTC", "UTC"), null);
  assert.equal(cronTimezoneDifference("local", "Asia/Shanghai"), null);
  assert.equal(cronTimezoneDifference("   ", "UTC"), null);
  assert.deepEqual(cronTimezoneDifference("Asia/Shanghai", "UTC"), { server: "Asia/Shanghai", browser: "UTC" });
  const state = hydrateGeneratorState({}, BASE_NOW);
  state.fields.hour = { mode: "range", rangeStart: null, rangeEnd: 5 };
  assert.equal(incompleteGeneratorField(state), "hour");
  assert.equal(serializeGeneratorState(state), null);
  state.fields.hour = { mode: "interval", intervalStart: 0, intervalStep: undefined };
  assert.equal(incompleteGeneratorField(state), "hour");
  state.fields.hour = { mode: "interval", intervalStart: 0, intervalStep: 1.5 };
  assert.equal(incompleteGeneratorField(state), "hour");
  assert.equal(serializeGeneratorState(state), null);
  state.fields.hour = { mode: "range", rangeStart: "   ", rangeEnd: 5 };
  assert.equal(incompleteGeneratorField(state), "hour");
  state.fields.hour = { mode: "interval", intervalStart: 0, intervalStep: 2 };
  state.fields.day_of_week = { mode: "range", rangeStart: "mon", rangeEnd: "fri" };
  assert.equal(incompleteGeneratorField(state), undefined);
  state.fields.year = { mode: "specific", specificYear: 2026.5 };
  assert.equal(incompleteGeneratorField(state), "year");
  const bad = evaluateCronSchedule({ minute: "*/0" });
  assert.equal(bad.errorCode, "stepPositive");
});

test("evaluates standard APScheduler fields with implicit lower-field defaults", () => {
  const runs = getNextCronRuns({ hour: "2" }, { count: 3, now: BASE_NOW });
  assert.deepEqual(
    runs.map((r) => r.formatted),
    ["2026-12-04 02:00:00", "2026-12-05 02:00:00", "2026-12-06 02:00:00"],
  );
  assert.deepEqual(
    runs.map((r) => r.weekday),
    [4, 5, 6], // Fri, Sat, Sun (APScheduler 0=Mon..6=Sun)
  );

  const every15 = getNextCronRuns({ minute: "*/15" }, { count: 4, now: BASE_NOW });
  assert.deepEqual(
    every15.map((r) => r.formatted),
    ["2026-12-03 16:45:00", "2026-12-03 17:00:00", "2026-12-03 17:15:00", "2026-12-03 17:30:00"],
  );
});

test("matches APScheduler weekday numbering (0=Mon..6=Sun) and weekday names", () => {
  const monNumeric = getNextCronRuns({ day_of_week: "0", hour: "2", minute: "0" }, { count: 2, now: BASE_NOW });
  const monNamed = getNextCronRuns({ day_of_week: "mon", hour: "2", minute: "0" }, { count: 2, now: BASE_NOW });
  assert.deepEqual(
    monNumeric.map((r) => r.formatted),
    ["2026-12-07 02:00:00", "2026-12-14 02:00:00"],
  );
  assert.deepEqual(
    monNamed.map((r) => r.formatted),
    monNumeric.map((r) => r.formatted),
  );

  const sunNumeric = getNextCronRuns({ day_of_week: "6", hour: "2", minute: "0" }, { count: 2, now: BASE_NOW });
  assert.deepEqual(
    sunNumeric.map((r) => r.formatted),
    ["2026-12-06 02:00:00", "2026-12-13 02:00:00"],
  );

  const weekdays = getNextCronRuns({ day_of_week: "mon-fri", hour: "2", minute: "30" }, { count: 4, now: BASE_NOW });
  assert.deepEqual(
    weekdays.map((r) => r.formatted),
    ["2026-12-04 02:30:00", "2026-12-07 02:30:00", "2026-12-08 02:30:00", "2026-12-09 02:30:00"],
  );
});

test("handles month-end, weekday position, leap day, ISO week, and impossible dates", () => {
  const lastDay = getNextCronRuns({ day: "last", hour: "23", minute: "0" }, { count: 3, now: BASE_NOW });
  assert.deepEqual(
    lastDay.map((r) => r.formatted),
    ["2026-12-31 23:00:00", "2027-01-31 23:00:00", "2027-02-28 23:00:00"],
  );

  const firstFri = getNextCronRuns({ day: "1st fri", hour: "9", minute: "0" }, { count: 3, now: BASE_NOW });
  assert.deepEqual(
    firstFri.map((r) => r.formatted),
    ["2026-12-04 09:00:00", "2027-01-01 09:00:00", "2027-02-05 09:00:00"],
  );

  const leapDay = getNextCronRuns({ month: "2", day: "29", hour: "0", minute: "0" }, { count: 2, now: BASE_NOW });
  assert.deepEqual(
    leapDay.map((r) => r.formatted),
    ["2028-02-29 00:00:00", "2032-02-29 00:00:00"],
  );

  const week53 = getNextCronRuns({ week: "53", day_of_week: "mon", hour: "0", minute: "0" }, { count: 1, now: BASE_NOW });
  assert.deepEqual(
    week53.map((r) => r.formatted),
    ["2026-12-28 00:00:00"],
  );

  const impossible = getNextCronRuns({ month: "2", day: "30", hour: "0", minute: "0" }, { count: 10, now: BASE_NOW });
  assert.deepEqual(impossible, []);
  const impossibleEval = evaluateCronSchedule({ month: "2", day: "30", hour: "0", minute: "0" }, { now: BASE_NOW });
  assert.equal(impossibleEval.valid, false);
  assert.equal(impossibleEval.errorCode, "impossibleDate");
  const apr31Eval = evaluateCronSchedule({ month: "4,6,9,11", day: "31", hour: "0", minute: "0" }, { now: BASE_NOW });
  assert.equal(apr31Eval.valid, false);
  assert.equal(apr31Eval.errorCode, "impossibleDate");
  const feb5thMon = evaluateCronSchedule({ month: "2", day: "5th mon", hour: "0", minute: "0" }, { now: BASE_NOW });
  assert.equal(feb5thMon.valid, true);
});

test("evaluates next runs and offset-bearing boundaries in the requested server timeZone", () => {
  // 2026-12-05T21:00:00Z is 2026-12-06 05:00:00 in Asia/Shanghai (+08:00).
  const instant = new Date("2026-12-05T21:00:00Z");
  const utcRuns = getNextCronRuns({ hour: "2", minute: "0" }, { count: 2, now: instant, timeZone: "UTC" });
  assert.deepEqual(
    utcRuns.map((r) => r.formatted),
    ["2026-12-06 02:00:00", "2026-12-07 02:00:00"],
  );
  const shanghaiRuns = getNextCronRuns({ hour: "2", minute: "0" }, { count: 2, now: instant, timeZone: "Asia/Shanghai" });
  assert.deepEqual(
    shanghaiRuns.map((r) => r.formatted),
    ["2026-12-07 02:00:00", "2026-12-08 02:00:00"],
  );
  // Offset start_date 2026-12-06 08:00:00+08:00 equals 2026-12-06 00:00:00 UTC.
  const offsetStart = getNextCronRuns(
    { hour: "2", minute: "0", start_date: "2026-12-06 08:00:00+08:00" },
    { count: 1, now: instant, timeZone: "UTC" },
  );
  assert.deepEqual(offsetStart.map((r) => r.formatted), ["2026-12-06 02:00:00"]);
  // Cross-month boundary: 2026-11-30T19:00:00Z is 2026-12-01 03:00:00 CST.
  const monthEdge = new Date("2026-11-30T19:00:00Z");
  const utcMonthly = getNextCronRuns({ day: "1", hour: "2", minute: "0" }, { count: 1, now: monthEdge, timeZone: "UTC" });
  assert.deepEqual(utcMonthly.map((r) => r.formatted), ["2026-12-01 02:00:00"]);
});

test("respects start_date and end_date boundaries and returns fewer than 10 runs when capped", () => {
  const capped = getNextCronRuns(
    { hour: "2", minute: "0", start_date: "2026-12-10 02:00:00", end_date: "2026-12-12 02:00:00" },
    { count: 10, now: BASE_NOW },
  );
  assert.deepEqual(
    capped.map((r) => r.formatted),
    ["2026-12-10 02:00:00", "2026-12-11 02:00:00", "2026-12-12 02:00:00"],
  );

  const expired = getNextCronRuns(
    { hour: "2", minute: "0", end_date: "2026-12-01" },
    { count: 10, now: BASE_NOW },
  );
  assert.deepEqual(expired, []);

  const inverted = getNextCronRuns(
    { hour: "2", minute: "0", start_date: "2026-12-15 00:00:00", end_date: "2026-12-10 00:00:00" },
    { count: 10, now: BASE_NOW },
  );
  assert.deepEqual(inverted, []);

  // Milliseconds > 0 ceil to next second just like APScheduler datetime_ceil.
  const exactWithMs = new Date(2026, 11, 3, 16, 30, 15, 250);
  const subsec = getNextCronRuns({ hour: "16", minute: "30", second: "15" }, { count: 1, now: exactWithMs });
  assert.equal(subsec[0].formatted, "2026-12-04 16:30:15");
});

test("reports invalid cron fields and empty schedules cleanly", () => {
  assert.equal(evaluateCronSchedule({}, { now: BASE_NOW }).valid, false);
  assert.equal(evaluateCronSchedule({ hour: "25" }, { now: BASE_NOW }).valid, false);
  assert.equal(evaluateCronSchedule({ minute: "*/0" }, { now: BASE_NOW }).valid, false);
  assert.equal(evaluateCronSchedule({ day_of_week: "7" }, { now: BASE_NOW }).valid, false);
  assert.equal(evaluateCronSchedule({ start_date: "2026-02-30" }, { now: BASE_NOW }).valid, false);
  assert.equal(evaluateCronSchedule({ hour: "10-5" }, { now: BASE_NOW }).valid, false);
});

test("hydrates and serializes generator state cleanly without altering schedules", () => {
  const samples = [
    { hour: "2", minute: "30" },
    { hour: "2" },
    { day_of_week: "0", hour: "3", minute: "15" },
    { day: "last", hour: "23", minute: "0" },
    { day: "1st fri", hour: "9", minute: "0" },
    { hour: "10/4", minute: "5/15", second: "0" },
    { hour: "2", minute: "*", second: "0" },
    { day: "1-15/3,20,last", hour: "12", minute: "0", start_date: "2026-12-10", end_date: "2027-01-31 23:59:59" },
    { year: "2026", month: "12", day: "25", hour: "8", minute: "30", second: "45" },
    { week: "1", day_of_week: "mon", hour: "8", minute: "0" },
  ];

  for (const sample of samples) {
    const expected = getNextCronRuns(sample, { count: 10, now: BASE_NOW }).map((r) => r.formatted);
    const hydrated = hydrateGeneratorState(sample, BASE_NOW);
    const serialized = serializeGeneratorState(hydrated);
    const roundTripped = getNextCronRuns(serialized, { count: 10, now: BASE_NOW }).map((r) => r.formatted);
    assert.deepEqual(roundTripped, expected, `round-trip mismatch for ${JSON.stringify(sample)}`);
  }

  // Empty config hydrates to a friendly default (daily 02:00:00).
  const emptyHydrated = hydrateGeneratorState({}, BASE_NOW);
  const emptySerialized = serializeGeneratorState(emptyHydrated);
  assert.equal(emptySerialized.hour, "2");
  assert.equal(emptySerialized.minute, "0");
  assert.equal(emptySerialized.second, null);

  // All built-in presets produce valid 10-run schedules.
  for (const preset of CRON_PRESETS) {
    const result = evaluateCronSchedule(preset.fields, { count: 10, now: BASE_NOW });
    assert.equal(result.valid, true, `preset ${preset.id} should be valid`);
    assert.equal(result.runs.length, 10, `preset ${preset.id} should yield 10 runs`);
  }

  const mwf = CRON_PRESETS.find((item) => item.id === "monWedFri3am");
  const tts = CRON_PRESETS.find((item) => item.id === "tueThuSat3am");
  assert.ok(mwf && tts);
  const mwfRuns = getNextCronRuns(mwf.fields, { count: 3, now: BASE_NOW });
  assert.deepEqual(
    mwfRuns.map((r) => r.formatted),
    ["2026-12-04 03:00:00", "2026-12-07 03:00:00", "2026-12-09 03:00:00"],
  );
  const ttsRuns = getNextCronRuns(tts.fields, { count: 3, now: BASE_NOW });
  assert.deepEqual(
    ttsRuns.map((r) => r.formatted),
    ["2026-12-05 03:00:00", "2026-12-08 03:00:00", "2026-12-10 03:00:00"],
  );
});

test("buildCronFormFields produces minimal clean APScheduler fields and normalizePickerDateTime handles dates", () => {
  const daily = buildCronFormFields({ hour: "2", minute: "0", second: "0" });
  assert.deepEqual(daily, {
    year: null,
    month: null,
    day: null,
    week: null,
    day_of_week: null,
    hour: "2",
    minute: "0",
    second: null,
    start_date: null,
    end_date: null,
  });

  const everySecond = buildCronFormFields({});
  assert.equal(everySecond.second, "*");
  assert.deepEqual(resolveEffectiveCronFields(everySecond), {
    year: "*",
    month: "*",
    day: "*",
    week: "*",
    day_of_week: "*",
    hour: "*",
    minute: "*",
    second: "*",
  });

  assert.equal(normalizePickerDateTime("2026-12-03"), "2026-12-03 00:00:00");
  assert.equal(normalizePickerDateTime("2026-12-03 08:05:00"), "2026-12-03 08:05:00");
  assert.equal(normalizePickerDateTime(""), null);
});
