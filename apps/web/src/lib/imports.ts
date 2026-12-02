/**
 * Statement import API types and the pure helpers behind the import wizard.
 *
 * Flow: upload a CSV → the API inspects it and suggests a mapping → the person
 * adjusts the mapping and previews (errors carry the file's line numbers) →
 * commit with an Idempotency-Key. A retry after a timeout reuses the same key,
 * so the rows are inserted at most once.
 */

export type ImportStatus = 'uploaded' | 'previewed' | 'committed';
export type Delimiter = ',' | ';' | '\t';
export type DateFormat = 'YYYY-MM-DD' | 'DD/MM/YYYY' | 'MM/DD/YYYY' | 'DD.MM.YYYY' | 'DD-MM-YYYY';

export const DELIMITERS: { value: Delimiter; label: string }[] = [
  { value: ',', label: 'Comma (,)' },
  { value: ';', label: 'Semicolon (;)' },
  { value: '\t', label: 'Tab' },
];
export const DATE_FORMATS: DateFormat[] = [
  'YYYY-MM-DD',
  'DD/MM/YYYY',
  'MM/DD/YYYY',
  'DD.MM.YYYY',
  'DD-MM-YYYY',
];
export const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;

export interface ColumnMapping {
  date_column: number;
  description_column: number;
  amount_column: number | null;
  debit_column: number | null;
  credit_column: number | null;
  date_format: DateFormat;
  decimal_separator: '.' | ',';
  delimiter: Delimiter;
  has_header: boolean;
}

export interface ImportBatch {
  id: string;
  bank_account: { id: string; display_name: string; currency: string };
  original_filename: string;
  content_sha256: string;
  size_bytes: number;
  status: ImportStatus;
  mapping: ColumnMapping | null;
  row_count: number;
  error_count: number;
  duplicate_count: number;
  imported_count: number;
  created_at: string;
  committed_at: string | null;
}

export interface UploadResult extends ImportBatch {
  replayed: boolean;
}

export interface Inspection {
  delimiter: Delimiter;
  columns: string[];
  sample_rows: string[][];
  suggested_mapping: Partial<ColumnMapping>;
}

export interface BatchDetail extends ImportBatch {
  inspection: Inspection;
}

export interface PreviewRow {
  line: number;
  posted_on: string;
  description: string;
  amount_minor: number;
  amount: string;
  duplicate: boolean;
  warnings: string[];
}

export interface RowError {
  line: number;
  field: string;
  code: string;
  message: string;
  value: string;
}

export interface Preview {
  batch: ImportBatch;
  columns: string[];
  summary: {
    data_rows: number;
    valid_rows: number;
    new_rows: number;
    duplicate_rows: number;
    error_rows: number;
    warning_rows: number;
    can_commit: boolean;
  };
  rows: PreviewRow[];
  rows_truncated: boolean;
  errors: RowError[];
  errors_truncated: boolean;
}

export type AmountMode = 'single' | 'split';

/** Starting mapping: the batch's saved one, else the API's suggestion, else column order. */
export function initialMapping(detail: BatchDetail): ColumnMapping {
  if (detail.mapping) return detail.mapping;
  const s = detail.inspection.suggested_mapping;
  const split = s.debit_column != null && s.credit_column != null && s.amount_column == null;
  return {
    date_column: s.date_column ?? 0,
    description_column: s.description_column ?? 1,
    amount_column: split ? null : (s.amount_column ?? 2),
    debit_column: split ? (s.debit_column ?? null) : null,
    credit_column: split ? (s.credit_column ?? null) : null,
    date_format: 'YYYY-MM-DD',
    decimal_separator: '.',
    delimiter: s.delimiter ?? detail.inspection.delimiter,
    has_header: s.has_header ?? true,
  };
}

export function amountMode(mapping: ColumnMapping): AmountMode {
  return mapping.amount_column === null ? 'split' : 'single';
}

/** Switch between one signed amount column and separate debit/credit columns. */
export function withAmountMode(
  mapping: ColumnMapping,
  mode: AmountMode,
  columnCount: number,
): ColumnMapping {
  if (mode === amountMode(mapping)) return mapping;
  const free = freeColumns(mapping, columnCount);
  if (mode === 'single') {
    return {
      ...mapping,
      amount_column: mapping.debit_column ?? free[0] ?? 0,
      debit_column: null,
      credit_column: null,
    };
  }
  return {
    ...mapping,
    amount_column: null,
    debit_column: mapping.amount_column ?? free[0] ?? 0,
    credit_column: free.find((c) => c !== mapping.amount_column) ?? free[1] ?? 1,
  };
}

function freeColumns(mapping: ColumnMapping, columnCount: number): number[] {
  const used = new Set(mappedColumns(mapping));
  return Array.from({ length: columnCount }, (_, i) => i).filter((i) => !used.has(i));
}

function mappedColumns(mapping: ColumnMapping): number[] {
  return [
    mapping.date_column,
    mapping.description_column,
    mapping.amount_column,
    mapping.debit_column,
    mapping.credit_column,
  ].filter((c): c is number => c !== null);
}

/** Problems to fix before asking the API for a preview (the API checks again). */
export function mappingProblems(mapping: ColumnMapping, columnCount: number): string[] {
  const problems: string[] = [];
  const used = mappedColumns(mapping);
  if (new Set(used).size !== used.length) problems.push('Each column can only be mapped once.');
  if (used.some((c) => c < 0 || c >= columnCount)) {
    problems.push('A mapped column does not exist in this file.');
  }
  if (amountMode(mapping) === 'split' && (mapping.debit_column === null || mapping.credit_column === null)) {
    problems.push('Choose both a debit and a credit column.');
  }
  return problems;
}

/** One key per commit attempt series: generated once, reused for every retry. */
export function newIdempotencyKey(batchId: string, random: () => string = randomId): string {
  return `import-${batchId.slice(0, 8)}-${random()}`;
}

function randomId(): string {
  return globalThis.crypto.randomUUID();
}

export function fileProblem(file: Pick<File, 'size' | 'name'>): string | null {
  if (file.size === 0) return 'The file is empty.';
  if (file.size > MAX_UPLOAD_BYTES) return 'Files can be at most 2 MiB.';
  if (!/\.(csv|txt)$/i.test(file.name)) return 'Choose a .csv file exported from your bank.';
  return null;
}

/** Errors grouped by line, in file order, for the error table. */
export function errorsByLine(errors: RowError[]): { line: number; errors: RowError[] }[] {
  const lines = new Map<number, RowError[]>();
  for (const error of errors) {
    lines.set(error.line, [...(lines.get(error.line) ?? []), error]);
  }
  return [...lines.entries()]
    .sort(([a], [b]) => a - b)
    .map(([line, list]) => ({ line, errors: list }));
}

export function statusLabel(batch: Pick<ImportBatch, 'status' | 'imported_count'>): string {
  if (batch.status === 'committed') {
    return `Imported ${batch.imported_count} row${batch.imported_count === 1 ? '' : 's'}`;
  }
  return batch.status === 'previewed' ? 'Previewed, not imported' : 'Uploaded, not mapped';
}
