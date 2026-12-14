const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const template = fs.readFileSync(
  path.join(__dirname, '..', 'webui', 'templates', 'stock_analysis_home.html'),
  'utf8',
);

test('Quick Review labels historical KG evidence and separates query/snapshot anchors', () => {
  assert.match(template, /相似历史案例\/历史事件证据/);
  assert.match(template, /查询锚点 T0/);
  assert.match(template, /快照锚点 T1/);
  assert.match(template, /knowledgeArchive\?\.retrieval/);
  assert.match(template, /reference\.textContent =/);
});

test('Quick Review shows retrieval denominators separately from fused candidate count', () => {
  assert.match(template, /structurally_valid_hits/);
  assert.match(template, /over_limit_hits/);
  assert.match(template, /eligible_counts/);
  assert.match(template, /eligible 案例 semantic/);
  assert.match(template, /shape \$\{countText\(eligibleShape\)\} \/ unique/);
  assert.match(template, /融合候选数/);
  assert.match(template, /countText = \(value\) => value === undefined \|\| value === null \? '未知'/);
});

test('Quick Review keeps evidence references as text instead of HTML', () => {
  assert.match(template, /event_evidence_refs/);
  assert.match(template, /reference\.textContent = `请求/);
});

test('Quick Review renders candidate factor evidence outside formal scoring', () => {
  assert.match(template, /候选因子证据（未进入本次正式评分）/);
  assert.match(template, /knowledgeArchive\?\.candidate_factor_evidence/);
  assert.match(template, /factor_universe_denominator/);
  assert.match(template, /factorEvidence\.as_of/);
  assert.match(template, /countText\(factorDenominators\.validated_observations\)/);
  assert.match(template, /factorEvidenceDetails/);
  assert.match(template, /candidate_factor_evidence_readback/);
  assert.match(template, /factorEvidenceReadbackUnavailable/);
  assert.match(template, /factorEvidenceNotPresent/);
  assert.match(template, /此快照未记录候选因子证据/);
  assert.match(template, /factorArchiveSnapshotUnavailable/);
  assert.match(template, /knowledgeArchive\?\.status !== 'saved' \|\| typeof knowledgeArchive\?\.snapshot_id !== 'string' \|\| knowledgeArchive\.snapshot_id\.length === 0/);
  assert.match(template, /未取得归档快照/);
  assert.match(template, /factorScanStatus/);
  assert.match(template, /indexed_ledger_revisions_visible/);
  assert.match(template, /latest_observation_revisions_selected/);
  assert.match(template, /superseded_revisions_excluded/);
  assert.match(template, /instrument_reassigned_records_excluded/);
  assert.match(template, /duplicate_factor_version_groups/);
  assert.match(template, /factor_id \|\| '未知因子'/);
  assert.match(template, /source_refs/);
  assert.match(template, /source\.payload_sha256 \|\| '未知哈希'/);
  assert.match(template, /ref\.payload_sha256 \|\| '未知哈希'/);
  assert.match(template, /factor_status \|\| '未知'/);
  assert.match(template, /anchor_at \|\| '未知'/);
  assert.match(template, /available_at \|\| '未知'/);
  assert.match(template, /item\?\.value === undefined \|\| item\?\.value === null \? '未知'/);
});

test('Quick Review preserves explicit zero counts and unknown absent counts', () => {
  assert.match(template, /value === undefined \|\| value === null \? '未知'/);
  assert.match(template, /factorAvailabilityCounts\?\.available/);
  assert.match(template, /factorDenominators\.excluded_observations/);
});

