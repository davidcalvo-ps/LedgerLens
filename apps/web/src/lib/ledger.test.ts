import { describe, expect, it } from 'vitest';
import {
  accountLabel,
  ariaSort,
  DEFAULT_ORDERING,
  formatAmount,
  nextOrdering,
  searchFromView,
  transactionsQuery,
  viewFromSearch,
} from './ledger';

describe('viewFromSearch', () => {
  it('defaults to newest first on page 1 across all accounts', () => {
    expect(viewFromSearch(new URLSearchParams())).toEqual({
      ordering: DEFAULT_ORDERING,
      page: 1,
      bankAccount: null,
    });
  });

  it('reads sort, page and account', () => {
    expect(viewFromSearch(new URLSearchParams('sort=amount_minor&page=3&account=abc'))).toEqual({
      ordering: 'amount_minor',
      page: 3,
      bankAccount: 'abc',
    });
  });

  it('ignores values the API would reject', () => {
    for (const bad of ['sort=id', 'sort=-organization', 'page=0', 'page=-2', 'page=1.5', 'page=x']) {
      const view = viewFromSearch(new URLSearchParams(bad));
      expect(view.ordering).toBe(DEFAULT_ORDERING);
      expect(view.page).toBe(1);
    }
  });

  it('round-trips through the URL and leaves defaults out', () => {
    const view = { ordering: '-amount_minor' as const, page: 2, bankAccount: 'acc' };
    expect(viewFromSearch(searchFromView(view))).toEqual(view);
    expect(
      searchFromView({ ordering: DEFAULT_ORDERING, page: 1, bankAccount: null }).toString(),
    ).toBe('');
  });
});

describe('transactionsQuery', () => {
  it('maps the view to API parameters', () => {
    const query = new URLSearchParams(
      transactionsQuery({ ordering: 'description', page: 2, bankAccount: 'acc' }, 10),
    );
    expect(Object.fromEntries(query)).toEqual({
      ordering: 'description',
      page: '2',
      page_size: '10',
      bank_account: 'acc',
    });
  });

  it('omits the account filter when showing every account', () => {
    expect(transactionsQuery({ ordering: '-posted_on', page: 1, bankAccount: null })).not.toContain(
      'bank_account',
    );
  });
});

describe('sorting', () => {
  it('flips the active column', () => {
    expect(nextOrdering('-posted_on', 'posted_on')).toBe('posted_on');
    expect(nextOrdering('posted_on', 'posted_on')).toBe('-posted_on');
  });

  it('starts a new column in its natural direction', () => {
    expect(nextOrdering('-posted_on', 'description')).toBe('description');
    expect(nextOrdering('-posted_on', 'amount_minor')).toBe('-amount_minor');
    expect(nextOrdering('description', 'posted_on')).toBe('-posted_on');
  });

  it('reports aria-sort for each header', () => {
    expect(ariaSort('-amount_minor', 'amount_minor')).toBe('descending');
    expect(ariaSort('description', 'description')).toBe('ascending');
    expect(ariaSort('description', 'posted_on')).toBe('none');
  });
});

describe('formatAmount', () => {
  it('formats exact minor units', () => {
    expect(formatAmount(-95050, '-950.50', 'EUR')).toBe('-€950.50');
  });

  it('falls back to the decimal string beyond 2^53', () => {
    // JSON.parse already rounded this value; the string is still exact.
    const parsed = (JSON.parse('{"m": 9223372036854775807}') as { m: number }).m;
    expect(Number.isSafeInteger(parsed)).toBe(false);
    expect(formatAmount(parsed, '92233720368547758.07', 'EUR')).toBe(
      '92233720368547758.07 EUR',
    );
  });
});

describe('accountLabel', () => {
  it('shows only the last four digits when known', () => {
    expect(accountLabel({ display_name: 'Main checking', last4: '4821' })).toBe(
      'Main checking ··4821',
    );
    expect(accountLabel({ display_name: 'Cash box', last4: '' })).toBe('Cash box');
  });
});
