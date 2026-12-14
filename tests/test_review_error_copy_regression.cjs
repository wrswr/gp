const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const template = fs.readFileSync(
  path.join(__dirname, '..', 'webui', 'templates', 'stock_analysis_home.html'),
  'utf8',
);

test('review page maps internal scoring failures before rendering customer reasons', () => {
  assert.ok(template.includes('const customerReviewReason = (raw) =>'));
  assert.ok(template.includes('/TimeoutError|评分超过\\s*\\d+s|计算超时/i'));
  assert.ok(template.includes('(admission.reasons || []).map(customerReviewReason)'));
  assert.ok(template.includes('admission.reasons.map(customerReviewReason).join'));
});
