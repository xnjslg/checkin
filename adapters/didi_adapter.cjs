// 调用固定 hudiemon/didi 的原始模块；校验登录、限制已核对动作并保存脱敏回执。
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');
const {spawnSync} = require('node:child_process');

const ROOT = path.resolve(__dirname, '..');
const HASHES = {
  'index.js': '36ac826ec25f2ad0c08d7b2e38478a4a40e4d7f333e048f6221b414ece5168a9',
  'yqds.js': '2929ddd3d80dde39cd10d978e928044147eccb0e5b8589c781f2a62fc9a5622e',
};
const READS = new Set([
  'api.didi.cn/webx/chapter/product/init',
  'ut.xiaojukeji.com/ut/welfare/api/home/getBubble',
  'ut.xiaojukeji.com/ut/welfare/api/home/divideData',
  'game.xiaojukeji.com/api/game/coaster/hall',
  'game.xiaojukeji.com/api/game/mission/get',
]);
const WRITES = new Set([
  'union.didi.cn/api/v1.0/reward/receive',
  'ut.xiaojukeji.com/ut/welfare/api/action/dailySign',
  'ut.xiaojukeji.com/ut/welfare/api/action/clickBubble',
  'ut.xiaojukeji.com/ut/welfare/api/action/divideReward',
]);
const day = () => new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Shanghai'}).format(new Date());
const digest = value => crypto.createHash('sha256').update(value).digest('hex');

function loadUpstream(file, auth, adapter) {
  let source = fs.readFileSync(file, 'utf8');
  const name = path.basename(file);
  if (digest(source) !== HASHES[name]) throw new Error('upstream_hash_mismatch');
  const marker = name === 'index.js'
    ? "((()=>{'use strict';var _0x5766fa=_0x55a50d;"
    : '_0x30db39(0x6d2)';
  const replacement = name === 'index.js'
    ? "((()=>{global.__upstreamRequire=_0x5e2c17;return;var _0x5766fa=_0x55a50d;"
    : '(global.__upstreamRequire=_0x30db39)';
  if (source.split(marker).length !== 2) throw new Error('upstream_entry_changed');
  source = source.replace(marker, replacement);
  const context = {Buffer, TextEncoder, TextDecoder, URL, URLSearchParams, setTimeout, clearTimeout,
    setImmediate, clearImmediate, console: {log() {}, error() {}, warn() {}},
    process: {env: {}, version: process.version, versions: process.versions, platform: process.platform,
      nextTick: process.nextTick.bind(process)},
    require: name => {
      if (!['assert', 'crypto', 'events', 'fs', 'http', 'https', 'os', 'path', 'stream', 'tty', 'url', 'util', 'zlib'].includes(name))
        throw new Error('unexpected_dependency');
      return require('node:' + name);
    }};
  context.global = context;
  vm.runInNewContext(source, context, {timeout: 5000, filename: name});
  const upstream = context.__upstreamRequire;
  context.token = auth.token;
  // 使用实际页面位置；未获得位置时留空，不沿用上游硬编码的北京坐标。
  if (name === 'index.js') upstream(0x132b).getLocationInfo = () => auth.location || {cityId: '', lat: '', lng: ''};
  upstream(0x11a9).defaults.adapter = adapter;
  if (name === 'index.js') upstream(0x2000).request.interceptors.request.use(config => {
    // 原领券模块未调用 getLocationInfo，需要把用户选择的城市同步给领券请求。
    config.data = {...(auth.location || {}), ...(config.data || {})};
    return config;
  });
  return upstream;
}

function savePrivate(file, value) {
  fs.mkdirSync(path.dirname(file), {recursive: true, mode: 0o700});
  fs.writeFileSync(file + '.tmp', JSON.stringify(value, null, 2) + '\n', {mode: 0o600});
  fs.renameSync(file + '.tmp', file);
}

function makeTransport(auth, journalFile, readonly = false, network = fetch) {
  const journal = fs.existsSync(journalFile) ? JSON.parse(fs.readFileSync(journalFile, 'utf8')) : {};
  const calls = [], raw = [];
  let uncertain = Object.values(journal).includes('pending');
  async function adapter(config) {
    const url = new URL(config.url, config.baseURL);
    // 养券大师上游写的是 HTTP；仅通过同一官方主机的 HTTPS 请求。
    url.protocol = 'https:';
    const endpoint = url.host + url.pathname;
    if (!READS.has(endpoint) && !WRITES.has(endpoint)) throw new Error('unapproved_action');
    for (const [key, value] of Object.entries(config.params || {})) url.searchParams.set(key, value);
    const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data || {};
    const write = WRITES.has(endpoint);
    const identity = [day(), endpoint, body.prod_key, body.dsi, body.cycle_id, body.task_id, body.activity_id];
    if (endpoint === 'union.didi.cn/api/v1.0/reward/receive') identity.push(body.cityId, body.lat, body.lng);
    const key = digest(JSON.stringify(identity));
    const record = {endpoint, write, ...(body.prod_key ? {business: body.prod_key} : {})};
    calls.push(record);
    if (write && (readonly || uncertain || journal[key])) {
      record.state = readonly ? 'readonly' : uncertain ? 'previous_request_unconfirmed'
        : ['accepted', 'already'].includes(journal[key]) ? 'already_confirmed_today' : 'already_attempted_today';
      throw new Error(record.state);
    }
    if (write) {journal[key] = 'pending'; savePrivate(journalFile, journal);}
    try {
      const response = await network(url, {method: config.method.toUpperCase(),
        headers: config.headers.toJSON ? config.headers.toJSON() : config.headers,
        body: ['get', 'head'].includes(config.method) ? undefined : JSON.stringify(body),
        redirect: 'manual', signal: AbortSignal.timeout(25000)});
      const text = await response.text();
      record.http = response.status;
      if (!response.ok && !write) {record.state = 'http_error'; throw new Error('http_error');}
      const data = JSON.parse(text);
      if (!response.ok || typeof data.errno !== 'number') throw new Error('invalid_response');
      record.errno = data.errno;
      record.message = String(data.errmsg || '').replaceAll(auth.token, '[redacted]').slice(0, 160);
      record.state = data.errno === 0 ? 'accepted' : data.errno === 40009 ? 'already' : 'rejected';
      raw.push({endpoint, business: record.business, response: data});
      if (write) {journal[key] = record.state; savePrivate(journalFile, journal);}
      return {data: text, status: response.status, statusText: response.statusText,
        headers: Object.fromEntries(response.headers), config};
    } catch (error) {
      if (record.state !== 'http_error') record.state = 'request_unconfirmed';
      if (write) uncertain = true;
      throw new Error('request_unconfirmed');
    }
  }
  return {adapter, calls, raw};
}

function snapshot(response) {
  if (response?.errno !== 0) return {ok: false, errno: response?.errno};
  const data = response.data || {};
  return {ok: true, welfare_balance: data.bonus_info?.total_amount,
    exchange_value: data.bonus_info?.exchange_total_amount,
    bubbles: (data.bubble_list || []).map(b => ({type: b.bubble_type, claimable: Boolean(b.cycle_id)}))};
}

async function run(upstream, transport, readonly) {
  const report = {parts: {}, calls: transport.calls};
  const request = upstream(0x24a1).request;
  await upstream(0x1a31).init();
  const before = await request.post('/ut/welfare/api/home/getBubble');
  report.before = snapshot(before);
  if (!report.before.ok) return {...report, state: before?.errno === 6001 ? 'LOGIN' : 'FAILED'};
  const attempt = async (part, fn) => {
    const offset = transport.calls.length;
    try {await fn();} catch { /* 原始回执统一由 transport 记录。 */ }
    const calls = transport.calls.slice(offset);
    report.parts[part] = {ok: calls.length > 0 && calls.every(c => ['accepted', 'already', 'already_confirmed_today'].includes(c.state))};
  };
  if (!readonly) {
    await attempt('coupons', () => upstream(0x1809).rebate());
    await attempt('bubbles', () => upstream(0x17ea).bubble());
    await attempt('sign', () => upstream(0xf88).signIn());
  }
  const divide = await request.post('/ut/welfare/api/home/divideData');
  const activeDivide = divide.data?.divide_data?.divide;
  report.parts.guaguale = {ok: divide.errno === 0 && !activeDivide,
    state: divide.errno !== 0 ? 'query_failed' : activeDivide ? 'rules_need_review' : 'no_active_campaign', errno: divide.errno};
  // 上游报名函数没有检查成本，先保存活动响应供核对；不直接运行 guaguale()。
  const after = await request.post('/ut/welfare/api/home/getBubble');
  report.after = snapshot(after);
  report.balance_delta = report.after.ok && report.before.ok
    ? Number(report.after.welfare_balance) - Number(report.before.welfare_balance) : null;
  report.state = readonly ? 'STATUS' : Object.entries(report.parts).some(([name, part]) =>
    name !== 'guaguale' && part.ok) ? 'PARTIAL' : 'FAILED';
  if (!report.after.ok) report.state = 'FAILED';
  return report;
}

async function main() {
  process.umask(0o077);
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const dir = path.join(ROOT, '.runtime/reports/didi');
  let report, transport;
  try {
    const auth = JSON.parse(fs.readFileSync(process.env.DIDI_AUTH, 'utf8'));
    if (!auth.token) throw new Error('missing_credentials');
    transport = makeTransport(auth, path.join(ROOT, 'secrets/didi/action-state.json'), process.argv.includes('--status'));
    const upstream = loadUpstream(process.argv[2], auth, transport.adapter);
    report = await run(upstream, transport, process.argv.includes('--status'));
    if (process.argv[3] && !process.argv[3].startsWith('--')) {
      try {
        const game = loadUpstream(process.argv[3], auth, transport.adapter);
        const response = await game(0x1823).request.post('/api/game/coaster/hall');
        report.parts.coaster = {ok: false, state: response.errno === 0 ? 'rules_need_review' : 'query_failed', errno: response.errno};
      } catch {report.parts.coaster = {ok: false, state: 'query_failed'};}
    }
    if (report.before?.ok) {
      const browseFile = path.join(dir, stamp + '-browse.json');
      const args = [path.join(__dirname, 'didi_browse.py'), '--report', browseFile];
      if (process.argv.includes('--status')) args.push('--status');
      const child = spawnSync(process.env.DIDI_PYTHON || path.join(process.env.HOME, 'miniconda3/envs/checkin/bin/python'),
        args, {encoding: 'utf8', timeout: 240000, maxBuffer: 1024 * 1024});
      if (fs.existsSync(browseFile)) {
        report.parts.browse = JSON.parse(fs.readFileSync(browseFile, 'utf8'));
        if (report.parts.browse.after_balance !== undefined) {
          report.after.welfare_balance = report.parts.browse.after_balance;
          report.after.exchange_value = report.parts.browse.after_exchange_value;
          report.balance_delta = Number(report.after.welfare_balance) - Number(report.before.welfare_balance);
        }
        if (!process.argv.includes('--status') && report.parts.browse.tasks?.some(t => t.ok)) report.state = 'PARTIAL';
      } else report.parts.browse = {ok: false, state: child.error ? 'browser_process_failed' : 'browser_report_missing'};
    }
  } catch (error) {
    report = {state: !process.env.DIDI_AUTH || error.code === 'ENOENT' || error.message === 'missing_credentials' ? 'LOGIN' : 'FAILED',
      error_type: error.name, calls: transport?.calls || []};
  }
  savePrivate(path.join(dir, stamp + '.json'), report);
  if (transport) savePrivate(path.join(dir, stamp + '-private.json'), transport.raw);
  console.log('DIDI ' + report.state);
  console.log('报告：' + path.join(dir, stamp + '.json'));
  process.exitCode = ['STATUS', 'COMPLETED', 'ALREADY'].includes(report.state) ? 0 : 1;
}

module.exports = {loadUpstream, makeTransport, snapshot, run};
if (require.main === module) main();
