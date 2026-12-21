// 在 node 里跑阿里云 WAF 挑战页脚本，截获它算出的 acw_sc__v2
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');

// 取出 textarea 里的 renderData 原文（页面自己的 getRenderData 用的就是 innerHTML）
const m = html.match(/<textarea id="renderData"[^>]*>([\s\S]*?)<\/textarea>/);
if (!m) { console.log('NO_RENDERDATA'); process.exit(2); }
const renderHtml = m[1];

// 收集所有 <script> 内容（排除带 src 的）
const scripts = [];
const re = /<script([^>]*)>([\s\S]*?)<\/script>/g;
let mm;
while ((mm = re.exec(html))) {
  if (!/\bsrc\s*=/.test(mm[1])) scripts.push(mm[2]);
}

const captured = {};
const doc = {
  getElementById: (id) => (id === 'renderData' ? { innerHTML: renderHtml } : { innerHTML: '' }),
  referrer: 'https://www.taptap.cn/gifts',
  location: { href: 'https://www.taptap.cn/gifts', reload: () => {} },
};
Object.defineProperty(doc, 'cookie', {
  get: () => Object.entries(captured).map(([k, v]) => k + '=' + v).join('; '),
  set: (s) => {
    const kv = String(s).split(';')[0];
    const i = kv.indexOf('=');
    captured[kv.slice(0, i)] = kv.slice(i + 1);
  },
});

const sandbox = {
  document: doc, location: doc.location, navigator: { userAgent: 'Mozilla/5.0' },
  window: {}, console: { log: () => {} }, setTimeout: (f) => f && f(),
  atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;

const vm = require('vm');
const ctx = vm.createContext(sandbox);
for (const s of scripts) {
  try { vm.runInContext(s, ctx, { timeout: 5000 }); } catch (e) { /* 页面脚本可能抛错，忽略 */ }
}

console.log(JSON.stringify(captured));
