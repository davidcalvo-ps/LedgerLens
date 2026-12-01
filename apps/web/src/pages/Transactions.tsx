import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useAuth } from '../auth/context';
import { api, ApiError } from '../lib/api';
import {
  accountLabel,
  ariaSort,
  type BankAccount,
  formatAmount,
  nextOrdering,
  type Page,
  type SortColumn,
  searchFromView,
  type Transaction,
  transactionsQuery,
  type TransactionView,
  viewFromSearch,
} from '../lib/ledger';
import { routeById } from '../routes';

interface Load<T> {
  /** Last successful response; kept while the next one loads so the table does not jump. */
  data: T | null;
  loading: boolean;
  error: string | null;
}

function useOrgList<T>(orgId: string, path: string): Load<T> {
  const [state, setState] = useState<Load<T>>({ data: null, loading: true, error: null });
  useEffect(() => {
    const controller = new AbortController();
    setState((previous) => ({ ...previous, loading: true, error: null }));
    api<T>(`/orgs/${orgId}/${path}`, { signal: controller.signal })
      .then((data) => setState({ data, loading: false, error: null }))
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const message = error instanceof ApiError ? error.message : 'Could not reach the server.';
        setState({ data: null, loading: false, error: message });
      });
    return () => controller.abort();
  }, [orgId, path]);
  return state;
}

const COLUMNS: { id: SortColumn; label: string; numeric?: boolean }[] = [
  { id: 'posted_on', label: 'Date' },
  { id: 'description', label: 'Description' },
  { id: 'amount_minor', label: 'Amount', numeric: true },
];

export function Transactions() {
  const { state } = useAuth();
  const route = routeById('transactions');
  const [search, setSearch] = useSearchParams();
  const view = viewFromSearch(search);
  const orgId = state.status === 'signedIn' ? (state.workspace?.organization.id ?? '') : '';

  const accounts = useOrgList<Page<BankAccount>>(orgId, 'bank-accounts?page_size=200');
  const transactions = useOrgList<Page<Transaction>>(
    orgId,
    `transactions?${transactionsQuery(view)}`,
  );
  const rows = transactions.data;

  function update(changes: Partial<TransactionView>) {
    setSearch(searchFromView({ ...view, ...changes }));
  }

  return (
    <section aria-labelledby="transactions-title">
      <h1 id="transactions-title">{route.label}</h1>
      <p className="lead">{route.summary}</p>

      <h2 id="accounts-title">Accounts</h2>
      {accounts.error && <p role="alert">{accounts.error}</p>}
      {accounts.loading && !accounts.data && <p aria-busy="true">Loading accounts…</p>}
      {accounts.data &&
        (accounts.data.results.length === 0 ? (
          <p className="empty">No bank accounts yet.</p>
        ) : (
          <ul className="tiles" aria-labelledby="accounts-title">
            {accounts.data.results.map((a) => (
              <li key={a.id} className="tile">
                <span className="tile-label">{accountLabel(a)}</span>
                <span className="tile-value">
                  {formatAmount(a.balance_minor, a.balance, a.currency)}
                </span>
                <span className="tile-hint">
                  Posted balance · {a.transaction_count} transaction
                  {a.transaction_count === 1 ? '' : 's'}
                  {a.is_archived ? ' · archived' : ''}
                </span>
              </li>
            ))}
          </ul>
        ))}

      <h2 id="ledger-title">Ledger</h2>
      <div className="toolbar">
        <label>
          Account
          <select
            value={view.bankAccount ?? ''}
            onChange={(e) => update({ bankAccount: e.target.value || null, page: 1 })}
          >
            <option value="">All accounts</option>
            {accounts.data?.results.map((a) => (
                <option key={a.id} value={a.id}>
                  {accountLabel(a)}
                </option>
              ))}
          </select>
        </label>
      </div>

      {transactions.error && <p role="alert">{transactions.error}</p>}
      {!transactions.error && (
        <table className="ledger" aria-labelledby="ledger-title" aria-busy={transactions.loading}>
          <thead>
            <tr>
              {COLUMNS.map((c) => (
                <th
                  key={c.id}
                  scope="col"
                  aria-sort={ariaSort(view.ordering, c.id)}
                  className={c.numeric ? 'numeric' : undefined}
                >
                  <button
                    type="button"
                    className="sort-button"
                    onClick={() => update({ ordering: nextOrdering(view.ordering, c.id), page: 1 })}
                  >
                    {c.label}
                    <span aria-hidden="true">
                      {ariaSort(view.ordering, c.id) === 'ascending'
                        ? ' ▲'
                        : ariaSort(view.ordering, c.id) === 'descending'
                          ? ' ▼'
                          : ''}
                    </span>
                  </button>
                </th>
              ))}
              <th scope="col">Account</th>
              <th scope="col">Category</th>
              <th scope="col">Status</th>
            </tr>
          </thead>
          <tbody>
            {!rows && (
              <tr>
                <td colSpan={6}>Loading transactions…</td>
              </tr>
            )}
            {rows?.results.length === 0 && (
              <tr>
                <td colSpan={6} className="empty-row">
                  No transactions match.
                </td>
              </tr>
            )}
            {rows?.results.map((t) => (
                <tr key={t.id}>
                  <td>{t.posted_on}</td>
                  <td>{t.description}</td>
                  <td className={t.amount_minor < 0 ? 'numeric outflow' : 'numeric'}>
                    {formatAmount(t.amount_minor, t.amount, t.currency)}
                  </td>
                  <td>{t.bank_account.display_name}</td>
                  <td>{t.category?.name ?? <span className="muted">Uncategorized</span>}</td>
                  <td>{t.is_posted ? 'Posted' : <span className="muted">Not posted</span>}</td>
                </tr>
              ))}
          </tbody>
        </table>
      )}

      {rows && rows.num_pages > 1 && (
        <nav className="pager" aria-label="Ledger pages">
          <button
            type="button"
            disabled={!rows.previous || transactions.loading}
            onClick={() => update({ page: view.page - 1 })}
          >
            Previous
          </button>
          <span>
            Page {rows.page} of {rows.num_pages} · {rows.count} transactions
          </span>
          <button
            type="button"
            disabled={!rows.next || transactions.loading}
            onClick={() => update({ page: view.page + 1 })}
          >
            Next
          </button>
        </nav>
      )}
    </section>
  );
}
