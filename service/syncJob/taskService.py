import json
import logging
import threading
import time

from common import commonUtils
from common.LNG import G
from common.fileRetryReason import renderReason
from mapper import jobLinkMapper, jobMapper
from service.syncJob import jobLinks
from service.notify import notifyService
from service.system import syncStats


def updateJobTaskStatus(taskId, status, errMsg=None, taskList=None, createTime=None, triggersLinks=False, notify=True,
                        taskSummary=None):
    """
    任务状态更新，任务完成后的操作，此处status一定大于1
    :param taskId: 任务id
    :param status: 状态码：0-等待中，1-进行中，2-成功，3-完成（部分失败），4-因重启而中止，5-超时，6-失败
    :param taskList: 任务列表
    :param createTime: 任务创建时间
    :param errMsg: 错误消息
    :return:
    """
    finished = time.time()
    duration = int(finished - createTime) if createTime is not None else None
    if triggersLinks and status in (2, 3):
        if jobLinkMapper.finishAndEnqueue(taskId, status, errMsg, int(finished)):
            try:
                jobLinks.dispatchDue()
            except Exception:
                logging.getLogger().exception(G('link_dispatch_failed'))
    else:
        jobMapper.updateJobTaskStatus(taskId, status, errMsg)
    notifyList = notifyService.getNotifyList(True) if notify else []
    contextExt = ''
    if taskSummary is not None:
        hours, minutes, seconds = commonUtils.convertSeconds(duration)
        durationText = G('hms').format(hours, minutes, seconds)
        sumSize = int(taskSummary.get('sumSize') or 0)
        contextExt = G('task_end_msg_content_ext').format(durationText, commonUtils.convertBytes(sumSize))
        successNum = int(taskSummary.get('successNum') or 0)
        failNum = int(taskSummary.get('failNum') or 0)
        otherNum = int(taskSummary.get('otherNum') or 0)
        taskNum = {
            'waitNum': 0,
            'runningNum': 0,
            'successNum': successNum,
            'failNum': failNum,
            'otherNum': otherNum,
            'allNum': successNum + failNum + otherNum,
            'duration': duration,
            'sumSize': sumSize
        }
    elif taskList is not None:
        hours, minutes, seconds = commonUtils.convertSeconds(duration)
        durationText = G('hms').format(hours, minutes, seconds)
        sumSize = sum(item['fileSize'] for item in taskList[2] if item['fileSize'] is not None)
        contextExt = G('task_end_msg_content_ext').format(durationText, commonUtils.convertBytes(sumSize))
        taskNum = {
            'waitNum': 0,
            'runningNum': 0,
            'successNum': len(taskList[2]),
            'failNum': len(taskList[7]),
            'otherNum': len(taskList[-1]),
            'allNum': len(taskList[2]) + len(taskList[7]) + len(taskList[-1]),
            'duration': duration,
            'sumSize': sumSize
        }
    else:
        taskNum = getCuTaskNum(taskId)
    taskNum['endTime'] = int(finished)
    jobMapper.updateJobTaskNumMany([{
        'taskId': taskId,
        'taskNum': json.dumps(taskNum)
    }])
    if taskSummary is not None:
        try:
            syncStats.reportCounts(taskSummary.get('statsFiles', 0), taskSummary.get('statsBytes', 0))
        except Exception:
            pass  # Optional statistics must never interrupt completion or produce a task log.
    elif taskList is not None:
        try:
            syncStats.report(taskList[2])
        except Exception:
            pass  # Optional statistics must never interrupt completion or produce a task log.
    statusName = G('task_status')[status]
    if notifyList:
        job = jobMapper.getJobByTaskId(taskId)
        # 无需同步标识
        needNotSync = False
        if status == 2 and taskNum['allNum'] == 0:
            needNotSync = True
            statusName = G('task_status')[8]
        if job['remark']:
            statusName = f"{job['remark']}: {statusName}"
        title = G('task_end_msg_title').format(statusName)
        content = G('task_end_msg_content').format(
            job['srcPath'], job['dstPath'].replace(':', '、'), taskNum['allNum'], taskNum['successNum'],
            taskNum['failNum'])
        if createTime is not None:
            content = content + contextExt
        if 3 < status < 6 or status == 7:
            content += G('task_end_msg_error').format(statusName)
        elif status == 6 and errMsg is not None:
            content += G('task_end_msg_error').format(errMsg)
        hasFailure = status in (3, 5, 6) or taskNum['failNum'] > 0
        for notify in notifyList:
            if notify.get('onlyFailed') and not hasFailure:
                continue
            try:
                notifyService.sendNotify(notify, title, content, needNotSync)
            except Exception as e:
                logger = logging.getLogger()
                logger.error(G('notify_error').format(str(e)))


def getTaskList(req):
    """
    任务列表
    :param req: {
        'id': 1,
        'pageSize': 1,
        'pageNum': 2
    }
    :return: {id, jobId, status, runTime, createTime}
    """
    jobTaskList = jobMapper.getJobTaskList(req)
    completed = [item['id'] for item in jobTaskList['dataList'] if item['status'] > 1]
    fileStats = {taskId: {} for taskId in completed}
    for row in jobMapper.getTaskFileStats(completed):
        fileStats[row['taskId']][row['operation']] = {'count': row['num'], 'size': row['bytes']}
    # 需要更新任务数的列表（适配旧版本）
    needUpdateList = []
    for item in jobTaskList['dataList']:
        renderReason(item)
        if item['taskNum']:
            taskNum = json.loads(item['taskNum'])
        else:
            taskNum = getCuTaskNum(item['id'])
            if item['status'] > 1:
                needUpdateList.append({
                    'taskId': item['id'],
                    'taskNum': json.dumps(taskNum)
                })
        for k, v in taskNum.items():
            item[k] = v
        if item['id'] in fileStats:
            item['fileStats'] = fileStats[item['id']]
            start = item['runTime'] or item['createTime']
            if start is not None:
                if item.get('endTime') is None and item.get('duration') is not None:
                    item['endTime'] = start + item['duration']
                elif item.get('duration') is None and item.get('endTime') is not None:
                    item['duration'] = max(0, item['endTime'] - start)
    if needUpdateList:
        updateThread = threading.Thread(target=jobMapper.updateJobTaskNumMany, args=(needUpdateList,))
        updateThread.start()
    return jobTaskList


def getCuTaskNum(taskId):
    return {
        'waitNum': jobMapper.getJobTaskCountByStatus(taskId, 0),
        'runningNum': jobMapper.getJobTaskCountByStatus(taskId, 1),
        'successNum': jobMapper.getJobTaskCountByStatus(taskId, 2),
        'failNum': jobMapper.getJobTaskCountByStatus(taskId, 7),
        'otherNum': jobMapper.getJobTaskCountByOther(taskId),
        'allNum': jobMapper.getJobTaskCountByAll(taskId)
    }


def removeTask(taskId):
    """
    删除任务
    :param taskId:
    :return:
    """
    jobMapper.deleteJobTaskByTaskId(taskId)


def getTaskItemList(req):
    """
    任务详情列表
    :param req: {
        'taskId': 1,
        'pageSize': 1,
        'pageNum': 2
    }
    :return:
    """
    result = jobMapper.getJobTaskItemList(req)
    for row in result['dataList'] if isinstance(result, dict) else result:
        renderReason(row)
    return result
