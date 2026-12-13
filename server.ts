import express, { type NextFunction, type Request, type Response } from 'express';
import fs from 'node:fs';
import path from 'node:path';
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
app.use(express.json({ limit: '10mb' }));

// Ensure API responses are never cached
app.use('/api', (_req, res, next) => {
  res.setHeader('Cache-Control', 'no-store');
  next();
});

// Static logo with caching matching webapp.py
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

app.all('/api/{*splat}', (_req, res) => {
  res.status(404).json({ error: 'Not found' });
});

// SPA routes serving public/index.html
const sendIndex = (_req: Request, res: Response) => {
  res.setHeader('Content-Type', 'text/html; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.sendFile(path.join(PUBLIC_DIR, 'index.html'));
};

app.get(['/', '/index.html', '/workroom', '/workroom/:workId'], sendIndex);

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
