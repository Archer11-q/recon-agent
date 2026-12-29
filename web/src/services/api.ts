import axios from 'axios';
import type { AuthUser, DatasetMode } from '../stores/appStore';

const TOKEN_KEY = 'recon_wb_token';

export const http = axios.create({
  baseURL: '',
  timeout: 60000,
});

http.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) {
    config.headers = config.headers || {};
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

export async function apiLogin(username: string, password: string): Promise<{ token: string; user: AuthUser }> {
  const { data } = await http.post('/api/auth/login', { username, password });
  return data;
}

export async function fetchDashboardSummary(dataset: DatasetMode) {
  const { data } = await http.get('/api/dashboard/summary', { params: { dataset } });
  return data;
}

export async function fetchEvalReports() {
  const { data } = await http.get('/api/eval/reports');
  return data;
}

export async function fetchLedgerTable(
  table: string,
  params: {
    dataset: DatasetMode;
    page: number;
    page_size: number;
    order_id?: string;
    status?: string;
    date_from?: string;
    date_to?: string;
    min_cents?: number;
    max_cents?: number;
  },
) {
  const { data } = await http.get(`/api/ledgers/${table}`, { params });
  return data;
}

export async function fetchReconcileView(orderId: string, dataset: DatasetMode) {
  const { data } = await http.get(`/api/orders/${encodeURIComponent(orderId)}/reconcile-view`, {
    params: { dataset },
  });
  return data;
}

export async function fetchResiduals(params: {
  dataset: DatasetMode;
  page: number;
  page_size: number;
  stratum?: string;
  diag_status?: string;
  prematch_reason?: string;
  order_id?: string;
}) {
  const { data } = await http.get('/api/residuals', { params });
  return data;
}

export interface DiagnoseSSECallbacks {
  onValidate?: (data: any) => void;
  onStep?: (data: any) => void;
  onVerdict?: (data: any) => void;
  onActionPlan?: (data: any) => void;
  onError?: (msg: string) => void;
  onDone?: (data: any) => void;
}

export async function streamDiagnose(
  payload: {
    order_id: string;
    dataset: DatasetMode;
    judge_mode: 'rule' | 'llm';
    disabled_sources: string[];
  },
  callbacks: DiagnoseSSECallbacks,
): Promise<void> {
  const token = localStorage.getItem(TOKEN_KEY) || '';
  const resp = await fetch('/api/diagnose/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  });

  if (!resp.ok) {
    let detail = `诊断请求失败 (${resp.status})`;
    try {
      const errJson = await resp.json();
      if (errJson?.detail) detail = String(errJson.detail);
    } catch {
      // ignore
    }
    callbacks.onError?.(detail);
    return;
  }

  const reader = resp.body?.getReader();
  if (!reader) {
    callbacks.onError?.('浏览器不支持流式读取响应');
    return;
  }

  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchBlock = (block: string) => {
    const lines = block.split('\n');
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (!dataLines.length) return;
    let parsed: any;
    try {
      parsed = JSON.parse(dataLines.join('\n'));
    } catch {
      return;
    }
    if (eventName === 'validate') callbacks.onValidate?.(parsed);
    else if (eventName === 'step') callbacks.onStep?.(parsed);
    else if (eventName === 'verdict') callbacks.onVerdict?.(parsed);
    else if (eventName === 'action_plan') callbacks.onActionPlan?.(parsed);
    else if (eventName === 'error') callbacks.onError?.(parsed?.message || '诊断出错');
    else if (eventName === 'done') callbacks.onDone?.(parsed);
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split('\n\n');
    buffer = parts.pop() || '';
    for (const part of parts) {
      if (part.trim()) dispatchBlock(part);
    }
  }
  if (buffer.trim()) dispatchBlock(buffer);
}

export function buildEvidencePackUrl(orderId: string, dataset: DatasetMode, format: 'json' | 'md'): string {
  const token = encodeURIComponent(localStorage.getItem(TOKEN_KEY) || '');
  return `/api/orders/${encodeURIComponent(orderId)}/evidence-pack?dataset=${dataset}&format=${format}&token=${token}`;
}

export async function fetchApprovals(status?: string) {
  const { data } = await http.get('/api/approvals', { params: status ? { status } : {} });
  return data;
}

export async function submitApproval(payload: {
  order_id: string;
  diff_id?: string;
  reason: string;
  dataset: DatasetMode;
}) {
  const { data } = await http.post('/api/approvals/submit', payload);
  return data;
}

export async function decideApproval(
  idempotencyKey: string,
  payload: { approved: boolean; reject_reason?: string; simulate_mismatch?: boolean },
) {
  const { data } = await http.post(`/api/approvals/${encodeURIComponent(idempotencyKey)}/decide`, payload);
  return data;
}

export async function verifyIdempotency(idempotencyKey: string) {
  const { data } = await http.post(`/api/approvals/${encodeURIComponent(idempotencyKey)}/verify-idempotency`);
  return data;
}

export async function fetchBatchList() {
  const { data } = await http.get('/api/batch');
  return data;
}

export async function startBatchJob(payload: {
  dataset: DatasetMode;
  count: number;
  stratum?: string;
  order_ids?: string[];
  interrupt_after?: number;
}) {
  const { data } = await http.post('/api/batch/start', payload);
  return data;
}

export async function resumeBatchJob(batchId: string) {
  const { data } = await http.post(`/api/batch/${encodeURIComponent(batchId)}/resume`);
  return data;
}
