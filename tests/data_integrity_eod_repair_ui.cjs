const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('webui/templates/stock_analysis_home.html', 'utf8');
const start = html.indexOf('        async function waitForEodCollectorRepair(');
const end = html.indexOf('\n        async function runDataIntegrityRepair(', start + 1);
assert.ok(start >= 0 && end > start, 'EOD repair polling function is present');
const source = html.slice(start, end);

async function run(statusSequence) {
  let now = 0;
  let reads = 0;
  const statusElement = {textContent: ''};
  const context = vm.createContext({
    Date: class FakeDate { static now() { return now; } },
    $: () => statusElement,
    window: {setTimeout: (callback, delay) => { now += delay; callback(); }},
    dataIntegrityRepairRequest: async () => statusSequence[Math.min(reads++, statusSequence.length - 1)],
  });
  vm.runInContext(source, context);
  const result = await context.waitForEodCollectorRepair({
    state: 'running', previous_last_run_at: '2026-12-24T03:36:58+00:00',
  });
  return {result, reads};
}

(async () => {
  const idleWithoutNewReceipt = await run([{
    worker_state: 'waiting', last_run_at: '2026-12-24T03:36:58+00:00', last_result: 'blocked_data',
  }]);
  assert.equal(idleWithoutNewReceipt.result.state, 'completed');
  assert.equal(idleWithoutNewReceipt.result.worker_state, 'waiting');
  assert.match(idleWithoutNewReceipt.result.message, /本次请求未观察到新的运行回执/);
  assert.equal(idleWithoutNewReceipt.reads, 1);

  const completedWithReceipt = await run([{
    worker_state: 'waiting', last_run_at: '2026-12-24T03:40:58+00:00', last_result: 'blocked_data',
  }]);
  assert.equal(completedWithReceipt.result.state, 'completed');
  assert.match(completedWithReceipt.result.message, /盘后采集进程已退出/);

  const stillRunning = await run([{worker_state: 'running', last_result: 'blocked_data'}]);
  assert.equal(stillRunning.result.state, 'running');
  assert.equal(stillRunning.reads, 40);
  assert.match(stillRunning.result.message, /已等待 60 秒/);
  console.log('PASS: EOD repair UI resolves an idle worker without requiring a changed timestamp and keeps active work bounded');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
