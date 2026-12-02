import { type FormEvent, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useAuth } from '../auth/context';
import { api, ApiError } from '../lib/api';
import {
  actionLabel,
  addDays,
  availableActions,
  type BillDetail,
  type BillingDetail,
  type BillingDocument,
  type BillingView,
  collection,
  type Counterparty,
  type DocumentAction,
  type DocumentKind,
  type DocumentStatus,
  dueLabel,
  type InvoiceDetail,
  type LineDraft,
  linesTotalMinor,
  listQuery,
  localToday,
  newPaymentKey,
  parseAmountMinor,
  type PaymentResult,
  type Refusal,
  refusal,
  searchFromView,
  statusesFor,
  statusLabel,
  viewFromSearch,
} from '../lib/billing';
import { formatAmount, type Page } from '../lib/ledger';
import { formatMinor } from '../lib/money';
import { routeById } from '../routes';

function money(minor: number, decimal: string, currency: string): string {
  return formatAmount(minor, decimal, currency);
}

function counterpartyOf(doc: BillingDocument): string {
  return 'customer' in doc ? doc.customer.name : doc.vendor.name;
}

function titleOf(doc: BillingDocument): string {
  if ('number' in doc) return doc.number;
  return doc.reference ? `Bill ${doc.reference}` : doc.description;
}

function FieldError({ refused, field }: { refused: Refusal | null; field: string }) {
  const text = refused?.fields[field];
  return text ? <span className="form-error">{text}</span> : null;
}

export function Billing() {
  const { state } = useAuth();
  const route = routeById('invoices');
  const workspace = state.status === 'signedIn' ? state.workspace : null;
  const orgId = workspace?.organization.id ?? '';
  const canWrite = workspace?.role === 'owner' || workspace?.role === 'accountant';
  const [search, setSearch] = useSearchParams();
  const view = viewFromSearch(search);
  const [list, setList] = useState<Page<BillingDocument> | null>(null);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const today = localToday();
  const query = listQuery(view);
  const path = collection(view.kind);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    api<Page<BillingDocument>>(`/orgs/${orgId}/${path}?${query}`, { signal: controller.signal })
      .then((page) => {
        setList(page);
        setListError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setList(null);
        setListError(error instanceof ApiError ? error.message : 'Could not reach the server.');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [orgId, path, query, refresh]);

  function update(changes: Partial<BillingView>) {
    // flushSync keeps URL-controlled inputs (the status checkboxes) in step with the click.
    setSearch(searchFromView({ ...view, ...changes }), { flushSync: true });
  }

  function switchKind(kind: DocumentKind) {
    setCreating(false);
    setList(null);
    update({ kind, statuses: [], page: 1, document: null });
  }

  function toggleStatus(status: DocumentStatus) {
    const statuses = view.statuses.includes(status)
      ? view.statuses.filter((s) => s !== status)
      : [...view.statuses, status];
    update({ statuses, page: 1 });
  }

  const noun = view.kind === 'invoice' ? 'invoice' : 'bill';

  return (
    <section aria-labelledby="billing-title">
      <h1 id="billing-title">{route.label}</h1>
      <p className="lead">{route.summary}</p>

      <div className="tabs" role="group" aria-label="Document type">
        {(['invoice', 'bill'] as const).map((kind) => (
          <button
            key={kind}
            type="button"
            aria-pressed={view.kind === kind}
            onClick={() => switchKind(kind)}
          >
            {kind === 'invoice' ? 'Invoices (money in)' : 'Bills (money out)'}
          </button>
        ))}
      </div>

      {view.document ? (
        <DocumentPanel
          key={`${view.kind}-${view.document}`}
          orgId={orgId}
          kind={view.kind}
          documentId={view.document}
          canWrite={canWrite}
          today={today}
          onClose={() => update({ document: null })}
          onChanged={() => setRefresh((n) => n + 1)}
        />
      ) : creating ? (
        view.kind === 'invoice' ? (
          <NewInvoiceForm
            orgId={orgId}
            today={today}
            onCancel={() => setCreating(false)}
            onCreated={(id) => {
              setCreating(false);
              setRefresh((n) => n + 1);
              update({ document: id });
            }}
          />
        ) : (
          <NewBillForm
            orgId={orgId}
            today={today}
            onCancel={() => setCreating(false)}
            onCreated={(id) => {
              setCreating(false);
              setRefresh((n) => n + 1);
              update({ document: id });
            }}
          />
        )
      ) : (
        canWrite && (
          <p>
            <button type="button" onClick={() => setCreating(true)}>
              New {noun}
            </button>
          </p>
        )
      )}

      <fieldset className="toolbar">
        <legend>Status</legend>
        {statusesFor(view.kind).map((status) => (
          <label key={status} className="checkbox">
            <input
              type="checkbox"
              checked={view.statuses.includes(status)}
              onChange={() => toggleStatus(status)}
            />
            {statusLabel(status)}
          </label>
        ))}
        {view.statuses.length > 0 && (
          <button type="button" className="link-button" onClick={() => update({ statuses: [], page: 1 })}>
            Show all
          </button>
        )}
      </fieldset>

      {listError && <p role="alert">{listError}</p>}
      {loading && !list && <p aria-busy="true">Loading {noun}s…</p>}
      {list && list.results.length === 0 && (
        <p className="empty">
          {view.statuses.length ? `No ${noun}s with this status.` : `No ${noun}s yet.`}
        </p>
      )}
      {list && list.results.length > 0 && (
        <table className="ledger" aria-label={`${noun}s`} aria-busy={loading}>
          <thead>
            <tr>
              <th scope="col">{view.kind === 'invoice' ? 'Number' : 'Bill'}</th>
              <th scope="col">{view.kind === 'invoice' ? 'Customer' : 'Vendor'}</th>
              <th scope="col">Due</th>
              <th scope="col">Status</th>
              <th scope="col" className="numeric">
                Total
              </th>
              <th scope="col" className="numeric">
                Outstanding
              </th>
            </tr>
          </thead>
          <tbody>
            {list.results.map((doc) => {
              const due = dueLabel(doc, today);
              return (
                <tr key={doc.id} aria-current={doc.id === view.document ? 'true' : undefined}>
                  <td>
                    <button
                      type="button"
                      className="link-button"
                      onClick={() => update({ document: doc.id })}
                    >
                      {titleOf(doc)}
                    </button>
                  </td>
                  <td>{counterpartyOf(doc)}</td>
                  <td>
                    {doc.due_date}
                    {due && (
                      <span className={due.endsWith('overdue') ? 'overdue' : 'muted'}> · {due}</span>
                    )}
                  </td>
                  <td>
                    <span className={`status status-${doc.status}`}>{statusLabel(doc.status)}</span>
                  </td>
                  <td className="numeric">{money(doc.total_minor, doc.total, doc.currency)}</td>
                  <td className="numeric">
                    {money(doc.outstanding_minor, doc.outstanding, doc.currency)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {list && list.num_pages > 1 && (
        <nav className="pager" aria-label={`${noun} pages`}>
          <button
            type="button"
            disabled={!list.previous || loading}
            onClick={() => update({ page: view.page - 1 })}
          >
            Previous
          </button>
          <span>
            Page {list.page} of {list.num_pages} · {list.count} {noun}s
          </span>
          <button
            type="button"
            disabled={!list.next || loading}
            onClick={() => update({ page: view.page + 1 })}
          >
            Next
          </button>
        </nav>
      )}
    </section>
  );
}

// --- detail and status actions --------------------------------------------------

function DocumentPanel({
  orgId,
  kind,
  documentId,
  canWrite,
  today,
  onClose,
  onChanged,
}: {
  orgId: string;
  kind: DocumentKind;
  documentId: string;
  canWrite: boolean;
  today: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const base = `/orgs/${orgId}/${collection(kind)}/${documentId}`;
  const [doc, setDoc] = useState<BillingDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const [action, setAction] = useState<DocumentAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<Refusal | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [amount, setAmount] = useState('');
  const [paidOn, setPaidOn] = useState(today);
  const [reference, setReference] = useState('');
  // Kept across failed attempts so a retry after a timeout records the payment once.
  const [paymentKey, setPaymentKey] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api<BillingDetail>(base, { signal: controller.signal })
      .then((detail) => {
        setDoc(detail);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setLoadError(
          error instanceof ApiError && error.status === 404
            ? 'This document does not exist in this workspace.'
            : error instanceof ApiError
              ? error.message
              : 'Could not reach the server.',
        );
      });
    return () => controller.abort();
  }, [base, reloads]);

  function reload() {
    setRefused(null);
    setAction(null);
    setReloads((n) => n + 1);
  }

  function choose(next: DocumentAction) {
    setRefused(null);
    setDone(null);
    setAction(next);
    if (next === 'pay' && doc) {
      setAmount(doc.outstanding);
      setPaymentKey(null);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!doc || !action) return;
    setBusy(true);
    setRefused(null);
    try {
      if (action === 'pay') {
        const key = paymentKey ?? newPaymentKey(doc.id);
        setPaymentKey(key);
        const result = await api<PaymentResult>(`${base}/payments`, {
          method: 'POST',
          headers: { 'Idempotency-Key': key },
          body: { amount: amount.trim(), paid_on: paidOn, reference: reference.trim() },
        });
        setPaymentKey(null);
        setReference('');
        // Show the new state at once: the actions must never offer a step the
        // payment just ruled out (e.g. void after money arrived).
        setDoc({
          ...doc,
          status: result.status,
          version: result.version,
          paid_minor: result.paid_minor,
          outstanding_minor: result.outstanding_minor,
          outstanding: result.outstanding,
        } as BillingDetail);
        setDone(
          `Payment of ${money(result.payment.amount_minor, result.payment.amount, doc.currency)} recorded. Status: ${statusLabel(result.status)}.`,
        );
        // Then fetch the full document (paid total, payment list, history).
        setReloads((n) => n + 1);
      } else {
        const updated = await api<BillingDetail>(`${base}/${action}`, {
          method: 'POST',
          body: action === 'void' ? { version: doc.version, reason: reason.trim() } : { version: doc.version },
        });
        setDoc(updated);
        setReason('');
        setDone(`${titleOf(updated)} is now ${statusLabel(updated.status).toLowerCase()}.`);
      }
      setAction(null);
      onChanged();
    } catch (error) {
      const r = refusal(error);
      // A different payment under this key, or a refusal that changes the inputs: next try is new.
      if (r.code && r.code !== 'stale_version') setPaymentKey(null);
      setRefused(r);
    } finally {
      setBusy(false);
    }
  }

  if (loadError) {
    return (
      <div className="panel">
        <p role="alert">{loadError}</p>
        <button type="button" className="link-button" onClick={onClose}>
          Back to the list
        </button>
      </div>
    );
  }
  if (!doc) return <p aria-busy="true">Loading document…</p>;

  const actions = canWrite ? availableActions(kind, doc) : [];
  const due = dueLabel(doc, today);
  const typedMinor = parseAmountMinor(amount, doc.currency);

  return (
    <div className="panel" aria-labelledby="document-title">
      <div className="panel-head">
        <h2 id="document-title">
          {titleOf(doc)}{' '}
          <span className={`status status-${doc.status}`}>{statusLabel(doc.status)}</span>
        </h2>
        <button type="button" className="link-button" onClick={onClose}>
          Close
        </button>
      </div>

      <dl className="facts">
        <dt>{kind === 'invoice' ? 'Customer' : 'Vendor'}</dt>
        <dd>{counterpartyOf(doc)}</dd>
        <dt>{kind === 'invoice' ? 'Issued' : 'Bill date'}</dt>
        <dd>{'issue_date' in doc ? doc.issue_date : doc.bill_date}</dd>
        <dt>Due</dt>
        <dd>
          {doc.due_date}
          {due && <span className={due.endsWith('overdue') ? 'overdue' : 'muted'}> · {due}</span>}
        </dd>
        <dt>Total</dt>
        <dd>{money(doc.total_minor, doc.total, doc.currency)}</dd>
        <dt>Paid</dt>
        <dd>{money(doc.paid_minor, doc.paid, doc.currency)}</dd>
        <dt>Outstanding</dt>
        <dd>{money(doc.outstanding_minor, doc.outstanding, doc.currency)}</dd>
        {doc.status === 'void' && (
          <>
            <dt>Void reason</dt>
            <dd>{doc.void_reason}</dd>
          </>
        )}
      </dl>
      {'memo' in doc && doc.memo && <p>{doc.memo}</p>}
      {'description' in doc && doc.reference && <p>{doc.description}</p>}

      {done && (
        <p role="status" className="notice">
          {done}
        </p>
      )}
      {refused && (
        <div role="alert" className="form-error">
          <p>{refused.message}</p>
          {refused.reload && (
            <button type="button" onClick={reload}>
              Reload document
            </button>
          )}
        </div>
      )}

      {actions.length > 0 && (
        <div className="toolbar" role="group" aria-label="Actions">
          {actions.map((a) => (
            <button
              key={a}
              type="button"
              aria-pressed={action === a}
              disabled={busy}
              onClick={() => choose(a)}
            >
              {actionLabel(kind, a)}
            </button>
          ))}
        </div>
      )}
      {!canWrite && <p className="hint">Only owners and accountants can change documents.</p>}

      {action && (
        <form className="toolbar" onSubmit={submit} aria-label={actionLabel(kind, action)}>
          {action === 'void' && (
            <label>
              Reason (required)
              <input
                value={reason}
                maxLength={200}
                required
                onChange={(e) => setReason(e.target.value)}
              />
              <FieldError refused={refused} field="reason" />
            </label>
          )}
          {action === 'pay' && (
            <>
              <label>
                Amount ({doc.currency})
                <input
                  value={amount}
                  inputMode="decimal"
                  required
                  aria-invalid={typedMinor === null || typedMinor > doc.outstanding_minor}
                  onChange={(e) => setAmount(e.target.value)}
                />
                <FieldError refused={refused} field="amount" />
              </label>
              <label>
                Paid on
                <input
                  type="date"
                  value={paidOn}
                  max={today}
                  required
                  onChange={(e) => setPaidOn(e.target.value)}
                />
                <FieldError refused={refused} field="paid_on" />
              </label>
              <label>
                Reference
                <input value={reference} maxLength={80} onChange={(e) => setReference(e.target.value)} />
              </label>
            </>
          )}
          {action === 'pay' && typedMinor !== null && typedMinor > doc.outstanding_minor && (
            <p className="form-error">More than the {doc.outstanding} outstanding.</p>
          )}
          <button type="submit" disabled={busy}>
            {busy ? 'Saving…' : action === 'pay' ? 'Record payment' : `Confirm: ${actionLabel(kind, action).toLowerCase()}`}
          </button>
          <button type="button" className="link-button" onClick={() => setAction(null)}>
            Cancel
          </button>
        </form>
      )}

      {kind === 'invoice' && 'lines' in doc && <InvoiceLines doc={doc} />}
      <Payments doc={doc} />
      <History doc={doc} />
    </div>
  );
}

function InvoiceLines({ doc }: { doc: InvoiceDetail }) {
  return (
    <table className="ledger" aria-label="Invoice lines">
      <thead>
        <tr>
          <th scope="col">Description</th>
          <th scope="col" className="numeric">
            Qty
          </th>
          <th scope="col" className="numeric">
            Unit price
          </th>
          <th scope="col" className="numeric">
            Amount
          </th>
        </tr>
      </thead>
      <tbody>
        {doc.lines.map((line) => (
          <tr key={line.position}>
            <td>{line.description}</td>
            <td className="numeric">{line.quantity}</td>
            <td className="numeric">{money(line.unit_price_minor, line.unit_price, doc.currency)}</td>
            <td className="numeric">{money(line.amount_minor, line.amount, doc.currency)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Payments({ doc }: { doc: InvoiceDetail | BillDetail }) {
  if (doc.payments.length === 0) return <p className="muted">No payments recorded.</p>;
  return (
    <table className="ledger" aria-label="Payments">
      <thead>
        <tr>
          <th scope="col">Paid on</th>
          <th scope="col">Reference</th>
          <th scope="col" className="numeric">
            Amount
          </th>
        </tr>
      </thead>
      <tbody>
        {doc.payments.map((p) => (
          <tr key={p.id}>
            <td>{p.paid_on}</td>
            <td>{p.reference || <span className="muted">—</span>}</td>
            <td className="numeric">{money(p.amount_minor, p.amount, p.currency)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const EVENT_LABELS: Record<string, string> = {
  created: 'Created',
  updated: 'Edited',
  sent: 'Sent',
  approved: 'Approved',
  voided: 'Voided',
  payment_recorded: 'Payment recorded',
};

function History({ doc }: { doc: InvoiceDetail | BillDetail }) {
  return (
    <>
      <h3 id="history-title">History</h3>
      <ol className="history" aria-labelledby="history-title">
        {doc.events.map((e) => (
          <li key={e.id}>
            <time dateTime={e.created_at}>{e.created_at.slice(0, 16).replace('T', ' ')}</time>{' '}
            {EVENT_LABELS[e.event] ?? e.event}
            {e.amount_minor !== null && e.event === 'payment_recorded' && (
              <> · {formatMinor(e.amount_minor, doc.currency)}</>
            )}
            {e.from_status && e.from_status !== e.to_status && (
              <span className="muted">
                {' '}
                ({e.from_status.replace('_', ' ')} → {e.to_status.replace('_', ' ')})
              </span>
            )}
            {e.actor && <span className="muted"> by {e.actor}</span>}
            {e.note && <span className="muted"> — {e.note}</span>}
          </li>
        ))}
      </ol>
    </>
  );
}

// --- create forms ---------------------------------------------------------------

function useCounterparties(orgId: string, path: 'customers' | 'vendors') {
  const [items, setItems] = useState<Counterparty[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<Page<Counterparty>>(`/orgs/${orgId}/${path}?page_size=200`, { signal: controller.signal })
      .then((page) => setItems(page.results.filter((c) => !c.is_archived)))
      .catch((e: unknown) => {
        if (!controller.signal.aborted) setError(refusal(e).message);
      });
    return () => controller.abort();
  }, [orgId, path]);
  return { items, error, add: (c: Counterparty) => setItems((list) => [...(list ?? []), c]) };
}

function CounterpartyPicker({
  orgId,
  path,
  label,
  value,
  onChange,
  refused,
}: {
  orgId: string;
  path: 'customers' | 'vendors';
  label: string;
  value: string;
  onChange: (id: string) => void;
  refused: Refusal | null;
}) {
  const { items, error, add } = useCounterparties(orgId, path);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [addError, setAddError] = useState<string | null>(null);
  const field = path === 'customers' ? 'customer' : 'vendor';

  useEffect(() => {
    if (!value && items?.[0]) onChange(items[0].id);
  }, [items, value, onChange]);

  async function create() {
    setAddError(null);
    try {
      const created = await api<Counterparty>(`/orgs/${orgId}/${path}`, {
        method: 'POST',
        body: { name: name.trim() },
      });
      add(created);
      onChange(created.id);
      setAdding(false);
      setName('');
    } catch (e) {
      const r = refusal(e);
      setAddError(r.fields.name ?? r.message);
    }
  }

  if (error) return <p role="alert">{error}</p>;
  return (
    <>
      <label>
        {label}
        <select value={value} required onChange={(e) => onChange(e.target.value)}>
          {items?.length === 0 && <option value="">No {path} yet</option>}
          {items?.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <FieldError refused={refused} field={field} />
      </label>
      {adding ? (
        <span className="inline-add">
          <label>
            New {label.toLowerCase()} name
            <input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
            {addError && <span className="form-error">{addError}</span>}
          </label>
          <button type="button" disabled={!name.trim()} onClick={create}>
            Add
          </button>
        </span>
      ) : (
        <button type="button" className="link-button" onClick={() => setAdding(true)}>
          Add {label.toLowerCase()}
        </button>
      )}
    </>
  );
}

const EMPTY_LINE: LineDraft = { description: '', quantity: '1', unit_price: '' };

function NewInvoiceForm({
  orgId,
  today,
  onCancel,
  onCreated,
}: {
  orgId: string;
  today: string;
  onCancel: () => void;
  onCreated: (id: string) => void;
}) {
  const [customer, setCustomer] = useState('');
  const [currency, setCurrency] = useState('EUR');
  const [issueDate, setIssueDate] = useState(today);
  const [dueDate, setDueDate] = useState(addDays(today, 30));
  const [memo, setMemo] = useState('');
  const [lines, setLines] = useState<LineDraft[]>([{ ...EMPTY_LINE }]);
  const [refused, setRefused] = useState<Refusal | null>(null);
  const [busy, setBusy] = useState(false);
  const total = linesTotalMinor(lines, currency);

  function setLine(index: number, changes: Partial<LineDraft>) {
    setLines((all) => all.map((line, i) => (i === index ? { ...line, ...changes } : line)));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setRefused(null);
    try {
      const created = await api<InvoiceDetail>(`/orgs/${orgId}/invoices`, {
        method: 'POST',
        body: {
          customer,
          currency,
          issue_date: issueDate,
          due_date: dueDate,
          memo: memo.trim(),
          lines: lines.map((l) => ({
            description: l.description.trim(),
            quantity: Number(l.quantity),
            unit_price: l.unit_price.trim(),
          })),
        },
      });
      onCreated(created.id);
    } catch (error) {
      setRefused(refusal(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} aria-labelledby="new-invoice-title">
      <h2 id="new-invoice-title">New invoice (draft)</h2>
      <div className="toolbar">
        <CounterpartyPicker
          orgId={orgId}
          path="customers"
          label="Customer"
          value={customer}
          onChange={setCustomer}
          refused={refused}
        />
      </div>
      <div className="toolbar">
        <label>
          Currency
          <input
            value={currency}
            maxLength={3}
            size={4}
            required
            pattern="[A-Z]{3}"
            onChange={(e) => setCurrency(e.target.value.toUpperCase())}
          />
          <FieldError refused={refused} field="currency" />
        </label>
        <label>
          Issue date
          <input type="date" value={issueDate} required onChange={(e) => setIssueDate(e.target.value)} />
        </label>
        <label>
          Due date
          <input
            type="date"
            value={dueDate}
            min={issueDate}
            required
            onChange={(e) => setDueDate(e.target.value)}
          />
          <FieldError refused={refused} field="due_date" />
        </label>
      </div>
      <fieldset>
        <legend>Lines</legend>
        {lines.map((line, i) => (
          <div className="toolbar" key={i}>
            <label>
              Description
              <input
                value={line.description}
                maxLength={200}
                required
                onChange={(e) => setLine(i, { description: e.target.value })}
              />
            </label>
            <label>
              Qty
              <input
                type="number"
                min={1}
                max={1_000_000}
                step={1}
                value={line.quantity}
                required
                onChange={(e) => setLine(i, { quantity: e.target.value })}
              />
            </label>
            <label>
              Unit price
              <input
                value={line.unit_price}
                inputMode="decimal"
                required
                aria-invalid={line.unit_price !== '' && parseAmountMinor(line.unit_price, currency) === null}
                onChange={(e) => setLine(i, { unit_price: e.target.value })}
              />
              <FieldError refused={refused} field={`lines[${i}].unit_price`} />
            </label>
            {lines.length > 1 && (
              <button
                type="button"
                className="link-button"
                aria-label={`Remove line ${i + 1}`}
                onClick={() => setLines((all) => all.filter((_, j) => j !== i))}
              >
                Remove
              </button>
            )}
          </div>
        ))}
        {lines.length < 100 && (
          <button type="button" className="link-button" onClick={() => setLines((all) => [...all, { ...EMPTY_LINE }])}>
            Add line
          </button>
        )}
        <FieldError refused={refused} field="lines" />
      </fieldset>
      <label className="stacked">
        Memo
        <input value={memo} maxLength={500} onChange={(e) => setMemo(e.target.value)} />
      </label>
      <p aria-live="polite">
        Total:{' '}
        {total === null ? (
          <span className="muted">complete every line to see the total</span>
        ) : (
          <strong>{formatMinor(total, currency.length === 3 ? currency : 'EUR')}</strong>
        )}
      </p>
      {refused && (
        <p role="alert" className="form-error">
          {refused.message}
        </p>
      )}
      <div className="toolbar">
        <button type="submit" disabled={busy || !customer}>
          {busy ? 'Saving…' : 'Save draft'}
        </button>
        <button type="button" className="link-button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function NewBillForm({
  orgId,
  today,
  onCancel,
  onCreated,
}: {
  orgId: string;
  today: string;
  onCancel: () => void;
  onCreated: (id: string) => void;
}) {
  const [vendor, setVendor] = useState('');
  const [reference, setReference] = useState('');
  const [description, setDescription] = useState('');
  const [currency, setCurrency] = useState('EUR');
  const [billDate, setBillDate] = useState(today);
  const [dueDate, setDueDate] = useState(addDays(today, 30));
  const [total, setTotal] = useState('');
  const [refused, setRefused] = useState<Refusal | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setRefused(null);
    try {
      const created = await api<BillDetail>(`/orgs/${orgId}/bills`, {
        method: 'POST',
        body: {
          vendor,
          reference: reference.trim(),
          description: description.trim(),
          currency,
          bill_date: billDate,
          due_date: dueDate,
          total: total.trim(),
        },
      });
      onCreated(created.id);
    } catch (error) {
      setRefused(refusal(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} aria-labelledby="new-bill-title">
      <h2 id="new-bill-title">New bill (draft)</h2>
      <div className="toolbar">
        <CounterpartyPicker
          orgId={orgId}
          path="vendors"
          label="Vendor"
          value={vendor}
          onChange={setVendor}
          refused={refused}
        />
      </div>
      <div className="toolbar">
        <label>
          Vendor's reference
          <input value={reference} maxLength={60} onChange={(e) => setReference(e.target.value)} />
          <FieldError refused={refused} field="reference" />
        </label>
        <label>
          Description
          <input
            value={description}
            maxLength={200}
            required
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
      </div>
      <div className="toolbar">
        <label>
          Currency
          <input
            value={currency}
            maxLength={3}
            size={4}
            required
            pattern="[A-Z]{3}"
            onChange={(e) => setCurrency(e.target.value.toUpperCase())}
          />
          <FieldError refused={refused} field="currency" />
        </label>
        <label>
          Total
          <input
            value={total}
            inputMode="decimal"
            required
            aria-invalid={total !== '' && parseAmountMinor(total, currency) === null}
            onChange={(e) => setTotal(e.target.value)}
          />
          <FieldError refused={refused} field="total" />
        </label>
        <label>
          Bill date
          <input type="date" value={billDate} required onChange={(e) => setBillDate(e.target.value)} />
        </label>
        <label>
          Due date
          <input
            type="date"
            value={dueDate}
            min={billDate}
            required
            onChange={(e) => setDueDate(e.target.value)}
          />
          <FieldError refused={refused} field="due_date" />
        </label>
      </div>
      {refused && (
        <p role="alert" className="form-error">
          {refused.message}
        </p>
      )}
      <div className="toolbar">
        <button type="submit" disabled={busy || !vendor}>
          {busy ? 'Saving…' : 'Save draft'}
        </button>
        <button type="button" className="link-button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
