import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import {
  BLUEPRINT_LIMITS,
  buildChatNotePayload,
  buildDecisionRunPayload,
  buildWorkItemPayload,
  isValidFirestoreId,
} from './firebase-payloads';

test('isValidFirestoreId enforces blueprint regex and 128-char cap against ID poisoning', () => {
  assert.equal(isValidFirestoreId('uid_alice_01'), true);
  assert.equal(isValidFirestoreId('case-36_run'), true);
  assert.equal(isValidFirestoreId(''), false);
  assert.equal(isValidFirestoreId('a'.repeat(129)), false);
  assert.equal(isValidFirestoreId('../etc/passwd'), false);
  assert.equal(isValidFirestoreId('bad id with spaces'), false);
});

test('buildWorkItemPayload clamps oversized fields and enforces enum + strict keys', () => {
  const payload = buildWorkItemPayload({
    ownerId: 'uid_alice',
    localWorkId: 'bad id / path! 123',
    title: 'T'.repeat(500),
    goal: 'G'.repeat(9000),
    context: 'C'.repeat(12000),
    status: 'hacked_status',
    summary: 'S'.repeat(6000),
    sourceCaseId: 'case_36',
  });
  assert.equal(payload.ownerId, 'uid_alice');
  assert.equal(isValidFirestoreId(payload.localWorkId), true);
  assert.equal(payload.title.length, BLUEPRINT_LIMITS.titleMax);
  assert.equal(payload.goal.length, BLUEPRINT_LIMITS.goalMax);
  assert.equal(payload.context.length, BLUEPRINT_LIMITS.contextMax);
  assert.equal(payload.summary.length, BLUEPRINT_LIMITS.summaryMax);
  assert.equal(payload.status, 'ready');
  assert.equal(payload.sourceCaseId, 'case_36');
  assert.throws(() =>
    buildWorkItemPayload({ ownerId: 'bad id!', localWorkId: 'w1', title: 'x', goal: 'y' }),
  );
});

test('buildDecisionRunPayload and buildChatNotePayload enforce numeric bounds and blueprint caps', () => {
  const run = buildDecisionRunPayload({
    ownerId: 'uid_bob',
    caseId: 'case_74',
    model: 'gemini-decision-1',
    inputPreview: 'I'.repeat(2500),
    verdictSummary: 'V'.repeat(4000),
    questionCount: 999,
  });
  assert.equal(run.questionCount, BLUEPRINT_LIMITS.questionCountMax);
  assert.equal(run.inputPreview.length, BLUEPRINT_LIMITS.inputPreviewMax);
  assert.equal(run.verdictSummary.length, BLUEPRINT_LIMITS.verdictSummaryMax);

  const lowRun = buildDecisionRunPayload({
    ownerId: 'uid_bob',
    inputPreview: 'Short',
    verdictSummary: 'Ok',
    questionCount: 0,
  });
  assert.equal(lowRun.questionCount, BLUEPRINT_LIMITS.questionCountMin);

  const note = buildChatNotePayload({
    ownerId: 'uid_bob',
    prompt: 'P'.repeat(4000),
    response: 'R'.repeat(18000),
  });
  assert.equal(note.prompt.length, BLUEPRINT_LIMITS.promptMax);
  assert.equal(note.response.length, BLUEPRINT_LIMITS.responseMax);
});

test('firestore.rules covers every collection in firebase-blueprint.json with Dirty Dozen guards', () => {
  const root = process.cwd();
  const blueprint = JSON.parse(fs.readFileSync(path.join(root, 'firebase-blueprint.json'), 'utf8')) as {
    firestore: Record<string, unknown>;
  };
  const rulesPath = fs.existsSync(path.join(root, 'firestore.rules'))
    ? path.join(root, 'firestore.rules')
    : path.join(root, 'DRAFT_firestore.rules');
  const rules = fs.readFileSync(rulesPath, 'utf8');

  // Every collection path in blueprint must be matched in rules
  for (const colPath of Object.keys(blueprint.firestore)) {
    assert.ok(rules.includes(`match ${colPath}`), `Missing match block for ${colPath}`);
  }
  // Global default-deny safety net
  assert.ok(rules.includes('match /{document=**}'));
  assert.ok(rules.includes('allow read, write: if false;'));
  // Verified email, server timestamp, terminal state lock, strict keys, PII non-listing
  assert.ok(rules.includes('request.auth.token.email_verified == true'));
  assert.ok(rules.includes('ts == request.time'));
  assert.ok(rules.includes('isServerTime(incoming().createdAt)'));
  assert.ok(rules.includes("existing().status != 'completed'"));
  assert.ok(rules.includes('allow list: if false;'));
  assert.ok(rules.includes('affectedKeys().hasOnly('));
});
