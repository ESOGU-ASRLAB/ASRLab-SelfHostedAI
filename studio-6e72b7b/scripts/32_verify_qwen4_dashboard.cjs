'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { spawn } = require('node:child_process');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { setTimeout: wait } = require('node:timers/promises');

const origin = 'http://127.0.0.1:19001';
const selectors = ['models', 'role-model-select', 'continue-model-select'];

async function main() {
  const expected = JSON.parse(await fs.readFile(process.argv[2], 'utf8'));
  const key = (await fs.readFile('state/native_openclaw/dashboard.key', 'utf8')).trim();
  const profile = await fs.mkdtemp(join(tmpdir(), 'asrlab-qwen4-dashboard-'));
  const browser = spawn('google-chrome', [
    '--headless', '--remote-debugging-pipe', '--disable-background-networking',
    '--disable-component-update', '--disable-sync', '--no-first-run', '--disable-gpu',
    '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1',
    '--user-data-dir=' + profile,
  ], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
  const commands = new Map();
  const offOrigin = new Set();
  let id = 0;
  let buffer = '';
  browser.stdio[4].setEncoding('utf8');
  browser.stdio[4].on('data', data => {
    buffer += data;
    let end;
    while ((end = buffer.indexOf('\0')) >= 0) {
      const message = JSON.parse(buffer.slice(0, end));
      buffer = buffer.slice(end + 1);
      const url = message.params?.request?.url;
      if (message.method === 'Network.requestWillBeSent' && url?.startsWith('http') &&
          new URL(url).origin !== origin) offOrigin.add(url);
      const handle = commands.get(message.id);
      if (!handle) continue;
      commands.delete(message.id);
      if (message.error) handle.reject(new Error(message.error.message));
      else handle.resolve(message.result);
    }
  });
  function cdp(method, params = {}, sessionId) {
    return new Promise((resolve, reject) => {
      commands.set(++id, { resolve, reject });
      browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0');
    });
  }
  const timer = setTimeout(() => {
    for (const handle of commands.values()) handle.reject(new Error('Dashboard browser deadline'));
    browser.kill();
  }, 20000);
  try {
    const { product } = await cdp('Browser.getVersion');
    const { targetId } = await cdp('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await cdp('Target.attachToTarget', { targetId, flatten: true });
    await cdp('Network.enable', {}, sessionId);
    await cdp('Page.navigate', { url: origin }, sessionId);
    async function evaluate(expression) {
      const result = await cdp('Runtime.evaluate', { expression, returnByValue: true }, sessionId);
      if (result.exceptionDetails) throw new Error('Browser evaluation failed');
      return result.result.value;
    }
    const deadline = Date.now() + 13000;
    while (Date.now() < deadline && !await evaluate('typeof document.querySelector("#login")?.onsubmit === "function"')) {
      await wait(100);
    }
    await evaluate(`document.getElementById('key').value = ${JSON.stringify(key)};
                   document.getElementById('login').requestSubmit(); true`);
    while (Date.now() < deadline && !await evaluate('document.getElementById("login").hidden')) {
      await wait(100);
    }
    assert.equal(await evaluate('document.getElementById("login").hidden'), true, 'Dashboard login must succeed');
    const values = await evaluate(`Object.fromEntries(${JSON.stringify(selectors)}.map(id =>
      [id, Array.from(document.getElementById(id).options, option => option.value)]))`);
    for (const selector of selectors) assert.deepEqual(values[selector], expected);
    assert.equal(offOrigin.size, 0, 'Dashboard page must use only local resources');
    console.log(JSON.stringify({ browser: product, models: values, authenticated: true, externalRequests: 0 }));
  } finally {
    clearTimeout(timer);
    await Promise.race([cdp('Browser.close'), wait(1500)]).catch(() => {});
    browser.kill();
    await fs.rm(profile, { recursive: true, force: true, maxRetries: 5 });
  }
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
