// Offline rendering contract for the local QFQ preflight summary.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../webui/templates/stock_analysis_home.html'), 'utf8');
const start = html.indexOf('const qfqCheck = result.qfq_preflight;');
const end = html.indexOf('const bindDailySlotPager =', start);
assert(start >= 0 && end > start);
const escapeHtml = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
const render = new Function('result', 'host', 'escapeHtml', html.slice(start, end));
let output = '';
const host = {insertAdjacentHTML(where, value) { assert.equal(where, 'afterbegin'); output = value; }};
render({qfq_preflight: {ready_count: 1, trade_date: '2026-12-15', stocks: {
  '600460': {status: 'already_complete'},
  '600576': {status: 'blocked', reason: 'missing_verified_same_day_identity'},
  '<unsafe>': {status: 'blocked', reason: '<bad>'}
}}}, host, escapeHtml);
assert.match(output, /已核验 1 \/ 3/);
assert.match(output, /600576：当日非 ST 身份证据未核验/);
assert.match(output, /页面未触发补采/);
assert(!output.includes('<unsafe>') && output.includes('&lt;unsafe&gt;'));
output = '';
render({}, host, escapeHtml);
assert.equal(output, '');
console.log('PASS: local QFQ preflight summary and escaped reasons');
