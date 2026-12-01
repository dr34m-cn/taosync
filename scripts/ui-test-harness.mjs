// Build web first: npm --prefix web run build
// Shared Playwright fixture server and page setup for UI verification scripts.
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const time = (date) => Date.parse(`${date}+08:00`) / 1000;
const now = time('2026-11-14T10:28:00');
const GiB = 1024 ** 3;
const MiB = 1024 ** 2;
const user = { id: 1, userName: '桃桃爸爸', createTime: time('2026-01-01T09:00:00') };
const engines = [
  { id: 1, engineType: 'taosync', displayName: 'TaoSync', remark: '家庭数据中心', directoryCount: 5 },
  { id: 2, engineType: 'alist', userName: '家庭云盘', url: 'http://192.168.1.20:5244', remark: '家庭照片与旅行影像' },
  { id: 3, engineType: 'alist', userName: '工作资料库', url: 'http://192.168.1.30:5244', remark: '项目文档与设计素材' },
  { id: 4, engineType: 'alist', userName: '异地备份', url: 'https://家庭备份.example.com', remark: '每晚定时归档' },
];
const mounts = [
  { id: 11, name: '家庭相册', driverType: 'local', config: { root_path: 'D:\\家庭资料\\照片' } },
  { id: 12, name: '家庭备份', driverType: 'smb', config: { host: '192.168.1.10', port: 445, share: '家庭备份', root_path: '/相册', domain: '', username: '备份用户', password: '' }, secretState: { password: true } },
  { id: 13, name: '远程归档', driverType: 'sftp', config: { host: '192.168.1.50', port: 22, username: '归档用户', root_path: '/资料归档', timeout: 30, auth_type: 'password', password: '', host_key_fingerprint: '' }, secretState: { password: true } },
  { id: 14, name: '影像资料', driverType: 'ftp', config: { host: '192.168.1.60', port: 21, username: '影像管理员', root_path: '/旅行影像', passive: true, tls: true, password: '' }, secretState: { password: true } },
  { id: 15, name: '阿里云相册', driverType: 'aliyun', config: { auth_mode: 'service', auth_service_url: '', drive_type: 'resource', root_folder_id: 'root', remove_way: 'trash' }, secretState: { refresh_token: true, refresh_proof: true } },
];
const jobSpecs = [
  ['家庭相册备份', '/家庭相册/桃桃成长', '/家庭备份/桃桃成长:/阿里云相册/桃桃成长', 0, 1, 0],
  ['旅行影像归档', '/影像资料/秋日旅行', '/远程归档/旅行影像', 0, 1, 1],
  ['工作文档同步', '/工作资料/项目文档', '/家庭备份/工作文档', 1, 1, 0],
  ['摄影素材整理', '/影像资料/待整理', '/家庭备份/精选素材', 2, 1, 2],
  ['设计资料备份', '/设计资料/品牌视觉', '/异地备份/设计资料', 0, 1, 1],
  ['家庭录像归档', '/家庭相册/周末时光', '/家庭备份/家庭录像', 0, 1, 0],
  ['旧照片整理', '/家庭相册/旧时光', '/远程归档/旧照片', 0, 0, 2],
  ['学习资料同步', '/学习资料/阅读笔记', '/家庭备份/学习资料', 1, 1, 0],
];
const jobs = jobSpecs.map(([remark, srcPath, dstPath, method, enable, isCron], i) => ({
  id: i + 1, alistId: [2, 7].includes(i) ? 3 : i === 4 ? 4 : 1, remark, srcPath, dstPath, method, enable, isCron,
  sourceMode: 0, useCacheT: 1, scanIntervalT: 1, useCacheS: 0, scanIntervalS: 0,
  interval: i === 0 ? 60 : 1440, exclude: '临时文件/:*.缓存', minFileSize: 1024, maxFileSize: 8 * GiB,
  year: null, month: null, day: null, week: null, day_of_week: null, hour: '2', minute: '0', second: '0', start_date: null, end_date: null,
  createTime: now - 86400 * (24 - i),
  lastTask: { id: 208 - i, status: i === 0 ? 1 : i === 4 ? 3 : 2, allNum: 128 - i * 7, successNum: i === 0 ? 86 : i === 4 ? 97 : 128 - i * 7, failNum: i === 4 ? 3 : 0, otherNum: 0, duration: 76 + i * 35, createTime: now - 1800 - i * 3600 },
}));
Object.assign(jobs[0].lastTask, { duration: 780, createTime: now - 780 });
const names = ['秋日公园合影.jpg', '桃桃的生日愿望.mp4', '第一次骑自行车.mp4', '周末野餐时光.jpg', '幼儿园运动会.mp4', '海边的晚霞.jpg', '成长相册封面.jpg', '亲子阅读记录.pdf', '露营星空合影.jpg', '家庭旅行手账.pdf'];
const files = names.map((fileName, i) => ({
  id: 3001 + i, fileName, fileSize: [12, 628, 382, 8, 942, 16, 6, 4, 18, 9][i] * MiB,
  srcPath: `/家庭相册/桃桃成长/${fileName}`, dstPath: `/家庭备份/桃桃成长/${fileName}`,
  createTime: now - 780 + i * 8, status: [2, 1, 1, 2, 0, 2, 2, 7, 2, 2][i],
  type: 0, isPath: false, progress: i === 1 ? 68 : 42,
  errMsg: i === 7 ? '目标目录暂时不可用，请检查存储连接后重试' : '',
}));
const albums = ['周末公园', '秋日露营', '海边旅行', '亲子手工', '成长记录', '生日派对', '家庭聚餐', '运动时光'];
for (let i = 0; i < 118; i++) {
  const video = i % 5 === 0;
  const fileName = `${albums[i % albums.length]}_${String(i + 1).padStart(2, '0')}.${video ? 'mp4' : 'jpg'}`;
  files.push({
    id: 3011 + i, fileName, fileSize: (video ? 256 : 12) * MiB, type: 0, isPath: false,
    srcPath: `/家庭相册/桃桃成长/${fileName}`, dstPath: `/家庭备份/桃桃成长/${fileName}`,
    createTime: now - 700 + i * 4, status: i < 80 ? 2 : 0, progress: 0, errMsg: '',
  });
}
const tasks = Array.from({ length: 8 }, (_, i) => ({
  id: 208 - i, status: i === 0 ? 1 : i === 4 ? 3 : 2,
  allNum: i === 0 ? 128 : 42 + i * 11, successNum: i === 0 ? 86 : i === 4 ? 83 : 42 + i * 11,
  failNum: i === 4 ? 3 : 0, otherNum: 0, createTime: now - 780 - i * 86400,
}));
const notifications = [
  { id: 1, enable: 1, method: 1, params: JSON.stringify({ sendKey: '演示通知密钥', notSendNull: 1 }) },
  { id: 2, enable: 1, method: 2, params: JSON.stringify({ url: 'https://通知.example.com/家庭备份', notSendNull: 1 }) },
  { id: 3, enable: 0, method: 3, params: JSON.stringify({ corpid: '家庭资料中心', agentid: '备份助手', corpsecret: '演示密钥', touser: '相册管理员', notSendNull: 1 }) },
  { id: 4, enable: 1, method: 4, params: JSON.stringify({ url: 'https://通知.example.com/归档提醒', notSendNull: 1 }) },
  { id: 5, enable: 0, method: 0, params: JSON.stringify({ url: 'https://通知.example.com/同步消息', method: 'POST', contentType: 'application/json', titleName: '标题', contentName: '内容', needContent: true, notSendNull: 1 }) },
];

function paginate(list, params) {
  const start = (Number(params.get('pageNum') || 1) - 1) * Number(params.get('pageSize') || 10);
  return { dataList: list.slice(start, start + Number(params.get('pageSize') || 10)), count: list.length };
}

function mockData(url, body, tick) {
  const params = url.searchParams;
  if (url.pathname === '/svr/user') return user;
  if (url.pathname === '/svr/settings') return { task_save: 0, timeout: 72, source_full_scan_days: 15, anonymous_stats: true, aliyun_auth_server: 'https://taoapi.dr34m.cn' };
  if (url.pathname === '/svr/settings/update') return { supported: true, architecture: 'AMD64', target: 'windows-amd64', maxBytes: 256 * MiB, container: false, result: {} };
  if (url.pathname === '/svr/settings/api-key') return { enabled: false };
  if (url.pathname === '/svr/settings/https') return { enabled: false, configured: false, autoStart: false, port: 8025 };
  if (url.pathname === '/svr/alist') {
    if (params.has('path')) {
      const names = params.get('path') === '/' ? mounts.map(x => x.name) : ['桃桃成长', '家庭旅行', '周末时光', '精选照片', '成长记录'];
      return names.map(name => ({ path: name, leaf: params.get('path').split('/').filter(Boolean).length >= 2 }));
    }
    return engines;
  }
  if (url.pathname === '/svr/notify') return notifications;
  if (url.pathname === '/svr/storage') {
    const action = params.get('action') || body?.action;
    if (action === 'localBrowse') return {
      path: 'D:\\家庭资料', parent: 'D:\\', roots: [{ name: '系统盘', path: 'C:\\' }, { name: '资料盘', path: 'D:\\' }],
      directories: ['照片', '旅行影像', '工作文档', '学习资料', '家庭录像', '设计素材'].map(name => ({ name, path: `D:\\家庭资料\\${name}` })),
    };
    if (action === 'smbDiscover') return [
      { name: '家庭存储中心', address: '192.168.1.10' }, { name: '客厅影音服务器', address: '192.168.1.20' }, { name: '书房工作站', address: '192.168.1.30' },
    ];
    if (action === 'smbShares') return ['家庭备份', '旅行影像', '工作资料', '公共文档'].map(name => ({ name, comment: `${name}共享目录` }));
    if (action === 'sftpTest') return { rootPath: '/资料归档', directories: [] };
    if (action === 'sftpBrowse') return { path: body.path, directories: ['家庭相册', '旅行影像', '工作文档'].map(name => ({ name, path: `${body.path}/${name}`, leaf: false })) };
    if (!action) return mounts;
  }
  if (url.pathname === '/svr/job') {
    if (params.has('taskId')) {
      let result = files;
      if (params.has('status')) result = result.filter(x => x.status === Number(params.get('status')));
      if (params.has('type')) result = result.filter(x => x.type === Number(params.get('type')));
      return paginate(result, params);
    }
    if (params.has('current')) {
      if (params.get('id') !== '1') return null;
      if (params.has('status')) return files.filter(x => x.status === Number(params.get('status')));
      // Each response advances equally in both viewports so transfer rates remain meaningful.
      return {
        id: 208, scanFinish: true, createTime: now - 780, firstSync: now - 768, duration: 780 + tick,
        num: { wait: 39, running: 2, success: 86, fail: 1, other: 0 },
        size: Object.fromEntries([['wait', 0], ['running', 1], ['success', 2], ['fail', 7], ['other', 4]].map(([key, status]) => [key, files.filter(x => x.status === status).reduce((sum, file) => sum + file.fileSize, 0)])),
        doingTask: files.filter(x => x.status === 1).map(file => ({ ...file, progress: Math.min(99, file.progress + tick) })),
      };
    }
    if (params.has('id')) return paginate(params.get('id') === '1' ? tasks : tasks.slice(1), params);
    return paginate(jobs, params);
  }
  throw new Error(`Unhandled demo request: ${url.pathname} ${url.search}`);
}

export async function createDemoServer() {
  const dist = path.join(root, 'web', 'dist');
  const version = (await readFile(path.join(root, 'version.txt'), 'utf8')).split(/\r?\n/)[0];
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.jpg': 'image/jpeg', '.ttf': 'font/ttf' };
  const server = http.createServer(async (request, response) => {
    try {
      const relative = decodeURIComponent(new URL(request.url, 'http://localhost').pathname);
      const file = path.resolve(dist, `.${relative === '/' ? '/index.html' : relative}`);
      if (!file.startsWith(`${dist}${path.sep}`)) throw new Error('Invalid path');
      response.setHeader('Content-Type', types[path.extname(file)] || 'application/octet-stream');
      const content = await readFile(file);
      // Release builds stamp this token in CI; serve the same version locally.
      response.end(path.extname(file) === '.js' ? content.toString('utf8').replaceAll('__version_placeholder__', version) : content);
    } catch {
      response.writeHead(404).end();
    }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  return { url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise(resolve => server.close(resolve)) };
}

export async function preparePage(browser, url, mobile, language = 'zh-CN') {
  const context = await browser.newContext({
    viewport: mobile ? { width: 440, height: 956 } : { width: 1920, height: 1080 },
    deviceScaleFactor: mobile ? 3 : 1, isMobile: mobile, hasTouch: mobile,
    locale: language, timezoneId: 'Asia/Shanghai', colorScheme: 'light', reducedMotion: 'reduce',
  });
  await context.addInitScript(({ user, language }) => {
    localStorage.setItem('lang', language);
    localStorage.setItem('vueuse-color-scheme', 'light');
    localStorage.setItem('app', JSON.stringify({ user, login: null }));
  }, { user, language });
  const errors = [];
  let tick = 0;
  await context.route('**/*', async route => {
    const request = route.request();
    const target = new URL(request.url());
    if (target.origin !== url) {
      errors.push(`External request blocked: ${target.origin}`);
      return route.abort();
    }
    if (!target.pathname.startsWith('/svr/')) return route.continue();
    try {
      const body = request.method() === 'POST' ? request.postDataJSON() : null;
      const readOnlyAction = target.pathname === '/svr/storage' && ['smbShares', 'sftpTest', 'sftpBrowse'].includes(body?.action);
      assert.ok(request.method() === 'GET' || readOnlyAction, 'Verification fixture must not submit unhandled mutations');
      if (target.searchParams.has('current') && !target.searchParams.has('status')) tick++;
      const data = mockData(target, body, tick);
      return route.fulfill({ json: { code: 200, msg: '操作成功', data } });
    } catch (error) {
      errors.push(error.message);
      return route.fulfill({ status: 500, json: { code: 500, msg: '演示接口未配置' } });
    }
  });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  return { context, page, errors, mobile, url };
}
