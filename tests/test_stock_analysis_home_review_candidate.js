import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const template = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), '..', 'webui', 'templates', 'stock_analysis_home.html'),
  'utf8',
);

test('Quick Review renders server candidate counts and checks their denominator', () => {
  assert.match(template, /function renderQuickReviewJob\(/);
  assert.match(template, /daily_candidate_cohort/);
  assert.match(template, /data-candidate-count-integrity="ok"/);
  assert.match(template, /计数完整性错误/);
  assert.match(template, /计数完整性无法完整核对/);
});

test('Quick Review keeps baseline status separate from directional forecasts', () => {
  assert.match(template, /基线情景状态 \/ 原因/);
  assert.ok(template.includes('B0不判断涨跌，不能作为已验证方向预测或推荐'));
  assert.ok(template.includes('B0 零漂移控制基线'));
});

test('Quick Review explains timeout and unavailable-model reasons for users', () => {
  assert.match(template, /function customerReviewReason\(raw\)/);
  assert.match(template, /TimeoutError\|评分超过\\s\*\\d\+s\|计算超时/);
  assert.match(template, /正式候选模型尚未启用/);
});

test('Quick Review distinguishes saved archive receipts from unverified output', () => {
  assert.match(template, /已归档/);
  assert.match(template, /效果未验证/);
  assert.match(template, /正式验证通过/);
});

test('Quick Review exposes bounded progress paging for large candidate batches', () => {
  assert.match(template, /页外未展示/);
  assert.match(template, /总槽位/);
  assert.match(template, /上一页/);
  assert.match(template, /下一页/);
});
