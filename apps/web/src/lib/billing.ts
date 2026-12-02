/**
 * Invoice and bill API types plus the pure helpers behind the billing page.
 *
 * Amounts are typed by people as decimal strings and sent to the API as
 * strings; the browser only parses them into integer minor units to show a
 * running total. The API checks everything again and never rounds.
 */
import { ApiError } from './api';
import { minorDigits } from './money';

export type DocumentKind = 'invoice' | 'bill';
export type InvoiceStatus = 'draft' | 'sent' | 'part_paid' | 'paid' | 'void';
export type BillStatus = 'draft' | 'approved' | 'part_paid' | 'paid' | 'void';
export type DocumentStatus = InvoiceStatus | BillStatus;
export type DocumentAction = 'send' | 'approve' | 'void' | 'pay';

export interface Counterparty {
  id: string;
  name: string;
  email: string;
  is_archived: boolean;
}

interface DocumentMoney {
  currency: string;
  total_minor: number;
  total: string;
  paid_minor: number;
  paid: string;
  outstanding_minor: number;
  outstanding: string;
}

export interface Payment {
  id: string;
  amount_minor: number;
  amount: string;
  currency: string;
  paid_on: string;
  reference: string;
  created_at: string;
}

export interface BillingEvent {
  id: string;
  event: 'created' | 'updated' | 'sent' | 'approved' | 'voided' | 'payment_recorded';
  from_status: string;
  to_status: string;
  version: number;
  amount_minor: number | null;
  payment: string | null;
  note: string;
  actor: string | null;
  created_at: string;
}

export interface Invoice extends DocumentMoney {
  id: string;
  number: string;
  status: InvoiceStatus;
  customer: { id: string; name: string };
  issue_date: string;
  due_date: string;
  memo: string;
  version: number;
  sent_at: string | null;
  voided_at: string | null;
  void_reason: string;
  created_at: string;
}

export interface InvoiceLine {
  position: number;
  description: string;
  quantity: number;
  unit_price_minor: number;
  unit_price: string;
  amount_minor: number;
  amount: string;
}

export interface InvoiceDetail extends Invoice {
  lines: InvoiceLine[];
  payments: Payment[];
  events: BillingEvent[];
}

export interface Bill extends DocumentMoney {
  id: string;
  reference: string;
  description: string;
  status: BillStatus;
  vendor: { id: string; name: string };
  bill_date: string;
  due_date: string;
  version: number;
  approved_at: string | null;
  voided_at: string | null;
  void_reason: string;
  created_at: string;
}

export interface BillDetail extends Bill {
  payments: Payment[];
  events: BillingEvent[];
}

export type BillingDocument = Invoice | Bill;
export type BillingDetail = InvoiceDetail | BillDetail;

export interface PaymentResult {
  payment: Payment;
  status: DocumentStatus;
  version: number;
  paid_minor: number;
  outstanding_minor: number;
  outstanding: string;
}

export const INVOICE_STATUSES: InvoiceStatus[] = ['draft', 'sent', 'part_paid', 'paid', 'void'];
export const BILL_STATUSES: BillStatus[] = ['draft', 'approved', 'part_paid', 'paid', 'void'];

const STATUS_LABELS: Record<DocumentStatus, string> = {
  draft: 'Draft',
  sent: 'Sent',
  approved: 'Approved',
  part_paid: 'Partly paid',
  paid: 'Paid',
  void: 'Void',
};

export function statusLabel(status: DocumentStatus): string {
  return STATUS_LABELS[status];
}

export function statusesFor(kind: DocumentKind): DocumentStatus[] {
  return kind === 'invoice' ? INVOICE_STATUSES : BILL_STATUSES;
}

/** API path segment for a document kind. */
export function collection(kind: DocumentKind): 'invoices' | 'bills' {
  return kind === 'invoice' ? 'invoices' : 'bills';
}

/**
 * Actions the state machine allows from a status (mirrors the API's
 * `states.py`; the API stays the authority and refuses anything else).
 */
export function availableActions(
  kind: DocumentKind,
  document: Pick<BillingDocument, 'status' | 'paid_minor'>,
): DocumentAction[] {
  const issue: DocumentAction = kind === 'invoice' ? 'send' : 'approve';
  switch (document.status) {
    case 'draft':
      return [issue, 'void'];
    case 'sent':
    case 'approved':
      return document.paid_minor === 0 ? ['pay', 'void'] : ['pay'];
    case 'part_paid':
      return ['pay'];
    default:
      return [];
  }
}

export function actionLabel(kind: DocumentKind, action: DocumentAction): string {
  if (action === 'send') return 'Mark as sent';
  if (action === 'approve') return 'Approve for payment';
  if (action === 'void') return `Void ${kind}`;
  return 'Record payment';
}

// --- page state ----------------------------------------------------------------

export interface BillingView {
  kind: DocumentKind;
  /** Empty = every status. */
  statuses: DocumentStatus[];
  page: number;
  /** Open document id, if any. */
  document: string | null;
}

/** Read the page state from the URL; unknown values fall back to defaults. */
export function viewFromSearch(search: URLSearchParams): BillingView {
  const kind: DocumentKind = search.get('tab') === 'bills' ? 'bill' : 'invoice';
  const allowed = new Set<string>(statusesFor(kind));
  const statuses = (search.get('status') ?? '')
    .split(',')
    .filter((s): s is DocumentStatus => allowed.has(s));
  const page = Number(search.get('page'));
  return {
    kind,
    statuses: [...new Set(statuses)],
    page: Number.isInteger(page) && page >= 1 ? page : 1,
    document: search.get('doc') || null,
  };
}

export function searchFromView(view: BillingView): URLSearchParams {
  const search = new URLSearchParams();
  if (view.kind === 'bill') search.set('tab', 'bills');
  if (view.statuses.length) search.set('status', view.statuses.join(','));
  if (view.page > 1) search.set('page', String(view.page));
  if (view.document) search.set('doc', view.document);
  return search;
}

export const PAGE_SIZE = 25;

/** Query string for `GET /orgs/:org/invoices` or `bills`. */
export function listQuery(view: BillingView, pageSize = PAGE_SIZE): string {
  const query = new URLSearchParams({ page: String(view.page), page_size: String(pageSize) });
  if (view.statuses.length) query.set('status', view.statuses.join(','));
  return query.toString();
}

// --- amounts and dates -----------------------------------------------------------

/**
 * A typed amount in integer minor units, or null when it is not a plain
 * positive decimal with at most the currency's decimals. Parsed from the
 * string, never through a float.
 */
export function parseAmountMinor(raw: string, currency: string): number | null {
  const digits = minorDigits(currency);
  const match = /^(\d+)(?:\.(\d+))?$/.exec(raw.trim());
  if (!match) return null;
  const fraction = match[2] ?? '';
  if (fraction.length > digits) return null;
  const minor = Number(BigInt(match[1] + fraction.padEnd(digits, '0')));
  return Number.isSafeInteger(minor) ? minor : null;
}

export interface LineDraft {
  description: string;
  quantity: string;
  unit_price: string;
}

/** Running total of invoice draft lines, or null while any line is incomplete. */
export function linesTotalMinor(lines: LineDraft[], currency: string): number | null {
  let total = 0;
  for (const line of lines) {
    const quantity = Number(line.quantity);
    const price = parseAmountMinor(line.unit_price, currency);
    if (!Number.isInteger(quantity) || quantity < 1 || price === null) return null;
    total += quantity * price;
    if (!Number.isSafeInteger(total)) return null;
  }
  return total;
}

function dayNumber(isoDate: string): number {
  const [y = 0, m = 1, d = 1] = isoDate.split('-').map(Number);
  return Date.UTC(y, m - 1, d) / 86_400_000;
}

/** "Due today", "Due in 3 days", "12 days overdue"; nothing for settled documents. */
export function dueLabel(
  document: Pick<BillingDocument, 'status' | 'due_date'>,
  today: string,
): string | null {
  if (!['sent', 'approved', 'part_paid'].includes(document.status)) return null;
  const days = dayNumber(document.due_date) - dayNumber(today);
  if (days === 0) return 'Due today';
  if (days > 0) return `Due in ${days} day${days === 1 ? '' : 's'}`;
  return `${-days} day${days === -1 ? '' : 's'} overdue`;
}

/** Today's date as YYYY-MM-DD in the browser's time zone. */
export function localToday(now = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function addDays(isoDate: string, days: number): string {
  return new Date((dayNumber(isoDate) + days) * 86_400_000).toISOString().slice(0, 10);
}

// --- payments and refusals --------------------------------------------------------

/** One key per payment attempt series: kept across retries, dropped once it succeeds. */
export function newPaymentKey(documentId: string, random: () => string = randomId): string {
  return `pay-${documentId.slice(0, 8)}-${random()}`;
}

function randomId(): string {
  return globalThis.crypto.randomUUID();
}

export interface Refusal {
  code: string | null;
  message: string;
  /** The document changed underneath; the person should reload before retrying. */
  reload: boolean;
  /** Field errors to show next to inputs. */
  fields: Record<string, string>;
}

const RELOAD_CODES = new Set(['stale_version', 'not_editable', 'invalid_transition', 'not_payable']);

/** Turn an API failure into something the page can show. */
export function refusal(error: unknown): Refusal {
  if (!(error instanceof ApiError)) {
    return {
      code: null,
      message: 'Could not reach the server. Your input is kept; try again.',
      reload: false,
      fields: {},
    };
  }
  const body = (error.body && typeof error.body === 'object' ? error.body : {}) as Record<
    string,
    unknown
  >;
  const code = typeof body.code === 'string' ? body.code : null;
  const fields: Record<string, string> = {};
  const source =
    code && body.details && typeof body.details === 'object'
      ? (body.details as Record<string, unknown>)
      : code
        ? {}
        : body;
  for (const [field, value] of Object.entries(source)) {
    if (Array.isArray(value) && typeof value[0] === 'string') fields[field] = value[0];
  }
  let message = error.message;
  if (code === 'stale_version') {
    message = 'Someone else changed this document. Reload it to see the latest version.';
  } else if (code === 'overpayment') {
    message = 'The payment is more than the amount still outstanding.';
  } else if (code === 'idempotency_key_reused') {
    message = 'This payment attempt was already recorded with different details. Start a new one.';
  }
  return { code, message, reload: code !== null && RELOAD_CODES.has(code), fields };
}
