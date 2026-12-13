import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export const WORK_DIR = path.join(process.cwd(), 'local_workspaces');
export const MAX_FILE_BYTES = 1_000_000;
export const MAX_TURN_BYTES = 4_000_000;
export const MAX_WORKSPACE_BYTES = 12_000_000;
export const MAX_FILES_PER_TURN = 5;
export const MAX_ROWS = 20_000;
export const ALLOWED_EXTENSIONS = new Set(['.csv', '.json', '.txt', '.md']);

export interface WorkspaceFile {
  name: string;
  content: string;
}

export interface WorkspaceTurn {
  created_at: string;
  message: string;
  context: string;
  files: WorkspaceFile[];
}

export interface AiRunRecord {
  run_id: string;
  created_at: string;
  updated_at: string;
  model: string;
  engine: string;
  task: string;
  status: string;
  progress: string;
  output: string;
  error: string | null;
  files_sent: string[];
  file_bytes_sent: number;
  stale?: boolean;
  started_at?: string;
  completed_at?: string;
  elapsed_seconds?: number;
  session_id?: string | null;
  cancel_requested?: boolean;
}

export interface WorkspaceRecord {
  work_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  turns: WorkspaceTurn[];
  analysis: Record<string, unknown>;
  analyses: Array<Record<string, unknown>>;
  ai_runs?: AiRunRecord[];
}

export function nowIso(): string {
  return new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00');
}

export function safeWorkId(workId: string): string {
  if (!/^work_[0-9a-f]{12}$/.test(String(workId || ''))) {
    throw new Error('Invalid work item ID');
  }
  return workId;
}

export function cleanText(value: unknown, limit: number, label: string, required = false): string {
  const raw = value == null ? '' : value;
  if (typeof raw !== 'string') {
    throw new Error(`${label} must be text`);
  }
  const trimmed = raw.trim();
  if (trimmed.length > limit) {
    throw new Error(`${label} is too long (maximum ${limit.toLocaleString('en-US')} characters)`);
  }
  if (required && !trimmed) {
    throw new Error(`${label} is required`);
  }
  return trimmed;
}

export function cleanFiles(value: unknown): WorkspaceFile[] {
  if (value == null) return [];
  if (!Array.isArray(value) || value.length > MAX_FILES_PER_TURN) {
    throw new Error(`Attach up to ${MAX_FILES_PER_TURN} files per update`);
  }
  const cleaned: WorkspaceFile[] = [];
  let total = 0;
  for (const item of value) {
    if (!item || typeof item !== 'object') {
      throw new Error('Each attachment must include a filename and text content');
    }
    const obj = item as Record<string, unknown>;
    const rawName = String(obj.name || 'attachment.txt').replaceAll('\\', '/').split('/').pop() || 'attachment.txt';
    const name =
      rawName
        .replace(/[^A-Za-z0-9._ -]/g, '_')
        .replace(/^[ .]+|[ .]+$/g, '')
        .slice(0, 120) || 'attachment.txt';
    const ext = path.extname(name).toLowerCase();
    if (!ALLOWED_EXTENSIONS.has(ext)) {
      throw new Error(`Unsupported file type for ${name}; use CSV, JSON, TXT, or Markdown`);
    }
    const content = obj.content;
    if (typeof content !== 'string') {
      throw new Error(`${name} must be uploaded as readable text`);
    }
    if (content.includes('\u0000')) {
      throw new Error(`${name} contains binary data; upload a text or CSV export`);
    }
    const size = Buffer.byteLength(content, 'utf-8');
    if (size > MAX_FILE_BYTES) {
      throw new Error(`${name} is larger than 1 MB`);
    }
    total += size;
    cleaned.push({ name, content });
  }
  if (total > MAX_TURN_BYTES) {
    throw new Error('Attachments in this update exceed 4 MB total');
  }
  return cleaned;
}

function workFilePath(workId: string, dir = WORK_DIR): string {
  return path.join(dir, `${safeWorkId(workId)}.json`);
}

export function readWorkspaceRaw(workId: string, dir = WORK_DIR): WorkspaceRecord | null {
  const filePath = workFilePath(workId, dir);
  if (!fs.existsSync(filePath)) return null;
  return JSON.parse(fs.readFileSync(filePath, 'utf-8')) as WorkspaceRecord;
}

export function writeWorkspaceRaw(work: WorkspaceRecord, dir = WORK_DIR): void {
  fs.mkdirSync(dir, { recursive: true });
  const filePath = workFilePath(work.work_id, dir);
  const tmpPath = `${filePath}.tmp`;
  fs.writeFileSync(tmpPath, JSON.stringify(work) + '\n', 'utf-8');
  fs.renameSync(tmpPath, filePath);
}

export function toPublicWorkspace(work: WorkspaceRecord, includeAiRuns = true) {
  const turns = (work.turns || []).map((turn, turnIndex) => ({
    created_at: turn.created_at,
    message: turn.message || '',
    context: turn.context || '',
    files: (turn.files || []).map((f, fileIndex) => ({
      name: f.name,
      size_bytes: Buffer.byteLength(f.content || '', 'utf-8'),
      turn_index: turnIndex,
      file_index: fileIndex,
    })),
  }));
  const aiRuns = includeAiRuns
    ? (work.ai_runs || []).map((run) => {
        const { session_id: _s, cancel_requested: _c, ...rest } = run;
        return rest;
      })
    : [];
  return {
    work_id: work.work_id,
    title: work.title,
    created_at: work.created_at,
    updated_at: work.updated_at,
    turns,
    analysis: work.analysis,
    analysis_count: (work.analyses || []).length,
    ai_runs: aiRuns,
  };
}

export function listWorkspaces(dir = WORK_DIR) {
  if (!fs.existsSync(dir)) return [];
  const entries = fs.readdirSync(dir).filter((f) => /^work_[0-9a-f]{12}\.json$/.test(f));
  const items: Array<Record<string, unknown>> = [];
  for (const entry of entries) {
    try {
      const work = JSON.parse(fs.readFileSync(path.join(dir, entry), 'utf-8')) as WorkspaceRecord;
      const pub = toPublicWorkspace(work, false) as Record<string, unknown>;
      pub.preview = ((work.turns || [{} as WorkspaceTurn])[0]?.message || '').slice(0, 180);
      pub.file_count = (work.turns || []).reduce((sum, t) => sum + (t.files || []).length, 0);
      const latestRun = (work.ai_runs || []).slice(-1)[0];
      pub.agent_status = latestRun?.status ?? null;
      pub.agent_progress = latestRun?.progress ?? null;
      items.push(pub);
    } catch {
      continue;
    }
  }
  return items.sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')));
}

export function getWorkspace(workId: string, dir = WORK_DIR) {
  const work = readWorkspaceRaw(workId, dir);
  return work ? toPublicWorkspace(work) : null;
}

export function deleteWorkspace(workId: string, dir = WORK_DIR): boolean {
  const filePath = workFilePath(workId, dir);
  if (fs.existsSync(filePath)) {
    fs.unlinkSync(filePath);
    return true;
  }
  return false;
}

export function createWorkspace(payload: Record<string, unknown>, dir = WORK_DIR) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('Request body must be an object');
  }
  let title = cleanText(payload.title, 120, 'Title');
  const message = cleanText(payload.message, 5000, 'Work request', true);
  const context = cleanText(payload.context, 8000, 'Additional context');
  const files = cleanFiles(payload.files);
  if (!title) {
    title = message.split(/\r?\n/)[0].slice(0, 90).trim() || 'Untitled work';
  }
  const workId = `work_${crypto.randomBytes(6).toString('hex')}`;
  const now = nowIso();
  const work: WorkspaceRecord = {
    work_id: workId,
    title,
    created_at: now,
    updated_at: now,
    turns: [{ created_at: now, message, context, files }],
    analysis: {},
    analyses: [],
  };
  work.analysis = analyzeWorkspace(work);
  work.analyses.push(work.analysis);
  writeWorkspaceRaw(work, dir);
  return toPublicWorkspace(work);
}

export function addFollowUp(workId: string, payload: Record<string, unknown>, dir = WORK_DIR) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('Request body must be an object');
  }
  const message = cleanText(payload.message, 5000, 'Follow-up', true);
  const context = cleanText(payload.context, 8000, 'Additional context');
  const files = cleanFiles(payload.files);
  const work = readWorkspaceRaw(workId, dir);
  if (!work) return null;

  const existingBytes = (work.turns || []).reduce(
    (sum, t) => sum + (t.files || []).reduce((s, f) => s + Buffer.byteLength(f.content || '', 'utf-8'), 0),
    0,
  );
  const newBytes = files.reduce((s, f) => s + Buffer.byteLength(f.content, 'utf-8'), 0);
  if (existingBytes + newBytes > MAX_WORKSPACE_BYTES) {
    throw new Error('This work item has reached its 12 MB attachment limit');
  }
  const now = nowIso();
  work.turns = work.turns || [];
  work.turns.push({ created_at: now, message, context, files });
  work.updated_at = now;
  work.analysis = analyzeWorkspace(work);
  work.analyses = work.analyses || [];
  work.analyses.push(work.analysis);
  writeWorkspaceRaw(work, dir);
  return toPublicWorkspace(work);
}

function norm(value: string): string {
  return String(value || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '');
}

function parseNumber(value: unknown): number | null {
  if (value == null) return null;
  let s = String(value).trim().replace(/[,$₹€]/g, '');
  if (!s || ['-', '—', 'n/a', 'na', 'null', 'none'].includes(s.toLowerCase())) {
    return null;
  }
  const negative = s.startsWith('(') && s.endsWith(')');
  s = s.replace(/^[()% ]+|[()% ]+$/g, '');
  const n = Number(s);
  if (!Number.isFinite(n)) return null;
  return negative ? -n : n;
}

function findCol(headers: string[], aliases: readonly string[]): string | null {
  const normalized = new Map<string, string>();
  for (const h of headers) normalized.set(norm(h), h);
  for (const alias of aliases) {
    const match = normalized.get(norm(alias));
    if (match) return match;
  }
  for (const h of headers) {
    const nh = norm(h);
    if (aliases.some((alias) => norm(alias).length > 4 && nh.includes(norm(alias)))) {
      return h;
    }
  }
  return null;
}

function detectDelimiter(sample: string): string {
  const firstLine = sample.split(/\r?\n/).find((l) => l.trim().length > 0) || '';
  const candidates = [',', ';', '\t', '|'];
  let best = ',';
  let bestCount = -1;
  for (const delim of candidates) {
    const count = firstLine.split(delim).length - 1;
    if (count > bestCount) {
      bestCount = count;
      best = delim;
    }
  }
  return best;
}

export function parseCsv(content: string): { headers: string[]; rows: Array<Record<string, string>>; capped: boolean } {
  const delimiter = detectDelimiter(content.slice(0, 4096));
  const rawRows: string[][] = [];
  let row: string[] = [];
  let field = '';
  let inQuotes = false;

  for (let i = 0; i < content.length; i++) {
    const ch = content[i];
    if (inQuotes) {
      if (ch === '"') {
        if (content[i + 1] === '"') {
          field += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      row.push(field);
      field = '';
    } else if (ch === '\r' || ch === '\n') {
      if (ch === '\r' && content[i + 1] === '\n') i++;
      row.push(field);
      field = '';
      if (row.some((cell) => cell.trim() !== '')) {
        rawRows.push(row);
      }
      row = [];
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    if (row.some((cell) => cell.trim() !== '')) {
      rawRows.push(row);
    }
  }

  if (rawRows.length === 0) {
    return { headers: [], rows: [], capped: false };
  }
  const headers = rawRows[0].map((h) => h.trim());
  const dataRows = rawRows.slice(1);
  const capped = dataRows.length > MAX_ROWS;
  const rows = dataRows.slice(0, MAX_ROWS).map((cells) => {
    const record: Record<string, string> = {};
    headers.forEach((h, idx) => {
      record[h] = (cells[idx] ?? '').trim();
    });
    return record;
  });
  return { headers, rows, capped };
}

function tableFromFile(file: WorkspaceFile): {
  headers: string[];
  rows: Array<Record<string, unknown>>;
  error: string | null;
  capped: boolean;
} {
  const ext = path.extname(file.name).toLowerCase();
  const content = file.content || '';
  if (ext === '.csv') {
    try {
      const { headers, rows, capped } = parseCsv(content);
      if (!headers.length) return { headers: [], rows: [], error: 'CSV has no header row.', capped: false };
      return { headers, rows, error: null, capped };
    } catch (err) {
      return {
        headers: [],
        rows: [],
        error: `Could not parse CSV: ${err instanceof Error ? err.message : String(err)}`,
        capped: false,
      };
    }
  }
  if (ext === '.json') {
    let raw: unknown;
    try {
      raw = JSON.parse(content);
    } catch (err) {
      return {
        headers: [],
        rows: [],
        error: `Invalid JSON: ${err instanceof Error ? err.message : String(err)}`,
        capped: false,
      };
    }
    let records: unknown[] | null = Array.isArray(raw) ? raw : null;
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      const vals = Object.values(raw as Record<string, unknown>);
      records =
        (vals.find(
          (v) => Array.isArray(v) && (v.length === 0 || v.every((x) => x && typeof x === 'object' && !Array.isArray(x))),
        ) as unknown[] | undefined) || [raw];
    }
    if (!Array.isArray(records)) {
      return {
        headers: [],
        rows: [],
        error: 'JSON needs to be an object or a list of objects to profile.',
        capped: false,
      };
    }
    const objRows = records
      .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object' && !Array.isArray(x)))
      .slice(0, MAX_ROWS);
    const headerSet = new Set<string>();
    for (const r of objRows) {
      for (const k of Object.keys(r)) headerSet.add(String(k));
    }
    const headers = Array.from(headerSet).sort();
    return {
      headers,
      rows: objRows.map((r) => {
        const out: Record<string, unknown> = {};
        for (const h of headers) out[h] = r[h] ?? '';
        return out;
      }),
      error: null,
      capped: records.length > MAX_ROWS,
    };
  }
  return { headers: [], rows: [], error: null, capped: false };
}

export function extractLimitFromText(text: string): [string, string, number] | null {
  const labels = [
    'return rate',
    'returns',
    'uninstall rate',
    'refund rate',
    'rejection rate',
    'opt-out rate',
    'bounce rate',
  ];
  const ops = '(?:at or below|at most|no more than|less than or equal to|<=|≤|below|under)';
  for (const label of labels) {
    const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`${escaped}[^\\n,.;%]{0,38}?${ops}\\s*(\\d+(?:\\.\\d+)?)\\s*%`, 'i');
    const m = text.match(re);
    if (m) {
      const phrase = m[0].toLowerCase();
      const strict = /\b(?:below|under)\b/.test(phrase) && !phrase.includes('at or below');
      return [label, strict ? '<' : '<=', Number(m[1])];
    }
  }
  return null;
}

export function extractDateCutoff(text: string): string | null {
  const m = text.match(/\b(?:as[_ -]?of|cutoff|cut-off)\s*(?:date\s*)?[:=]?\s*(20\d{2}-\d{2}-\d{2})/i);
  return m ? m[1] : null;
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

export function profileFile(file: WorkspaceFile, taskText: string): Record<string, unknown> {
  const { headers, rows: initialRows, error, capped } = tableFromFile(file);
  const ext = path.extname(file.name).toLowerCase();
  const size = Buffer.byteLength(file.content || '', 'utf-8');
  const result: Record<string, unknown> = {
    name: file.name,
    type: ext.slice(1).toUpperCase(),
    size_bytes: size,
  };
  if (ext === '.txt' || ext === '.md') {
    return {
      ...result,
      structured: false,
      characters: (file.content || '').length,
      note: 'Text is retained as work context; upload a CSV or JSON table for computed performance metrics.',
    };
  }
  if (error) {
    return { ...result, structured: false, error, rows: 0, columns: headers };
  }

  let rows = initialRows;
  const cutoff = extractDateCutoff(taskText);
  const dateColNames = new Set([
    'date',
    'deliverydate',
    'reportdate',
    'reportedon',
    'publicationdate',
    'publishedon',
    'asof',
    'settleson',
  ]);
  const dateCols = headers.filter((h) => dateColNames.has(norm(h)));
  let excluded = 0;
  if (cutoff && dateCols.length) {
    const kept: Array<Record<string, unknown>> = [];
    for (const row of rows) {
      const dates = dateCols
        .map((c) => String(row[c] ?? ''))
        .filter((s) => /^20\d{2}-\d{2}-\d{2}/.test(s))
        .map((s) => s.slice(0, 10));
      if (dates.length && dates.some((d) => d > cutoff)) {
        excluded++;
      } else {
        kept.push(row);
      }
    }
    rows = kept;
  }

  const missing: Array<{ column: string; count: number; rate_pct: number }> = [];
  for (const h of headers) {
    const count = rows.filter((r) => r[h] == null || r[h] === '').length;
    if (count > 0) {
      missing.push({
        column: h,
        count,
        rate_pct: Math.round((count * 1000) / Math.max(1, rows.length)) / 10,
      });
    }
  }
  missing.sort((a, b) => b.count - a.count || a.column.localeCompare(b.column));

  const uniqueRows = new Set(
    rows.map((r) =>
      JSON.stringify(
        Object.keys(r)
          .sort()
          .reduce<Record<string, unknown>>((acc, k) => {
            acc[k] = r[k];
            return acc;
          }, {}),
      ),
    ),
  );
  const duplicateRows = Math.max(0, rows.length - uniqueRows.size);

  const spendCol = findCol(headers, ['spend_usd', 'spend', 'media_cost', 'cost_usd', 'cost']);
  const clickCol = findCol(headers, ['clicks', 'link_clicks']);
  const impressionCol = findCol(headers, ['impressions', 'impression_count']);
  const outcomeCol = findCol(headers, [
    'fulfilled_orders',
    'fulfilled_order_count',
    'qualified_downloads',
    'confirmed_outcomes',
    'qualifying_outcomes',
    'conversions',
    'orders',
    'purchases',
    'downloads',
    'leads',
    'outcomes',
  ]);
  const revenueCol = findCol(headers, ['revenue_usd', 'revenue', 'sales_value', 'conversion_value']);
  const returnsCol = findCol(headers, ['returns', 'return_count', 'returned_orders', 'refunds']);
  const returnRateCol = findCol(headers, ['return_rate_pct', 'return_rate', 'returns_rate']);

  const dims: string[] = [];
  for (const aliases of [
    ['ad_variant_id', 'ad_id'],
    ['scope_id'],
    ['market', 'country', 'region'],
    ['placement', 'platform'],
    ['campaign_id'],
  ]) {
    const col = findCol(headers, aliases);
    if (col && !dims.includes(col)) dims.push(col);
  }
  const activeDims = dims.slice(0, 2);

  const groups = new Map<string, Array<Record<string, unknown>>>();
  for (const row of rows) {
    const key = activeDims.length
      ? activeDims.map((d) => String(row[d] || '(blank)')).join(' · ')
      : 'All rows';
    const list = groups.get(key) || [];
    list.push(row);
    groups.set(key, list);
  }

  const objectiveText = taskText.toLowerCase();
  const wantsLowCost = ['cheaper', 'lower cost', 'lowest cost', 'cost per', 'cpa'].some((x) =>
    objectiveText.includes(x),
  );
  const wantsRoas = ['roas', 'revenue', 'sales value', 'return on ad spend'].some((x) =>
    objectiveText.includes(x),
  );
  const wantsVolume = [
    'maximize',
    'maximise',
    'most outcomes',
    'more orders',
    'more downloads',
    'highest volume',
    'more conversions',
  ].some((x) => objectiveText.includes(x));
  const limit = extractLimitFromText(taskText);

  const aggregates: Array<Record<string, unknown>> = [];
  for (const [groupKey, group] of groups.entries()) {
    const total = (col: string | null): number | null => {
      if (!col) return null;
      const vals = group.map((r) => parseNumber(r[col])).filter((x): x is number => x !== null);
      return vals.length ? round4(vals.reduce((a, b) => a + b, 0)) : null;
    };
    const spend = total(spendCol);
    const clicks = total(clickCol);
    const impressions = total(impressionCol);
    const outcomes = total(outcomeCol);
    const revenue = total(revenueCol);
    const returns = total(returnsCol);

    const cpa = spend !== null && outcomes && outcomes > 0 ? round4(spend / outcomes) : null;
    const ctr = clicks !== null && impressions && impressions > 0 ? round4((clicks * 100) / impressions) : null;
    const roas = revenue !== null && spend && spend > 0 ? round4(revenue / spend) : null;
    let returnRate = returns !== null && outcomes && outcomes > 0 ? round4((returns * 100) / outcomes) : null;

    if (returnRate === null && returnRateCol) {
      const vals = group.map((r) => parseNumber(r[returnRateCol])).filter((x): x is number => x !== null);
      if (vals.length) {
        let avg = vals.reduce((a, b) => a + b, 0) / vals.length;
        if (avg <= 1 && !norm(returnRateCol).includes('pct')) avg *= 100;
        returnRate = round4(avg);
      }
    }

    let guardrailPass: boolean | null = null;
    if (limit) {
      const metricLabel = norm(limit[0]);
      let guardedValue: number | null = null;
      if (metricLabel.includes('return')) {
        guardedValue = returnRate;
      } else if (metricLabel.includes('uninstall')) {
        const col = findCol(headers, ['uninstall_rate_pct', 'uninstall_rate', 'uninstalls']);
        const vals = col ? group.map((r) => parseNumber(r[col])).filter((x): x is number => x !== null) : [];
        if (vals.length) {
          guardedValue = vals.reduce((a, b) => a + b, 0) / vals.length;
          if (guardedValue <= 1 && col && !norm(col).includes('pct')) guardedValue *= 100;
        }
      } else {
        const col = findCol(headers, [limit[0]]);
        const vals = col ? group.map((r) => parseNumber(r[col])).filter((x): x is number => x !== null) : [];
        if (vals.length) guardedValue = vals.reduce((a, b) => a + b, 0) / vals.length;
      }
      guardrailPass =
        guardedValue === null ? null : limit[1] === '<' ? guardedValue < limit[2] : guardedValue <= limit[2];
    }

    aggregates.push({
      group: groupKey,
      rows: group.length,
      spend_usd: spend,
      clicks,
      impressions,
      ctr_pct: ctr,
      outcomes,
      cost_per_outcome_usd: cpa,
      revenue_usd: revenue,
      roas,
      returns,
      return_rate_pct: returnRate,
      guardrail_pass: guardrailPass,
    });
  }

  let ranking = 'no outcome ranking available';
  if (wantsLowCost && outcomeCol && spendCol) {
    aggregates.sort((a, b) => {
      const av = a.cost_per_outcome_usd as number | null;
      const bv = b.cost_per_outcome_usd as number | null;
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      return av - bv;
    });
    ranking = 'lowest cost per observed outcome';
  } else if (wantsRoas && revenueCol && spendCol) {
    aggregates.sort((a, b) => {
      const av = a.roas as number | null;
      const bv = b.roas as number | null;
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      return bv - av;
    });
    ranking = 'highest observed return on ad spend';
  } else if ((wantsVolume || outcomeCol) && outcomeCol) {
    aggregates.sort((a, b) => {
      const av = a.outcomes as number | null;
      const bv = b.outcomes as number | null;
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      return bv - av;
    });
    ranking = 'most observed outcomes';
  } else if (clickCol) {
    aggregates.sort((a, b) => Number(b.clicks || 0) - Number(a.clicks || 0));
    ranking = 'most observed clicks';
  }

  const ranked = aggregates.filter((x) => !limit || x.guardrail_pass === true);
  const cautions: string[] = [];
  if (capped) cautions.push(`Only the first ${MAX_ROWS.toLocaleString('en-US')} records were profiled.`);
  if (cutoff) {
    if (dateCols.length) {
      cautions.push(
        `Applied the requested ${cutoff} cutoff to recognized date columns; excluded ${excluded} post-cutoff rows.`,
      );
    } else {
      cautions.push(
        `The request names cutoff ${cutoff}, but no recognized date column was found; no temporal filter was possible.`,
      );
    }
  }
  if (duplicateRows > 0) {
    cautions.push(
      `Found ${duplicateRows} exact duplicate rows; aggregate totals include them until you confirm they are duplicates to remove.`,
    );
  }
  if (limit && aggregates.every((x) => x.guardrail_pass === null)) {
    cautions.push(
      `Could not verify the requested ${limit[0]} limit from available columns; no placement was marked compliant.`,
    );
  }
  if (!spendCol) {
    cautions.push(
      'No spend/cost column was identified, so cost per outcome and budget efficiency cannot be calculated.',
    );
  }
  if (headers.some((h) => ['deliveryid', 'reportid'].includes(norm(h)))) {
    cautions.push(
      'Delivery/report IDs are present, but this upload does not include the joined source definitions. Confirm the row grain and snapshot rules before summing outcomes; repeated snapshots could double-count.',
    );
  }
  if (!outcomeCol) {
    cautions.push(
      'No qualifying outcome column was identified. Clicks and engagement are not substitutes for the client’s business result.',
    );
  }
  if (limit && !ranked.length) {
    cautions.push(
      'No group has a measurable passing value for the stated secondary limit; this analysis does not recommend funding a group.',
    );
  }

  return {
    ...result,
    structured: true,
    rows: rows.length,
    columns: headers,
    missing_columns: missing.slice(0, 6),
    duplicate_rows: duplicateRows,
    cutoff,
    excluded_post_cutoff_rows: excluded,
    metrics_detected: {
      spend: spendCol,
      clicks: clickCol,
      impressions: impressionCol,
      outcome: outcomeCol,
      revenue: revenueCol,
      returns: returnsCol || returnRateCol,
    },
    ranking_basis: ranking,
    secondary_limit: limit ? { metric: limit[0], operator: limit[1], limit_pct: limit[2] } : null,
    groups: aggregates.slice(0, 5),
    group_count: aggregates.length,
    cautions,
  };
}

export function analyzeWorkspace(work: WorkspaceRecord): Record<string, unknown> {
  const turns = work.turns || [];
  const taskText = turns
    .flatMap((t) => [t.message || '', t.context || ''])
    .filter(Boolean)
    .join('\n');
  const attachments = turns.flatMap((t) => t.files || []);
  const profiles = attachments.map((f) => profileFile(f, taskText));
  const structured = profiles.filter((p) => p.structured === true);
  const totalRows = structured.reduce((sum, p) => sum + Number(p.rows || 0), 0);

  const findings: string[] = [];
  const nextSteps: string[] = [];

  if (!attachments.length) {
    findings.push('Work request saved. No supporting files have been attached yet.');
    nextSteps.push(
      'Attach a CSV or JSON export with delivery, spend, clicks, and the client’s qualifying outcome to calculate a placement comparison.',
    );
  } else if (!structured.length) {
    findings.push(
      'The notes and instructions are saved as context, but no structured table was available for metric calculations.',
    );
    nextSteps.push(
      'Add a CSV or JSON performance export; include an as-of/report date, the primary outcome, and any secondary-limit columns.',
    );
  } else {
    findings.push(
      `Profiled ${structured.length} structured file(s) with ${totalRows.toLocaleString('en-US')} rows in total. Each file is analyzed separately to avoid silently combining overlapping exports.`,
    );
    for (const p of structured) {
      const groups = (p.groups as Array<Record<string, unknown>> | undefined) || [];
      if (groups.length) {
        findings.push(`${p.name}: top observed group by ${p.ranking_basis} is ${groups[0].group}.`);
      }
    }
    nextSteps.push(
      'Confirm the uploaded outcome column is the client’s qualifying event and the date fields reflect the requested reporting cutoff.',
    );
  }

  const hasBudget =
    /(?:\bbudget\b|\bavailable to spend\b|\btotal allocation\b)[^\n.]{0,35}(?:\$?\s*\d[\d,.]*|\d+\s*(?:usd|dollars?))|\$\s*\d[\d,.]*[^\n.]{0,30}\b(?:budget|available|to spend)\b/i.test(
      taskText,
    );
  const hasLimit = Boolean(extractLimitFromText(taskText));
  if (structured.length) {
    if (!hasLimit) {
      nextSteps.push(
        'Add the client’s secondary metric and numeric limit before treating any group as compliant.',
      );
    }
    if (!hasBudget) {
      nextSteps.push(
        'Add the available client budget and any scope/ad caps before asking for an exact allocation.',
      );
    }
    nextSteps.push(
      'Use the per-file group table as a provisional evidence comparison; this local analyst does not infer eligibility, causality, or spend authorization from raw performance alone.',
    );
  }

  const cautions: string[] = [];
  for (const p of profiles) {
    for (const c of (p.cautions as string[] | undefined) || []) {
      cautions.push(`${p.name}: ${c}`);
    }
    if (p.error) cautions.push(`${p.name}: ${p.error}`);
  }
  if (!cautions.length) {
    cautions.push(
      'Deterministic local analysis only: observed rates and rankings are descriptive, not proof of incremental lift or statistical significance.',
    );
  }

  return {
    engine: 'Proof & Pace local analyst',
    created_at: nowIso(),
    turn_count: turns.length,
    input_file_count: attachments.length,
    summary: `Reviewed ${turns.length} work update(s) and ${attachments.length} attachment(s). ${totalRows.toLocaleString('en-US')} structured rows were profiled locally.`,
    findings,
    files: profiles,
    next_steps: Array.from(new Set(nextSteps)),
    cautions: Array.from(new Set(cautions)),
  };
}
