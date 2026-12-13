/**
 * Pure payload sanitization and validation helpers synced verbatim with
 * firebase-blueprint.json & firestore.rules.
 */

export const ID_PATTERN = /^[a-zA-Z0-9_-]+$/;
export const OPTIONAL_ID_PATTERN = /^[a-zA-Z0-9_-]*$/;

export const BLUEPRINT_LIMITS = {
  idMax: 128,
  displayNameMax: 120,
  emailMax: 200,
  photoUrlMax: 500,
  titleMax: 140,
  goalMax: 5000,
  contextMax: 8000,
  summaryMax: 4000,
  caseIdMax: 64,
  modelMax: 64,
  personaMax: 64,
  inputPreviewMax: 1000,
  verdictSummaryMax: 2000,
  promptMax: 2000,
  responseMax: 12000,
  questionCountMin: 1,
  questionCountMax: 20,
} as const;

export const WORK_ITEM_STATUSES = ['ready', 'running', 'completed', 'failed'] as const;
export type WorkItemStatus = (typeof WORK_ITEM_STATUSES)[number];

export function isValidFirestoreId(value: unknown): value is string {
  return typeof value === 'string' && value.length >= 1 && value.length <= BLUEPRINT_LIMITS.idMax && ID_PATTERN.test(value);
}

export function sanitizeId(raw: unknown, fallbackPrefix = 'item'): string {
  const cleaned = String(raw ?? '')
    .trim()
    .replace(/[^a-zA-Z0-9_-]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, BLUEPRINT_LIMITS.idMax);
  return cleaned || `${fallbackPrefix}_${Date.now()}`;
}

export function clampText(raw: unknown, maxLen: number, fallback = ''): string {
  const text = String(raw ?? '').trim();
  const value = text || fallback;
  return value.slice(0, maxLen);
}

export interface SanitizedWorkItemPayload {
  ownerId: string;
  localWorkId: string;
  title: string;
  goal: string;
  context: string;
  status: WorkItemStatus;
  summary: string;
  sourceCaseId?: string;
}

export function buildWorkItemPayload(input: {
  ownerId: string;
  localWorkId: string;
  title: string;
  goal: string;
  context?: string;
  status?: string;
  summary?: string;
  sourceCaseId?: string;
}): SanitizedWorkItemPayload {
  if (!isValidFirestoreId(input.ownerId)) {
    throw new Error('Invalid ownerId');
  }
  const localWorkId = sanitizeId(input.localWorkId, 'work');
  const title = clampText(input.title, BLUEPRINT_LIMITS.titleMax, 'Untitled workroom task');
  const goal = clampText(input.goal, BLUEPRINT_LIMITS.goalMax, 'Review campaign evidence and guardrails.');
  const context = clampText(input.context ?? '', BLUEPRINT_LIMITS.contextMax, '');
  const rawStatus = String(input.status || 'ready') as WorkItemStatus;
  const status: WorkItemStatus = WORK_ITEM_STATUSES.includes(rawStatus) ? rawStatus : 'ready';
  const summary = clampText(input.summary ?? '', BLUEPRINT_LIMITS.summaryMax, '');
  const payload: SanitizedWorkItemPayload = {
    ownerId: input.ownerId,
    localWorkId,
    title,
    goal,
    context,
    status,
    summary,
  };
  if (input.sourceCaseId) {
    const cleanCase = String(input.sourceCaseId)
      .trim()
      .replace(/[^a-zA-Z0-9_-]+/g, '_')
      .slice(0, BLUEPRINT_LIMITS.caseIdMax);
    if (cleanCase && OPTIONAL_ID_PATTERN.test(cleanCase)) {
      payload.sourceCaseId = cleanCase;
    }
  }
  return payload;
}

export interface SanitizedDecisionRunPayload {
  ownerId: string;
  caseId: string;
  model: string;
  inputPreview: string;
  verdictSummary: string;
  questionCount: number;
}

export function buildDecisionRunPayload(input: {
  ownerId: string;
  caseId?: string;
  model?: string;
  inputPreview: string;
  verdictSummary: string;
  questionCount: number;
}): SanitizedDecisionRunPayload {
  if (!isValidFirestoreId(input.ownerId)) {
    throw new Error('Invalid ownerId');
  }
  const caseId = sanitizeId(input.caseId || 'custom', 'custom').slice(0, BLUEPRINT_LIMITS.caseIdMax);
  const model = clampText(input.model || 'gemini-decision-1', BLUEPRINT_LIMITS.modelMax, 'gemini-decision-1');
  const inputPreview = clampText(input.inputPreview, BLUEPRINT_LIMITS.inputPreviewMax, 'Manual campaign evidence');
  const verdictSummary = clampText(input.verdictSummary, BLUEPRINT_LIMITS.verdictSummaryMax, 'Evaluated');
  const rawCount = Math.round(Number(input.questionCount || 1));
  const questionCount = Math.min(
    BLUEPRINT_LIMITS.questionCountMax,
    Math.max(BLUEPRINT_LIMITS.questionCountMin, Number.isFinite(rawCount) ? rawCount : 1),
  );
  return {
    ownerId: input.ownerId,
    caseId,
    model,
    inputPreview,
    verdictSummary,
    questionCount,
  };
}

export interface SanitizedChatNotePayload {
  ownerId: string;
  model: string;
  persona: string;
  prompt: string;
  response: string;
}

export function buildChatNotePayload(input: {
  ownerId: string;
  model?: string;
  persona?: string;
  prompt: string;
  response: string;
}): SanitizedChatNotePayload {
  if (!isValidFirestoreId(input.ownerId)) {
    throw new Error('Invalid ownerId');
  }
  return {
    ownerId: input.ownerId,
    model: clampText(input.model || 'gemini-4-hydrogen', BLUEPRINT_LIMITS.modelMax, 'gemini-4-hydrogen'),
    persona: clampText(input.persona || 'strategist', BLUEPRINT_LIMITS.personaMax, 'strategist'),
    prompt: clampText(input.prompt, BLUEPRINT_LIMITS.promptMax, 'Strategist inquiry'),
    response: clampText(input.response, BLUEPRINT_LIMITS.responseMax, 'No response captured'),
  };
}
