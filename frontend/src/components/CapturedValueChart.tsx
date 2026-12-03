"use client";

import Link from "next/link";
import { useMemo, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { CartesianGrid, getRelativeCoordinate, Line, LineChart, ReferenceDot, ResponsiveContainer, XAxis, YAxis, usePlotArea, useXAxisInverseScale, useXAxisScale, useYAxisScale } from "recharts";
import { safeFormatCurrency } from "@/lib/formatting";

type ReceiptLink = { href?: string; receiptLabel?: string; appReceipt?: boolean };
export type ValuePoint = ReceiptLink & { id: string; at: string; value: number | null; detail?: string };
export type ChartEvent = ReceiptLink & { id: string; at: string; label: string; detail?: string; kind: "fill" | "decision" | "ledger" | "research" | "alert" };
type Observation = (ValuePoint | ChartEvent) & { time: number };
const noEvents: ChartEvent[] = [];
const eventHitRadius = 12;
const eventKinds: Record<ChartEvent["kind"], { label: string; color: string }> = {
  ledger: { label: "Trades and cash flows", color: "var(--color-emerald-500)" },
  fill: { label: "Paper fills", color: "var(--color-emerald-500)" },
  decision: { label: "Decisions", color: "var(--color-amber-500)" },
  research: { label: "Research", color: "var(--color-muted)" },
  alert: { label: "Alerts", color: "var(--color-rose-500)" },
};

function dated<T extends { at: string }>(items: T[]) {
  return items.map((item) => ({ ...item, time: Date.parse(item.at) }))
    .filter((item) => Number.isFinite(item.time)).sort((a, b) => a.time - b.time);
}

function description(item: Observation) {
  if (!("value" in item)) return item.label;
  return item.value == null ? "Value unavailable" : safeFormatCurrency(item.value, 2);
}

function PlotInteraction({ observations, markers, selected, bottom, readout, observationDate, onSelect }: {
  observations: Observation[];
  markers: (ChartEvent & { time: number })[];
  selected: Observation;
  bottom: number;
  readout: HTMLDivElement | null;
  observationDate: (item: Observation) => string;
  onSelect: (id: string) => void;
}) {
  // Keep pointer state below the chart and activity list. Recharts' public
  // scales place annotations without registering hundreds of reference lines.
  const [hovered, setHovered] = useState<Observation | null>(null);
  // A finger pressed on the plot scrubs; vertical swipes still scroll the page.
  const scrubbing = useRef(false);
  const plot = usePlotArea();
  const invert = useXAxisInverseScale();
  const scaleX = useXAxisScale();
  const scaleY = useYAxisScale();
  if (!plot || !invert || !scaleX || !scaleY) return null;
  const { x, y, width, height } = plot;
  const observationAt = (event: MouseEvent<SVGRectElement>) => {
    const { relativeX, relativeY } = getRelativeCoordinate(event);
    const pointerX = x + relativeX;
    const time = Number(invert(pointerX));
    if (!Number.isFinite(time)) return observations[0];
    if (markers.length && Math.abs(relativeY - height) <= eventHitRadius) {
      const nearest = markers.reduce((best, marker) =>
        Math.abs(marker.time - time) < Math.abs(best.time - time) ? marker : best);
      const markerX = scaleX(nearest.time);
      if (markerX != null && Math.abs(markerX - pointerX) <= eventHitRadius) return nearest;
    }
    return observations.reduce((nearest, item) =>
      Math.abs(item.time - time) < Math.abs(nearest.time - time) ? item : nearest);
  };
  const active = hovered ?? selected;
  const activeX = scaleX(active.time);
  return <g onPointerLeave={() => setHovered(null)}>
    {readout && createPortal(<>
      <strong className="min-w-0 truncate text-xl font-semibold tabular-nums">{description(active)}</strong>
      <time dateTime={active.at} className="shrink-0 text-sm text-muted">{observationDate(active)}</time>
    </>, readout)}
    <line x1={activeX} x2={activeX} y1={y} y2={y + height} stroke="var(--color-muted)" strokeDasharray="3 4" className="pointer-events-none" />
    {"value" in active && active.value != null && <circle cx={activeX} cy={scaleY(active.value)} r={4.5}
      fill="var(--color-action)" stroke="var(--color-background)" strokeWidth={2} className="pointer-events-none" />}
    {markers.map(marker => <circle key={marker.id} cx={scaleX(marker.time)} cy={scaleY(bottom)} r={marker.id === active.id ? 5 : 3.5}
      fill={eventKinds[marker.kind].color} stroke="var(--color-background)" pointerEvents="none" data-chart-event={marker.id} />)}
    <rect x={x} y={y} width={width} height={height + eventHitRadius} fill="transparent"
    className={hovered && !("value" in hovered) ? "cursor-pointer" : "cursor-crosshair"}
    data-chart-plot
    onPointerDown={(event) => {
      if (event.pointerType !== "touch") return;
      scrubbing.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
      setHovered(observationAt(event));
    }}
    onPointerMove={(event) => { if (event.pointerType !== "touch" || scrubbing.current) setHovered(observationAt(event)); }}
    onPointerUp={(event) => {
      if (event.pointerType !== "touch" || !scrubbing.current) return;
      scrubbing.current = false;
      setHovered(null);
      onSelect(observationAt(event).id);
    }}
    onPointerCancel={() => { scrubbing.current = false; setHovered(null); }}
    onClick={(event) => { setHovered(null); onSelect(observationAt(event).id); }} />
  </g>;
}

export type ReferenceSeries = { label: string; points: { at: string; value: number }[] };

/** The reference value in effect at each time: the latest reference point at or before it. */
export function stepReference(times: number[], reference: ReferenceSeries | undefined): (number | null)[] {
  const steps = (reference?.points ?? [])
    .map((point) => ({ time: Date.parse(point.at), value: point.value }))
    .filter((point) => Number.isFinite(point.time) && Number.isFinite(point.value))
    .sort((a, b) => a.time - b.time);
  return times.map((time) => {
    let current: number | null = null;
    for (const step of steps) { if (step.time <= time) current = step.value; else break; }
    return current;
  });
}

export default function CapturedValueChart({ label, points, events = noEvents, eventsLabel = "Actions and decisions", calendarDates = false, collapseEvents = false, reference }: {
  label: string; points: ValuePoint[]; events?: ChartEvent[]; eventsLabel?: string; calendarDates?: boolean; collapseEvents?: boolean; reference?: ReferenceSeries;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [readout, setReadout] = useState<HTMLDivElement | null>(null);
  const [hiddenKinds, setHiddenKinds] = useState<Set<ChartEvent["kind"]>>(new Set());
  const [eventSearch, setEventSearch] = useState("");
  const { marks, markers, observations, times, values, referenceRange } = useMemo(() => {
    const valueMarks = dated(points).map((point) => ({ ...point, value: Number.isFinite(point.value) ? point.value : null }));
    const referenceValues = stepReference(valueMarks.map((mark) => mark.time), reference);
    const marks = valueMarks.map((mark, index) => ({ ...mark, reference: referenceValues[index] }));
    const markers = dated(events);
    const observations = [...marks, ...markers].sort((a, b) => a.time - b.time);
    return { marks, markers, observations, times: [...new Set(observations.map((item) => item.time))],
      values: marks.flatMap((mark) => mark.value == null ? [] : [mark.value]),
      referenceRange: referenceValues.filter((value): value is number => value != null) };
  }, [points, events, reference]);
  const query = eventSearch.trim().toLocaleLowerCase();
  const visibleMarkers = markers.filter((event) => !hiddenKinds.has(event.kind)
    && `${event.label} ${event.detail ?? ""}`.toLocaleLowerCase().includes(query));
  const visibleEventIds = new Set(visibleMarkers.map((event) => event.id));
  const selection = observations.filter((item) => "value" in item || visibleEventIds.has(item.id));
  const selected = selection.find((item) => item.id === selectedId) ?? marks.at(-1) ?? selection.at(-1) ?? observations.at(-1);
  if (!selected) return <p className="text-sm text-muted">No dated observations yet.</p>;
  const selectedEventIndex = visibleMarkers.findIndex((event) => event.id === selected.id);
  const [start, end] = [times[0], times.at(-1)!];
  const scaled = [...values, ...referenceRange];
  const min = scaled.length ? Math.min(...scaled) : 0;
  const max = scaled.length ? Math.max(...scaled) : 0;
  const pad = (max - min || Math.max(Math.abs(max) * 0.02, 1)) * 0.12;
  const yAxis = niceAxis(min - pad, max + pad);
  const bottom = yAxis.domain[0];
  const timeZone = calendarDates ? "UTC" : undefined;
  const detailedDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: calendarDates ? undefined : "short", timeZone });
  const eventDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const observationDate = (item: Observation) => ("value" in item ? detailedDate : eventDate).format(item.time);
  const useTimes = !calendarDates && start !== end && new Date(start).toDateString() === new Date(end).toDateString();
  const axisDate = new Intl.DateTimeFormat(undefined, useTimes ? { timeStyle: "short" } : { month: "short", day: "numeric", timeZone });

  function selectObservation(id: string) {
    setSelectedId(id);
  }

  const timelineControl = selection.length > 1 && <input type="range" min={0} max={selection.length - 1} step={1} value={selection.indexOf(selected)}
    aria-label={`Inspect ${label.toLowerCase()} timeline`} aria-valuetext={`${observationDate(selected)} · ${description(selected)}`}
    onChange={(event) => selectObservation(selection[Number(event.target.value)].id)}
    className={values.length ? "sr-only" : "min-w-20 flex-1 accent-current"} />;

  return <div className="min-w-0 space-y-3">
    {markers.length > 0 && <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
      <legend className="mb-2 font-medium">Events on the timeline</legend>
      {Object.entries(eventKinds).filter(([kind]) => markers.some((marker) => marker.kind === kind)).map(([kind, info]) => (
        <label key={kind} className="inline-flex cursor-pointer items-center gap-2">
          <input type="checkbox" checked={!hiddenKinds.has(kind as ChartEvent["kind"])}
            onChange={() => setHiddenKinds((previous) => {
              const next = new Set(previous);
              if (next.has(kind as ChartEvent["kind"])) next.delete(kind as ChartEvent["kind"]);
              else next.add(kind as ChartEvent["kind"]);
              return next;
            })} className="accent-current" />
          <span style={{ color: info.color }} aria-hidden="true">●</span>{info.label}
        </label>
      ))}
      <input type="search" value={eventSearch} onChange={(event) => setEventSearch(event.target.value)}
        aria-label="Filter timeline events" placeholder="Ticker or keyword"
        className="workspace-control min-w-0 flex-1 sm:max-w-64" />
    </fieldset>}
    {values.length > 0 ? <div className="min-w-0 border border-line bg-background px-2 pb-1 pt-3 focus-within:outline-2 focus-within:outline-action sm:px-3">
      <div className="relative mb-2 h-14" aria-hidden="true">
        <div ref={setReadout} className="pointer-events-none absolute inset-0 grid min-w-0 content-start items-baseline gap-x-3 overflow-hidden px-2 sm:flex" aria-hidden="true" />
      </div>
      {timelineControl}
      {/* Horizontal finger drags scrub the chart; vertical swipes scroll the page. */}
      <div className="workspace-chart-plot touch-pan-y" aria-hidden="true">
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <LineChart data={marks} margin={{ top: 8, right: 22, bottom: 0, left: 0 }} accessibilityLayer={false}>
            <CartesianGrid vertical={false} stroke="var(--color-line)" />
            <XAxis dataKey="time" type="number" scale="linear" domain={[start, end]} ticks={times} tickFormatter={(time) => axisDate.format(time)}
              interval="preserveStartEnd" minTickGap={20} padding={{ left: 22, right: 22 }} allowDataOverflow
              tick={{ fill: "var(--color-muted)", fontSize: 12 }} tickLine={false} axisLine={false} />
            <YAxis width="auto" domain={yAxis.domain} ticks={yAxis.ticks} allowDataOverflow
              tickFormatter={(value) => safeFormatCurrency(value, max - min < 4 ? 2 : 0)}
              tick={{ fill: "var(--color-muted)", fontSize: 12 }} tickLine={false} axisLine={false} />
            {reference && referenceRange.length > 0 && <Line dataKey="reference" type="stepAfter" stroke="var(--color-muted)" strokeWidth={1.5}
              strokeDasharray="5 4" dot={false} activeDot={false} connectNulls isAnimationActive={false} />}
            <Line dataKey="value" type="linear" stroke="var(--color-action)" strokeWidth={2} connectNulls={false}
              dot={{ r: 2.5, fill: "var(--color-action)", strokeWidth: 0 }} activeDot={false} isAnimationActive={false} />
            {marks.filter((mark) => mark.value == null).map((mark) => <ReferenceDot key={mark.id} x={mark.time} y={bottom} r={3}
              fill="var(--color-background)" stroke="var(--color-muted)" className="pointer-events-none" />)}
            <PlotInteraction observations={marks} markers={visibleMarkers} selected={selected} bottom={bottom} readout={readout} observationDate={observationDate} onSelect={selectObservation} />
          </LineChart>
        </ResponsiveContainer>
      </div>
      {reference && referenceRange.length > 0 && <p className="flex flex-wrap items-center gap-x-4 gap-y-1 px-2 pb-1 pt-2 text-xs text-muted">
        <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="inline-block h-0.5 w-4 bg-action" />{label}</span>
        <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="inline-block w-4 border-t border-dashed border-muted" />{reference.label}</span>
      </p>}
    </div> : <p className="text-sm text-muted">No complete values to plot.</p>}
    {!values.length && timelineControl && <label className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
      <span>Inspect timeline</span>{timelineControl}
    </label>}
    {selection.length > 0 && <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-l-2 border-line pl-3 text-sm" aria-live="polite">
      <p className="min-w-0 [overflow-wrap:anywhere]"><time dateTime={selected.at} className="text-muted">{observationDate(selected)}</time>{" · "}<strong className="tabular-nums">{description(selected)}</strong></p>
      {selected.detail && <p className="min-w-0 text-muted [overflow-wrap:anywhere]">{selected.detail}</p>}
      {selected.href && (selected.appReceipt
        ? <Link href={selected.href} prefetch={false} className="text-action underline">{selected.receiptLabel}</Link>
        : <a href={selected.href} className="text-action underline">{selected.receiptLabel ?? "Open capture receipt"}</a>)}
    </div>}
    {selectedEventIndex >= 0 && visibleMarkers.length > 1 && <div className="flex flex-wrap gap-2" aria-label="Browse selected event">
      <button type="button" className="workspace-control" disabled={selectedEventIndex === 0}
        onClick={() => selectObservation(visibleMarkers[selectedEventIndex - 1].id)}>Previous event</button>
      <button type="button" className="workspace-control" disabled={selectedEventIndex === visibleMarkers.length - 1}
        onClick={() => selectObservation(visibleMarkers[selectedEventIndex + 1].id)}>Next event</button>
    </div>}
    {markers.length > 0 && <details open={!(collapseEvents && values.length > 0)} className="border-t border-line pt-2 text-sm">
      <summary className="cursor-pointer text-muted">{eventsLabel} ({visibleMarkers.length} of {markers.length})</summary>
      <ol className="mt-2 max-h-56 divide-y divide-line overflow-auto">
        {[...visibleMarkers].reverse().map((event) => <li key={event.id}>
          <button type="button" onClick={() => selectObservation(event.id)} aria-pressed={event.id === selected.id}
            className="grid w-full gap-1 px-2 py-2 text-left hover:bg-panel aria-pressed:border-l-2 aria-pressed:border-action md:grid-cols-[minmax(0,1fr)_auto] md:gap-4">
            <span className="min-w-0 [overflow-wrap:anywhere]"><span style={{ color: eventKinds[event.kind].color }}>{eventKinds[event.kind].label}</span>{" · "}{event.label}</span>
            <time dateTime={event.at} className="text-xs text-muted">{eventDate.format(event.time)}</time>
          </button>
        </li>)}
      </ol>
      {visibleMarkers.length === 0 && <p className="mt-2 text-muted">No events match these filters. Change the selected types or search.</p>}
    </details>}
  </div>;
}

/** Round axis ticks (1, 2, 2.5 or 5 times a power of ten) covering [low, high]. */
export function niceAxis(low: number, high: number, count = 4): { domain: [number, number]; ticks: number[] } {
  const range = high - low || Math.max(Math.abs(high) * 0.02, 1);
  const rough = range / Math.max(count - 1, 1);
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const normalized = rough / magnitude;
  const step = (normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10) * magnitude;
  const start = Math.floor(low / step) * step;
  let end = Math.ceil(high / step) * step;
  if (end <= start) end = start + step;
  const ticks: number[] = [];
  for (let value = start; value <= end + step / 2; value += step) ticks.push(Number(value.toFixed(10)));
  return { domain: [start, end], ticks };
}
