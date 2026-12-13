import assert from 'node:assert/strict';
import test from 'node:test';
import {
  cosineSimilarity,
  formatGeminiError,
  resolveDocumentMimeType,
  validateChatModel,
  validateDecisionQuestions,
} from './gemini-studio';

test('cosineSimilarity computes exact similarity for unit, orthogonal, opposite, and zero vectors', () => {
  assert.ok(Math.abs(cosineSimilarity([1, 0, 0], [1, 0, 0]) - 1) < 1e-9);
  assert.ok(Math.abs(cosineSimilarity([1, 0], [0, 1]) - 0) < 1e-9);
  assert.ok(Math.abs(cosineSimilarity([2, -2], [-2, 2]) - -1) < 1e-9);
  assert.equal(cosineSimilarity([0, 0, 0], [1, 2, 3]), 0);
  assert.throws(() => cosineSimilarity([1, 2], [1, 2, 3]), /equal length/);
});

test('resolveDocumentMimeType maps PDF, DOCX, XLSX, PPTX accurately and rejects unsupported types', () => {
  assert.equal(resolveDocumentMimeType('Q2_Brief.pdf'), 'application/pdf');
  assert.equal(
    resolveDocumentMimeType('Campaign_Notes.docx'),
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  );
  assert.equal(
    resolveDocumentMimeType('Performance_Export.xlsx'),
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  );
  assert.equal(
    resolveDocumentMimeType('Executive_Deck.pptx'),
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  );
  assert.throws(() => resolveDocumentMimeType('archive.exe', 'application/octet-stream'), /Unsupported file format/);
});

test('validateChatModel accepts active Gemini 4 and 3.5 Lite models and rejects deprecated models', () => {
  assert.equal(validateChatModel(undefined), 'gemini-4-hydrogen');
  assert.equal(validateChatModel('gemini-4-hydrogen'), 'gemini-4-hydrogen');
  assert.equal(validateChatModel('gemini-3.5-flash-lite'), 'gemini-3.5-flash-lite');
  assert.equal(validateChatModel('gemini-4-neon'), 'gemini-4-neon');
  assert.equal(validateChatModel('gemini-4-carbon'), 'gemini-4-carbon');
  assert.throws(() => validateChatModel('gemini-1.5-flash'), /Unsupported chat model/);
  assert.throws(() => validateChatModel('gemini-2.0-flash'), /Unsupported chat model/);
});

test('validateDecisionQuestions enforces Decisions API schema for noul, choice, and score', () => {
  const validated = validateDecisionQuestions({
    guardrail_ok: {
      type: 'noul',
      instructions: 'Does the campaign stay within the return rate limit?',
      criteria: { true_description: 'Within limit', false_description: 'Exceeds limit' },
    },
    routing_action: {
      type: 'choice',
      instructions: 'Choose the right budget action.',
      criteria: {
        approve_scale: 'Scale spend',
        hold_monitor: 'Hold and wait',
        other: 'Needs manual escalation',
      },
    },
    readiness: {
      type: 'score',
      instructions: 'Rate rollout readiness.',
      criteria: ['Blocked', 'High risk', 'Conditional', 'Ready'],
    },
  });

  assert.equal(validated.guardrail_ok.type, 'noul');
  assert.equal(validated.routing_action.type, 'choice');
  assert.equal(validated.readiness.type, 'score');

  assert.throws(
    () =>
      validateDecisionQuestions({
        'bad key!': { type: 'noul', instructions: 'Invalid key' },
      }),
    /Invalid question key/,
  );

  assert.throws(
    () =>
      validateDecisionQuestions({
        only_one: { type: 'choice', instructions: 'Pick one', criteria: { a: 'Only option' } },
      }),
    /2 to 255 options/,
  );
});

test('formatGeminiError maps 403/429 cleanly and redacts API key values', () => {
  const prev = process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY = 'secret-test-key-xyz';
  try {
    const authErr = formatGeminiError(new Error('PERMISSION_DENIED using secret-test-key-xyz'));
    assert.equal(authErr.statusCode, 403);
    assert.ok(!authErr.message.includes('secret-test-key-xyz'));
    assert.ok(authErr.message.includes('Settings > Secrets'));

    const quotaErr = formatGeminiError(new Error('429 RESOURCE_EXHAUSTED'), 'gemini-nano-banana-3');
    assert.equal(quotaErr.statusCode, 429);
    assert.ok(quotaErr.message.includes('billing-enabled API key'));
  } finally {
    if (prev === undefined) delete process.env.GEMINI_API_KEY;
    else process.env.GEMINI_API_KEY = prev;
  }
});
