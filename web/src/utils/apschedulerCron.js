export const CRON_FIELD_NAMES = [
  "year",
  "month",
  "day",
  "week",
  "day_of_week",
  "hour",
  "minute",
  "second",
];

const ZONE_FORMATTER_CACHE = new Map();

function getZonePartsFormatter(timeZone) {
  const zone = typeof timeZone === "string" ? timeZone.trim() : "";
  if (!zone || zone.toLowerCase() === "local") return null;
  if (ZONE_FORMATTER_CACHE.has(zone)) {
    return ZONE_FORMATTER_CACHE.get(zone);
  }
  try {
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: zone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    });
    ZONE_FORMATTER_CACHE.set(zone, formatter);
    return formatter;
  } catch {
    ZONE_FORMATTER_CACHE.set(zone, null);
    return null;
  }
}

export function isSupportedTimeZone(timeZone) {
  return getZonePartsFormatter(timeZone) !== null;
}

export function cronTimezoneDifference(server, browser = Intl.DateTimeFormat().resolvedOptions().timeZone) {
  const serverZone = typeof server === "string" ? server.trim() : "";
  const browserZone = typeof browser === "string" ? browser.trim() : "";
  if (!serverZone || !browserZone || serverZone.toLowerCase() === "local" || serverZone === browserZone) {
    return null;
  }
  const canonical = (zone) => new Intl.DateTimeFormat("en", { timeZone: zone }).resolvedOptions().timeZone;
  try {
    if (canonical(serverZone) === canonical(browserZone)) return null;
  } catch {
    // Some system zone names are unknown to the browser. Still show both names.
  }
  return { server: serverZone, browser: browserZone };
}

export function incompleteGeneratorField(state) {
  return CRON_FIELD_NAMES.find((name) => {
    const field = state.fields[name];
    if (!field) return false;
    const missing = (value) => value == null || (typeof value === "string" && value.trim() === "") || Number.isNaN(value);
    const invalidInt = (value) => missing(value) || !Number.isInteger(Number(value));
    if (field.mode === "range") {
      return name === "day_of_week"
        ? missing(field.rangeStart) || missing(field.rangeEnd)
        : invalidInt(field.rangeStart) || invalidInt(field.rangeEnd);
    }
    if (field.mode === "interval") {
      return invalidInt(field.intervalStart) || invalidInt(field.intervalStep) || Number(field.intervalStep) < 1;
    }
    return name === "year" && field.mode === "specific" && invalidInt(field.specificYear);
  });
}

export const CRON_ALL_KEYS = [
  ...CRON_FIELD_NAMES,
  "start_date",
  "end_date",
];

export const MIN_VALUES = {
  year: 1970,
  month: 1,
  day: 1,
  week: 1,
  day_of_week: 0,
  hour: 0,
  minute: 0,
  second: 0,
};

export const MAX_VALUES = {
  year: 9999,
  month: 12,
  day: 31,
  week: 53,
  day_of_week: 6,
  hour: 23,
  minute: 59,
  second: 59,
};

export const DEFAULT_VALUES = {
  year: "*",
  month: 1,
  day: 1,
  week: "*",
  day_of_week: "*",
  hour: 0,
  minute: 0,
  second: 0,
};

export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
export const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
export const WEEKDAY_POSITIONS = ["1st", "2nd", "3rd", "4th", "5th", "last"];

const REAL_FIELDS = new Set(["year", "month", "day", "hour", "minute", "second"]);
const MAX_SEARCH_ITERATIONS = 100000;

const ALL_EXPR_RE = /^\*(?:\/(\d+))?$/;
const RANGE_EXPR_RE = /^(\d+)(?:-(\d+))?(?:\/(\d+))?$/;
const WORD_RANGE_RE = /^([a-z]+)(?:-([a-z]+))?$/i;
const WEEKDAY_POS_RE = /^(1st|2nd|3rd|4th|5th|last) +([a-z]+)$/i;
const LAST_DAY_RE = /^last$/i;
const DATE_STRING_RE =
  /^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{1,2}):(\d{1,2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})?)?$/;

export function daysInMonth(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

export function getApsWeekday(year, month, day) {
  const date = new Date(Date.UTC(year, month - 1, day));
  return (date.getUTCDay() + 6) % 7;
}

export function getISOWeek(year, month, day) {
  const date = new Date(Date.UTC(year, month - 1, day));
  const dayNum = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - dayNum);
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  return Math.ceil(((date - yearStart) / 86400000 + 1) / 7);
}

class CronError extends Error {
  constructor(code, params = {}) {
    super(code);
    this.params = params;
  }
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

export function formatDateTimeParts(parts) {
  if (!parts) return "";
  return `${parts.year}-${pad2(parts.month)}-${pad2(parts.day)} ${pad2(parts.hour)}:${pad2(parts.minute)}:${pad2(parts.second)}`;
}

export function dateToParts(date, timeZone = null) {
  const formatter = getZonePartsFormatter(timeZone);
  if (formatter) {
    const parts = formatter.formatToParts(date);
    let year = 0;
    let month = 1;
    let day = 1;
    let hour = 0;
    let minute = 0;
    let second = 0;
    for (const part of parts) {
      if (part.type === "year") year = Number(part.value);
      else if (part.type === "month") month = Number(part.value);
      else if (part.type === "day") day = Number(part.value);
      else if (part.type === "hour") hour = Number(part.value);
      else if (part.type === "minute") minute = Number(part.value);
      else if (part.type === "second") second = Number(part.value);
    }
    return {
      year,
      month,
      day,
      hour: hour === 24 ? 0 : hour,
      minute,
      second,
    };
  }
  return {
    year: date.getFullYear(),
    month: date.getMonth() + 1,
    day: date.getDate(),
    hour: date.getHours(),
    minute: date.getMinutes(),
    second: date.getSeconds(),
  };
}

export function partsToLocalDate(parts) {
  return new Date(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second, 0);
}

export function compareParts(a, b) {
  if (a.year !== b.year) return a.year - b.year;
  if (a.month !== b.month) return a.month - b.month;
  if (a.day !== b.day) return a.day - b.day;
  if (a.hour !== b.hour) return a.hour - b.hour;
  if (a.minute !== b.minute) return a.minute - b.minute;
  return a.second - b.second;
}

function addSecondsToParts(parts, deltaSeconds) {
  const utc = Date.UTC(
    parts.year,
    parts.month - 1,
    parts.day,
    parts.hour,
    parts.minute,
    parts.second + deltaSeconds,
  );
  const d = new Date(utc);
  return {
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    hour: d.getUTCHours(),
    minute: d.getUTCMinutes(),
    second: d.getUTCSeconds(),
  };
}

function ceilDateToParts(date, timeZone = null) {
  const ms = date.getMilliseconds();
  const base = dateToParts(date, timeZone);
  if (ms > 0) {
    return addSecondsToParts(base, 1);
  }
  return base;
}

export function parseApsDateTime(input, timeZone = null) {
  if (input === null || input === undefined) return null;
  if (input instanceof Date) {
    if (Number.isNaN(input.getTime())) {
      throw new CronError("date");
    }
    return {
      parts: dateToParts(input, timeZone),
      hasSubsecond: input.getMilliseconds() > 0,
    };
  }
  const text = String(input).trim();
  if (!text) return null;
  const match = DATE_STRING_RE.exec(text);
  if (!match) {
    throw new CronError("date");
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = match[4] !== undefined ? Number(match[4]) : 0;
  const minute = match[5] !== undefined ? Number(match[5]) : 0;
  const second = match[6] !== undefined ? Number(match[6]) : 0;
  const microsecond = match[7] !== undefined ? Number(match[7].padEnd(6, "0")) : 0;
  const tz = match[8] || null;

  if (year < 1 || year > 9999 || month < 1 || month > 12) {
    throw new CronError("date");
  }
  const maxDay = daysInMonth(year, month);
  if (day < 1 || day > maxDay || hour > 23 || minute > 59 || second > 59) {
    throw new CronError("date");
  }

  if (tz) {
    let offsetMinutes = 0;
    if (tz !== "Z") {
      const sign = tz[0] === "+" ? 1 : -1;
      const tzHour = Number(tz.slice(1, 3));
      const tzMin = Number(tz.slice(4, 6));
      if (tzHour > 23 || tzMin > 59) {
        throw new CronError("zone");
      }
      offsetMinutes = sign * (tzHour * 60 + tzMin);
    }
    const utcMs = Date.UTC(year, month - 1, day, hour, minute, second) - offsetMinutes * 60000;
    const localDate = new Date(utcMs);
    return {
      parts: dateToParts(localDate, timeZone),
      hasSubsecond: microsecond > 0,
    };
  }

  return {
    parts: { year, month, day, hour, minute, second },
    hasSubsecond: microsecond > 0,
  };
}

function getFieldValue(fieldName, parts) {
  switch (fieldName) {
    case "year":
      return parts.year;
    case "month":
      return parts.month;
    case "day":
      return parts.day;
    case "week":
      return getISOWeek(parts.year, parts.month, parts.day);
    case "day_of_week":
      return getApsWeekday(parts.year, parts.month, parts.day);
    case "hour":
      return parts.hour;
    case "minute":
      return parts.minute;
    case "second":
      return parts.second;
    default:
      return 0;
  }
}

function getFieldMax(fieldName, parts) {
  if (fieldName === "day") {
    return daysInMonth(parts.year, parts.month);
  }
  return MAX_VALUES[fieldName];
}

function compileSingleExpression(fieldName, rawExpr) {
  const expr = String(rawExpr).trim();
  if (!expr) {
    throw new CronError("emptyField", { fieldName });
  }

  const allMatch = ALL_EXPR_RE.exec(expr);
  if (allMatch) {
    const step = allMatch[1] !== undefined ? Number(allMatch[1]) : null;
    if (step !== null) {
      if (step === 0) {
        throw new CronError("stepPositive");
      }
      const valueRange = MAX_VALUES[fieldName] - MIN_VALUES[fieldName];
      if (step > valueRange) {
        throw new CronError("stepLimit", { fieldName, step, limit: valueRange });
      }
    }
    return {
      getNextValue(parts) {
        const minval = MIN_VALUES[fieldName];
        const maxval = getFieldMax(fieldName, parts);
        const start = Math.max(getFieldValue(fieldName, parts), minval);
        if (!step) {
          return start <= maxval ? start : null;
        }
        const rem = (start - minval) % step;
        const next = rem === 0 ? start : start + (step - rem);
        return next <= maxval ? next : null;
      },
    };
  }

  const rangeMatch = RANGE_EXPR_RE.exec(expr);
  if (rangeMatch) {
    const first = Number(rangeMatch[1]);
    let last = rangeMatch[2] !== undefined ? Number(rangeMatch[2]) : null;
    const step = rangeMatch[3] !== undefined ? Number(rangeMatch[3]) : null;
    if (step !== null && step === 0) {
      throw new CronError("stepPositive");
    }
    if (last === null && step === null) {
      last = first;
    }
    if (last !== null && first > last) {
      throw new CronError("range", { fieldName, first, last });
    }
    if (first < MIN_VALUES[fieldName]) {
      throw new CronError("minimum", { fieldName, limit: MIN_VALUES[fieldName] });
    }
    if (last !== null && last > MAX_VALUES[fieldName]) {
      throw new CronError("maximum", { fieldName, limit: MAX_VALUES[fieldName] });
    }
    if (step !== null) {
      const totalRange = MAX_VALUES[fieldName] - MIN_VALUES[fieldName];
      if (step > totalRange) {
        throw new CronError("stepLimit", { fieldName, step, limit: totalRange });
      }
      const effectiveLast = last !== null && last !== 0 ? last : MAX_VALUES[fieldName];
      const valueRange = effectiveLast - first;
      if (step > valueRange) {
        throw new CronError("stepLimit", { fieldName, step, limit: valueRange });
      }
    }
    return makeRangeEvaluator(fieldName, first, last, step);
  }

  if (fieldName === "month") {
    const monthMatch = WORD_RANGE_RE.exec(expr);
    if (monthMatch) {
      const firstIdx = MONTHS.indexOf(monthMatch[1].toLowerCase());
      if (firstIdx === -1) {
        throw new CronError("month", { value: monthMatch[1] });
      }
      let lastNum = firstIdx + 1;
      if (monthMatch[2] !== undefined) {
        const lastIdx = MONTHS.indexOf(monthMatch[2].toLowerCase());
        if (lastIdx === -1) {
          throw new CronError("month", { value: monthMatch[2] });
        }
        lastNum = lastIdx + 1;
      }
      const firstNum = firstIdx + 1;
      if (firstNum > lastNum) {
        throw new CronError("namedRange", { fieldName, value: expr });
      }
      return makeRangeEvaluator("month", firstNum, lastNum, null);
    }
  }

  if (fieldName === "day_of_week") {
    const dowMatch = WORD_RANGE_RE.exec(expr);
    if (dowMatch) {
      const firstIdx = WEEKDAYS.indexOf(dowMatch[1].toLowerCase());
      if (firstIdx === -1) {
        throw new CronError("weekday", { value: dowMatch[1] });
      }
      let lastIdx = firstIdx;
      if (dowMatch[2] !== undefined) {
        lastIdx = WEEKDAYS.indexOf(dowMatch[2].toLowerCase());
        if (lastIdx === -1) {
          throw new CronError("weekday", { value: dowMatch[2] });
        }
      }
      if (firstIdx > lastIdx) {
        throw new CronError("namedRange", { fieldName, value: expr });
      }
      return makeRangeEvaluator("day_of_week", firstIdx, lastIdx, null);
    }
  }

  if (fieldName === "day") {
    const posMatch = WEEKDAY_POS_RE.exec(expr);
    if (posMatch) {
      const optionNum = WEEKDAY_POSITIONS.indexOf(posMatch[1].toLowerCase());
      const weekday = WEEKDAYS.indexOf(posMatch[2].toLowerCase());
      if (optionNum === -1 || weekday === -1) {
        throw new CronError("position", { value: expr });
      }
      return {
        getNextValue(parts) {
          const firstDayWday = getApsWeekday(parts.year, parts.month, 1);
          const lastDay = daysInMonth(parts.year, parts.month);
          let firstHitDay = weekday - firstDayWday + 1;
          if (firstHitDay <= 0) firstHitDay += 7;
          const targetDay =
            optionNum < 5
              ? firstHitDay + optionNum * 7
              : firstHitDay + Math.floor((lastDay - firstHitDay) / 7) * 7;
          if (targetDay <= lastDay && targetDay >= parts.day) {
            return targetDay;
          }
          return null;
        },
      };
    }

    if (LAST_DAY_RE.test(expr)) {
      return {
        getNextValue(parts) {
          return daysInMonth(parts.year, parts.month);
        },
      };
    }
  }

  throw new CronError("expression", { fieldName, value: expr });
}

function makeRangeEvaluator(fieldName, first, last, step) {
  return {
    getNextValue(parts) {
      const startval = getFieldValue(fieldName, parts);
      const minval = Math.max(MIN_VALUES[fieldName], first);
      const fieldMax = getFieldMax(fieldName, parts);
      const maxval = last !== null ? Math.min(fieldMax, last) : fieldMax;
      let nextval = Math.max(minval, startval);
      if (step) {
        const rem = (nextval - minval) % step;
        if (rem !== 0) {
          nextval += step - rem;
        }
      }
      return nextval <= maxval ? nextval : null;
    },
  };
}

function compileField(fieldName, exprs) {
  const parts = String(exprs).trim().split(/ *, */);
  const evaluators = parts.map((part) => compileSingleExpression(fieldName, part));
  return {
    name: fieldName,
    real: REAL_FIELDS.has(fieldName),
    getNextValue(dateParts) {
      let smallest = null;
      for (const evaluator of evaluators) {
        const value = evaluator.getNextValue(dateParts);
        if (value !== null && (smallest === null || value < smallest)) {
          smallest = value;
        }
      }
      return smallest;
    },
  };
}

function normalizeNonEmptyValue(value) {
  if (value === null || value === undefined) return null;
  const text = String(value).trim();
  return text === "" ? null : text;
}

export function hasAnyCronField(config) {
  if (!config || typeof config !== "object") return false;
  return CRON_ALL_KEYS.some((key) => normalizeNonEmptyValue(config[key]) !== null);
}

export function compileApsCron(config, { timeZone = null } = {}) {
  if (!config || typeof config !== "object" || !hasAnyCronField(config)) {
    throw new CronError("empty");
  }

  const startParsed = parseApsDateTime(normalizeNonEmptyValue(config.start_date), timeZone);
  const endParsed = parseApsDateTime(normalizeNonEmptyValue(config.end_date), timeZone);

  const values = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    const clean = normalizeNonEmptyValue(config[fieldName]);
    if (clean !== null) {
      values[fieldName] = clean;
    }
  }

  const fields = [];
  let assignDefaults = false;
  for (const fieldName of CRON_FIELD_NAMES) {
    let exprs;
    if (fieldName in values) {
      exprs = values[fieldName];
      delete values[fieldName];
      assignDefaults = Object.keys(values).length === 0;
    } else if (assignDefaults) {
      exprs = DEFAULT_VALUES[fieldName];
    } else {
      exprs = "*";
    }
    fields.push(compileField(fieldName, exprs));
  }

  return {
    fields,
    startDate: startParsed,
    endDate: endParsed,
  };
}

function incrementFieldValue(fields, dateParts, fieldnum) {
  const values = {};
  let i = 0;
  let target = fieldnum;
  while (i < fields.length) {
    if (target < 0 || i < 0) {
      return { parts: null, fieldnum: -1 };
    }
    const field = fields[i];
    if (!field.real) {
      if (i === target) {
        target -= 1;
        i -= 1;
      } else {
        i += 1;
      }
      continue;
    }
    if (i < target) {
      values[field.name] = getFieldValue(field.name, dateParts);
      i += 1;
    } else if (i > target) {
      values[field.name] = MIN_VALUES[field.name];
      i += 1;
    } else {
      const value = getFieldValue(field.name, dateParts);
      const maxval = getFieldMax(field.name, dateParts);
      if (value >= maxval) {
        target -= 1;
        i -= 1;
      } else {
        values[field.name] = value + 1;
        i += 1;
      }
    }
  }
  return { parts: values, fieldnum: target };
}

function setFieldValue(fields, dateParts, fieldnum, newValue) {
  const values = {};
  for (let i = 0; i < fields.length; i += 1) {
    const field = fields[i];
    if (!field.real) continue;
    if (i < fieldnum) {
      values[field.name] = getFieldValue(field.name, dateParts);
    } else if (i > fieldnum) {
      values[field.name] = MIN_VALUES[field.name];
    } else {
      values[field.name] = newValue;
    }
  }
  return values;
}

// Seven leap years covering every possible Gregorian weekday alignment (Feb 29 Sun..Sat).
const LEAP_YEAR_TEMPLATES = [2004, 2008, 2012, 2016, 2020, 2024, 2028];

function isImpossibleMonthDayCombo(compiled) {
  const monthField = compiled.fields[1];
  const dayField = compiled.fields[2];
  if (!monthField || !dayField) return false;
  for (let month = 1; month <= 12; month += 1) {
    const probe = { year: 2024, month, day: 1, hour: 0, minute: 0, second: 0 };
    if (monthField.getNextValue(probe) !== month) continue;
    for (const year of LEAP_YEAR_TEMPLATES) {
      if (dayField.getNextValue({ year, month, day: 1, hour: 0, minute: 0, second: 0 }) !== null) {
        return false;
      }
    }
  }
  return true;
}

function computeSingleNextFire(compiled, previousParts, nowDate, timeZone = null) {
  let startParts;
  if (previousParts) {
    startParts = addSecondsToParts(previousParts, 1);
  } else {
    const nowParts = ceilDateToParts(nowDate, timeZone);
    if (compiled.startDate) {
      const startDateCeil = compiled.startDate.hasSubsecond
        ? addSecondsToParts(compiled.startDate.parts, 1)
        : compiled.startDate.parts;
      startParts = compareParts(nowParts, startDateCeil) >= 0 ? nowParts : startDateCeil;
    } else {
      startParts = nowParts;
    }
  }

  if (compiled.endDate && compareParts(startParts, compiled.endDate.parts) > 0) {
    return null;
  }

  let nextParts = { ...startParts };
  let fieldnum = 0;
  let iterations = 0;

  while (fieldnum >= 0 && fieldnum < compiled.fields.length) {
    iterations += 1;
    if (iterations > MAX_SEARCH_ITERATIONS) {
      return null;
    }
    const field = compiled.fields[fieldnum];
    const currValue = getFieldValue(field.name, nextParts);
    const nextValue = field.getNextValue(nextParts);

    if (nextValue === null) {
      const stepped = incrementFieldValue(compiled.fields, nextParts, fieldnum - 1);
      if (!stepped.parts || stepped.fieldnum < 0) return null;
      nextParts = stepped.parts;
      fieldnum = stepped.fieldnum;
    } else if (nextValue > currValue) {
      if (field.real) {
        nextParts = setFieldValue(compiled.fields, nextParts, fieldnum, nextValue);
        fieldnum += 1;
      } else {
        const stepped = incrementFieldValue(compiled.fields, nextParts, fieldnum);
        if (!stepped.parts || stepped.fieldnum < 0) return null;
        nextParts = stepped.parts;
        fieldnum = stepped.fieldnum;
      }
    } else {
      fieldnum += 1;
    }

    if (compiled.endDate && compareParts(nextParts, compiled.endDate.parts) > 0) {
      return null;
    }
  }

  if (fieldnum < 0) return null;
  if (compiled.endDate && compareParts(nextParts, compiled.endDate.parts) > 0) {
    return null;
  }
  return nextParts;
}

function collectNextCronRuns(compiled, { count = 10, now = new Date(), timeZone = null } = {}) {
  const maxRuns = Math.max(0, Number(count) || 0);
  if (
    compiled.startDate &&
    compiled.endDate &&
    (compareParts(compiled.startDate.parts, compiled.endDate.parts) > 0 ||
      (compareParts(compiled.startDate.parts, compiled.endDate.parts) === 0 &&
        compiled.startDate.hasSubsecond &&
        !compiled.endDate.hasSubsecond))
  ) {
    return [];
  }

  const runs = [];
  let prev = null;
  const referenceNow = now instanceof Date ? now : new Date(now);
  for (let i = 0; i < maxRuns; i += 1) {
    const next = computeSingleNextFire(compiled, prev, referenceNow, timeZone);
    if (!next) break;
    runs.push({
      parts: next,
      formatted: formatDateTimeParts(next),
      weekday: getApsWeekday(next.year, next.month, next.day),
      date: partsToLocalDate(next),
    });
    prev = next;
  }
  return runs;
}

export function getNextCronRuns(config, { count = 10, now = new Date(), timeZone = null } = {}) {
  const compiled = compileApsCron(config, { timeZone });
  if (isImpossibleMonthDayCombo(compiled)) {
    return [];
  }
  return collectNextCronRuns(compiled, { count, now, timeZone });
}

export function evaluateCronSchedule(config, { count = 10, now = new Date(), timeZone = null } = {}) {
  try {
    const compiled = compileApsCron(config, { timeZone });
    if (isImpossibleMonthDayCombo(compiled)) {
      throw new CronError("impossibleDate");
    }
    const runs = collectNextCronRuns(compiled, { count, now, timeZone });
    return {
      valid: true,
      error: null,
      runs,
    };
  } catch (error) {
    return {
      valid: false,
      errorCode: error instanceof CronError ? error.message : "invalid",
      params: error instanceof CronError ? error.params : {},
      runs: [],
    };
  }
}

/**
 * Resolve effective APScheduler expressions for all 8 fields when hydrating
 * the visual generator from existing job fields.
 */
export function resolveEffectiveCronFields(config) {
  const values = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    const clean = normalizeNonEmptyValue(config?.[fieldName]);
    if (clean !== null) {
      values[fieldName] = clean;
    }
  }
  const hasTimeField = Object.keys(values).length > 0;
  const result = {};
  let assignDefaults = false;
  for (const fieldName of CRON_FIELD_NAMES) {
    if (!hasTimeField) {
      result[fieldName] = "*";
      continue;
    }
    if (fieldName in values) {
      result[fieldName] = values[fieldName];
      delete values[fieldName];
      assignDefaults = Object.keys(values).length === 0;
    } else if (assignDefaults) {
      result[fieldName] = String(DEFAULT_VALUES[fieldName]);
    } else {
      result[fieldName] = "*";
    }
  }
  return result;
}

/**
 * Normalize generator-produced logical fields into minimal clean APScheduler
 * form fields while preserving 100% identical effective schedule semantics.
 */
export function buildCronFormFields(logicalFields, { start_date = null, end_date = null } = {}) {
  const normalized = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    const clean = normalizeNonEmptyValue(logicalFields?.[fieldName]);
    normalized[fieldName] = clean === null ? "*" : clean;
  }

  const out = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    out[fieldName] = null;
  }

  // Find the coarsest field that is not '*'.
  let firstSpecificIdx = -1;
  for (let i = 0; i < CRON_FIELD_NAMES.length; i += 1) {
    if (normalized[CRON_FIELD_NAMES[i]] !== "*") {
      firstSpecificIdx = i;
      break;
    }
  }

  if (firstSpecificIdx === -1) {
    // Every field is '*': keep second='*' so APScheduler triggers every second.
    out.second = "*";
  } else {
    // Include from firstSpecificIdx onwards, keeping every non-'*' value and any '*'
    // that would otherwise be turned into a non-'*' default (0 or 1).
    for (let i = firstSpecificIdx; i < CRON_FIELD_NAMES.length; i += 1) {
      const name = CRON_FIELD_NAMES[i];
      const val = normalized[name];
      if (val !== "*") {
        out[name] = val;
      } else if (String(DEFAULT_VALUES[name]) !== "*") {
        out[name] = "*";
      }
    }

    // Trim trailing fields that equal their APScheduler default (e.g. second='0'),
    // except keep minute='0' when hour/day/month/day_of_week is set so the time
    // (like hour=2, minute=0) stays immediately readable in the form.
    for (let i = CRON_FIELD_NAMES.length - 1; i > firstSpecificIdx; i -= 1) {
      const name = CRON_FIELD_NAMES[i];
      if (out[name] === null) continue;
      if (name === "second" && out[name] === "0") {
        out[name] = null;
        continue;
      }
      break;
    }

    // Now strip any '*' that precedes a later non-null field (since APScheduler
    // defaults all fields before the last non-null field to '*').
    let lastNonNullIdx = -1;
    for (let i = CRON_FIELD_NAMES.length - 1; i >= 0; i -= 1) {
      if (out[CRON_FIELD_NAMES[i]] !== null) {
        lastNonNullIdx = i;
        break;
      }
    }
    for (let i = 0; i < lastNonNullIdx; i += 1) {
      const name = CRON_FIELD_NAMES[i];
      if (out[name] === "*") {
        out[name] = null;
      }
    }
  }

  out.start_date = normalizeNonEmptyValue(start_date);
  out.end_date = normalizeNonEmptyValue(end_date);
  return out;
}

export function normalizePickerDateTime(value) {
  const text = normalizeNonEmptyValue(value);
  if (!text) return null;
  if (/^\d{4}-\d{1,2}-\d{1,2}$/.test(text)) {
    const [y, m, d] = text.split("-").map(Number);
    return `${String(y).padStart(4, "0")}-${pad2(m)}-${pad2(d)} 00:00:00`;
  }
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2}):(\d{1,2})$/.exec(text);
  if (match) {
    return `${match[1]}-${pad2(Number(match[2]))}-${pad2(Number(match[3]))} ${pad2(Number(match[4]))}:${pad2(Number(match[5]))}:${pad2(Number(match[6]))}`;
  }
  return text;
}


export const CRON_PRESETS = [
  {
    id: "every30Min",
    fields: { minute: "*/30" },
  },
  {
    id: "hourly",
    fields: { minute: "0" },
  },
  {
    id: "dailyMidnight",
    fields: { hour: "0", minute: "0" },
  },
  {
    id: "daily2am",
    fields: { hour: "2", minute: "0" },
  },
  {
    id: "weekdays2am",
    fields: { day_of_week: "mon-fri", hour: "2", minute: "0" },
  },
  {
    id: "weeklyMon2am",
    fields: { day_of_week: "mon", hour: "2", minute: "0" },
  },
  {
    id: "monWedFri3am",
    fields: { day_of_week: "mon,wed,fri", hour: "3", minute: "0" },
  },
  {
    id: "tueThuSat3am",
    fields: { day_of_week: "tue,thu,sat", hour: "3", minute: "0" },
  },
  {
    id: "monthly1st2am",
    fields: { day: "1", hour: "2", minute: "0" },
  },
  {
    id: "monthlyLast23",
    fields: { day: "last", hour: "23", minute: "0" },
  },
];

function currentYearSafe(now = new Date()) {
  const y = now instanceof Date ? now.getFullYear() : new Date().getFullYear();
  return Math.min(MAX_VALUES.year, Math.max(MIN_VALUES.year, y));
}

export function createDefaultFieldState(fieldName, now = new Date()) {
  const min = MIN_VALUES[fieldName];
  const max = MAX_VALUES[fieldName];
  if (fieldName === "day_of_week") {
    return {
      mode: "every",
      rangeStart: "mon",
      rangeEnd: "fri",
      values: ["mon"],
      raw: "*",
    };
  }
  if (fieldName === "year") {
    const year = currentYearSafe(now);
    return {
      mode: "every",
      intervalStart: year,
      intervalStep: 1,
      rangeStart: year,
      rangeEnd: Math.min(max, year + 1),
      specificYear: year,
      raw: "*",
    };
  }
  const base = {
    mode: "every",
    intervalStart: min,
    intervalStep: fieldName === "minute" || fieldName === "second" ? 5 : 1,
    rangeStart: min,
    rangeEnd: Math.min(max, min + 1),
    values: [min],
    raw: "*",
  };
  if (fieldName === "day") {
    base.weekdayPos = "1st";
    base.weekdayName = "mon";
  }
  return base;
}

function parseWeekdayToken(token) {
  const lower = String(token).trim().toLowerCase();
  if (/^[0-6]$/.test(lower)) {
    return WEEKDAYS[Number(lower)];
  }
  if (WEEKDAYS.includes(lower)) {
    return lower;
  }
  return null;
}

function parseMonthToken(token) {
  const lower = String(token).trim().toLowerCase();
  if (/^\d+$/.test(lower)) {
    const num = Number(lower);
    return num >= 1 && num <= 12 ? num : null;
  }
  const idx = MONTHS.indexOf(lower);
  return idx >= 0 ? idx + 1 : null;
}

export function parseFieldExprToState(fieldName, rawExpr, now = new Date()) {
  const state = createDefaultFieldState(fieldName, now);
  const expr = normalizeNonEmptyValue(rawExpr);
  if (expr === null || expr === "*") {
    state.mode = "every";
    state.raw = "*";
    return state;
  }
  state.raw = expr;

  if (fieldName === "day_of_week") {
    const rangeMatch = /^([a-z0-6]+)-([a-z0-6]+)$/i.exec(expr);
    if (rangeMatch) {
      const start = parseWeekdayToken(rangeMatch[1]);
      const end = parseWeekdayToken(rangeMatch[2]);
      if (start && end && WEEKDAYS.indexOf(start) <= WEEKDAYS.indexOf(end)) {
        state.mode = "range";
        state.rangeStart = start;
        state.rangeEnd = end;
        return state;
      }
    }
    const items = expr.split(/ *, */);
    const parsed = items.map(parseWeekdayToken);
    if (parsed.length > 0 && parsed.every((item) => item !== null)) {
      const unique = [...new Set(parsed)].sort((a, b) => WEEKDAYS.indexOf(a) - WEEKDAYS.indexOf(b));
      state.mode = "specific";
      state.values = unique;
      return state;
    }
    state.mode = "custom";
    return state;
  }

  const min = MIN_VALUES[fieldName];
  const max = MAX_VALUES[fieldName];

  const allStepMatch = /^\*\/(\d+)$/.exec(expr);
  if (allStepMatch) {
    const step = Number(allStepMatch[1]);
    if (step >= 1 && step <= max - min) {
      state.mode = "interval";
      state.intervalStart = min;
      state.intervalStep = step;
      return state;
    }
  }

  const startStepMatch = /^(\d+)\/(\d+)$/.exec(expr);
  if (startStepMatch) {
    const start = Number(startStepMatch[1]);
    const step = Number(startStepMatch[2]);
    if (start >= min && start <= max && step >= 1 && step <= max - start) {
      state.mode = "interval";
      state.intervalStart = start;
      state.intervalStep = step;
      return state;
    }
  }

  if (fieldName === "day") {
    if (LAST_DAY_RE.test(expr)) {
      state.mode = "last";
      return state;
    }
    const posMatch = WEEKDAY_POS_RE.exec(expr);
    if (posMatch) {
      const pos = posMatch[1].toLowerCase();
      const weekday = posMatch[2].toLowerCase();
      if (WEEKDAY_POSITIONS.includes(pos) && WEEKDAYS.includes(weekday)) {
        state.mode = "weekdayPos";
        state.weekdayPos = pos;
        state.weekdayName = weekday;
        return state;
      }
    }
  }

  if (fieldName === "month") {
    const wordRange = WORD_RANGE_RE.exec(expr);
    if (wordRange) {
      const start = parseMonthToken(wordRange[1]);
      const end = wordRange[2] !== undefined ? parseMonthToken(wordRange[2]) : start;
      if (start !== null && end !== null && start <= end) {
        if (start === end) {
          state.mode = "specific";
          state.values = [start];
        } else {
          state.mode = "range";
          state.rangeStart = start;
          state.rangeEnd = end;
        }
        return state;
      }
    }
  }

  const rangeMatch = /^(\d+)-(\d+)$/.exec(expr);
  if (rangeMatch) {
    const start = Number(rangeMatch[1]);
    const end = Number(rangeMatch[2]);
    if (start >= min && end <= max && start <= end) {
      state.mode = "range";
      state.rangeStart = start;
      state.rangeEnd = end;
      return state;
    }
  }

  const listItems = expr.split(/ *, */);
  if (listItems.length > 0 && listItems.every((item) => /^\d+$/.test(item))) {
    const nums = listItems.map(Number);
    if (nums.every((n) => n >= min && n <= max)) {
      const unique = [...new Set(nums)].sort((a, b) => a - b);
      if (fieldName === "year") {
        if (unique.length === 1) {
          state.mode = "specific";
          state.specificYear = unique[0];
          return state;
        }
        state.mode = "custom";
        return state;
      }
      state.mode = "specific";
      state.values = unique;
      return state;
    }
  }

  state.mode = "custom";
  return state;
}

export function serializeFieldStateToExpr(fieldName, state) {
  if (!state) return "*";
  const min = MIN_VALUES[fieldName];
  if (state.mode === "every") return "*";
  if (state.mode === "custom") {
    const raw = normalizeNonEmptyValue(state.raw);
    return raw === null ? "*" : raw;
  }

  if (fieldName === "day_of_week") {
    if (state.mode === "range") {
      const start = state.rangeStart || "mon";
      const end = state.rangeEnd || start;
      return start === end ? start : `${start}-${end}`;
    }
    if (state.mode === "specific") {
      const selected = Array.isArray(state.values)
        ? [...new Set(state.values)].filter((v) => WEEKDAYS.includes(v))
        : [];
      if (selected.length === 0) return "*";
      selected.sort((a, b) => WEEKDAYS.indexOf(a) - WEEKDAYS.indexOf(b));
      return selected.join(",");
    }
    return "*";
  }

  if (fieldName === "day") {
    if (state.mode === "last") return "last";
    if (state.mode === "weekdayPos") {
      return `${state.weekdayPos || "1st"} ${state.weekdayName || "mon"}`;
    }
  }

  if (state.mode === "interval") {
    const startRaw = state.intervalStart;
    const stepRaw = state.intervalStep;
    const step = stepRaw === null || stepRaw === undefined || stepRaw === "" ? Number.NaN : Number(stepRaw);
    if (!Number.isInteger(step) || step < 1) return "*";
    const start = startRaw === null || startRaw === undefined || startRaw === "" ? min : Number(startRaw);
    if (!Number.isInteger(start) || start === min) {
      return `*/${step}`;
    }
    return `${start}/${step}`;
  }

  if (state.mode === "range") {
    const startRaw = state.rangeStart;
    const endRaw = state.rangeEnd;
    const start = startRaw === null || startRaw === undefined || startRaw === "" ? Number.NaN : Number(startRaw);
    const end = endRaw === null || endRaw === undefined || endRaw === "" ? Number.NaN : Number(endRaw);
    if (!Number.isInteger(start) || !Number.isInteger(end)) return "*";
    return start === end ? String(start) : `${start}-${end}`;
  }

  if (state.mode === "specific") {
    if (fieldName === "year") {
      const yearRaw = state.specificYear;
      const year = yearRaw === null || yearRaw === undefined || yearRaw === "" ? Number.NaN : Number(yearRaw);
      return Number.isInteger(year) ? String(year) : "*";
    }
    const selected = Array.isArray(state.values)
      ? [...new Set(state.values.map(Number))].filter((n) => Number.isInteger(n))
      : [];
    if (selected.length === 0) return "*";
    selected.sort((a, b) => a - b);
    return selected.join(",");
  }

  return "*";
}

export function hydrateGeneratorState(config, now = new Date()) {
  const hasExisting = hasAnyCronField(config);
  const source = hasExisting
    ? config
    : { hour: "2", minute: "0", second: "0" };
  const effective = resolveEffectiveCronFields(source);
  const fields = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    fields[fieldName] = parseFieldExprToState(fieldName, effective[fieldName], now);
  }
  return {
    fields,
    start_date: normalizePickerDateTime(source.start_date),
    end_date: normalizePickerDateTime(source.end_date),
  };
}

export function serializeGeneratorState(generatorState) {
  if (generatorState?.fields && incompleteGeneratorField(generatorState)) return null;
  const logical = {};
  for (const fieldName of CRON_FIELD_NAMES) {
    logical[fieldName] = serializeFieldStateToExpr(fieldName, generatorState?.fields?.[fieldName]);
  }
  return buildCronFormFields(logical, {
    start_date: generatorState?.start_date ?? null,
    end_date: generatorState?.end_date ?? null,
  });
}
