import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useAuth } from '../auth/context';
import { api, ApiError } from '../lib/api';
import {
  CHART_BOX,
  changesFromPanel,
  chartLayout,
  type Comparison,
  dayIndex,
  describeChange,
  EMPTY_PANEL,
  MAX_DELAY_DAYS,
  type Panel,
  panelFromChanges,
  type Preview,
  type ScenarioChange,
  type ScenarioDetail,
  scenarioRefusal,
  type ScenarioSummary,
  type SnapshotSummary,
} from '../lib/forecast';
import type { Page } from '../lib/ledger';
import { formatMinor } from '../lib/money';
import { routeById } from '../routes';

const PREVIEW_DELAY_MS = 250;

export function Scenarios() {
  const { state } = useAuth();
  const route = routeById('scenarios');
  const workspace = state.status === 'signedIn' ? state.workspace : null;
  const orgId = workspace?.organization.id ?? '';
  const canForecast = workspace?.role === 'owner' || workspace?.role === 'accountant';
  const [search, setSearch] = useSearchParams();

  const [snapshots, setSnapshots] = useState<SnapshotSummary[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const loadSnapshots = useCallback(
    (signal?: AbortSignal) =>
      api<Page<SnapshotSummary>>(`/orgs/${orgId}/forecasts?page_size=20`, { signal })
        .then((page) => {
          setSnapshots(page.results);
          setListError(null);
        })
        .catch((error: unknown) => {
          if (signal?.aborted) return;
          setListError(error instanceof ApiError ? error.message : 'Could not reach the server.');
        }),
    [orgId],
  );

  useEffect(() => {
    if (!orgId) return;
    const controller = new AbortController();
    void loadSnapshots(controller.signal);
    return () => controller.abort();
  }, [orgId, loadSnapshots]);

  const snapshotId = search.get('snapshot') ?? snapshots?.[0]?.id ?? null;
  const snapshot = snapshots?.find((s) => s.id === snapshotId) ?? null;

  async function newForecast() {
    setCreating(true);
    try {
      const created = await api<SnapshotSummary>(`/orgs/${orgId}/forecasts`, {
        method: 'POST',
        body: { horizon_days: 60 },
      });
      await loadSnapshots();
      setSearch({ snapshot: created.id });
    } catch (error) {
      setListError(error instanceof ApiError ? error.message : 'Could not reach the server.');
    } finally {
      setCreating(false);
    }
  }

  return (
    <section aria-labelledby="scenarios-title">
      <h1 id="scenarios-title">{route.label}</h1>
      <p className="lead">{route.summary}</p>

      <div className="toolbar" role="group" aria-label="Forecast">
        <label>
          Base forecast
          <select
            value={snapshot?.id ?? ''}
            disabled={!snapshots?.length}
            onChange={(e) => setSearch({ snapshot: e.target.value })}
          >
            {snapshots?.map((s) => (
              <option key={s.id} value={s.id}>
                v{s.version} · {s.currency} · from {s.as_of} · {s.horizon_days} days
              </option>
            ))}
          </select>
        </label>
        {canForecast && (
          <button type="button" onClick={newForecast} disabled={creating}>
            {creating ? 'Projecting…' : 'New forecast from today'}
          </button>
        )}
      </div>

      {listError && <p role="alert">{listError}</p>}
      {snapshots === null && !listError && <p aria-busy="true">Loading forecasts…</p>}
      {snapshots?.length === 0 && (
        <p className="empty">
          No forecast yet.{' '}
          {canForecast
            ? 'Create one from today to start trying scenarios.'
            : 'An owner or accountant needs to create one first.'}
        </p>
      )}
      {snapshot && (
        <ScenarioWorkbench
          key={snapshot.id}
          orgId={orgId}
          snapshot={snapshot}
          scenarioId={search.get('scenario')}
          onSelectScenario={(id) =>
            setSearch(id ? { snapshot: snapshot.id, scenario: id } : { snapshot: snapshot.id })
          }
        />
      )}
    </section>
  );
}

interface WorkbenchProps {
  orgId: string;
  snapshot: SnapshotSummary;
  scenarioId: string | null;
  onSelectScenario: (id: string | null) => void;
}

function ScenarioWorkbench({ orgId, snapshot, scenarioId, onSelectScenario }: WorkbenchProps) {
  const currency = snapshot.currency;
  const [scenarios, setScenarios] = useState<ScenarioSummary[]>([]);
  const [loaded, setLoaded] = useState<ScenarioDetail | null>(null);
  const [panel, setPanel] = useState<Panel>(EMPTY_PANEL);
  /** Saved changes the panel cannot edit; shown read-only and kept as they are. */
  const [fixedChanges, setFixedChanges] = useState<ScenarioChange[] | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<{ message: string; stale: boolean } | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const scenariosPath = `/orgs/${orgId}/forecasts/${snapshot.id}/scenarios`;
  const refreshScenarios = useCallback(
    () =>
      api<Page<ScenarioSummary>>(`${scenariosPath}?page_size=50`)
        .then((page) => setScenarios(page.results))
        .catch(() => setScenarios([])),
    [scenariosPath],
  );
  useEffect(() => {
    void refreshScenarios();
  }, [refreshScenarios]);

  const applyDetail = useCallback((detail: ScenarioDetail) => {
    setLoaded(detail);
    const fromChanges = panelFromChanges(detail.version.changes);
    setPanel(fromChanges ?? EMPTY_PANEL);
    setFixedChanges(fromChanges ? null : detail.version.changes);
    setSaveError(null);
  }, []);

  const loadScenario = useCallback(
    (id: string) =>
      api<ScenarioDetail>(`/orgs/${orgId}/scenarios/${id}`)
        .then(applyDetail)
        .catch((error: unknown) => setSaveError(scenarioRefusal(error))),
    [orgId, applyDetail],
  );

  useEffect(() => {
    setSaved(null);
    if (scenarioId) {
      void loadScenario(scenarioId);
    } else {
      setLoaded(null);
      setPanel(EMPTY_PANEL);
      setFixedChanges(null);
    }
  }, [scenarioId, loadScenario]);

  const fromPanel = changesFromPanel(panel, currency, snapshot.as_of);
  const changes = fixedChanges ?? fromPanel.changes;
  const panelError = fixedChanges ? null : fromPanel.error;
  const changesKey = JSON.stringify(changes);

  useEffect(() => {
    if (!changes) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api<Preview>(`/orgs/${orgId}/forecasts/${snapshot.id}/scenario-preview`, {
        method: 'POST',
        body: { changes },
        signal: controller.signal,
      })
        .then((result) => {
          setPreview(result);
          setPreviewError(null);
        })
        .catch((error: unknown) => {
          if (!controller.signal.aborted) setPreviewError(scenarioRefusal(error).message);
        });
    }, PREVIEW_DELAY_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // changesKey stands for `changes`, which is a new array on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orgId, snapshot.id, changesKey]);

  function update(changesToPanel: Partial<Panel>) {
    setSaved(null);
    setPanel((previous) => ({ ...previous, ...changesToPanel }));
  }

  async function save() {
    if (!changes) return;
    setSaving(true);
    setSaveError(null);
    try {
      if (loaded) {
        const detail = await api<ScenarioDetail>(`/orgs/${orgId}/scenarios/${loaded.id}/versions`, {
          method: 'POST',
          body: { base_version: loaded.current_version, changes },
        });
        applyDetail(detail);
        setSaved(
          detail.unchanged
            ? `Nothing changed since version ${detail.current_version}.`
            : `Saved as version ${detail.current_version}.`,
        );
      } else {
        const detail = await api<ScenarioDetail>(scenariosPath, {
          method: 'POST',
          body: { name: name.trim(), changes },
        });
        setName('');
        setSaved(`Saved “${detail.name}” as version 1.`);
        onSelectScenario(detail.id);
      }
      void refreshScenarios();
    } catch (error) {
      setSaveError(scenarioRefusal(error));
    } finally {
      setSaving(false);
    }
  }

  const comparison = preview?.comparison ?? null;

  return (
    <div className="scenario-workbench">
      <div className="panel scenario-panel">
        <div className="panel-head">
          <h2>{loaded ? `${loaded.name} · v${loaded.current_version}` : 'Try a scenario'}</h2>
          <label>
            Scenario
            <select
              value={loaded?.id ?? ''}
              onChange={(e) => onSelectScenario(e.target.value || null)}
            >
              <option value="">New (unsaved)</option>
              {scenarios.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} (v{s.current_version})
                </option>
              ))}
            </select>
          </label>
        </div>

        {fixedChanges ? (
          <div className="notice" role="status">
            <p>These saved changes can only be viewed here:</p>
            <ul>
              {fixedChanges.map((c) => (
                <li key={JSON.stringify(c)}>{describeChange(c)}</li>
              ))}
            </ul>
          </div>
        ) : (
          <fieldset className="stacked">
            <legend className="visually-hidden">Scenario changes</legend>
            <label>
              Customers pay late by <strong>{panel.receivableDelay}</strong> days
              <input
                type="range"
                min={0}
                max={MAX_DELAY_DAYS}
                value={panel.receivableDelay}
                onChange={(e) => update({ receivableDelay: Number(e.target.value) })}
              />
            </label>
            <label>
              We pay bills late by <strong>{panel.payableDelay}</strong> days
              <input
                type="range"
                min={0}
                max={MAX_DELAY_DAYS}
                value={panel.payableDelay}
                onChange={(e) => update({ payableDelay: Number(e.target.value) })}
              />
            </label>
            <label>
              One-off cost ({currency})
              <input
                inputMode="decimal"
                placeholder="e.g. 1200.00"
                value={panel.oneOffAmount}
                onChange={(e) => update({ oneOffAmount: e.target.value })}
              />
            </label>
            <label>
              On
              <input
                type="date"
                min={snapshot.as_of}
                value={panel.oneOffDate}
                onChange={(e) => update({ oneOffDate: e.target.value })}
              />
            </label>
            <label>
              Label
              <input
                maxLength={120}
                value={panel.oneOffLabel}
                onChange={(e) => update({ oneOffLabel: e.target.value })}
              />
            </label>
            {panelError && <p className="form-error">{panelError}</p>}
          </fieldset>
        )}

        <div className="toolbar">
          {!loaded && (
            <label>
              Name
              <input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} />
            </label>
          )}
          <button
            type="button"
            onClick={save}
            disabled={saving || !changes || (!loaded && !name.trim())}
          >
            {saving ? 'Saving…' : loaded ? 'Save new version' : 'Save scenario'}
          </button>
          {loaded && (
            <button type="button" className="link-button" onClick={() => onSelectScenario(null)}>
              Start a new one
            </button>
          )}
        </div>
        {saved && (
          <p role="status" className="notice">
            {saved}
          </p>
        )}
        {saveError && (
          <div role="alert" className="form-error">
            <p>{saveError.message}</p>
            {saveError.stale && loaded && (
              <button type="button" onClick={() => void loadScenario(loaded.id)}>
                Reload scenario
              </button>
            )}
          </div>
        )}
      </div>

      {previewError && <p role="alert">{previewError}</p>}
      {comparison ? (
        <RunwayComparison comparison={comparison} />
      ) : (
        !previewError && <p aria-busy="true">Projecting…</p>
      )}
    </div>
  );
}

function dateLabel(iso: string | null): string {
  return iso ?? 'not within the horizon';
}

function RunwayComparison({ comparison }: { comparison: Comparison }) {
  const c = comparison.currency;
  const money = (minor: number) => formatMinor(minor, c);
  const { base, scenario } = comparison;
  const layout = chartLayout(comparison);
  const [showTable, setShowTable] = useState(false);
  const lowBase = dayIndex(comparison, base.low_cash_date);
  const lowScenario = dayIndex(comparison, scenario.low_cash_date);
  const first = comparison.days[0]?.date ?? '';
  const last = comparison.days[comparison.days.length - 1]?.date ?? '';
  const summary =
    `Cash runway from ${first} to ${last}. Base lowest ${money(base.lowest_balance_minor)} ` +
    `on ${base.lowest_balance_date}; scenario lowest ${money(scenario.lowest_balance_minor)} ` +
    `on ${scenario.lowest_balance_date}. Low cash: base ${dateLabel(base.low_cash_date)}, ` +
    `scenario ${dateLabel(scenario.low_cash_date)}.`;

  return (
    <div className="panel">
      <h2>Base versus scenario</h2>
      <dl className="facts">
        <dt>Low-cash date</dt>
        <dd>
          {dateLabel(base.low_cash_date)} → <strong>{dateLabel(scenario.low_cash_date)}</strong>
        </dd>
        <dt>Lowest balance</dt>
        <dd>
          {money(base.lowest_balance_minor)} ({base.lowest_balance_date}) →{' '}
          <strong>
            {money(scenario.lowest_balance_minor)} ({scenario.lowest_balance_date})
          </strong>
        </dd>
        <dt>Closing balance</dt>
        <dd>
          {money(base.closing_minor)} → <strong>{money(scenario.closing_minor)}</strong> (
          {money(comparison.closing_difference_minor)})
        </dd>
        <dt>Largest shortfall</dt>
        <dd>
          {comparison.largest_shortfall
            ? `${money(comparison.largest_shortfall.difference_minor)} on ${comparison.largest_shortfall.date}`
            : 'None — the scenario is never below the base'}
        </dd>
        {scenario.beyond_horizon.count > 0 && (
          <>
            <dt>Moved past the horizon</dt>
            <dd>
              {scenario.beyond_horizon.count} item(s): in{' '}
              {money(scenario.beyond_horizon.inflows_minor)}, out{' '}
              {money(scenario.beyond_horizon.outflows_minor)}
            </dd>
          </>
        )}
      </dl>

      <svg
        className="runway-chart"
        viewBox={`0 0 ${CHART_BOX.width} ${CHART_BOX.height}`}
        role="img"
        aria-label={summary}
      >
        <line
          className="runway-zero"
          x1={CHART_BOX.padLeft}
          x2={CHART_BOX.width - CHART_BOX.padRight}
          y1={layout.zeroY}
          y2={layout.zeroY}
        />
        <line
          className="runway-threshold"
          x1={CHART_BOX.padLeft}
          x2={CHART_BOX.width - CHART_BOX.padRight}
          y1={layout.thresholdY}
          y2={layout.thresholdY}
        />
        <polyline className="runway-base" points={layout.base} />
        <polyline className="runway-scenario" points={layout.scenario} />
        {lowBase >= 0 && (
          <line
            className="runway-low runway-low-base"
            x1={layout.xOf(lowBase)}
            x2={layout.xOf(lowBase)}
            y1={CHART_BOX.padTop}
            y2={CHART_BOX.height - CHART_BOX.padBottom}
          />
        )}
        {lowScenario >= 0 && (
          <line
            className="runway-low"
            x1={layout.xOf(lowScenario)}
            x2={layout.xOf(lowScenario)}
            y1={CHART_BOX.padTop}
            y2={CHART_BOX.height - CHART_BOX.padBottom}
          />
        )}
        <text x={CHART_BOX.padLeft} y={CHART_BOX.height - 6} className="runway-axis">
          {first}
        </text>
        <text
          x={CHART_BOX.width - CHART_BOX.padRight}
          y={CHART_BOX.height - 6}
          textAnchor="end"
          className="runway-axis"
        >
          {last}
        </text>
      </svg>
      <p className="hint runway-legend">
        <span className="swatch swatch-base" /> Base <span className="swatch swatch-scenario" />{' '}
        Scenario <span className="swatch swatch-threshold" /> Low-cash threshold (
        {money(comparison.low_cash_threshold_minor)}); vertical lines mark low-cash dates.
      </p>

      <button type="button" className="link-button" onClick={() => setShowTable((v) => !v)}>
        {showTable ? 'Hide daily table' : 'Show daily table'}
      </button>
      {showTable && (
        <table className="ledger">
          <caption className="visually-hidden">Closing balance per day</caption>
          <thead>
            <tr>
              <th scope="col">Date</th>
              <th scope="col" className="numeric">
                Base
              </th>
              <th scope="col" className="numeric">
                Scenario
              </th>
              <th scope="col" className="numeric">
                Difference
              </th>
            </tr>
          </thead>
          <tbody>
            {comparison.days.map((d) => (
              <tr key={d.date}>
                <td>{d.date}</td>
                <td className="numeric">{money(d.base_closing_minor)}</td>
                <td className="numeric">{money(d.scenario_closing_minor)}</td>
                <td className={`numeric${d.difference_minor < 0 ? ' outflow' : ''}`}>
                  {money(d.difference_minor)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
