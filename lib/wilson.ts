export interface SecondaryUncertainty {
  method: string;
  status: string;
  interval_pct?: [number, number];
  conservative_bound_pct?: number | null;
}

export interface SecondaryMetric {
  name?: string;
  status?: string;
  value?: number | null;
  numerator?: number | null;
  denominator?: number | null;
  limit?: number | null;
  operator?: string | null;
  meets_limit?: boolean | null;
  settles_on?: string | null;
  uncertainty?: SecondaryUncertainty;
}

export interface DecisionMetric {
  ad_variant_id?: string;
  scope?: { scope_id?: string; [key: string]: unknown };
  eligible?: boolean;
  creative_compliant?: boolean;
  creative_compliance_note?: string;
  qualifying_outcomes?: number;
  funnel_metrics?: Record<string, { source_ids?: string[]; [key: string]: unknown }>;
  primary?: {
    name?: string;
    status?: string;
    value?: number | string | null;
    unit?: string;
  };
  secondary?: SecondaryMetric;
  [key: string]: unknown;
}

export interface PlanRecord {
  case_id: string;
  allocations_json: Array<{
    ad_variant_id: string;
    scope: { scope_id: string };
    allocation_usd: number;
  }>;
  unallocated_budget_usd: number;
  decision_metrics_json: DecisionMetric[];
  creative_recommendations_json: Array<Record<string, unknown>>;
  comparisons_json: Array<Record<string, unknown>>;
  evidence_refs_json: Array<{ source_id: string; detail: string }>;
  rationale: string;
}

/**
 * Two-sided 95% Wilson score interval for an observed binomial rate (returned in percent [low, high]).
 */
export function wilsonInterval(
  events: number | null | undefined,
  total: number | null | undefined,
  z = 1.959963984540054,
): [number, number] | null {
  if (
    events == null ||
    total == null ||
    !Number.isFinite(events) ||
    !Number.isFinite(total) ||
    total <= 0 ||
    events < 0 ||
    events > total
  ) {
    return null;
  }
  const p = events / total;
  const z2 = z * z;
  const den = 1 + z2 / total;
  const center = (p + z2 / (2 * total)) / den;
  const half = (z * Math.sqrt((p * (1 - p) + z2 / (4 * total)) / total)) / den;
  return [
    Math.round(Math.max(0, center - half) * 10000) / 100,
    Math.round(Math.min(1, center + half) * 10000) / 100,
  ];
}

export function enrichGuardrails<T extends PlanRecord | null | undefined>(plan: T): T {
  if (!plan) return plan;
  const clone: PlanRecord = structuredClone(plan);
  for (const metric of clone.decision_metrics_json || []) {
    const sec = metric.secondary || {};
    metric.secondary = sec;
    const lowhigh = wilsonInterval(sec.numerator, sec.denominator);
    if (!lowhigh) {
      sec.uncertainty = {
        method: 'Wilson score, two-sided 95%',
        status: 'counts unavailable',
      };
      continue;
    }
    const limit = sec.limit;
    const operator = sec.operator;
    const pointPass = sec.meets_limit;
    let status: string;
    if (sec.status !== 'confirmed') {
      status = 'Awaiting settled report';
    } else if (pointPass === false) {
      status = 'Observed rate breaches limit';
    } else if (limit == null) {
      status = 'No numeric limit to compare';
    } else if (operator === '<=') {
      status = lowhigh[1] <= limit ? 'Interval within limit' : 'Interval overlaps limit';
    } else if (operator === '>=') {
      status = lowhigh[0] >= limit ? 'Interval within limit' : 'Interval overlaps limit';
    } else {
      status = 'Limit operator unavailable';
    }
    sec.uncertainty = {
      method: 'Wilson score, two-sided 95%',
      interval_pct: lowhigh,
      status,
      conservative_bound_pct:
        operator === '<=' ? lowhigh[1] : operator === '>=' ? lowhigh[0] : null,
    };
  }
  return clone as T;
}
