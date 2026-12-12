"""
@Author：dr34m
@Date  ：2024/7/10 12:10 
"""
from concurrent.futures import ThreadPoolExecutor
import datetime

from tornado.concurrent import run_on_executor
from tzlocal import get_localzone

from common import commonService
from common.LNG import G
from service.system import apiKey

from controller.baseController import BaseHandler, handle_request
from service.alist import alistService
from service.storage import storageService
from service.storage import discoveryService
from service.syncJob import jobClient, jobGroups, jobLinks, jobService, taskService
from mapper import jobLinkMapper


def _resolve_scheduler_timezone():
    tz = None
    try:
        scheduler = getattr(jobClient, '_scheduler', None)
        if scheduler is not None:
            tz = getattr(scheduler, 'timezone', None)
    except Exception:
        tz = None
    if tz is None:
        tz = get_localzone()
    if tz is None:
        return None
    name = getattr(tz, 'key', None) or getattr(tz, 'zone', None)
    if not name and isinstance(tz, datetime.timezone):
        name = str(tz)
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not cleaned or cleaned.lower() == 'local':
        return None
    return cleaned


class JobGroups(BaseHandler):
    executor = ThreadPoolExecutor(2)

    @run_on_executor
    @handle_request
    def get(self, req):
        includeJobs = str(req.get('includeJobs', '')).lower() in ('1', 'true')
        return jobGroups.overview(includeJobs=includeJobs)

    @run_on_executor
    @handle_request
    def post(self, req):
        return jobGroups.create(req)

    @run_on_executor
    @handle_request
    def put(self, req):
        action = req.get('action')
        if action == 'assignJobs':
            return jobGroups.assignJobs(req)
        if action == 'setGroupJobs':
            return jobGroups.setGroupJobs(req)
        if action in (None, 'rename'):
            return jobGroups.rename(req)
        raise ValueError(G('job_group_invalid_action'))

    @run_on_executor
    @handle_request
    def delete(self, req):
        return jobGroups.remove(req)


class JobLinks(BaseHandler):
    executor = ThreadPoolExecutor(2)

    @run_on_executor
    @handle_request
    def get(self, req):
        if 'id' in req:
            return jobLinks.history(int(req['id']), max(1, int(req.get('page', 1))))
        return jobLinkMapper.overview()

    @run_on_executor
    @handle_request
    def post(self, req):
        return jobLinks.create(req)

    @run_on_executor
    @handle_request
    def put(self, req):
        return jobLinks.update(req)

    @run_on_executor
    @handle_request
    def delete(self, req):
        if req.get('action') == 'clearAllLogs':
            jobLinkMapper.clear()
        elif req.get('action') == 'clearLogs':
            jobLinkMapper.clear(int(req['id']))
        elif req.get('action') == 'remove':
            jobLinks.remove(int(req['id']))
        else:
            raise ValueError(G('link_invalid_action'))


class Alist(BaseHandler):
    # 浏览目录可能较慢（远端网盘、OpenList 本地存储等），多线程避免一个引擎阻塞其他引擎（#218）
    executor = ThreadPoolExecutor(8)

    @run_on_executor
    @handle_request
    def get(self, req):
        if 'alistId' in req and 'path' in req:
            return alistService.getChildPath(int(req['alistId']), req['path'])
        return alistService.getClientList()

    @run_on_executor
    @handle_request
    def post(self, req):
        if req.get('action') == 'mkdir':
            return alistService.createDirectory(req['alistId'], req['parent'], req['name'])
        alistService.addClient(req)

    @run_on_executor
    @handle_request
    def put(self, req):
        alistService.updateClient(req)

    @run_on_executor
    @handle_request
    def delete(self, req):
        alistService.removeClient(req['id'])


class Storage(BaseHandler):
    executor = ThreadPoolExecutor(4)

    @run_on_executor
    @handle_request
    def get(self, req):
        action = req.get('action')
        if action == 'localBrowse':
            return discoveryService.localBrowse(req.get('path'))
        if action == 'smbDiscover':
            return discoveryService.smbDiscover()
        if action is not None:
            raise ValueError('unknown storage action')
        if 'types' in req:
            return storageService.getSupportedDrivers()
        return storageService.getMountList(req['engineId'])

    @run_on_executor
    @handle_request
    def post(self, req):
        action = req.get('action')
        if action == 'aliyunAuthStart':
            from service.storage import aliyunAuth
            return aliyunAuth.start(req['engineId'])
        if action == 'aliyunAuthPoll':
            from service.storage import aliyunAuth
            return aliyunAuth.poll(req['engineId'], req['handle'])
        if action == 'sftpTest':
            return storageService.testSftp(req)
        if action == 'sftpBrowse':
            return storageService.browseSftp(req)
        if action == 's3Test':
            return storageService.testS3(req)
        if action == 'webdavTest':
            return storageService.testWebDav(req)
        if action in ('aliyunBrowse', 'aliyunMkdir'):
            return storageService.browseAliyun(req, create=action == 'aliyunMkdir')
        if action in ('remoteBrowse', 'remoteMkdir'):
            return storageService.remoteFolder(req, create=action == 'remoteMkdir')
        if action in ('fileList', 'fileMove', 'fileRename', 'fileTask', 'fileCancel'):
            return storageService.cloudFileOperation(req)
        if action == 'smbShares':
            return storageService.discoverSmbShares(req)
        if action is not None:
            raise ValueError('unknown storage action')
        return storageService.addMount(req)

    @run_on_executor
    @handle_request
    def put(self, req):
        storageService.updateMount(req)

    @run_on_executor
    @handle_request
    def delete(self, req):
        storageService.removeMount(req['id'])


class Job(BaseHandler):
    executor = ThreadPoolExecutor(4)

    def authenticated_user(self):
        key = self.request.headers.get('Authorization', '')
        if not key.startswith('tx-'):
            return super().authenticated_user()
        if self.request.method == 'PUT':
            try:
                req = commonService.get_post_data(self)
            except (UnicodeError, ValueError):
                return None
            if isinstance(req, dict) and req.get('pause', False) is None and req.keys() <= {'pause', 'id'}:
                return apiKey.resolveUser(key, scope='execute')
        return None

    @run_on_executor
    @handle_request
    def get(self, req):
        if 'id' in req:
            if 'current' in req:
                return jobService.getJobCurrent(
                    req['id'],
                    req.get('status', None),
                    pageNum=req.get('pageNum', None),
                    pageSize=req.get('pageSize', None),
                )
            return taskService.getTaskList(req)
        elif 'taskId' in req:
            return jobService.getTaskDetails(req)
        result = jobService.getJobList(req)
        if isinstance(result, dict):
            try:
                scheduler_tz = _resolve_scheduler_timezone()
                if scheduler_tz:
                    result['schedulerTimezone'] = scheduler_tz
            except Exception:
                pass
        return result

    @run_on_executor
    @handle_request
    def post(self, req):
        if 'id' in req:
            jobService.editJobClient(req)
        else:
            jobService.addJobClient(req)

    @run_on_executor
    @handle_request
    def put(self, req):
        if req.get('action') == 'retryAll':
            return jobService.retryFiles(req['taskId'])
        if req.get('action') == 'retryFile':
            return jobService.retryFile(req['taskId'], req['itemId'])
        if req['pause'] is None:
            if 'id' in req:
                # 手动执行作业
                jobService.doJobManual(req['id'])
            elif 'groupId' in req:
                jobService.doAllJobManual(req['groupId'])
            else:
                # 手动执行所有作业
                jobService.doAllJobManual()
        elif req['pause'] is True:
            # 禁用作业
            if 'abort' in req:
                jobService.abortJob(req['id'])
            elif 'id' in req:
                jobService.pauseJob(req['id'])
            elif 'groupId' in req:
                jobService.pauseAllJob(req['groupId'])
            else:
                jobService.pauseAllJob()
        else:
            # 启用作业
            if 'id' in req:
                jobService.continueJob(req['id'])
            elif 'groupId' in req:
                jobService.continueAllJob(req['groupId'])
            else:
                jobService.continueAllJob()

    @run_on_executor
    @handle_request
    def delete(self, req):
        if 'id' in req:
            jobService.removeJobClient(req['id'])
        elif 'taskId' in req:
            taskService.removeTask(req['taskId'])
