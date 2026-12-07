import { describe, expect, it } from 'vitest';
import { ApiError } from './api';
import {
  CHART_BOX,
  changesFromPanel,
  chartLayout,
  type Comparison,
  dayIndex,
  describeChange,
  EMPTY_PANEL,
  ONE_OFF_ID,
  panelFromChanges,
  scenarioRefusal,
} from './forecast';

function comparison(base: number[], scenario: number[], threshold = 0): Comparison {
  const days = base.map((b, i) => ({
    date: `2028-02-${String(27 + i).padStart(2, '0')}`,
    base_closing_minor: b,
    scenario_closing_minor: scenario[i] ?? b,
    difference_minor: (scenario[i] ?? b) - b,
  }));
  const headline = {
    closing_minor: 0,
    lowest_balance_minor: 0,
    lowest_balance_date: '2028-02-27',
    low_cash_date: null,
    beyond_horizon: { count: 0, inflows_minor: 0, outflows_minor: 0 },
  };
  return {
    currency: 'EUR',
    low_cash_threshold_minor: threshold,
    base: headline,
    scenario: headline,
    closing_difference_minor: 0,
    lowest_difference_minor: 0,
    largest_shortfall: null,
    days,
  };
}

describe('changesFromPanel', () => {
  it('sends nothing for an untouched panel', () => {
    expect(changesFromPanel(EMPTY_PANEL, 'EUR', '2026-12-07')).toEqual({ changes: [], error: null });
  });

  it('turns sliders and a one-off cost into changes', () => {
    const result = changesFromPanel(
      {
        receivableDelay: 14,
        payableDelay: 3,
        oneOffAmount: ' 1200.50 ',
        oneOffDate: '2026-12-31',
        oneOffLabel: ' Van ',
      },
      'EUR',
      '2026-12-07',
    );
    expect(result.changes).toEqual([
      { type: 'delay', target: 'receivables', days: 14 },
      { type: 'delay', target: 'payables', days: 3 },
      {
        type: 'one_off',
        id: ONE_OFF_ID,
        kind: 'payable',
        amount: '1200.50',
        date: '2026-12-31',
        label: 'Van',
      },
    ]);
  });

  it.each([
    ['1200.501', '2026-12-31', 'positive amount'],
    ['0', '2026-12-31', 'positive amount'],
    ['-5', '2026-12-31', 'positive amount'],
    ['12', '', 'after 2026-12-07'],
    ['12', '2026-12-07', 'after 2026-12-07'],
  ])('refuses amount %s on %s', (amount, date, message) => {
    const result = changesFromPanel(
      { ...EMPTY_PANEL, oneOffAmount: amount, oneOffDate: date },
      'EUR',
      '2026-12-07',
    );
    expect(result.changes).toBeNull();
    expect(result.error).toContain(message);
  });

  it('follows the currency decimals', () => {
    const panel = { ...EMPTY_PANEL, oneOffAmount: '1500.5', oneOffDate: '2027-01-02' };
    expect(changesFromPanel(panel, 'JPY', '2026-12-07').error).toContain('JPY');
  });
});

describe('panelFromChanges', () => {
  it('round-trips what the panel produces', () => {
    const panel = {
      receivableDelay: 30,
      payableDelay: 0,
      oneOffAmount: '99.00',
      oneOffDate: '2027-01-15',
      oneOffLabel: 'Audit',
    };
    const { changes } = changesFromPanel(panel, 'EUR', '2026-12-07');
    expect(panelFromChanges(changes ?? [])).toEqual(panel);
  });

  it('refuses changes the panel cannot show instead of dropping them', () => {
    expect(panelFromChanges([{ type: 'delay_item', ref: 'invoice:1', days: 2 }])).toBeNull();
    expect(panelFromChanges([{ type: 'delay', target: 'payables', days: 90 }])).toBeNull();
    expect(
      panelFromChanges([
        { type: 'one_off', id: 'grant', kind: 'receivable', amount: '5', date: '2027-01-01', label: '' },
      ]),
    ).toBeNull();
  });
});

describe('describeChange', () => {
  it('reads as a sentence', () => {
    expect(describeChange({ type: 'delay', target: 'receivables', days: 1 })).toBe(
      'Customers pay 1 day late',
    );
    expect(describeChange({ type: 'delay_item', ref: 'bill:9', days: 4 })).toBe(
      'bill:9 moves 4 days later',
    );
    expect(
      describeChange({
        type: 'one_off',
        id: 'x',
        kind: 'receivable',
        amount: '10.00',
        date: '2027-01-01',
        label: 'Grant',
      }),
    ).toBe('One-off inflow of 10.00 on 2027-01-01 (Grant)');
  });
});

describe('chartLayout', () => {
  it('draws both series as steps on one scale that includes zero and the threshold', () => {
    const layout = chartLayout(comparison([100, 50, 200], [100, -100, 200], 20));
    expect(layout.minMinor).toBe(-100);
    expect(layout.maxMinor).toBe(200);
    const bottom = CHART_BOX.height - CHART_BOX.padBottom;
    expect(layout.yOf(200)).toBe(CHART_BOX.padTop);
    expect(layout.yOf(-100)).toBe(bottom);
    expect(layout.zeroY).toBeCloseTo(layout.yOf(0), 1);
    expect(layout.thresholdY).toBeCloseTo(layout.yOf(20), 1);
    // Two points per day: a flat segment from the day's start to the next day.
    expect(layout.scenario.split(' ')).toHaveLength(6);
    const [, second] = layout.scenario.split(' ');
    const [third] = layout.scenario.split(' ').slice(2);
    expect(second?.split(',')[0]).toBe(third?.split(',')[0]);
    expect(layout.xOf(3)).toBe(CHART_BOX.width - CHART_BOX.padRight);
  });

  it('copes with a flat series', () => {
    const layout = chartLayout(comparison([0, 0], [0, 0]));
    expect(layout.maxMinor).toBeGreaterThan(layout.minMinor);
    expect(layout.base).not.toContain('NaN');
  });

  it('finds the index of a date, including the leap day', () => {
    const c = comparison([1, 2, 3], [1, 2, 3]);
    expect(dayIndex(c, '2028-02-29')).toBe(2);
    expect(dayIndex(c, null)).toBe(-1);
  });
});

describe('scenarioRefusal', () => {
  it('asks for a reload on a stale version', () => {
    const refusal = scenarioRefusal(
      new ApiError(409, { code: 'stale_version', details: { current_version: 3 } }),
    );
    expect(refusal.stale).toBe(true);
    expect(refusal.message).toContain('Reload');
  });

  it('shows the first invalid change', () => {
    const refusal = scenarioRefusal(
      new ApiError(422, {
        code: 'invalid_changes',
        detail: 'x',
        details: { changes: [{ index: 0, code: 'invalid_date', message: 'date must be YYYY-MM-DD.' }] },
      }),
    );
    expect(refusal).toEqual({ message: 'date must be YYYY-MM-DD.', stale: false });
  });

  it('keeps input on network failures', () => {
    expect(scenarioRefusal(new TypeError('fetch failed')).message).toContain('kept');
  });
});
