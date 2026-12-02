import { describe, expect, it } from 'vitest';
import {
  amountMode,
  type BatchDetail,
  type ColumnMapping,
  errorsByLine,
  fileProblem,
  initialMapping,
  mappingProblems,
  MAX_UPLOAD_BYTES,
  newIdempotencyKey,
  statusLabel,
  withAmountMode,
} from './imports';

const SINGLE: ColumnMapping = {
  date_column: 0,
  description_column: 1,
  amount_column: 2,
  debit_column: null,
  credit_column: null,
  date_format: 'YYYY-MM-DD',
  decimal_separator: '.',
  delimiter: ',',
  has_header: true,
};

function detail(overrides: Partial<BatchDetail> = {}): BatchDetail {
  return {
    id: '7f0c1d2e-0000-0000-0000-000000000000',
    bank_account: { id: 'acc', display_name: 'Checking', currency: 'EUR' },
    original_filename: 'nov.csv',
    content_sha256: 'a'.repeat(64),
    size_bytes: 120,
    status: 'uploaded',
    mapping: null,
    row_count: 0,
    error_count: 0,
    duplicate_count: 0,
    imported_count: 0,
    created_at: '2026-12-02T10:00:00Z',
    committed_at: null,
    inspection: {
      delimiter: ';',
      columns: ['Fecha', 'Concepto', 'Cargo', 'Abono'],
      sample_rows: [],
      suggested_mapping: {
        delimiter: ';',
        has_header: true,
        date_column: 0,
        description_column: 1,
        debit_column: 2,
        credit_column: 3,
      },
    },
    ...overrides,
  };
}

describe('initialMapping', () => {
  it('starts from the API suggestion, including split amounts', () => {
    const mapping = initialMapping(detail());
    expect(mapping).toMatchObject({
      delimiter: ';',
      date_column: 0,
      description_column: 1,
      amount_column: null,
      debit_column: 2,
      credit_column: 3,
    });
    expect(amountMode(mapping)).toBe('split');
  });

  it('prefers the mapping saved by an earlier preview', () => {
    expect(initialMapping(detail({ mapping: SINGLE }))).toBe(SINGLE);
  });

  it('falls back to the first three columns when nothing was recognised', () => {
    const mapping = initialMapping(
      detail({
        inspection: {
          delimiter: ',',
          columns: ['Column 1', 'Column 2', 'Column 3'],
          sample_rows: [],
          suggested_mapping: { delimiter: ',', has_header: false },
        },
      }),
    );
    expect(mapping).toMatchObject({
      date_column: 0,
      description_column: 1,
      amount_column: 2,
      has_header: false,
    });
  });
});

describe('withAmountMode', () => {
  it('turns one amount column into debit + a free credit column and back', () => {
    const split = withAmountMode(SINGLE, 'split', 4);
    expect(split).toMatchObject({ amount_column: null, debit_column: 2, credit_column: 3 });
    expect(mappingProblems(split, 4)).toEqual([]);

    const single = withAmountMode(split, 'single', 4);
    expect(single).toMatchObject({ amount_column: 2, debit_column: null, credit_column: null });
  });

  it('is a no-op for the current mode', () => {
    expect(withAmountMode(SINGLE, 'single', 3)).toBe(SINGLE);
  });
});

describe('mappingProblems', () => {
  it('accepts a complete mapping', () => {
    expect(mappingProblems(SINGLE, 3)).toEqual([]);
  });

  it('flags reused and missing columns', () => {
    expect(mappingProblems({ ...SINGLE, description_column: 0 }, 3)).toContain(
      'Each column can only be mapped once.',
    );
    expect(mappingProblems(SINGLE, 2)).toContain('A mapped column does not exist in this file.');
    expect(
      mappingProblems({ ...SINGLE, amount_column: null, debit_column: 2 }, 4),
    ).toContain('Choose both a debit and a credit column.');
  });
});

describe('newIdempotencyKey', () => {
  it('is scoped to the batch and long enough for the API', () => {
    const key = newIdempotencyKey('7f0c1d2e-aaaa', () => 'r4nd0m');
    expect(key).toBe('import-7f0c1d2e-r4nd0m');
    expect(newIdempotencyKey('7f0c1d2e-aaaa')).toMatch(/^[A-Za-z0-9._:-]{8,80}$/);
  });
});

describe('fileProblem', () => {
  it('checks size and extension before uploading', () => {
    expect(fileProblem({ name: 'nov.csv', size: 10 })).toBeNull();
    expect(fileProblem({ name: 'NOV.CSV', size: 10 })).toBeNull();
    expect(fileProblem({ name: 'nov.csv', size: 0 })).toBe('The file is empty.');
    expect(fileProblem({ name: 'nov.csv', size: MAX_UPLOAD_BYTES + 1 })).toMatch(/2 MiB/);
    expect(fileProblem({ name: 'nov.xlsx', size: 10 })).toMatch(/\.csv/);
  });
});

describe('errorsByLine', () => {
  it('groups by line in file order', () => {
    const e = (line: number, field: string) => ({ line, field, code: 'x', message: 'm', value: '' });
    expect(errorsByLine([e(7, 'amount'), e(3, 'date'), e(7, 'date')])).toEqual([
      { line: 3, errors: [e(3, 'date')] },
      { line: 7, errors: [e(7, 'amount'), e(7, 'date')] },
    ]);
  });
});

describe('statusLabel', () => {
  it('describes each state', () => {
    expect(statusLabel({ status: 'uploaded', imported_count: 0 })).toBe('Uploaded, not mapped');
    expect(statusLabel({ status: 'previewed', imported_count: 0 })).toBe('Previewed, not imported');
    expect(statusLabel({ status: 'committed', imported_count: 1 })).toBe('Imported 1 row');
    expect(statusLabel({ status: 'committed', imported_count: 12 })).toBe('Imported 12 rows');
  });
});
