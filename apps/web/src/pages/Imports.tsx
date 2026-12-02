import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { useAuth } from '../auth/context';
import { api, ApiError } from '../lib/api';
import {
  amountMode,
  type AmountMode,
  type BatchDetail,
  type ColumnMapping,
  DATE_FORMATS,
  type DateFormat,
  DELIMITERS,
  type Delimiter,
  errorsByLine,
  fileProblem,
  type ImportBatch,
  initialMapping,
  mappingProblems,
  newIdempotencyKey,
  type Preview,
  statusLabel,
  type UploadResult,
  withAmountMode,
} from '../lib/imports';
import { accountLabel, type BankAccount, formatAmount, type Page } from '../lib/ledger';
import { pathTo, routeById } from '../routes';

function message(error: unknown): string {
  return error instanceof ApiError ? error.message : 'Could not reach the server.';
}

export function Imports() {
  const { state } = useAuth();
  const route = routeById('imports');
  const orgId = state.status === 'signedIn' ? (state.workspace?.organization.id ?? '') : '';
  const [search, setSearch] = useSearchParams();
  const batchId = search.get('batch');
  const [accounts, setAccounts] = useState<BankAccount[] | null>(null);
  const [batches, setBatches] = useState<ImportBatch[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    Promise.all([
      api<Page<BankAccount>>(`/orgs/${orgId}/bank-accounts?page_size=200`, { signal }),
      api<Page<ImportBatch>>(`/orgs/${orgId}/imports?page_size=10`, { signal }),
    ])
      .then(([a, b]) => {
        setAccounts(a.results.filter((account) => !account.is_archived));
        setBatches(b.results);
        setListError(null);
      })
      .catch((error: unknown) => {
        if (!signal.aborted) setListError(message(error));
      });
    return () => controller.abort();
  }, [orgId, refresh]);

  const open = useCallback(
    (id: string | null) => setSearch(id ? { batch: id } : {}),
    [setSearch],
  );
  const changed = useCallback(() => setRefresh((n) => n + 1), []);

  return (
    <section aria-labelledby="imports-title">
      <h1 id="imports-title">{route.label}</h1>
      <p className="lead">{route.summary}</p>
      {listError && <p role="alert">{listError}</p>}

      {batchId ? (
        <ImportWizard
          key={batchId}
          orgId={orgId}
          batchId={batchId}
          onClose={() => open(null)}
          onChanged={changed}
        />
      ) : (
        <UploadForm
          orgId={orgId}
          accounts={accounts}
          onUploaded={(id) => {
            changed();
            open(id);
          }}
        />
      )}

      <h2 id="recent-imports">Recent imports</h2>
      {!batches && !listError && <p aria-busy="true">Loading imports…</p>}
      {batches?.length === 0 && <p className="empty">No statements uploaded yet.</p>}
      {batches && batches.length > 0 && (
        <table className="ledger" aria-labelledby="recent-imports">
          <thead>
            <tr>
              <th scope="col">File</th>
              <th scope="col">Account</th>
              <th scope="col">Uploaded</th>
              <th scope="col">Status</th>
              <th scope="col">
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {batches.map((b) => (
              <tr key={b.id}>
                <td>{b.original_filename}</td>
                <td>{b.bank_account.display_name}</td>
                <td>{b.created_at.slice(0, 10)}</td>
                <td>{statusLabel(b)}</td>
                <td>
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => open(b.id)}
                    aria-label={`Open ${b.original_filename}`}
                  >
                    {b.status === 'committed' ? 'View' : 'Continue'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function UploadForm({
  orgId,
  accounts,
  onUploaded,
}: {
  orgId: string;
  accounts: BankAccount[] | null;
  onUploaded: (batchId: string) => void;
}) {
  const [account, setAccount] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const chosenAccount = account || accounts?.[0]?.id || '';

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file) return setError('Choose a CSV file.');
    const problem = fileProblem(file);
    if (problem) return setError(problem);
    const form = new FormData();
    form.append('bank_account', chosenAccount);
    form.append('file', file);
    setBusy(true);
    setError(null);
    try {
      const batch = await api<UploadResult>(`/orgs/${orgId}/imports`, {
        method: 'POST',
        body: form,
      });
      onUploaded(batch.id);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} aria-labelledby="upload-title">
      <h2 id="upload-title">1. Upload a statement</h2>
      {accounts?.length === 0 ? (
        <p className="empty">Add a bank account before importing.</p>
      ) : (
        <div className="toolbar">
          <label>
            Account
            <select value={chosenAccount} onChange={(e) => setAccount(e.target.value)}>
              {accounts?.map((a) => (
                <option key={a.id} value={a.id}>
                  {accountLabel(a)} · {a.currency}
                </option>
              ))}
            </select>
          </label>
          <label>
            CSV file
            <input
              type="file"
              accept=".csv,text/csv,.txt"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </label>
          <button type="submit" disabled={busy || !accounts || !file}>
            {busy ? 'Uploading…' : 'Upload'}
          </button>
        </div>
      )}
      <p className="hint">UTF-8 CSV, up to 2 MiB. Uploading the same file again opens the earlier upload.</p>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function ColumnSelect({
  label,
  value,
  columns,
  onChange,
}: {
  label: string;
  value: number | null;
  columns: string[];
  onChange: (column: number) => void;
}) {
  return (
    <label>
      {label}
      <select value={value ?? ''} onChange={(e) => onChange(Number(e.target.value))}>
        {columns.map((name, index) => (
          <option key={index} value={index}>
            {index + 1}. {name}
          </option>
        ))}
      </select>
    </label>
  );
}

function ImportWizard({
  orgId,
  batchId,
  onClose,
  onChanged,
}: {
  orgId: string;
  batchId: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const base = `/orgs/${orgId}/imports/${batchId}`;
  const [detail, setDetail] = useState<BatchDetail | null>(null);
  const [mapping, setMapping] = useState<ColumnMapping | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewedFor, setPreviewedFor] = useState<string | null>(null);
  const [commitKey, setCommitKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'preview' | 'commit' | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api<BatchDetail>(base, { signal: controller.signal })
      .then((d) => {
        setDetail(d);
        setMapping(initialMapping(d));
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(message(err));
      });
    return () => controller.abort();
  }, [base]);

  if (!detail || !mapping) {
    return error ? <p role="alert">{error}</p> : <p aria-busy="true">Loading upload…</p>;
  }

  const columns = preview?.columns ?? detail.inspection.columns;
  const problems = mappingProblems(mapping, columns.length);
  const mappingKey = JSON.stringify(mapping);
  const previewIsCurrent = preview !== null && previewedFor === mappingKey;
  const committed = (preview?.batch ?? detail).status === 'committed';
  const currency = detail.bank_account.currency;

  function update(changes: Partial<ColumnMapping>) {
    setMapping((m) => (m ? { ...m, ...changes } : m));
  }

  async function runPreview(event: FormEvent) {
    event.preventDefault();
    if (problems.length) return;
    setBusy('preview');
    setError(null);
    try {
      const result = await api<Preview>(`${base}/preview`, { method: 'POST', body: mapping });
      setPreview(result);
      setPreviewedFor(mappingKey);
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
    }
  }

  async function commit() {
    // The key survives failures, so a retry after a timeout cannot import twice.
    const key = commitKey ?? newIdempotencyKey(batchId);
    setCommitKey(key);
    setBusy('commit');
    setError(null);
    try {
      const batch = await api<ImportBatch>(`${base}/commit`, {
        method: 'POST',
        headers: { 'Idempotency-Key': key },
      });
      setDetail({ ...detail!, ...batch });
      setPreview((p) => (p ? { ...p, batch } : p));
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
    }
  }

  const finalBatch = preview?.batch ?? detail;
  return (
    <div className="panel" aria-labelledby="wizard-title">
      <h2 id="wizard-title">
        {detail.original_filename} → {detail.bank_account.display_name}
      </h2>
      <button type="button" className="link-button" onClick={onClose}>
        Upload another file
      </button>

      {committed ? (
        <div role="status" className="notice">
          <p>
            {statusLabel(finalBatch)} into {detail.bank_account.display_name}
            {finalBatch.duplicate_count > 0 &&
              ` · ${finalBatch.duplicate_count} already in the ledger, skipped`}
            .
          </p>
          <Link to={`${pathTo('transactions')}?account=${detail.bank_account.id}`}>
            See the transactions
          </Link>
        </div>
      ) : (
        <form onSubmit={runPreview} aria-labelledby="mapping-title">
          <h3 id="mapping-title">2. Map the columns</h3>
          <div className="toolbar">
            <label>
              Separator
              <select
                value={mapping.delimiter}
                onChange={(e) => update({ delimiter: e.target.value as Delimiter })}
              >
                {DELIMITERS.map((d) => (
                  <option key={d.label} value={d.value}>
                    {d.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={mapping.has_header}
                onChange={(e) => update({ has_header: e.target.checked })}
              />
              First row is a header
            </label>
          </div>
          <div className="toolbar">
            <ColumnSelect
              label="Date"
              value={mapping.date_column}
              columns={columns}
              onChange={(c) => update({ date_column: c })}
            />
            <label>
              Date format
              <select
                value={mapping.date_format}
                onChange={(e) => update({ date_format: e.target.value as DateFormat })}
              >
                {DATE_FORMATS.map((f) => (
                  <option key={f}>{f}</option>
                ))}
              </select>
            </label>
            <ColumnSelect
              label="Description"
              value={mapping.description_column}
              columns={columns}
              onChange={(c) => update({ description_column: c })}
            />
          </div>
          <fieldset className="toolbar">
            <legend>Amounts</legend>
            <label>
              Layout
              <select
                value={amountMode(mapping)}
                onChange={(e) =>
                  setMapping(withAmountMode(mapping, e.target.value as AmountMode, columns.length))
                }
              >
                <option value="single">One signed amount column</option>
                <option value="split">Separate debit and credit columns</option>
              </select>
            </label>
            {amountMode(mapping) === 'single' ? (
              <ColumnSelect
                label="Amount"
                value={mapping.amount_column}
                columns={columns}
                onChange={(c) => update({ amount_column: c })}
              />
            ) : (
              <>
                <ColumnSelect
                  label="Debit (money out)"
                  value={mapping.debit_column}
                  columns={columns}
                  onChange={(c) => update({ debit_column: c })}
                />
                <ColumnSelect
                  label="Credit (money in)"
                  value={mapping.credit_column}
                  columns={columns}
                  onChange={(c) => update({ credit_column: c })}
                />
              </>
            )}
            <label>
              Decimal separator
              <select
                value={mapping.decimal_separator}
                onChange={(e) => update({ decimal_separator: e.target.value as '.' | ',' })}
              >
                <option value=".">Point (1,234.56)</option>
                <option value=",">Comma (1.234,56)</option>
              </select>
            </label>
          </fieldset>
          {problems.map((p) => (
            <p key={p} role="alert">
              {p}
            </p>
          ))}
          <button type="submit" disabled={busy !== null || problems.length > 0}>
            {busy === 'preview' ? 'Checking…' : preview ? 'Preview again' : 'Preview'}
          </button>
        </form>
      )}

      {error && <p role="alert">{error}</p>}

      {preview && !committed && (
        <PreviewPanel
          preview={preview}
          currency={currency}
          stale={!previewIsCurrent}
          busy={busy}
          onCommit={commit}
        />
      )}
    </div>
  );
}

function PreviewPanel({
  preview,
  currency,
  stale,
  busy,
  onCommit,
}: {
  preview: Preview;
  currency: string;
  stale: boolean;
  busy: 'preview' | 'commit' | null;
  onCommit: () => void;
}) {
  const { summary } = preview;
  const grouped = errorsByLine(preview.errors);
  return (
    <div aria-labelledby="preview-title">
      <h3 id="preview-title">3. Check and import</h3>
      <p role="status">
        {summary.data_rows} rows · {summary.new_rows} new · {summary.duplicate_rows} already
        imported · {summary.error_rows} with errors
      </p>
      {summary.warning_rows > 0 && (
        <p className="notice">
          {summary.warning_rows} description{summary.warning_rows === 1 ? ' starts' : 's start'}{' '}
          like a spreadsheet formula (=, +, -, @). They are imported as plain text; be careful if
          you copy them into a spreadsheet.
        </p>
      )}
      {stale && <p className="notice">The mapping changed. Preview again before importing.</p>}

      {grouped.length > 0 && (
        <>
          <h4 id="error-rows">Rows to fix</h4>
          <p className="hint">Fix the mapping above, or correct the file and upload it again.</p>
          <table className="ledger" aria-labelledby="error-rows">
            <thead>
              <tr>
                <th scope="col">Line</th>
                <th scope="col">Problem</th>
                <th scope="col">Value</th>
              </tr>
            </thead>
            <tbody>
              {grouped.flatMap(({ line, errors }) =>
                errors.map((e, i) => (
                  <tr key={`${line}-${i}`}>
                    <td>{i === 0 ? line : ''}</td>
                    <td>
                      {e.field}: {e.message}
                    </td>
                    <td>
                      <code>{e.value}</code>
                    </td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
          {preview.errors_truncated && <p className="hint">Only the first 200 problems are shown.</p>}
        </>
      )}

      {preview.rows.length > 0 && (
        <>
          <h4 id="valid-rows">Rows ready to import</h4>
          <table className="ledger" aria-labelledby="valid-rows">
            <thead>
              <tr>
                <th scope="col">Line</th>
                <th scope="col">Date</th>
                <th scope="col">Description</th>
                <th scope="col" className="numeric">
                  Amount
                </th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {preview.rows.map((r) => (
                <tr key={r.line}>
                  <td>{r.line}</td>
                  <td>{r.posted_on}</td>
                  <td>
                    {r.description}
                    {r.warnings.includes('formula_like_description') && (
                      <span className="muted"> (starts like a formula)</span>
                    )}
                  </td>
                  <td className={r.amount_minor < 0 ? 'numeric outflow' : 'numeric'}>
                    {formatAmount(r.amount_minor, r.amount, currency)}
                  </td>
                  <td>{r.duplicate ? <span className="muted">Already imported</span> : 'New'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {preview.rows_truncated && <p className="hint">Showing the first 50 rows.</p>}
        </>
      )}

      <button
        type="button"
        onClick={onCommit}
        disabled={busy !== null || stale || !summary.can_commit}
      >
        {busy === 'commit'
          ? 'Importing…'
          : `Import ${summary.new_rows} row${summary.new_rows === 1 ? '' : 's'}`}
      </button>
    </div>
  );
}
