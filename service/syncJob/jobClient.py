"""
@Author：dr34m
@Date  ：2024/7/11 12:14 
"""
import itertools
import json
import logging
import posixpath
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict, defaultdict, deque
from collections.abc import ItemsView, Mapping

from apscheduler.executors.pool import ThreadPoolExecutor as SchedulerThreadPool
from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.background import BackgroundScheduler
from pathspec import PathSpec
from pathspec.patterns.gitwildmatch import GitWildMatchPattern

from common import sqlBase
from common.config import getConfig
from common.directoryCache import source_listing
from common.LNG import G
from common.fileRetryReason import FileRetryError, renderReason
from common.fileFingerprint import contentHashes, contentHashesDiffer
from common.snapshotEntry import SnapshotEntry as _SnapshotEntry
from service.storage.backupCipher import BackupNamespaceError
from service.storage.drivers.base import RAPID_UPLOAD, TransferCancelled
from service.storage.localAccess import LocalPathError
from service.storage.drivers.scanState import scanning_child
from mapper import jobMapper
from service.engine import engineService
from service.syncJob import taskService

# 同时提交到引擎的复制任务上限
MAX_ACTIVE_COPY = 5
# 等待队列上限：扫描领先过多时暂停扫描，避免大目录同步把全部待复制项堆积在内存中
MAX_WAITING_COPY = 4096
# 非移动模式下，已完成记录按批落库并释放内存，避免大作业长时间运行占满内存
FINISH_FLUSH_BATCH = 1000
# 移动模式完成核验时按目录复用的实时列表 LRU 上限
MAX_MOVE_FRESH_DIRS = 64
# 查询引擎任务状态时，允许的连续失败次数（网络抖动等），超过才判定失败
MAX_TASK_INFO_FAILURES = 5
# 中止或超时后，等待进行中的复制任务完成取消的最长秒数
ABORT_DRAIN_SECONDS = 60
_OTHER_STATUSES = frozenset((3, 4, 5, 6, 8, 9))
_STATUS_TO_BUCKET = {0: 'wait', 1: 'running', 2: 'success', 7: 'fail', -1: 'other'}
_MISSING = object()


class _DirectoryEntryItemsView(ItemsView):
    def __iter__(self):
        for name, detail in self._mapping.details.items():
            if detail is None:
                yield name, {}
            elif isinstance(detail, dict):
                yield name, ({} if detail['isDir'] else detail['size'])
            else:
                yield name, detail


class _DirectoryEntryView(Mapping):
    """Expose the legacy name-to-size listing over detailed metadata."""

    __slots__ = ('details',)

    def __init__(self, details):
        self.details = details

    def __getitem__(self, name):
        detail = self.details[name]
        if detail is None:
            return {}
        if not isinstance(detail, dict):
            return detail
        return {} if detail['isDir'] else detail['size']

    def __contains__(self, name):
        return name in self.details

    def __iter__(self):
        return iter(self.details)

    def __len__(self):
        return len(self.details)

    def get(self, name, default=None):
        detail = self.details.get(name, _MISSING)
        if detail is _MISSING:
            return default
        if detail is None:
            return {}
        if not isinstance(detail, dict):
            return detail
        return {} if detail['isDir'] else detail['size']

    def keys(self):
        return self.details.keys()

    def items(self):
        return _DirectoryEntryItemsView(self)


def _statusBucket(status):
    if status in (0, 1, 2, 7):
        return _STATUS_TO_BUCKET[status]
    if status in _OTHER_STATUSES:
        return 'other'
    return None


def _matchesLiveStatus(itemStatus, requestedStatus):
    if requestedStatus == -1:
        return itemStatus in _OTHER_STATUSES
    return itemStatus == requestedStatus


def _formatLiveRow(row):
    if isinstance(row.get('errMsg'), FileRetryError):
        return dict(row, errMsg=str(row['errMsg']))
    return row

_scheduler = None
_schedulerLock = threading.Lock()


def failure_reason(error):
    return error if isinstance(error, FileRetryError) else str(error)

_runGate = threading.Lock()
_runLocks = weakref.WeakSet()
_updating = False


def tryAcquireRun(lock):
    with _runGate:
        if _updating:
            return 'updating'
        if not lock.acquire(blocking=False):
            return 'busy'
        _runLocks.add(lock)
        return None


def acquireRun(lock):
    return tryAcquireRun(lock) is None


def beginProgramUpdate():
    global _updating
    with _runGate:
        if _updating or any(lock.locked() for lock in _runLocks):
            raise ValueError('update_busy')
        _updating = True


def cancelProgramUpdate():
    global _updating
    with _runGate:
        _updating = False


def hasRunningJobs():
    with _runGate:
        return any(lock.locked() for lock in _runLocks)


def getScheduler():
    """所有作业共用一个调度器，避免每个作业各自创建线程池。"""
    global _scheduler
    with _schedulerLock:
        if _scheduler is None:
            scheduler = BackgroundScheduler(executors={'default': SchedulerThreadPool(20)})
            scheduler.start()
            _scheduler = scheduler
        return _scheduler


def taskTimeoutSeconds():
    """任务执行超时时间（配置单位为小时），0 或无效值表示不限制。"""
    try:
        hours = float(getConfig()['server'].get('timeout') or 0)
    except (TypeError, ValueError, KeyError):
        hours = 0
    return max(0.0, hours * 3600)


def isFileSizeAllowed(fileSize, minFileSize=None, maxFileSize=None):
    if minFileSize is not None and fileSize < minFileSize:
        return False
    if maxFileSize is not None and fileSize > maxFileSize:
        return False
    return True


def normalizeVirtualPath(path):
    value = str(path).replace('\\', '/')
    # Virtual paths can resolve to case-insensitive Local/SMB backends. A
    # conservative case-fold prevents aliases from bypassing overlap checks.
    return posixpath.normpath('/' + value.lstrip('/')).casefold()


def virtualPathsOverlap(firstPath, secondPath):
    first = normalizeVirtualPath(firstPath)
    second = normalizeVirtualPath(secondPath)
    return (first == second
            or first.startswith(second.rstrip('/') + '/')
            or second.startswith(first.rstrip('/') + '/'))


def validateJobPaths(source, destinations, overlaps):
    if any(overlaps(source, target) for target in destinations):
        raise FileRetryError('source_target_overlap')
    if any(overlaps(a, b) for a, b in itertools.combinations(destinations, 2)):
        raise FileRetryError('destination_paths_overlap')


class _BreakFlagCancel:
    __slots__ = ('jobTask', 'event')

    def __init__(self, jobTask):
        self.jobTask = jobTask
        self.event = jobTask._cancelEvent()

    def is_set(self):
        return bool(self.jobTask.breakFlag) or self.event.is_set()

    def wait(self, timeout=None):
        if self.jobTask.breakFlag:
            return True
        return self.event.wait(timeout)


class CopyItem:
    __slots__ = (
        'jobTask', 'alistClient', 'taskId', 'srcPath', 'dstPath', 'fileName',
        'fileSize', 'copyType', 'alistTaskId', 'status', 'progress',
        'rapidUpload', 'errMsg', 'createTime', 'doingKey', 'canVerify',
        'copyLimiter', 'started',
    )

    def __init__(self, srcPath, dstPath, fileName, fileSize, method, jobTask, canVerify=False):
        self.jobTask = jobTask
        self.alistClient = self.jobTask.alistClient
        self.taskId = self.jobTask.taskId
        self.srcPath = srcPath
        self.dstPath = dstPath
        self.fileName = fileName
        self.fileSize = fileSize
        self.copyType = 0 if method < 2 else 2
        self.alistTaskId = None
        self.status = 0
        self.progress = 0.0
        self.rapidUpload = False
        self.errMsg = None
        self.createTime = int(time.time())
        self.doingKey = None
        # 已知目标处原本没有同大小文件：引擎报错时可通过检查目标确认是否实际送达
        self.canVerify = canVerify
        self.copyLimiter = None
        self.started = False

    def doByThread(self):
        submit = getattr(self.jobTask, '_submitCopyWorker', None)
        if callable(submit):
            submit(self.doIt)
            return
        doThread = threading.Thread(target=self.doIt)
        doThread.start()

    def doIt(self):
        try:
            with self.jobTask._stateLock():
                if self.doingKey is not None and self.doingKey not in self.jobTask.doing:
                    return
                self.started = True
            self._doIt()
        finally:
            with self.jobTask._stateLock():
                limiter = getattr(self, 'copyLimiter', None)
                self.copyLimiter = None
            if limiter is not None:
                limiter.release()
                self.jobTask._wake()

    def _canDirectTaoSyncCopy(self):
        client = self.alistClient
        if not isinstance(client, engineService.TaoSyncClient):
            return False
        defaults = getattr(engineService.TaoSyncClient, '_DEFAULT_ASYNC_COPY_METHODS', None)
        if not defaults:
            return False
        clientType = type(client)
        for name, expected in defaults.items():
            if name in client.__dict__ or getattr(clientType, name, None) is not expected:
                return False
        return True

    def _doDirectTaoSyncCopy(self):
        def onProgress(value):
            if value >= 1:
                return
            self.progress = round(max(0.0, min(1.0, float(value))) * 100, 2)

        try:
            result = self.alistClient.copyFileDirect(
                self.srcPath, self.dstPath, self.fileName,
                progress=onProgress,
                cancel=_BreakFlagCancel(self.jobTask),
            )
        except TransferCancelled:
            self.status = 4
            self.errMsg = 'transfer cancelled'
        except (LocalPathError, BackupNamespaceError) as exc:
            self.status = 7
            self.errMsg = LocalPathError(*exc.args)
        except Exception as exc:
            self.status = 7
            self.errMsg = failure_reason(exc) or None
        else:
            self.rapidUpload = result == RAPID_UPLOAD
            self.progress = 100.0
            self.status = 2
            return
        if self.status == 7 and self.canVerify and not self.jobTask.breakFlag and not isinstance(self.errMsg, LocalPathError):
            self.verifyDelivered()

    def _doIt(self):
        if self.jobTask.breakFlag:
            self.status = 4
        elif self._canDirectTaoSyncCopy():
            self.status = 1
            self._doDirectTaoSyncCopy()
        else:
            try:
                self.alistTaskId = self.alistClient.copyFile(self.srcPath, self.dstPath, self.fileName)
            except Exception as e:
                self.errMsg = failure_reason(e)
                self.status = 7
            else:
                if self.status == 4:
                    pass
                elif self.alistTaskId is None:
                    self.status = 2
                elif self.status != 4:
                    self.checkAndGetStatus()
                    if self.status == 7 and self.canVerify and not self.jobTask.breakFlag and not isinstance(self.errMsg, LocalPathError):
                        self.verifyDelivered()
        self.endIt()

    def verifyDelivered(self):
        """引擎报告失败但文件可能已送达（如 OpenList 天翼云盘上传后解析时间出错，#240）。"""
        try:
            _entries, details = self.jobTask.readDirectory(self.dstPath, 0, self.jobTask.job['scanIntervalT'])
        except Exception:
            return
        detail = details.get(self.fileName)
        root = self.jobTask.normalizeRoot(self.jobTask.job['srcPath'])
        relative = (self.srcPath + self.fileName)[len(root):]
        source = self.jobTask.sourceSnapshot.get(relative, {})
        if (detail is not None and not detail.get('isDir') and detail.get('size') == self.fileSize
                and not contentHashesDiffer(source, detail)):
            logging.getLogger().warning(G('copy_verified_after_engine_error').format(self.errMsg))
            self.errMsg = G('copy_verified_after_engine_error').format(self.errMsg)
            self.status = 2

    def checkAndGetStatus(self):
        """
        不断检查状态并更新
        :return:
        """
        failures = 0
        while True:
            if self.jobTask.breakFlag:
                self.status = 4
                if self.alistTaskId is not None:
                    try:
                        try:
                            info = self.alistClient.taskInfo(self.alistTaskId)
                        except Exception:
                            info = None
                        if not isinstance(info, dict) or info.get('state') not in (2, 4, 7):
                            self.alistClient.copyTaskCancel(self.alistTaskId)
                            if isinstance(self.alistClient, engineService.TaoSyncClient):
                                # Keep the engine slot until its transfer has stopped.
                                while True:
                                    self.alistClient.waitTask(self.alistTaskId, 0.5)
                                    info = self.alistClient.taskInfo(self.alistTaskId)
                                    if info.get('state') in (2, 4, 7):
                                        break
                        if isinstance(info, dict) and info.get('state') in (2, 4, 7):
                            self._applyTaskInfo(info)
                        self.alistClient.copyTaskDelete(self.alistTaskId)
                    except Exception as e:
                        self.status = 7
                        self.errMsg = failure_reason(e)
                break
            cuTime = time.time()
            self.waitForChange(0.61 if cuTime - self.jobTask.lastWatching < 3 else 2.93)
            try:
                taskInfo = self.alistClient.taskInfo(self.alistTaskId)
                failures = 0
            except Exception as e:
                logger = logging.getLogger()
                eMsg = str(e)
                failures += 1
                missing = '404' in eMsg
                if not missing and failures < MAX_TASK_INFO_FAILURES:
                    # 网络抖动等临时错误：引擎侧任务仍可能在运行，稍后重试
                    logger.warning(G('task_info_retry').format(failures, MAX_TASK_INFO_FAILURES, eMsg))
                    continue
                logger.exception(e)
                self._applyTaskInfo({
                    'state': 7,
                    'progress': None,
                    'error': G('task_may_delete') if missing else eMsg,
                })
                if not missing:
                    # 放弃跟踪前先取消仍在引擎后台运行的任务，避免 OpenList 等外部引擎残留孤儿大任务持续占内存
                    self._cleanupEngineTask(cancelFirst=True)
                break
            if taskInfo['state'] == self.status and taskInfo['progress'] == self.progress:
                continue
            self._applyTaskInfo(taskInfo)
            # 删除结束的任务
            if taskInfo['state'] in [2, 4, 7]:
                self._cleanupEngineTask(cancelFirst=False)
                break

    def _cleanupEngineTask(self, cancelFirst=False):
        if self.alistTaskId is None:
            return
        logger = logging.getLogger()
        cancelFailed = False
        if cancelFirst:
            cancel = getattr(self.alistClient, 'copyTaskCancel', None)
            if callable(cancel):
                try:
                    cancel(self.alistTaskId)
                except Exception as exc:
                    if '404' in str(exc):
                        return
                    cancelFailed = True
                    logger.warning(G('task_cancel_before_delete_fail').format(self.alistTaskId, str(exc)))
        delete = getattr(self.alistClient, 'copyTaskDelete', None)
        if not callable(delete):
            return
        maxAttempts = 1 if cancelFailed else 2
        for attempt in range(maxAttempts):
            try:
                delete(self.alistTaskId)
                return
            except Exception as exc:
                if '404' in str(exc):
                    return
                if attempt + 1 < maxAttempts and not self.jobTask.breakFlag:
                    cancelEvent = getattr(self.jobTask, '_cancelEvent', None)
                    if callable(cancelEvent):
                        cancelEvent().wait(0.2)
                    else:
                        time.sleep(0.2)
                    continue
                logger.warning(G('task_delete_fail').format(self.alistTaskId, str(exc)))

    def _applyTaskInfo(self, info):
        self.rapidUpload = info['state'] == 2 and info.get('rapidUpload') is True
        self.status = info['state']
        self.progress = info.get('progress', self.progress)
        self.errMsg = info.get('error') or None
        if info.get('localError') and isinstance(self.alistClient, engineService.TaoSyncClient):
            self.errMsg = LocalPathError(*info['localError'])

    def waitForChange(self, interval):
        """等待下一次状态查询；支持完成通知的引擎（内置 TaoSync）在任务结束时立即返回。"""
        waiter = getattr(self.alistClient, 'waitTask', None)
        if callable(waiter) and self.alistTaskId is not None:
            try:
                waiter(self.alistTaskId, interval)
                return
            except Exception:
                pass
        time.sleep(interval)

    def endIt(self):
        # Move-mode source files are deleted by JobTask only after every target
        # copy has succeeded. Deleting here races when a job has multiple targets.
        self.jobTask.completeCopy(self)

    def toView(self, includeRapid=False):
        errMsg = str(self.errMsg) if isinstance(self.errMsg, FileRetryError) else self.errMsg
        row = {
            'srcPath': self.srcPath,
            'dstPath': self.dstPath,
            'isPath': 0,
            'fileName': self.fileName,
            'fileSize': self.fileSize,
            'status': self.status,
            'type': self.copyType,
            'progress': self.progress,
            'errMsg': errMsg,
            'createTime': self.createTime,
        }
        if includeRapid:
            row['rapidUpload'] = self.rapidUpload
        return row

    def toRecord(self, status=None, errMsg=None):
        status = self.status if status is None else status
        return {
            'taskId': self.taskId,
            'srcPath': self.srcPath,
            'dstPath': self.dstPath,
            'isPath': 0,
            'fileName': self.fileName,
            'fileSize': self.fileSize,
            'type': self.copyType,
            'alistTaskId': self.alistTaskId,
            'status': status,
            'rapidUpload': status == 2 and self.rapidUpload,
            'errMsg': self.errMsg if errMsg is None else errMsg,
            'createTime': self.createTime
        }


class JobTask:
    triggersLinks = True
    notify = True
    flushesFinishIncrementally = True

    def __init__(self, taskId, vm):
        """
        作业任务类
        :param taskId: 任务id
        :param vm: 作业上下文
        """
        self.taskId = taskId
        self.jobClient = vm
        self.job = self.jobClient.job
        self.alistClient = engineService.getClientById(self.job['alistId'])
        if isinstance(self.alistClient, engineService.TaoSyncClient):
            self.alistClient = self.alistClient.forSync()
        self.directoryCopyLimits = isinstance(self.alistClient, engineService.TaoSyncClient)
        self.copyLimiter = None if self.directoryCopyLimits else engineService.getCopyLimiter(self.job['alistId'])
        started = getattr(self.jobClient, 'runStartTime', None)
        self.createTime = started if isinstance(started, (int, float)) else time.time()
        # 保护 finish/doing/waiting：扫描线程、提交线程、复制线程与查询接口会同时访问
        self.stateLock = threading.RLock()
        # 已完成（包含成功或者失败）
        self.finish = []
        # 已经提交到alist的任务
        self.doing = {}
        # 等待提交到alist的任务
        self.waiting = deque()
        # 结果已入库，之后到达的回调不再记录
        self.finalized = False
        # 超过配置的任务超时时间而中止
        self.timedOut = False
        self.timeoutSeconds = taskTimeoutSeconds()
        # 上次查看详情的时间戳，低于3秒表示正在看，在看则快速检查状态，否则低速检查以节约开销
        self.lastWatching = 0.0
        # 队列序号，用作复制任务的doingKey
        self.queueNum = 0
        # sync全部任务加入队列标识
        self.scanFinish = False
        # 首个文件开始同步时间
        self.firstSync = None
        # 手动中止标识
        self.breakFlag = False
        # 内部异常导致的中止（如工作线程启动失败），区别于用户手动中止
        self.internalAbort = False
        # A complete source-tree view, keyed by normalized relative path.
        self.sourceSnapshot = {}
        self.sourceScanAttempted = False
        self.sourceScanFailed = False
        self.previousSourceSnapshot = None
        self.deliveredSourceFiles = {}
        self.sourceSnapshotIdentity = jobMapper.sourceSnapshotIdentity(self.job)
        self.currentTasks = {}
        self.syncThread = threading.Thread(target=self.sync)
        self.submitThread = threading.Thread(target=self.taskSubmit)

    def start(self):
        self.syncThread.start()
        try:
            self.submitThread.start()
        except Exception:
            self.breakFlag = True
            self._wake()
            raise

    def _flushedState(self):
        state = self.__dict__.get('_flushed')
        if state is None:
            state = {
                'count': 0,
                'allSuccess': True,
                'num': {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0},
                'size': {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0},
                'successSumSize': 0,
                'rapidUploadBytes': 0,
                'statsFiles': 0,
                'statsBytes': 0,
            }
            self.__dict__['_flushed'] = state
        return state

    @staticmethod
    def _accumulateRecord(state, item):
        status = item['status']
        size = item.get('fileSize')
        itemType = item.get('type')
        state['count'] += 1
        if status != 2:
            state['allSuccess'] = False
        bucket = _statusBucket(status)
        if bucket is not None:
            state['num'][bucket] += 1
            if size is not None and itemType != 1:
                state['size'][bucket] += size
        if status == 2:
            if size is not None:
                state['successSumSize'] += size
            if item.get('rapidUpload'):
                state['rapidUploadBytes'] += size or 0
            if item.get('isPath') == 0 and itemType in (0, 2):
                state['statsFiles'] += 1
                state['statsBytes'] += size or 0

    def _canFlushFinish(self):
        return (getattr(self, 'flushesFinishIncrementally', True)
                and self.job.get('method') != 2)

    def _flushFinishedBatch(self, force=False):
        if not self._canFlushFinish() or self._jobRemoved():
            return False
        with self._stateLock():
            if getattr(self, 'finalized', False):
                return False
            if not force and len(self.finish) < FINISH_FLUSH_BATCH:
                return False
            if not self.finish:
                return False
            batchSize = len(self.finish) if force else FINISH_FLUSH_BATCH
            batch = self.finish[:batchSize]
        jobMapper.addJobTaskItemMany(batch)
        with self._stateLock():
            del self.finish[:len(batch)]
            state = self._flushedState()
            for item in batch:
                self._accumulateRecord(state, item)
        return True

    def getCurrent(self):
        """
        总结并返回详情（高实时性，零全量拷贝/排序，避免大目录轮询造成内存暴涨）
        """
        self.lastWatching = time.time()
        with self._stateLock():
            flushed = self.__dict__.get('_flushed')
            if flushed is not None:
                num = dict(flushed['num'])
                size = dict(flushed['size'])
                rapidUploadBytes = flushed['rapidUploadBytes']
            else:
                num = {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0}
                size = {'wait': 0, 'running': 0, 'success': 0, 'fail': 0, 'other': 0}
                rapidUploadBytes = 0
            firstSync = self.firstSync
            doingTask = []
            for waitItem in self.waiting:
                bucket = _statusBucket(waitItem.status)
                if bucket is not None:
                    num[bucket] += 1
                    if waitItem.fileSize is not None and waitItem.copyType != 1:
                        size[bucket] += waitItem.fileSize
                if waitItem.status == 1:
                    doingTask.append(waitItem.toView())
            for doItem in self.doing.values():
                bucket = _statusBucket(doItem.status)
                if bucket is not None:
                    num[bucket] += 1
                    if doItem.fileSize is not None and doItem.copyType != 1:
                        size[bucket] += doItem.fileSize
                if doItem.status == 1:
                    doingTask.append(doItem.toView(includeRapid=True))
                elif doItem.status == 2 and doItem.rapidUpload:
                    rapidUploadBytes += doItem.fileSize or 0
            for item in self.finish:
                itemStatus = item['status']
                itemSize = item.get('fileSize')
                bucket = _statusBucket(itemStatus)
                if bucket is not None:
                    num[bucket] += 1
                    if itemSize is not None and item.get('type') != 1:
                        size[bucket] += itemSize
                if itemStatus == 1:
                    doingTask.append(_formatLiveRow(item))
                elif itemStatus == 2 and item.get('rapidUpload'):
                    rapidUploadBytes += itemSize or 0
        doingTask.sort(key=lambda x: x['createTime'])
        return {
            'scanFinish': self.scanFinish,
            'doingTask': doingTask,
            'createTime': int(self.createTime),
            'duration': max(0, int(self.lastWatching - self.createTime)),
            'firstSync': int(firstSync) if firstSync is not None else None,
            'syncDuration': max(0.0, self.lastWatching - firstSync) if firstSync is not None else 0.0,
            'rapidUploadBytes': rapidUploadBytes,
            'num': num,
            'size': size
        }

    def getCurrentByStatus(self, status, pageNum=None, pageSize=None):
        status = int(status)
        paginated = pageNum is not None and pageSize is not None
        if paginated:
            pageNum = max(1, int(pageNum))
            pageSize = max(1, int(pageSize))
            start = (pageNum - 1) * pageSize
        with self._stateLock():
            flushed = self.__dict__.get('_flushed')
            bucket = _statusBucket(status)
            flushedCount = flushed['num'][bucket] if (flushed is not None and bucket is not None) else 0
            if status == 0:
                extra = []
                for doItem in self.doing.values():
                    if _matchesLiveStatus(doItem.status, 0):
                        extra.append(doItem.toView(includeRapid=True))
                for item in self.finish:
                    if _matchesLiveStatus(item['status'], 0):
                        extra.append(_formatLiveRow(item))
                if not extra and flushedCount == 0:
                    total = len(self.waiting)
                    if paginated:
                        sliced = list(itertools.islice(self.waiting, start, start + pageSize))
                        return {
                            'dataList': [item.toView() for item in sliced],
                            'count': total,
                        }
                    rows = [item.toView() for item in self.waiting]
                    rows.sort(key=lambda x: x['createTime'])
                    return rows
                memRows = [item.toView() for item in self.waiting if _matchesLiveStatus(item.status, 0)]
                memRows.extend(extra)
            else:
                memRows = []
                if status == 1:
                    for waitItem in self.waiting:
                        if _matchesLiveStatus(waitItem.status, status):
                            memRows.append(waitItem.toView())
                for doItem in self.doing.values():
                    if _matchesLiveStatus(doItem.status, status):
                        memRows.append(doItem.toView(includeRapid=True))
                for item in self.finish:
                    if _matchesLiveStatus(item['status'], status):
                        memRows.append(_formatLiveRow(item))
        memRows.sort(key=lambda x: x['createTime'])
        total = flushedCount + len(memRows)
        if not paginated:
            if flushedCount > 0:
                dbRows = [renderReason(row) for row in jobMapper.getFlushedTaskItemsByStatus(
                    self.taskId, status, offset=0, limit=flushedCount)]
                return dbRows + memRows
            return memRows
        rows = []
        if flushedCount > 0 and start < flushedCount:
            dbLimit = min(pageSize, flushedCount - start)
            dbRows = jobMapper.getFlushedTaskItemsByStatus(
                self.taskId, status, offset=start, limit=dbLimit)
            rows.extend(renderReason(row) for row in dbRows)
        remaining = pageSize - len(rows)
        if remaining > 0:
            memStart = max(0, start - flushedCount)
            rows.extend(memRows[memStart:memStart + remaining])
        return {
            'dataList': rows,
            'count': total,
        }

    def _stateLock(self):
        lock = self.__dict__.get('stateLock')
        if lock is None:
            lock = self.__dict__.setdefault('stateLock', threading.RLock())
        return lock

    def _appendFinish(self, item):
        shouldWake = False
        with self._stateLock():
            if getattr(self, 'finalized', False):
                return False
            self.finish.append(item)
            count = len(self.finish)
            if (count >= FINISH_FLUSH_BATCH
                    and count % FINISH_FLUSH_BATCH == 0
                    and self._canFlushFinish()):
                shouldWake = True
        if shouldWake:
            self._wake()
        return True

    def completeCopy(self, copyItem):
        """复制线程结束回调：移出进行中队列并记录结果（已被中止流程接管的不重复记录）。"""
        shouldCheckpoint = False
        limiter = None
        with self._stateLock():
            if self.doing.pop(copyItem.doingKey, None) is None:
                return
            if not getattr(self, 'finalized', False):
                self.finish.append(copyItem.toRecord())
                shouldCheckpoint = (
                    copyItem.status == 2
                    and self.job.get('sourceMode') == 1
                    and not self._jobRemoved()
                )
                if shouldCheckpoint:
                    self.__dict__['_pendingCheckpoints'] = self.__dict__.get('_pendingCheckpoints', 0) + 1
                    limiter = getattr(copyItem, 'copyLimiter', None)
                    copyItem.copyLimiter = None
        if limiter is not None:
            limiter.release()
        self._wake()
        if shouldCheckpoint:
            try:
                self.checkpointSourceFile(copyItem.srcPath, copyItem.dstPath, copyItem.fileName)
            finally:
                with self._stateLock():
                    self.__dict__['_pendingCheckpoints'] = max(
                        0, self.__dict__.get('_pendingCheckpoints', 1) - 1
                    )
                self._wake()

    def checkpointSourceFile(self, srcPath, dstPath, fileName):
        """Advance a file only after every configured destination has it."""
        if self.job.get('sourceMode') != 1 or self._jobRemoved():
            return
        root = self.normalizeRoot(self.job['srcPath'])
        relativePath = (srcPath + fileName)[len(root):]
        entry = self.sourceSnapshot.get(relativePath)
        if entry is None or entry['isDir']:
            return
        normalizedDst = self.normalizeRoot(dstPath)
        expected = {self.entryLocation(dst, relativePath)[0] for dst in self.job['dstPath'].split(':')}
        with self._stateLock():
            if getattr(self, 'finalized', False):
                return
            delivered = self.__dict__.setdefault('deliveredSourceFiles', {}).setdefault(relativePath, set())
            delivered.add(normalizedDst)
            if delivered != expected:
                return
            directories = []
            checkpointedDirs = self.__dict__.setdefault('_checkpointedDirs', set())
            parent = posixpath.dirname(relativePath)
            while parent:
                directory = self.sourceSnapshot.get(parent)
                if directory and directory['isDir']:
                    dirKey = (directory['path'], directory.get('fingerprint'))
                    if dirKey not in checkpointedDirs:
                        directories.append(directory)
                parent = posixpath.dirname(parent)
            self.__dict__['_pendingCheckpoints'] = self.__dict__.get('_pendingCheckpoints', 0) + 1
        try:
            jobMapper.checkpointSourceFile(
                self.job['id'], entry, self.sourceSnapshotIdentity, directories=directories)
        except Exception as exc:
            logging.getLogger().exception(exc)
            self.copyHook(srcPath, dstPath, fileName, entry['size'], status=7, errMsg=failure_reason(exc))
        else:
            with self._stateLock():
                if directories:
                    checkpointedDirs = self.__dict__.setdefault('_checkpointedDirs', set())
                    for directory in directories:
                        checkpointedDirs.add((directory['path'], directory.get('fingerprint')))
                if self.__dict__.get('deliveredSourceFiles', {}).get(relativePath) == expected:
                    self.deliveredSourceFiles.pop(relativePath, None)
        finally:
            with self._stateLock():
                self.__dict__['_pendingCheckpoints'] = max(
                    0, self.__dict__.get('_pendingCheckpoints', 1) - 1
                )
            self._wake()

    def checkTimeout(self):
        timeout = self.timeoutSeconds = taskTimeoutSeconds()
        if (timeout and not getattr(self, 'timedOut', False) and not self.breakFlag
                and time.time() - self.createTime >= timeout):
            self.timedOut = True
            self.breakFlag = True
            wake = getattr(self, '_wake', None)
            if callable(wake):
                wake()
            logging.getLogger().warning(G('task_timeout_abort').format(self.taskId, round(timeout / 3600, 2)))
        return getattr(self, 'timedOut', False)

    def _submitReady(self):
        """在锁内把等待队列中的任务移到进行中队列，返回需要启动的复制项。"""
        started = []
        popped = False
        with self._stateLock():
            if (self.scanFinish and not self.doing and not self.waiting
                    and not getattr(self, '_pendingCheckpoints', 0)):
                return None
            directoryLimits = getattr(self, 'directoryCopyLimits', False)
            engineLimiter = getattr(self, 'copyLimiter', None)
            limit = engineLimiter.limit if engineLimiter is not None else MAX_ACTIVE_COPY
            fullMounts = set()
            # Inspect each queued item once, so a full destination does not
            # block copies to another directory later in the same queue.
            remaining = len(self.waiting)
            while remaining and self.waiting and not self.breakFlag:
                if not directoryLimits and len(self.doing) >= limit:
                    break
                remaining -= 1
                copyItem = self.waiting.popleft()
                limiter = engineLimiter
                mountId = None
                if directoryLimits:
                    try:
                        mount, _ = self.alistClient.resolve(copyItem.dstPath)
                        mountId = mount['id']
                    except Exception as exc:
                        popped = True
                        self.finish.append(copyItem.toRecord(status=7, errMsg=failure_reason(exc)))
                        continue
                    if mountId in fullMounts:
                        self.waiting.append(copyItem)
                        continue
                    limiter = engineService.getMountCopyLimiter(mountId)
                if limiter is not None and not limiter.tryAcquire():
                    self.waiting.append(copyItem)
                    if not directoryLimits:
                        break
                    fullMounts.add(mountId)
                    continue
                popped = True
                if self.firstSync is None:
                    self.firstSync = time.time()
                self.queueNum += 1
                copyItem.copyLimiter = limiter
                copyItem.doingKey = self.queueNum
                self.doing[self.queueNum] = copyItem
                started.append(copyItem)
        if popped:
            self._spaceEvent().set()
        return started

    def _drainAfterBreak(self):
        """中止/超时后，在有限时间内等待扫描线程与进行中的复制完成取消。"""
        with self._stateLock():
            while self.waiting:
                item = self.waiting.popleft()
                self.finish.append(item.toRecord(status=4, errMsg=G('copy_interrupted')))
        self._spaceEvent().set()
        deadline = time.time() + ABORT_DRAIN_SECONDS
        syncThread = getattr(self, 'syncThread', None)
        if syncThread is not None and syncThread.is_alive():
            syncThread.join(max(0.0, deadline - time.time()))
        while time.time() < deadline:
            with self._stateLock():
                if not self.doing and not getattr(self, '_pendingCheckpoints', 0):
                    return
            time.sleep(0.5)
        with self._stateLock():
            leftovers = list(self.doing.values())
            self.doing.clear()
            for copyItem in leftovers:
                self.finish.append(copyItem.toRecord(status=7, errMsg=G('copy_interrupted')))

    def runTransfers(self):
        nextFlushRetryAt = 0.0
        while not self.checkTimeout() and not self.breakFlag:
            started = self._submitReady()
            if started is None:
                break
            for index, copyItem in enumerate(started):
                try:
                    copyItem.doByThread()
                except Exception as exc:
                    logging.getLogger().exception(exc)
                    self._failUnstartedCopies(started[index:], exc)
                    break
            if self.breakFlag:
                break
            moreFlush = False
            if time.monotonic() >= nextFlushRetryAt:
                try:
                    if self._flushFinishedBatch():
                        with self._stateLock():
                            moreFlush = len(self.finish) >= FINISH_FLUSH_BATCH
                except Exception as exc:
                    nextFlushRetryAt = time.monotonic() + 30.0
                    logging.getLogger().exception(exc)
            if not moreFlush:
                self._waitWake(0.5)
        if self.breakFlag:
            self._drainAfterBreak()

    def _failUnstartedCopies(self, copyItems, error):
        """Record items whose worker could not start and return their permits."""
        errMsg = failure_reason(error)
        limiters = []
        with self._stateLock():
            wasAborted = self.breakFlag
            for copyItem in copyItems:
                if copyItem.doingKey not in self.doing or getattr(copyItem, 'started', False):
                    continue
                self.doing.pop(copyItem.doingKey)
                limiter = copyItem.copyLimiter
                copyItem.copyLimiter = None
                if limiter is not None:
                    limiters.append(limiter)
                self.finish.append(copyItem.toRecord(status=7, errMsg=errMsg))
            if not wasAborted:
                if getattr(self, 'fatalError', None) is None:
                    self.fatalError = errMsg
                self.internalAbort = True
            self.breakFlag = True
        for limiter in limiters:
            limiter.release()
        self._wake()

    def _copyWorkerLimit(self):
        if getattr(self, 'directoryCopyLimits', False):
            mounts = getattr(getattr(self, 'alistClient', None), 'mounts', None)
            if isinstance(mounts, dict) and mounts:
                limiters = getattr(engineService, 'copyLimiters', {})
                total = 0
                for m in mounts.values():
                    limiter = limiters.get(('mount', m.get('id'))) if isinstance(m, dict) else None
                    limit = getattr(limiter, 'limit', None)
                    if limit is None and isinstance(m, dict):
                        limit = m.get('copyConcurrency')
                    total += max(1, int(limit or MAX_ACTIVE_COPY))
                return max(MAX_ACTIVE_COPY, min(total, 128))
            return 32
        limiter = getattr(self, 'copyLimiter', None)
        if limiter is not None:
            return max(MAX_ACTIVE_COPY, min(int(getattr(limiter, 'limit', MAX_ACTIVE_COPY)), 128))
        return MAX_ACTIVE_COPY

    def _submitCopyWorker(self, fn):
        retired = None
        with self._stateLock():
            executor = self.__dict__.get('_copyExecutor')
            currentLimit = self.__dict__.get('_copyExecutorLimit', 0)
            if executor is None or len(self.doing) > currentLimit:
                desired = self._copyWorkerLimit()
                if executor is None or desired > currentLimit:
                    if executor is not None:
                        retired = executor
                        self.__dict__.setdefault('_retiredCopyExecutors', []).append(executor)
                    executor = ThreadPoolExecutor(
                        max_workers=desired,
                        thread_name_prefix='taosync-copy',
                    )
                    self.__dict__['_copyExecutor'] = executor
                    self.__dict__['_copyExecutorLimit'] = desired
        if retired is not None:
            retired.shutdown(wait=False)
        executor.submit(fn)

    def taskSubmit(self):
        """
        队列检验与提交
        :return:
        """
        try:
            with sqlBase.connection_scope():
                try:
                    self.runTransfers()
                    if self._jobRemoved():
                        return
                    if self.job.get('method') == 2 and not self.breakFlag and self.sourceScanAttempted:
                        # 逐个文件判断：所有目标都已验证送达的文件才删除源文件，失败的文件不再阻塞其他文件
                        self.finalizeMove()
                    self.commitSourceSnapshot()
                    with self._stateLock():
                        self.finalized = True
                        finishItems = list(self.finish)
                    if finishItems:
                        jobMapper.addJobTaskItemMany(finishItems)
                    try:
                        self.updateTaskStatus()
                    except Exception as e:
                        if not self._jobRemoved():
                            logging.getLogger().exception(e)
                finally:
                    if self._jobRemoved():
                        # 作业在运行中被删除：清理本任务可能在删除之后写入的记录
                        try:
                            jobMapper.deleteJobTaskByTaskId(self.taskId)
                        except Exception as e:
                            logging.getLogger().exception(e)
        finally:
            self._releaseRunMemory()
            self.jobClient.finishRun(self)

    def _releaseRunMemory(self):
        """Break thread/item reference cycles so JobTask is freed immediately once finishRun drops it."""
        with self._stateLock():
            self.waiting.clear()
            self.doing.clear()
            if hasattr(self, 'currentTasks'):
                self.currentTasks = {}
            executor = self.__dict__.pop('_copyExecutor', None)
            self.__dict__.pop('_copyExecutorLimit', None)
            retired = self.__dict__.pop('_retiredCopyExecutors', None) or []
        wait = not getattr(self, 'breakFlag', False)
        if executor is not None:
            executor.shutdown(wait=wait)
        for oldExecutor in retired:
            oldExecutor.shutdown(wait=wait)
        self.previousSourceSnapshot = None
        if hasattr(self, 'deliveredSourceFiles'):
            self.deliveredSourceFiles.clear()
        checkpointedDirs = self.__dict__.pop('_checkpointedDirs', None)
        if checkpointedDirs is not None:
            checkpointedDirs.clear()
        self.syncThread = None
        self.submitThread = None

    def _jobRemoved(self):
        return getattr(getattr(self, 'jobClient', None), 'removed', False) is True

    def _wakeEvent(self):
        event = self.__dict__.get('wakeEvent')
        if event is None:
            event = self.__dict__.setdefault('wakeEvent', threading.Event())
        return event

    def _spaceEvent(self):
        event = self.__dict__.get('spaceEvent')
        if event is None:
            event = self.__dict__.setdefault('spaceEvent', threading.Event())
        return event

    def _cancelEvent(self):
        event = self.__dict__.get('cancelEvent')
        if event is None:
            event = self.__dict__.setdefault('cancelEvent', threading.Event())
        if self.breakFlag:
            event.set()
        return event

    def _wake(self):
        if self.breakFlag:
            cancel = self.__dict__.get('cancelEvent')
            if cancel is not None:
                cancel.set()
        self._wakeEvent().set()
        self._spaceEvent().set()

    def _waitWake(self, timeout):
        event = self._wakeEvent()
        event.wait(timeout)
        event.clear()

    def _allOperationsSuccessful(self):
        flushed = self.__dict__.get('_flushed')
        flushedOk = True if flushed is None else flushed['allSuccess']
        return (not self.breakFlag
                and self.sourceScanAttempted
                and not self.sourceScanFailed
                and flushedOk
                and all(item['status'] == 2 for item in self.finish))

    @staticmethod
    def normalizeRoot(path):
        path = str(path)
        return path if path.endswith('/') else path + '/'

    @staticmethod
    def entryLocation(rootPath, relativePath):
        rootPath = JobTask.normalizeRoot(rootPath)
        if '/' not in relativePath:
            return rootPath, relativePath
        parent, name = relativePath.rsplit('/', 1)
        return rootPath + parent + '/', name

    def finalizeMove(self, finishItems=None):
        """Delete each source file once every target holds a verified copy.

        Files are decided one by one: a file that failed for any target keeps
        its source, but no longer blocks other files that were fully delivered.
        """
        movedPaths = set()
        freshDirs = OrderedDict()
        destinationRoots = {
            self.normalizeRoot(item) for item in self.job['dstPath'].split(':')
        }
        itemsSource = self.finish if finishItems is None else finishItems
        moveIndex = defaultdict(list)
        for item in itemsSource:
            if item['type'] == 2:
                moveIndex[(item['srcPath'], item['fileName'])].append(item)
        for entry in sorted(self.sourceSnapshot.values(), key=lambda item: item['path']):
            if self.breakFlag or entry['isDir'] or not self.fileSizeAllowed(entry['size']):
                continue
            srcPath, fileName = self.entryLocation(self.job['srcPath'], entry['path'])
            matching = moveIndex.pop((srcPath, fileName), ())
            if any(item['status'] != 2 for item in matching):
                # At least one target failed: the failed item already explains why; keep the source.
                continue
            expectedDestinations = {
                self.entryLocation(root, entry['path'])[0]
                for root in destinationRoots
            }
            deliveredDestinations = {
                self.normalizeRoot(item['dstPath'])
                for item in matching if item.get('dstPath')
            }
            if (len(matching) != len(deliveredDestinations)
                    or deliveredDestinations != expectedDestinations):
                self.markMoveDeleteFailure(
                    matching, srcPath, fileName, entry['size'], G('move_delivery_incomplete')
                )
                continue
            verifyError = self.verifyTargetCopies(
                sorted(expectedDestinations), fileName, entry, freshDirs=freshDirs
            )
            if verifyError is not None:
                self.markMoveDeleteFailure(matching, srcPath, fileName, entry['size'], verifyError)
                continue
            try:
                freshEntry = self.freshFileDetail(srcPath, fileName, freshDirs=freshDirs)
                freshSize = None if freshEntry is None else freshEntry.get('size')
            except Exception as e:
                self.markMoveDeleteFailure(matching, srcPath, fileName, entry['size'], failure_reason(e))
                continue
            if freshEntry is not None and (
                    freshEntry.get('isDir') or freshSize != entry['size']):
                self.markMoveDeleteFailure(
                    matching, srcPath, fileName, entry['size'], G('source_changed_during_move')
                )
                continue
            if freshEntry is None:
                movedPaths.add(entry['path'])
                if not matching:
                    self.copyHook(srcPath, None, fileName, entry['size'], status=2, copyType=2)
                continue
            expectedFingerprint = entry.get('fingerprint')
            if expectedFingerprint is None:
                self.markMoveDeleteFailure(
                    matching, srcPath, fileName, entry['size'], G('source_version_unavailable')
                )
                continue
            if freshEntry.get('fingerprint') != expectedFingerprint:
                self.markMoveDeleteFailure(
                    matching, srcPath, fileName, entry['size'], G('source_changed_during_move')
                )
                continue
            try:
                self.alistClient.deleteFile(srcPath, [fileName], 0)
            except Exception as e:
                errMsg = e if isinstance(e, FileRetryError) else G('copy_success_but_delete_fail').format(str(e))
                self.markMoveDeleteFailure(matching, srcPath, fileName, entry['size'], errMsg)
            else:
                movedPaths.add(entry['path'])
                if not matching:
                    self.copyHook(srcPath, None, fileName, entry['size'], status=2, copyType=2)
        self.removeMovedDirectories(movedPaths)

    def _usesDirectoryFreshDetail(self, directory):
        if not callable(getattr(self.alistClient, 'fileDetail', None)):
            return True
        if isinstance(self.alistClient, engineService.TaoSyncClient):
            try:
                mount, _ = self.alistClient.resolve(directory)
            except Exception:
                return False
            return mount.get('driverType') == 'aliyun'
        return False

    def freshFileDetail(self, directory, fileName, freshDirs=None):
        directory = self.normalizeRoot(directory)
        if freshDirs is not None and self._usesDirectoryFreshDetail(directory):
            if directory not in freshDirs:
                freshDirs[directory] = self.readDirectory(directory, 0, 0)[1]
                if isinstance(freshDirs, OrderedDict):
                    while len(freshDirs) > MAX_MOVE_FRESH_DIRS:
                        freshDirs.popitem(last=False)
            elif isinstance(freshDirs, OrderedDict):
                freshDirs.move_to_end(directory)
            return freshDirs[directory].get(fileName)
        single = getattr(self.alistClient, 'fileDetail', None)
        if callable(single):
            return single(directory, fileName)
        return self.readDirectory(directory, 0, 0)[1].get(fileName)

    def verifyTargetCopies(self, destinations, fileName, source, freshDirs=None):
        """Verify current size and any common whole-content hash supplied by the engines."""
        size = source['size']
        for dstDir in destinations:
            try:
                detail = self.freshFileDetail(dstDir, fileName, freshDirs=freshDirs)
            except Exception as e:
                return e if isinstance(e, FileRetryError) else G('move_target_verify_failed').format(dstDir + fileName, str(e))
            if detail is None or detail.get('isDir') or detail.get('size') != size:
                found = '-' if detail is None else ('dir' if detail.get('isDir') else detail.get('size'))
                return G('move_target_verify_failed').format(
                    dstDir + fileName, G('move_target_size_mismatch').format(size, found))
            if contentHashesDiffer(source, detail):
                return FileRetryError('move_target_hash_mismatch', dstDir + fileName)
        return None

    def removeMovedDirectories(self, movedPaths):
        """Remove source subdirectories emptied by this run (#215).

        A directory is removed only when at least one file below it was moved
        in this run, nothing below it failed, and a fresh listing shows that it
        holds no files any more (only empty subdirectories). Size-filtered,
        excluded or failed files therefore keep their directories, and empty
        directories that never contained a moved file are left alone.
        """
        self.removedSourceDirectories = set()
        if self.breakFlag or not movedPaths:
            return
        root = self.normalizeRoot(self.job['srcPath'])
        blocked = set()
        for item in list(self.finish):
            if item['status'] == 2 or not item.get('srcPath') or not str(item['srcPath']).startswith(root):
                continue
            location = str(item['srcPath'])[len(root):].strip('/')
            if item.get('fileName') and not item.get('isPath'):
                location = '/'.join(part for part in (location, item['fileName']) if part)
            blocked.add(location)

        def isBlocked(path):
            return any(other == path or other.startswith(path + '/') for other in blocked)

        candidates = {}
        for path in movedPaths:
            parts = path.split('/')[:-1]
            for depth in range(1, len(parts) + 1):
                candidates['/'.join(parts[:depth])] = True
        for path in sorted(candidates, key=lambda item: (-item.count('/'), item)):
            if self.breakFlag:
                return
            if isBlocked(path) or any(path.startswith(done + '/') for done in self.removedSourceDirectories):
                continue
            parent, name = self.entryLocation(root, path)
            try:
                if not self._holdsOnlyEmptyDirectories(parent + name + '/'):
                    continue
                self.alistClient.deleteFile(parent, [name], 0)
            except Exception as e:
                self.copyHook(parent + name + '/', None, None, None, status=7,
                              errMsg=e if isinstance(e, FileRetryError) else G('move_remove_dir_fail').format(str(e)),
                              isPath=1, copyType=2)
                continue
            self.removedSourceDirectories.add(path)
            self.copyHook(parent + name + '/', None, None, None, status=2, isPath=1, copyType=2)

    def _holdsOnlyEmptyDirectories(self, directory, depth=0):
        if depth > 64:
            return False
        children, _ = self.readDirectory(directory, 0, 0)
        for child in children:
            if not child.endswith('/') or not self._holdsOnlyEmptyDirectories(directory + child, depth + 1):
                return False
        return True

    def markMoveDeleteFailure(self, matching, srcPath, fileName, fileSize, errMsg):
        if matching:
            for item in matching:
                item['status'] = 7
                item['rapidUpload'] = False
                item['errMsg'] = errMsg
        else:
            self.copyHook(srcPath, None, fileName, fileSize, status=7,
                          errMsg=errMsg, copyType=2)

    def commitSourceSnapshot(self):
        if not self._allOperationsSuccessful() or self._jobRemoved():
            return
        entries = list(self.sourceSnapshot.values())
        if self.job.get('method') == 2:
            # Successfully moved files no longer exist at the source. Retain
            # directories and size-filtered files in the committed view.
            removedDirs = getattr(self, 'removedSourceDirectories', set())
            entries = [entry for entry in entries
                       if (entry['isDir'] or not self.fileSizeAllowed(entry['size']))
                       and not any(entry['path'] == d or entry['path'].startswith(d + '/') for d in removedDirs)]
        try:
            expectedIdentity = getattr(
                self, 'sourceSnapshotIdentity', jobMapper.sourceSnapshotIdentity(self.job)
            )
            jobMapper.replaceSourceSnapshot(
                self.job['id'], entries, expectedIdentity=expectedIdentity,
                fullScan=getattr(self, 'fullCompare', True)
            )
        except Exception as e:
            logger = logging.getLogger()
            logger.exception(e)
            self.copyHook(self.normalizeRoot(self.job['srcPath']), None, None, None,
                          status=7, errMsg=failure_reason(e), isPath=1)

    def copyHook(self, srcPath, dstPath, name, size, alistTaskId=None, status=0, errMsg=None, isPath=0,
                 copyType=0, createTime=None):
        """
        复制文件回调
        :param srcPath: 来源目录
        :param dstPath: 目标目录
        :param name: 文件名
        :param size: 文件大小
        :param alistTaskId: alist任务id
        :param status: 0-等待中，1-运行中，2-成功，3-取消中，4-已取消，5-出错（将重试），6-失败中，
                        7-已失败，8-等待重试中，9-等待重试回调执行中，10-目录扫描失败，11-目录创建失败
        :param errMsg: 错误信息
        :param isPath: 是否是目录，0-文件，1-目录
        :param copyType: 0-复制，2-移动
        :param createTime: 创建时间，默认为调用时刻
        """
        if createTime is None:
            createTime = int(time.time())
        self._appendFinish({
            'taskId': self.taskId,
            'srcPath': srcPath,
            'dstPath': dstPath,
            'isPath': isPath,
            'fileName': name,
            'fileSize': size,
            'type': copyType,
            'alistTaskId': alistTaskId,
            'status': status,
            'errMsg': errMsg,
            'createTime': createTime
        })

    def delHook(self, dstPath, name, size, status=2, errMsg=None, isPath=0, createTime=None):
        """
        删除文件回调
        :param dstPath: 目标目录
        :param name: 文件名
        :param size: 文件大小
        :param status: 2-成功、7-失败
        :param errMsg: 错误信息
        :param isPath: 是否是目录，0-文件，1-目录
        :param createTime: 创建时间，默认为调用时刻
        """
        if createTime is None:
            createTime = int(time.time())
        self._appendFinish({
            'taskId': self.taskId,
            'srcPath': None,
            'dstPath': dstPath,
            'isPath': isPath,
            'fileName': name,
            'fileSize': size,
            'type': 1,
            'alistTaskId': None,
            'status': status,
            'errMsg': errMsg,
            'createTime': createTime
        })

    def sync(self):
        """
        同步方法
        """
        srcPath = self.normalizeRoot(self.job['srcPath'])
        jobExclude = self.job['exclude']
        spec = None
        if jobExclude is not None:
            spec = PathSpec.from_lines(GitWildMatchPattern, jobExclude.split(':'))
        dstPathList = [self.normalizeRoot(item) for item in self.job['dstPath'].split(':')]
        try:
            if self.breakFlag:
                return
            pathsOverlap = getattr(self.alistClient, 'pathsOverlap', virtualPathsOverlap)
            validateJobPaths(srcPath, dstPathList, pathsOverlap)
            storedSnapshot = jobMapper.getSourceSnapshot(self.job['id'])
            meta = storedSnapshot['meta']
            storedEntries = storedSnapshot['entries']
            storedSnapshot = None
            if meta['initialized'] == 1 or storedEntries:
                self.previousSourceSnapshot = {
                    item['path']: item if isinstance(item, _SnapshotEntry) else _SnapshotEntry(
                        item['path'],
                        int(item['isDir']),
                        item['size'],
                        item.get('fingerprint'),
                    )
                    for item in storedEntries
                }
            else:
                self.previousSourceSnapshot = None
            storedEntries = None
            incremental = (self.job.get('sourceMode') == 1 and meta['initialized'] == 1
                           and not self.fullScanDue(meta))
            self.fullCompare = not incremental
            if incremental:
                if self.scanSourceTree(srcPath, spec, srcPath):
                    self.syncFromSourceSnapshot(self.previousSourceSnapshot or {}, dstPathList)
            elif len(dstPathList) == 1:
                self.syncWithHave(
                    srcPath, dstPathList[0], spec, srcPath, dstPathList[0], True,
                    lastDst=True,
                )
            else:
                self._syncMultiTarget(
                    srcPath,
                    [(dstItem, dstItem, True) for dstItem in dstPathList],
                    spec,
                    srcPath,
                )
        except Exception as e:
            logger = logging.getLogger()
            logger.exception(e)
            self.sourceScanFailed = True
            self.recordRootFailure(failure_reason(e), True)
            self.copyHook(srcPath, None, None, None, status=7, errMsg=failure_reason(e), isPath=1)
        finally:
            self.previousSourceSnapshot = None
            self.scanFinish = True
            self._wake()

    @staticmethod
    def fullScanDue(meta):
        """源目录模式下按配置周期做一次完整比对，以修复目标端被手动删改的内容。"""
        try:
            server = getConfig()['server']
            days = (float(server['source_full_scan_days'] or 0) if 'source_full_scan_days' in server
                    else float(server.get('source_full_scan_hours', 360) or 0) / 24)
        except (TypeError, ValueError, KeyError):
            days = 15
        if days <= 0:
            return False
        last = meta.get('fullScanTime')
        if not last:
            return True
        return time.time() - float(last) >= days * 86400

    def scanSourceTree(self, path, spec, rootPath):
        """Scan the complete source tree without reading any target directory."""
        if self.breakFlag:
            return False
        try:
            entries = self.listDir(path, True, spec, rootPath)
        except Exception:
            return False
        subdirs = [name for name in entries if name.endswith('/')]
        del entries
        for name in subdirs:
            if not self.scanSourceTree(path + name, spec, rootPath):
                return False
        return not self.breakFlag and not self.sourceScanFailed

    def syncFromSourceSnapshot(self, storedEntries, dstPathList):
        """Plan a subsequent run from the current and committed source views."""
        if isinstance(storedEntries, dict):
            previous = storedEntries
        else:
            previous = {
                item['path']: item if isinstance(item, _SnapshotEntry) else _SnapshotEntry(
                    item['path'],
                    int(item['isDir']),
                    item['size'],
                    item.get('fingerprint'),
                )
                for item in storedEntries
            }
        current = self.sourceSnapshot

        changedFiles = [entry for path, entry in current.items()
                        if not entry['isDir']
                        and self.fileSizeAllowed(entry['size'])
                        and self.sourceEntryChanged(previous.get(path), entry)]
        newDirectories = [entry for path, entry in current.items()
                          if entry['isDir']
                          and (path not in previous or not previous[path]['isDir'])]

        removed = [entry for path, entry in previous.items()
                   if path not in current or current[path]['isDir'] != entry['isDir']]

        if (self.job['method'] == 1 and previous and not current):
            # 与普通模式一致：源目录整体变空时不按快照删除目标
            self.protectEmptySource(self.normalizeRoot(self.job['srcPath']), ':'.join(dstPathList))
            return

        if self.job['method'] == 2:
            # A retained move entry was delivered before an interrupted
            # source deletion. Interleave targets so backpressure never stalls other mounts.
            for entry in current.values():
                if self.breakFlag:
                    return
                if (not entry['isDir'] and self.fileSizeAllowed(entry['size'])
                        and not self.sourceEntryChanged(previous.get(entry['path']), entry)):
                    srcPath, name = self.entryLocation(self.job['srcPath'], entry['path'])
                    for dstRoot in dstPathList:
                        if self.breakFlag:
                            return
                        dstPath, _ = self.entryLocation(dstRoot, entry['path'])
                        error = self.verifyTargetCopies([dstPath], name, entry)
                        if error is None:
                            self.copyHook(srcPath, dstPath, name, entry['size'], status=2, copyType=2)
                        else:
                            self.copyFile(srcPath, dstPath, name, entry['size'])

        sortedNewDirs = sorted(newDirectories, key=lambda item: (item['path'].count('/'), item['path']))
        failedByDst = {}
        for dstRoot in dstPathList:
            if self.breakFlag:
                return
            failedDirectoryPrefixes = []
            failedByDst[dstRoot] = failedDirectoryPrefixes
            if self.job['method'] == 1:
                self.deleteSnapshotEntries(dstRoot, removed)

            for entry in sortedNewDirs:
                if self.breakFlag:
                    return
                if any(self.pathWithin(entry['path'], prefix) for prefix in failedDirectoryPrefixes):
                    continue
                dstPath = dstRoot + entry['path'] + '/'
                srcPath = self.normalizeRoot(self.job['srcPath']) + entry['path'] + '/'
                status = 2
                errMsg = None
                try:
                    self.alistClient.mkdir(dstPath, self.job['scanIntervalT'])
                except Exception as e:
                    status = 7
                    errMsg = failure_reason(e)
                    failedDirectoryPrefixes.append(entry['path'])
                self.copyHook(srcPath, dstPath, None, None, status=status, errMsg=errMsg, isPath=1)

        # Interleave changed files across targets so multi-mount copies stay parallel under backpressure.
        for entry in changedFiles:
            if self.breakFlag:
                return
            srcPath, fileName = self.entryLocation(self.job['srcPath'], entry['path'])
            prior = previous.get(entry['path'])
            # 不扫描目标时只能依据快照推断目标原状态；移动模式不做推断，避免误删源文件
            canVerify = self.job['method'] != 2 and (
                prior is None or prior['isDir'] or prior['size'] != entry['size'])
            for dstRoot in dstPathList:
                if self.breakFlag:
                    return
                if any(self.pathWithin(entry['path'], prefix) for prefix in failedByDst[dstRoot]):
                    continue
                if (self.job['method'] == 1
                        and previous.get(entry['path'], {}).get('isDir')
                        and not self.removeSnapshotDirectoryConflict(dstRoot, entry['path'], previous)):
                    continue
                parentPath, _ = self.entryLocation(dstRoot, entry['path'])
                self.copyFile(srcPath, parentPath, fileName, entry['size'], canVerify=canVerify)

    def removeSnapshotDirectoryConflict(self, dstRoot, relativePath, previous):
        """Remove only empty, previously tracked directories blocking a file."""
        if self.breakFlag:
            return False
        parent, name = self.entryLocation(dstRoot, relativePath)
        try:
            # Inspect the unfiltered target: excluded entries must prevent removal.
            entries, _ = self.readDirectory(parent, 0, self.job['scanIntervalT'])
            if name + '/' not in entries:
                return True
            directory = parent + name + '/'
            children, _ = self.readDirectory(directory, 0, self.job['scanIntervalT'])
            for child in children:
                childRelative = relativePath + '/' + child.rstrip('/')
                if (not child.endswith('/')
                        or not previous.get(childRelative, {}).get('isDir')):
                    raise ValueError('Target directory contains protected or untracked entries: ' + directory)
            for child in children:
                if not self.removeSnapshotDirectoryConflict(
                        dstRoot, relativePath + '/' + child[:-1], previous):
                    return False
            remaining, _ = self.readDirectory(directory, 0, self.job['scanIntervalT'])
            if remaining:
                raise ValueError('Target directory is not empty: ' + directory)
            if self.breakFlag:
                return False
            self.alistClient.deleteFile(parent, [name], self.job['scanIntervalT'])
        except Exception as exc:
            self.delHook(parent, name + '/', None, status=7, errMsg=failure_reason(exc), isPath=1)
            return False
        self.delHook(parent, name + '/', None, isPath=1)
        return True

    @staticmethod
    def pathWithin(path, prefix):
        return path == prefix or path.startswith(prefix + '/')

    @staticmethod
    def sourceEntryChanged(previous, current):
        if (previous is None or previous.get('isDir')
                or previous.get('size') != current.get('size')):
            return True
        previousFingerprint = previous.get('fingerprint')
        currentFingerprint = current.get('fingerprint')
        return ((previousFingerprint is not None or currentFingerprint is not None)
                and previousFingerprint != currentFingerprint)

    def sourceFileChangedSinceSnapshot(self, srcPath, srcRootPath, fileName):
        previous = getattr(self, 'previousSourceSnapshot', None)
        if previous is None:
            return False
        relativeBase = (
            srcPath[len(srcRootPath):].strip('/')
            if srcPath.startswith(srcRootPath) else ''
        )
        relativePath = '/'.join(
            item for item in (relativeBase, fileName) if item
        )
        current = self.sourceSnapshot.get(relativePath)
        previousEntry = previous.get(relativePath)
        return (current is not None and previousEntry is not None
                and self.sourceEntryChanged(previousEntry, current))

    def deleteSnapshotEntries(self, dstRoot, removedEntries):
        """Apply source removals known from the prior snapshot to a full-sync target."""
        # Without a target scan, a removed directory may contain excluded or
        # independently-created target files. Delete tracked files first, then
        # remove tracked directories only when they are empty on the target.
        for entry in removedEntries:
            if entry['isDir'] or not self.fileSizeAllowed(entry['size']):
                continue
            parentPath, name = self.entryLocation(dstRoot, entry['path'])
            self.delFile(parentPath, name, entry['size'])
        directories = sorted((entry for entry in removedEntries if entry['isDir']),
                             key=lambda item: (-item['path'].count('/'), item['path']))
        for entry in directories:
            if self.breakFlag:
                return
            parentPath, name = self.entryLocation(dstRoot, entry['path'])
            try:
                children, _ = self.readDirectory(parentPath + name + '/', 0, self.job['scanIntervalT'])
            except Exception:
                # 已不存在或无法读取：保留现状，不视为失败
                continue
            if not children:
                self.delFile(parentPath, name + '/', None)

    def copyFile(self, srcPath, dstPath, fileName, fileSize, canVerify=False):
        """
        复制文件
        vm.job['method']: 0-仅新增，1-全同步，2-移动模式
        vm.job['copyHook']: 复制文件回调，（srcPath, dstPath, name, size, alistTaskId=None, status=0, errMsg=None, isPath=0）
        vm.job['delHook']: 删除文件回调，（dstPath, name, size, status=2:2-成功、7-失败, errMsg=None, isPath=0）
        :param srcPath: 源目录
        :param dstPath: 目标目录
        :param fileName: 文件名
        :param fileSize: 文件大小
        :return:
        """
        if self.breakFlag:
            return
        limit = MAX_WAITING_COPY
        while limit and limit > 0 and not self.breakFlag and not getattr(self, 'finalized', False):
            with self._stateLock():
                if self.breakFlag or getattr(self, 'finalized', False):
                    return
                if len(self.waiting) < limit:
                    copyItem = CopyItem(srcPath, dstPath, fileName, fileSize, self.job['method'], self, canVerify=canVerify)
                    self.waiting.append(copyItem)
                    self._wake()
                    return
                space = self._spaceEvent()
                space.clear()
            space.wait(0.25)
        if self.breakFlag:
            return
        copyItem = CopyItem(srcPath, dstPath, fileName, fileSize, self.job['method'], self, canVerify=canVerify)
        with self._stateLock():
            if self.breakFlag or getattr(self, 'finalized', False):
                return
            self.waiting.append(copyItem)
        self._wake()

    def hasFileSizeFilter(self):
        return self.job.get('minFileSize') is not None or self.job.get('maxFileSize') is not None

    def fileSizeAllowed(self, fileSize):
        return isFileSizeAllowed(fileSize, self.job.get('minFileSize'), self.job.get('maxFileSize'))

    def delFile(self, path, fileName, size):
        """
        删除文件（或目录）
        self.job['method']: 0-仅新增，1-全同步，2-移动模式
        self.copyHook: 复制文件回调，（srcPath, dstPath, name, size, alistTaskId=None, status=0, errMsg=None, isPath=0, createTime）
        self.delHook: 删除文件回调，（dstPath, name, size, status=2:2-成功、7-失败, errMsg=None, isPath=0, createTime）
        :param path: 所在路径
        :param fileName: 文件名（或目录名）
        :param size: 大小（文件）或空对象（目录）
        :return:
        """
        if self.breakFlag:
            return
        isPath = fileName.endswith('/')
        status = 2
        errMsg = None
        createTime = int(time.time())
        try:
            self.alistClient.deleteFile(path, [fileName if not isPath else fileName[:-1]], self.job['scanIntervalT'])
        except Exception as e:
            status = 7
            errMsg = failure_reason(e)
        self.delHook(path, fileName, None if isPath else size, status, errMsg, isPath, createTime)

    def listDir(self, path, firstDst, spec, rootPath, isSrc=True, recordError=True, detailsOut=None,
                *, returnDetails=False, fresh=False):
        """
        列出目录
        self.job['useCacheT']: 扫描目标目录时，是否使用缓存，0-不使用，1-使用
        self.job['scanIntervalT']: 目标目录扫描间隔，单位秒
        self.job['useCacheS']: 扫描源目录时，是否使用缓存，0-不使用，1-使用
        self.job['scanIntervalS']: 源目录扫描间隔，单位秒
        :param path:
        :param firstDst: 是否是第一个目标目录（如果是，将完整扫描源目录，否则使用缓存扫描源目录）
        :param spec:
        :param rootPath:
        :param isSrc:
        :return:
        """
        useCache = 1 if isSrc and not firstDst else self.job[f"useCache{'S' if isSrc else 'T'}"]
        if isinstance(self.alistClient, engineService.TaoSyncClient) and (
            fresh or (self.job.get('sourceMode') and getattr(self, 'fullCompare', False))
            or (isSrc and self.job['method'] == 1)
        ):
            # Do not plan deletions from a stale source or certify a cached periodic comparison.
            useCache = 0
        sourceToken = source_listing.set(isSrc)
        scanInterval = self.job[f"scanInterval{'S' if isSrc else 'T'}"]
        # Mirror scans can authorize target deletions; a moved ID may still be readable.
        token = scanning_child.set(path != rootPath and self.job['method'] != 1)
        try:
            entries, details = self.readDirectory(
                path, useCache, scanInterval, spec, rootPath,
                entryView=(isinstance(self.alistClient, engineService.TaoSyncClient)
                           and ((isSrc and firstDst) or (returnDetails and not isSrc))),
            )
            if detailsOut is not None and not returnDetails:
                detailsOut.update(details)
            if isSrc and firstDst:
                self.recordSourceEntries(path, rootPath, entries, details)
                if (not returnDetails
                        and isinstance(entries, _DirectoryEntryView)
                        and entries.details is details):
                    for name, detail in details.items():
                        details[name] = None if detail['isDir'] else detail['size']
            return (entries, details) if returnDetails else entries
        except Exception as e:
            if isSrc and firstDst:
                self.sourceScanAttempted = True
                self.sourceScanFailed = True
            if not recordError:
                raise
            logger = logging.getLogger()
            errMsg = e if isinstance(e, FileRetryError) else G('scan_error').format(G('src' if isSrc else 'dst'), str(e))
            logger.error(errMsg)
            logger.exception(e)
            if path == rootPath:
                self.recordRootFailure(errMsg, isSrc)
            self.copyHook(path if isSrc else None, None if isSrc else path, None, None, status=7, errMsg=errMsg,
                          isPath=1)
            raise e
        finally:
            scanning_child.reset(token)
            source_listing.reset(sourceToken)

    def readDirectory(self, path, useCache=0, scanInterval=0, spec=None, rootPath=None, *, entryView=False):
        detailApi = getattr(self.alistClient, 'fileListDetailApi', None)
        if callable(detailApi):
            rawDetails = detailApi(path, useCache, scanInterval, spec, rootPath)
            if isinstance(self.alistClient, engineService.TaoSyncClient) and isinstance(rawDetails, dict):
                # Target comparisons need both maps concurrently, so expose sizes
                # through the detail map. Source details can be released after snapshotting.
                entries = (_DirectoryEntryView(rawDetails) if entryView else {
                    name: {} if detail['isDir'] else detail['size']
                    for name, detail in rawDetails.items()
                })
                return entries, rawDetails
            details = {}
            entries = {}
            for name, rawDetail in rawDetails.items():
                detail = rawDetail if isinstance(rawDetail, dict) else {}
                isDirectory = bool(detail.get('isDir', name.endswith('/')))
                size = None if isDirectory else detail.get('size')
                details[name] = {
                    'isDir': 1 if isDirectory else 0,
                    'size': size,
                    'fingerprint': detail.get('fingerprint'),
                }
                hashes = contentHashes(detail)
                if hashes:
                    details[name]['contentHashes'] = hashes
                entries[name] = {} if isDirectory else size
            return entries, details

        entries = self.alistClient.fileListApi(
            path, useCache, scanInterval, spec, rootPath
        )
        details = {
            name: {
                'isDir': 1 if name.endswith('/') else 0,
                'size': None if name.endswith('/') else size,
                'fingerprint': None,
            }
            for name, size in entries.items()
        }
        return entries, details

    def recordSourceEntries(self, path, rootPath, entries, details=None):
        self.sourceScanAttempted = True
        relativeBase = path[len(rootPath):].strip('/') if path.startswith(rootPath) else ''
        prefix = relativeBase + '/' if relativeBase else ''
        sourceSnapshot = self.sourceSnapshot
        if (details is not None and isinstance(entries, _DirectoryEntryView)
                and entries.details is details):
            for name, detail in details.items():
                isDirectory = name.endswith('/')
                cleanName = name[:-1] if isDirectory else name
                relativePath = (prefix + cleanName) if cleanName else relativeBase
                if isinstance(detail, dict):
                    size = None if isDirectory else detail.get('size')
                    fingerprint = detail.get('fingerprint')
                    hashes = detail.get('contentHashes') or None
                else:
                    size = None if isDirectory else detail
                    fingerprint = None
                    hashes = None
                sourceSnapshot[relativePath] = _SnapshotEntry(
                    relativePath,
                    1 if isDirectory else 0,
                    size,
                    fingerprint=fingerprint,
                    contentHashes=hashes,
                )
            return
        for name, size in entries.items():
            isDirectory = name.endswith('/')
            cleanName = name[:-1] if isDirectory else name
            relativePath = (prefix + cleanName) if cleanName else relativeBase
            detail = (details or {}).get(name) or {}
            fingerprint = detail.get('fingerprint')
            hashes = detail.get('contentHashes') or None
            sourceSnapshot[relativePath] = _SnapshotEntry(
                relativePath,
                1 if isDirectory else 0,
                None if isDirectory else size,
                fingerprint=fingerprint,
                contentHashes=hashes,
            )

    def deleteTargetOnlyDir(self, dstPath, spec, dstRootPath, firstDst):
        """Delete only eligible files below a target-only directory.

        A filtered listing cannot establish that the directory is empty.
        """
        if self.breakFlag:
            return
        try:
            dstFiles = self.listDir(dstPath, firstDst, spec, dstRootPath, False, fresh=True)
        except Exception:
            return
        subdirs = []
        for key, size in dstFiles.items():
            if self.breakFlag:
                return
            if key.endswith('/'):
                subdirs.append(key)
            elif self.fileSizeAllowed(size):
                self.delFile(dstPath, key, size)
        del dstFiles
        for key in subdirs:
            if self.breakFlag:
                return
            self.deleteTargetOnlyDir(dstPath + key, spec, dstRootPath, firstDst)
        if spec and not self.hasFileSizeFilter() and not self.breakFlag:
            try:
                remaining, _ = self.readDirectory(dstPath, 0, self.job['scanIntervalT'])
            except Exception as error:
                self.delHook(dstPath, None, None, status=7, errMsg=failure_reason(error), isPath=1)
                return
            if not remaining:
                parent, name = posixpath.split(dstPath.rstrip('/'))
                self.delFile(self.normalizeRoot(parent), name + '/', None)

    def _syncMultiTarget(self, srcPath, dstTargets, spec, srcRootPath):
        """Scan each source directory once and interleave copies across all targets.

        Avoids re-scanning the source tree per target and prevents MAX_WAITING_COPY
        backpressure from serializing multi-mount transfers behind the first target.
        """
        if self.breakFlag or not dstTargets:
            return
        try:
            srcFiles = self.listDir(srcPath, True, spec, srcRootPath)
        except Exception:
            return
        activeTargets = []
        for index, (dstRootPath, dstPath, hasDir) in enumerate(dstTargets):
            if self.breakFlag:
                return
            if not hasDir:
                status = 2
                errMsg = None
                try:
                    self.alistClient.mkdir(dstPath, self.job['scanIntervalT'])
                except Exception as e:
                    status = 7
                    errMsg = failure_reason(e)
                self.copyHook(srcPath, dstPath, None, None, status=status, errMsg=errMsg, isPath=1)
                if status == 2:
                    activeTargets.append((dstRootPath, dstPath, None, None))
                continue
            isTargetRoot = dstPath == dstRootPath
            targetDetails = {}
            try:
                targetListing = self.listDir(
                    dstPath, index == 0, spec, dstRootPath, False,
                    recordError=not isTargetRoot, detailsOut=targetDetails, returnDetails=True,
                )
                if isinstance(targetListing, tuple) and len(targetListing) == 2:
                    dstFiles, targetDetails = targetListing
                else:
                    dstFiles = targetListing
            except Exception as e:
                if not isTargetRoot:
                    continue
                dstFiles = self.recoverMissingTargetRoot(
                    srcPath, dstPath, spec, dstRootPath, index == 0, e, detailsOut=targetDetails,
                )
                if dstFiles is None:
                    continue
            if self.job['method'] == 1:
                if (isinstance(self.alistClient, engineService.TaoSyncClient) and self.job.get('useCacheT')
                        and dstFiles.keys() - srcFiles.keys()):
                    try:
                        targetDetails.clear()
                        targetListing = self.listDir(
                            dstPath, index == 0, spec, dstRootPath, False,
                            recordError=not isTargetRoot, detailsOut=targetDetails,
                            returnDetails=True, fresh=True,
                        )
                        if isinstance(targetListing, tuple) and len(targetListing) == 2:
                            dstFiles, targetDetails = targetListing
                        else:
                            dstFiles = targetListing
                    except Exception as e:
                        if not isTargetRoot:
                            continue
                        dstFiles = self.recoverMissingTargetRoot(
                            srcPath, dstPath, spec, dstRootPath, index == 0, e,
                            detailsOut=targetDetails,
                        )
                        if dstFiles is None:
                            continue
                if srcPath == srcRootPath and not srcFiles and dstFiles:
                    self.protectEmptySource(srcPath, dstPath)
                    continue
                for dstKey in dstFiles.keys():
                    if self.breakFlag:
                        return
                    if dstKey not in srcFiles:
                        if dstKey.endswith('/') and (spec or self.hasFileSizeFilter()):
                            self.deleteTargetOnlyDir(dstPath + dstKey, spec, dstRootPath, index == 0)
                        elif dstKey.endswith('/') or self.fileSizeAllowed(dstFiles[dstKey]):
                            self.delFile(dstPath, dstKey, dstFiles[dstKey])
            activeTargets.append((dstRootPath, dstPath, dstFiles, targetDetails))
        if not activeTargets:
            return
        subdirs = []
        previousSnapshot = getattr(self, 'previousSourceSnapshot', None)
        for key, fileSize in srcFiles.items():
            if self.breakFlag:
                return
            if not key.endswith('/'):
                relativePath = (srcPath + key)[len(srcRootPath):]
                try:
                    if not self.fileSizeAllowed(fileSize):
                        continue
                    movePending = (
                        self.job['method'] == 2 and self.job.get('sourceMode') == 1
                        and previousSnapshot is not None
                        and not self.sourceEntryChanged(
                            previousSnapshot.get(relativePath),
                            self.sourceSnapshot[relativePath],
                        )
                    )
                    sourceChanged = self.sourceFileChangedSinceSnapshot(srcPath, srcRootPath, key)
                    sourceEntry = getattr(self, 'sourceSnapshot', {}).get(relativePath, {})
                    for _dstRootPath, dstPath, dstFiles, targetDetails in activeTargets:
                        if self.breakFlag:
                            return
                        if dstFiles is None:
                            self.copyFile(srcPath, dstPath, key, fileSize, canVerify=True)
                        elif ((self.job['method'] == 2 and not movePending)
                              or sourceChanged
                              or contentHashesDiffer(sourceEntry, targetDetails.get(key, {}))
                              or key not in dstFiles or dstFiles[key] != fileSize):
                            self.copyFile(
                                srcPath, dstPath, key, fileSize,
                                canVerify=key not in dstFiles or dstFiles[key] != fileSize,
                            )
                        else:
                            if self.job['method'] == 2:
                                self.copyHook(srcPath, dstPath, key, fileSize, status=2, copyType=2)
                            self.checkpointSourceFile(srcPath, dstPath, key)
                finally:
                    if previousSnapshot is not None:
                        previousSnapshot.pop(relativePath, None)
            else:
                childTargets = [
                    (dstRootPath, dstPath + key, dstFiles is not None and key in dstFiles)
                    for dstRootPath, dstPath, dstFiles, _ in activeTargets
                ]
                subdirs.append((key, childTargets))
        del srcFiles, activeTargets
        for key, childTargets in subdirs:
            if self.breakFlag:
                return
            self._syncMultiTarget(srcPath + key, childTargets, spec, srcRootPath)

    def syncWithHave(self, srcPath, dstPath, spec, srcRootPath, dstRootPath, firstDst, lastDst=True):
        """
        扫描并同步-目标目录存在目录（意味着要继续扫描目标目录）
        :param srcPath: 来源路径，以/结尾
        :param dstPath: 目标路径，以/结尾
        :param spec: 排除项规则
        :param srcRootPath: 来源目录根目录，以/结尾
        :param dstRootPath: 目标目录根目录，以/结尾
        :param firstDst: 是否是第一个目标目录（如果是，将完整扫描源目录，否则使用缓存扫描源目录）
        :return:
        """
        if self.breakFlag:
            return
        try:
            srcFiles = self.listDir(srcPath, firstDst, spec, srcRootPath)
        except Exception:
            # 已在listDir做出日志打印等操作，此处啥都不用做
            return
        isTargetRoot = dstPath == dstRootPath
        targetDetails = {}
        try:
            targetListing = self.listDir(
                dstPath, firstDst, spec, dstRootPath, False, recordError=not isTargetRoot,
                detailsOut=targetDetails, returnDetails=True,
            )
            if isinstance(targetListing, tuple) and len(targetListing) == 2:
                dstFiles, targetDetails = targetListing
            else:
                dstFiles = targetListing
        except Exception as e:
            if not isTargetRoot:
                return
            dstFiles = self.recoverMissingTargetRoot(srcPath, dstPath, spec, dstRootPath, firstDst, e)
            if dstFiles is None:
                return
        if self.job['method'] == 1:
            if (isinstance(self.alistClient, engineService.TaoSyncClient) and self.job.get('useCacheT')
                    and dstFiles.keys() - srcFiles.keys()):
                try:
                    targetDetails.clear()
                    targetListing = self.listDir(
                        dstPath, firstDst, spec, dstRootPath, False,
                        recordError=not isTargetRoot, detailsOut=targetDetails,
                        returnDetails=True, fresh=True,
                    )
                    if isinstance(targetListing, tuple) and len(targetListing) == 2:
                        dstFiles, targetDetails = targetListing
                    else:
                        dstFiles = targetListing
                except Exception as e:
                    if not isTargetRoot:
                        return
                    dstFiles = self.recoverMissingTargetRoot(srcPath, dstPath, spec, dstRootPath, firstDst, e,
                                                             detailsOut=targetDetails)
                    if dstFiles is None:
                        return
            if srcPath == srcRootPath and not srcFiles and dstFiles:
                # 源根目录为空而目标仍有内容：常见于硬盘/NAS 掉线后只剩空挂载点，拒绝清空目标
                self.protectEmptySource(srcPath, dstPath)
                return
            # 先删除目标多余项，再排队复制：在不区分大小写的目标上（Windows/SMB/macOS），
            # 仅大小写不同的同名项若先复制后删除，会把刚复制的文件删掉；同名文件/目录类型冲突也需先清理
            for dstKey in dstFiles.keys():
                if self.breakFlag:
                    return
                if dstKey not in srcFiles:
                    if dstKey.endswith('/') and (spec or self.hasFileSizeFilter()):
                        self.deleteTargetOnlyDir(dstPath + dstKey, spec, dstRootPath, firstDst)
                    elif dstKey.endswith('/') or self.fileSizeAllowed(dstFiles[dstKey]):
                        self.delFile(dstPath, dstKey, dstFiles[dstKey])
        subdirs = []
        previousSnapshot = getattr(self, 'previousSourceSnapshot', None)
        for key, fileSize in srcFiles.items():
            if self.breakFlag:
                return
            # 如果是文件
            if not key.endswith('/'):
                relativePath = (srcPath + key)[len(srcRootPath):]
                try:
                    if not self.fileSizeAllowed(fileSize):
                        continue
                    # 目标目录没有这个文件或文件大小不匹配(即需要同步)
                    movePending = (self.job['method'] == 2 and self.job.get('sourceMode') == 1
                                   and previousSnapshot is not None
                                   and not self.sourceEntryChanged(
                                       previousSnapshot.get(relativePath),
                                       self.sourceSnapshot[relativePath]))
                    if ((self.job['method'] == 2 and not movePending)
                            or self.sourceFileChangedSinceSnapshot(
                                srcPath, srcRootPath, key
                            )
                            or contentHashesDiffer(getattr(self, 'sourceSnapshot', {}).get(relativePath, {}),
                                                   targetDetails.get(key, {}))
                            or key not in dstFiles or dstFiles[key] != fileSize):
                        self.copyFile(srcPath, dstPath, key, fileSize,
                                      canVerify=key not in dstFiles or dstFiles[key] != fileSize)
                    else:
                        if self.job['method'] == 2:
                            self.copyHook(srcPath, dstPath, key, fileSize, status=2, copyType=2)
                        self.checkpointSourceFile(srcPath, dstPath, key)
                finally:
                    if lastDst and previousSnapshot is not None:
                        previousSnapshot.pop(relativePath, None)
            # 如果是目录
            else:
                subdirs.append((key, key in dstFiles))
        # 递归进入子目录前先释放当前层的目录字典，避免深层目录栈持续占用内存
        del srcFiles, dstFiles, targetDetails
        for key, hasDst in subdirs:
            if self.breakFlag:
                return
            if not hasDst:
                self.syncWithOutHave(srcPath + key, dstPath + key, spec, srcRootPath, dstRootPath,
                                     firstDst)
            else:
                self.syncWithHave(srcPath + key, dstPath + key, spec, srcRootPath, dstRootPath,
                                  firstDst, lastDst=lastDst)

    def recordRootFailure(self, errMsg, isSrc):
        """记录根目录级别的失败，任务最终以“失败”结束而不是“部分失败”。"""
        if isSrc:
            if getattr(self, 'fatalError', None) is None:
                self.fatalError = errMsg
        else:
            self.failedTargetRoots = getattr(self, 'failedTargetRoots', 0) + 1
            if getattr(self, 'targetRootError', None) is None:
                self.targetRootError = errMsg

    def protectEmptySource(self, srcPath, dstPath):
        errMsg = G('source_empty_protect').format(srcPath, dstPath)
        logging.getLogger().warning(errMsg)
        self.sourceScanFailed = True
        self.recordRootFailure(errMsg, True)
        self.copyHook(srcPath, dstPath, None, None, status=7, errMsg=errMsg, isPath=1)

    def recoverMissingTargetRoot(self, srcPath, dstPath, spec, dstRootPath, firstDst, error, detailsOut=None):
        """目标根目录无法列出时尝试创建它；仍无法列出则按目标扫描失败记录。"""
        if not self.breakFlag:
            try:
                self.alistClient.mkdir(dstPath, self.job['scanIntervalT'])
                dstFiles = self.listDir(dstPath, firstDst, spec, dstRootPath, False, recordError=False,
                                        detailsOut=detailsOut, fresh=True)
            except Exception:
                pass
            else:
                if not dstFiles:
                    self.copyHook(srcPath, dstPath, None, None, status=2, isPath=1)
                return dstFiles
        errMsg = error if isinstance(error, FileRetryError) else G('scan_error').format(G('dst'), str(error))
        self.recordRootFailure(errMsg, False)
        self.copyHook(None, dstPath, None, None, status=7, errMsg=errMsg, isPath=1)
        return None

    def syncWithOutHave(self, srcPath, dstPath, spec, srcRootPath, dstRootPath, firstDst):
        """
        扫描并同步-目标目录为空
        :param srcPath: 来源路径，以/结尾
        :param dstPath: 目标路径，以/结尾
        :param spec:
        :param srcRootPath:
        :param dstRootPath:
        :param firstDst:
        :return:
        """
        if self.breakFlag:
            return
        status = 2
        errMsg = None
        try:
            self.alistClient.mkdir(dstPath, self.job['scanIntervalT'])
        except Exception as e:
            status = 7
            errMsg = failure_reason(e)
        # 目录回调
        self.copyHook(srcPath, dstPath, None, None, status=status, errMsg=errMsg, isPath=1)
        if status != 2:
            return
        try:
            srcFiles = self.listDir(srcPath, firstDst, spec, srcRootPath)
        except Exception:
            # 已在listDir做出日志打印等操作，此处啥都不用做
            return
        subdirs = []
        for key, fileSize in srcFiles.items():
            if self.breakFlag:
                return
            if key.endswith('/'):
                subdirs.append(key)
            elif self.fileSizeAllowed(fileSize):
                self.copyFile(srcPath, dstPath, key, fileSize, canVerify=True)
        del srcFiles
        for key in subdirs:
            if self.breakFlag:
                break
            self.syncWithOutHave(srcPath + key, dstPath + key, spec, srcRootPath, dstRootPath, firstDst)

    def _buildTaskSummary(self):
        with self._stateLock():
            flushed = self.__dict__.get('_flushed')
            if flushed is not None:
                successNum = flushed['num']['success']
                failNum = flushed['num']['fail']
                otherNum = flushed['num']['other']
                sumSize = flushed['successSumSize']
                statsFiles = flushed['statsFiles']
                statsBytes = flushed['statsBytes']
            else:
                successNum = failNum = otherNum = sumSize = statsFiles = statsBytes = 0
            for item in self.finish:
                itemStatus = item['status']
                itemSize = item.get('fileSize')
                if itemStatus == 2:
                    successNum += 1
                    if itemSize is not None:
                        sumSize += itemSize
                    if item.get('isPath') == 0 and item.get('type') in (0, 2):
                        statsFiles += 1
                        statsBytes += itemSize or 0
                elif itemStatus == 7:
                    failNum += 1
                elif itemStatus in _OTHER_STATUSES:
                    otherNum += 1
        return {
            'successNum': successNum,
            'failNum': failNum,
            'otherNum': otherNum,
            'sumSize': sumSize,
            'statsFiles': statsFiles,
            'statsBytes': statsBytes,
        }

    def updateTaskStatus(self):
        """
        所有任务完成后，最终更新任务状态
        """
        summary = self._buildTaskSummary()
        failOrOtherNum = summary['failNum'] + summary['otherNum']
        errMsg = None
        dstCount = len([item for item in str(self.job.get('dstPath') or '').split(':') if item]) or 1
        if getattr(self, 'timedOut', False):
            status = 5
            errMsg = G('task_timeout_abort').format(self.taskId, round(self.timeoutSeconds / 3600, 2))
        elif getattr(self, 'internalAbort', False):
            status = 6
            errMsg = getattr(self, 'fatalError', None)
        elif self.breakFlag:
            status = 7
        elif getattr(self, 'fatalError', None):
            status = 6
            errMsg = self.fatalError
        elif getattr(self, 'failedTargetRoots', 0) >= dstCount:
            status = 6
            errMsg = self.targetRootError
        else:
            status = 2 if failOrOtherNum == 0 else 3
        taskService.updateJobTaskStatus(self.taskId, status, errMsg, taskSummary=summary,
                                        createTime=self.createTime, triggersLinks=self.triggersLinks, notify=self.notify)


class JobClient:
    def __init__(self, job, isInit=False, runLock=None):
        """
        初始化job
        :param job: {id(新增时不需要), enable, srcPath, dstPath, alistId, useCacheT, scanIntervalT, useCacheS, scanIntervalS, method, interval, exclude, cron相关}
        """
        addJobId = 0
        if 'enable' not in job:
            job['enable'] = 1
        if 'method' not in job:
            job['method'] = 0
        if 'id' not in job:
            addJobId = jobMapper.addJob(job)
            job = jobMapper.getJobById(addJobId)
        self.jobId = job['id']
        self.job = job
        self.scheduled = None
        self.scheduledJob = None
        self.jobDoing = False
        self.runStartTime = None
        self.abortPending = False
        self.runLock = runLock if runLock is not None else threading.Lock()
        # 作业已被删除（运行中的任务据此清理自身记录）
        self.removed = False
        # 正在执行中的作业信息；仅在内存中，不入库，高速读写；执行完毕后批量入库，如果遇到异常终止，不会补偿入库
        # 单项结构 {
        #   'taskId':   所属任务id
        #   'alistTaskId': alist任务id
        #   'srcPath':  来源路径
        #   'dstPath':  目标路径
        #   'fileName': 文件名或者文件目录名
        #   'fileSize': 文件大小
        #   'status':   状态 0-等待中，1-运行中，2-成功，3-取消中，4-已取消，5-出错（将重试），
        #               6-失败中，7-已失败，8-等待重试中，9-等待重试回调执行中
        #   'progress': 进度
        #   'errMsg':   失败原因
        # }
        self.currentJobTask = None
        try:
            self.doByTime()
        except Exception as e:
            if isInit or addJobId != 0:
                # 仅在初始化和新增任务时删除错误的任务
                logger = logging.getLogger()
                logger.error(G('del_job_course_error').format(json.dumps(self.job)))
                jobMapper.deleteJob(self.jobId)
            raise e

    def _markRunStarting(self):
        self.runStartTime = time.time()
        self.abortPending = False
        self.jobDoing = True

    def getStartingCurrent(self, status=None, pageNum=None, pageSize=None):
        """
        任务已触发但 JobTask 尚未初始化完成时的初始进度快照，避免详情页首轮查询返回空值。
        """
        if not self.jobDoing:
            return None
        started = getattr(self, 'runStartTime', None)
        if not self.jobDoing:
            return None
        if status is not None:
            if pageNum is not None and pageSize is not None:
                return {'dataList': [], 'count': 0}
            return []
        now = time.time()
        if not isinstance(started, (int, float)):
            started = now
        return {
            'starting': True,
            'scanFinish': False,
            'doingTask': [],
            'createTime': int(started),
            'duration': max(0, int(now - started)),
            'firstSync': None,
            'syncDuration': 0.0,
            'rapidUploadBytes': 0,
            'num': {
                'wait': 0,
                'running': 0,
                'success': 0,
                'fail': 0,
                'other': 0
            },
            'size': {
                'wait': 0,
                'running': 0,
                'success': 0,
                'fail': 0,
                'other': 0
            }
        }

    def doJob(self, lockAcquired=False):
        """
        执行作业
        :return:
        """
        if not lockAcquired and not acquireRun(self.runLock):
            return
        # An already queued scheduler callback can outlive its old schedule.
        if not self.job['enable']:
            self.finishRun()
            return
        if not self.jobDoing or getattr(self, 'runStartTime', None) is None:
            self._markRunStarting()
        taskId = None
        try:
            if getattr(self, 'abortPending', False):
                self.finishRun()
                return False
            taskId = jobMapper.addJobTask({
                'jobId': self.jobId,
                'runTime': int(self.runStartTime)
            })
            if self.job['enable'] == 0:
                raise Exception("abort")
            if getattr(self, 'abortPending', False):
                try:
                    if getattr(self, 'removed', False):
                        jobMapper.deleteJobTaskByTaskId(taskId)
                    else:
                        taskService.updateJobTaskStatus(
                            taskId, 7, taskList={2: [], 7: [], -1: []}, createTime=self.runStartTime
                        )
                finally:
                    self.finishRun()
                return False
            task = JobTask(taskId, self)
            self.currentJobTask = task
            if getattr(self, 'abortPending', False):
                task.breakFlag = True
            task.start()
            return True
        except Exception as e:
            logger = logging.getLogger()
            errMsg = G('do_job_err').format(str(e))
            logger.error(errMsg)
            try:
                if taskId is not None:
                    if getattr(self, 'removed', False):
                        jobMapper.deleteJobTaskByTaskId(taskId)
                    else:
                        taskService.updateJobTaskStatus(taskId, 6, errMsg)
            except Exception as updateErr:
                logger.exception(updateErr)
            finally:
                self.finishRun()
            logger.exception(e)

    def doManual(self):
        """
        手动执行作业
        :return:
        """
        if not acquireRun(self.runLock):
            raise Exception(G('job_running'))
        self._markRunStarting()
        try:
            doJobThread = threading.Thread(target=self.doJob, kwargs={'lockAcquired': True})
            doJobThread.start()
        except Exception:
            self.finishRun()
            raise

    def finishRun(self, task=None):
        self.jobDoing = False
        if task is None or self.currentJobTask is task:
            self.currentJobTask = None
        self.runStartTime = None
        self.abortPending = False
        if self.runLock.locked():
            try:
                self.runLock.release()
            except RuntimeError:
                pass

    def doByTime(self):
        params = {
            'func': self.doJob,
            'misfire_grace_time': 15 * 60,
            'trigger': 'interval' if self.job['isCron'] == 0 else 'cron'
        }
        if self.job['isCron'] == 0:
            interval = self.job['interval']
            if interval is not None and str(interval).strip() != '':
                params['minutes'] = interval
            else:
                raise Exception(G('interval_lost'))
        elif self.job['isCron'] == 1:
            flag = 0
            for item in ['year', 'month', 'day', 'week', 'day_of_week', 'hour', 'minute', 'second', 'start_date',
                         'end_date']:
                if item in self.job and self.job[item] is not None and self.job[item] != '':
                    flag += 1
                    params[item] = self.job[item]
            if flag == 0:
                raise Exception(G('cron_lost'))
        else:
            return
        if self.job['enable'] == 0:
            # 以暂停状态加入，避免加入与暂停之间被触发
            params['next_run_time'] = None
        self.scheduled = getScheduler()
        self.scheduledJob = self.scheduled.add_job(**params)

    def resumeJob(self):
        """
        恢复作业
        :return:
        """
        if self.scheduledJob is None:
            raise Exception(G('cannot_resume_lost_job'))
        else:
            jobMapper.updateJobEnable(self.jobId, 1)
            self.job['enable'] = 1
            self.scheduledJob.resume()

    def abortJob(self):
        """
        中止作业
        :return:
        """
        if self.jobDoing:
            self.abortPending = True
        task = self.currentJobTask
        if task:
            task.breakFlag = True
            wake = getattr(task, '_wake', None)
            if callable(wake):
                wake()

    def stopJob(self, remove=False):
        """
        停止作业（适用于修改enable）
        :param remove: 是否删除作业，否一般用于禁用作业
        :return:
        """
        self.job['enable'] = 0
        if self.jobDoing:
            self.abortPending = True
        task = self.currentJobTask
        if task:
            task.breakFlag = True
            wake = getattr(task, '_wake', None)
            if callable(wake):
                wake()
        if remove:
            if self.scheduledJob is not None:
                try:
                    self.scheduledJob.remove()
                except JobLookupError:
                    pass
                except Exception as e:
                    logger = logging.getLogger()
                    logger.warning(G('stop_fail').format(str(e)))
                    logger.exception(e)
                self.scheduledJob = None
            self.scheduled = None
        else:
            if self.scheduledJob is not None:
                try:
                    self.scheduledJob.pause()
                except Exception as e:
                    logger = logging.getLogger()
                    logger.warning(G('disable_fail').format(str(e)))
                    logger.exception(e)
        if not remove:
            jobMapper.updateJobEnable(self.jobId, 0)
            jobMapper.updateJobTaskStatusByStatusAndJobId(self.jobId)
