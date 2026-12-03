// 在 Node 中加载固定版本 AirScript，复用其任务函数，通过父进程访问官方接口。
const fs = require('node:fs');
const vm = require('node:vm');
const crypto = require('node:crypto');

function readLine() {
  const bytes = [];
  const byte = Buffer.alloc(1);
  while (fs.readSync(0, byte, 0, 1, null)) {
    if (byte[0] === 10) return JSON.parse(Buffer.from(bytes).toString());
    bytes.push(byte[0]);
  }
  throw new Error('transport closed');
}
function request(url, options = {}) {
  fs.writeSync(1, JSON.stringify({type: 'request', url, options}) + '\n');
  const result = readLine();
  if (result.error) throw new Error(result.error);
  return result.data;
}
const quiet = new Proxy({}, {get: () => () => {}});
const upstream = vm.createContext({console: quiet});
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), upstream, {timeout: 5000});
const api = upstream.createApi({get: request});
const task = {
  api, logger: quiet,
  md5: text => crypto.createHash('md5').update(text).digest('hex'),
  sleep: ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms),
};
try {
  const brief = api.getUserBriefInfo();
  if (String(brief.res_code) !== '0' || !brief.sessionKey) {
    fs.writeSync(1, JSON.stringify({type: 'done', login: false}) + '\n');
  } else {
    api.getListGrow();
    request('https://cloud.189.cn/api/portal/getUserSizeInfo.action');
    if (process.argv[3] !== 'family-only') {
      upstream.signIn(task);
      upstream.drawPrizeTask(task);
    }
    const familyEnabled = process.env.TIANYI_FAMILY === 'true' || process.argv[3] === 'family-only';
    if (familyEnabled) {
      const token = upstream.getAccessToken(task, brief.sessionKey);
      if (token && token.accessToken) upstream.signInFamily(task, token.accessToken);
    }
    api.getListGrow();
    request('https://cloud.189.cn/api/portal/getUserSizeInfo.action');
    fs.writeSync(1, JSON.stringify({type: 'done', login: true, family_enabled: familyEnabled}) + '\n');
  }
} catch {
  fs.writeSync(1, JSON.stringify({type: 'done', failed: true}) + '\n');
}
