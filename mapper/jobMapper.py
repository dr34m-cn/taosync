"""
@Author：dr34m
@Date  ：2024/7/9 17:18 
"""
import logging
import sqlite3
import time

from common import sqlBase
from common.fileRetryReason import FileRetryError, storedReason
from common.LNG import G
from common.snapshotEntry import SnapshotEntry

SOURCE_SNAPSHOT_FIELDS = (
    'alistId', 'srcPath', 'dstPath', 'method', 'exclude', 'minFileSize', 'maxFileSize'
)
_SQLITE_BATCH_SIZE = 2000


def sourceSnapshotIdentity(job):
    identity = {key: job.get(key) for key in SOURCE_SNAPSHOT_FIELDS}
    for key in ('alistId', 'method', 'minFileSize', 'maxFileSize'):
        value = identity[key]
        if value is not None:
            try:
                identity[key] = int(value)
            except (TypeError, ValueError):
                pass
    return identity


def getJobList(params=None):
    # 作业列表
    queryParams = dict(params) if params is not None else {}
    groupFilter = queryParams.pop('groupId', None)
    if groupFilter in (None, '', 'all'):
        sql = "select * from job order by createTime desc "
    elif groupFilter == 'ungrouped':
        sql = "select * from job where groupId is null order by createTime desc "
    else:
        queryParams['groupId'] = int(groupFilter)
        sql = "select * from job where groupId = :groupId order by createTime desc "
    return sqlBase.fetchall_to_page(sql, queryParams)


def getLatestJobTaskList(jobIds):
    """Return the newest task and item counters for each requested job."""
    jobIds = [int(jobId) for jobId in jobIds]
    if not jobIds:
        return []
    placeholders = ",".join("?" for _ in jobIds)
    query = f"""
        select
            task.id,
            task.jobId,
            task.status,
            task.errMsg,
            task.retryReason,
            task.runTime,
            task.taskNum,
            task.createTime,
            count(item.id) as itemAllNum,
            sum(case when item.status = 2 then 1 else 0 end) as itemSuccessNum,
            sum(case when item.status = 7 then 1 else 0 end) as itemFailNum,
            sum(case when item.status not in (0, 1, 2, 7) then 1 else 0 end) as itemOtherNum,
            count(case when item.status = 2 and item.isPath = 0 and item.type in (0, 2)
                       then 1 end) as successFileNum,
            coalesce(sum(case when item.status = 2 and item.isPath = 0 and item.type in (0, 2)
                              then item.fileSize end), 0) as successFileSize,
            coalesce(sum(case when item.status = 7 and item.isPath = 0
                              then item.fileSize end), 0) as failFileSize
        from job_task task
        left join job_task_item item on item.taskId = task.id
        where task.id in (
            select (select recent.id from job_task recent
                    where recent.jobId = job.id
                    order by recent.createTime desc, recent.id desc limit 1)
            from job where job.id in ({placeholders})
        )
        group by task.id
    """
    return sqlBase.fetchall_to_table(query, tuple(jobIds))


def getEnableJobList(groupFilter=None):
    """
    获取未禁用的作业列表
    :return:
    """
    if groupFilter in (None, '', 'all'):
        return sqlBase.fetchall_to_table("select * from job where enable=1")
    if groupFilter == 'ungrouped':
        return sqlBase.fetchall_to_table("select * from job where enable=1 and groupId is null")
    return sqlBase.fetchall_to_table("select * from job where enable=1 and groupId=?", (int(groupFilter),))


def getJobById(jobId):
    # 作业详情
    rst = sqlBase.fetchall_to_table("select * from job where id=?", (jobId,))
    if rst:
        return rst[0]
    else:
        raise Exception(G('job_not_found'))


def getJobByTaskId(taskId):
    """
    通过任务id获取作业详情
    :param taskId: 任务id
    :return:
    """
    rst = sqlBase.fetchall_to_table("select * from job where id in (select jobId from job_task where id = ?)",
                                    (taskId,))
    if rst:
        return rst[0]
    else:
        raise Exception(G('job_not_found'))


@sqlBase.connect_sql
def addJob(conn, job):
    # 新增作业
    params = {**job, 'groupId': job.get('groupId')}
    try:
        conn.execute("begin immediate")
        if params['groupId'] is not None and conn.execute(
            "select 1 from job_group where id=?", (params['groupId'],)
        ).fetchone() is None:
            raise ValueError(G('job_group_not_found'))
        cursor = conn.execute(
            "insert into job (enable, remark, srcPath, dstPath, alistId, useCacheT, "
            "scanIntervalT, useCacheS, scanIntervalS, method, sourceMode, interval"
            ",isCron, year, month, day, week, day_of_week, hour, minute, second, "
            "start_date, end_date, exclude, minFileSize, maxFileSize, groupId) "
            "VALUES (:enable, :remark, :srcPath, :dstPath, :alistId, :useCacheT, "
            ":scanIntervalT, :useCacheS, :scanIntervalS, :method, :sourceMode, :interval, "
            ":isCron, :year, :month, :day, :week, :day_of_week, :hour, :minute, :second, "
            ":start_date, :end_date, :exclude, :minFileSize, :maxFileSize, :groupId)",
            params,
        )
        lastId = cursor.lastrowid
        conn.commit()
        return lastId
    except sqlite3.IntegrityError as e:
        conn.rollback()
        logging.getLogger().exception(e)
        raise Exception(G('same_exists'))
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def updateJob(conn, job, clearSourceSnapshot=False):
    # 更新作业
    params = {**job, 'groupId': job.get('groupId')}
    try:
        conn.execute("begin immediate")
        if params['groupId'] is not None and conn.execute(
            "select 1 from job_group where id=?", (params['groupId'],)
        ).fetchone() is None:
            raise ValueError(G('job_group_not_found'))
        cursor = conn.execute(
            "update job set enable=:enable, remark=:remark, srcPath=:srcPath, dstPath=:dstPath, alistId=:alistId, "
            " useCacheT=:useCacheT, scanIntervalT=:scanIntervalT, useCacheS=:useCacheS, scanIntervalS=:scanIntervalS, "
            "method=:method, sourceMode=:sourceMode, interval=:interval, isCron=:isCron, year=:year, "
            "month=:month, day=:day, week=:week, day_of_week=:day_of_week, hour=:hour, minute=:minute, "
            "second=:second, start_date=:start_date, end_date=:end_date, exclude=:exclude, "
            "minFileSize=:minFileSize, maxFileSize=:maxFileSize, groupId=:groupId where id=:id",
            params,
        )
        if cursor.rowcount != 1:
            raise Exception(G('job_not_found'))
        if clearSourceSnapshot:
            conn.execute("delete from job_source_snapshot where jobId=?", (job['id'],))
            conn.execute("delete from job_source_snapshot_meta where jobId=?", (job['id'],))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def updateJobEnable(jobId, enable):
    # 更新作业执行状态
    sqlBase.execute_update("update job set enable = ? where id = ?", (enable, jobId))


@sqlBase.connect_sql
def deleteJob(conn, jobId):
    # 删除作业
    try:
        conn.execute("begin immediate")
        conn.execute("delete from job_source_snapshot where jobId=?", (jobId,))
        conn.execute("delete from job_source_snapshot_meta where jobId=?", (jobId,))
        conn.execute("delete from job_task_item where "
                     "taskId in (select id from job_task where jobId=?)", (jobId,))
        conn.execute("delete from job_task where jobId=?", (jobId,))
        conn.execute("delete from job where id=?", (jobId,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def getSourceSnapshot(conn, jobId):
    conn.execute("begin")
    metaRow = conn.execute(
        "select jobId, initialized, scanTime, entryCount, fullScanTime "
        "from job_source_snapshot_meta where jobId=?", (jobId,)).fetchone()
    meta = dict(zip(('jobId', 'initialized', 'scanTime', 'entryCount', 'fullScanTime'), metaRow)) if metaRow else {
        'jobId': int(jobId),
        'initialized': 0,
        'scanTime': None,
        'entryCount': 0,
        'fullScanTime': None,
    }
    cursor = conn.execute(
        "select path, isDir, size, fingerprint from job_source_snapshot "
        "where jobId=? order by path", (jobId,))
    entries = [
        SnapshotEntry(path, int(isDir), size, fingerprint)
        for path, isDir, size, fingerprint in cursor
    ]
    conn.commit()
    return {'meta': meta, 'entries': entries}


@sqlBase.connect_sql
def replaceSourceSnapshot(conn, jobId, entries, expectedIdentity=None, fullScan=True):
    scanTime = int(time.time())
    try:
        conn.execute("begin immediate")
        identityColumns = ', '.join(SOURCE_SNAPSHOT_FIELDS)
        jobRow = conn.execute(
            "select {} from job where id=?".format(identityColumns), (jobId,)
        ).fetchone()
        if jobRow is None:
            raise Exception(G('job_not_found'))
        if expectedIdentity is not None:
            currentIdentity = sourceSnapshotIdentity(
                dict(zip(SOURCE_SNAPSHOT_FIELDS, jobRow))
            )
            if currentIdentity != expectedIdentity:
                raise RuntimeError(G('job_changed_during_sync'))
        conn.execute("delete from job_source_snapshot where jobId=?", (jobId,))
        batch = []
        jobIdInt = int(jobId)
        insertSql = (
            "insert or replace into job_source_snapshot(jobId, path, isDir, size, fingerprint) "
            "values (?, ?, ?, ?, ?)"
        )
        for entry in entries:
            path = entry['path']
            if not isinstance(path, str):
                raise ValueError('snapshot path must be a string')
            isDir = 1 if entry.get('isDir', entry.get('is_dir', 0)) else 0
            fingerprint = entry.get('fingerprint')
            if fingerprint is not None:
                fingerprint = str(fingerprint)
            batch.append((
                jobIdInt,
                path,
                isDir,
                None if isDir else entry.get('size'),
                fingerprint,
            ))
            if len(batch) >= _SQLITE_BATCH_SIZE:
                conn.executemany(insertSql, batch)
                batch.clear()
        if batch:
            conn.executemany(insertSql, batch)
            batch.clear()
        entryCount = conn.execute(
            "select count(*) from job_source_snapshot where jobId=?", (jobIdInt,)
        ).fetchone()[0]
        # fullScanTime 只在完整比对（扫描了目标）后更新，增量运行保留原值
        conn.execute(
            "insert into job_source_snapshot_meta(jobId, initialized, scanTime, entryCount, fullScanTime) "
            "values (?, 1, ?, ?, ?) "
            "on conflict(jobId) do update set initialized=1, "
            "scanTime=excluded.scanTime, entryCount=excluded.entryCount, "
            "fullScanTime=coalesce(excluded.fullScanTime, job_source_snapshot_meta.fullScanTime)",
            (jobId, scanTime, entryCount, scanTime if fullScan else None),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        'jobId': int(jobId),
        'initialized': 1,
        'scanTime': scanTime,
        'entryCount': entryCount,
    }


@sqlBase.connect_sql
def checkpointSourceFile(conn, jobId, entry, expectedIdentity, directories=()):
    """Commit one delivered file without declaring a complete source scan."""
    try:
        conn.execute("begin immediate")
        columns = ', '.join(SOURCE_SNAPSHOT_FIELDS)
        row = conn.execute("select {} from job where id=?".format(columns), (jobId,)).fetchone()
        if row is None:
            raise Exception(G('job_not_found'))
        if sourceSnapshotIdentity(dict(zip(SOURCE_SNAPSHOT_FIELDS, row))) != expectedIdentity:
            raise RuntimeError(G('job_changed_during_sync'))
        exists = conn.execute(
            "select isDir from job_source_snapshot where jobId=? and path=?",
            (jobId, entry['path'])).fetchone()
        removed = 0
        if exists and exists[0]:
            prefix = entry['path'] + '/'
            removed = conn.execute(
                "delete from job_source_snapshot where jobId=? and substr(path, 1, ?)=?",
                (jobId, len(prefix), prefix)).rowcount
        conn.execute(
            "insert into job_source_snapshot(jobId, path, isDir, size, fingerprint) "
            "values (?, ?, 0, ?, ?) on conflict(jobId, path) do update set "
            "isDir=0, size=excluded.size, fingerprint=excluded.fingerprint",
            (jobId, entry['path'], entry['size'], entry.get('fingerprint')))
        added = (0 if exists else 1) - removed
        for directory in directories:
            cursor = conn.execute(
                "insert or ignore into job_source_snapshot(jobId, path, isDir, size) values (?, ?, 1, NULL)",
                (jobId, directory['path']))
            added += cursor.rowcount
            conn.execute(
                "update job_source_snapshot set isDir=1, size=NULL, fingerprint=? where jobId=? and path=?",
                (directory.get('fingerprint'), jobId, directory['path']))
        conn.execute(
            "insert into job_source_snapshot_meta(jobId, initialized, scanTime, entryCount) "
            "values (?, 0, ?, ?) on conflict(jobId) do update set "
            "scanTime=excluded.scanTime, entryCount=entryCount+?",
            (jobId, int(time.time()), added, added))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def clearSourceSnapshot(conn, jobId):
    try:
        conn.execute("begin immediate")
        conn.execute("delete from job_source_snapshot where jobId=?", (jobId,))
        conn.execute("delete from job_source_snapshot_meta where jobId=?", (jobId,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


@sqlBase.connect_sql
def clearSourceSnapshotsByEngine(conn, engineId):
    try:
        conn.execute("begin immediate")
        conn.execute(
            "delete from job_source_snapshot where jobId in "
            "(select id from job where alistId=?)", (engineId,)
        )
        conn.execute(
            "delete from job_source_snapshot_meta where jobId in "
            "(select id from job where alistId=?)", (engineId,)
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def updateJobTaskNumMany(taskNums):
    """
    批量更新任务的结果数量
    :param taskNums: [{
        'taskId': 1,
        'taskNum': ""
    }]
    :return:
    """
    sqlBase.execute_manny("update job_task set taskNum=:taskNum where id=:taskId", taskNums)


def getJobTaskList(req):
    # 获取任务列表
    return sqlBase.fetchall_to_page("select * from job_task where jobId=:id order by createTime desc ", req)


def getTaskFileStats(taskIds):
    """Aggregate only the completed runs on the requested history page."""
    if not taskIds:
        return []
    placeholders = ','.join('?' for _ in taskIds)
    return sqlBase.fetchall_to_table(f"""
        with files as (
            select taskId, fileSize, rapidUpload,
                   case when status = 7 then 'failed' when type = 0 then 'copy'
                        when type = 1 then 'delete' else 'move' end as operation
            from job_task_item
            where taskId in ({placeholders}) and isPath = 0 and status in (2, 7) and type in (0, 1, 2)
        )
        select taskId, operation, count(*) as num, coalesce(sum(fileSize), 0) as bytes
        from (
            select taskId, operation, fileSize from files
            union all
            select taskId, 'rapidUpload', fileSize from files where rapidUpload = 1 and operation in ('copy', 'move')
        )
        group by taskId, operation
    """, taskIds)


def getJobTaskCountByStatus(taskId, status):
    return sqlBase.fetch_first_val("select count(id) from job_task_item where status=? "
                                   "and taskId=?", (status, taskId))


def getJobTaskCountByOther(taskId):
    return sqlBase.fetch_first_val("select count(id) from job_task_item where "
                                   "status not in (0,1,2,7) and taskId=?", (taskId,))


def getJobTaskCountByAll(taskId):
    return sqlBase.fetch_first_val("select count(id) from job_task_item where taskId=?", (taskId,))


def getJobTaskStatusCounts(taskId):
    """Aggregate all status counts in one covering-index query instead of six table scans."""
    counts = {
        'waitNum': 0,
        'runningNum': 0,
        'successNum': 0,
        'failNum': 0,
        'otherNum': 0,
        'allNum': 0,
    }
    for status, total in sqlBase.fetchall(
        "select status, count(*) from job_task_item where taskId=? group by status",
        (taskId,),
    ):
        total = int(total or 0)
        counts['allNum'] += total
        if status == 0:
            counts['waitNum'] += total
        elif status == 1:
            counts['runningNum'] += total
        elif status == 2:
            counts['successNum'] += total
        elif status == 7:
            counts['failNum'] += total
        else:
            counts['otherNum'] += total
    return counts


def getJobTaskById(taskId):
    rst = sqlBase.fetchall_to_table("select * from job_task where id=?", (taskId,))
    if rst:
        return rst[0]
    else:
        raise Exception(G('task_not_found'))


def addJobTask(jobTask):
    return sqlBase.execute_insert("insert into job_task (jobId, runTime) "
                                  "VALUES (:jobId, :runTime)", jobTask)


def updateJobTaskStatus(taskId, status, errMsg=None):
    text, reason = storedReason(errMsg)
    sqlBase.execute_update("update job_task set status=?, errMsg=?, retryReason=? where id=?", (status, text, reason, taskId))


def updateJobTaskStatusByStatus():
    # 用于重启后，更新所有未完成的任务为中止
    sqlBase.execute_update("update job_task set status=4 where status in (0, 1)")


def updateJobTaskStatusByStatusAndJobId(jobId):
    # 用于任务禁用，更新所有未完成的任务为中止
    sqlBase.execute_update("update job_task set status=4 where status in (0, 1) and jobId=?", (jobId,))


@sqlBase.connect_sql
def deleteOrphanRows(conn):
    """清理所属作业/任务已不存在的记录（例如旧版本在作业运行中被删除时遗留）。"""
    try:
        conn.execute("begin immediate")
        removed = 0
        for sql in (
                "delete from job_task where not exists (select 1 from job where job.id = job_task.jobId)",
                "delete from job_task_item where not exists "
                "(select 1 from job_task where job_task.id = job_task_item.taskId)",
                "delete from job_source_snapshot where not exists "
                "(select 1 from job where job.id = job_source_snapshot.jobId)",
                "delete from job_source_snapshot_meta where not exists "
                "(select 1 from job where job.id = job_source_snapshot_meta.jobId)",
        ):
            removed += conn.execute(sql).rowcount
        conn.commit()
        return removed
    except Exception:
        conn.rollback()
        raise


def deleteJobTaskByTaskId(taskId):
    sqlBase.execute_update("delete from job_task_item where taskId=?", (taskId,))
    sqlBase.execute_update("delete from job_task where id=?", (taskId,))


def deleteJobTaskByRunTime(runTime):
    sqlBase.execute_update("delete from job_task_item where taskId in "
                           "(select id from job_task where runTime < ?)", (runTime,))
    sqlBase.execute_update("delete from job_task where runTime < ?", (runTime,))


@sqlBase.connect_sql
def addJobTaskItemMany(conn, jobTaskItemList):
    now = int(time.time())
    insertSql = (
        "insert into job_task_item (taskId, srcPath, dstPath, isPath, fileName, fileSize, type, alistTaskId, status, "
        "errMsg, retryReason, rapidUpload, createTime) "
        "VALUES (:taskId, :srcPath, :dstPath, :isPath, :fileName, :fileSize, :type, :alistTaskId, :status, :errMsg, "
        ":retryReason, :rapidUpload, :createTime)"
    )
    cursor = conn.cursor()
    try:
        batch = []
        for item in jobTaskItemList:
            text, reason = storedReason(item['errMsg'])
            batch.append({
                'rapidUpload': False,
                **item,
                'errMsg': text,
                'retryReason': reason,
                'createTime': item.get('createTime') or now,
            })
            if len(batch) >= _SQLITE_BATCH_SIZE:
                cursor.executemany(insertSql, batch)
                batch.clear()
        if batch:
            cursor.executemany(insertSql, batch)
            batch.clear()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()


def getJobTaskItemList(req):
    return sqlBase.fetchall_to_page("select * from job_task_item where taskId=:taskId "
                                    f"{'and status=:status ' if 'status' in req else ''}"
                                    f"{'and type=:type ' if 'type' in req else ''}"
                                    f"{'and rapidUpload=:rapidUpload ' if 'rapidUpload' in req else ''}"
                                    "order by createTime desc, id desc ", req)


def getFlushedTaskItemsByStatus(taskId, status, offset=None, limit=None):
    """Fetch persisted items for an active task filtered by live status bucket."""
    if status == -1:
        where = "taskId=? and status in (3, 4, 5, 6, 8, 9)"
        params = [taskId]
    else:
        where = "taskId=? and status=?"
        params = [taskId, status]
    sql = f"select * from job_task_item where {where} order by id asc"
    if limit is not None:
        sql += " limit ? offset ?"
        params.extend([int(limit), max(0, int(offset or 0))])
    return sqlBase.fetchall_to_table(sql, tuple(params))


@sqlBase.connect_sql
def claimFileRetries(conn, sourceId, jobId, itemId=None, retryId=None):
    """Claim eligible items and their shared run in one transaction."""
    with conn:
        conn.execute('begin immediate')
        cursor = conn.execute(
            "select i.*, coalesce(i.lastRetryStatus, r.status) as previousStatus "
            "from job_task_item i join job_task t on t.id=i.taskId "
            "left join job_task r on r.id=i.retryTaskId "
            "where t.id=? and t.jobId=? and t.status>1 and i.status=7 and i.isPath=0 "
            "and i.type in (0,1,2) and i.fileName != '' "
            + ("and i.id=? " if itemId is not None else "") + "order by i.id",
            (sourceId, jobId) if itemId is None else (sourceId, jobId, itemId))
        columns = [col[0] for col in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor]
        if not rows and itemId is not None:
            raise FileRetryError('file_retry_ineligible')
        items = [row for row in rows if row['previousStatus'] not in (0, 1, 2)
                 and (retryId is None or row['retryTaskId'] != retryId)]
        if not items:
            if itemId is not None:
                raise FileRetryError('file_retry_already_retried')
            return retryId, []
        if retryId is None:
            retryId = conn.execute('insert into job_task (jobId,runTime,status,fileRetry) values (?,?,1,1)',
                                   (jobId, int(time.time()))).lastrowid
        conn.executemany('update job_task_item set retryTaskId=?, lastRetryStatus=null, '
                         'lastRetryError=null, lastRetryReason=null where id=?',
                         [(retryId, row['id']) for row in items])
    return retryId, items


def saveFileRetryResult(retryId, itemId, status, error):
    text, reason = storedReason(error)
    sqlBase.execute_update('update job_task_item set lastRetryStatus=?, lastRetryError=?, '
                           'lastRetryReason=? where id=? and retryTaskId=?',
                           (status, text, reason, itemId, retryId))


def getFileRetryResults(taskIds):
    placeholders = ','.join('?' for _ in taskIds)
    return sqlBase.fetchall_to_table(
        'select t.id,t.jobId,t.status,coalesce(t.errMsg,i.errMsg) as errMsg, '
        'coalesce(t.retryReason,i.retryReason) as retryReason from job_task t '
        'left join job_task_item i on t.errMsg is null and t.retryReason is null and i.id=('
        'select id from job_task_item where taskId=t.id and status=7 order by id limit 1) '
        f'where t.id in ({placeholders})', tuple(taskIds))


def getUndoneJobTaskItemList(taskId):
    return sqlBase.fetchall_to_table("select * from job_task_item where taskId=? "
                                     "and status not in (2,4,7)", (taskId,))


def getUnSuccessJobTaskItemList(taskId):
    return sqlBase.fetchall_to_table("select * from job_task_item where taskId=? "
                                     "and status != 2", (taskId,))


def updateJobTaskItemStatusByIdMany(taskList):
    sqlBase.execute_manny("update job_task_item set status=:status, progress=:progress, errMsg=:errMsg "
                          "where id=:id", taskList)


def updateJobTaskItemByAlistTaskId(alistTaskId, status, progress):
    sqlBase.execute_update("update job_task_item set status=?, progress=? "
                           "where alistTaskId=?", (status, progress, alistTaskId))
