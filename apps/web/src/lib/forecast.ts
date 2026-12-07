/**
 * Forecast and scenario API types plus the pure helpers behind the Scenarios
 * page: turning the slider panel into scenario changes (and back) and laying
 * out the cash-runway chart. Amounts stay in integer minor units; only the
 * one-off amount the person types travels as a decimal string, as the API asks.
 */
import { parseAmountMinor } from './billing';
import { ApiError } from './api';

export interface MoneyOut {
  minor: number;
  amount: string;
}

export interface SnapshotSummary {
  id: string;
  version: number;
  currency: string;
  as_of: string;
  horizon_days: number;
  opening: MoneyOut;
  closing: MoneyOut;
  lowest_balance: MoneyOut;
  lowest_balance_date: string;
  low_cash_threshold: MoneyOut;
  low_cash_date: string | null;
  created_at: string;
}

export type DelayTarget = 'receivables' | 'payables';

export type ScenarioChange =
  | { type: 'delay'; target: DelayTarget; days: number }
  | { type: 'delay_item'; ref: string; days: number }
  | {
      type: 'one_off';
      id: string;
      kind: 'receivable' | 'payable';
      amount: string;
      amount_minor?: number;
      date: string;
      label: string;
    };

export interface Headline {
  closing_minor: number;
  lowest_balance_minor: number;
  lowest_balance_date: string;
  low_cash_date: string | null;
  beyond_horizon: { count: number; inflows_minor: number; outflows_minor: number };
}

export interface ComparisonDay {
  date: string;
  base_closing_minor: number;
  scenario_closing_minor: number;
  difference_minor: number;
}

export interface Comparison {
  currency: string;
  low_cash_threshold_minor: number;
  base: Headline;
  scenario: Headline;
  closing_difference_minor: number;
  lowest_difference_minor: number;
  largest_shortfall: ComparisonDay | null;
  days: ComparisonDay[];
}

export interface Preview {
  snapshot: SnapshotSummary;
  changes: ScenarioChange[];
  changes_sha256: string;
  comparison: Comparison;
}

export interface ScenarioSummary {
  id: string;
  name: string;
  snapshot_id: string;
  current_version: number;
  created_at: string;
  updated_at: string;
}

export interface ScenarioDetail extends ScenarioSummary {
  snapshot: SnapshotSummary;
  version: { version: number; changes: ScenarioChange[]; changes_sha256: string; created_at: string };
  comparison: Comparison;
  unchanged?: boolean;
}

// --- slider panel ⇄ changes ---------------------------------------------------------

export const MAX_DELAY_DAYS = 60;
export const ONE_OFF_ID = 'one-off-cost';

export interface Panel {
  receivableDelay: number;
  payableDelay: number;
  /** Decimal string as typed; empty means "no one-off cost". */
  oneOffAmount: string;
  oneOffDate: string;
  oneOffLabel: string;
}

export const EMPTY_PANEL: Panel = {
  receivableDelay: 0,
  payableDelay: 0,
  oneOffAmount: '',
  oneOffDate: '',
  oneOffLabel: '',
};

export type PanelResult = { changes: ScenarioChange[]; error: null } | { changes: null; error: string };

/** The changes a panel stands for, or the reason it cannot be sent yet. */
export function changesFromPanel(panel: Panel, currency: string, asOf: string): PanelResult {
  const changes: ScenarioChange[] = [];
  if (panel.receivableDelay > 0) {
    changes.push({ type: 'delay', target: 'receivables', days: panel.receivableDelay });
  }
  if (panel.payableDelay > 0) {
    changes.push({ type: 'delay', target: 'payables', days: panel.payableDelay });
  }
  const amount = panel.oneOffAmount.trim();
  if (amount) {
    const minor = parseAmountMinor(amount, currency);
    if (minor === null || minor <= 0) {
      return { changes: null, error: `Enter a positive amount in ${currency}, e.g. 1200.00.` };
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(panel.oneOffDate) || panel.oneOffDate <= asOf) {
      return { changes: null, error: `Pick a date for the one-off cost after ${asOf}.` };
    }
    changes.push({
      type: 'one_off',
      id: ONE_OFF_ID,
      kind: 'payable',
      amount,
      date: panel.oneOffDate,
      label: panel.oneOffLabel.trim(),
    });
  }
  return { changes, error: null };
}

/**
 * The panel for saved changes, or null when they hold something the panel
 * cannot show (single-item delays, other one-offs) — then the page shows them
 * read-only instead of silently dropping them on the next save.
 */
export function panelFromChanges(changes: ScenarioChange[]): Panel | null {
  const panel: Panel = { ...EMPTY_PANEL };
  for (const change of changes) {
    if (change.type === 'delay' && change.days <= MAX_DELAY_DAYS) {
      if (change.target === 'receivables') panel.receivableDelay = change.days;
      else panel.payableDelay = change.days;
    } else if (change.type === 'one_off' && change.id === ONE_OFF_ID && change.kind === 'payable') {
      panel.oneOffAmount = change.amount;
      panel.oneOffDate = change.date;
      panel.oneOffLabel = change.label;
    } else {
      return null;
    }
  }
  return panel;
}

export function describeChange(change: ScenarioChange): string {
  const days = (n: number) => `${n} day${n === 1 ? '' : 's'}`;
  if (change.type === 'delay') {
    return change.target === 'receivables'
      ? `Customers pay ${days(change.days)} late`
      : `Bills paid ${days(change.days)} late`;
  }
  if (change.type === 'delay_item') return `${change.ref} moves ${days(change.days)} later`;
  const what = change.kind === 'payable' ? 'One-off cost' : 'One-off inflow';
  return `${what} of ${change.amount} on ${change.date}${change.label ? ` (${change.label})` : ''}`;
}

// --- chart -------------------------------------------------------------------------

export interface ChartBox {
  width: number;
  height: number;
  padLeft: number;
  padRight: number;
  padTop: number;
  padBottom: number;
}

export const CHART_BOX: ChartBox = {
  width: 720,
  height: 260,
  padLeft: 12,
  padRight: 12,
  padTop: 16,
  padBottom: 24,
};

export interface ChartLayout {
  base: string;
  scenario: string;
  /** y of the low-cash threshold line, if it is inside the plotted range. */
  thresholdY: number;
  zeroY: number;
  minMinor: number;
  maxMinor: number;
  xOf: (index: number) => number;
  yOf: (minor: number) => number;
}

/**
 * SVG polyline points for base and scenario closing balances on one shared
 * scale (threshold and zero always inside it). Step lines: a balance holds
 * until the next day, so each day is a flat segment.
 */
export function chartLayout(comparison: Comparison, box: ChartBox = CHART_BOX): ChartLayout {
  const values = comparison.days.flatMap((d) => [d.base_closing_minor, d.scenario_closing_minor]);
  const threshold = comparison.low_cash_threshold_minor;
  let minMinor = Math.min(0, threshold, ...values);
  let maxMinor = Math.max(0, threshold, ...values);
  if (minMinor === maxMinor) {
    minMinor -= 1;
    maxMinor += 1;
  }
  const count = Math.max(comparison.days.length, 1);
  const plotWidth = box.width - box.padLeft - box.padRight;
  const plotHeight = box.height - box.padTop - box.padBottom;
  const xOf = (index: number) => box.padLeft + (plotWidth * index) / count;
  const yOf = (minor: number) =>
    box.padTop + (plotHeight * (maxMinor - minor)) / (maxMinor - minMinor);
  const steps = (pick: (d: ComparisonDay) => number) =>
    comparison.days
      .flatMap((d, i) => {
        const y = round(yOf(pick(d)));
        return [`${round(xOf(i))},${y}`, `${round(xOf(i + 1))},${y}`];
      })
      .join(' ');
  return {
    base: steps((d) => d.base_closing_minor),
    scenario: steps((d) => d.scenario_closing_minor),
    thresholdY: round(yOf(threshold)),
    zeroY: round(yOf(0)),
    minMinor,
    maxMinor,
    xOf,
    yOf,
  };
}

function round(n: number): number {
  return Math.round(n * 10) / 10;
}

/** Index of a date in the series, or -1. */
export function dayIndex(comparison: Comparison, date: string | null): number {
  return date ? comparison.days.findIndex((d) => d.date === date) : -1;
}

// --- errors ------------------------------------------------------------------------

export interface ScenarioRefusal {
  message: string;
  stale: boolean;
}

export function scenarioRefusal(error: unknown): ScenarioRefusal {
  if (!(error instanceof ApiError)) {
    return { message: 'Could not reach the server. Your changes are kept; try again.', stale: false };
  }
  const body = (error.body && typeof error.body === 'object' ? error.body : {}) as {
    code?: unknown;
    details?: { changes?: { message?: unknown }[]; name?: unknown };
  };
  if (body.code === 'stale_version') {
    return {
      message:
        'Someone saved a newer version of this scenario. Reload it, then apply your changes again.',
      stale: true,
    };
  }
  const changeMessage = body.details?.changes?.[0]?.message;
  if (body.code === 'invalid_changes' && typeof changeMessage === 'string') {
    return { message: changeMessage, stale: false };
  }
  return { message: error.message, stale: false };
}
