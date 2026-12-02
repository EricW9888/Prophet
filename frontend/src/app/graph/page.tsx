"use client";

import { labelText } from "@/lib/formatting";
import { type SetStateAction, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import * as d3 from "d3";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { Maximize2, PanelRightClose, PanelRightOpen, RotateCcw, Search, ZoomIn, ZoomOut } from "lucide-react";
import { GraphEdgeGlyph, GraphNodeGlyph, getNodeStyle } from "@/components/GraphGlyphs";
import { GraphConnectionSelect } from "@/components/GraphConnectionSelect";
import RecordFields from "@/components/RecordFields";
import GraphNodeNavigator from "@/components/GraphNodeNavigator";
import BusinessMapSummary from "@/components/BusinessMapSummary";
import GraphMetricSummary from "@/components/GraphMetricSummary";
import HintMarker from "@/components/HintMarker";
import { graphLabelCandidates } from "@/lib/graph-labels";
import { filterGraphView } from "@/lib/graph-view";
import AppNav from "@/components/AppNav";
import WorkspaceDivider, { useWorkspacePane } from "@/components/WorkspaceDivider";
import WorkspaceState, { WorkspaceSkeleton } from "@/components/WorkspaceState";
import SourceProvenanceLinks from "@/components/SourceProvenanceLinks";
import SourcePassage from "@/components/SourcePassage";
import {
  apiFetch,
  AgentTurn,
  AgentTurnJob,
  GraphNeighborhood,
  GraphNodeDetail,
  GraphSearchResult,
  GraphStats,
  GraphWebEdge,
  GraphWebNode,
} from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";
import { CENTER_X, CENTER_Y, HEIGHT, WIDTH, nodeVisualRadius, type PositionedNode } from "@/lib/graph-layout-geometry";
import { graphEdgeLayers } from "@/lib/graph-edge-layers";
import type { GraphLayoutRequest } from "@/lib/graph-layout";
import { useGraphCamera } from "@/lib/use-graph-camera";

type GraphViewBox = {
  x: number;
  y: number;
  width: number;
  height: number;
};
type GraphMode = "portfolio" | "all" | "focused";

const INSPECTOR_DEFAULT_WIDTH = 420;
const DEFAULT_GRAPH_VIEW_BOX: GraphViewBox = { x: 0, y: 0, width: WIDTH, height: HEIGHT };
const DEFAULT_GRAPH_LAYOUT_TARGET_ASPECT = WIDTH / HEIGHT;
const NODE_DRAG_THRESHOLD_PX = 6;
const FOCUSED_NEIGHBORHOOD_DEPTH = 2;
const FOCUSED_NEIGHBORHOOD_LIMIT = 56;
const HIDDEN_DETAIL_PROPERTY_KEYS = new Set([
  "portfolio_significance",
  "profile_summary",
  "profile_business_model",
  "profile_updated_at",
  "why_in_graph",
  "linked_holdings",
  "linked_companies",
  "portfolio_mechanism",
  "portfolio_mechanism_status",
  "affected_holdings",
  "next_test",
]);

function graphViewBoxForViewport(width: number, height: number): GraphViewBox {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return DEFAULT_GRAPH_VIEW_BOX;
  }
  const viewportAspect = width / height;
  const layoutAspect = WIDTH / HEIGHT;
  if (viewportAspect < layoutAspect) {
    const logicalWidth = HEIGHT * viewportAspect;
    return {
      x: (WIDTH - logicalWidth) / 2,
      y: 0,
      width: logicalWidth,
      height: HEIGHT,
    };
  }
  const logicalHeight = WIDTH / viewportAspect;
  return {
    x: 0,
    y: (HEIGHT - logicalHeight) / 2,
    width: WIDTH,
    height: logicalHeight,
  };
}

function graphLayoutTargetAspect(viewBox: GraphViewBox): number {
  return viewBox.width / viewBox.height;
}

function formatCount(value: number): string {
  return new Intl.NumberFormat("en-US").format(value);
}

function graphEdgeIdentity(edge: GraphWebEdge): string {
  return [
    edge.id,
    edge.source_key,
    edge.target_key,
    edge.relationship_type,
  ].join(":");
}

function propertyText(value: unknown): string | null {
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return null;
}

function propertyList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.map((item) => String(item).trim()).filter(Boolean);
}

function isSystemDiagnosticNode(node: GraphWebNode) {
  return node.layer === "system";
}

function layerLabel(layer: string) {
  if (layer === "operating") return "operating memory";
  if (layer === "source") return "source";
  if (layer === "system") return "internal system";
  return "knowledge";
}

function nodeTypeLabel(nodeType: string) {
  if (nodeType === "fact") return "Fact";
  if (nodeType === "claim") return "Claim";
  if (nodeType === "event") return "Event";
  if (nodeType === "entity") return "Entity";
  if (nodeType === "position") return "Position";
  if (nodeType === "theme") return "Theme";
  if (nodeType === "source_item") return "Research note";
  if (nodeType === "source") return "Source";
  if (nodeType === "conclusion") return "Conclusion";
  if (nodeType === "lesson") return "Lesson";
  if (nodeType === "fundamental_metric") return "Fundamental metric";
  if (nodeType === "market_setup_signal") return "Market setup";
  if (nodeType === "review_item") return "Review signal";
  if (nodeType === "shadow_experiment") return "Shadow run";
  if (nodeType === "experiment_result") return "Result";
  if (nodeType === "coverage_map") return "Coverage status";
  if (nodeType === "raw_evidence") return "Raw evidence";
  return nodeType.replaceAll("_", " ");
}

function citationOriginClasses(kind?: string | null) {
  const normalized = (kind ?? "").toLowerCase();
  if (["email", "disclosure"].includes(normalized)) {
    return "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/30 dark:text-emerald-300";
  }
  if (["discovery", "automation"].includes(normalized)) {
    return "border-sky-300 bg-sky-50 text-sky-700 dark:border-sky-800 dark:bg-sky-950/30 dark:text-sky-300";
  }
  if (["manual", "chat"].includes(normalized)) {
    return "border-sky-300 bg-sky-50 text-sky-700 dark:border-sky-800 dark:bg-sky-950/30 dark:text-sky-300";
  }
  return "border-slate-300 bg-slate-50 text-slate-600 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300";
}

function humanizeGraphError(error: unknown) {
  const raw = error instanceof Error ? error.message : String(error || "");
  if (!raw || raw === "Failed to fetch") {
    return "Prophet is reconnecting to the backend. Keeping your last saved knowledge view on screen.";
  }
  if (raw.includes("Failed to fetch")) {
    return "Prophet lost the backend connection for a moment. Keeping your last saved knowledge view on screen.";
  }
  if (raw.includes("graph_node_not_found")) {
    return "There is not enough saved knowledge yet to open this node cleanly.";
  }
  return raw;
}

function nodeTypeSortOrder(nodeType: string) {
  const orderedTypes = [
    "portfolio",
    "position",
    "entity",
    "theme",
    "conclusion",
    "lesson",
    "fundamental_metric",
    "market_setup_signal",
    "claim",
    "fact",
    "event",
    "source",
    "source_item",
    "review_item",
    "raw_evidence",
    "unresolved_question",
    "shadow_experiment",
    "experiment_result",
    "coverage_map",
  ];
  const index = orderedTypes.indexOf(nodeType);
  return index === -1 ? orderedTypes.length + 1 : index;
}

function makeNodeAskPrompt(node: GraphNodeDetail) {
  return `Analyze this graph node in context: ${node.label}. Explain what it means, why it matters, how it connects to my portfolio or current theses, the strongest support and contradiction around it, and what I should watch next.`;
}

function makeEdgeAskPrompt(edge: GraphWebEdge, nodeByKey: Record<string, PositionedNode>) {
  const source = nodeByKey[edge.source_key];
  const target = nodeByKey[edge.target_key];
  const sourceLabel = source?.label ?? edge.source_key;
  const targetLabel = target?.label ?? edge.target_key;
  const sourceClaim = edge.supporting_claim_id ? ` Inspect the source-attributed claim ${edge.supporting_claim_id} and its original evidence; distinguish its assertion from independently verified facts.` : "";
  return `Explain this graph connection: ${sourceLabel} ${edge.relationship_type.replaceAll("_", " ")} ${targetLabel}. Why does this relationship matter, what evidence supports it, what could weaken it, and what are the portfolio implications?${sourceClaim}`;
}

export default function GraphPage() {
  return <Suspense fallback={<><AppNav active="knowledge" /><main className="workspace-frame py-6"><WorkspaceSkeleton label="Loading knowledge" rows={4} /></main></>}><GraphWorkspace /></Suspense>;
}

function GraphWorkspace() {
  // Deep link from other screens (for example a holding in Positions) opens
  // that subject's neighborhood on the map instead of the full list.
  const linkParams = useSearchParams();
  const linkedType = linkParams.get("node_type");
  const linkedId = linkParams.get("node_id");
  const linkedFocus = linkedType && linkedId && /^[a-z_]+$/.test(linkedType) ? { nodeType: linkedType, nodeId: linkedId } : null;
  const [holdingSubjects, setHoldingSubjects] = useState<{ position_id: string; entity_id: string; ticker: string; name: string; has_profile: boolean }[] | null>(null);
  const [holdingsError, setHoldingsError] = useState(false);
  const [knowledgeQuery, setKnowledgeQuery] = useState("");
  // The last search that finished. Results show only while it matches the
  // query in the box; until then the search is in progress.
  const [settledSearch, setSettledSearch] = useState<{ query: string; results: GraphSearchResult[]; error: string | null } | null>(null);
  const searchQuery = knowledgeQuery.trim();
  const currentSearch = settledSearch?.query === searchQuery ? settledSearch : null;
  const knowledgeResults = currentSearch?.results ?? [];
  const knowledgeSearchError = currentSearch?.error ?? null;
  const knowledgeSearching = searchQuery.length >= 2 && !currentSearch;
  const [graphStats, setGraphStats] = useState<GraphStats | null>(null);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<GraphNodeDetail | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [graph, setGraph] = useState<GraphNeighborhood | null>(null);
  const [graphMode, setGraphMode] = useState<GraphMode>("all");
  const [showMap, setShowMap] = useState(() => Boolean(linkedFocus));
  const [showSystemNodes, setShowSystemNodes] = useState(false);
  const [showUnconnectedNodes, setShowUnconnectedNodes] = useState(false);
  const [activeNodeTypes, setActiveNodeTypes] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [graphNotice, setGraphNotice] = useState<string | null>(null);
  const [hoveredNodeKey, setHoveredNodeKey] = useState<string | null>(null);
  const [hoveredEdgeId, setHoveredEdgeId] = useState<string | null>(null);

  // Layout Stability: Persistent coordinate map to prevent 'rebuilding' jumps
  const nodePositionsRef = useRef<Map<string, { x: number; y: number; vx?: number; vy?: number }>>(new Map());
  const manualNodePositionsRef = useRef<Record<string, { x: number; y: number }>>({});
  // Pinned positions as of the last finished drag or reset, for rendering.
  // During a drag the node state itself moves the node.
  const [manualPositions, setManualPositions] = useState<Record<string, { x: number; y: number }>>({});
  const selectionGenerationRef = useRef(0);
  const graphRequestRef = useRef<AbortController | null>(null);
  const inspector = useWorkspacePane("knowledge-inspector", INSPECTOR_DEFAULT_WIDTH);
  const setInspectorOpen = inspector.setOpen;
  const [detailError, setDetailError] = useState<string | null>(null);
  const [graphAskJob, setGraphAskJob] = useState<AgentTurnJob | null>(null);
  const [graphAskResult, setGraphAskResult] = useState<AgentTurn | null>(null);
  const [graphAskError, setGraphAskError] = useState<string | null>(null);
  const [graphAskTargetLabel, setGraphAskTargetLabel] = useState<string | null>(null);
  const [graphAskContext, setGraphAskContext] = useState<"node" | "edge" | null>(null);
  const [graphAskUserPrompt, setGraphAskUserPrompt] = useState("");
  const [showSystemCitations, setShowSystemCitations] = useState(false);
  // A new selection starts a fresh question and hides the previous subject's
  // system citations (React: adjust state while rendering, not in an effect).
  const selectionIdentity = `${selectedKey ?? ""}|${selectedEdgeId ?? ""}`;
  const [askSelection, setAskSelection] = useState(selectionIdentity);
  if (askSelection !== selectionIdentity) {
    setAskSelection(selectionIdentity);
    setGraphAskJob(null);
    setGraphAskResult(null);
    setGraphAskError(null);
    setGraphAskTargetLabel(null);
    setGraphAskContext(null);
    setGraphAskUserPrompt("");
  }
  const [citationDetailId, setCitationDetailId] = useState(selectedDetail?.id);
  if (citationDetailId !== selectedDetail?.id) {
    setCitationDetailId(selectedDetail?.id);
    setShowSystemCitations(false);
  }
  const [nodes, setNodes] = useState<PositionedNode[]>([]);
  const [layoutGraph, setLayoutGraph] = useState<GraphNeighborhood | null>(null);
  const [layoutError, setLayoutError] = useState<{ graph: GraphNeighborhood; message: string } | null>(null);
  const hasGraphSurface = graph !== null;
  const graphRef = useRef<GraphNeighborhood | null>(null);
  const graphViewportRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const containerRef = useRef<SVGGElement>(null);
  const renderedNodesRef = useRef<PositionedNode[]>([]);
  const [layoutNonce, setLayoutNonce] = useState(0);
  const [graphViewBox, setGraphViewBox] = useState<GraphViewBox>(DEFAULT_GRAPH_VIEW_BOX);
  const graphViewBoxRef = useRef<GraphViewBox>(DEFAULT_GRAPH_VIEW_BOX);
  const layoutTargetAspectRef = useRef(DEFAULT_GRAPH_LAYOUT_TARGET_ASPECT);

  const activeNodeDragRef = useRef<{
    key: string;
    pointerId: number;
    dx: number;
    dy: number;
    startClientX: number;
    startClientY: number;
    nodeType: string;
    nodeId: string;
  } | null>(null);
  const isDraggingNodeRef = useRef(false);
  const clearGraphHover = useCallback(() => {
    setHoveredNodeKey(null);
    setHoveredEdgeId(null);
  }, []);
  const { transformRef: viewTransformRef, zoomRef, detailZoom } = useGraphCamera(
    svgRef, containerRef, hasGraphSurface && showMap, clearGraphHover,
  );
  // The camera lives in a ref so panning does not re-render the map. A hover
  // preview takes a snapshot of it when the hover starts; any camera movement
  // clears the hover, so the snapshot stays accurate.
  const [hoverCamera, setHoverCamera] = useState({ x: 0, y: 0, k: 1 });
  const hoverNode = useCallback((action: SetStateAction<string | null>) => {
    if (typeof action === "string") setHoverCamera({ ...viewTransformRef.current });
    setHoveredNodeKey(action);
  }, [viewTransformRef]);
  const hoverEdge = useCallback((action: SetStateAction<string | null>) => {
    if (typeof action === "string") setHoverCamera({ ...viewTransformRef.current });
    setHoveredEdgeId(action);
  }, [viewTransformRef]);

  const toSvgPoint = useCallback((clientX: number, clientY: number) => {
    if (!svgRef.current) return { x: CENTER_X, y: CENTER_Y };
    const rect = svgRef.current.getBoundingClientRect();
    const viewBox = graphViewBoxRef.current;
    return {
      x: viewBox.x + ((clientX - rect.left) / rect.width) * viewBox.width,
      y: viewBox.y + ((clientY - rect.top) / rect.height) * viewBox.height,
    };
  }, []);

  const toGraphPoint = useCallback((clientX: number, clientY: number) => {
    const point = toSvgPoint(clientX, clientY);
    const transform = viewTransformRef.current;
    return {
      x: (point.x - transform.x) / transform.k,
      y: (point.y - transform.y) / transform.k,
    };
  }, [toSvgPoint, viewTransformRef]);

  const viewportAnchor = useCallback(() => {
    return { x: CENTER_X, y: CENTER_Y };
  }, []);

  const adjustZoom = useCallback((newK: number, centerX: number, centerY: number) => {
    if (!svgRef.current || !zoomRef.current) return;
    const svg = d3.select(svgRef.current);
    // Scale around the point (centerX, centerY)
    svg.transition().duration(250).call(
      zoomRef.current.transform,
      d3.zoomIdentity
        .translate(centerX, centerY)
        .scale(newK)
        .translate(-centerX, -centerY)
    );
  }, [zoomRef]);

  const fitNodesToViewport = useCallback((targetNodes: PositionedNode[], animate = false) => {
    if (!targetNodes.length || !svgRef.current) return;
    const positioned = targetNodes.filter((n): n is PositionedNode & { x: number; y: number } => Number.isFinite(n.x) && Number.isFinite(n.y));
    if (!positioned.length) return;

    const firstRadius = nodeVisualRadius(positioned[0], { selected: false, compare: false });
    let minX = positioned[0].x - firstRadius;
    let maxX = positioned[0].x + firstRadius;
    let minY = positioned[0].y - firstRadius;
    let maxY = positioned[0].y + firstRadius;
    for (const n of positioned) {
      const radius = nodeVisualRadius(n, { selected: false, compare: false });
      minX = Math.min(minX, n.x - radius); maxX = Math.max(maxX, n.x + radius);
      minY = Math.min(minY, n.y - radius); maxY = Math.max(maxY, n.y + radius);
    }

    const viewBox = graphViewBoxRef.current;
    const padding = Math.min(120, Math.max(64, Math.min(viewBox.width, viewBox.height) * 0.045));
    const spanX = Math.max(maxX - minX, 100);
    const spanY = Math.max(maxY - minY, 100);
    const availableWidth = Math.max(100, viewBox.width - padding * 2);
    const availableHeight = Math.max(100, viewBox.height - padding * 2);
    const scale = Math.max(0.08, Math.min(3.5, Math.min(availableWidth / spanX, availableHeight / spanY)));
    const viewportCenterX = viewBox.x + viewBox.width / 2;
    const viewportCenterY = viewBox.y + viewBox.height / 2;

    const nextTransform = d3.zoomIdentity
      .translate(
        viewportCenterX - ((minX + maxX) / 2) * scale,
        viewportCenterY - ((minY + maxY) / 2) * scale,
      )
      .scale(scale);

    const nextViewTransform = { x: nextTransform.x, y: nextTransform.y, k: nextTransform.k };
    viewTransformRef.current = nextViewTransform;

    if (zoomRef.current) {
      const svg = d3.select(svgRef.current).interrupt();
      if (animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        svg.transition().duration(180).call(zoomRef.current.transform, nextTransform);
      } else {
        svg.call(zoomRef.current.transform, nextTransform);
      }
    } else {
      d3.select(containerRef.current).attr("transform", nextTransform.toString());
    }
  }, [viewTransformRef, zoomRef]);

  useEffect(() => {
    const viewport = graphViewportRef.current;
    if (!viewport) return;

    let animationFrame = 0;
    let initialFit = hasGraphSurface;
    let offsetFrame = 0;
    const updateCanvasOffset = () => {
      const offset = `${Math.ceil(viewport.getBoundingClientRect().top + window.scrollY)}px`;
      if (viewport.style.getPropertyValue("--knowledge-canvas-top") !== offset) {
        viewport.style.setProperty("--knowledge-canvas-top", offset);
      }
      layoutTargetAspectRef.current = graphLayoutTargetAspect(graphViewBoxForViewport(viewport.clientWidth, viewport.clientHeight));
    };
    const scheduleCanvasOffset = () => {
      cancelAnimationFrame(offsetFrame);
      offsetFrame = requestAnimationFrame(updateCanvasOffset);
    };
    // Measure the actual toolbar/header footprint rather than assuming a fixed
    // number of rows. Expanded controls and wrapped labels may change it.
    updateCanvasOffset();
    const controlsObserver = new ResizeObserver(scheduleCanvasOffset);
    const panel = viewport.parentElement?.parentElement;
    if (panel) controlsObserver.observe(panel);
    window.addEventListener("resize", scheduleCanvasOffset);
    const resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect) return;
      const nextViewBox = graphViewBoxForViewport(rect.width, rect.height);
      const current = graphViewBoxRef.current;
      const changed =
        Math.abs(current.x - nextViewBox.x) > 0.5 ||
        Math.abs(current.y - nextViewBox.y) > 0.5 ||
        Math.abs(current.width - nextViewBox.width) > 0.5 ||
        Math.abs(current.height - nextViewBox.height) > 0.5;
      if (changed) {
        graphViewBoxRef.current = nextViewBox;
        setGraphViewBox(nextViewBox);
        // A pane resize changes the camera. It must not recompute the world
        // layout or take away the user's current pan and zoom.
        layoutTargetAspectRef.current = graphLayoutTargetAspect(nextViewBox);
      }
      if (initialFit) {
        initialFit = false;
        animationFrame = requestAnimationFrame(() => fitNodesToViewport(renderedNodesRef.current));
      }
    });
    resizeObserver.observe(viewport);
    return () => {
      cancelAnimationFrame(animationFrame);
      resizeObserver.disconnect();
      controlsObserver.disconnect();
      cancelAnimationFrame(offsetFrame);
      window.removeEventListener("resize", scheduleCanvasOffset);
    };
  }, [fitNodesToViewport, hasGraphSurface, showMap]);

  const handleNodePointerDown = useCallback(
    (event: React.PointerEvent<SVGGElement>, node: PositionedNode) => {
      event.stopPropagation();
      const pointer = toGraphPoint(event.clientX, event.clientY);
      isDraggingNodeRef.current = false;
      activeNodeDragRef.current = {
        key: node.key,
        pointerId: event.pointerId,
        dx: pointer.x - (node.x ?? 0),
        dy: pointer.y - (node.y ?? 0),
        startClientX: event.clientX,
        startClientY: event.clientY,
        nodeType: node.node_type,
        nodeId: node.id,
      };
      graphViewportRef.current?.setPointerCapture(event.pointerId);
    },
    [toGraphPoint],
  );

  const loadInventory = useCallback(async (signal: AbortSignal) => {
    await Promise.allSettled([
      apiFetch<NonNullable<typeof holdingSubjects>>("/graph/holding-subjects", { signal }).then((holdings) => {
        if (!signal.aborted) { setHoldingSubjects(holdings); setHoldingsError(false); }
      }, () => { if (!signal.aborted) setHoldingsError(true); }),
      apiFetch<GraphStats>("/graph/stats", { signal }).then((stats) => {
        if (!signal.aborted) setGraphStats(stats);
      }),
    ]);
  }, []);

  useEffect(() => {
    const query = searchQuery;
    if (query.length < 2) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      void apiFetch<GraphSearchResult[]>(
        `/graph/search?query=${encodeURIComponent(query)}&limit=12`,
        { signal: controller.signal },
      )
        .then((results) => { if (!controller.signal.aborted) setSettledSearch({ query, results, error: null }); })
        .catch(() => { if (!controller.signal.aborted) setSettledSearch({ query, results: [], error: "Knowledge search could not finish. Change the query to retry; this is not an empty-result check." }); });
    }, 250);
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [searchQuery]);

  const loadDetail = useCallback(async (nodeType: string, nodeId: string, generation: number) => {
    setDetailLoading(true);
    setDetailError(null);
    try {
      const detail = await apiFetch<GraphNodeDetail>(`/graph/nodes/${nodeType}/${nodeId}`);
      if (generation !== selectionGenerationRef.current) return;
      setSelectedDetail(detail);
    } catch (err) {
      if (generation === selectionGenerationRef.current) setDetailError(humanizeGraphError(err));
    } finally {
      if (generation === selectionGenerationRef.current) setDetailLoading(false);
    }
  }, []);

  // Fetches a view and applies it when it arrives. The first view loads with
  // the page already in its loading state; loadGraph below is for later views.
  const fetchGraph = useCallback((
    mode: GraphMode,
    includeSystem: boolean,
    focus?: { nodeType: string; nodeId: string },
  ) => {
    if (mode === "focused" && !focus) return Promise.resolve();
    graphRequestRef.current?.abort();
    const request = new AbortController();
    graphRequestRef.current = request;
    const path = focus
      ? `/graph/neighborhood/${focus.nodeType}/${focus.nodeId}?depth=${FOCUSED_NEIGHBORHOOD_DEPTH}&limit=${FOCUSED_NEIGHBORHOOD_LIMIT}&include_system=${includeSystem}`
      : `/graph/workspace?scope=${mode === "all" ? "expanded" : "portfolio"}&include_system=${includeSystem}`;
    return apiFetch<GraphNeighborhood | null>(path, { signal: request.signal }).then((next) => {
      if (request.signal.aborted) return;
      graphRef.current = next;
      setGraph(next);
      setGraphMode(mode);
      setShowSystemNodes(includeSystem);
      const generation = ++selectionGenerationRef.current;
      setSelectedKey(mode === "all" ? null : next?.root_key ?? null);
      setSelectedDetail(null);
      setSelectedEdgeId(null);
      setDetailError(null);
      setDetailLoading(false);
      const root = next?.nodes.find((node) => node.key === next.root_key);
      if (root && mode !== "all") void loadDetail(root.node_type, root.id, generation);
    }, (err) => {
      if (request.signal.aborted) return;
      const message = humanizeGraphError(err);
      if (graphRef.current) setGraphNotice(message);
      else setError(message);
    }).finally(() => {
      if (!request.signal.aborted) setLoading(false);
    });
  }, [loadDetail]);

  const loadGraph = useCallback((
    mode: GraphMode,
    includeSystem: boolean,
    focus?: { nodeType: string; nodeId: string },
  ) => {
    if (mode === "focused" && !focus) return Promise.resolve();
    setLoading(true);
    setError(null);
    setGraphNotice(null);
    return fetchGraph(mode, includeSystem, focus);
  }, [fetchGraph]);

  const openGraph = useCallback((nodeType: string, nodeId: string) => (
    loadGraph("focused", showSystemNodes, { nodeType, nodeId })
  ), [loadGraph, showSystemNodes]);

  useEffect(() => {
    const inventory = new AbortController();
    if (linkedType && linkedId && /^[a-z_]+$/.test(linkedType)) {
      void fetchGraph("focused", false, { nodeType: linkedType, nodeId: linkedId });
    } else {
      void fetchGraph("all", false);
    }
    void loadInventory(inventory.signal);
    return () => {
      graphRequestRef.current?.abort();
      inventory.abort();
      selectionGenerationRef.current += 1;
    };
  }, [fetchGraph, linkedId, linkedType, loadInventory]);

  useEffect(() => {
    if (!graphAskJob || !["queued", "running"].includes(graphAskJob.status)) {
      return;
    }
    const interval = window.setInterval(() => {
      void apiFetch<AgentTurnJob>(`/agent/turn-jobs/${graphAskJob.job_id}`)
        .then((job) => {
          setGraphAskJob(job);
          if (job.status === "completed") {
            setGraphAskResult(job.result ?? null);
          } else if (job.status === "error") {
            setGraphAskError(job.error || "Unable to complete the graph analysis.");
          }
        })
        .catch((err) => {
          setGraphAskError(err instanceof Error ? err.message : "Unable to refresh graph analysis.");
        });
    }, 1200);
    return () => window.clearInterval(interval);
  }, [graphAskJob]);


  const activeGraph = graph;
  const activeRootKey = activeGraph?.root_key ?? null;

  const availableNodeTypes = useMemo(() => {
    if (!activeGraph) {
      return [] as Array<{ type: string; count: number }>;
    }
    const counts = new Map<string, number>();
    for (const node of activeGraph.nodes) {
      if (!showSystemNodes && isSystemDiagnosticNode(node)) {
        continue;
      }
      counts.set(node.node_type, (counts.get(node.node_type) ?? 0) + 1);
    }
    return Array.from(counts.entries())
      .sort((a, b) => nodeTypeSortOrder(a[0]) - nodeTypeSortOrder(b[0]) || b[1] - a[1])
      .map(([type, count]) => ({ type, count }));
  }, [activeGraph, showSystemNodes]);

  const toggleNodeTypeFilter = useCallback((nodeType: string) => {
    setActiveNodeTypes((current) => {
      if (current.length === 0) {
        return [nodeType];
      }
      if (current.includes(nodeType)) {
        const next = current.filter((value) => value !== nodeType);
        return next.length === 0 ? [] : next;
      }
      return [...current, nodeType].sort((a, b) => nodeTypeSortOrder(a) - nodeTypeSortOrder(b));
    });
  }, []);

  const graphView = useMemo(() => activeGraph ? filterGraphView(activeGraph, {
    includeSystem: showSystemNodes, nodeTypes: activeNodeTypes, showUnconnected: showUnconnectedNodes,
  }) : null, [activeGraph, activeNodeTypes, showSystemNodes, showUnconnectedNodes]);
  const visibleGraph = graphView?.graph ?? null;
  const visibleNodeCount = visibleGraph?.nodes.length ?? 0;
  const visibleEdgeCount = visibleGraph?.edges.length ?? 0;
  const modeLabel = graphMode === "all" ? "Research map" : graphMode === "focused" ? "Focused neighborhood" : "Holdings lens";

  // The bounded physics run must not block pan, navigation or the inspector.
  useEffect(() => {
    if (!showMap || !visibleGraph?.nodes.length) return;
    const worker = new Worker(new URL("../../lib/graph-layout.worker.ts", import.meta.url), { type: "module" });
    worker.onmessage = ({ data }: MessageEvent<PositionedNode[]>) => {
      for (const node of data) {
        nodePositionsRef.current.set(node.key, { x: node.x ?? CENTER_X, y: node.y ?? CENTER_Y, vx: 0, vy: 0 });
      }
      renderedNodesRef.current = data;
      setNodes(data);
      setLayoutGraph(visibleGraph);
      setLayoutError(null);
      fitNodesToViewport(data);
    };
    worker.onerror = (event) => {
      event.preventDefault();
      setLayoutError({ graph: visibleGraph, message: "The graph data loaded, but its layout could not be drawn." });
    };
    worker.postMessage({
      graph: visibleGraph,
      positions: nodePositionsRef.current,
      manual: manualNodePositionsRef.current,
      targetAspect: layoutTargetAspectRef.current,
    } satisfies GraphLayoutRequest);
    return () => worker.terminate();
  }, [fitNodesToViewport, layoutNonce, visibleGraph, showMap]);

  const layoutPending = Boolean(visibleGraph?.nodes.length && layoutGraph !== visibleGraph);
  const activeLayoutError = layoutError?.graph === visibleGraph ? layoutError?.message : null;

  const displayedNodes = useMemo(
    () =>
      (layoutGraph === visibleGraph ? nodes : []).map((node) => {
        const manual = manualPositions[node.key];
        return manual ? { ...node, x: manual.x, y: manual.y, fx: manual.x, fy: manual.y } : node;
      }),
    [manualPositions, nodes, layoutGraph, visibleGraph],
  );

  const nodeByKey = useMemo(() => {
    const map: Record<string, PositionedNode> = {};
    for (const n of displayedNodes) {
      map[n.key] = n;
    }
    return map;
  }, [displayedNodes]);
  const selectedNode = selectedKey ? nodeByKey[selectedKey] ?? null : null;
  const displayedEdges = useMemo(() => visibleGraph?.edges ?? [], [visibleGraph]);
  const edgeLayers = useMemo(
    () => graphEdgeLayers(displayedEdges, nodeByKey, graphEdgeIdentity, { selectedKey, selectedEdgeId, hoveredEdgeId }),
    [displayedEdges, nodeByKey, selectedKey, selectedEdgeId, hoveredEdgeId],
  );
  const activeEdge = useMemo(
    () => displayedEdges.find((edge) => graphEdgeIdentity(edge) === selectedEdgeId) ?? null,
    [displayedEdges, selectedEdgeId],
  );
  const hoverPreview = useMemo(() => {
    const toViewportPercent = (x: number, y: number) => {
      const camera = hoverCamera;
      const transformedX = x * camera.k + camera.x;
      const transformedY = y * camera.k + camera.y;
      const horizontalPercent = ((transformedX - graphViewBox.x) / graphViewBox.width) * 100;
      const verticalPercent = ((transformedY - graphViewBox.y) / graphViewBox.height) * 100;
      return {
        left: `clamp(152px, ${horizontalPercent}%, calc(100% - 152px))`,
        top: `clamp(96px, ${verticalPercent}%, calc(100% - 132px))`,
      };
    };

    if (hoveredNodeKey) {
      const node = nodeByKey[hoveredNodeKey];
      if (!node || !Number.isFinite(node.x) || !Number.isFinite(node.y)) {
        return null;
      }
      return {
        kind: "node",
        title: node.label,
        eyebrow: `${nodeTypeLabel(node.node_type)} · ${layerLabel(node.layer)}`,
        detail: node.subtitle ?? `${node.degree ?? 0} graph connections`,
        ...toViewportPercent(node.x ?? CENTER_X, node.y ?? CENTER_Y),
      };
    }

    if (hoveredEdgeId) {
      const edge = displayedEdges.find((candidate) => graphEdgeIdentity(candidate) === hoveredEdgeId);
      const source = edge ? nodeByKey[edge.source_key] : null;
      const target = edge ? nodeByKey[edge.target_key] : null;
      if (!edge || !source || !target) {
        return null;
      }
      const sourceX = source.x ?? CENTER_X;
      const sourceY = source.y ?? CENTER_Y;
      const targetX = target.x ?? CENTER_X;
      const targetY = target.y ?? CENTER_Y;
      return {
        kind: "edge",
        title: edge.relationship_type.replaceAll("_", " "),
        eyebrow: `Connection · ${Math.round(edge.confidence * 100)}% confidence`,
        detail: `${source.label} -> ${target.label}`,
        ...toViewportPercent((sourceX + targetX) / 2, (sourceY + targetY) / 2),
      };
    }

    return null;
  }, [displayedEdges, graphViewBox, hoverCamera, hoveredEdgeId, hoveredNodeKey, nodeByKey]);
  const connectedKeys = useMemo(() => {
    if (!selectedKey) return new Set<string>();
    const keys = new Set<string>();
    for (const e of displayedEdges) {
      if (e.source_key === selectedKey) keys.add(e.target_key);
      if (e.target_key === selectedKey) keys.add(e.source_key);
    }
    return keys;
  }, [displayedEdges, selectedKey]);

  const describeEdge = useCallback((edge: GraphWebEdge | null) => {
    if (!edge) return "";
    const source = nodeByKey[edge.source_key];
    const target = nodeByKey[edge.target_key];
    const sName = source?.label ?? edge.source_key;
    const tName = target?.label ?? edge.target_key;
    if (edge.portfolio_peer_basis) return `Peer comparison · ${sName} and ${tName}`;
    if (edge.shared_evidence_count) return `${sName} and ${tName} are named together in ${edge.shared_evidence_count} stored facts, claims or events`;
    const attribution = edge.supporting_claim_id ? "Extracted relationship · " : "";
    return `${attribution}${sName} ${edge.relationship_type.replace(/_/g, " ")} ${tName}`;
  }, [nodeByKey]);

  const handleNodeClick = useCallback(
    (node: { key: string; node_type: string; id: string }) => {
      const generation = ++selectionGenerationRef.current;
      setSelectedKey(node.key);
      setSelectedEdgeId(null);
      setSelectedDetail(null);
      setInspectorOpen(true);
      void loadDetail(node.node_type, node.id, generation);
    },
    [loadDetail, setInspectorOpen],
  );

  const labelCandidates = useMemo(() => graphLabelCandidates(displayedNodes, selectedKey, hoveredNodeKey, connectedKeys),
    [displayedNodes, selectedKey, hoveredNodeKey, connectedKeys]);
  const connectedGroupCount = useMemo(() => new Set(displayedNodes.map(node => node.layout_component)).size, [displayedNodes]);
  const selectedComponent = nodeByKey[selectedKey ?? ""]?.layout_component;
  const selectedGroup = useMemo(() => selectedComponent ? displayedNodes.filter(node => node.layout_component === selectedComponent) : [], [displayedNodes, selectedComponent]);

  const jumpToNode = useCallback((node: PositionedNode) => {
    handleNodeClick(node);
    const neighborhood = new Set([node.key]);
    for (const edge of displayedEdges) {
      if (edge.source_key === node.key) neighborhood.add(edge.target_key);
      if (edge.target_key === node.key) neighborhood.add(edge.source_key);
    }
    fitNodesToViewport(displayedNodes.filter(candidate => neighborhood.has(candidate.key)), true);
  }, [displayedEdges, displayedNodes, fitNodesToViewport, handleNodeClick]);

  const isBackgroundInteractionTarget = useCallback((target: EventTarget | null) => {
    if (!(target instanceof Element)) return true;
    return !target.closest(".graph-node, .graph-edge-hit, button, a, textarea, input, select");
  }, []);

  const handleCanvasPointerDown = useCallback((event: React.PointerEvent) => {
    // Canvas background clicks to deselect
    if (isBackgroundInteractionTarget(event.target)) {
      selectionGenerationRef.current += 1;
      setDetailLoading(false);
      setDetailError(null);
      setSelectedKey(null);
      setSelectedEdgeId(null);
      setSelectedDetail(null);
    }
  }, [isBackgroundInteractionTarget]);

  const selectGraphEdge = useCallback((key: string) => {
    setHoveredEdgeId(null);
    setSelectedKey(null);
    setSelectedEdgeId(key);
  }, []);

  const handleCanvasPointerMove = useCallback((event: React.PointerEvent) => {
    if (activeNodeDragRef.current) {
      const drag = activeNodeDragRef.current;
      if (!isDraggingNodeRef.current) {
        const dist = Math.hypot(event.clientX - drag.startClientX, event.clientY - drag.startClientY);
        if (dist > NODE_DRAG_THRESHOLD_PX) {
          isDraggingNodeRef.current = true;
        }
      }

      if (isDraggingNodeRef.current) {
        const pointer = toGraphPoint(event.clientX, event.clientY);
        const x = pointer.x - drag.dx;
        const y = pointer.y - drag.dy;

        manualNodePositionsRef.current = { ...manualNodePositionsRef.current, [drag.key]: { x, y } };
        nodePositionsRef.current.set(drag.key, { x, y, vx: 0, vy: 0 });
        setNodes(curr => curr.map(n => n.key === drag.key ? { ...n, x, y, fx: x, fy: y } : n));
      }
    }
  }, [toGraphPoint]);

  const handleCanvasPointerUp = useCallback((event: React.PointerEvent) => {
    if (activeNodeDragRef.current) {
      const drag = activeNodeDragRef.current;
      if (!isDraggingNodeRef.current) {
        // Simple click
        handleNodeClick({ key: drag.key, node_type: drag.nodeType, id: drag.nodeId });
      } else {
        setManualPositions(manualNodePositionsRef.current);
      }
      activeNodeDragRef.current = null;
      isDraggingNodeRef.current = false;
      graphViewportRef.current?.releasePointerCapture(event.pointerId);
    }
  }, [handleNodeClick]);

  async function startGraphAsk(
    prompt: string,
    options?: {
      targetLabel?: string;
      subjectId?: string;
      subjectType?: string;
      context?: "node" | "edge";
    },
  ) {
    setGraphAskError(null);
    setGraphAskResult(null);
    setGraphAskTargetLabel(options?.targetLabel ?? null);
    setGraphAskContext(options?.context ?? null);
    const finalPrompt = graphAskUserPrompt.trim()
      ? `${prompt}\n\nAdditional user guidance for this analysis:\n${graphAskUserPrompt.trim()}`
      : prompt;
    try {
      const job = await apiFetch<AgentTurnJob>("/agent/turn-jobs", {
        method: "POST",
        body: JSON.stringify({
          subject_id: options?.subjectId,
          subject_type: options?.subjectType,
          message: finalPrompt,
          auto_execute: false,
        }),
      });
      setGraphAskJob(job);
    } catch (err) {
      setGraphAskError(err instanceof Error ? err.message : "Unable to start graph analysis.");
    }
  }

  const visibleCitations = selectedDetail?.citations.filter((citation) => !citation.is_system) ?? [];
  const systemCitations = selectedDetail?.citations.filter((citation) => citation.is_system) ?? [];
  const graphAskPanel =
    graphAskJob || graphAskResult || graphAskError ? (
      <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50/70 p-4 dark:border-amber-900 dark:bg-amber-950/25">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="text-xs text-caution">
              Analysis
            </div>
            {graphAskTargetLabel ? (
              <div className="mt-1 text-sm text-foreground">
                Analyzing {graphAskTargetLabel}
              </div>
            ) : null}
          </div>
          {graphAskJob ? (
            <span className="rounded-none border border-amber-300 px-3 py-1 text-xs font-semibold text-amber-700 dark:border-amber-800 dark:text-amber-300">
              {labelText(graphAskJob.status)}
            </span>
          ) : null}
        </div>
        {graphAskJob && ["queued", "running"].includes(graphAskJob.status) ? (
          <div className="mt-3 space-y-2">
            {graphAskJob.events.slice(-4).map((event) => (
              <div key={`${event.phase}-${event.created_at}`} className="rounded-lg border border-amber-100 bg-white/70 px-3 py-2 text-sm text-slate-600 dark:border-amber-950 dark:bg-slate-950/40 dark:text-slate-300">
                <span className="font-medium text-foreground">{event.phase}</span>
                {" · "}
                {event.message}
              </div>
            ))}
          </div>
        ) : null}
        {graphAskError ? (
          <div className="mt-3 rounded-lg border border-red-200 bg-red-50/70 px-3 py-2 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/20 dark:text-red-300">
            {graphAskError}
          </div>
        ) : null}
        {graphAskResult ? (
          <div className="mt-3 rounded-lg border border-amber-100 bg-white/75 px-3 py-3 dark:border-amber-950 dark:bg-slate-950/40">
            <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800 dark:text-slate-100">
              {graphAskResult.assistant_message}
            </div>
            {graphAskResult.session_id ? (
              <div className="mt-3 flex items-center justify-between gap-3">
                <div className="text-xs text-muted">
                  Want to keep going in a longer thread?
                </div>
                <Link
                  href={`/chat?session_id=${graphAskResult.session_id}`}
                  className="inline-flex items-center justify-center rounded-none border border-slate-300 px-3 py-1.5 text-xs text-slate-600 hover:border-slate-400 dark:border-slate-700 dark:text-slate-300"
                >
                  Open in chat
                </Link>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    ) : null;

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav active="knowledge" />

      <main className="workspace-frame space-y-3 py-4">
          <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
            <div className="flex min-w-0 flex-wrap items-center gap-3">
              <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Knowledge</h1>
              <HintMarker label="How to use the knowledge graph">Scroll or pinch to zoom, drag the background to pan, and select a node or connection to inspect it. Search or browse the node list for full names and center a node’s connections. The library searches stored knowledge; choosing a record opens its focused neighborhood. Overview labels prioritize subjects and your selection; hidden labels do not remove records.</HintMarker>
              <div role="group" aria-label="View" className="inline-flex items-center gap-1"><span className="text-xs text-muted">View</span>
                <button type="button" className="workspace-control" aria-pressed={!showMap} onClick={() => {setShowMap(false); if (graphMode === "focused") void loadGraph("all", showSystemNodes);}}>List</button>
                <button type="button" className="workspace-control" aria-pressed={showMap} onClick={() => setShowMap(true)}>Map</button>
              </div>
              <div role="group" aria-label="Scope" className="inline-flex items-center gap-1"><span className="text-xs text-muted">Scope</span>
                <button
                  type="button"
                  onClick={() => void loadGraph("portfolio", showSystemNodes)}
                  disabled={loading}
                  className="workspace-control"
                  aria-pressed={graphMode === "portfolio"}
                >
                  Your holdings
                </button>
                <button
                  type="button"
                  onClick={() => void loadGraph("all", showSystemNodes)}
                  disabled={loading}
                  className="workspace-control"
                  aria-pressed={graphMode === "all"}
                >
                  Everything
                </button>
              </div>
            </div>
            <div className="flex max-w-full flex-wrap items-center gap-2">
              {showMap && <button
                type="button"
                className="workspace-control"
                aria-expanded={inspector.open}
                aria-controls="knowledge-inspector"
                onClick={inspector.toggle}
              >
                {inspector.open ? <PanelRightClose size={16} /> : <PanelRightOpen size={16} />}
                {inspector.open ? "Hide inspector" : "Show inspector"}
              </button>}
              {selectedDetail && selectedKey !== activeRootKey ? (
                <button
                  type="button"
                  onClick={() => void openGraph(selectedDetail.node_type, selectedDetail.id)}
                  className="rounded-none border border-sky-200 bg-sky-50 px-4 py-2 text-sm text-sky-700 hover:border-sky-300 dark:border-sky-800/40 dark:bg-sky-900/20 dark:text-sky-300"
                >
                  Focus on node
                </button>
              ) : null}
            </div>
          </header>

        <div className="knowledge-split" style={inspector.style} data-inspector-open={inspector.open && showMap}>
        <section className="min-w-0">
          <section className="min-w-0 rounded-lg border border-line bg-panel p-3 sm:p-6">
            {graphNotice ? (
              <WorkspaceState compact kind="degraded" className="mb-3" title="Could not switch graph views" description={`${graphNotice} The last loaded graph is still available.`} />
            ) : null}
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex min-w-0 flex-wrap items-center gap-2 text-xs font-medium text-muted">
                <span className="rounded-none bg-slate-100 px-3 py-1 dark:bg-slate-900">
                  {showMap ? visibleNodeCount : graphView?.browseNodes.length ?? 0} records
                </span>
                <span className="rounded-none bg-slate-100 px-3 py-1 dark:bg-slate-900">
                  {visibleEdgeCount} connections
                </span>
                <span className="rounded-none bg-slate-100 px-3 py-1 dark:bg-slate-900">
                  {modeLabel}
                </span>
                {showMap && connectedGroupCount > 0 && <span title="Groups follow stored connections. Distance on the map does not imply relevance or a causal relationship.">{connectedGroupCount} connected groups</span>}
                {(graphView?.filteredNodeCount ?? 0) > 0 || (graphView?.filteredEdgeCount ?? 0) > 0 ? (
                  <span className="text-muted">Filters exclude {graphView?.filteredNodeCount} records and {graphView?.filteredEdgeCount} connections</span>
                ) : null}
                {graphMode === "focused" ? (
                  <span className="rounded-none bg-panel-muted px-3 py-1 text-muted">
                    Focused view
                  </span>
                ) : null}
              </div>
              {showMap && <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    const anchor = viewportAnchor();
                    adjustZoom(viewTransformRef.current.k * 0.85, anchor.x, anchor.y);
                  }}
                  className="rounded-none hover:bg-slate-100 p-2 text-slate-400 hover:text-slate-600 dark:hover:bg-slate-800"
                  aria-label="Zoom out"
                  title="Zoom out"
                >
                  <ZoomOut className="h-4 w-4" aria-hidden="true" />
                </button>
                {selectedGroup.length > 0 && <button
                  type="button"
                  onClick={() => fitNodesToViewport(selectedGroup, true)}
                  className="workspace-control"
                  title="Zoom to this connected group while keeping the full map loaded"
                >
                  Fit selected group ({selectedGroup.length})
                </button>}
                <button
                  type="button"
                  onClick={() => fitNodesToViewport(displayedNodes, true)}
                  className="rounded-none border border-slate-200 px-3 py-1 text-xs font-semibold text-slate-600 dark:border-slate-800 dark:text-slate-300"
                  title="Fit graph"
                >
                  <span className="inline-flex items-center gap-1.5">
                    <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
                    Fit graph
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    viewTransformRef.current = { x: 0, y: 0, k: 1 };

                    nodePositionsRef.current.clear();
                    manualNodePositionsRef.current = {};
                    setManualPositions({});
                    setLayoutNonce((current) => current + 1);
                  }}
                  className="rounded-none border border-slate-200 px-3 py-1 text-xs font-semibold text-slate-600 dark:border-slate-800 dark:text-slate-300"
                  title="Reset layout"
                >
                  <span className="inline-flex items-center gap-1.5">
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                    Reset layout
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const anchor = viewportAnchor();
                    adjustZoom(viewTransformRef.current.k * 1.15, anchor.x, anchor.y);
                  }}
                  className="rounded-none hover:bg-slate-100 p-2 text-slate-400 hover:text-slate-600 dark:hover:bg-slate-800"
                  aria-label="Zoom in"
                  title="Zoom in"
                >
                  <ZoomIn className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>}
            </div>

            <div role="group" aria-label="Filter records by type" className="mt-3 flex flex-wrap items-start gap-x-3 gap-y-2">
              <span className="text-xs font-medium text-muted">Show</span>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setActiveNodeTypes([])}
                  className={[
                    "rounded-none border px-3 py-1 text-xs font-semibold transition-colors",
                    activeNodeTypes.length === 0
                      ? "border-action text-action-strong"
                      : "border-line text-muted hover:border-line-strong",
                  ].join(" ")}
                >
                  All types
                </button>
                {availableNodeTypes.map(({ type, count }) => {
                  const active = activeNodeTypes.includes(type);
                  return (
                    <button
                      key={type}
                      type="button"
                      onClick={() => toggleNodeTypeFilter(type)}
                      className={[
                        "inline-flex items-center gap-1.5 rounded-none border px-3 py-1 text-xs font-semibold transition-colors",
                        active
                          ? "border-action text-action-strong"
                          : "border-line text-muted hover:border-line-strong",
                      ].join(" ")}
                    >
                      <span
                        className="h-2 w-2 rounded-full"
                        style={{ backgroundColor: getNodeStyle(type).fill }}
                      />
                      <span>{nodeTypeLabel(type)} · {count}</span>
                    </button>
                  );
                })}
              </div>
              <div className="flex w-full flex-wrap items-center gap-3 text-xs text-muted">
                <label className="inline-flex items-center gap-2 rounded-none border border-line bg-panel px-3 py-1.5">
                  <input
                    type="checkbox"
                    checked={showSystemNodes}
                    disabled={loading}
                    onChange={(event) => {
                      const root = graph?.nodes.find((node) => node.key === graph.root_key);
                      void loadGraph(graphMode, event.target.checked, graphMode === "focused" && root
                        ? { nodeType: root.node_type, nodeId: root.id }
                        : undefined);
                    }}
                    className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                  />
                  <span>Include internal memory</span>
                </label>
                <span>
                  The research map includes stored subjects beyond your holdings. The holdings lens narrows the starting subjects; neither view limits what Prophet researches.
                </span>
              </div>
            </div>
            {!activeGraph && !showMap ? (error ? <WorkspaceState kind="error" title="Knowledge unavailable" description={error} /> : <WorkspaceSkeleton label="Loading knowledge" rows={4} />) : null}
            <GraphNodeNavigator key={showMap ? "map" : "library"} library={!showMap}
              search={{value:knowledgeQuery,onChange:setKnowledgeQuery,remote:knowledgeQuery.trim().length >= 2,status:knowledgeSearching ? "Searching all stored knowledge…" : knowledgeSearchError ?? (!activeGraph ? (loading ? "Loading stored knowledge…" : "The loaded view is unavailable. Search is still available.") : undefined)}}
              nodes={knowledgeQuery.trim().length >= 2 ? knowledgeResults.map(item => ({key:`${item.node_type}:${item.node_id}`,id:item.node_id,node_type:item.node_type,label:item.label,layer:item.layer,subtitle:item.subtitle,is_root:false,is_autonomous:false})) : graphView?.browseNodes ?? []} onSelect={(node) => {
              const positioned = displayedNodes.find(current => current.key === node.key);
              if (showMap && positioned) jumpToNode(positioned);
              else void openGraph(node.node_type, node.id).then(() => setShowMap(true));
            }} />
            {showMap && (graphView?.unconnectedCount ?? 0) > 0 ? <label className="mt-3 flex items-center gap-2 text-sm text-muted">
              <input type="checkbox" checked={showUnconnectedNodes} onChange={event => setShowUnconnectedNodes(event.target.checked)} />
              Show {graphView?.unconnectedCount} records without connections in this view
              <HintMarker label="Records without visible connections">These records remain in Browse and search. Selecting one opens its own neighborhood. A missing connection in this bounded view does not prove that the record has no stored relationships.</HintMarker>
            </label> : null}

            {graphStats ? (
              <details className="mt-4 border-t border-slate-200 pt-4 dark:border-slate-800">
                <summary className="cursor-pointer text-xs font-semibold text-muted">
                  Knowledge inventory
                </summary>
                <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-6">
                  <InventoryMetric label="Active knowledge" value={graphStats.active_knowledge_nodes} />
                  <InventoryMetric label="Evidence" value={graphStats.raw_evidence} />
                  <InventoryMetric label="Source items" value={graphStats.source_items} />
                  <InventoryMetric label="Metrics" value={graphStats.fundamental_metrics} />
                  <InventoryMetric label="Market setups" value={graphStats.market_setup_signals} />
                  <InventoryMetric label="Stored links" value={graphStats.total_edges} />
                </dl>
                <p className="mt-3 text-xs leading-5 text-muted">
                  The map follows the selected scope and filters. The inventory counts all stored knowledge, including records outside that view.
                </p>
              </details>
            ) : null}

            {showMap && <div className="relative mt-3 min-w-0 overflow-hidden border border-line bg-background">
              {!activeGraph ? (
                <div className="knowledge-canvas flex items-center justify-center p-4">
                  <WorkspaceState
                    kind={error ? "error" : loading ? "loading" : "empty"}
                    title={error ? "Knowledge Web unavailable" : loading ? "Loading Knowledge Web" : "No knowledge to map yet"}
                    description={error ?? (loading ? "Connecting stored subjects and evidence." : "Add a holding, track a research subject, or ingest evidence to start building the map.")}
                    actionLabel={error ? "Retry" : undefined}
                    onAction={error ? () => void loadGraph("portfolio", showSystemNodes) : undefined}
                  />
                </div>
              ) : (
                <div
                  ref={graphViewportRef}
                  data-pull-refresh-ignore
                  className="knowledge-canvas relative w-full touch-none select-none overflow-hidden"
                  style={{ overscrollBehavior: "contain" }}
                  onPointerDown={handleCanvasPointerDown}
                  onPointerMove={handleCanvasPointerMove}
                  onPointerUp={handleCanvasPointerUp}
                  onPointerCancel={handleCanvasPointerUp}
                >
                  {activeLayoutError ? (
                    <div className="absolute inset-0 z-20 grid place-items-center p-4">
                      <WorkspaceState kind="error" title="Graph layout unavailable" description={activeLayoutError} actionLabel="Retry" onAction={() => { setLayoutError(null); setLayoutNonce((value) => value + 1); }} />
                    </div>
                  ) : (loading || layoutPending) && (
                    <div className="absolute inset-0 flex items-center justify-center bg-slate-900/40 backdrop-blur-[2px] z-20 pointer-events-none">
                      <div className="flex flex-col items-center gap-4">
                        <div className="h-8 w-8 rounded-full border-4 border-line border-t-sky-500 motion-safe:animate-spin" aria-hidden="true" />
                        <p className="text-sm text-sky-100" role="status">{loading ? "Loading graph…" : "Arranging graph…"}</p>
                      </div>
                    </div>
                  )}
                  <svg
                    ref={svgRef}
                    viewBox={`${graphViewBox.x} ${graphViewBox.y} ${graphViewBox.width} ${graphViewBox.height}`}
                    className="h-full w-full touch-none"
                  >
                    <g ref={containerRef}>
                      {edgeLayers.solid ? <path d={edgeLayers.solid} className="text-muted" fill="none" stroke="currentColor" strokeWidth={1} strokeOpacity={0.5} vectorEffect="non-scaling-stroke" pointerEvents="none" /> : null}
                      {edgeLayers.dashed ? <path d={edgeLayers.dashed} className="text-muted" fill="none" stroke="currentColor" strokeWidth={1} strokeOpacity={0.5} strokeDasharray="6 4" vectorEffect="non-scaling-stroke" pointerEvents="none" /> : null}
                      {edgeLayers.interactive.map(({ edge, edgeKey, source, target, highlighted }) => (
                        <GraphEdgeGlyph key={edgeKey} edgeKey={edgeKey} source={source} target={target}
                          description={describeEdge(edge)} sourceAttributed={Boolean(edge.supporting_claim_id)} selected={selectedEdgeId === edgeKey}
                          highlighted={highlighted} onHover={hoverEdge} onSelect={selectGraphEdge} />
                      ))}

                      {displayedNodes.map((node) => <GraphNodeGlyph key={node.key}
                        node={node} isSelected={selectedKey === node.key} isHovered={hoveredNodeKey === node.key}
                        isConnected={selectedKey ? connectedKeys.has(node.key) : node.is_root} hasSelection={Boolean(selectedKey)}
                        zoom={detailZoom} labelCandidate={labelCandidates.has(node.key)} onSelect={handleNodeClick}
                        onHover={hoverNode} onPointerDown={handleNodePointerDown} />)}
                    </g>
                  </svg>
                  {hoverPreview ? (
                    <div
                      className="pointer-events-none absolute z-30 w-[min(300px,calc(100%-1.5rem))] rounded-lg border border-white/15 bg-slate-950/88 px-3 py-2 text-white shadow-lg backdrop-blur-md"
                      style={{
                        left: hoverPreview.left,
                        top: hoverPreview.top,
                        transform: "translate(-50%, calc(-100% - 14px))",
                      }}
                    >
                      <div className="text-xs font-semibold text-sky-200">
                        {labelText(hoverPreview.eyebrow)}
                      </div>
                      <div className="mt-1 break-words text-xs font-semibold leading-snug [overflow-wrap:anywhere]">
                        {hoverPreview.title}
                      </div>
                      {hoverPreview.detail ? (
                        <div className="mt-1 break-words text-xs leading-snug text-slate-300 [overflow-wrap:anywhere]">
                          {hoverPreview.detail}
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                  {activeEdge ? (
                    <div className="absolute inset-x-3 bottom-3 z-30 flex min-w-0 items-start justify-between gap-3 rounded-lg border border-white/15 bg-slate-950/92 px-3 py-3 text-white shadow-xl backdrop-blur-md sm:inset-x-auto sm:left-4 sm:max-w-[520px]">
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-amber-200">
                          Connection · {labelText(Math.round(activeEdge.confidence * 100))}% confidence
                        </p>
                        <p className="mt-1 break-words text-sm font-semibold leading-5 [overflow-wrap:anywhere]">
                          {describeEdge(activeEdge)}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          inspector.setOpen(true);
                          requestAnimationFrame(() => document.getElementById("knowledge-connection-detail")?.scrollIntoView({
                            behavior: "smooth",
                            block: "start",
                          }));
                        }}
                        className="shrink-0 rounded border border-amber-300/50 px-2.5 py-1.5 text-xs font-semibold text-amber-100 hover:border-amber-200 hover:text-white"
                      >
                        Details
                      </button>
                    </div>
                  ) : selectedNode && selectedKey !== activeRootKey ? (
                    <div className="absolute inset-x-3 bottom-3 z-30 flex min-w-0 items-start justify-between gap-3 rounded-lg border border-white/15 bg-slate-950/92 px-3 py-3 text-white shadow-xl backdrop-blur-md sm:inset-x-auto sm:left-4 sm:max-w-[420px]">
                      <div className="min-w-0">
                        <p className="text-xs font-semibold text-sky-200">
                          {labelText(nodeTypeLabel(selectedNode.node_type))} · {labelText(layerLabel(selectedNode.layer))}
                        </p>
                        <p className="mt-1 break-words text-sm font-semibold leading-5 [overflow-wrap:anywhere]">
                          {selectedNode.label}
                        </p>
                        {selectedNode.subtitle ? (
                          <p className="mt-1 break-words text-xs leading-4 text-slate-300 [overflow-wrap:anywhere]">
                            {selectedNode.subtitle}
                          </p>
                        ) : null}
                      </div>
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          inspector.setOpen(true);
                          requestAnimationFrame(() => document.getElementById("knowledge-node-detail")?.scrollIntoView({
                            behavior: "smooth",
                            block: "start",
                          }));
                        }}
                        className="shrink-0 rounded border border-sky-300/50 px-2.5 py-1.5 text-xs font-semibold text-sky-100 hover:border-sky-200 hover:text-white"
                      >
                        Details
                      </button>
                    </div>
                  ) : null}
                </div>
              )}
            </div>}
          </section>

        </section>

        {inspector.open && showMap ? (
          <WorkspaceDivider side="right" controls="knowledge-inspector" label="Resize Knowledge inspector" width={inspector.width} defaultWidth={INSPECTOR_DEFAULT_WIDTH} onResize={inspector.setWidth} />
        ) : null}
        <aside id="knowledge-inspector" aria-label="Knowledge inspector" hidden={!inspector.open || !showMap} className="min-w-0 space-y-3 self-start lg:sticky lg:top-[calc(var(--app-header-height)+1rem)] lg:max-h-[calc(100dvh-var(--app-header-height)-2rem)] lg:overflow-y-auto">
          {activeEdge ? (
            <section id="knowledge-connection-detail" className="min-w-0 rounded-lg border border-line bg-panel p-4 sm:p-6">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <h2 className="text-sm font-bold text-muted">Connection detail</h2>
                  <p className="mt-1 text-xs text-muted">
                    Inspect the link between the two subjects.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedEdgeId(null)}
                  className="rounded-none border border-slate-300 px-3 py-1 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300"
                >
                  Clear
                </button>
              </div>
              <div className="mt-5 space-y-3">
                <GraphConnectionSelect edges={displayedEdges} selected={activeEdge} nodes={nodeByKey} edgeKey={graphEdgeIdentity} onSelect={selectGraphEdge} />
                <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-4 dark:border-amber-900 dark:bg-amber-950/20">
                  <div className="text-xs text-caution">
                    {labelText(activeEdge.portfolio_peer_basis ? "Research context" : activeEdge.relationship_type.replaceAll("_", " "))}
                  </div>
                  <div className="mt-2 text-sm font-semibold text-foreground">
                    {describeEdge(activeEdge)}
                  </div>
                  {activeEdge.portfolio_peer_basis ? (
                    <div className="mt-2 space-y-1 text-sm text-muted">
                      <p className="first-letter:uppercase">{activeEdge.portfolio_peer_basis}</p>
                      <p>No business relationship established by this comparison.</p>
                    </div>
                  ) : activeEdge.supporting_claim_id ? (
                    <p className="mt-2 text-xs text-muted">Model confidence {Math.round(activeEdge.confidence * 100)}%</p>
                  ) : null}
                </div>
                <div className="grid grid-cols-1 gap-2">
                  <div className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                    <div className="text-xs text-slate-400">Source node</div>
                    <div className="mt-0.5 text-xs text-foreground">
                      {nodeByKey[activeEdge.source_key]?.label ?? activeEdge.source_key}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                    <div className="text-xs text-slate-400">Target node</div>
                    <div className="mt-0.5 text-xs text-foreground">
                      {nodeByKey[activeEdge.target_key]?.label ?? activeEdge.target_key}
                    </div>
                  </div>
                </div>
                {activeEdge.supporting_claim_id && <div className="space-y-2 border border-line p-3 text-sm">
                  <p>{activeEdge.supporting_claim_verified ? "Corroborated claim" : "Unverified interpretation of the source"}</p>
                  <button type="button" className="workspace-control" onClick={() => {
                    const id = activeEdge.supporting_claim_id!;
                    handleNodeClick({key: `claim:${id}`, node_type: "claim", id});
                  }}>Inspect supporting claim and source</button>
                </div>}
                <button
                  type="button"
                  onClick={() => {
                    void startGraphAsk(makeEdgeAskPrompt(activeEdge, nodeByKey), {
                      targetLabel: describeEdge(activeEdge),
                      context: "edge",
                    });
                  }}
                  className="inline-flex items-center justify-center rounded-none border border-sky-300 px-4 py-2 text-xs font-medium text-sky-700 hover:border-sky-400 dark:border-sky-800 dark:text-sky-300"
                >
                  Analyze this connection
                </button>
                {graphAskContext === "edge" ? graphAskPanel : null}
              </div>
            </section>
          ) : null}

          <section id="knowledge-node-detail" className="min-w-0 rounded-lg border border-line bg-panel p-4 sm:p-6">
            <div className="flex items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-bold text-muted">Node detail</h2>
                <p className="mt-1 text-xs text-muted">Inspect the selected node, its evidence, and why it belongs in the system.</p>
              </div>
            </div>

            {detailLoading ? (
              <div className="mt-5"><WorkspaceSkeleton label="Loading node detail" /></div>
            ) : detailError ? (
              <p role="alert" className="mt-4 text-sm text-rose-700 dark:text-rose-300">{detailError}</p>
            ) : selectedDetail ? (
              <div className="mt-5 space-y-5">
                <div className="min-w-0 rounded-lg border border-line bg-panel-muted p-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-md border border-line bg-panel px-2 py-0.5 text-xs font-semibold text-muted">
                      {selectedDetail.node_type === "entity" && propertyText(selectedDetail.properties?.entity_type)
                        ? formatUserLabel(String(selectedDetail.properties.entity_type))
                        : nodeTypeLabel(selectedDetail.node_type)}
                    </span>
                    {selectedDetail.node_type === "entity" && propertyText(selectedDetail.properties?.industry) ? (
                      <span className="rounded-md border border-line bg-panel px-2 py-0.5 text-xs text-muted" title="The SEC's industry classification for this company">
                        {propertyText(selectedDetail.properties.industry)}
                      </span>
                    ) : null}
                    {selectedDetail.tier || ["fact", "claim"].includes(selectedDetail.node_type) ? (
                      <span className="rounded-md border border-amber-300 bg-amber-50 px-2 py-0.5 text-xs font-bold text-amber-700 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-400">
                        {labelText(["fact", "claim"].includes(selectedDetail.node_type) && selectedDetail.properties.is_verified !== true ? "Unverified" : selectedDetail.tier?.replaceAll("_", " "))}
                      </span>
                    ) : null}
                    <span className="rounded-md border border-slate-300 bg-white/40 px-2 py-0.5 text-xs font-semibold text-slate-600 dark:border-slate-700 dark:bg-slate-800/40 dark:text-slate-400">
                      {layerLabel(selectedDetail.layer)}
                    </span>
                  </div>
                  <h3 className="mt-3 text-base font-semibold text-foreground">{selectedDetail.label}</h3>
                  {(selectedDetail.properties?.entity_type === "company" || propertyText(selectedDetail.properties?.profile_summary) || propertyText(selectedDetail.properties?.profile_business_model)) && (
                    <div className="mt-3 space-y-2 border-t border-line pt-3">
                      <div className="flex flex-wrap justify-between gap-1 text-xs text-muted">
                        <h4 className="font-semibold">Research profile</h4>
                        {typeof selectedDetail.properties.profile_updated_at === "string" && <time dateTime={selectedDetail.properties.profile_updated_at}>Updated {new Date(selectedDetail.properties.profile_updated_at).toLocaleDateString()}</time>}
                      </div>
                      {propertyText(selectedDetail.properties.profile_business_model) ? (
                        <p className="text-sm leading-relaxed text-foreground"><strong className="font-semibold">What it does</strong><br />{propertyText(selectedDetail.properties.profile_business_model)}</p>
                      ) : selectedDetail.business_evidence?.length ? (
                        <>
                          <h5 className="text-sm font-semibold text-foreground">What it does</h5>
                          {selectedDetail.business_evidence.map(({ fact_id, statement, is_verified, citation }) => (
                            <div key={fact_id} className="space-y-1 border-l border-line pl-3">
                              <p className="text-sm leading-relaxed text-foreground">{statement}</p>
                              <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted">
                                <span>{is_verified ? "Verified evidence" : "Unverified evidence"} · {citation.source_name}</span>
                                <button type="button" className="text-action underline" onClick={() => handleNodeClick({key: `fact:${fact_id}`, node_type: "fact", id: fact_id})}>Inspect evidence</button>
                              </div>
                            </div>
                          ))}
                        </>
                      ) : selectedDetail.properties.entity_type === "company" ? (
                        <p className="text-sm text-muted">Business model research is missing.</p>
                      ) : null}
                      {propertyText(selectedDetail.properties.profile_summary) && selectedDetail.properties.profile_summary !== selectedDetail.properties.profile_business_model && (
                        <details className="min-w-0 text-sm">
                          <summary className="cursor-pointer text-muted">Profile summary</summary>
                          <p className="mt-2 break-words leading-relaxed text-foreground">{propertyText(selectedDetail.properties.profile_summary)}</p>
                        </details>
                      )}
                    </div>
                  )}
                  {selectedDetail.node_type === "entity" ? <BusinessMapSummary entityId={selectedDetail.id} /> : null}
                  {selectedDetail.node_type === "fundamental_metric" ? <GraphMetricSummary properties={selectedDetail.properties} /> : selectedDetail.body && selectedDetail.body.trim() !== selectedDetail.label.trim() ? (
                    <div className="mt-3 bg-white px-4 py-3 dark:bg-[#1e1e1e] border-l-4 border-line rounded-r-lg">
                      <div className="mb-2 text-xs font-bold text-muted">Evidence summary</div>
                      <div className="prose prose-xs dark:prose-invert max-w-none prose-sky leading-relaxed break-words">
                        <ReactMarkdown
                          remarkPlugins={[remarkGfm]}
                          components={{
                            img: ({ alt, ...props }) => (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img
                                {...props}
                                alt={alt ?? ""}
                                className="my-4 max-w-full rounded-lg border border-line"
                                loading="lazy"
                              />
                            )
                          }}
                        >
                          {selectedDetail.body}
                        </ReactMarkdown>
                      </div>
                    </div>
                  ) : null}
                  {selectedDetail.properties?.horizon_reasoning ? (
                    <div className="mt-3 bg-amber-50/50 px-4 py-3 dark:bg-amber-950/10 border-l-4 border-amber-400 rounded-r-lg">
                      <div className="mb-1 text-xs font-bold text-amber-600/80 dark:text-amber-400/80">Horizon awareness</div>
                      <div className="text-xs italic leading-relaxed text-foreground">
                        {String(selectedDetail.properties.horizon_reasoning)}
                      </div>
                    </div>
                  ) : null}
                </div>

                <details className="border-y border-line py-3">
                  <summary className="cursor-pointer text-sm font-medium">Ask about this record</summary>
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900">
                  <label className="block text-xs font-bold text-muted">
                    Guide this analysis
                  </label>
                  <p className="mt-1 text-xs text-muted">
                    Write the exact question you want answered about this node.
                  </p>
                  <textarea
                    value={graphAskUserPrompt}
                    onChange={(event) => setGraphAskUserPrompt(event.target.value)}
                    rows={2}
                    placeholder="Why does this matter to me?"
                    className="mt-2 w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 outline-none placeholder:text-slate-400 focus:border-amber-400 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"
                  />
                </div>
                {selectedDetail ? (
                  <button
                    type="button"
                    onClick={() =>
                      void startGraphAsk(makeNodeAskPrompt(selectedDetail), {
                        targetLabel: selectedDetail.label,
                        subjectId: ["entity", "theme"].includes(selectedDetail.node_type)
                          ? selectedDetail.id
                          : undefined,
                        subjectType: ["entity", "theme"].includes(selectedDetail.node_type)
                          ? selectedDetail.node_type
                          : undefined,
                        context: "node",
                      })
                    }
                    className="inline-flex items-center justify-center rounded-none border border-amber-300 px-4 py-2 text-xs font-medium text-amber-700 hover:border-amber-400 dark:border-amber-800 dark:text-amber-300"
                  >
                    Run node analysis
                  </button>
                ) : null}
                </details>
                {graphAskContext === "node" ? graphAskPanel : null}

	                {selectedDetail.relevance_reasoning && (selectedDetail.properties?.portfolio_significance === "broad context" ? (
                      <section className="space-y-2 border border-line bg-panel p-3" aria-label="Why this record appears">
                        <h4 className="text-sm font-semibold">Why this appears</h4>
                        {selectedDetail.citations.filter(citation => !citation.is_system).slice(0, 1).map(citation => (
                          <p key={citation.raw_evidence_id} className="text-sm text-muted">
                            {formatUserLabel(citation.origin_label ?? "Source catalog")} · {citation.source_name}
                            {citation.raw_evidence_id && <Link className="ml-2 text-action underline" href={`/sources/evidence/${citation.raw_evidence_id}`}>Evidence receipt</Link>}
                          </p>
                        ))}
                        <p className="text-sm font-medium">Holding connection unresolved</p>
                        <p className="text-sm leading-relaxed text-muted">{selectedDetail.relevance_reasoning}</p>
                      </section>
                    ) : (
	                  <div className="mb-6 mx-4 rounded-lg border border-teal-200 bg-teal-50 p-4 dark:border-teal-900/60 dark:bg-teal-950/25">
	                    <div className="flex flex-wrap items-center gap-2 mb-2">
                      <div className="h-2 w-2 rounded-full bg-teal-500 dark:bg-teal-400" />
                      <span className="text-xs font-bold text-teal-700 dark:text-teal-300">
                        Portfolio context
                      </span>
                      {selectedDetail.properties?.portfolio_significance ? (
                        <span className="rounded-none border border-teal-300 bg-teal-100 px-2 py-0.5 text-xs font-semibold text-teal-700 dark:border-teal-700 dark:bg-teal-900/50 dark:text-teal-200">
                          {labelText(String(selectedDetail.properties.portfolio_significance))}
                        </span>
                      ) : null}
                    </div>
                      {selectedDetail.properties?.portfolio_mechanism_status ? <p className="mb-2 text-xs font-semibold text-caution">
                        {selectedDetail.properties.portfolio_mechanism_status === "unverified_hypothesis" ? "Economic hypothesis · unverified" : "Economic effect not established"}
                      </p> : null}
	                    <p className="text-sm leading-relaxed text-teal-950 dark:text-teal-100">
	                      {selectedDetail.relevance_reasoning}
	                    </p>
	                    {propertyText(selectedDetail.properties?.portfolio_mechanism) && !selectedDetail.relevance_reasoning?.includes(propertyText(selectedDetail.properties?.portfolio_mechanism)!) ? (
	                      <div className="mt-4 rounded-lg border border-teal-200 bg-white/65 px-3 py-2 dark:border-teal-800/70 dark:bg-teal-950/30">
	                        <div className="mb-1 text-xs font-bold text-teal-700 dark:text-teal-300/90">
	                          Stored hypothesis
	                        </div>
	                        <p className="text-xs leading-relaxed text-teal-950 dark:text-teal-100">
	                          {propertyText(selectedDetail.properties?.portfolio_mechanism)}
	                        </p>
	                      </div>
	                    ) : null}
	                    {propertyText(selectedDetail.properties?.next_test) && !selectedDetail.relevance_reasoning?.includes(propertyText(selectedDetail.properties?.next_test)!) ? (
	                      <div className="mt-3 rounded-lg border border-teal-200 bg-white/65 px-3 py-2 dark:border-teal-800/70 dark:bg-teal-950/30">
	                        <div className="mb-1 text-xs font-bold text-teal-700 dark:text-teal-300/90">
	                          Next useful test
	                        </div>
	                        <p className="text-xs leading-relaxed text-teal-950 dark:text-teal-100">
	                          {propertyText(selectedDetail.properties?.next_test)}
	                        </p>
	                      </div>
	                    ) : null}
	                    {Array.isArray(selectedDetail.properties?.linked_holdings) &&
	                    selectedDetail.properties.linked_holdings.length > 0 ? (
	                      <div className="mt-3">
                        <div className="mb-1 text-xs font-bold text-teal-700 dark:text-teal-300/90">
                          Linked holdings
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {selectedDetail.properties.linked_holdings.map((holding) => (
                            <span
                              key={`holding-${String(holding)}`}
                              className="rounded-none border border-line bg-panel-muted px-2 py-1 text-xs font-semibold tracking-wide text-muted"
                            >
                              {String(holding)}
                            </span>
                          ))}
                        </div>
                      </div>
                    ) : null}
                    {propertyList(selectedDetail.properties?.linked_companies).filter(company => !propertyList(selectedDetail.properties?.linked_holdings).includes(company)).length > 0 ? (
                      <div className="mt-3">
                        <div className="mb-1 text-xs font-bold text-teal-700 dark:text-teal-300/90">
                          Linked companies
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {propertyList(selectedDetail.properties.linked_companies).filter(company => !propertyList(selectedDetail.properties?.linked_holdings).includes(company)).map((company) => (
                            <span
                              key={`company-${String(company)}`}
                              className="rounded-none border border-emerald-300 bg-emerald-100 px-2 py-1 text-xs font-semibold tracking-wide text-emerald-700 dark:border-emerald-400/30 dark:bg-emerald-500/10 dark:text-emerald-200"
                            >
                              {String(company)}
                            </span>
                          ))}
                        </div>
                      </div>
                    ) : null}
                  </div>
                ))}

                {Object.keys(selectedDetail.properties || {}).length > 0 ? (
                  <details className="border-t border-line pt-4">
                    <summary className="cursor-pointer text-sm font-medium text-muted">Record fields</summary>
                    <div className="mt-2 grid grid-cols-1 gap-1.5">
                      {selectedDetail.relevance !== undefined && selectedDetail.properties?.portfolio_linkage_status !== "unresolved" && (
                        <div className="min-w-0 rounded-lg border border-line bg-panel-muted px-2 py-1.5">
                          <div className="text-xs text-muted font-bold">Match relevance</div>
                          <div className="mt-0.5 flex items-center gap-2">
                            <div className="h-1.5 flex-1 bg-slate-200 dark:bg-slate-800 rounded-none overflow-hidden">
                              <div
                                className="h-full bg-muted transition-all duration-1000"
                                style={{ width: `${(selectedDetail.relevance || 0) * 100}%` }}
                              />
                            </div>
                            <span className="text-xs font-mono font-bold text-action">
                              {Math.round((selectedDetail.relevance || 0) * 100)}%
                            </span>
                          </div>
                        </div>
                      )}
	                      {Object.entries(selectedDetail.properties)
	                        .filter(([key]) => !HIDDEN_DETAIL_PROPERTY_KEYS.has(key))
	                        .map(([key, value]) => (
                        <div key={key} className="min-w-0 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-800 dark:bg-slate-900">
                          <div className="text-xs text-slate-500">{formatUserLabel(key)}</div>
                          <div className="mt-0.5"><RecordFields value={value} /></div>
                        </div>
                      ))}
                    </div>
                  </details>
                ) : null}

                <SourcePassage passage={selectedDetail.source_passage} />
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-3">
                    <h4 className="text-xs font-bold text-muted">Citations</h4>
                    <span className="text-xs text-slate-400">{visibleCitations.length}{systemCitations.length > 0 ? ` + ${systemCitations.length} internal` : ""}</span>
                  </div>
                  {visibleCitations.length === 0 ? (
                    <div className="rounded-lg border border-slate-200 p-3 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
                      {systemCitations.length > 0
                        ? "No external citation is attached yet. Internal operating-memory provenance is available below."
                        : "No source citation attached yet."}
                    </div>
                  ) : (
                    visibleCitations.map((citation) => (
                      <div key={citation.raw_evidence_id} className="min-w-0 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                        <div className="text-xs font-semibold text-foreground">{citation.source_name}</div>
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          <span className="rounded-none border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs font-semibold text-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300">
                            {labelText(citation.source_type.replaceAll("_", " "))}
                          </span>
                          {citation.source_item_type ? (
                            <span className="rounded-none border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs font-semibold text-slate-500 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300">
                              {labelText(citation.source_item_type.replaceAll("_", " "))}
                            </span>
                          ) : null}
                          <span className={`rounded-none border px-2 py-0.5 text-xs font-semibold ${citationOriginClasses(citation.origin_kind)}`}>
                            {labelText(citation.origin_label ?? "Source catalog")}
                          </span>
                        </div>
                        {citation.title ? <div className="mt-2 break-words text-xs text-foreground">{citation.title}</div> : null}
                        {citation.origin_detail ? (
                          <div className="mt-2 line-clamp-2 text-xs text-muted">
                            Origin: {citation.origin_detail}
                          </div>
                        ) : null}
                        <div className="mt-2 flex flex-wrap gap-3 text-xs text-muted">
                          {citation.author ? <span>Author: {citation.author}</span> : null}
                          <SourceProvenanceLinks
                            evidenceId={citation.raw_evidence_id}
                            sourceName={citation.source_name}
                            sourceType={citation.source_type}
                            url={citation.url}
                            urlKind={citation.url_kind}
                            compact
                            showUnavailable
                          />
                        </div>
                      </div>
                    ))
                  )}
                  {systemCitations.length > 0 ? (
                    <div className="rounded-lg border border-dashed border-amber-200 p-3 dark:border-amber-900">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="text-xs font-bold text-caution">
                            Internal provenance
                          </div>
                          <div className="mt-0.5 text-xs text-muted">
                            These citations come from Prophet operating memory.
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() => setShowSystemCitations((current) => !current)}
                          className="rounded-none border border-amber-300 px-3 py-1 text-xs text-amber-700 dark:border-amber-800 dark:text-amber-300"
                        >
                          {showSystemCitations ? "Hide" : "Show"}
                        </button>
                      </div>
                      {showSystemCitations ? (
                        <div className="mt-4 space-y-3">
                          {systemCitations.map((citation) => (
                            <div key={citation.raw_evidence_id} className="min-w-0 rounded-lg border border-amber-100 bg-amber-50/60 p-4 dark:border-amber-950 dark:bg-amber-950/10">
                              <div className="text-sm font-semibold text-foreground">{citation.source_name}</div>
                              <div className="mt-2 flex flex-wrap gap-1.5">
                                <span className="rounded-none border border-amber-200 bg-white/70 px-2 py-0.5 text-xs font-semibold text-amber-700 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300">
                                  {labelText(citation.system_reason?.replaceAll("_", " ") ?? "system memory")}
                                </span>
                                <span className={`rounded-none border px-2 py-0.5 text-xs font-semibold ${citationOriginClasses(citation.origin_kind)}`}>
                                  {labelText(citation.origin_label ?? "Source catalog")}
                                </span>
                              </div>
                              {citation.title ? <div className="mt-3 break-words text-sm text-foreground">{citation.title}</div> : null}
                              {citation.origin_detail ? (
                                <div className="mt-2 line-clamp-2 text-xs text-muted">
                                  Origin: {citation.origin_detail}
                                </div>
                              ) : null}
                              <div className="mt-3">
                                <SourceProvenanceLinks
                                  evidenceId={citation.raw_evidence_id}
                                  sourceName={citation.source_name}
                                  sourceType={citation.source_type}
                                  url={citation.url}
                                  urlKind={citation.url_kind}
                                  compact
                                  showUnavailable
                                />
                              </div>
                            </div>
                          ))}
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              </div>
            ) : (
              <div className="mt-5 rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500 dark:border-slate-700 dark:text-slate-400">
                Select a node in the graph to inspect its detail.
              </div>
            )}
          </section>

          <section className="min-w-0 rounded-lg border border-line bg-panel p-4 sm:p-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-sm font-bold text-muted">
                {labelText(knowledgeQuery.trim().length >= 2 ? "Knowledge search" : `Portfolio holdings${holdingSubjects ? ` (${holdingSubjects.length})` : ""}`)}
              </h2>
              <label className="flex w-full items-center gap-2 border-b border-slate-300 px-1 py-1.5 text-sm dark:border-slate-700">
                <Search size={15} className="shrink-0 text-slate-400" aria-hidden="true" />
                <input
                  value={knowledgeQuery}
                  onChange={(event) => setKnowledgeQuery(event.target.value)}
                  placeholder="Search all knowledge"
                  className="min-w-0 flex-1 bg-transparent outline-none placeholder:text-slate-400"
                />
              </label>
            </div>
            <div className="mt-4 grid grid-cols-1 gap-2">
              {knowledgeQuery.trim().length < 2 ? (
                holdingsError ? <p className="text-xs text-muted">Holdings could not be loaded. Knowledge search is still available.</p> :
                  holdingSubjects === null ? <p className="text-xs text-muted">Loading holdings…</p> :
                    holdingSubjects.length === 0 ? <p className="text-xs text-muted">No open positions.</p> : null
              ) : null}
              {(knowledgeQuery.trim().length >= 2 ? knowledgeResults.map((item) => ({ key: `${item.node_type}:${item.node_id}`, type: item.node_type, id: item.node_id, label: item.label, caption: formatUserLabel(item.node_type), subtitle: item.subtitle })) : (holdingSubjects ?? []).map((item) => ({ key: item.position_id, type: "entity", id: item.entity_id, label: item.name, caption: item.ticker, subtitle: item.has_profile ? "Research profile" : "No profile yet" }))).map((item) => {
                return (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => void openGraph(item.type, item.id).then(() => setShowMap(true))}
                    className="min-w-0 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-left text-xs text-slate-700 hover:border-sky-400 hover:bg-white dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300 dark:hover:border-sky-600 dark:hover:bg-slate-950"
                  >
                    <span className="flex min-w-0 items-start justify-between gap-2">
                      <span className="shrink-0 text-xs font-semibold text-slate-400">
                        {labelText(item.caption)}
                      </span>
                      {item.subtitle ? (
                        <span className="min-w-0 break-words text-right text-xs text-slate-400 [overflow-wrap:anywhere]">
                          {item.subtitle}
                        </span>
                      ) : null}
                    </span>
                    <span className="mt-1 block break-words font-medium leading-5 [overflow-wrap:anywhere]">
                      {item.label}
                    </span>
                  </button>
                );
              })}
              {knowledgeSearching ? (
                <span className="py-1.5 text-xs text-slate-400">Searching...</span>
              ) : null}
              {knowledgeSearchError ? <p role="status" className="text-sm text-muted">{knowledgeSearchError}</p> : null}
              {!knowledgeSearchError && !knowledgeSearching && knowledgeQuery.trim().length >= 2 && knowledgeResults.length === 0 ? (
                <span className="py-1.5 text-xs text-slate-400">No matching knowledge</span>
              ) : null}
            </div>
          </section>
        </aside>
        </div>
      </main>
    </div>
  );
}

function InventoryMetric({ label, value }: { label: string; value: number }) {
  return (
    <div className="min-w-0 border-l-2 border-slate-200 pl-3 dark:border-slate-700">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-1 text-sm font-semibold text-slate-800 dark:text-slate-100">
        {formatCount(value)}
      </dd>
    </div>
  );
}
