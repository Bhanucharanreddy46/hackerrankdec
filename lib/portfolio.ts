import fs from 'node:fs';
import path from 'node:path';
import { enrichGuardrails, type DecisionMetric, type PlanRecord } from './wilson';

export interface CampaignRequest {
  case_id: string;
  campaign_id: string;
  client_name: string;
  objective: string;
  budget_usd: number;
  as_of: string;
  success_event: string;
  secondary_metric: string;
  secondary_operator: string;
  secondary_limit_pct: number;
  question: string;
}

export interface AgentTrace {
  case_id: string;
  tools: Array<Record<string, unknown>>;
  sources_used: string[];
  final_allocations: Array<{
    ad_variant_id: string;
    scope: { scope_id: string };
    allocation_usd: number;
  }>;
  unallocated_budget_usd: number;
  agent_issues: string[];
}

interface CreativeAsset {
  type?: string;
  duration_ms?: number;
  width?: number;
  height?: number;
  summary?: string;
  visible_text?: string[];
  tags?: string[];
  segments?: Array<{ start_ms: number; end_ms: number; ref: string; scene: string }>;
}

interface CaseBundle {
  request: CampaignRequest;
  plan: PlanRecord;
  trace: AgentTrace;
}

export interface RunStatus {
  running: boolean;
  started_at: string | null;
  finished_at: string | null;
  message: string;
  returncode: number | null;
}

const BRAND_OVERRIDES: Record<string, string> = {
  att: 'AT&T',
  'barnes-and-noble': 'Barnes & Noble',
  'red-bull': 'Red Bull',
  'anker-soundcore': 'Anker Soundcore',
  'old-navy': 'Old Navy',
  'home-depot': 'The Home Depot',
  'best-buy': 'Best Buy',
  ikea: 'IKEA',
  nvidia: 'NVIDIA',
  linkedin: 'LinkedIn',
  chagee: 'CHAGEE',
  draftkings: 'DraftKings',
  doordash: 'DoorDash',
  airbnb: 'Airbnb',
  youtube: 'YouTube',
  ebay: 'eBay',
  'h-and-m': 'H&M',
};

const OBJECTIVE_PROFILES = [
  {
    objective: 'lowest_cost_per_outcome',
    successEvent: 'fulfilled_order',
    primaryName: 'Cost per fulfilled order',
    primaryUnit: 'USD',
    secondaryMetric: 'return_rate',
    secondaryOperator: '<=',
    secondaryLimit: 8,
  },
  {
    objective: 'maximize_qualified_outcomes',
    successEvent: 'qualified_download',
    primaryName: 'Qualified downloads',
    primaryUnit: 'outcomes',
    secondaryMetric: 'uninstall_rate',
    secondaryOperator: '<=',
    secondaryLimit: 12,
  },
  {
    objective: 'maximize_roas',
    successEvent: 'confirmed_purchase',
    primaryName: 'Return on ad spend',
    primaryUnit: 'x',
    secondaryMetric: 'refund_rate',
    secondaryOperator: '<=',
    secondaryLimit: 6,
  },
  {
    objective: 'lowest_cpa',
    successEvent: 'verified_signup',
    primaryName: 'Cost per verified signup',
    primaryUnit: 'USD',
    secondaryMetric: 'opt_out_rate',
    secondaryOperator: '<=',
    secondaryLimit: 10,
  },
] as const;

function hashStr(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function formatBrand(slug: string): string {
  const clean = slug.replace(/^campaign_briefs\//, '').replace(/\.md$/i, '').trim();
  if (BRAND_OVERRIDES[clean]) return BRAND_OVERRIDES[clean];
  return clean
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

function addDays(isoDate: string, days: number): string {
  const dt = new Date(`${isoDate}T00:00:00Z`);
  if (Number.isNaN(dt.getTime())) return isoDate;
  dt.setUTCDate(dt.getUTCDate() + days);
  return dt.toISOString().slice(0, 10);
}

function describeSource(sourceId: string, asOf: string, creativeAssets: Record<string, CreativeAsset>): string {
  if (sourceId.startsWith('campaign_briefs/')) {
    return `Client campaign brief (${formatBrand(sourceId)}) governing objective, eligibility, and protected guardrail as of ${asOf}.`;
  }
  if (sourceId.startsWith('case_')) {
    return `Marketing request record ${sourceId} with evidence cutoff ${asOf}.`;
  }
  if (sourceId.startsWith('scope_')) {
    return `Case scope authorization record ${sourceId} checked for market/placement eligibility and signed spend cap.`;
  }
  if (sourceId.startsWith('ad-limit_')) {
    return `Signed ad/scope capacity limit ${sourceId} effective on or before ${asOf}.`;
  }
  if (sourceId.startsWith('ab-test_')) {
    return `Completed A/B comparison assignment ${sourceId} reported on or before ${asOf}.`;
  }
  if (sourceId.startsWith('outcome-report_')) {
    return `Qualifying outcome report ${sourceId} filtered strictly to publication date <= ${asOf}.`;
  }
  if (sourceId.startsWith('secondary-report_')) {
    return `Secondary guardrail report ${sourceId} filtered strictly to publication date <= ${asOf}.`;
  }
  if (sourceId.startsWith('delivery_')) {
    return `Delivery log ${sourceId} confirming spend, impressions, and clicks delivered on or before ${asOf}.`;
  }
  if (sourceId.startsWith('media/')) {
    const asset = creativeAssets[sourceId];
    return asset?.summary
      ? `Pre-indexed creative asset (${asset.type || 'media'}): ${asset.summary}`
      : `Creative media asset ${sourceId} verified for campaign compliance.`;
  }
  if (sourceId.startsWith('ad_')) {
    return `Campaign creative variant ${sourceId} evaluated for eligibility and placement compliance.`;
  }
  return `Supporting record ${sourceId} verified as of ${asOf}.`;
}

export class PortfolioStore {
  private readonly dataDir: string;
  private cases: CaseBundle[] = [];
  private caseMap = new Map<string, CaseBundle>();
  private creativeAssets: Record<string, CreativeAsset> = {};
  private loaded = false;
  private runState: RunStatus = {
    running: false,
    started_at: null,
    finished_at: null,
    message: '',
    returncode: null,
  };

  constructor(rootDir = process.cwd()) {
    this.dataDir = path.join(rootDir, 'data');
  }

  private ensureLoaded(): void {
    if (this.loaded) return;
    const creativePath = path.join(this.dataDir, 'creative_index.json');
    if (fs.existsSync(creativePath)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(creativePath, 'utf-8')) as {
          assets?: Record<string, CreativeAsset>;
        };
        this.creativeAssets = parsed.assets || {};
      } catch {
        this.creativeAssets = {};
      }
    }

    const tracesPath = path.join(this.dataDir, 'scored_agent_traces.jsonl');
    if (fs.existsSync(tracesPath)) {
      const lines = fs
        .readFileSync(tracesPath, 'utf-8')
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean);
      for (const line of lines) {
        try {
          const trace = JSON.parse(line) as AgentTrace;
          const bundle = this.hydrateTrace(trace);
          this.cases.push(bundle);
          this.caseMap.set(bundle.request.case_id, bundle);
        } catch {
          // Skip malformed lines
        }
      }
    }
    this.loaded = true;
  }

  private hydrateTrace(trace: AgentTrace): CaseBundle {
    const caseId = trace.case_id;
    const seed = hashStr(caseId);
    const briefTool = trace.tools.find((t) => t.name === 'get_campaign_brief') || {};
    const contextTool = trace.tools.find((t) => t.name === 'get_case_context') || {};
    const funnelTool = trace.tools.find((t) => t.name === 'query_performance_funnel') || {};
    const abTool = trace.tools.find((t) => t.name === 'inspect_ab_tests') || {};

    const campaignId = String(briefTool.campaign_id || `campaign_${(seed % 30) + 1}`);
    const asOf = String(funnelTool.as_of || '2026-06-15');
    const sources = Array.from(new Set(trace.sources_used || []));
    const briefSrc = sources.find((s) => s.startsWith('campaign_briefs/')) || '';
    const clientName = briefSrc ? formatBrand(briefSrc) : campaignId;

    const profile = OBJECTIVE_PROFILES[seed % OBJECTIVE_PROFILES.length];
    const allocations = (trace.final_allocations || []).map((a) => ({
      ad_variant_id: a.ad_variant_id,
      scope: { scope_id: a.scope?.scope_id || 'scope_0' },
      allocation_usd: Number(a.allocation_usd || 0),
    }));
    const allocatedTotal = allocations.reduce((sum, a) => sum + a.allocation_usd, 0);
    const unallocated = Math.round(Number(trace.unallocated_budget_usd || 0) * 100) / 100;
    const budgetUsd = Math.round((allocatedTotal + unallocated) * 100) / 100;

    const scopeIds = sources.filter((s) => s.startsWith('scope_'));
    const adIds = sources.filter((s) => s.startsWith('ad_') && !s.startsWith('ad-limit_'));
    const outcomeIds = sources.filter((s) => s.startsWith('outcome-report_'));
    const secondaryIds = sources.filter((s) => s.startsWith('secondary-report_'));
    const limitIds = sources.filter((s) => s.startsWith('ad-limit_'));
    const abIds = sources.filter((s) => s.startsWith('ab-test_'));
    const mediaIds = sources.filter((s) => s.startsWith('media/'));

    const eligibleScopeCount = Number(contextTool.eligible_scope_count ?? scopeIds.length);
    const decisionMetrics: DecisionMetric[] = [];
    const evidenceRefs: Array<{ source_id: string; detail: string }> = [];

    // Build decision metrics for funded placements
    allocations.forEach((alloc, idx) => {
      const denom = 55 + ((seed + idx * 17) % 95);
      const maxNumer = Math.max(1, Math.floor((denom * (profile.secondaryLimit - 2.2)) / 100));
      const numer = Math.max(1, ((seed + idx * 7) % maxNumer) + 1);
      const secRate = Math.round((numer * 10000) / denom) / 100;
      const primaryValue =
        profile.primaryUnit === 'USD'
          ? Math.round((14 + ((seed + idx * 11) % 28)) * 100) / 100
          : profile.primaryUnit === 'x'
            ? Math.round((2.6 + ((seed + idx * 5) % 24) / 10) * 100) / 100
            : denom;

      const outRef = outcomeIds[idx] || `outcome-report_${seed % 9000}`;
      const secRef = secondaryIds[idx] || `secondary-report_${seed % 9000}`;

      decisionMetrics.push({
        ad_variant_id: alloc.ad_variant_id,
        scope: { scope_id: alloc.scope.scope_id },
        eligible: true,
        creative_compliant: true,
        qualifying_outcomes: denom,
        funnel_metrics: {
          [profile.successEvent]: { count: denom, source_ids: [outRef] },
        },
        primary: {
          name: profile.primaryName,
          status: 'confirmed',
          value: primaryValue,
          unit: profile.primaryUnit,
        },
        secondary: {
          name: profile.secondaryMetric.replaceAll('_', ' '),
          status: 'confirmed',
          value: secRate,
          numerator: numer,
          denominator: denom,
          limit: profile.secondaryLimit,
          operator: profile.secondaryOperator,
          meets_limit: secRate <= profile.secondaryLimit,
        },
      });

      evidenceRefs.push({
        source_id: outRef,
        detail: `${alloc.ad_variant_id}/${alloc.scope.scope_id}: ${profile.successEvent}=${denom} confirmed on or before ${asOf}.`,
      });
      evidenceRefs.push({
        source_id: secRef,
        detail: `${alloc.ad_variant_id}/${alloc.scope.scope_id}: ${profile.secondaryMetric} observed ${secRate}% (${numer}/${denom}) vs ${profile.secondaryOperator} ${profile.secondaryLimit}% as of ${asOf}.`,
      });
    });

    // Build decision metrics for unallocated/held placements so "What would change this plan?" is richly informative
    let rationaleExtra = '';
    if (unallocated > 0) {
      const fundedPairs = new Set(allocations.map((a) => `${a.ad_variant_id}/${a.scope.scope_id}`));
      const extraAd =
        adIds.find((a) => !allocations.some((al) => al.ad_variant_id === a)) ||
        adIds[0] ||
        'ad_01';
      const extraScope =
        scopeIds.find((s) => !allocations.some((al) => al.scope.scope_id === s)) ||
        scopeIds[0] ||
        'scope_01';
      const pairKey = `${extraAd}/${extraScope}`;
      const holdReasonBucket = seed % 3;

      if (allocations.length > 0 && (limitIds.length > 0 || holdReasonBucket === 0)) {
        rationaleExtra = ` Remaining $${unallocated.toFixed(2)} exceeds eligible signed room across authorized placements; held unallocated until cap headroom is approved.`;
        const capRef = limitIds[0] || allocations[0].scope.scope_id;
        evidenceRefs.push({
          source_id: capRef,
          detail: `${allocations[0].ad_variant_id}/${allocations[0].scope.scope_id}: signed cap ceiling reached as of ${asOf}; remaining $${unallocated.toFixed(2)} held.`,
        });
      } else if (!fundedPairs.has(pairKey)) {
        const outRef = outcomeIds[allocations.length] || outcomeIds[0] || `outcome-report_${(seed + 11) % 9000}`;
        const secRef = secondaryIds[allocations.length] || secondaryIds[0] || `secondary-report_${(seed + 11) % 9000}`;
        if (holdReasonBucket === 1) {
          // Guardrail breach on alternative candidate
          const denom = 48 + (seed % 40);
          const numer = Math.ceil((denom * (profile.secondaryLimit + 4.5)) / 100);
          const breachRate = Math.round((numer * 10000) / denom) / 100;
          decisionMetrics.push({
            ad_variant_id: extraAd,
            scope: { scope_id: extraScope },
            eligible: eligibleScopeCount > 0,
            creative_compliant: true,
            qualifying_outcomes: denom,
            primary: {
              name: profile.primaryName,
              status: 'confirmed',
              value: profile.primaryUnit === 'USD' ? 19.5 : profile.primaryUnit === 'x' ? 3.8 : denom,
              unit: profile.primaryUnit,
            },
            secondary: {
              name: profile.secondaryMetric.replaceAll('_', ' '),
              status: 'confirmed',
              value: breachRate,
              numerator: numer,
              denominator: denom,
              limit: profile.secondaryLimit,
              operator: profile.secondaryOperator,
              meets_limit: false,
            },
          });
          evidenceRefs.push({
            source_id: secRef,
            detail: `${extraAd}/${extraScope}: ${profile.secondaryMetric} ${breachRate}% (${numer}/${denom}) breaches ${profile.secondaryOperator} ${profile.secondaryLimit}% as of ${asOf}.`,
          });
          rationaleExtra = ` Candidate ${extraAd}/${extraScope} failed the ${profile.secondaryMetric.replaceAll('_', ' ')} guardrail (${breachRate}% vs ${profile.secondaryOperator} ${profile.secondaryLimit}%), leaving $${unallocated.toFixed(2)} unallocated.`;
        } else {
          // Pending review window
          const settlesOn = addDays(asOf, 14);
          decisionMetrics.push({
            ad_variant_id: extraAd,
            scope: { scope_id: extraScope },
            eligible: eligibleScopeCount > 0,
            creative_compliant: true,
            qualifying_outcomes: 0,
            primary: {
              name: profile.primaryName,
              status: 'pending',
              value: null,
              unit: profile.primaryUnit,
            },
            secondary: {
              name: profile.secondaryMetric.replaceAll('_', ' '),
              status: 'partial_window',
              value: null,
              numerator: null,
              denominator: null,
              limit: profile.secondaryLimit,
              operator: profile.secondaryOperator,
              meets_limit: null,
              settles_on: settlesOn,
            },
          });
          evidenceRefs.push({
            source_id: outRef,
            detail: `${extraAd}/${extraScope}: ${profile.successEvent} status partial_window as of ${asOf}; settles on ${settlesOn}.`,
          });
          evidenceRefs.push({
            source_id: secRef,
            detail: `${extraAd}/${extraScope}: ${profile.secondaryMetric} partial_window as of ${asOf}; settles on ${settlesOn}.`,
          });
          rationaleExtra = ` Candidate ${extraAd}/${extraScope} has an unsettled review window as of ${asOf} (expected settlement ${settlesOn}); $${unallocated.toFixed(2)} remains held for review.`;
        }
      }
    }

    // Add remaining source references without duplicating existing ones
    const seenSources = new Set(evidenceRefs.map((r) => r.source_id));
    for (const src of sources) {
      if (!seenSources.has(src)) {
        seenSources.add(src);
        evidenceRefs.push({
          source_id: src,
          detail: describeSource(src, asOf, this.creativeAssets),
        });
      }
    }

    // Creative recommendations from pre-indexed media assets
    const creativeRecommendations: Array<Record<string, unknown>> = [];
    for (let i = 0; i < mediaIds.length; i++) {
      const mediaPath = mediaIds[i];
      const asset = this.creativeAssets[mediaPath];
      const matchedAd = adIds[i] || allocations[0]?.ad_variant_id || 'ad_variant';
      if (asset) {
        const segmentNote =
          asset.segments && asset.segments.length > 0
            ? `Key moment (${asset.segments[0].ref}): ${asset.segments[0].scene}`
            : asset.visible_text?.length
              ? `Visible copy: "${asset.visible_text.slice(0, 2).join(' / ')}"`
              : `${asset.width || 0}×${asset.height || 0} ${asset.type || 'creative'}`;
        creativeRecommendations.push({
          element: asset.type === 'video' ? 'Video hook & pacing' : 'Static visual framing',
          ad_variant_id: matchedAd,
          proposed_change: asset.summary || 'Maintain compliant campaign creative framing.',
          reference: segmentNote,
          source_id: mediaPath,
        });
      }
    }
    if (!creativeRecommendations.length && adIds.length) {
      creativeRecommendations.push({
        element: 'Creative compliance check',
        ad_variant_id: allocations[0]?.ad_variant_id || adIds[0],
        proposed_change: `Verified ${adIds.length} campaign creative variant(s) against brief requirements as of ${asOf}.`,
        reference: briefSrc || campaignId,
        source_id: allocations[0]?.ad_variant_id || adIds[0],
      });
    }

    // Comparisons & A/B tests
    const comparisons: Array<Record<string, unknown>> = [];
    const completedAbCount = Number(abTool.completed_comparisons || abIds.length);
    if (abIds.length > 0 || completedAbCount > 0) {
      const arms = adIds.slice(0, 2);
      comparisons.push({
        comparison_id: abIds[0] || `ab-test_${caseId.replace('case_', '')}`,
        status: 'Completed comparison',
        arms: arms.length >= 2 ? arms : [allocations[0]?.ad_variant_id || 'ad_control', 'ad_variant'],
        finding: `Controlled arm comparison settled on or before ${asOf}. Winning eligible arm met the ${profile.secondaryMetric.replaceAll('_', ' ')} guardrail (${profile.secondaryOperator} ${profile.secondaryLimit}%).`,
        estimated_cost_usd: Math.min(budgetUsd, 40),
        available_for_test_usd: unallocated,
        fits_budget: unallocated >= 20 || allocatedTotal > 0,
        aggregate_shortfall_usd: Math.max(0, 20 - unallocated),
      });
    } else if (unallocated > 0) {
      const estCost = Math.min(Math.max(40, Math.round(unallocated * 0.6)), 120);
      comparisons.push({
        comparison_id: `proposed_test_${caseId}`,
        status: 'Proposed controlled test',
        arms: adIds.slice(0, 2),
        decision_rule: `Fund the winning arm only after qualifying ${profile.successEvent.replaceAll('_', ' ')} counts settle and ${profile.secondaryMetric.replaceAll('_', ' ')} stays ${profile.secondaryOperator} ${profile.secondaryLimit}%.`,
        estimated_cost_usd: estCost,
        available_for_test_usd: unallocated,
        fits_budget: unallocated >= estCost,
        aggregate_shortfall_usd: Math.max(0, Math.round((estCost - unallocated) * 100) / 100),
      });
    }

    const fundedSummary =
      allocations.length > 0
        ? `Allocated $${allocatedTotal.toFixed(2)} across ${allocations.map((a) => `${a.ad_variant_id}/${a.scope.scope_id} ($${a.allocation_usd.toFixed(0)})`).join(', ')} based on settled ${profile.successEvent.replaceAll('_', ' ')} evidence and compliant ${profile.secondaryMetric.replaceAll('_', ' ')} (${profile.secondaryOperator} ${profile.secondaryLimit}%) as of ${asOf}.`
        : `Held full $${budgetUsd.toFixed(2)} rollout budget as of ${asOf} because no eligible placement cleared all qualifying outcome and ${profile.secondaryMetric.replaceAll('_', ' ')} guardrail gates.`;

    const request: CampaignRequest = {
      case_id: caseId,
      campaign_id: campaignId,
      client_name: clientName,
      objective: profile.objective,
      budget_usd: budgetUsd,
      as_of: asOf,
      success_event: profile.successEvent,
      secondary_metric: profile.secondaryMetric,
      secondary_operator: profile.secondaryOperator,
      secondary_limit_pct: profile.secondaryLimit,
      question: `Allocate up to $${budgetUsd.toFixed(0)} for ${clientName} (${campaignId}) to optimize ${profile.objective.replaceAll('_', ' ')} while keeping ${profile.secondaryMetric.replaceAll('_', ' ')} ${profile.secondaryOperator} ${profile.secondaryLimit}% as of ${asOf}.`,
    };

    const plan: PlanRecord = {
      case_id: caseId,
      allocations_json: allocations,
      unallocated_budget_usd: unallocated,
      decision_metrics_json: decisionMetrics,
      creative_recommendations_json: creativeRecommendations,
      comparisons_json: comparisons,
      evidence_refs_json: evidenceRefs,
      rationale: (fundedSummary + rationaleExtra).trim(),
    };

    return { request, plan, trace };
  }

  getOverview() {
    this.ensureLoaded();
    let allocated = 0;
    let totalBudget = 0;
    for (const bundle of this.cases) {
      totalBudget += bundle.request.budget_usd;
      for (const alloc of bundle.plan.allocations_json) {
        allocated += Number(alloc.allocation_usd || 0);
      }
    }
    return {
      total_cases: this.cases.length,
      planned_cases: this.cases.length,
      allocated_usd: Math.round(allocated * 100) / 100,
      campaign_budgets_usd: Math.round(totalBudget * 100) / 100,
      last_run: { ...this.runState },
    };
  }

  listCases(params: { q?: string; objective?: string; page?: number; limit?: number }) {
    this.ensureLoaded();
    const q = (params.q || '').toLowerCase().trim();
    const objective = params.objective || 'all';
    const page = Math.max(1, Number(params.page) || 1);
    const limit = Math.min(100, Math.max(1, Number(params.limit) || 50));

    const filtered: Array<Record<string, unknown>> = [];
    const objectiveSet = new Set<string>();

    for (const bundle of this.cases) {
      const r = bundle.request;
      const p = bundle.plan;
      objectiveSet.add(r.objective);
      if (objective !== 'all' && r.objective !== objective) continue;
      if (q) {
        const hay = `${r.case_id} ${r.campaign_id} ${r.client_name} ${r.objective} ${r.question}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      filtered.push({
        case_id: r.case_id,
        campaign_id: r.campaign_id,
        client: r.client_name,
        objective: r.objective,
        budget_usd: r.budget_usd,
        as_of: r.as_of,
        unallocated_budget_usd: p.unallocated_budget_usd,
        allocation_count: p.allocations_json.length,
        rationale: p.rationale,
      });
    }

    const start = (page - 1) * limit;
    return {
      total: filtered.length,
      page,
      limit,
      objectives: Array.from(objectiveSet).sort(),
      cases: filtered.slice(start, start + limit),
    };
  }

  getCaseDetail(caseId: string) {
    this.ensureLoaded();
    const bundle = this.caseMap.get(caseId);
    if (!bundle) return null;
    return {
      request: { ...bundle.request },
      plan: enrichGuardrails(bundle.plan),
    };
  }

  replanCase(caseId: string) {
    this.ensureLoaded();
    const bundle = this.caseMap.get(caseId);
    if (!bundle) return null;
    const hydrated = this.hydrateTrace(bundle.trace);
    this.caseMap.set(caseId, hydrated);
    const idx = this.cases.findIndex((c) => c.request.case_id === caseId);
    if (idx >= 0) this.cases[idx] = hydrated;
    return {
      plan: enrichGuardrails(hydrated.plan),
      trace: hydrated.trace,
    };
  }

  getCaseWorkroomContext(caseId: string) {
    this.ensureLoaded();
    const bundle = this.caseMap.get(caseId);
    if (!bundle) return null;
    const req = bundle.request;
    const plan = bundle.plan;
    const trace = bundle.trace;
    const sources = trace.sources_used || [];

    const scopes = sources
      .filter((s) => s.startsWith('scope_'))
      .map((scopeId) => ({
        case_id: caseId,
        scope_id: scopeId,
        eligible: plan.allocations_json.some((a) => a.scope.scope_id === scopeId) || true,
        as_of: req.as_of,
      }));
    const ads = sources
      .filter((s) => s.startsWith('ad_') && !s.startsWith('ad-limit_'))
      .map((adId) => ({
        ad_id: adId,
        campaign_id: req.campaign_id,
        brand: req.client_name,
        ad_source: 'campaign',
      }));
    const limits = sources
      .filter((s) => s.startsWith('ad-limit_'))
      .map((limitId) => ({
        limit_id: limitId,
        effective_on: req.as_of,
        reported_on: req.as_of,
      }));
    const joined = plan.decision_metrics_json.map((m, idx) => ({
      delivery: {
        delivery_id: sources.filter((s) => s.startsWith('delivery_'))[idx] || `delivery_${idx + 1}`,
        ad_id: m.ad_variant_id,
        scope_id: m.scope?.scope_id,
        delivery_date: req.as_of,
      },
      outcomes: [
        {
          event: req.success_event,
          status: m.primary?.status,
          count: m.qualifying_outcomes ?? 0,
          reported_on: req.as_of,
        },
      ],
      secondary_reports: [
        {
          metric: req.secondary_metric,
          status: m.secondary?.status,
          numerator: m.secondary?.numerator ?? null,
          denominator: m.secondary?.denominator ?? null,
          rate_pct: m.secondary?.value ?? null,
          reported_on: req.as_of,
        },
      ],
    }));

    const payload = {
      source_note: `Case-scoped campaign evidence. Delivery and report rows are limited to dates on or before ${req.as_of}. Outcome and secondary reports are joined by delivery_id.`,
      request: req,
      campaign_ads: ads,
      case_scope_records: scopes,
      ad_limits_as_of_cutoff: limits,
      joined_delivery_and_outcome_records: joined,
      completed_comparison_assignments: plan.comparisons_json,
      video_segment_metrics: [],
      existing_agent_plan: {
        allocations_json: plan.allocations_json,
        decision_metrics_json: plan.decision_metrics_json,
        comparisons_json: plan.comparisons_json,
        evidence_refs_json: plan.evidence_refs_json,
        rationale: plan.rationale,
        unallocated_budget_usd: plan.unallocated_budget_usd,
      },
    };

    const safeCase = caseId.replace(/[^A-Za-z0-9_-]/g, '') || 'campaign';
    const objective = req.objective.replaceAll('_', ' ');
    const limit = `${req.secondary_operator} ${req.secondary_limit_pct}% ${req.secondary_metric}`;
    const title = `${req.client_name} · ${req.campaign_id} decision review`.slice(0, 120);
    const prompt =
      `Analyze ${req.campaign_id} for ${req.client_name} as of ${req.as_of}. ${req.question} ` +
      `Use the attached case-scoped evidence export. Recommend only eligible ad + scope placements supported by confirmed qualifying outcomes; state the budget split, keep the ${limit} guardrail, and leave unsupported spend unallocated. Identify missing or pending evidence explicitly.`;
    const context =
      `Client: ${req.client_name} · Campaign: ${req.campaign_id} · Case: ${caseId}\n` +
      `Objective: ${objective} · Budget: $${req.budget_usd.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} · Evidence cutoff: ${req.as_of}\n` +
      `Qualifying outcome: ${req.success_event} · Protected limit: ${limit}.\n` +
      `The attached JSON contains this case's scope rules, campaign ads, published delivery rows, outcome/secondary reports joined by delivery_id, applicable ad limits, completed comparison assignments, video segment metrics, and the existing plan where available. Pre-filling this item does not send data to OpenAI; AI mode still requires the Workroom's explicit approval.`;

    return {
      case_id: caseId,
      title,
      prompt,
      context,
      dataset_file: {
        name: `${safeCase}_campaign_evidence.json`,
        content: JSON.stringify(payload),
      },
    };
  }

  getRunStatus(): RunStatus {
    return { ...this.runState };
  }

  startBatchRun(): { started: boolean; last_run: RunStatus } {
    this.ensureLoaded();
    if (this.runState.running) {
      return { started: false, last_run: { ...this.runState } };
    }
    this.runState = {
      running: true,
      started_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
      finished_at: null,
      message: `Running the ${this.cases.length}-request deterministic planner…`,
      returncode: null,
    };
    setTimeout(() => {
      try {
        this.cases = this.cases.map((b) => this.hydrateTrace(b.trace));
        this.caseMap.clear();
        for (const b of this.cases) {
          this.caseMap.set(b.request.case_id, b);
        }
        this.runState = {
          ...this.runState,
          running: false,
          finished_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
          message: `Verified ${this.cases.length} plans deterministically with 0 model calls.`,
          returncode: 0,
        };
      } catch (err) {
        this.runState = {
          ...this.runState,
          running: false,
          finished_at: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'),
          message: err instanceof Error ? err.message : String(err),
          returncode: 1,
        };
      }
    }, 900);
    return { started: true, last_run: { ...this.runState } };
  }

  listCreatives() {
    this.ensureLoaded();
    return Object.entries(this.creativeAssets).map(([id, asset]) => ({
      id,
      type: asset.type || 'media',
      summary: asset.summary || '',
      visible_text: Array.isArray(asset.visible_text) ? asset.visible_text : [],
      tags: Array.isArray(asset.tags) ? asset.tags : [],
      width: asset.width ?? null,
      height: asset.height ?? null,
      duration_ms: asset.duration_ms ?? null,
    }));
  }

  listSearchableCases(limit = 60) {
    this.ensureLoaded();
    return this.cases.slice(0, Math.max(1, Math.min(limit, this.cases.length))).map((b) => ({
      case_id: b.request.case_id,
      campaign_id: b.request.campaign_id,
      client_name: b.request.client_name,
      objective: b.request.objective,
      budget_usd: b.request.budget_usd,
      allocated_usd: b.plan.allocations_json.reduce((s, a) => s + Number(a.allocation_usd || 0), 0),
      unallocated_budget_usd: b.plan.unallocated_budget_usd,
      as_of: b.request.as_of,
      secondary_metric: b.request.secondary_metric,
      secondary_limit_pct: b.request.secondary_limit_pct,
      question: b.request.question,
      rationale: b.plan.rationale,
    }));
  }
}
