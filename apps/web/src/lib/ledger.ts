/**
 * Ledger API types and the pure helpers behind the Transactions page.
 *
 * Amounts arrive twice: `*_minor` (integer minor units) and a decimal string.
 * JSON numbers beyond 2^53 lose precision in the browser, so the decimal string
 * is the fallback whenever the minor amount is not a safe integer.
 */
import { formatMinor } from './money';

export interface Page<T> {
  count: number;
  page: number;
  page_size: number;
  num_pages: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type BankAccountKind = 'checking' | 'savings' | 'credit_card' | 'cash';
export type CategoryKind = 'income' | 'expense' | 'transfer' | 'equity';

export interface BankAccount {
  id: string;
  display_name: string;
  kind: BankAccountKind;
  currency: string;
  last4: string;
  is_archived: boolean;
  balance_minor: number;
  balance: string;
  transaction_count: number;
}

export interface Transaction {
  id: string;
  posted_on: string;
  description: string;
  amount_minor: number;
  amount: string;
  currency: string;
  bank_account: { id: string; display_name: string };
  category: { id: string; name: string; kind: CategoryKind } | null;
  journal_entry_id: string | null;
  is_posted: boolean;
}

export const SORT_COLUMNS = ['posted_on', 'description', 'amount_minor'] as const;
export type SortColumn = (typeof SORT_COLUMNS)[number];
export type Ordering = SortColumn | `-${SortColumn}`;

export const DEFAULT_ORDERING: Ordering = '-posted_on';
export const PAGE_SIZE = 25;

export interface TransactionView {
  ordering: Ordering;
  page: number;
  bankAccount: string | null;
}

function isOrdering(value: string | null): value is Ordering {
  return value !== null && (SORT_COLUMNS as readonly string[]).includes(value.replace(/^-/, ''));
}

/** Read the table state from the page URL; anything unrecognized falls back to defaults. */
export function viewFromSearch(search: URLSearchParams): TransactionView {
  const ordering = search.get('sort');
  const page = Number(search.get('page'));
  return {
    ordering: isOrdering(ordering) ? ordering : DEFAULT_ORDERING,
    page: Number.isInteger(page) && page >= 1 ? page : 1,
    bankAccount: search.get('account') || null,
  };
}

/** The page URL for a view; defaults are left out so links stay short. */
export function searchFromView(view: TransactionView): URLSearchParams {
  const search = new URLSearchParams();
  if (view.ordering !== DEFAULT_ORDERING) search.set('sort', view.ordering);
  if (view.page > 1) search.set('page', String(view.page));
  if (view.bankAccount) search.set('account', view.bankAccount);
  return search;
}

/** Query string for `GET /orgs/:org/transactions`. */
export function transactionsQuery(view: TransactionView, pageSize = PAGE_SIZE): string {
  const query = new URLSearchParams({
    ordering: view.ordering,
    page: String(view.page),
    page_size: String(pageSize),
  });
  if (view.bankAccount) query.set('bank_account', view.bankAccount);
  return query.toString();
}

/**
 * Clicking a column header: a new column starts in its natural direction
 * (dates newest first, text A–Z, amounts largest first); the same column flips.
 */
export function nextOrdering(current: Ordering, column: SortColumn): Ordering {
  if (current === column) return `-${column}`;
  if (current === `-${column}`) return column;
  return column === 'description' ? column : `-${column}`;
}

export function ariaSort(current: Ordering, column: SortColumn): 'ascending' | 'descending' | 'none' {
  if (current === column) return 'ascending';
  if (current === `-${column}`) return 'descending';
  return 'none';
}

export function formatAmount(amountMinor: number, amount: string, currency: string): string {
  if (Number.isSafeInteger(amountMinor)) return formatMinor(amountMinor, currency);
  return `${amount} ${currency}`;
}

export function accountLabel(account: Pick<BankAccount, 'display_name' | 'last4'>): string {
  return account.last4 ? `${account.display_name} ··${account.last4}` : account.display_name;
}
