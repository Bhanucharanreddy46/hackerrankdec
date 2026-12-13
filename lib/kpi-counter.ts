/**
 * Pure numeric metric parsing, easing, and formatting helpers for
 * smooth KPI counting-up animations across Proof & Pace.
 */

export interface ParsedMetric {
  raw: string;
  prefix: string;
  value: number;
  decimals: number;
  useGrouping: boolean;
  suffix: string;
}

const METRIC_RE = /^([^0-9\-+]*?)([-+]?\d[\d,]*(?:\.\d+)?)(.*)$/;

export function parseFormattedMetric(rawInput: string): ParsedMetric | null {
  const raw = String(rawInput ?? '').trim();
  if (!raw || raw === '—' || raw === '-') return null;
  const match = raw.match(METRIC_RE);
  if (!match) return null;

  const [, prefix, numPart, suffix] = match;
  const normalized = numPart.replace(/,/g, '');
  const value = Number(normalized);
  if (!Number.isFinite(value)) return null;

  const dotIdx = normalized.indexOf('.');
  const decimals = dotIdx >= 0 ? normalized.length - dotIdx - 1 : 0;
  const useGrouping = numPart.includes(',') || Math.abs(value) >= 1000;

  return {
    raw,
    prefix,
    value,
    decimals,
    useGrouping,
    suffix,
  };
}

/**
 * Smooth quartic ease-out curve: fast energetic start with a silky settle.
 */
export function easeOutQuart(progress: number): number {
  const t = Math.max(0, Math.min(1, Number.isFinite(progress) ? progress : 0));
  return 1 - Math.pow(1 - t, 4);
}

/**
 * Formats an interpolated value at progress ∈ [0, 1] matching the target's
 * prefix, comma grouping, decimal precision, and suffix.
 */
export function interpolateMetric(
  target: ParsedMetric,
  progress: number,
  fromValue = 0,
): string {
  const t = Math.max(0, Math.min(1, Number.isFinite(progress) ? progress : 0));
  if (t >= 1) return target.raw;

  const eased = easeOutQuart(t);
  const current = fromValue + (target.value - fromValue) * eased;
  const rounded =
    target.decimals > 0
      ? Number(current.toFixed(target.decimals))
      : Math.round(current);

  const formattedNum = rounded.toLocaleString('en-US', {
    useGrouping: target.useGrouping,
    minimumFractionDigits: target.decimals,
    maximumFractionDigits: target.decimals,
  });

  return `${target.prefix}${formattedNum}${target.suffix}`;
}
