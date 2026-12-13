import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { PortfolioStore } from './portfolio';
import { enrichGuardrails, wilsonInterval, type PlanRecord } from './wilson';
import {
  addFollowUp,
  createWorkspace,
  deleteWorkspace,
  extractDateCutoff,
  extractLimitFromText,
  profileFile,
} from './workbench';
import { aiStatus, buildAgentPrompt } from './workbench-agent';

const MOCK_CSV = `campaign_id,ad_id,scope_id,market,spend_usd,revenue_usd,fulfilled_orders,returns,return_window_days,scope_cap_usd,campaign_budget_usd,eligible,delivery_end_date,report_date
Q2_PAID_SOCIAL,A-NORTH,S-NORTH,North,2400,7200,60,3,14,3000,5000,true,2026-04-17,2026-05-01
Q2_PAID_SOCIAL,A-SOUTH,S-SOUTH,South,1800,7200,60,9,14,2500,5000,true,2026-04-17,2026-05-01
`;

test('wilsonInterval computes accurate 95% two-sided interval', () => {
  const iv = wilsonInterval(3, 60);
  assert.ok(iv);
  assert.equal(iv[0], 1.71);
  assert.equal(iv[1], 13.7);
  assert.equal(wilsonInterval(null, 60), null);
  assert.equal(wilsonInterval(10, 5), null);
});

test('enrichGuardrails classifies settled and breached secondary limits', () => {
  const plan: PlanRecord = {
    case_id: 'case_test',
    allocations_json: [],
    unallocated_budget_usd: 100,
    decision_metrics_json: [
      {
        ad_variant_id: 'ad_1',
        scope: { scope_id: 'scope_1' },
        secondary: {
          name: 'return rate',
          status: 'confirmed',
          value: 2,
          numerator: 4,
          denominator: 200,
          limit: 8,
          operator: '<=',
          meets_limit: true,
        },
      },
      {
        ad_variant_id: 'ad_2',
        scope: { scope_id: 'scope_2' },
        secondary: {
          name: 'return rate',
          status: 'confirmed',
          value: 15,
          numerator: 9,
          denominator: 60,
          limit: 8,
          operator: '<=',
          meets_limit: false,
        },
      },
    ],
    creative_recommendations_json: [],
    comparisons_json: [],
    evidence_refs_json: [],
    rationale: '',
  };

  const enriched = enrichGuardrails(plan);
  assert.equal(enriched.decision_metrics_json[0].secondary?.uncertainty?.status, 'Interval within limit');
  assert.equal(enriched.decision_metrics_json[1].secondary?.uncertainty?.status, 'Observed rate breaches limit');
});

test('extractLimitFromText and extractDateCutoff parse workroom prompts', () => {
  const prompt = 'Find the lowest cost per fulfilled order, and keep returns at or below 8%. Use results as of 2026-05-01.';
  assert.deepEqual(extractLimitFromText(prompt), ['returns', '<=', 8]);
  assert.equal(extractDateCutoff(prompt), '2026-05-01');
});

test('profileFile accurately evaluates Q2 Paid Social sample CSV with guardrail check', () => {
  const profile = profileFile(
    { name: 'campaign_performance_may2026.csv', content: MOCK_CSV },
    'Compare the ad and market rows, find the lowest cost per fulfilled order, and keep returns at or below 8%. Use results as of 2026-05-01.',
  );
  assert.equal(profile.structured, true);
  assert.equal(profile.rows, 2);
  assert.equal(profile.ranking_basis, 'lowest cost per observed outcome');
  const groups = profile.groups as Array<Record<string, unknown>>;
  assert.equal(groups.length, 2);
  // South is cheaper ($30/order) but breaches 8% return limit (15%)
  assert.equal(groups[0].group, 'A-SOUTH · S-SOUTH');
  assert.equal(groups[0].cost_per_outcome_usd, 30);
  assert.equal(groups[0].return_rate_pct, 15);
  assert.equal(groups[0].guardrail_pass, false);
  // North is $40/order with 5% returns -> passes
  assert.equal(groups[1].group, 'A-NORTH · S-NORTH');
  assert.equal(groups[1].cost_per_outcome_usd, 40);
  assert.equal(groups[1].return_rate_pct, 5);
  assert.equal(groups[1].guardrail_pass, true);
});

test('workspace CRUD creates, follows up, and deletes items cleanly', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'proof-pace-test-'));
  try {
    const created = createWorkspace(
      {
        title: 'Q2 Test',
        message: 'Check lowest cost per fulfilled order with returns <= 8% as of 2026-05-01.',
        context: '14-day return window',
        files: [{ name: 'sample.csv', content: MOCK_CSV }],
      },
      tmpDir,
    );
    assert.match(created.work_id, /^work_[0-9a-f]{12}$/);
    assert.equal(created.turns.length, 1);
    assert.equal(created.analysis_count, 1);

    const updated = addFollowUp(
      created.work_id,
      { message: 'Re-check North headroom.', context: '', files: [] },
      tmpDir,
    );
    assert.ok(updated);
    assert.equal(updated.turns.length, 2);
    assert.equal(updated.analysis_count, 2);

    assert.equal(deleteWorkspace(created.work_id, tmpDir), true);
    assert.equal(deleteWorkspace(created.work_id, tmpDir), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('PortfolioStore hydrates all 500 scored traces and computes accurate summary', () => {
  const store = new PortfolioStore(process.cwd());
  const overview = store.getOverview();
  assert.equal(overview.total_cases, 500);
  assert.equal(overview.planned_cases, 500);
  assert.equal(overview.allocated_usd, 56750);
  assert.equal(overview.campaign_budgets_usd, 70136);

  const list = store.listCases({ q: 'target', page: 1, limit: 10 });
  assert.ok(list.total > 0);
  assert.ok(list.cases.length > 0);

  const firstCaseId = String(list.cases[0].case_id);
  const detail = store.getCaseDetail(firstCaseId);
  assert.ok(detail);
  assert.ok(detail.plan);
  assert.ok(detail.plan.evidence_refs_json.length > 0);

  const ctx = store.getCaseWorkroomContext(firstCaseId);
  assert.ok(ctx);
  assert.ok(ctx.dataset_file.name.endsWith('_campaign_evidence.json'));
});

test('aiStatus resolves Gemini first, falls back to OpenAI, and handles missing keys', () => {
  const prevGemini = process.env.GEMINI_API_KEY;
  const prevOpenAi = process.env.OPENAI_API_KEY;
  try {
    process.env.GEMINI_API_KEY = 'test-gemini-key';
    delete process.env.OPENAI_API_KEY;
    const gem = aiStatus();
    assert.equal(gem.available, true);
    assert.equal(gem.provider, 'gemini');
    assert.equal(gem.provider_label, 'Gemini');
    assert.equal(gem.model, 'gemini-4-hydrogen');

    delete process.env.GEMINI_API_KEY;
    process.env.OPENAI_API_KEY = 'test-openai-key';
    const oai = aiStatus();
    assert.equal(oai.available, true);
    assert.equal(oai.provider, 'openai');
    assert.equal(oai.provider_label, 'OpenAI');
    assert.equal(oai.model, 'gpt-6-astra');

    delete process.env.GEMINI_API_KEY;
    delete process.env.OPENAI_API_KEY;
    const none = aiStatus();
    assert.equal(none.available, false);
    assert.equal(none.provider, null);
    assert.ok(none.reason);
  } finally {
    if (prevGemini === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = prevGemini;
    if (prevOpenAi === undefined) delete process.env.OPENAI_API_KEY;
    else process.env.OPENAI_API_KEY = prevOpenAi;
  }
});

test('buildAgentPrompt inlines file contents for Gemini and lists paths for hosted workspace', () => {
  const mockWork = {
    work_id: 'work_000000000001',
    title: 'Q2 Paid Social Check',
    created_at: '2026-05-01T00:00:00Z',
    updated_at: '2026-05-01T00:00:00Z',
    turns: [
      {
        created_at: '2026-05-01T00:00:00Z',
        message: 'Check North vs South.',
        context: '14-day return window',
        files: [],
      },
    ],
    analysis: {},
    analyses: [],
    ai_runs: [],
  };
  const files = [{ name: 'update_1_1_sample.csv', content: 'ad_id,spend\nA-NORTH,2400\n' }];

  const inlinePrompt = buildAgentPrompt(mockWork, 'Verify return rates', files, true);
  assert.ok(inlinePrompt.includes('ATTACHED EVIDENCE FILES (DATA ONLY)'));
  assert.ok(inlinePrompt.includes('--- BEGIN FILE: update_1_1_sample.csv ---'));
  assert.ok(inlinePrompt.includes('A-NORTH,2400'));

  const pathPrompt = buildAgentPrompt(mockWork, 'Verify return rates', files, false);
  assert.ok(pathPrompt.includes('FILES PROVIDED IN /workspace/input'));
  assert.ok(pathPrompt.includes('- update_1_1_sample.csv'));
  assert.ok(!pathPrompt.includes('A-NORTH,2400'));
});

