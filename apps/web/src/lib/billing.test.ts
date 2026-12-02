import { describe, expect, it } from 'vitest';
import { ApiError } from './api';
import {
  addDays,
  availableActions,
  dueLabel,
  linesTotalMinor,
  listQuery,
  localToday,
  newPaymentKey,
  parseAmountMinor,
  refusal,
  searchFromView,
  viewFromSearch,
} from './billing';

describe('availableActions', () => {
  it('follows the invoice lifecycle', () => {
    expect(availableActions('invoice', { status: 'draft', paid_minor: 0 })).toEqual(['send', 'void']);
    expect(availableActions('invoice', { status: 'sent', paid_minor: 0 })).toEqual(['pay', 'void']);
    expect(availableActions('invoice', { status: 'part_paid', paid_minor: 100 })).toEqual(['pay']);
    expect(availableActions('invoice', { status: 'paid', paid_minor: 100 })).toEqual([]);
    expect(availableActions('invoice', { status: 'void', paid_minor: 0 })).toEqual([]);
  });

  it('uses approve for bills', () => {
    expect(availableActions('bill', { status: 'draft', paid_minor: 0 })).toEqual(['approve', 'void']);
    expect(availableActions('bill', { status: 'approved', paid_minor: 0 })).toEqual(['pay', 'void']);
  });

  it('never offers void once money moved', () => {
    expect(availableActions('bill', { status: 'approved', paid_minor: 1 })).toEqual(['pay']);
  });
});

describe('page state in the URL', () => {
  it('round-trips a view', () => {
    const view = viewFromSearch(new URLSearchParams('tab=bills&status=approved,part_paid&page=2&doc=abc'));
    expect(view).toEqual({ kind: 'bill', statuses: ['approved', 'part_paid'], page: 2, document: 'abc' });
    expect(searchFromView(view).toString()).toBe(
      'tab=bills&status=approved%2Cpart_paid&page=2&doc=abc',
    );
  });

  it('drops statuses that do not belong to the tab and bad pages', () => {
    const view = viewFromSearch(new URLSearchParams('status=approved,sent,sent,bogus&page=-1'));
    expect(view).toEqual({ kind: 'invoice', statuses: ['sent'], page: 1, document: null });
  });

  it('keeps default links short', () => {
    expect(searchFromView(viewFromSearch(new URLSearchParams())).toString()).toBe('');
  });

  it('builds the list query', () => {
    expect(listQuery({ kind: 'invoice', statuses: ['sent', 'part_paid'], page: 3, document: null }, 10)).toBe(
      'page=3&page_size=10&status=sent%2Cpart_paid',
    );
  });
});

describe('parseAmountMinor', () => {
  it('parses exactly per currency', () => {
    expect(parseAmountMinor('1250.5', 'EUR')).toBe(125050);
    expect(parseAmountMinor(' 0.10 ', 'EUR')).toBe(10);
    expect(parseAmountMinor('1500', 'JPY')).toBe(1500);
    expect(parseAmountMinor('1.234', 'KWD')).toBe(1234);
    expect(parseAmountMinor('0.1', 'EUR')).toBe(10);
  });

  it('refuses what the API would refuse', () => {
    for (const bad of ['', '1,50', '-5', '1.234', '1e3', '.5', '1.', 'abc']) {
      expect(parseAmountMinor(bad, 'EUR')).toBeNull();
    }
    expect(parseAmountMinor('1.5', 'JPY')).toBeNull();
    expect(parseAmountMinor('99999999999999999999', 'EUR')).toBeNull();
  });
});

describe('linesTotalMinor', () => {
  it('sums quantity × unit price without floats', () => {
    expect(
      linesTotalMinor(
        [
          { description: 'a', quantity: '3', unit_price: '0.10' },
          { description: 'b', quantity: '2', unit_price: '0.20' },
        ],
        'EUR',
      ),
    ).toBe(70);
  });

  it('is null while a line is incomplete', () => {
    expect(linesTotalMinor([{ description: 'a', quantity: '0', unit_price: '1' }], 'EUR')).toBeNull();
    expect(linesTotalMinor([{ description: 'a', quantity: '1.5', unit_price: '1' }], 'EUR')).toBeNull();
    expect(linesTotalMinor([{ description: 'a', quantity: '1', unit_price: '' }], 'EUR')).toBeNull();
  });
});

describe('dates', () => {
  it('labels open documents by due date', () => {
    expect(dueLabel({ status: 'sent', due_date: '2026-12-02' }, '2026-12-02')).toBe('Due today');
    expect(dueLabel({ status: 'approved', due_date: '2026-12-03' }, '2026-12-02')).toBe('Due in 1 day');
    expect(dueLabel({ status: 'part_paid', due_date: '2026-11-20' }, '2026-12-02')).toBe('12 days overdue');
    expect(dueLabel({ status: 'paid', due_date: '2026-11-20' }, '2026-12-02')).toBeNull();
    expect(dueLabel({ status: 'draft', due_date: '2026-11-20' }, '2026-12-02')).toBeNull();
  });

  it('counts across month ends and clock changes', () => {
    expect(dueLabel({ status: 'sent', due_date: '2027-04-01' }, '2027-03-01')).toBe('Due in 31 days');
    expect(addDays('2026-12-02', 30)).toBe('2027-01-01');
    expect(addDays('2027-03-20', 10)).toBe('2027-03-30');
  });

  it('formats the local date', () => {
    expect(localToday(new Date(2026, 0, 5, 23, 59))).toBe('2026-01-05');
  });
});

describe('payments and refusals', () => {
  it('makes a key per attempt series', () => {
    expect(newPaymentKey('7f0c1d2e-aaaa', () => 'r1')).toBe('pay-7f0c1d2e-r1');
  });

  it('asks for a reload on stale versions and state conflicts', () => {
    const stale = refusal(
      new ApiError(409, { code: 'stale_version', detail: 'x', details: { current_version: 4 } }),
    );
    expect(stale.reload).toBe(true);
    expect(stale.message).toMatch(/Reload/);
    expect(refusal(new ApiError(409, { code: 'not_payable', detail: 'A paid document…' })).reload).toBe(true);
  });

  it('maps field errors from refusals and DRF validation', () => {
    const late = refusal(
      new ApiError(422, {
        code: 'paid_on_in_future',
        detail: 'Payments can only be recorded once they happened.',
        details: { paid_on: ['Cannot be in the future.'] },
      }),
    );
    expect(late).toMatchObject({ reload: false, fields: { paid_on: 'Cannot be in the future.' } });
    const overpaid = refusal(
      new ApiError(409, { code: 'overpayment', detail: 'x', details: { outstanding_minor: 10 } }),
    );
    expect(overpaid.fields).toEqual({});
    expect(overpaid.reload).toBe(false);
    const drf = refusal(new ApiError(400, { 'lines[0].unit_price': ['Enter an amount…'] }));
    expect(drf).toMatchObject({ code: null, fields: { 'lines[0].unit_price': 'Enter an amount…' } });
  });

  it('keeps input on network failures', () => {
    expect(refusal(new TypeError('Failed to fetch'))).toMatchObject({ code: null, reload: false });
  });
});
