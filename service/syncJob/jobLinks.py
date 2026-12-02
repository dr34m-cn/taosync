from datetime import datetime, timezone
import threading
import time

from apscheduler.jobstores.base import JobLookupError
from apscheduler.triggers.date import DateTrigger

from common.LNG import G
from mapper import jobLinkMapper

SCHEDULER_JOB_ID = 'job-links'
MAX_SCHEDULE_DELAY = 30 * 86400
_scheduleLock = threading.Lock()


def _validate_rule(req):
    source, targets = req.get('source'), req.get('targets')
    condition, minutes = req.get('condition'), req.get('minutes', 0)
    if type(source) is not int or not isinstance(targets, list) or not targets or any(
            type(t) is not int for t in targets):
        raise ValueError(G('link_select_jobs'))
    if condition not in ('finished', 'success'):
        raise ValueError(G('link_invalid_condition'))
    if type(minutes) is not int or not 0 <= minutes <= 2147483647:
        raise ValueError(G('link_invalid_delay'))
    return source, set(targets), condition, minutes


def create(req):
    source, targets, condition, minutes = _validate_rule(req)
    return jobLinkMapper.create(source, targets, condition, minutes)


def update(req):
    link_id = req.get('id')
    if type(link_id) is not int or link_id <= 0:
        raise ValueError(G('link_not_found'))
    source, targets, condition, minutes = _validate_rule(req)
    updated = jobLinkMapper.update(link_id, source, targets, condition, minutes)
    syncSchedule(onlyIfScheduled=True)
    return updated


def remove(linkId):
    jobLinkMapper.remove(linkId)
    syncSchedule(onlyIfScheduled=True)


def history(linkId, page):
    result = jobLinkMapper.history(linkId, page)
    reasons = ('link_target_disabled', 'link_updating', 'link_start_failed', 'link_interrupted')
    # Older workers persisted Chinese text instead of the reason key.
    keys = {G(key, 'zh_CN'): key for key in reasons}
    for row in result['rows']:
        key = keys.get(row['detail'], row['detail'])
        if key in reasons:
            row['detail'] = G(key)
    return result


def _removeScheduledJob(scheduler):
    try:
        scheduler.remove_job(SCHEDULER_JOB_ID)
    except JobLookupError:
        pass


def cancelSchedule():
    from service.syncJob import jobClient

    with _scheduleLock:
        scheduler = jobClient._scheduler
        if scheduler is not None:
            _removeScheduledJob(scheduler)


def syncSchedule(onlyIfScheduled=False):
    from service.syncJob.jobClient import getScheduler

    with _scheduleLock:
        scheduler = getScheduler()
        existing = scheduler.get_job(SCHEDULER_JOB_ID)
        if onlyIfScheduled and existing is None:
            return
        next_due = jobLinkMapper.nextDue()
        if next_due is None:
            if existing is not None:
                _removeScheduledJob(scheduler)
            return
        now = time.time()
        if next_due <= now:
            run_at = now
        else:
            run_at = min(max(float(next_due), now + 0.05), now + MAX_SCHEDULE_DELAY)
        run_date = datetime.fromtimestamp(run_at, tz=timezone.utc)
        if existing is not None and isinstance(existing.trigger, DateTrigger) and existing.next_run_time == run_date:
            return
        scheduler.add_job(
            dispatchDue,
            'date',
            run_date=run_date,
            id=SCHEDULER_JOB_ID,
            replace_existing=True,
            coalesce=True,
            max_instances=4,
            misfire_grace_time=None,
        )


def dispatchDue():
    from service.syncJob import jobService

    try:
        while True:
            rows = jobLinkMapper.due(int(time.time()))
            if not rows:
                break
            claimed = False
            for row in rows:
                if not jobLinkMapper.claim(row['id'], int(time.time())):
                    continue
                claimed = True
                try:
                    result = jobService.launchLinkedJob(row['target'])
                except Exception as exc:
                    jobLinkMapper.setResult(row['id'], 'failed', str(exc))
                else:
                    jobLinkMapper.setResult(row['id'], result)
            if not claimed:
                break
    finally:
        syncSchedule()


def startScheduler():
    # Picks up overdue or pending delayed deliveries after restart; stays idle when none exist.
    syncSchedule()
