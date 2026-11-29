from common.LNG import G
from mapper import jobGroupMapper

MAX_GROUP_NAME_LENGTH = 64


def normalizeGroupName(value):
    if not isinstance(value, str):
        raise ValueError(G('job_group_invalid_name'))
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_GROUP_NAME_LENGTH:
        raise ValueError(G('job_group_invalid_name'))
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(G('job_group_invalid_name'))
    return cleaned


def normalizeGroupId(value, allowNone=True):
    if value is None or value == '':
        if allowNone:
            return None
        raise ValueError(G('job_group_invalid'))
    if isinstance(value, bool):
        raise ValueError(G('job_group_invalid'))
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
    else:
        raise ValueError(G('job_group_invalid'))
    if parsed <= 0:
        raise ValueError(G('job_group_invalid'))
    return parsed


def normalizeGroupFilter(value):
    if value is None or value == '' or value == 'all':
        return None
    if value == 'ungrouped':
        return 'ungrouped'
    return normalizeGroupId(value, allowNone=False)


def normalizeJobIds(value, allowEmpty=True):
    if not isinstance(value, list):
        raise ValueError(G('job_group_invalid_jobs'))
    ids = []
    seen = set()
    for item in value:
        if isinstance(item, bool):
            raise ValueError(G('job_group_invalid_jobs'))
        if isinstance(item, int):
            parsed = item
        elif isinstance(item, str) and item.strip().isdigit():
            parsed = int(item.strip())
        else:
            raise ValueError(G('job_group_invalid_jobs'))
        if parsed <= 0:
            raise ValueError(G('job_group_invalid_jobs'))
        if parsed not in seen:
            seen.add(parsed)
            ids.append(parsed)
    if not allowEmpty and not ids:
        raise ValueError(G('job_group_invalid_jobs'))
    return ids


def _syncClientGroup(jobIds, groupId):
    from service.syncJob import jobService

    for jobId in jobIds:
        client = jobService.jobClientList.get(jobId)
        if client is not None and isinstance(client.job, dict):
            client.job['groupId'] = groupId


def overview(includeJobs=False):
    return jobGroupMapper.overview(includeJobs=includeJobs)


def create(req):
    if not isinstance(req, dict):
        raise ValueError(G('job_group_invalid_name'))
    name = normalizeGroupName(req.get('name'))
    return jobGroupMapper.create(name)


def rename(req):
    if not isinstance(req, dict):
        raise ValueError(G('job_group_invalid'))
    groupId = normalizeGroupId(req.get('id'), allowNone=False)
    name = normalizeGroupName(req.get('name'))
    return jobGroupMapper.rename(groupId, name)


def remove(req):
    from service.syncJob import jobService

    if not isinstance(req, dict):
        raise ValueError(G('job_group_invalid'))
    groupId = normalizeGroupId(req.get('id'), allowNone=False)
    with jobService._configLock:
        affected = jobGroupMapper.remove(groupId)
        _syncClientGroup(affected, None)
    return {'id': groupId, 'ungroupedJobs': len(affected)}


def assignJobs(req):
    from service.syncJob import jobService

    if not isinstance(req, dict):
        raise ValueError(G('job_group_invalid'))
    groupId = normalizeGroupId(req.get('groupId'), allowNone=True)
    jobIds = normalizeJobIds(req.get('jobIds'), allowEmpty=False)
    with jobService._configLock:
        updated = jobGroupMapper.assignJobs(jobIds, groupId)
        _syncClientGroup(updated, groupId)
    return {'groupId': groupId, 'jobIds': updated}


def setGroupJobs(req):
    from service.syncJob import jobService

    if not isinstance(req, dict):
        raise ValueError(G('job_group_invalid'))
    groupId = normalizeGroupId(req.get('id', req.get('groupId')), allowNone=False)
    jobIds = normalizeJobIds(req.get('jobIds'), allowEmpty=True)
    with jobService._configLock:
        changed = jobGroupMapper.setGroupJobs(groupId, jobIds)
        _syncClientGroup(changed['removed'], None)
        _syncClientGroup(changed['added'], groupId)
    return {'groupId': groupId, **changed}
