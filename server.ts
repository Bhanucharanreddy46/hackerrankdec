import express, { type NextFunction, type Request, type Response } from 'express';
import fs from 'node:fs';
import path from 'node:path';
import {
  analyzeDocument,
  generateEditableLayers,
  runDecisionEvaluation,
  runSemanticSearch,
  streamGeminiChat,
  studioCapabilities,
  StudioHttpError,
  type SearchCandidate,
} from './lib/gemini-studio';
import { PortfolioStore } from './lib/portfolio';
import { addFollowUp, createWorkspace, deleteWorkspace } from './lib/workbench';
import {
  aiStatus,
  cancelWorkspaceAiRun,
  getWorkspaceWithLiveRuns,
  listWorkspacesWithLiveRuns,
  runWorkspaceAgent,
} from './lib/workbench-agent';

const app = express();
const ROOT = process.cwd();
const PUBLIC_DIR = path.join(ROOT, 'public');
const portfolio = new PortfolioStore(ROOT);

app.disable('x-powered-by');
app.use(express.json({ limit: '50mb' }));

// Ensure API responses are never cached
app.use('/api', (_req, res, next) => {
  res.setHeader('Cache-Control', 'no-store');
  next();
});

// Static assets (uploaded assets, generated studio visuals, logo, DOMPurify, Gemini Studio modules)
app.use('/assets', express.static(path.join(PUBLIC_DIR, 'assets'), { maxAge: '1h' }));
app.use('/src/assets/images', express.static(path.join(ROOT, 'src', 'assets', 'images'), { maxAge: '1h' }));

app.get('/logo.svg', (_req, res) => {
  const logoPath = path.join(PUBLIC_DIR, 'logo.svg');
  if (!fs.existsSync(logoPath)) {
    res.status(404).json({ error: 'Not found' });
    return;
  }
  res.setHeader('Content-Type', 'image/svg+xml; charset=utf-8');
  res.setHeader('Cache-Control', 'public, max-age=3600');
  res.sendFile(logoPath);
});

app.get('/vendor/purify.min.js', (_req, res) => {
  const purifyPath = path.join(ROOT, 'node_modules', 'dompurify', 'dist', 'purify.min.js');
  if (!fs.existsSync(purifyPath)) {
    res.status(404).send('DOMPurify not found');
    return;
  }
  res.setHeader('Content-Type', 'application/javascript; charset=utf-8');
  res.setHeader('Cache-Control', 'public, max-age=3600');
  res.sendFile(purifyPath);
});

app.get('/gemini-studio.css', (_req, res) => {
  res.setHeader('Content-Type', 'text/css; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(path.join(PUBLIC_DIR, 'gemini-studio.css'));
});

app.get('/gemini-studio.js', (_req, res) => {
  res.setHeader('Content-Type', 'application/javascript; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(path.join(PUBLIC_DIR, 'gemini-studio.js'));
});

app.get('/firebase-cloud.js', (_req, res) => {
  res.setHeader('Content-Type', 'application/javascript; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(path.join(PUBLIC_DIR, 'firebase-cloud.js'));
});

app.get('/firebase-applet-config.json', (_req, res) => {
  const cfgPath = path.join(ROOT, 'firebase-applet-config.json');
  if (!fs.existsSync(cfgPath)) {
    res.status(404).json({ error: 'Firebase configuration not found' });
    return;
  }
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(cfgPath);
});

// Portfolio & Campaign API routes
app.get('/api/overview', (_req, res) => {
  res.json(portfolio.getOverview());
});

app.get('/api/cases', (req, res) => {
  try {
    const q = typeof req.query.q === 'string' ? req.query.q : '';
    const objective = typeof req.query.objective === 'string' ? req.query.objective : 'all';
    const page = Number(req.query.page || 1);
    const limit = Number(req.query.limit || 50);
    res.json(portfolio.listCases({ q, objective, page, limit }));
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.get('/api/cases/:caseId/workroom-context', (req, res) => {
  try {
    const ctx = portfolio.getCaseWorkroomContext(req.params.caseId);
    if (!ctx) {
      res.status(404).json({ error: 'Unknown case id' });
      return;
    }
    res.json(ctx);
  } catch (err) {
    res.status(500).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.get('/api/cases/:caseId', (req, res) => {
  const detail = portfolio.getCaseDetail(req.params.caseId);
  if (!detail) {
    res.status(404).json({ error: 'Unknown case id' });
    return;
  }
  res.json(detail);
});

app.post('/api/cases/:caseId/replan', (req, res) => {
  try {
    const result = portfolio.replanCase(req.params.caseId);
    if (!result) {
      res.status(404).json({ error: 'Unknown case id' });
      return;
    }
    res.json(result);
  } catch (err) {
    res.status(500).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.get('/api/run/status', (_req, res) => {
  res.json(portfolio.getRunStatus());
});

app.post('/api/run', (_req, res) => {
  const result = portfolio.startBatchRun();
  res.status(result.started ? 202 : 409).json(result);
});

// AI Workroom API routes
app.get('/api/workroom-ai/status', (_req, res) => {
  res.json(aiStatus());
});

app.get('/api/workspaces', (_req, res) => {
  res.json({ workspaces: listWorkspacesWithLiveRuns() });
});

app.get('/api/workspaces/:workId', (req, res) => {
  try {
    const work = getWorkspaceWithLiveRuns(req.params.workId);
    if (!work) {
      res.status(404).json({ error: 'Unknown work item' });
      return;
    }
    res.json(work);
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.post('/api/workspaces', (req, res) => {
  try {
    const work = createWorkspace(req.body as Record<string, unknown>);
    res.status(201).json(work);
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.post('/api/workspaces/:workId/follow-up', (req, res) => {
  try {
    const work = addFollowUp(req.params.workId, req.body as Record<string, unknown>);
    if (!work) {
      res.status(404).json({ error: 'Unknown work item' });
      return;
    }
    res.json(work);
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.post('/api/workspaces/:workId/ai-run', (req, res) => {
  try {
    const work = runWorkspaceAgent(req.params.workId, req.body as Record<string, unknown>);
    if (!work) {
      res.status(404).json({ error: 'Unknown work item' });
      return;
    }
    res.status(202).json(work);
  } catch (err) {
    const status = (err as Error & { statusCode?: number }).statusCode || 400;
    res.status(status).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.post('/api/workspaces/:workId/ai-runs/:runId/cancel', async (req, res) => {
  try {
    const work = await cancelWorkspaceAiRun(req.params.workId, req.params.runId);
    if (!work) {
      res.status(404).json({ error: 'Unknown AI run' });
      return;
    }
    res.json(work);
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

app.delete('/api/workspaces/:workId', (req, res) => {
  try {
    const deleted = deleteWorkspace(req.params.workId);
    res.status(deleted ? 200 : 404).json({ deleted });
  } catch (err) {
    res.status(400).json({ error: err instanceof Error ? err.message : String(err) });
  }
});

// Gemini Studio API routes
function sendStudioError(res: Response, err: unknown): void {
  if (err instanceof StudioHttpError) {
    res.status(err.statusCode).json({ error: err.message, code: err.code || null });
    return;
  }
  const message = err instanceof Error ? err.message : String(err);
  res.status(500).json({ error: message });
}

app.get('/api/gemini/status', (_req, res) => {
  res.json({
    ...studioCapabilities(),
    counts: {
      creatives: portfolio.listCreatives().length,
      cases: portfolio.getOverview().total_cases,
    },
  });
});

app.post('/api/gemini/layers', async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const result = await generateEditableLayers({
      prompt: String(body.prompt || ''),
      mode: (body.mode as 'svg_layering' | 'transparent_cutout' | 'standard_image') || 'svg_layering',
      aspectRatio: typeof body.aspectRatio === 'string' ? body.aspectRatio : '16:9',
      imageSize: typeof body.imageSize === 'string' ? body.imageSize : '1K',
      thinkingLevel: body.thinkingLevel === 'HIGH' ? 'HIGH' : 'MEDIUM',
      referenceImageBase64: typeof body.referenceImageBase64 === 'string' ? body.referenceImageBase64 : undefined,
      referenceImageMimeType: typeof body.referenceImageMimeType === 'string' ? body.referenceImageMimeType : undefined,
    });
    res.json(result);
  } catch (err) {
    sendStudioError(res, err);
  }
});

app.post('/api/gemini/decide', async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    let structuredContext =
      body.structuredContext && typeof body.structuredContext === 'object' && !Array.isArray(body.structuredContext)
        ? (body.structuredContext as Record<string, unknown>)
        : null;

    if (typeof body.caseId === 'string' && body.caseId.trim()) {
      const detail = portfolio.getCaseDetail(body.caseId.trim());
      if (detail) {
        structuredContext = {
          ...(structuredContext || {}),
          case_request: detail.request,
          plan_summary: {
            allocations: detail.plan.allocations_json,
            unallocated_budget_usd: detail.plan.unallocated_budget_usd,
            decision_metrics: detail.plan.decision_metrics_json,
            rationale: detail.plan.rationale,
          },
        };
      }
    }

    const attachment =
      body.attachment && typeof body.attachment === 'object'
        ? {
            dataBase64: String((body.attachment as Record<string, unknown>).dataBase64 || ''),
            mimeType: String((body.attachment as Record<string, unknown>).mimeType || ''),
          }
        : null;

    const result = await runDecisionEvaluation({
      textInput: String(body.textInput || ''),
      structuredContext,
      attachment,
      questions: body.questions as never,
    });
    res.json(result);
  } catch (err) {
    sendStudioError(res, err);
  }
});

app.post('/api/gemini/analyze-doc', async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const result = await analyzeDocument({
      filename: String(body.filename || ''),
      mimeType: typeof body.mimeType === 'string' ? body.mimeType : undefined,
      dataBase64: String(body.dataBase64 || ''),
      mode: (body.mode as 'summary' | 'extract' | 'qa') || 'summary',
      question: typeof body.question === 'string' ? body.question : '',
    });
    res.json(result);
  } catch (err) {
    sendStudioError(res, err);
  }
});

app.post('/api/gemini/embed-search', async (req, res) => {
  try {
    const body = (req.body || {}) as Record<string, unknown>;
    const corpus = String(body.corpus || 'creatives');
    let candidates: SearchCandidate[] = [];

    if (corpus === 'creatives') {
      candidates = portfolio.listCreatives().map((c) => ({
        id: c.id,
        title: c.id,
        subtitle: `${c.type}${c.width && c.height ? ` · ${c.width}×${c.height}` : ''}${c.duration_ms ? ` · ${(c.duration_ms / 1000).toFixed(1)}s` : ''}`,
        category: c.type,
        text: [
          `Creative Asset ${c.id} (${c.type})`,
          c.summary,
          c.visible_text.length ? `Visible text: ${c.visible_text.join(' | ')}` : '',
          c.tags.length ? `Tags: ${c.tags.join(', ')}` : '',
        ]
          .filter(Boolean)
          .join('\n'),
        meta: { tags: c.tags, visible_text: c.visible_text },
      }));
    } else if (corpus === 'cases') {
      candidates = portfolio.listSearchableCases(80).map((c) => ({
        id: c.case_id,
        title: `${c.client_name} · ${c.campaign_id}`,
        subtitle: `${c.objective.replaceAll('_', ' ')} · $${c.budget_usd.toLocaleString()} · as of ${c.as_of}`,
        category: c.objective.replaceAll('_', ' '),
        text: [
          `Client: ${c.client_name}, Campaign: ${c.campaign_id}, Case: ${c.case_id}`,
          `Objective: ${c.objective.replaceAll('_', ' ')}, Guardrail: ${c.secondary_metric} <= ${c.secondary_limit_pct}%`,
          `Budget: $${c.budget_usd}, Allocated: $${c.allocated_usd}, Held: $${c.unallocated_budget_usd}`,
          c.question,
          c.rationale,
        ]
          .filter(Boolean)
          .join('\n'),
        meta: { case_id: c.case_id, client_name: c.client_name, budget_usd: c.budget_usd },
      }));
    } else if (Array.isArray(body.customItems)) {
      candidates = (body.customItems as Array<Record<string, unknown>>)
        .map((item, idx) => ({
          id: String(item.id || `item_${idx + 1}`),
          title: String(item.title || `Item ${idx + 1}`),
          subtitle: typeof item.subtitle === 'string' ? item.subtitle : 'Custom candidate',
          category: 'custom',
          text: String(item.text || '').trim(),
        }))
        .filter((c) => c.text.length > 0);
    }

    const result = await runSemanticSearch({
      queryText: typeof body.queryText === 'string' ? body.queryText : '',
      queryMediaBase64: typeof body.queryMediaBase64 === 'string' ? body.queryMediaBase64 : undefined,
      queryMediaMimeType: typeof body.queryMediaMimeType === 'string' ? body.queryMediaMimeType : undefined,
      candidates,
      topK: Number(body.topK || 12),
    });
    res.json({ ...result, corpus });
  } catch (err) {
    sendStudioError(res, err);
  }
});

app.post('/api/gemini/chat', async (req, res) => {
  const body = (req.body || {}) as Record<string, unknown>;
  let portfolioSnapshot = '';
  if (body.includePortfolioContext !== false) {
    const ov = portfolio.getOverview();
    const unallocated = Math.max(0, ov.campaign_budgets_usd - ov.allocated_usd);
    portfolioSnapshot =
      `Portfolio totals: ${ov.total_cases} client requests (${ov.planned_cases} planned), ` +
      `$${ov.allocated_usd.toLocaleString()} allocated out of $${ov.campaign_budgets_usd.toLocaleString()} combined budgets ` +
      `($${unallocated.toLocaleString()} held for review).`;
    if (typeof body.activeCaseId === 'string' && body.activeCaseId.trim()) {
      const detail = portfolio.getCaseDetail(body.activeCaseId.trim());
      if (detail) {
        portfolioSnapshot += `\nActive Case ${detail.request.case_id}: ${detail.request.client_name} (${detail.request.campaign_id}), objective ${detail.request.objective}, budget $${detail.request.budget_usd}, guardrail ${detail.request.secondary_metric} ${detail.request.secondary_operator} ${detail.request.secondary_limit_pct}%, rationale: ${detail.plan.rationale}`;
      }
    }
  }

  res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
  res.setHeader('Cache-Control', 'no-cache, no-transform');
  res.setHeader('Connection', 'keep-alive');
  res.flushHeaders?.();

  try {
    const stream = streamGeminiChat({
      model: typeof body.model === 'string' ? body.model : 'gemini-4-hydrogen',
      systemInstruction: typeof body.systemInstruction === 'string' ? body.systemInstruction : undefined,
      history: Array.isArray(body.history) ? (body.history as Array<{ role: 'user' | 'model'; text: string }>) : [],
      message: String(body.message || ''),
      portfolioSnapshot,
    });

    for await (const delta of stream) {
      res.write(`data: ${JSON.stringify({ delta })}\n\n`);
    }
    res.write(`data: ${JSON.stringify({ done: true })}\n\n`);
    res.end();
  } catch (err) {
    const httpErr = err instanceof StudioHttpError ? err : new StudioHttpError(500, err instanceof Error ? err.message : String(err));
    res.write(`data: ${JSON.stringify({ error: httpErr.message, status: httpErr.statusCode })}\n\n`);
    res.end();
  }
});

app.all('/api/{*splat}', (_req, res) => {
  res.status(404).json({ error: 'Not found' });
});

// SPA routes serving public/index.html
const sendIndex = (_req: Request, res: Response) => {
  res.setHeader('Content-Type', 'text/html; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(path.join(PUBLIC_DIR, 'index.html'));
};

app.get(
  ['/', '/index.html', '/login', '/signup', '/workroom', '/workroom/:workId', '/layers', '/decide', '/docs', '/search', '/chat'],
  sendIndex,
);

// Global JSON parse / unexpected error handler
app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  if (err && typeof err === 'object' && 'type' in err && (err as { type?: string }).type === 'entity.parse.failed') {
    res.status(400).json({ error: 'Request body must be valid UTF-8 JSON' });
    return;
  }
  const message = err instanceof Error ? err.message : 'Internal server error';
  res.status(500).json({ error: message });
});

const PORT = Number(process.env.PORT) || 3000;
const HOST = '0.0.0.0';

app.listen(PORT, HOST, () => {
  console.log(`Proof & Pace running at http://${HOST}:${PORT}`);
});
