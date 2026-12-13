import {
  Background,
  GoogleGenAI,
  ImageTask,
  ThinkingLevel,
  Type,
  type Content,
  type GenerateContentResponse,
  type Part,
} from '@google/genai';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export class StudioHttpError extends Error {
  readonly statusCode: number;
  readonly code?: string;

  constructor(statusCode: number, message: string, code?: string) {
    super(message);
    this.name = 'StudioHttpError';
    this.statusCode = statusCode;
    this.code = code;
  }
}

export const CHAT_MODELS = {
  'gemini-4-hydrogen': {
    id: 'gemini-4-hydrogen',
    label: 'Gemini 4 Hydrogen',
    tier: 'free',
    description: 'General campaign analysis, balanced speed and accuracy',
  },
  'gemini-3.5-flash-lite': {
    id: 'gemini-3.5-flash-lite',
    label: 'Gemini 3.5 Flash Lite',
    tier: 'free',
    description: 'Fast responses for quick Q&A and triage',
  },
  'gemini-4-neon': {
    id: 'gemini-4-neon',
    label: 'Gemini 4 Neon',
    tier: 'paid',
    description: 'Complex interactive strategy, modeling, and math',
  },
  'gemini-4-carbon': {
    id: 'gemini-4-carbon',
    label: 'Gemini 4 Carbon',
    tier: 'paid',
    description: 'Deep reasoning for root-cause audits and guardrail proofs',
  },
} as const;

export type ChatModelId = keyof typeof CHAT_MODELS;

export const ALLOWED_DOC_MIMES: Record<string, string> = {
  '.pdf': 'application/pdf',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  '.txt': 'text/plain',
  '.md': 'text/markdown',
  '.csv': 'text/csv',
  '.json': 'application/json',
};

const VALID_ASPECT_RATIOS = new Set([
  '1:1',
  '2:3',
  '3:2',
  '3:4',
  '4:3',
  '4:5',
  '5:4',
  '9:16',
  '16:9',
  '21:9',
  '1:4',
  '1:8',
  '4:1',
  '8:1',
]);

const VALID_IMAGE_SIZES = new Set(['1K', '2K', '4K']);

function readGeminiKey(): string | null {
  const fromEnv = (process.env.GEMINI_API_KEY || '').trim();
  if (fromEnv) return fromEnv;
  for (const name of ['.env.local', '.env']) {
    const filePath = path.join(process.cwd(), name);
    if (!fs.existsSync(filePath)) continue;
    try {
      const lines = fs.readFileSync(filePath, 'utf-8').split(/\r?\n/);
      for (const raw of lines) {
        const line = raw.trim();
        if (!line || line.startsWith('#')) continue;
        const idx = line.indexOf('=');
        if (idx === -1) continue;
        if (line.slice(0, idx).trim() !== 'GEMINI_API_KEY') continue;
        let val = line.slice(idx + 1).trim();
        if (
          val.length >= 2 &&
          ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'")))
        ) {
          val = val.slice(1, -1).trim();
        }
        if (val) return val;
      }
    } catch {
      continue;
    }
  }
  return null;
}

function requireGeminiKey(): string {
  const key = readGeminiKey();
  if (!key) {
    throw new StudioHttpError(
      503,
      'GEMINI_API_KEY is not configured yet. Please check your API key in the Settings > Secrets panel.',
      'MISSING_API_KEY',
    );
  }
  return key;
}

function createStandardAi(apiKey: string): GoogleGenAI {
  return new GoogleGenAI({
    apiKey,
    httpOptions: {
      headers: { 'User-Agent': 'aistudio-build' },
    },
  });
}

function createDecisionsAi(apiKey: string): GoogleGenAI {
  return new GoogleGenAI({
    apiKey,
    apiVersion: 'v1beta',
    httpOptions: {
      headers: { 'User-Agent': 'aistudio-build' },
    },
  });
}

function createImageBetaAi(apiKey: string): GoogleGenAI {
  return new GoogleGenAI({
    apiKey,
    httpOptions: {
      apiVersion: 'v1beta',
      timeout: 300_000,
      headers: { 'User-Agent': 'aistudio-build' },
    },
  });
}

export function formatGeminiError(err: unknown, modelHint?: string): StudioHttpError {
  if (err instanceof StudioHttpError) return err;
  const raw = err instanceof Error ? err.message : String(err);
  const key = readGeminiKey();
  const safe = (key ? raw.replaceAll(key, '[redacted]') : raw).slice(0, 700);
  const statusFromObj =
    err && typeof err === 'object' && 'status' in err && typeof (err as { status?: unknown }).status === 'number'
      ? (err as { status: number }).status
      : undefined;

  if (statusFromObj === 403 || /PERMISSION_DENIED|API_KEY_INVALID|API key not valid/i.test(safe)) {
    return new StudioHttpError(
      403,
      `Gemini API rejected the key (${safe}). Check or select your API key in the Settings > Secrets panel.`,
      'API_KEY_INVALID',
    );
  }
  if (statusFromObj === 429 || /RESOURCE_EXHAUSTED|quota|rate limit/i.test(safe)) {
    const paidHint =
      modelHint && ['gemini-nano-banana-3', 'gemini-4-neon', 'gemini-4-carbon'].includes(modelHint)
        ? ` ${modelHint} may require a billing-enabled API key in Settings > Secrets.`
        : ' Upgrading to a billing-enabled API key in Settings > Secrets increases quota.';
    return new StudioHttpError(429, `Gemini quota exceeded.${paidHint} (${safe})`, 'RESOURCE_EXHAUSTED');
  }
  if (statusFromObj === 400 || /INVALID_ARGUMENT|safety|prohibited_content|content_blocked/i.test(safe)) {
    return new StudioHttpError(400, safe, 'BAD_REQUEST');
  }
  return new StudioHttpError(statusFromObj && statusFromObj >= 400 ? statusFromObj : 502, safe, 'UPSTREAM_ERROR');
}

export function studioCapabilities() {
  const hasGemini = Boolean(readGeminiKey());
  return {
    gemini_configured: hasGemini,
    models: {
      layers: 'gemini-nano-banana-3',
      decisions: 'gemini-decision-1',
      documents: 'gemini-4-hydrogen',
      embeddings: 'gemini-embedding-2',
      chat: Object.values(CHAT_MODELS),
    },
  };
}

// ---------- Pure helpers (unit-tested) ----------

export function cosineSimilarity(a: number[], b: number[]): number {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length === 0 || a.length !== b.length) {
    throw new Error('Embedding vectors must be non-empty and have equal length');
  }
  let dot = 0;
  let normA = 0;
  let normB = 0;
  for (let i = 0; i < a.length; i += 1) {
    const x = a[i];
    const y = b[i];
    dot += x * y;
    normA += x * x;
    normB += y * y;
  }
  const denom = Math.sqrt(normA) * Math.sqrt(normB);
  if (denom === 0) return 0;
  return Math.max(-1, Math.min(1, dot / denom));
}

export function resolveDocumentMimeType(filename: string, providedMime?: string): string {
  const ext = path.extname(filename || '').toLowerCase();
  if (ext && ALLOWED_DOC_MIMES[ext]) {
    return ALLOWED_DOC_MIMES[ext];
  }
  const normalized = (providedMime || '').trim().toLowerCase();
  const allowedValues = new Set(Object.values(ALLOWED_DOC_MIMES));
  if (allowedValues.has(normalized)) {
    return normalized;
  }
  throw new StudioHttpError(
    400,
    'Unsupported file format. Upload a PDF (.pdf), Word (.docx), Excel (.xlsx), PowerPoint (.pptx), CSV, JSON, TXT, or Markdown file.',
  );
}

export function validateChatModel(model: unknown): ChatModelId {
  const id = typeof model === 'string' && model.trim() ? model.trim() : 'gemini-4-hydrogen';
  if (Object.prototype.hasOwnProperty.call(CHAT_MODELS, id)) {
    return id as ChatModelId;
  }
  throw new StudioHttpError(
    400,
    `Unsupported chat model "${id}". Choose one of: ${Object.keys(CHAT_MODELS).join(', ')}.`,
  );
}

export type DecisionQuestionSpec =
  | {
      type: 'noul';
      instructions: string;
      criteria?: { true_description?: string; false_description?: string };
    }
  | {
      type: 'choice';
      instructions: string;
      criteria: Record<string, string>;
    }
  | {
      type: 'score';
      instructions: string;
      criteria: string[];
    };

export function validateDecisionQuestions(raw: unknown): Record<string, DecisionQuestionSpec> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new StudioHttpError(400, 'questions must be a non-empty object of keyed decision specs');
  }
  const entries = Object.entries(raw as Record<string, unknown>);
  if (entries.length === 0 || entries.length > 100) {
    throw new StudioHttpError(400, 'Provide between 1 and 100 decision questions');
  }
  const out: Record<string, DecisionQuestionSpec> = {};
  for (const [key, specRaw] of entries) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(key)) {
      throw new StudioHttpError(400, `Invalid question key "${key}". Use 1-64 alphanumeric, underscore, or hyphen characters.`);
    }
    if (!specRaw || typeof specRaw !== 'object') {
      throw new StudioHttpError(400, `Question "${key}" must be an object`);
    }
    const spec = specRaw as Record<string, unknown>;
    const instructions = typeof spec.instructions === 'string' ? spec.instructions.trim() : '';
    if (!instructions) {
      throw new StudioHttpError(400, `Question "${key}" requires non-empty instructions`);
    }
    if (spec.type === 'noul') {
      const crit = spec.criteria && typeof spec.criteria === 'object' ? (spec.criteria as Record<string, unknown>) : undefined;
      out[key] = {
        type: 'noul',
        instructions,
        ...(crit
          ? {
              criteria: {
                ...(typeof crit.true_description === 'string' && crit.true_description.trim()
                  ? { true_description: crit.true_description.trim() }
                  : {}),
                ...(typeof crit.false_description === 'string' && crit.false_description.trim()
                  ? { false_description: crit.false_description.trim() }
                  : {}),
              },
            }
          : {}),
      };
    } else if (spec.type === 'choice') {
      if (!spec.criteria || typeof spec.criteria !== 'object' || Array.isArray(spec.criteria)) {
        throw new StudioHttpError(400, `Choice question "${key}" requires a criteria map with 2 to 255 options`);
      }
      const critEntries = Object.entries(spec.criteria as Record<string, unknown>);
      if (critEntries.length < 2 || critEntries.length > 255) {
        throw new StudioHttpError(400, `Choice question "${key}" requires 2 to 255 options`);
      }
      const cleanCriteria: Record<string, string> = {};
      for (const [optKey, optDesc] of critEntries) {
        cleanCriteria[optKey.trim()] = typeof optDesc === 'string' ? optDesc.trim() : '';
      }
      out[key] = { type: 'choice', instructions, criteria: cleanCriteria };
    } else if (spec.type === 'score') {
      if (!Array.isArray(spec.criteria) || spec.criteria.length < 2 || spec.criteria.length > 255) {
        throw new StudioHttpError(400, `Score question "${key}" requires an ordered rubric array of 2 to 255 levels`);
      }
      const cleanLevels = spec.criteria.map((lvl) => String(lvl ?? '').trim());
      if (cleanLevels.some((l) => !l)) {
        throw new StudioHttpError(400, `Score question "${key}" cannot contain empty rubric levels`);
      }
      out[key] = { type: 'score', instructions, criteria: cleanLevels };
    } else {
      throw new StudioHttpError(400, `Question "${key}" has invalid type. Use "noul", "choice", or "score".`);
    }
  }
  return out;
}

// ---------- Feature 1: Create Editable Layers (Nano Banana 3 v1beta) ----------

export interface LayerGenerateRequest {
  prompt: string;
  mode: 'svg_layering' | 'transparent_cutout' | 'standard_image';
  aspectRatio?: string;
  imageSize?: string;
  thinkingLevel?: 'MEDIUM' | 'HIGH';
  referenceImageBase64?: string;
  referenceImageMimeType?: string;
}

export async function generateEditableLayers(req: LayerGenerateRequest) {
  const prompt = (req.prompt || '').trim();
  if (!prompt) {
    throw new StudioHttpError(400, 'Enter a creative prompt to generate editable layers or imagery.');
  }
  const mode = req.mode || 'svg_layering';
  const aspectRatio = req.aspectRatio && VALID_ASPECT_RATIOS.has(req.aspectRatio) ? req.aspectRatio : '16:9';
  const imageSize = req.imageSize && VALID_IMAGE_SIZES.has(req.imageSize) ? req.imageSize : '1K';
  const apiKey = requireGeminiKey();
  const imageBetaAi = createImageBetaAi(apiKey);

  try {
    if (mode === 'svg_layering') {
      const thinkingLevel = req.thinkingLevel === 'HIGH' ? ThinkingLevel.HIGH : ThinkingLevel.MEDIUM;
      const response = await imageBetaAi.models.generateContent({
        model: 'gemini-nano-banana-3',
        contents: {
          parts: [
            {
              text: `${prompt}\n\nOrganize the graphic into clearly separated, semantic <g> layers (e.g., background, visual shapes, callout badge, headline text, CTA) with clean editable <text> elements.`,
            },
          ],
        },
        config: {
          imageConfig: {
            task: ImageTask.SVG_LAYERING,
            aspectRatio,
          },
          thinkingConfig: {
            thinkingLevel,
          },
        },
      });

      let svgMarkup: string | null = null;
      let previewDataUrl: string | null = null;
      const notes: string[] = [];

      for (const part of response.candidates?.[0]?.content?.parts ?? []) {
        if (part.thought) continue;
        if (part.inlineData?.data) {
          const mime = part.inlineData.mimeType || 'image/png';
          if (mime === 'image/svg+xml' || mime.includes('svg')) {
            svgMarkup = Buffer.from(part.inlineData.data, 'base64').toString('utf-8');
          } else if (!previewDataUrl) {
            previewDataUrl = `data:${mime};base64,${part.inlineData.data}`;
          }
        } else if (part.text) {
          notes.push(part.text);
        }
      }

      if (!svgMarkup && !previewDataUrl) {
        throw new StudioHttpError(502, 'Nano Banana 3 did not return an SVG or preview image part.');
      }

      return {
        model: 'gemini-nano-banana-3',
        mode,
        svg: svgMarkup,
        previewDataUrl,
        notes: notes.join('\n').trim(),
      };
    }

    // Standard image or transparent cutout (supports optional reference image for editing)
    const parts: Part[] = [];
    if (req.referenceImageBase64 && req.referenceImageMimeType) {
      parts.push({
        inlineData: {
          data: req.referenceImageBase64,
          mimeType: req.referenceImageMimeType,
        },
      });
    }
    parts.push({ text: prompt });

    const response = await imageBetaAi.models.generateContent({
      model: 'gemini-nano-banana-3',
      contents: { parts },
      config: {
        imageConfig: {
          aspectRatio,
          imageSize,
          background: mode === 'transparent_cutout' ? Background.TRANSPARENT : Background.OPAQUE,
        },
      },
    });

    const images: Array<{ dataUrl: string; mimeType: string }> = [];
    const notes: string[] = [];
    for (const part of response.candidates?.[0]?.content?.parts ?? []) {
      if (part.thought) continue;
      if (part.inlineData?.data) {
        const mime = part.inlineData.mimeType || 'image/png';
        images.push({ dataUrl: `data:${mime};base64,${part.inlineData.data}`, mimeType: mime });
      } else if (part.text) {
        notes.push(part.text);
      }
    }

    if (images.length === 0) {
      throw new StudioHttpError(502, 'Nano Banana 3 did not return an image.');
    }

    return {
      model: 'gemini-nano-banana-3',
      mode,
      svg: null,
      previewDataUrl: images[0].dataUrl,
      images,
      notes: notes.join('\n').trim(),
    };
  } catch (err) {
    throw formatGeminiError(err, 'gemini-nano-banana-3');
  }
}

// ---------- Feature 2: Sort, Score & Decide (Decisions API - gemini-decision-1) ----------

export interface DecisionRequest {
  textInput: string;
  structuredContext?: Record<string, unknown> | null;
  attachment?: {
    dataBase64: string;
    mimeType: string;
  } | null;
  questions: Record<string, DecisionQuestionSpec>;
}

export async function runDecisionEvaluation(req: DecisionRequest) {
  const textInput = (req.textInput || '').trim();
  const hasContext = req.structuredContext && Object.keys(req.structuredContext).length > 0;
  if (!textInput && !hasContext && !req.attachment?.dataBase64) {
    throw new StudioHttpError(400, 'Provide campaign evidence text, a case preset, or an attachment to evaluate.');
  }
  const questions = validateDecisionQuestions(req.questions);
  const apiKey = requireGeminiKey();
  const decisionsAi = createDecisionsAi(apiKey);

  const inputBlocks: Array<Record<string, unknown>> = [];
  if (hasContext) {
    inputBlocks.push({ type: 'text', text: `${JSON.stringify(req.structuredContext)}\n` });
  }
  if (textInput) {
    inputBlocks.push({ type: 'text', text: `${textInput}\n` });
  }
  if (req.attachment?.dataBase64 && req.attachment?.mimeType) {
    const mime = req.attachment.mimeType.toLowerCase();
    if (mime.startsWith('image/')) {
      inputBlocks.push({
        type: 'image',
        data: req.attachment.dataBase64,
        mime_type: mime,
        resolution: 'low',
      });
    } else if (mime === 'application/pdf') {
      inputBlocks.push({
        type: 'document',
        data: req.attachment.dataBase64,
        mime_type: 'application/pdf',
      });
    }
  }

  try {
    const result = await decisionsAi.decisions.create({
      model: 'gemini-decision-1',
      input: inputBlocks as never,
      questions: questions as never,
    });

    if (!result.answers) {
      const feedback = (result as { prompt_feedback?: unknown }).prompt_feedback;
      throw new StudioHttpError(
        400,
        `Decision evaluation returned no answers${feedback ? ` (${JSON.stringify(feedback)})` : ''}.`,
      );
    }

    return {
      model: 'gemini-decision-1',
      answers: result.answers,
      usage: (result as { usage?: unknown }).usage ?? null,
    };
  } catch (err) {
    throw formatGeminiError(err, 'gemini-decision-1');
  }
}

// ---------- Feature 3: Analyze Docs & Files (gemini-4-hydrogen) ----------

export interface DocumentAnalyzeRequest {
  filename: string;
  mimeType?: string;
  dataBase64: string;
  mode: 'summary' | 'extract' | 'qa';
  question?: string;
}

export async function analyzeDocument(req: DocumentAnalyzeRequest) {
  if (!req.filename || !req.dataBase64) {
    throw new StudioHttpError(400, 'Upload a PDF, Word (.docx), Excel (.xlsx), or PowerPoint (.pptx) file first.');
  }
  const mimeType = resolveDocumentMimeType(req.filename, req.mimeType);
  const rawBytes = Buffer.byteLength(req.dataBase64, 'base64');
  if (rawBytes === 0) {
    throw new StudioHttpError(400, 'The uploaded file is empty.');
  }
  if (rawBytes > 25 * 1024 * 1024) {
    throw new StudioHttpError(400, 'File exceeds the 25 MB limit.');
  }

  const mode = req.mode || 'summary';
  const question = (req.question || '').trim();
  const apiKey = requireGeminiKey();
  const ai = createStandardAi(apiKey);

  const filePart: Part = {
    inlineData: {
      mimeType,
      data: req.dataBase64,
    },
  };

  try {
    if (mode === 'summary') {
      const promptText =
        `Analyze the uploaded file "${req.filename}" (${mimeType}). ` +
        `Provide an executive summary, key points, concrete extracted metrics (with exact numbers/units from the file), risks or missing evidence, and recommended next actions. ` +
        (question ? `Also specifically address: ${question}` : '') +
        ` Ground every claim strictly in the uploaded file.`;

      const response: GenerateContentResponse = await ai.models.generateContent({
        model: 'gemini-4-hydrogen',
        contents: { parts: [filePart, { text: promptText }] },
        config: {
          systemInstruction:
            'You are a meticulous campaign and business document analyst. Ground all claims strictly in the supplied file. Never invent numbers, dates, or citations.',
          responseMimeType: 'application/json',
          responseSchema: {
            type: Type.OBJECT,
            properties: {
              title: { type: Type.STRING, description: 'Concise document title or subject' },
              executiveSummary: { type: Type.STRING, description: '2-4 sentence grounded summary' },
              keyPoints: {
                type: Type.ARRAY,
                items: { type: Type.STRING },
                description: 'Key grounded takeaways citing pages, slides, or sections when visible',
              },
              extractedMetrics: {
                type: Type.ARRAY,
                items: {
                  type: Type.OBJECT,
                  properties: {
                    label: { type: Type.STRING },
                    value: { type: Type.STRING },
                    context: { type: Type.STRING },
                  },
                },
              },
              risksAndGaps: {
                type: Type.ARRAY,
                items: { type: Type.STRING },
              },
              recommendedActions: {
                type: Type.ARRAY,
                items: { type: Type.STRING },
              },
            },
          },
        },
      });

      const parsed = JSON.parse((response.text ?? '{}').trim());
      return {
        model: 'gemini-4-hydrogen',
        filename: req.filename,
        mimeType,
        sizeBytes: rawBytes,
        mode,
        structured: parsed,
      };
    }

    if (mode === 'extract') {
      const promptText =
        `Extract structured tabular data and key records from "${req.filename}" (${mimeType}). ` +
        (question ? `Focus extraction on: ${question}. ` : '') +
        `Return clean tables with column headers and rows strictly grounded in the file.`;

      const response: GenerateContentResponse = await ai.models.generateContent({
        model: 'gemini-4-hydrogen',
        contents: { parts: [filePart, { text: promptText }] },
        config: {
          systemInstruction:
            'You extract exact structured tables and fields from uploaded documents. Keep values faithful to the source file and leave missing cells as "—".',
          responseMimeType: 'application/json',
          responseSchema: {
            type: Type.OBJECT,
            properties: {
              summary: { type: Type.STRING },
              tables: {
                type: Type.ARRAY,
                items: {
                  type: Type.OBJECT,
                  properties: {
                    name: { type: Type.STRING },
                    headers: { type: Type.ARRAY, items: { type: Type.STRING } },
                    rows: {
                      type: Type.ARRAY,
                      items: {
                        type: Type.ARRAY,
                        items: { type: Type.STRING },
                      },
                    },
                  },
                },
              },
              notes: { type: Type.ARRAY, items: { type: Type.STRING } },
            },
          },
        },
      });

      const parsed = JSON.parse((response.text ?? '{}').trim());
      return {
        model: 'gemini-4-hydrogen',
        filename: req.filename,
        mimeType,
        sizeBytes: rawBytes,
        mode,
        structured: parsed,
      };
    }

    // Grounded Q&A
    const qaPrompt =
      question || 'Summarize the most important decisions, numbers, and caveats in this document.';
    const response: GenerateContentResponse = await ai.models.generateContent({
      model: 'gemini-4-hydrogen',
      contents: { parts: [filePart, { text: qaPrompt }] },
      config: {
        systemInstruction:
          'Answer the user question strictly from the uploaded document. Quote or reference specific slides, sheets, pages, or sections when available. If the file does not contain the answer, state that clearly.',
      },
    });

    return {
      model: 'gemini-4-hydrogen',
      filename: req.filename,
      mimeType,
      sizeBytes: rawBytes,
      mode,
      answer: (response.text ?? '').trim(),
    };
  } catch (err) {
    throw formatGeminiError(err, 'gemini-4-hydrogen');
  }
}

// ---------- Feature 4: Smart Search & Match (gemini-embedding-2) ----------

export interface SearchCandidate {
  id: string;
  title: string;
  subtitle?: string;
  category?: string;
  text: string;
  meta?: Record<string, unknown>;
}

export interface SemanticSearchRequest {
  queryText?: string;
  queryMediaBase64?: string;
  queryMediaMimeType?: string;
  candidates: SearchCandidate[];
  topK?: number;
}

const embeddingCache = new Map<string, number[]>();

function cacheKeyForCandidate(candidate: SearchCandidate): string {
  const hash = crypto.createHash('sha1').update(`${candidate.id}\n${candidate.text}`).digest('hex');
  return hash;
}

export async function runSemanticSearch(req: SemanticSearchRequest) {
  const queryText = (req.queryText || '').trim();
  const hasMedia = Boolean(req.queryMediaBase64 && req.queryMediaMimeType);
  if (!queryText && !hasMedia) {
    throw new StudioHttpError(400, 'Enter a search query or upload a reference image or audio clip.');
  }
  if (!Array.isArray(req.candidates) || req.candidates.length === 0) {
    throw new StudioHttpError(400, 'No candidate records available to match against.');
  }

  const apiKey = requireGeminiKey();
  const ai = createStandardAi(apiKey);

  try {
    // 1. Embed query (text, image, audio, or multimodal combination)
    const queryParts: Part[] = [];
    if (queryText) {
      queryParts.push({ text: queryText });
    }
    if (hasMedia && req.queryMediaBase64 && req.queryMediaMimeType) {
      queryParts.push({
        inlineData: {
          data: req.queryMediaBase64,
          mimeType: req.queryMediaMimeType,
        },
      });
    }

    const queryResult = await ai.models.embedContent({
      model: 'gemini-embedding-2',
      contents: queryParts.length === 1 && queryParts[0].text ? queryParts[0].text : [{ parts: queryParts }],
    });

    const queryVec = queryResult.embeddings?.[0]?.values;
    if (!queryVec || queryVec.length === 0) {
      throw new StudioHttpError(502, 'Gemini Embedding 2 did not return a query embedding vector.');
    }

    // 2. Embed uncached candidates in batches of 32
    const uncached: Array<{ key: string; candidate: SearchCandidate }> = [];
    for (const c of req.candidates) {
      const k = cacheKeyForCandidate(c);
      if (!embeddingCache.has(k)) {
        uncached.push({ key: k, candidate: c });
      }
    }

    const BATCH_SIZE = 32;
    for (let i = 0; i < uncached.length; i += BATCH_SIZE) {
      const batch = uncached.slice(i, i + BATCH_SIZE);
      const batchRes = await ai.models.embedContent({
        model: 'gemini-embedding-2',
        contents: batch.map((b) => b.candidate.text),
      });
      const embeddings = batchRes.embeddings ?? [];
      for (let j = 0; j < batch.length; j += 1) {
        const vals = embeddings[j]?.values;
        if (vals && vals.length > 0) {
          embeddingCache.set(batch[j].key, vals);
        }
      }
    }

    // 3. Score by cosine similarity & sort descending
    const scored = req.candidates
      .map((c) => {
        const vec = embeddingCache.get(cacheKeyForCandidate(c));
        if (!vec || vec.length !== queryVec.length) return null;
        const similarity = cosineSimilarity(queryVec, vec);
        return {
          ...c,
          similarity: Math.round(similarity * 10000) / 10000,
          matchPct: Math.round(Math.max(0, similarity) * 1000) / 10,
        };
      })
      .filter((item): item is NonNullable<typeof item> => item !== null)
      .sort((a, b) => b.similarity - a.similarity);

    const topK = Math.max(1, Math.min(50, Number(req.topK || 12)));
    return {
      model: 'gemini-embedding-2',
      queryDimensions: queryVec.length,
      totalEvaluated: scored.length,
      cachedCount: req.candidates.length - uncached.length,
      matches: scored.slice(0, topK),
    };
  } catch (err) {
    throw formatGeminiError(err, 'gemini-embedding-2');
  }
}

// ---------- Feature 5: Multi-Turn Gemini Chatbot (SSE Streaming) ----------

export interface ChatTurnInput {
  role: 'user' | 'model';
  text: string;
}

export interface ChatStreamRequest {
  model?: string;
  systemInstruction?: string;
  history?: ChatTurnInput[];
  message: string;
  portfolioSnapshot?: string;
}

export async function* streamGeminiChat(req: ChatStreamRequest): AsyncGenerator<string, void, void> {
  const message = (req.message || '').trim();
  if (!message) {
    throw new StudioHttpError(400, 'Enter a message to send to the Gemini analyst.');
  }
  const model = validateChatModel(req.model);
  const apiKey = requireGeminiKey();
  const ai = createStandardAi(apiKey);

  const baseInstruction =
    (req.systemInstruction || '').trim() ||
    'You are the Proof & Pace Campaign Decision Strategist. Help marketers evaluate campaign performance, budget allocation, statistical guardrails (Wilson confidence intervals, return/refund limits), and creative tests with clear, concise, evidence-first recommendations.';

  const fullInstruction = req.portfolioSnapshot
    ? `${baseInstruction}\n\nLIVE PORTFOLIO CONTEXT:\n${req.portfolioSnapshot}`
    : baseInstruction;

  const history: Content[] = Array.isArray(req.history)
    ? req.history
        .filter((h) => h && (h.role === 'user' || h.role === 'model') && typeof h.text === 'string' && h.text.trim())
        .slice(-30)
        .map((h) => ({
          role: h.role,
          parts: [{ text: h.text }],
        }))
    : [];

  try {
    const chat = ai.chats.create({
      model,
      history,
      config: {
        systemInstruction: fullInstruction,
      },
    });

    const streamResponse = await chat.sendMessageStream({ message });
    for await (const chunk of streamResponse) {
      const c = chunk as GenerateContentResponse;
      if (c.text) {
        yield c.text;
      }
    }
  } catch (err) {
    throw formatGeminiError(err, model);
  }
}
