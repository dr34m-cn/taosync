import request from "@/utils/request";

export function getJobGroups(params) {
  return request({ url: '/job/groups', method: 'get', params, headers: { isMask: false } });
}

export function addJobGroup(data) {
  return request({ url: '/job/groups', method: 'post', data, headers: { isMask: false } });
}

export function updateJobGroup(data) {
  return request({ url: '/job/groups', method: 'put', data, headers: { isMask: false } });
}

export function deleteJobGroup(data) {
  return request({ url: '/job/groups', method: 'delete', data, headers: { isMask: false } });
}

export function getJobLinks(params) {
  return request({ url: '/job/links', method: 'get', params, headers: { isMask: false } });
}

export function addJobLink(data) {
  return request({ url: '/job/links', method: 'post', data, headers: { isMask: false } });
}

export function updateJobLink(data) {
  return request({ url: '/job/links', method: 'put', data, headers: { isMask: false } });
}

export function deleteJobLinkData(data) {
  return request({ url: '/job/links', method: 'delete', data, headers: { isMask: false } });
}

export function alistGet() {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "get",
  });
}

export function alistGetPath(alistId, path) {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "get",
    params: {
      alistId,
      path,
    },
  });
}

export function alistCreateDirectory(alistId, parent, name) {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "post",
    data: { action: "mkdir", alistId, parent, name },
  });
}

export function alistPost(data) {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function alistPut(data) {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "put",
    data,
  });
}

export function alistDelete(id) {
  return request({
    url: "/alist",
    headers: { isMask: false },
    method: "delete",
    data: { id },
  });
}

export function storageGet(engineId) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "get",
    params: { engineId },
  });
}

export function storageLocalBrowse(path) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "get",
    params: {
      action: "localBrowse",
      ...(path ? { path } : {}),
    },
  });
}

export function storageSmbDiscover() {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "get",
    params: { action: "smbDiscover" },
  });
}

export function storageSmbShares(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data: {
      action: "smbShares",
      ...data,
    },
  });
}

export function storageSftpTest(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function storageS3Test(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function storageWebDavTest(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function storageFolder(data) {
  return request({ url: '/storage', method: 'post', headers: { isMask: false }, data });
}

export function storageAliyunAuthStart(engineId) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data: { action: "aliyunAuthStart", engineId },
  });
}

export function storageAliyunAuthPoll(engineId, handle) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data: { action: "aliyunAuthPoll", engineId, handle },
  });
}

export function storagePost(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function storagePut(data) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "put",
    data,
  });
}

export function storageDelete(id) {
  return request({
    url: "/storage",
    headers: { isMask: false },
    method: "delete",
    data: { id },
  });
}

export function jobPost(data) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "post",
    data,
  });
}

export function jobGetJob(params) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "get",
    params,
  });
}

export function jobPut(data) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "put",
    data,
  });
}

export function jobDelete(data) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "delete",
    data,
  });
}

export function jobGetTaskCurrent(data) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "get",
    params: {
      ...data,
      current: 1,
    },
  });
}

export function jobGetTask(params) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "get",
    params,
  });
}

export function jobDeleteTask(taskId) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "delete",
    data: { taskId },
  });
}

export function jobGetTaskItem(params) {
  return request({
    url: "/job",
    headers: { isMask: false },
    method: "get",
    params,
  });
}
