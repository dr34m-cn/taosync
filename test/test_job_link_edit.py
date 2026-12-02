"""Integration coverage for job links and edits against an isolated SQLite database."""
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger

from common import sqlBase
from mapper import jobLinkMapper, jobMapper
from service.syncJob import jobClient, jobLinks, jobService
from test_builtin_engine_sync import EngineTestBase, write


class JobLinkEditTest(EngineTestBase):
    def setUp(self):
        super().setUp()
        self.scheduler = BackgroundScheduler()
        self.scheduler.start(paused=True)
        self.addCleanup(self.scheduler.shutdown)
        self.enterContext(mock.patch.object(jobClient, 'getScheduler', return_value=self.scheduler))

    def _scheduled(self):
        job = self._job()
        jobService.editJobClient(dict(jobMapper.getJobById(job), isCron=0, interval=180))
        return jobService.getJobClientById(job)

    def _check_failed_edit(self, old, edit, error):
        # A three-hour interval is already two minutes from its next delivery.
        due = datetime.now(timezone.utc) + timedelta(minutes=2)
        old.scheduledJob.modify(next_run_time=due)
        saved = jobMapper.getJobById(old.jobId)
        with self.assertRaises(error):
            jobService.editJobClient(dict(saved, **edit))
        current = jobService.getJobClientById(old.jobId)
        self.assertEqual(jobMapper.getJobById(old.jobId), saved)
        self.assertEqual(current.scheduledJob.next_run_time, due)
        self.assertEqual(current.scheduled.get_jobs(), [current.scheduledJob])
        self.assertFalse(current.runLock.locked())

    def test_invalid_cron_preserves_next_run(self):
        self._check_failed_edit(self._scheduled(), {'isCron': 1, 'minute': 'invalid'}, ValueError)

    def test_failed_database_edit_preserves_next_run(self):
        old = self._scheduled()
        sqlBase.execute_update("create trigger reject_edit before update on job begin "
                               "select raise(abort, 'edit rejected'); end")
        self._check_failed_edit(old, {'interval': 90}, sqlite3.IntegrityError)

    def test_log_pages_and_clear_preserve_other_rules_and_pending_deliveries(self):
        source, target, other = [self._job(dst=f'/D/{n}/') for n in range(3)]

        def link(dest):
            return jobLinks.create(dict(source=source, targets=[dest, dest], condition='success', minutes=5))

        first, second = link(target), link(other)
        for n in range(22):
            task = jobMapper.addJobTask(dict(jobId=source, runTime=n))
            self.assertTrue(jobLinkMapper.finishAndEnqueue(task, 2, None, n))
        # Leave the last pair pending; tied timestamps exercise the ID tie-breaker.
        rows = jobLinkMapper.due(320)
        self.assertEqual(len(rows), 42)
        for row in rows:
            self.assertTrue(jobLinkMapper.claim(row['id'], 320))
            jobLinkMapper.setResult(row['id'], 'executed')
        expected = [row['id'] for row in reversed(rows) if row['target'] == target]
        for page, ids in ((1, expected[:20]), (2, expected[20:]), (3, [])):
            history = jobLinks.history(first, page)
            self.assertEqual(history['count'], 21)
            self.assertEqual([row['id'] for row in history['rows']], ids)
        jobLinkMapper.clear(first)
        self.assertEqual(jobLinks.history(first, 1)['count'], 0)
        self.assertEqual(jobLinks.history(second, 1)['count'], 21)
        jobLinkMapper.clear()
        self.assertEqual(jobLinks.history(second, 1)['count'], 0)
        self.assertEqual(sorted(row['target'] for row in jobLinkMapper.due(321)), sorted([target, other]))

    def test_update_link_modifies_rule_preserves_history_and_validates_cycles(self):
        a, b, c = [self._job(dst=f'/U/{n}/') for n in range(3)]
        first = jobLinks.create(dict(source=a, targets=[b, c], condition='finished', minutes=5))

        # Enqueue a completed history row and a pending delivery for each target.
        task1 = jobMapper.addJobTask(dict(jobId=a, runTime=10))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(task1, 2, None, 10))
        for row in jobLinkMapper.due(400):
            self.assertTrue(jobLinkMapper.claim(row['id'], 400))
            jobLinkMapper.setResult(row['id'], 'executed')

        task2 = jobMapper.addJobTask(dict(jobId=a, runTime=500))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(task2, 2, None, 500))
        self.assertEqual(sorted(r['target'] for r in jobLinkMapper.due(900)), sorted([b, c]))

        # Remove target c and update condition/delay: completed history remains, pending c is dropped, pending b stays.
        self.assertEqual(
            jobLinks.update(dict(id=first, source=a, targets=[b], condition='success', minutes=12)),
            first,
        )
        rules = {r['id']: r for r in jobLinkMapper.overview()['rules']}
        self.assertEqual(rules[first], {'id': first, 'source': a, 'condition': 'success', 'minutes': 12, 'targets': [b]})
        self.assertEqual(jobLinks.history(first, 1)['count'], 2)
        self.assertEqual([r['target'] for r in jobLinkMapper.due(900)], [b])

        # Reversing a -> b to b -> a succeeds (own old edge excluded from cycle check) and clears pending dispatches.
        jobLinks.update(dict(id=first, source=b, targets=[a], condition='finished', minutes=0))
        self.assertEqual(jobLinkMapper.due(900), [])
        self.assertEqual(jobLinks.history(first, 1)['count'], 2)

        # Adding a -> c makes b -> a -> c; editing first to c -> a forms cycle a -> c -> a and must fail.
        second = jobLinks.create(dict(source=a, targets=[c], condition='finished', minutes=0))
        with self.assertRaises(ValueError):
            jobLinks.update(dict(id=first, source=c, targets=[a], condition='finished', minutes=0))
        with self.assertRaises(ValueError):
            jobLinks.update(dict(id=second, source=a, targets=[a], condition='finished', minutes=0))
        with self.assertRaises(ValueError):
            jobLinks.update(dict(id=999999, source=a, targets=[b], condition='finished', minutes=0))
        with self.assertRaises(ValueError):
            jobLinks.update(dict(id=True, source=a, targets=[b], condition='finished', minutes=0))

        # Rule remains unchanged after rejected cycle edit.
        rules_after = {r['id']: r for r in jobLinkMapper.overview()['rules']}
        self.assertEqual(rules_after[first]['source'], b)
        self.assertEqual(rules_after[first]['targets'], [a])

        # Replacing b -> a with c -> b leaves acyclic chain a -> c -> b and succeeds.
        jobLinks.update(dict(id=first, source=c, targets=[b], condition='finished', minutes=0))
        rules_final = {r['id']: r for r in jobLinkMapper.overview()['rules']}
        self.assertEqual(rules_final[first]['source'], c)
        self.assertEqual(rules_final[first]['targets'], [b])

    def test_event_driven_schedule_lifecycle_and_cancellation(self):
        a, b, c = [self._job(dst=f'/D/s{n}/', method=0) for n in range(3)]
        write(self.src, 'demo.txt', 'ok')

        # Idle startup leaves no polling job registered.
        jobLinks.startScheduler()
        self.assertIsNone(self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID))

        # Immediate link dispatches right away and leaves no scheduled job behind.
        immediate = jobLinks.create(dict(source=a, targets=[b], condition='success', minutes=0))
        self.assertEqual(self._run(a)[0], 2)
        self._wait(jobService.getJobClientById(b))
        self.assertEqual(jobLinkMapper.history(immediate, 1)['count'], 1)
        self.assertIsNone(self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID))

        # Delayed deliveries schedule a single DateTrigger at the earliest due timestamp.
        later = jobLinks.create(dict(source=a, targets=[c], condition='success', minutes=10))
        sooner = jobLinks.create(dict(source=b, targets=[c], condition='success', minutes=5))
        now = int(time.time())
        t1 = jobMapper.addJobTask(dict(jobId=a, runTime=now))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(t1, 2, None, now))
        jobLinks.dispatchDue()
        scheduled = self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID)
        self.assertIsNotNone(scheduled)
        self.assertIsInstance(scheduled.trigger, DateTrigger)
        self.assertIsNone(scheduled.misfire_grace_time)
        self.assertEqual(scheduled.next_run_time, datetime.fromtimestamp(now + 600, tz=timezone.utc))

        # Enqueueing an earlier delivery pulls the single wake-up forward.
        t2 = jobMapper.addJobTask(dict(jobId=b, runTime=now))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(t2, 2, None, now))
        jobLinks.dispatchDue()
        scheduled = self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID)
        self.assertEqual(scheduled.next_run_time, datetime.fromtimestamp(now + 300, tz=timezone.utc))

        # Updating the earlier rule so its pending delivery is dropped postpones back to the 10-minute delivery.
        jobLinks.update(dict(id=sooner, source=c, targets=[b], condition='success', minutes=5))
        scheduled = self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID)
        self.assertEqual(scheduled.next_run_time, datetime.fromtimestamp(now + 600, tz=timezone.utc))

        # Removing the remaining rule cancels the scheduled wake-up completely.
        jobLinks.remove(later)
        self.assertIsNone(self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID))

        # Deleting a job whose pending delayed delivery is scheduled also cancels the wake-up.
        huge = jobLinks.create(dict(source=a, targets=[c], condition='success', minutes=2147483647))
        t3 = jobMapper.addJobTask(dict(jobId=a, runTime=now))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(t3, 2, None, now))
        jobLinks.dispatchDue()
        scheduled = self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID)
        self.assertIsNotNone(scheduled)
        self.assertLessEqual(scheduled.next_run_time.timestamp(), time.time() + jobLinks.MAX_SCHEDULE_DELAY + 5)
        jobService.removeJobClient(c)
        self.assertIsNone(self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID))
        self.assertEqual(jobLinkMapper.history(huge, 1)['count'], 0)

    def test_start_scheduler_runs_overdue_and_delayed_deliveries_then_goes_idle(self):
        source, target, delayed_target = [self._job(dst=f'/D/l{n}/', method=0) for n in range(3)]
        write(self.src, 'live.txt', 'ok')
        overdue_link = jobLinks.create(dict(source=source, targets=[target], condition='finished', minutes=1))
        delayed_link = jobLinks.create(dict(source=source, targets=[delayed_target], condition='finished', minutes=1))

        # Seed one overdue delivery (from before restart) and one short future delivery (~1s from now).
        now = int(time.time())
        t1 = jobMapper.addJobTask(dict(jobId=source, runTime=now - 120))
        self.assertTrue(jobLinkMapper.finishAndEnqueue(t1, 2, None, now - 120))
        sqlBase.execute_update(
            'update job_dispatch set due=? where linkId=?',
            (now + 1, delayed_link),
        )

        self.scheduler.resume()
        jobLinks.startScheduler()

        deadline = time.time() + 10
        while time.time() < deadline:
            if (jobLinkMapper.history(overdue_link, 1)['count'] == 1
                    and jobLinkMapper.history(delayed_link, 1)['count'] == 1
                    and self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID) is None):
                break
            time.sleep(0.05)

        self._wait(jobService.getJobClientById(target))
        self._wait(jobService.getJobClientById(delayed_target))
        self.assertEqual(jobLinkMapper.history(overdue_link, 1)['rows'][0]['result'], 'executed')
        self.assertEqual(jobLinkMapper.history(delayed_link, 1)['rows'][0]['result'], 'executed')
        self.assertIsNone(self.scheduler.get_job(jobLinks.SCHEDULER_JOB_ID))
