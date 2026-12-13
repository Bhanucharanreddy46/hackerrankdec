import assert from 'node:assert/strict';
import test from 'node:test';
import { easeOutQuart, interpolateMetric, parseFormattedMetric } from './kpi-counter';

test('parseFormattedMetric parses integers, currency, decimals, percentages, and ignores placeholders', () => {
  assert.equal(parseFormattedMetric('—'), null);
  assert.equal(parseFormattedMetric(''), null);

  const cases = parseFormattedMetric('500');
  assert.deepEqual(cases, {
    raw: '500',
    prefix: '',
    value: 500,
    decimals: 0,
    useGrouping: false,
    suffix: '',
  });

  const alloc = parseFormattedMetric('$56,750');
  assert.deepEqual(alloc, {
    raw: '$56,750',
    prefix: '$',
    value: 56750,
    decimals: 0,
    useGrouping: true,
    suffix: '',
  });

  const share = parseFormattedMetric('81%');
  assert.deepEqual(share, {
    raw: '81%',
    prefix: '',
    value: 81,
    decimals: 0,
    useGrouping: false,
    suffix: '%',
  });

  const decimal = parseFormattedMetric('$12.50');
  assert.equal(decimal?.decimals, 2);
  assert.equal(decimal?.value, 12.5);
});

test('easeOutQuart and interpolateMetric produce smooth monotonic values ending on exact target string', () => {
  assert.equal(easeOutQuart(0), 0);
  assert.equal(easeOutQuart(1), 1);
  assert.ok(easeOutQuart(0.5) > 0.9 && easeOutQuart(0.5) < 1);

  const alloc = parseFormattedMetric('$56,750')!;
  assert.equal(interpolateMetric(alloc, 0), '$0');
  const mid = interpolateMetric(alloc, 0.35);
  assert.match(mid, /^\$[\d,]+$/);
  assert.notEqual(mid, '$0');
  assert.notEqual(mid, '$56,750');
  assert.equal(interpolateMetric(alloc, 1), '$56,750');

  // Supports animating cleanly between updated values
  const fromPrev = interpolateMetric(alloc, 0, 40000);
  assert.equal(fromPrev, '$40,000');
});
