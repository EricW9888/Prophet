"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { CartesianGrid, getRelativeCoordinate, Line, LineChart, ReferenceDot, ResponsiveContainer, XAxis, YAxis, usePlotArea, useXAxisInverseScale, useXAxisScale, useYAxisScale } from "recharts";
import { safeFormatCurrency } from "@/lib/formatting";

type ReceiptLink = { href?: string; receiptLabel?: string; appReceipt?: boolean };
export type ValuePoint = ReceiptLink & { id: string; at: string; value: number | null; detail?: string };
export type ChartEvent = ReceiptLink & { id: string; at: string; label: string; detail?: string; kind: "fill" | "decision" | "ledger" | "research" | "alert" };
type Observation = (ValuePoint | ChartEvent) & { time: number };
const noEvents: ChartEvent[] = [];
const noKinds: ChartEvent["kind"][] = [];
const eventHitRadius = 12;
// Each kind has a letter as well as a colour, as price charts letter their event
// icons, so a marker can be read without telling colours apart.
const eventKinds: Record<ChartEvent["kind"], { label: string; color: string; glyph: string }> = {
  ledger: { label: "Trades and cash flows", color: "var(--color-emerald-500)", glyph: "T" },
  fill: { label: "Paper fills", color: "var(--color-emerald-500)", glyph: "P" },
  decision: { label: "Decisions", color: "var(--color-amber-500)", glyph: "D" },
  research: { label: "Research", color: "var(--color-muted)", glyph: "R" },
  alert: { label: "Alerts", color: "var(--color-rose-500)", glyph: "!" },
};

// Most decision-relevant first. A group takes the colour of its leading kind, so a
// trade or an alert stays visible among many research items.
const kindOrder: ChartEvent["kind"][] = ["ledger", "fill", "decision", "alert", "research"];
type Marker = ChartEvent & { time: number };
export type MarkerGroup = { id: string; x: number; r: number; events: Marker[]; kind: ChartEvent["kind"] };
const markerRadius = (count: number) => count < 10 ? 6.5 : 8;

/** Markers whose dots would overlap at the current scale become one marker with
 * a count, the way chart and map libraries cluster dense points. Each group
 * sits at the mean position of its events; groups never overlap each other. */
export function groupMarkers(markers: Marker[], scaleX: (time: number) => number | null | undefined): MarkerGroup[] {
  const groups: { sum: number; events: Marker[] }[] = [];
  const center = (group: { sum: number; events: Marker[] }) => group.sum / group.events.length;
  for (const marker of markers) {
    const x = scaleX(marker.time);
    if (x == null || !Number.isFinite(x)) continue;
    let current = { sum: x, events: [marker] };
    while (groups.length) {
      const previous = groups[groups.length - 1];
      const gap = markerRadius(previous.events.length) + markerRadius(current.events.length) + 1;
      if (center(current) - center(previous) >= gap) break;
      groups.pop();
      current = { sum: previous.sum + current.sum, events: [...previous.events, ...current.events] };
    }
    groups.push(current);
  }
  return groups.map((group) => ({
    id: group.events.length === 1 ? group.events[0].id : `group:${group.events[0].id}`,
    x: center(group), r: markerRadius(group.events.length), events: group.events,
    kind: kindOrder.find((kind) => group.events.some((event) => event.kind === kind)) ?? group.events[0].kind,
  }));
}

/** "12 events · Alerts 3 · Research 9" */
export function groupSummary(events: ChartEvent[]) {
  const counts = kindOrder.flatMap((kind) => {
    const count = events.filter((event) => event.kind === kind).length;
    return count ? [`${eventKinds[kind].label} ${count}`] : [];
  });
  return [`${events.length} events`, ...counts].join(" · ");
}

function isGroup(item: Observation | MarkerGroup): item is MarkerGroup {
  return "events" in item;
}

function dated<T extends { at: string }>(items: T[]) {
  return items.map((item) => ({ ...item, time: Date.parse(item.at) }))
    .filter((item) => Number.isFinite(item.time)).sort((a, b) => a.time - b.time);
}

function description(item: Observation) {
  if (!("value" in item)) return item.label;
  return item.value == null ? "Value unavailable" : safeFormatCurrency(item.value, 2);
}

function PlotInteraction({ observations, markers, selected, bottom, readout, observationDate, onSelect, onSelectGroup }: {
  observations: Observation[];
  markers: Marker[];
  selected: Observation;
  bottom: number;
  readout: HTMLDivElement | null;
  observationDate: (item: Observation) => string;
  onSelect: (id: string) => void;
  onSelectGroup: (ids: string[]) => void;
}) {
  // Keep pointer state below the chart and activity list. Recharts' public
  // scales place annotations without registering hundreds of reference lines.
  const [hovered, setHovered] = useState<Observation | MarkerGroup | null>(null);
  // A finger pressed on the plot scrubs; vertical swipes still scroll the page.
  const scrubbing = useRef(false);
  const plot = usePlotArea();
  const invert = useXAxisInverseScale();
  const scaleX = useXAxisScale();
  const scaleY = useYAxisScale();
  if (!plot || !invert || !scaleX || !scaleY) return null;
  const { x, y, width, height } = plot;
  const groups = groupMarkers(markers, (time) => scaleX(time));
  const pick = (event: MouseEvent<SVGRectElement>): Observation | MarkerGroup => {
    const { relativeX, relativeY } = getRelativeCoordinate(event);
    const pointerX = x + relativeX;
    const time = Number(invert(pointerX));
    if (!Number.isFinite(time)) return observations[0];
    if (groups.length && Math.abs(relativeY - height) <= eventHitRadius) {
      const nearest = groups.reduce((best, group) =>
        Math.abs(group.x - pointerX) < Math.abs(best.x - pointerX) ? group : best);
      if (Math.abs(nearest.x - pointerX) <= Math.max(eventHitRadius, nearest.r)) {
        return nearest.events.length === 1 ? nearest.events[0] : nearest;
      }
    }
    return observations.reduce((nearest, item) =>
      Math.abs(item.time - time) < Math.abs(nearest.time - time) ? item : nearest);
  };
  const choose = (item: Observation | MarkerGroup) => {
    if (isGroup(item)) onSelectGroup(item.events.map((event) => event.id));
    else onSelect(item.id);
  };
  const active = hovered ?? selected;
  const activeX = isGroup(active) ? active.x : scaleX(active.time);
  const holdsActive = (group: MarkerGroup) => isGroup(active) ? active.id === group.id : group.events.some((event) => event.id === active.id);
  const markerY = scaleY(bottom);
  return <g onPointerLeave={() => setHovered(null)}>
    {readout && createPortal(isGroup(active) ? <>
      <strong className="min-w-0 truncate text-xl font-semibold tabular-nums">{groupSummary(active.events)}</strong>
      <time dateTime={active.events[0].at} className="shrink-0 text-sm text-muted">
        {observationDate(active.events[0])} – {observationDate(active.events[active.events.length - 1])}
      </time>
    </> : <>
      <strong className="min-w-0 truncate text-xl font-semibold tabular-nums">{description(active)}</strong>
      <time dateTime={active.at} className="shrink-0 text-sm text-muted">{observationDate(active)}</time>
    </>, readout)}
    <line x1={activeX} x2={activeX} y1={y} y2={y + height} stroke="var(--color-muted)" strokeDasharray="3 4" className="pointer-events-none" />
    {!isGroup(active) && "value" in active && active.value != null && <circle cx={activeX} cy={scaleY(active.value)} r={4.5}
      fill="var(--color-action)" stroke="var(--color-background)" strokeWidth={2} className="pointer-events-none" />}
    {groups.map((group) => {
      const single = group.events.length === 1;
      return <g key={group.id} pointerEvents="none" data-chart-group={single ? undefined : group.events.length}>
        <circle cx={group.x} cy={markerY} r={group.r} fill={eventKinds[group.kind].color} data-chart-event={single ? group.id : undefined}
          pointerEvents="none" stroke={holdsActive(group) ? "var(--color-foreground)" : "var(--color-background)"} strokeWidth={holdsActive(group) ? 2 : 1} />
        <text x={group.x} y={markerY} textAnchor="middle" dominantBaseline="central" fontSize={9} fontWeight={700}
          fill="var(--color-background)">{single ? eventKinds[group.kind].glyph : group.events.length > 99 ? "99+" : group.events.length}</text>
      </g>;
    })}
    <rect x={x} y={y} width={width} height={height + eventHitRadius} fill="transparent"
    className={hovered && !("value" in hovered) ? "cursor-pointer" : "cursor-crosshair"}
    data-chart-plot
    onPointerDown={(event) => {
      if (event.pointerType !== "touch") return;
      scrubbing.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
      setHovered(pick(event));
    }}
    onPointerMove={(event) => { if (event.pointerType !== "touch" || scrubbing.current) setHovered(pick(event)); }}
    onPointerUp={(event) => {
      if (event.pointerType !== "touch" || !scrubbing.current) return;
      scrubbing.current = false;
      setHovered(null);
      choose(pick(event));
    }}
    onPointerCancel={() => { scrubbing.current = false; setHovered(null); }}
    onClick={(event) => { setHovered(null); choose(pick(event)); }} />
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

export default function CapturedValueChart({ label, points, events = noEvents, eventsLabel = "Actions and decisions", calendarDates = false, collapseEvents = false, reference, initiallyHidden = noKinds }: {
  label: string; points: ValuePoint[]; events?: ChartEvent[]; eventsLabel?: string; calendarDates?: boolean; collapseEvents?: boolean; reference?: ReferenceSeries;
  /** Kinds left off until chosen, for a caller whose events are mostly one numerous, less decisive kind. */
  initiallyHidden?: ChartEvent["kind"][];
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [readout, setReadout] = useState<HTMLDivElement | null>(null);
  const [hiddenKinds, setHiddenKinds] = useState<Set<ChartEvent["kind"]>>(() => new Set(initiallyHidden));
  const [eventSearch, setEventSearch] = useState("");
  // Events of one grouped marker, listed below the chart after it is chosen.
  const [group, setGroup] = useState<string[] | null>(null);
  // Unset until the list is opened or closed: then the caller's default holds.
  const [listOpen, setListOpen] = useState<boolean | null>(null);
  const list = useRef<HTMLDetailsElement>(null);
  useEffect(() => { if (group) list.current?.scrollIntoView?.({ block: "nearest" }); }, [group]);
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
  function selectFromPlot(id: string) {
    setGroup(null);
    setSelectedId(id);
  }
  function selectGroup(ids: string[]) {
    setGroup(ids);
    setSelectedId(ids[ids.length - 1]);
    setListOpen(true);
  }
  const groupIds = group && new Set(group);
  const listed = groupIds ? visibleMarkers.filter((event) => groupIds.has(event.id)) : visibleMarkers;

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
          <span aria-hidden="true" className="inline-grid size-4 place-items-center rounded-full text-[9px] font-bold text-background"
            style={{ backgroundColor: info.color }}>{info.glyph}</span>
          {info.label} <span className="tabular-nums text-muted">{markers.filter((marker) => marker.kind === kind).length}</span>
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
            <PlotInteraction observations={marks} markers={visibleMarkers} selected={selected} bottom={bottom} readout={readout} observationDate={observationDate} onSelect={selectFromPlot} onSelectGroup={selectGroup} />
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
    {markers.length > 0 && <details ref={list} open={listOpen ?? !(collapseEvents && values.length > 0)} onToggle={(event) => setListOpen(event.currentTarget.open)}
      className="border-t border-line pt-2 text-sm">
      <summary className="cursor-pointer text-muted">{eventsLabel} ({listed.length} of {markers.length})</summary>
      {group && listed.length > 0 && <p className="mt-2 flex flex-wrap items-baseline gap-x-3 text-muted">
        <span>{groupSummary(listed)}, {eventDate.format(listed[0].time)} – {eventDate.format(listed[listed.length - 1].time)}</span>
        <button type="button" className="text-action underline" onClick={() => setGroup(null)}>Show all events</button>
      </p>}
      <ol className="mt-2 max-h-56 divide-y divide-line overflow-auto">
        {[...listed].reverse().map((event) => <li key={event.id}>
          <button type="button" onClick={() => selectObservation(event.id)} aria-pressed={event.id === selected.id}
            className="grid w-full gap-1 px-2 py-2 text-left hover:bg-panel aria-pressed:border-l-2 aria-pressed:border-action md:grid-cols-[minmax(0,1fr)_auto] md:gap-4">
            <span className="min-w-0 [overflow-wrap:anywhere]"><span style={{ color: eventKinds[event.kind].color }}>{eventKinds[event.kind].label}</span>{" · "}{event.label}</span>
            <time dateTime={event.at} className="text-xs text-muted">{eventDate.format(event.time)}</time>
          </button>
        </li>)}
      </ol>
      {listed.length === 0 && <p className="mt-2 text-muted">No events match these filters. Change the selected types or search.</p>}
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
