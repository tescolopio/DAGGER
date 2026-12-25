const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const fs = require('node:fs');
const vm = require('node:vm');

const compiledApi = path.join(process.argv[2], 'api.js');

function environment() {
  const storage = new Map();
  global.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
  };
  let lock = Promise.resolve();
  Object.defineProperty(global, 'navigator', {
    configurable: true,
    value: {
      locks: {
        request: (_name, callback) => {
          const pending = lock.then(callback);
          lock = pending.catch(() => {});
          return pending;
        },
      },
    },
  });
}

function loadApi() {
  for (const name of Object.keys(require.cache)) {
    if (name.startsWith(process.argv[2])) delete require.cache[name];
  }
  return require(compiledApi);
}

function reply(status, body = { detail: 'Authentication failed' }) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function loadRegistry(overrides = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../frontend/src/components/RegistryView.tsx'), 'utf8');
  const context = vm.createContext({
    navigator: global.navigator,
    localStorage: global.localStorage,
    crypto: global.crypto,
    DOMException,
    console,
    fetch: (...args) => global.fetch(...args),
    HTMLElement: class {},
    customElements: { define() {} },
    ...overrides,
  });
  vm.runInContext(source.replace('export class RegistryView', 'class RegistryView'), context);
  return (url, method = 'GET') => vm.runInContext(
    `request(${JSON.stringify(url)}, ${JSON.stringify(method)})`, context,
  );
}

test('concurrent dashboard reads renew once after restart, including late stale responses', async () => {
  environment();
  const api = loadApi();
  let renewals = 0;
  let valid = false;
  let reads = 0;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      valid = true;
      return reply(200, { authenticated: true });
    }
    reads++;
    const authorized = valid;
    await Promise.resolve();
    return authorized ? reply(200, { recovered: true }) : reply(401);
  };
  await Promise.all(Array.from({ length: 8 }, () => api.ensureSession()));
  assert.equal(renewals, 1);
  valid = false;
  const results = await Promise.all(Array.from({ length: 8 }, () => api.request('/api/tasks')));
  assert.equal(renewals, 2);
  assert.equal(reads, 16);
  assert.ok(results.every(result => result.recovered));
});

test('multiple tabs coordinate initial bootstrap and restart recovery', async () => {
  environment();
  const first = loadApi();
  const second = loadApi();
  let renewals = 0;
  let valid = false;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      valid = true;
      return reply(200, { authenticated: true });
    }
    const authorized = valid;
    await Promise.resolve();
    return reply(authorized ? 200 : 401, { recovered: authorized });
  };
  await Promise.all([first.ensureSession(), second.ensureSession()]);
  assert.equal(renewals, 1);
  const laterTab = loadApi();
  await laterTab.ensureSession();
  assert.equal(renewals, 2);
  valid = false;
  assert.deepEqual(await Promise.all([
    first.request('/api/tasks'), second.request('/api/tasks'), laterTab.request('/api/tasks'),
  ]), [
    { recovered: true }, { recovered: true }, { recovered: true },
  ]);
  assert.equal(renewals, 3);
});

test('state-changing authorization requests are never replayed', async () => {
  environment();
  const api = loadApi();
  let renewals = 0;
  let mutations = 0;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      return reply(200, { authenticated: true });
    }
    mutations++;
    return reply(401);
  };
  await assert.rejects(api.request('/api/projects/example/authorize', { method: 'POST' }), /Authentication failed/);
  assert.equal(mutations, 1);
  assert.equal(renewals, 2);
});

test('genuine authentication failure is retried only once and forbidden requests are not retried', async () => {
  environment();
  const api = loadApi();
  let renewals = 0;
  let reads = 0;
  let status = 401;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      return reply(200, { authenticated: true });
    }
    reads++;
    return reply(status);
  };
  await assert.rejects(api.request('/api/tasks'), /Authentication failed/);
  assert.equal(renewals, 2);
  assert.equal(reads, 2);
  status = 403;
  await assert.rejects(api.request('/api/projects'), /Authentication failed/);
  assert.equal(renewals, 2);
  assert.equal(reads, 3);
});

test('failed session renewal propagates without replay or an authentication loop', async () => {
  environment();
  const api = loadApi();
  let renewals = 0;
  let reads = 0;
  global.fetch = async url => {
    if (url === '/api/auth/session') return reply(++renewals === 1 ? 200 : 401);
    reads++;
    return reply(401);
  };
  await assert.rejects(api.request('/api/tasks'), /Authentication failed/);
  assert.equal(renewals, 2);
  assert.equal(reads, 1);
});

test('browser-native registry shares session coordination with dashboard tabs', async () => {
  environment();
  const dashboard = loadApi();
  const registryRequest = loadRegistry();
  let renewals = 0;
  let valid = false;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      valid = true;
      return reply(200, { authenticated: true });
    }
    const authorized = valid;
    await Promise.resolve();
    return reply(authorized ? 200 : 401, { recovered: authorized });
  };
  await Promise.all([dashboard.ensureSession(), registryRequest('/api/providers/status')]);
  assert.equal(renewals, 1);
  valid = false;
  await Promise.all([dashboard.request('/api/tasks'), registryRequest('/api/providers/status')]);
  assert.equal(renewals, 2);
});

test('registry recovers per tab when browser storage is unavailable', async () => {
  environment();
  const registryRequest = loadRegistry({
    localStorage: {
      getItem() { throw new DOMException('Storage denied', 'SecurityError'); },
      setItem() { throw new DOMException('Storage denied', 'SecurityError'); },
    },
  });
  let valid = false;
  let renewals = 0;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      valid = true;
      return reply(200);
    }
    return reply(valid ? 200 : 401, { recovered: valid });
  };
  await registryRequest('/api/providers/status');
  valid = false;
  const result = await registryRequest('/api/providers/status');
  assert.equal(result.recovered, true);
  assert.equal(renewals, 2);
});

test('registry never replays failed provider configuration writes', async () => {
  environment();
  const registryRequest = loadRegistry();
  let renewals = 0;
  let writes = 0;
  global.fetch = async url => {
    if (url === '/api/auth/session') {
      renewals++;
      return reply(200);
    }
    writes++;
    return reply(401);
  };
  await assert.rejects(registryRequest('/api/roles/planner', 'PUT'), /Authentication failed/);
  assert.equal(writes, 1);
  assert.equal(renewals, 2);
});
