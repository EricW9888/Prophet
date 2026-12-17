import type { ProducedBy } from "./produced-by";
import { API_TIMEOUT_MS } from "./request-timeouts";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "/api_proxy";

function alternateLoopbackBase(base: string): string | null {
  if (base.includes("127.0.0.1")) {
    return base.replace("127.0.0.1", "localhost");
  }
  if (base.includes("localhost")) {
    return base.replace("localhost", "127.0.0.1");
  }
  return null;
}

export type ValuationCoverage = {
  complete: boolean;
  total_positions: number;
  priced_positions: number;
  covered_market_value: number;
  unavailable_tickers: string[];
  cash_basis?: string;
};

export type Position = {
  id: string;
  security_id: string;
  ticker?: string | null;
  entity_name?: string | null;
  direction: string;
  list_type: string;
  quantity: number;
  avg_cost_basis: number;
  current_price: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
  valuation?: {status: string; issues: string[]; quoted_at: string | null; observed_at: string | null; provider: string | null; currency: string | null; receipt?: Record<string, unknown> | null; day_change?: number | null; day_change_pct?: number | null; previous_close_on?: string | null};
  realized_pnl: number | null;
  conviction?: number | null;
  added_at: string;
  updated_at?: string;
};

export type Transaction = {
  id: string;
  position_id?: string | null;
  status?: string;
  superseded_by_id?: string | null;
  ticker?: string | null;
  entity_name?: string | null;
  action: string;
  quantity: number;
  price?: number | null;
  executed_at: string;
  notes?: string | null;
  lot_type?: string | null;
  provenance_json?: Record<string, unknown> | null;
  source_type?: string | null;
  source_label?: string | null;
  source_evidence_id?: string | null;
  source_confidence?: number | null;
  provenance?: Record<string, unknown>;
};

export type TransactionCorrectionRequest = {
  action?: string;
  quantity?: number;
  price?: number | null;
  executed_at?: string;
  notes?: string | null;
  lot_type?: string | null;
  reason?: string | null;
};

export type TransactionCorrectionRecord = {
  original: Transaction;
  replacement?: Transaction | null;
  reason?: string | null;
  corrected_at?: string | null;
};

export type ResearchObjectResult = {
  position_id: string;
  profile_id: string;
  coverage_map_id: string;
  ticker: string;
  entity_name: string;
  list_type: string;
  open_question_count: number;
};

export type PortfolioBuildPoint = {
  as_of: string;
  net_capital_deployed: number;
  gross_trade_notional: number;
  active_holding_count: number;
  transaction_count: number;
};

export type CapturedHoldingsValue = {
  assessment_id: string;
  captured_at: string;
  price_session: string | null;
  covered_positions: number;
  total_positions: number;
  value_usd: number | null;
};

export type PortfolioHistory = {
  receipt_id: string;
  computed_at: string;
  cache_hit: boolean;
  refresh_due?: boolean;
  window_days: number;
  points: Array<{
    at: string;
    value: number | null;
    gain: number | null;
    return_pct: number | null;
    covered_positions: number;
    total_positions: number;
    unavailable_tickers: string[];
    retained_close_tickers?: string[];
    reasons: string[];
  }>;
  events: Array<{
    id: string; at: string; kind: "ledger" | "research" | "alert";
    label: string; detail: string | null; href: string;
  }>;
  events_truncated: boolean;
  reasons: string[];
};

export type PortfolioOverview = {
  holdings: Position[];
  watchlist: Position[];
  considering: Position[];
  recent_transactions: Transaction[];
  top_winners: Position[];
  top_losers: Position[];
  total_value: number | null;
  buying_power: number | null;
  valuation_coverage?: ValuationCoverage;
  build_series: PortfolioBuildPoint[];
};

export type BriefingReference = {
  statement: string;
  evidence_id?: string | null;
  title?: string | null;
  source_name?: string | null;
  source_passage?: string | null;
};

/** Developments ranked for investment relevance (services/briefing.py). */
export type BriefingStory = {
  key: string;
  title?: string | null;
  source_name?: string | null;
  url?: string | null;
  evidence_id?: string | null;
  subjects: string[];
  /** The lead statement's subject; a company can be tracked as a watch. */
  subject_id?: string | null;
  subject_type?: string | null;
  tracked?: boolean;
  statements: string[];
  when?: string | null;
  when_label?: string | null;
  kind?: "danger" | "opportunity" | "context" | null;
  lead_statement?: string | null;
  lead_claim_kind?: string | null;
  decision_relevance?: string | null;
  relevance_basis?: BriefingReference | null;
  why_it_matters?: string | null;
  impact_basis?: BriefingReference | null;
  related_reporting?: BriefingReference[];
  next_check?: string | null;
  upcoming?: { statement: string; source_name: string; evidence_id: string } | null;
  /** Whether the development is already priced in, channel by channel. */
  implication?: BriefingImplication | null;
};
export type BriefingChannel = {
  name: string;
  direction: string;
  magnitude: string;
  order: string;
  time_horizon: string;
  reasoning: string;
  dominant: boolean;
};
export type BriefingPricedIn = {
  ticker: string;
  assessment: string;
  reasoning: string;
  benchmark?: string | null;
  /** Close to close since the development became public. */
  stock_return?: number | null;
  benchmark_return?: number | null;
  measured_from?: string | null;
  measured_to?: string | null;
  /** Its usual difference from the benchmark over as many closes. */
  typical_excess?: number | null;
};
export type BriefingImplication = {
  summary: string;
  assessed_at: string;
  dominant_reasoning?: string | null;
  evidence_needed?: string | null;
  channels: BriefingChannel[];
  priced_in: BriefingPricedIn[];
};
export type Briefing = {
  basis: "model" | "recall";
  refresh_state?: "running" | "waiting_for_model" | "failed" | null;
  generated_at?: string | null;
  /** The model that wrote the ranking. */
  produced_by?: ProducedBy | null;
  stories: BriefingStory[];
};

export type TimelineItem = {
  id: string;
  item_type: "fact" | "claim" | "event";
  text: string;
  tier: string;
  importance?: string | null;
  directness?: string | null;
  novelty?: string | null;
  contradiction_role?: string | null;
  signal_score: number;
  subject_name?: string | null;
  subject_id?: string | null;
  subject_type?: string | null;
  source_name?: string | null;
  source_type?: string | null;
  sources: EvidenceSourceReference[];
  event_time?: string | null;
  public_time?: string | null;
  ingest_time?: string | null;
  display_time: string;
  display_time_label: string;
  temporal_status: "current" | "scheduled" | "historical" | "undated" | "outcome_due" | string;
  temporal_explanation: string;
  referenced_years: number[];
  valid_until?: string | null;
  outcome_status?: "pending" | "scheduled" | "correct" | "incorrect" | "partially_correct" | "indeterminate" | string | null;
  outcome_due_at?: string | null;
  outcome_next_review_at?: string | null;
  outcome_assessed_at?: string | null;
  outcome_notes?: string | null;
  created_at: string;
};

export type EvidenceSourceReference = {
  raw_evidence_id: string;
  source_item_id?: string | null;
  source_id: string;
  source_name: string;
  publication_host?: string | null;
  source_type: string;
  source_item_type?: string | null;
  origin_kind?: string | null;
  origin_label?: string | null;
  origin_detail?: string | null;
  title?: string | null;
  url?: string | null;
  url_kind?: "evidence_item" | "source_home" | "unavailable" | string;
  author?: string | null;
  created_at: string;
};

export type KnowledgeChange = {
  id: string;
  change_id?: string | null;
  node_type: string;
  text: string;
  change_type: "created" | "updated" | "deprecated" | string;
  change_source?: "audit_event" | "derived_state" | string;
  changed_at: string;
  created_at: string;
  updated_at: string;
  is_deprecated: boolean;
  deprecated_reason?: string | null;
  superseded_by_id?: string | null;
  reason?: string | null;
  actor?: string | null;
  source_type?: string | null;
  source_id?: string | null;
  subject_type?: string | null;
  subject_id?: string | null;
  metadata?: Record<string, unknown> | null;
};

export type KnowledgeChangeSummary = {
  active_facts: number;
  active_claims: number;
  active_events: number;
  deprecated_facts: number;
  deprecated_claims: number;
  deprecated_events: number;
  changes: KnowledgeChange[];
};

export type GraphCitation = {
  raw_evidence_id: string;
  source_item_id?: string | null;
  source_id: string;
  source_name: string;
  publication_host?: string | null;
  source_type: string;
  source_item_type?: string | null;
  origin_kind?: string | null;
  origin_label?: string | null;
  origin_detail?: string | null;
  layer: string;
  is_system: boolean;
  system_reason?: string | null;
  title?: string | null;
  url?: string | null;
  url_kind?: "evidence_item" | "source_home" | "unavailable" | string;
  author?: string | null;
  created_at: string;
};

export type GraphConnection = {
  edge_id: string;
  direction: "incoming" | "outgoing";
  relationship_type: string;
  confidence: number;
  node_id: string;
  node_type: string;
  label: string;
  subtitle?: string | null;
  tier?: string | null;
  created_at?: string | null;
};

export type GraphNodeDetail = {
  id: string;
  node_type: string;
  label: string;
  layer: string;
  body?: string | null;
  source_passage?: SourcePassage | null;
  tier?: string | null;
  created_at?: string | null;
  relevance?: number | null;
  relevance_reasoning?: string | null;
  business_evidence?: Array<{
    fact_id: string;
    statement: string;
    is_verified: boolean;
    citation: GraphCitation;
  }>;
  properties: Record<string, unknown>;
  citations: GraphCitation[];
  connections: GraphConnection[];
};

export type SourcePassage = {
  status: "bound" | "unknown" | "unbound" | "source_changed" | "assertion_changed";
  reason?: string;
  raw_evidence_id?: string;
  source_item_id?: string;
  document_hash?: string;
  assertion_hash?: string;
  quote_selector?: { type: "TextQuoteSelector"; exact: string; prefix: string; suffix: string };
  position_selector?: { type: "TextPositionSelector"; start: number; end: number };
  context_is_excerpt?: boolean;
  context_start?: number;
  context_end?: number;
  document_chars?: number;
  semantic_verification?: boolean;
};

export type AgentActionLogItem = {
  id: string;
  timestamp: string;
  source: string;
  action_type: string;
  status: string;
  summary: string;
  subject_id?: string | null;
  subject_type?: string | null;
  subject_name?: string | null;
  metadata: Record<string, unknown>;
};

export type GraphWebNode = {
  key: string;
  id: string;
  node_type: string;
  label: string;
  layer: string;
  subtitle?: string | null;
  tier?: string | null;
  created_at?: string | null;
  is_root: boolean;
  is_autonomous: boolean;
  relevance?: number | null;
  x?: number | null;
  y?: number | null;
  vx?: number | null;
  vy?: number | null;
};

export type GraphNodeLayoutItem = {
  node_key: string;
  x: number;
  y: number;
  vx: number;
  vy: number;
};

export type GraphWebEdge = {
  portfolio_peer_basis?: string | null;
  supporting_claim_id?: string | null;
  supporting_claim_verified?: boolean | null;
  shared_evidence_count?: number | null;
  id: string;
  source_key: string;
  target_key: string;
  relationship_type: string;
  confidence: number;
};

export type GraphNeighborhood = {
  root_key: string;
  depth: number;
  nodes: GraphWebNode[];
  edges: GraphWebEdge[];
};

export type GraphStats = {
  active_facts: number;
  active_claims: number;
  active_events: number;
  deprecated_facts: number;
  deprecated_claims: number;
  deprecated_events: number;
  total_edges: number;
  profiles: number;
  sources: number;
  raw_evidence: number;
  source_items: number;
  fundamental_metrics: number;
  market_setup_signals: number;
  active_knowledge_nodes: number;
  total_knowledge_nodes: number;
};

export type GraphRelation = {
  node_a_key: string;
  node_b_key: string;
  direct_relationships: GraphWebEdge[];
  shared_neighbor_keys: string[];
  summary: string;
  nodes: GraphWebNode[];
  edges: GraphWebEdge[];
};

export type GraphPruneResult = {
  pruned_count: number;
  detail: string;
  proposed_count?: number;
  rejected_count?: number;
  review_required?: boolean;
};

export type ProfileListItem = {
  id: string;
  subject_type: string;
  subject_id: string;
  subject_name: string;
  executive_summary?: string | null;
  current_stance?: string | null;
  confidence_band?: string | null;
  coverage_score?: number | null;
  updated_at: string;
};

/** Whether a development was already priced in for a company's stock, and how it turned out. */
export type PricedInJudgement = BriefingPricedIn & {
  statement?: string | null;
  evidence_id?: string | null;
  summary?: string | null;
  implied_direction?: string | null;
  assessed_at: string;
  outcome_status?: string | null;
  outcome_excess?: number | null;
  outcome_typical_excess?: number | null;
};
export type ProfileDetail = {
  id: string;
  subject_type: string;
  subject_id: string;
  subject_name: string;
  executive_summary?: string | null;
  bull_case?: string | null;
  bear_case?: string | null;
  active_contradictions: string[];
  current_stance?: string | null;
  confidence_band?: string | null;
  current_thesis_summary?: string | null;
  what_would_falsify: string[];
  coverage_score?: number | null;
  missing_evidence: Array<{
    id: string;
    class_name: string;
    importance_to_thesis: string;
    identified_at: string;
  }>;
  unresolved_questions: Array<{
    id: string;
    question_text: string;
    urgency: number;
    status: string;
    owner: string;
    next_action?: string | null;
    next_review_at?: string | null;
    last_material_outcome: string;
    research_attempt_count: number;
    resolution_attempt_count: number;
    created_at: string;
  }>;
  recent_evidence: Array<{
    id: string;
    node_type: string;
    text: string;
    tier?: string | null;
    source_evidence_id?: string | null;
    created_at: string;
  }>;
  fundamental_metrics: Array<{
    id: string;
    metric_name: string;
    metric_family: string;
    ticker?: string | null;
    value_text?: string | null;
    numeric_value?: number | null;
    unit?: string | null;
    currency?: string | null;
    period_label?: string | null;
    as_of?: string | null;
    public_time?: string | null;
    stale_after?: string | null;
    direction?: string | null;
    confidence: number;
    investment_relevance?: string | null;
    next_test?: string | null;
    freshness_status?: string | null;
    source_name?: string | null;
    source_type?: string | null;
    evidence_title?: string | null;
    url?: string | null;
  }>;
  priced_in?: PricedInJudgement[];
  market_setup_signals: Array<{
    id: string;
    signal_name: string;
    signal_family: string;
    ticker?: string | null;
    setup_context?: string | null;
    actual_context?: string | null;
    price_reaction?: string | null;
    value_text?: string | null;
    numeric_value?: number | null;
    unit?: string | null;
    currency?: string | null;
    period_label?: string | null;
    as_of?: string | null;
    public_time?: string | null;
    direction?: string | null;
    confidence: number;
    investment_relevance?: string | null;
    next_test?: string | null;
    outcome_status?: string | null;
    outcome_score?: number | null;
    outcome_assessment?: Record<string, unknown> | null;
    outcome_assessment_attempt?: {
      attempt_count?: number | null;
      produced_by?: ProducedBy | null;
      attempted_at?: string | null;
      next_retry_at?: string | null;
      assessment?: string | null;
      confidence?: number | null;
      rationale?: string | null;
      limitations?: string | null;
      recommended_research_query?: string | null;
      research_followup?: {
        started?: boolean | null;
        reason?: string | null;
        evidence_id?: string | null;
        processed?: boolean | null;
        query?: string | null;
        title?: string | null;
      } | null;
    } | null;
    source_name?: string | null;
    source_type?: string | null;
    evidence_title?: string | null;
    url?: string | null;
  }>;
  updated_at: string;
};

export type AutomationStatus = {
  provider_health?: ProviderHealth;
  automation_enabled: boolean;
  jobs: Array<{
    name: string;
    enabled: boolean;
    is_running?: boolean;
    provider_deferred?: boolean;
    /** Woken as work arrives (mail over IMAP IDLE); the interval is the fallback. */
    watching?: boolean;
    interval_seconds?: number | null;
    last_run_at?: string | null;
    last_status: string;
    detail?: string | null;
    /** The sentence the job logged for its latest run. */
    summary?: string | null;
  }>;
};

export type OpportunityUniverseMember = {
  id: string;
  security_id: string;
  entity_id: string;
  ticker: string;
  entity_name: string;
  enabled: boolean;
  priority: number;
  source: string;
  origins: OpportunityUniverseOrigin[];
  last_inspected_at?: string | null;
  next_inspection_at?: string | null;
  created_at: string;
  updated_at: string;
};

export type OpportunityUniverseOrigin = {
  source_type: string;
  source_id: string;
  label: string;
  observed_at: string;
  metadata: Record<string, unknown>;
};

export type OpportunityUniverseImportSource =
  | "tracked_positions"
  | "researched_catalog"
  | "benchmark_constituents";

export type OpportunityUniverseImportPreview = {
  captured_at: string;
  source_summaries: Array<{
    source_type: OpportunityUniverseImportSource;
    label: string;
    eligible_count: number;
    missing_count: number;
    existing_count: number;
    skipped_count: number;
  }>;
  candidates: Array<{
    security_id: string;
    entity_id: string;
    ticker: string;
    entity_name: string;
    asset_class: string;
    instrument_type: string;
    status: "missing" | "present";
    origins: OpportunityUniverseOrigin[];
  }>;
  skipped: Array<Record<string, unknown>>;
};

export type OpportunityUniverseImportResult = {
  imported_count: number;
  existing_count: number;
  provenance_updated_count: number;
  member_ids: string[];
  preview: OpportunityUniverseImportPreview;
};

export type OpportunityDiscoveryRun = {
  id: string;
  status: string;
  captured_at: string;
  started_at: string;
  completed_at?: string | null;
  universe_size: number;
  planned_count: number;
  inspected_count: number;
  skipped_count: number;
  failed_count: number;
  estimated_credits: number;
  remaining_member_ids: string[];
  inspected_member_ids: string[];
  skipped: Array<Record<string, unknown>>;
  failures: Array<Record<string, unknown>>;
  provider_attempts: Array<Record<string, unknown>>;
  limits: Record<string, unknown>;
  detail?: string | null;
};

export type OpportunityCandidate = {
  id: string;
  run_id: string;
  entity_id: string;
  security_id: string;
  shadow_experiment_id?: string | null;
  ticker: string;
  status: "new" | "monitoring" | "rejected" | "expired" | "shadow_tested" | string;
  title: string;
  family_key?: string | null;
  priority_score: number;
  signal_stage?: string | null;
  why_now: string;
  investable_thesis: string;
  portfolio_transmission: string;
  expected_edge: string;
  falsification_tests: string[];
  assumptions: string[];
  uncertainties: string[];
  evidence_refs: string[];
  evidence_snapshot: Array<Record<string, unknown>>;
  ranking: Record<string, unknown>;
  review_reason?: string | null;
  captured_at: string;
  buying_power_at_capture?: number | null;
  cash_basis_at_capture?: string | null;
  first_seen_at: string;
  last_seen_at: string;
  expires_at: string;
  observations: OpportunityCandidateObservation[];
};

export type OpportunityCandidateObservation = {
  id: string;
  run_id: string;
  captured_at: string;
  horizon_label: string;
  horizon_days: number;
  due_at: string;
  expected_relative_direction: "outperform" | "underperform" | "unscored" | string;
  status: "pending" | "evaluated" | string;
  profile_snapshot: Record<string, unknown>;
  evidence_refs: string[];
  evidence_snapshot: Array<Record<string, unknown>>;
  benchmark_ticker: string;
  market_data_provider: string;
  candidate_start_time?: string | null;
  candidate_start_price?: number | null;
  benchmark_start_time?: string | null;
  benchmark_start_price?: number | null;
  evaluated_at?: string | null;
  candidate_end_time?: string | null;
  candidate_end_price?: number | null;
  benchmark_end_time?: string | null;
  benchmark_end_price?: number | null;
  candidate_return_pct?: number | null;
  benchmark_return_pct?: number | null;
  excess_return_pct?: number | null;
  latest_mark_time?: string | null;
  latest_candidate_return_pct?: number | null;
  latest_benchmark_return_pct?: number | null;
  cash_return_pct: number;
  result_label?: "supported" | "challenged" | "inconclusive" | "direction_unrecorded" | string | null;
  attempt_count: number;
  last_attempt_at?: string | null;
  last_error?: string | null;
  evaluation_policy: Record<string, unknown>;
};

export type ShadowLifecycleCounts = Record<"total" | "active" | "queued" | "running" | "waiting" | "due" | "overdue" | "completed" | "failed" | "superseded" | "skipped" | "manual", number>;
export type ShadowFamily = { id: string; description: string; identity: { subjects?: string[]; mechanism?: string; counterfactual?: string; horizon_seconds?: number; identity_status?: string } };

export type ShadowExperiment = {
  family_id?: string | null;
  previous_run_id?: string | null;
  superseded_by_id?: string | null;
  lifecycle_state: string;
  lifecycle_history: Array<{ id: string; event_type: string; detail: Record<string, unknown>; created_at: string }>;
  id: string;
  archived_at?: string | null;
  can_archive?: boolean;
  name: string;
  policy_description: string;
  start_point: string;
  end_point: string;
  trigger_type?: string | null;
  trigger_reason?: string | null;
  horizon_label?: string | null;
  initiated_by?: string | null;
  execution_mode: "autonomous" | "manual" | string;
  operator_prompt?: string | null;
  discovery_profile?: ShadowOpportunityProfile | null;
  guidance_mode?: string | null;
  guidance_summary?: string | null;
  snapshot_summary: {
    holding_count?: number;
    tracked_count?: number;
    total_market_value?: number;
    remaining_buying_power?: number;
    paper_starting_cash?: number;
  };
  run_details: {
    actual_cash_basis?: "cash_ledger" | "starting_cash";
    latest_checkpoint?: {
      step_index?: number | null;
      captured_at?: string | null;
      plan_source?: string | null;
      plan_issue?: string | null;
      hold_decisions?: number | null;
      paper_fills?: number | null;
      no_orders_submitted?: boolean;
      research_goal?: string | null;
    } | null;
    // Set while a due checkpoint waits for a model plan; cleared when one runs.
    checkpoint_deferral?: {
      since: string;
      last_attempt_at: string;
      attempts: number;
      reason: string;
    } | null;
    performance_observations?: Array<{ captured_at?: string | null; equity: number }>;
    performance_invalidated_reason?: string | null;
    manual_equity_marks?: Array<{
      receipt_hash: string;
      captured_at: string;
      equity: number;
      cash: number;
      basis: "opening_cash" | "cash_balance" | "quote_batch";
      prices: Array<{ ticker: string; price: number; quantity: number; quote_time: string; session: string }>;
      superseded_at?: string;
    }>;
    manual_equity_status?: { captured_at: string; covered_positions: number; total_positions: number; status: "complete" | "incomplete" };
    guidance?: {
      guidance_mode?: string;
      guidance_summary?: string;
      cash_reserve_pct?: number;
      max_position_multiplier?: number;
    };
    starting_buying_power?: number;
    ending_buying_power?: number;
    reserve_target?: number;
    paper_account?: {
      provider?: string;
      cash?: number;
      cash_reserved?: number;
      buying_power?: number;
      market_value?: number;
      equity?: number;
      position_count?: number;
      slippage_bps?: number;
      fee_per_order?: number;
      max_buy_order_pct_equity?: number;
      regular_session_only?: boolean;
    };
    observation_window?: {
      planned_start_at?: string;
      planned_end_at?: string;
      final_captured_at?: string | null;
      late_by_seconds?: number | null;
      lateness_tolerance_seconds?: number;
      calibration_allowed?: boolean;
      valuation_basis?: string;
      deadline_closed?: boolean;
    };
    progress?: {
      phase?: string;
      step_count?: number;
      target_steps?: number;
      started_at?: string | null;
      last_updated_at?: string | null;
      next_checkpoint_at?: string | null;
    };
    pending_evidence_events?: ShadowEvidenceWakeup[];
    evidence_event_log?: Array<
      ShadowEvidenceWakeup & {
        consumed_at?: string | null;
        checkpoint_index?: number | null;
      }
    >;
    checkpoint_log?: Array<{
      step_index: number;
      captured_at?: string | null;
      actual_return?: number | null;
      shadow_return?: number | null;
      alpha?: number | null;
      buying_power?: number | null;
      guidance_mode?: string | null;
      summary?: string | null;
      checkpoint_objective?: string | null;
      planned_posture?: string | null;
      research_goal?: string | null;
    }>;
    decision_history?: Array<{
      step_index: number;
      observed_at?: string | null;
      /** The model that planned this checkpoint. */
      produced_by?: ProducedBy | null;
      checkpoint_objective?: string | null;
      portfolio_view?: string | null;
      planned_posture?: string | null;
      why_now?: string | null;
      research_goal?: string | null;
      monitoring_focus?: string[];
      what_would_change_mind?: string[];
      prior_realization?: string | null;
      shadow_research?: {
        started?: boolean;
        reason?: string | null;
        title?: string | null;
        query?: string | null;
        processed?: boolean;
        evidence_id?: string | null;
      } | null;
      baseline_comparison?: {
        shadow_return?: number | null;
        real_portfolio_return?: number | null;
        alpha?: number | null;
      };
      decisions?: Array<{
        ticker?: string | null;
        entity_name?: string | null;
        action?: string | null;
        observed_signal?: string | null;
        thesis_view?: string | null;
        expected_outcome?: string | null;
        risk_guardrail?: string | null;
        rationale?: string | null;
      }>;
    }>;
    run_log?: Array<{
      step_index?: number | null;
      observed_at?: string | null;
      ticker: string;
      action: string;
      quantity: number;
      price: number;
      rationale: string;
      post_trade_buying_power: number;
      order_status?: string | null;
      order_rejection_reason?: string | null;
      quote_session?: string | null;
      desired_quantity?: number | null;
      size_adjustments?: string[];
      entity_name?: string | null;
      stance?: string | null;
      confidence_band?: string | null;
      thesis_summary?: string | null;
      actual_market_value?: number | null;
      actual_weight_pct?: number | null;
    }>;
  };
  report: {
    trigger_summary?: {
      trigger_type?: string | null;
      trigger_reason?: string | null;
      initiated_by?: string | null;
      horizon_label?: string | null;
    };
    opportunity_summary?: ShadowOpportunityProfile | null;
    baseline_summary?: {
      holding_count?: number | null;
      total_market_value?: number | null;
      remaining_buying_power?: number | null;
    };
    policy_summary?: {
      policy_description?: string | null;
      operator_prompt?: string | null;
      guidance_mode?: string | null;
      guidance_summary?: string | null;
      objective?: string | null;
    };
    expected_outcome?: {
      summary?: string | null;
      expected_shadow_return?: number | null;
      expected_alpha_vs_baseline?: number | null;
    };
    actual_outcome?: {
      summary?: string | null;
      actual_portfolio_return?: number | null;
      shadow_portfolio_return?: number | null;
      alpha_vs_real_portfolio?: number | null;
      outperformed_baseline?: boolean | null;
    };
    learning_summary?: {
      baseline_used?: string | null;
      baseline_description?: string | null;
      why_this_matters?: string | null;
      lesson_direction?: string | null;
      maturity_status?: string | null;
      confidence_score?: number | null;
      supporting_observations?: number | null;
      contradicting_observations?: number | null;
      neutral_observations?: number | null;
      lesson_id?: string | null;
    };
    outcome_summary?: {
      shadow_return?: number | null;
      actual_return?: number | null;
      alpha?: number | null;
      max_drawdown?: number | null;
      sharpe_ratio?: number | null;
      performance_metrics?: Record<string, unknown>;
      reasoning?: string | null;
    };
    decision_history_summary?: Array<{
      step_index?: number | null;
      checkpoint_objective?: string | null;
      planned_posture?: string | null;
      why_now?: string | null;
      research_goal?: string | null;
      prior_realization?: string | null;
      baseline_comparison?: {
        shadow_return?: number | null;
        real_portfolio_return?: number | null;
        alpha?: number | null;
      };
    }>;
    policy_assessment?: string | null;
    thesis_context?: Array<{
      ticker?: string | null;
      entity_name?: string | null;
      stance?: string | null;
      confidence_band?: string | null;
      thesis_summary?: string | null;
      action?: string | null;
      rationale?: string | null;
    }>;
    key_lesson?: string | null;
    open_questions?: string[];
  };
  run_status: string;
  skip_reason?: string | null;
  created_at: string;
  completed_at?: string | null;
  actions: Array<{
    id: string;
    experiment_id: string;
    action: string;
    security_id: string;
    quantity: number;
    price: number;
    simulated_timestamp: string;
    rationale: string;
  }>;
  orders: Array<{
    id: string;
    experiment_id: string;
    security_id: string;
    ticker: string;
    client_order_id: string;
    provider: string;
    side: string;
    order_type: string;
    time_in_force: string;
    status: string;
    requested_quantity: number;
    filled_quantity: number;
    reference_price: number;
    filled_avg_price?: number | null;
    reserved_notional: number;
    quote_session?: string | null;
    quote_time?: string | null;
    submitted_at: string;
    accepted_at?: string | null;
    filled_at?: string | null;
    canceled_at?: string | null;
    rejection_reason?: string | null;
    rationale: string;
    checkpoint_index: number;
    evidence_refs_json: string[];
    source_decision_json: Record<string, unknown>;
  }>;
  fills: Array<{
    id: string;
    order_id: string;
    experiment_id: string;
    security_id: string;
    side: string;
    quantity: number;
    price: number;
    gross_notional: number;
    fee: number;
    slippage_bps: number;
    filled_at: string;
    quote_time?: string | null;
    quote_session?: string | null;
    cash_after: number;
    position_quantity_after: number;
  }>;
  account_events: Array<{
    id: string;
    experiment_id: string;
    source_transaction_id: string;
    security_id: string;
    ticker: string;
    event_type: string;
    status: string;
    occurred_at: string;
    applied_at: string;
    quantity_before: number;
    quantity_after: number;
    cash_before: number;
    cash_after: number;
    amount: number;
    derivation: string;
    detail?: string | null;
  }>;
  paper_positions: Array<{
    security_id: string;
    ticker: string;
    quantity: number;
    avg_cost_basis: number;
    current_price: number;
    market_value: number;
    unrealized_pnl: number;
    weight_pct: number;
    marked_at?: string | null;
  }>;
  result?: {
    id: string;
    experiment_id: string;
    shadow_return: number;
    actual_return: number;
    alpha: number;
    max_drawdown?: number | null;
    sharpe_ratio?: number | null;
    performance_metrics_json?: {
      version?: number;
      observation_count?: number;
      return_count?: number;
      first_observed_at?: string;
      last_observed_at?: string;
      cadence_seconds?: number;
      coverage?: string;
      drawdown_status?: string;
      drawdown_reason?: string | null;
      sharpe_status?: string;
      sharpe_reason?: string | null;
      annualization?: string;
      cash_comparator_return?: number;
      index?: { ticker?: string; return?: number | null; from?: string; to?: string; unavailable?: string };
    };
    reasoning: string;
  } | null;
  lesson?: Lesson | null;
};

export type ShadowEvidenceWakeup = {
  event_id: string;
  raw_evidence_id?: string | null;
  subject_type?: string | null;
  subject_id?: string | null;
  security_id?: string | null;
  trigger_reason: string;
  queued_at?: string | null;
  metadata?: {
    triggers?: string[];
    stance?: string | null;
    confidence?: string | null;
    coverage_score?: number | null;
    contradictions?: number | null;
  };
};

export type DashboardSummary = {
  as_of: string;
  holdings_count: number;
  watchlist_count: number;
  considering_count: number;
  total_market_value: number | null;
  total_unrealized_pnl: number | null;
  total_value: number | null;
  buying_power: number | null;
  valuation_coverage?: ValuationCoverage;
  top_winners: Position[];
  top_losers: Position[];
  portfolio_build_series: PortfolioBuildPoint[];
  profile_count: number;
  evidence_node_count: number;
  active_evidence_node_count?: number;
  deprecated_evidence_node_count?: number;
  open_questions_count: number;
  pending_shadow_experiments_count: number;
  shadow_lifecycle?: ShadowLifecycleCounts;
  automation_enabled: boolean;
  jobs: AutomationStatus["jobs"];
  recent_transactions: Array<{
    id: string;
    ticker: string;
    entity_name?: string | null;
    action: string;
    quantity: number;
    price?: number | null;
    executed_at: string;
    source_type?: string | null;
    source_label?: string | null;
    source_evidence_id?: string | null;
    source_confidence?: number | null;
    provenance?: Record<string, unknown>;
  }>;
  recent_evidence: ProfileDetail["recent_evidence"];
  recent_profiles: ProfileListItem[];
  open_questions: Array<{
    id: string;
    subject_type: string;
    subject_name: string;
    question_text: string;
    urgency: number;
    created_at: string;
  }>;
  review_queue: ReviewQueueItem[];
  review_queue_total?: number;
  portfolio_data_review_total?: number;
  portfolio_data_review_type_counts?: Record<string, number>;
  recent_lessons: Array<{
    id: string;
    title: string;
    summary: string;
    lesson_type: string;
    created_at: string;
  }>;
  trusted_sources: Array<{
    id: string;
    name: string;
    source_type: string;
    is_trusted: boolean;
    updated_at: string;
  }>;
  research_activity: {
    automation_enabled: boolean;
    provider_configured: boolean;
    open_question_count: number;
    pending_evidence_count: number;
    latest_run_at?: string | null;
    latest_status?: string | null;
    latest_detail?: string | null;
    latest_item_title?: string | null;
    latest_item_subject_name?: string | null;
    latest_item_created_at?: string | null;
    latest_item_processed: boolean;
  };
  recent_research_actions: Array<{
    phases: Array<{ phase: string; status: string; outcome?: string }>;
    timestamp: string;
    status: string;
    summary: string;
    title?: string | null;
    query?: string | null;
    search_depth?: string | null;
  }>;
  recent_agent_actions: Array<{
    id: string;
    timestamp: string;
    source: string;
    action_type: string;
    status: string;
    summary: string;
    subject_id?: string | null;
    subject_type?: string | null;
    subject_name?: string | null;
    metadata?: Record<string, unknown>;
  }>;
  portfolio_monitor: {
    monitored_holding_count: number;
    priority_review_count: number;
    priority_review_items: Array<{
      item_label: string;
      item_type: string;
      priority_score: number;
      trigger_reason: string;
    }>;
    recent_research_items: Array<{
      id: string;
      title: string;
      subject_name: string;
      created_at: string;
      is_processed: boolean;
    }>;
  };
  recent_shadow_experiments: Array<{
    id: string;
    name: string;
    policy_description: string;
    run_status: string;
    created_at: string;
    completed_at?: string | null;
    alpha?: number | null;
    shadow_return?: number | null;
    actual_return?: number | null;
  }>;
  llm_usage: {
    analysis_runs_24h: number;
    cached_runs_24h: number;
    verification_runs_24h: number;
    total_input_tokens_24h: number;
    total_output_tokens_24h: number;
    avg_duration_ms: number;
    live_analysis_runs_24h: number;
    fallback_runs_24h: number;
    deferred_runs_24h: number;
    failed_runs_24h: number;
    unclassified_runs_24h: number;
    critique_runs_24h: number;
    live_critique_runs_24h: number;
  };
  active_benchmark_ticker?: string | null;
  open_holdings_return_pct?: number | null;
  risk_as_of?: string | null;
  risk_measurement_start?: string | null;
  portfolio_return_pct?: number | null;
  benchmark_return_pct?: number | null;
  active_return_pct?: number | null;
  top_sector?: string | null;
  top_sector_weight_pct: number;
  current_regime?: string | null;
};

export type ConnectionHealth = {
  name: string;
  kind?: string | null;
  model: string;
  state?: string | null;
  available?: boolean;
  configuration_issue?: string | null;
  failure_code?: string | null;
  failure_detail?: { kind?: string; message?: string } | null;
  next_probe_at?: string | null;
  /** Its wait is over; the next real request tries it. */
  trial_due?: boolean;
  /** Until when a request testing it runs. */
  lease_until?: string | null;
  /** What the last passed Test sent: the document reader's real request, or a one-line prompt. */
  last_probe_kind?: "real_work" | "reachability" | null;
  last_success_at?: string | null;
  last_probe_success_at?: string | null;
  median_latency_seconds?: number | null;
  /** Its recent requests, and how many it answered (timeouts count). */
  recent_attempt_count?: number;
  recent_answered_count?: number;
  /** Fewer than half of its recent requests answered: it is tried after connections that answer. */
  rarely_answers?: boolean;
  /** Requests it is allowed at once now, and whether Prophet finds that number from the provider's answers. */
  requests_at_once?: number;
  requests_at_once_found?: boolean;
  /** Calls at this connection now: the job each serves ("chat" for a Chat question). */
  working_on?: Array<{ job?: string | null; role?: string | null; started_at: string }>;
  /** The newest work it answered within a week. */
  last_work?: { job?: string | null; at: string } | null;
  /** Relationships it proposed within a week that passed or failed Prophet's checks. */
  relationship_checks?: { kept: number; rejected: number } | null;
  /** Event, fact and claim quotes within a week found, or not, word for word in the source. */
  quote_checks?: { found: number; missing: number } | null;
};

export type ModelAttemptSummary = {
  hours: number;
  models: Array<{
    connection: string | null;
    provider: string;
    model: string | null;
    calls: number;
    answered: number;
    health_checks: number;
    health_passed?: number;
    deferred?: number;
    defer_reasons?: Record<string, number>;
    failures: Record<string, number>;
    median_answer_ms: number | null;
    last_at: string | null;
    last_work_answer_at?: string | null;
  }>;
  recent: Array<{
    started_at: string;
    duration_ms: number;
    caller: string | null;
    job?: string | null;
    role: string | null;
    connection: string | null;
    provider: string;
    model: string | null;
    outcome: string;
    deferred?: boolean;
  }>;
};

export type ProviderHealth = {
  connections?: ConnectionHealth[];
  /** The connection work goes to now, or waits for. */
  connection?: string | null;
  admission_timeout_count?: number;
  last_admission_timeout_at?: string | null;
  caller_timeout_count?: number;
  last_caller_timeout_at?: string | null;
  recent_latency_seconds?: number[];
  short_limit_skip_count?: number;
  last_short_limit_skip_at?: string | null;
  last_caller_timeout_seconds?: number | null;
  provider?: string;
  state: string;
  failure_code?: string | null;
  failure_detail?: { kind?: string; message?: string; finish_reason?: string; content_chars?: number; completion_tokens?: number; reasoning_tokens?: number; max_tokens?: number } | null;
  failure_count?: number;
  next_probe_at?: string | null;
  trial_due?: boolean;
  last_probe_kind?: "real_work" | "reachability" | null;
  lease_until?: string | null;
  last_success_at?: string | null;
  last_probe_success_at?: string | null;
};

export type AgentActionLogEntry = {
  id: string;
  timestamp: string;
  source: string;
  action_type: string;
  status: string;
  summary: string;
  subject_id?: string | null;
  subject_type?: string | null;
  subject_name?: string | null;
  metadata?: Record<string, unknown> | null;
};

export type AgentActionLogResponse = {
  actions: AgentActionLogEntry[];
};

export type ActiveWatcher = {
  id: string;
  source?: string | null;
  source_id?: string | null;
  ticker?: string | null;
  entity_id?: string | null;
  condition_type: string;
  condition_params_json?: Record<string, unknown> | null;
  objective: string;
  adjustment_plan?: string | null;
  deadline?: string | null;
  status: string;
  is_active: boolean;
  last_checked_at?: string | null;
  triggered_at?: string | null;
  trigger_detail?: string | null;
  trigger_evidence_id?: string | null;
  created_at?: string | null;
  countdown_seconds?: number | null;
  is_overdue?: boolean;
  reminder_kind?: "condition" | "deadline" | "deadline_and_condition" | string;
  evaluation_status?: "pending" | "deferred" | "no_match" | "triggered" | string | null;
  evaluation_detail?: string | null;
  evaluation_evidence_refs?: Array<{ type: string; id: string }>;
  evaluation_error?: string | null;
};

export type FinishedWatches = {
  watches: Array<Pick<ActiveWatcher, "id" | "ticker" | "objective" | "status" | "triggered_at">>;
  next_offset: number | null;
};

export type WatchDetail = ActiveWatcher & {
  origin_session_id?: string | null;
  origin_kind?: string | null;
  origin_question?: string | null;
  origin_model?: string | null;
  origin_evidence_count?: number | null;
  latest_evidence_id?: string | null;
  evidence_checks?: Array<{
    evidence_id: string;
    title?: string | null;
    source_name: string;
    status: string;
    detail?: string | null;
    error?: string | null;
    evaluated_at?: string | null;
    updated_at: string;
  }>;
  evidence_check_count?: number;
  evidence_check_offset?: number;
  evidence_check_has_more?: boolean;
};

export type IntegrationSettings = {
  presentation_language: import("./language-resources").PresentationLanguage;
  gmail: {
    enabled: boolean;
    imap_host: string;
    imap_port: number;
    username: string;
    folder: string;
    only_unseen: boolean;
    fetch_limit: number;
    allowed_senders: string[];
    allowed_domains: string[];
    required_subject_keywords: string[];
    password_set: boolean;
    ready: boolean;
    status_message?: string | null;
  };
  plaid: {
    enabled: boolean;
    environment: "sandbox" | "development" | "production" | string;
    client_id_set: boolean;
    secret_set: boolean;
    access_token_set: boolean;
    item_id?: string | null;
    ready: boolean;
    status_message?: string | null;
  };
  market_data: {
    enabled: boolean;
    provider: string;
    refresh_interval_seconds: number;
    ready: boolean;
    status_message?: string | null;
  };
  paper_trading: {
    enabled: boolean;
    provider: "local_simulator" | string;
    slippage_bps: number;
    fee_per_order: number;
    max_buy_order_pct_equity: number;
    allow_fractional: boolean;
    require_regular_session: boolean;
    ready: boolean;
    status_message?: string | null;
  };
  llm: {
    /** The models Prophet uses, tried in this order. */
    connections?: import("@/components/ModelConnections").ModelConnection[];
    /** The owner's Allow local models switch; off by default. */
    allow_local_models?: boolean;
    available_providers: Array<{
      provider: string;
      label: string;
      is_local: boolean;
      requires_api_key: boolean;
      accepts_model: boolean;
      accepts_base_url: boolean;
      supports_streaming: boolean;
      supports_images?: boolean;
      default_vision_model?: string;
      default_model: string;
      default_base_url: string;
    }>;
    ready: boolean;
    status_message?: string | null;
  };
  research: {
    provider: string;
    /** Search connections in the order they are tried. */
    connections?: import("@/components/SearchConnections").SearchConnection[];
    provider_order: string[];
    available_providers: Array<{
      provider: string;
      label: string;
      requires_api_key: boolean;
      requires_base_url: boolean;
      is_metered: boolean;
    }>;
    searxng_base_url: string;
    api_key_set: boolean;
    tavily_monthly_credit_budget?: number | null;
    ready: boolean;
    status_message?: string | null;
  };
  opportunity_discovery: {
    universe_scope?: "manual" | "us_listed";
    enabled: boolean;
    interval_seconds: number;
    max_subjects_per_run: number;
    revisit_hours: number;
    candidate_ttl_days: number;
  };
  portfolio: {
    default_benchmark_ticker: string;
    remaining_buying_power: number;
  };
};

export type ResearchUsageRequestEntry = {
  timestamp: string;
  provider?: string | null;
  query?: string | null;
  title?: string | null;
  search_depth?: string | null;
  status: string;
  result_count?: number | null;
  top_url?: string | null;
  request_id?: string | null;
  error?: string | null;
  metadata: Record<string, unknown>;
  evidence_id?: string | null;
  processed?: boolean | null;
};

export type ResearchUsageSnapshot = {
  provider: string;
  ready: boolean;
  status_message: string;
  key?: string | Record<string, unknown> | null;
  account?: Record<string, unknown> | null;
  recent_requests: ResearchUsageRequestEntry[];
};

export type SetupStatus = {
  status: string;
  completion_ratio: number;
  next_recommended_step?: string | null;
  development_reset_enabled: boolean;
  steps: Array<{
    id: string;
    label: string;
    description: string;
    status: string;
    status_label?: string | null;
    detail?: string | null;
    hint?: string | null;
    action_label?: string | null;
    href?: string | null;
  }>;
};

export type DevelopmentResetResult = {
  ok: boolean;
  detail: string;
  reset_at: string;
  cleared_tables: string[];
  preserved_tables: string[];
  storage_cleared: boolean;
  runtime_settings_reset: boolean;
  warnings: string[];
};

export type SourceRecord = {
  id: string;
  name: string;
  source_type: string;
  url?: string | null;
  description?: string | null;
  is_trusted: boolean;
  trust_origin: "operator" | "learned" | "discovered" | string;
  trust_review_status: "current" | "change_recommended" | string;
  trust_review_reason?: string | null;
  trust_reviewed_at?: string | null;
  /** What Prophet's own trust rests on: outcome_record, official_source or document_review. */
  trust_basis?: string | null;
  trust_basis_note?: string | null;
  origin?: SourceOrigin | null;
  evidence_count: number;
  trust_profile?: {
    factual_reliability?: string | null;
    /** "outcomes": claims checked against what happened; "document_review": a model's reading of its documents. */
    reliability_basis?: string | null;
    outcome_claims?: number | null;
    outcome_accuracy?: number | null;
    noise_ratio?: string | null;
    trust_trajectory?: string | null;
  } | null;
  value_profile?: {
    idea_generation_value?: string | null;
    timing_value?: string | null;
    portfolio_relevance_value?: string | null;
    specificity?: string | null;
    originality?: string | null;
  } | null;
  quality_segments: Array<{
    domain?: string | null;
    ticker?: string | null;
    horizon?: string | null;
    regime?: string | null;
    quality_score: number;
    originality_score: number;
    timing_usefulness: number;
    evidence_count: number;
    notes?: string | null;
  }>;
  performance_history: Array<{
    id: string;
    source_id: string;
    domain?: string | null;
    sector?: string | null;
    regime?: string | null;
    period_start: string;
    period_end: string;
    total_claims: number;
    correct_claims: number;
    incorrect_claims: number;
    accuracy_rate: number;
    originality_rate: number;
    timing_score: number;
    computed_at: string;
  }>;
  claim_queue: {
    total: number;
    pending: number;
    deferred: number;
    assessed: number;
    last_assessment_at?: string | null;
  };
  recent_items: Array<{
    id: string;
    title?: string | null;
    url?: string | null;
    created_at: string;
    source_item_type?: string | null;
    is_processed: boolean;
    origin_kind?: string | null;
    origin_label?: string | null;
    origin_detail?: string | null;
    user_feedback?: Record<string, unknown> | null;
  }>;
  created_at: string;
  updated_at: string;
};

export type ResearchDiscoveryObservation = {
  id: string;
  provider: string;
  request_id?: string | null;
  query: string;
  effective_query: string;
  search_title: string;
  result_rank: number;
  result_title: string;
  url: string;
  snippet?: string | null;
  content_kind: "snippet" | "raw_content" | string;
  outcome:
    | "observed"
    | "fetch_failed"
    | "duplicate_evidence"
    | "ingested_evidence"
    | string;
  evidence_id?: string | null;
  subject_type?: string | null;
  subject_id?: string | null;
  subject_name?: string | null;
  error?: string | null;
  observed_at: string;
};

export type SourceOrigin = {
  origin_kind?: string | null;
  origin_label?: string | null;
  origin_detail?: string | null;
};

export type SubjectAliasRecord = {
  id: string;
  alias: string;
  normalized_alias: string;
  subject_type: string;
  subject_id: string;
  subject_name: string;
  source: string;
  confidence: number;
  reason?: string | null;
  linked_symbols: string[];
  created_at: string;
  updated_at: string;
};

export type SubjectAliasSubjectOption = {
  subject_type: string;
  subject_id: string;
  subject_name: string;
  subtitle?: string | null;
  linked_symbols: string[];
  is_active_holding: boolean;
};

export type GraphSearchResult = {
  node_type: string;
  node_id: string;
  label: string;
  subtitle?: string | null;
  layer: string;
  created_at?: string | null;
};

export type EvidenceProcessingState = {
  subject_refresh_status?: string | null;
  source_text_coverage?: {
    status: "unknown" | "partial" | "all_text_submitted";
    document_chars?: number;
    submitted_chars?: number;
    remaining_chars?: number;
    document_hash?: string;
    windows?: { start: number; input_start: number; end: number; submitted_at: string }[];
    meaning?: string;
  };
  overall_status: string;
  content_status: string;
  transcript_status: string;
  extraction_status: string;
  investment_object_status: string;
  cleanup_status: string;
  extraction_attempt_count: number;
  next_extraction_attempt_at?: string | null;
  last_extraction_attempt_at?: string | null;
  extraction_completed_at?: string | null;
  persisted_object_count: number;
  last_error?: string | null;
  next_action?: string | null;
  history: Array<Record<string, unknown>>;
};

export type SourceEvidenceSummary = {
  id: string;
  source_id: string;
  source_name: string;
  source_type: string;
  title?: string | null;
  url?: string | null;
  source_item_type: string;
  is_processed: boolean;
  origin_kind?: string | null;
  origin_label?: string | null;
  origin_detail?: string | null;
  user_feedback?: {
    rating?: string | null;
    note?: string | null;
    context?: string | null;
    flagged_at?: string | null;
    lesson_id?: string | null;
    lesson_title?: string | null;
  } | null;
  processing?: EvidenceProcessingState | null;
  created_at: string;
  updated_at: string;
};

export type SourceEvidenceDetail = SourceEvidenceSummary & {
  primary_filing_url?: string | null;
  author?: string | null;
  external_id?: string | null;
  raw_content_ref?: string | null;
  event_time?: string | null;
  public_time?: string | null;
  ingest_time?: string | null;
  eligible_action_time?: string | null;
  metadata: Record<string, unknown>;
  source_item_summary?: string | null;
  source_item_excerpt?: string | null;
  source_item_processing_status?: string | null;
};

export type MediaIngestionCapability = {
  key: string;
  label: string;
  status: "available" | "not_configured" | "unsupported" | string;
  detail: string;
};

export type MediaIngestionCapabilityResponse = {
  can_extract_without_transcript: boolean;
  current_best_path: string;
  capabilities: MediaIngestionCapability[];
};

export type YouTubeChannelVideo = {
  video_id: string;
  title: string;
  url: string;
  published_at?: string | null;
  duration_seconds?: number | null;
  view_count?: number | null;
  live_status?: string | null;
  availability?: string | null;
  already_ingested: boolean;
  evidence_id?: string | null;
};

export type YouTubeChannelPreview = {
  source_id: string;
  source_name: string;
  channel_url: string;
  channel_id?: string | null;
  channel_name?: string | null;
  videos: YouTubeChannelVideo[];
};

export type MediaIngestionJobEvent = {
  phase: string;
  message: string;
  created_at: string;
  detail?: Record<string, unknown> | null;
};

export type MediaIngestionJob = {
  job_id: string;
  status: "queued" | "running" | "completed" | "error" | "cancelled" | string;
  request_url: string;
  created_at: string;
  updated_at: string;
  events: MediaIngestionJobEvent[];
  result?: {
    ok?: boolean;
    error?: string;
    evidence_id?: string;
    transcript_length?: number;
    video_id?: string;
    source_id?: string;
    ingest_mode?: string;
    already_ingested?: boolean;
    processing?: EvidenceProcessingState | null;
    investigation?: {
      status?: string;
      first_pass_sufficient?: boolean;
      reason?: string;
      requested_passes?: string[];
    };
    passes?: Array<{
      kind: string;
      representation: string;
      role: string;
      status: string;
      evidence_id?: string | null;
      reason?: string | null;
    }>;
  } | null;
  error?: string | null;
};

export type OwnershipDisclosureCreate = {
  source_name: string;
  source_type: "filing" | "ownership_tracker";
  source_url?: string | null;
  source_description?: string | null;
  source_item_type:
    | "insider_disclosure"
    | "ownership_disclosure"
    | "institutional_flow"
    | "congressional_trade_disclosure";
  title?: string | null;
  url?: string | null;
  external_id?: string | null;
  author?: string | null;
  metadata: Record<string, unknown>;
  summary?: string | null;
  event_time?: string | null;
  public_time?: string | null;
  eligible_action_time?: string | null;
};

export type SourceFeedbackRecord = {
  evidence_id: string;
  source_id: string;
  source_name: string;
  source_type: string;
  title?: string | null;
  url?: string | null;
  source_item_type: string;
  origin_kind?: string | null;
  origin_label?: string | null;
  origin_detail?: string | null;
  rating: string;
  note?: string | null;
  context?: string | null;
  flagged_at?: string | null;
  lesson_id?: string | null;
  lesson_title?: string | null;
  created_at: string;
};

export type BenchmarkRecord = {
  id: string;
  ticker?: string | null;
  name: string;
  description?: string | null;
  benchmark_type: string;
  created_at: string;
};

export type ShadowOpportunityProfile = {
  should_launch?: boolean;
  name?: string | null;
  family_key?: string | null;
  family_description?: string | null;
  opportunity_type?: string | null;
  priority_score?: number | null;
  signal_stage?: string | null;
  why_now?: string | null;
  priced_in_assessment?: string | null;
  investable_thesis?: string | null;
  portfolio_transmission?: string | null;
  expected_edge?: string | null;
  leading_indicators?: string[];
  lagging_confirmations?: string[];
  evidence_refs?: string[];
  evidence_to_check?: string[];
  falsification_tests?: string[];
  risk_controls?: string[];
  uncertainties?: string[];
  policy?: string | null;
  operator_prompt?: string | null;
  horizon?: string | null;
  no_launch_reason?: string | null;
  trigger_reason?: string | null;
  captured_at?: string | null;
  evidence_snapshot?: Array<{
    ref: string;
    kind?: string | null;
    ticker?: string | null;
    as_of?: string | null;
    source?: string | null;
    url?: string | null;
    summary?: string | Record<string, unknown> | null;
  }>;
};

export type AgentResearchReceipt = {
  evidence_prepared_at?: string | null;
  question_scope?: {subject_kind: string; search_text: string; reason: string} | null;
  holdings_count?: number | null;
  holdings_with_linked_evidence: string[];
  holding_search_coverage?: {
    ticker: string;
    status: string;
    searched: boolean;
    candidate_count: number;
    candidate_urls: string[];
  }[];
  checks: {
    lane: string;
    query: string;
    status: string;
    result_count: number;
    evidence_id?: string | null;
    fresh_feeds?: number;
    enabled_feeds?: number;
  }[];
  candidate_sources: {
    title?: string | null;
    url: string;
    published_date?: string | null;
    updated_date?: string | null;
    observed_at?: string | null;
    evidence_id?: string | null;
    lane?: string | null;
  }[];
};

export type ChatAttachment = {
  id: string;
  name: string;
  content_type: string;
  size_bytes: number;
  status: string;
  page_count: number | null;
  text_chars: number;
  visual_count?: number;
  visual_pages_read?: number;
  reader_model?: string | null;
  warnings: string[];
  created_at: string;
};

export type AgentEvidenceReference = { id: string; title?: string | null };
export type AgentReviewReference = { kind?: "review" | "pattern"; id: string; title: string; summary: string; next_action: string };

export type AgentTurn = {
  session_id: string;
  assistant_message: string;
  subject_id: string;
  subject_type: string;
  subject_name?: string | null;
  resolution_reason?: string | null;
  process_mode?: string | null;
  attachments?: ChatAttachment[];
  reasoning_run_id?: string | null;
  stance?: string | null;
  confidence_band?: string | null;
  thesis_summary?: string | null;
  rationale_summary?: string | null;
  research_receipt?: AgentResearchReceipt | null;
  evidence_reference?: AgentEvidenceReference | null;
  review_reference?: AgentReviewReference | null;
  source_feedback_influence?: SourceFeedbackInfluence | null;
  actions: Array<{
    action_type: string;
    status: string;
    summary: string;
    resource_id?: string | null;
    resource_type?: string | null;
  }>;
  subagents?: Record<string, string> | null;
  responded_at: string;
};

export type SourceFeedbackInfluence = {
  counts?: {
    useful?: number;
    not_useful?: number;
  };
  recent?: Array<Record<string, unknown>>;
  summary?: string | null;
};

export type AgentTurnJob = {
  job_id: string;
  status: string;
  request_message: string;
  request_subject_id?: string | null;
  request_subject_type?: string | null;
  request_evidence_id?: string | null;
  request_review_reference?: AgentReviewReference | null;
  request_attachments?: ChatAttachment[];
  session_id?: string | null;
  created_at: string;
  updated_at: string;
  retry_at?: string | null;
  resumable?: boolean;
  events: Array<{
    phase: string;
    message: string;
    created_at: string;
    detail?: Record<string, unknown> | null;
    metadata?: Record<string, unknown> | null;
  }>;
  result?: AgentTurn | null;
  error?: string | null;
};

export type AgentTurnJobList = {
  jobs: AgentTurnJob[];
};

export type InboxAlert = {
  id: string;
  created_at: string;
  read: boolean;
  status: string;
  headline: string;
  ticker: string | null;
  what_happened: string | null;
  plan: string | null;
  happened_at: string | null;
  url: string;
  /** False for a record kept as history: a watch that ran out, or a paper run's own watch. */
  needs_reader?: boolean;
  /** The watch belongs to a paper run's simulated positions, not your holdings. */
  paper_run?: boolean;
};

export type AlertInbox = {
  items: InboxAlert[];
  unread: number;
  has_more: boolean;
};

export type AgentResolve = {
  subject_id: string;
  subject_type: string;
  subject_name: string;
  resolution_reason: string;
  candidates: Array<{
    subject_id: string;
    subject_type: string;
    subject_name: string;
    score: number;
    reason: string;
  }>;
};

export type AgentConversationHistory = {
  session_id?: string | null;
  subject_id: string;
  subject_type: string;
  entries: Array<{
    id: string;
    job_id?: string | null;
    role: string;
    content: string;
    created_at: string;
    message_kind?: string;
    is_artifact?: boolean;
    origin?: string | null;
    process_mode?: string | null;
    attachments?: ChatAttachment[];
    resolution_reason?: string | null;
    reasoning_run_id?: string | null;
    stance?: string | null;
    confidence_band?: string | null;
    thesis_summary?: string | null;
    rationale_summary?: string | null;
    research_receipt?: AgentResearchReceipt | null;
    evidence_reference?: AgentEvidenceReference | null;
    review_reference?: AgentReviewReference | null;
    source_feedback_influence?: SourceFeedbackInfluence | null;
    actions: Array<{
      action_type: string;
      status: string;
      summary: string;
      resource_id?: string | null;
      resource_type?: string | null;
    }>;
    subagents?: Record<string, string> | null;
  }>;
};

export type AgentConversationSummary = {
  session_id: string;
  title: string;
  subject_id?: string | null;
  subject_type?: string | null;
  subject_name?: string | null;
  latest_message_preview?: string | null;
  artifact_count?: number;
  autonomous_reason?: string | null;
  archived?: boolean;
  updated_at: string;
};

export type AgentConversationList = {
  conversations: AgentConversationSummary[];
  autonomous_reviews?: AgentConversationSummary[];
};

export type ReasoningTrace = {
  id: string;
  run_type: string;
  model_used: string;
  model_version?: string | null;
  prompt_hash?: string | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
  duration_ms?: number | null;
  created_at: string;
  output_text?: string | null;
  structured_output_json: Record<string, unknown>;
  evidence_packet?: {
    id: string;
    query_text?: string | null;
    subject_type?: string | null;
    subject_id?: string | null;
    assembled_at: string;
    retrieval_layers_used: string[];
    gap_flags: string[];
    total_token_estimate?: number | null;
    direct_evidence_count: number;
    connected_evidence_count: number;
    historical_evidence_count: number;
    contradiction_evidence_count: number;
    sources: Array<EvidenceSourceReference & {
      evidence_roles: Array<"direct" | "connected" | "historical" | "contradiction" | string>;
      knowledge_node_ids: string[];
    }>;
    coverage_snapshot: Record<string, unknown>;
    portfolio_context: Record<string, unknown>;
  } | null;
  critique?: {
    id: string;
    model_used: string;
    critique_text: string;
    issues_found: string[];
    severity: string;
    input_tokens?: number | null;
    output_tokens?: number | null;
    created_at: string;
  } | null;
};

export type PatternReviewPage = {
  items: Array<{
    id: string;
    created_at: string;
    model_used: string;
    model_version: string | null;
    duration_ms: number | null;
    status: string;
    detail: string;
    label: string | null;
  }>;
  total: number;
  offset: number;
  limit: number;
};

export type PortfolioRangeHorizon = {
  label: "month" | "three_months";
  trading_days: number;
  bad_case_pct: number;
  bad_case_change: number;
  middle_pct: number;
  middle_change: number;
  good_case_pct: number;
  good_case_change: number;
  /** Share of replays whose loss reached the loss budget at any point. */
  budget_reached_share?: number | null;
};

/** Replays of the holdings' own daily history (GET /risk/portfolio/range). */
export type PortfolioRange = {
  version: string;
  status: "ready" | "partial" | "insufficient_data";
  paths: number;
  total_positions: number;
  covered_positions: number;
  covered_value?: number | null;
  history_days: number;
  history_start?: string | null;
  history_end?: string | null;
  loss_budget?: number | null;
  excluded: Array<{ ticker: string; reason: string }>;
  horizons: PortfolioRangeHorizon[];
  issues: string[];
};

export type PortfolioRiskState = {
  portfolio_data_review_count?: number;
  checked_at: string;
  last_refresh_at: string | null;
  refresh_interval_seconds: number;
  automation_enabled: boolean;
  market_data_enabled: boolean;
  assessment: {
    id: string;
    detected_at: string;
    packet_hash: string;
    result: {
      status: "ready" | "insufficient_data";
      cutoff: string;
      currency: string;
      covered_positions: number;
      total_positions: number;
      covered_value: number;
      matched_returns: number;
      latest_session_date?: string | null;
      historical_stress_loss: number | null;
      /** How many of the worst days were averaged; absent on older assessments. */
      tail_days?: number;
      covered_stress_loss?: number | null;
      covered_worst_observed_loss?: number | null;
      worst_observed_loss: number | null;
      worst_session: string[] | null;
      median_pair_correlation: number | null;
      excluded: Array<{ ticker: string; security_id?: string; reason: string }>;
      issues: string[];
      /** Disclosed but not blocking, such as a close the provider has not filled in yet. */
      notes?: string[];
      limitations: string[];
      positions: Array<{ ticker: string; security_id: string; weight_pct: number; signal_ref: string | null; return_1d_pct: number | null; volume_ratio: number | null; worst_session_impact?: number }>;
    };
  } | null;
  watch: {
    id: string;
    status: string;
    enabled: boolean;
    policy: { loss_budget: number; currency: string; max_age_hours: number };
    last_checked_at: string | null;
    triggered_at: string | null;
    detail: string | null;
    assessment: { assessment_id: string; decision: { state: string; uniform_reduction_to_budget_pct?: number } } | null;
  } | null;
  delivery: Array<{ status: string; queued_at: string; delivered_at: string | null }>;
  /** The current assessment against the current budget; null without a budget. */
  budget_check?: { state: "breached" | "within_sample_budget" | "unavailable"; detail: string; loss_budget?: number; uniform_reduction_to_budget_pct?: number } | null;
};

export type RiskSummary = {
  as_of: string;
  active_benchmark?: BenchmarkRecord | null;
  benchmark_current_price?: number | null;
  portfolio_return_pct?: number | null;
  benchmark_return_pct?: number | null;
  active_return_pct?: number | null;
  measurement_start?: string | null;
  top_sector?: string | null;
  top_sector_weight_pct: number;
  top_holding?: string | null;
  top_holding_weight_pct: number;
  concentration_hhi: number;
  sector_exposures: Array<{
    label: string;
    weight_pct: number;
    detail?: string | null;
  }>;
  asset_class_exposures: Array<{
    label: string;
    weight_pct: number;
    detail?: string | null;
  }>;
  top_positions: Array<{
    label: string;
    weight_pct: number;
    detail?: string | null;
  }>;
  current_regime?: {
    regime_type: string;
    in_words?: string | null;
    confidence: number;
    signal_source: string;
    start_date: string;
    end_date?: string | null;
  } | null;
  scenarios: Array<{
    name: string;
    scenario_description: string;
    total_portfolio_impact: number;
    portfolio_impact_json: Record<string, number>;
    computed_at: string;
  }>;
};

export type PerformanceAttribution = {
  as_of: string;
  period_start: string;
  window_days: number;
  method: string;
  total_beginning_value: number;
  total_ending_value: number;
  net_flow: number;
  gain: number;
  return_pct?: number | null;
  benchmark_ticker?: string | null;
  benchmark_return_pct?: number | null;
  active_return_pct?: number | null;
  covered_positions: number;
  total_positions: number;
  coverage_pct: number;
  unavailable_tickers: string[];
  items: Array<{
    ticker: string;
    name: string;
    sector: string;
    start_quantity: number;
    end_quantity: number;
    start_price: number;
    end_price: number;
    start_price_time: string;
    end_price_time: string;
    beginning_value: number;
    ending_value: number;
    net_flow: number;
    gain: number;
    contribution_pct: number;
    return_pct?: number | null;
    capital_return_pct?: number | null;
    transaction_count: number;
    data_status: string;
    status_detail?: string | null;
  }>;
};

export type DecisionReview = {
  id: string;
  decision_journal_id: string;
  outcome_assessment: string;
  actual_return?: number | null;
  mistake_preventable?: boolean | null;
  what_went_right?: string | null;
  what_went_wrong?: string | null;
  what_to_improve?: string | null;
  extracted_lessons: Array<{
    id: string;
    title: string;
    summary: string;
    lesson_type: string;
    created_at: string;
  }>;
  reviewed_at: string;
};

/** One recorded buy or sale, measured against simply holding the benchmark since. */
export type JournalTrade = {
  transaction_id: string;
  executed_at: string;
  action: "buy" | "sell";
  ticker: string | null;
  quantity: number;
  price: number | null;
  why: string | null;
  stock_return: number | null;
  index_return: number | null;
  /** Positive when the decision is ahead of the benchmark: a buy that beat it, a sale whose stock lagged it. */
  edge: number | null;
  measured_from: string | null;
  measured_to: string | null;
  unavailable: "market_data_off" | "no_price_history" | "no_close_since_trade" | null;
};

export type TradeJournal = {
  benchmark: string | null;
  generated_at: string;
  trades: JournalTrade[];
  compared: number;
  ahead: number;
};

export type DecisionJournal = {
  id: string;
  position_id?: string | null;
  position_label?: string | null;
  decision_type: string;
  rationale: string;
  expected_catalyst_timeframe?: string | null;
  expected_return?: number | null;
  created_at: string;
  reviews: DecisionReview[];
};

export type ReviewDomain = "investment" | "portfolio_data";
export type ReviewQueueCounts = Record<ReviewDomain, number>;

export type ReviewQueueItem = {
  id: string;
  item_type: string;
  item_id: string;
  item_label: string;
  review_domain: ReviewDomain;
  subject_id?: string | null;
  subject_type?: string | null;
  profile_id?: string | null;
  evidence_id?: string | null;
  source_claim?: { statement: string; source_name?: string | null; claim_time?: string | null } | null;
  experiment_id?: string | null;
  priority_score: number;
  status: string;
  trigger_reason: string;
  why_now_summary: string;
  next_action: string;
  signal_tags: string[];
  size_factor: number;
  evidence_change_factor: number;
  contradiction_pressure: number;
  thesis_drift: number;
  catalyst_proximity: number;
  coverage_weakness: number;
  reasoning_run_id?: string | null;
  created_at: string;
  /** Who acts on it: the owner, or Prophet itself (its research, outcome checks and own paper runs). */
  acted_on_by?: ReviewWork;
};

export type ReviewWork = "owner" | "prophet";

export type ReviewQueuePage = {
  items: ReviewQueueItem[];
  total: number;
  counts: ReviewQueueCounts;
  type_counts?: Record<string, number>;
  /** Items in this view that Prophet acts on itself. */
  prophets_work?: number;
};

export type Lesson = {
  id: string;
  title: string;
  summary: string;
  lesson_type: string;
  applicable_sectors: string[];
  applicable_regimes: string[];
  originating_decision_review_id?: string | null;
  originating_experiment_result_id?: string | null;
  experiment_family_id?: string | null;
  maturity_status: string;
  confidence_score: number;
  supporting_observations: number;
  contradicting_observations: number;
  neutral_observations: number;
  last_validated_at?: string | null;
  stale_after?: string | null;
  metadata_json: Record<string, unknown>;
  usage_count: number;
  created_at: string;
};

export type VerificationResult = {
  id: string;
  subject_id: string;
  subject_type: string;
  trigger: string;
  prior_stance: string;
  verified_stance: string;
  confidence_band: string;
  conclusion_changed: boolean;
  contradiction_coverage_status: string;
  missing_classes_found: string[];
  change_reasoning: string;
  what_would_falsify: string[];
  supporting_evidence_ids: string[];
  contradicting_evidence_ids: string[];
  verified_at: string;
};

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) { super(message); this.name = "ApiError"; }
}

export async function apiFetch<T>(
  path: string,
  init?: RequestInit,
  timeoutMs: number = API_TIMEOUT_MS,
): Promise<T> {
  const url = `${API_BASE}${path}`;
  const fallbackBase = alternateLoopbackBase(API_BASE);
  const fallbackUrl = fallbackBase ? `${fallbackBase}${path}` : null;
  const controller = new AbortController();
  const timeout = setTimeout(
    () => controller.abort(new DOMException("Request timed out", "AbortError")),
    timeoutMs,
  );
  let detachAbort: (() => void) | undefined;
  try {
    if (init?.signal) {
      const upstreamSignal = init.signal;
      if (init.signal.aborted) {
        controller.abort(upstreamSignal.reason);
      } else {
        const propagateAbort = () => controller.abort(upstreamSignal.reason);
        upstreamSignal.addEventListener("abort", propagateAbort, { once: true });
        detachAbort = () => upstreamSignal.removeEventListener("abort", propagateAbort);
      }
    }
    const requestInit: RequestInit = {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
      signal: controller.signal,
    };

    let response: Response;
    try {
      response = await fetch(url, requestInit);
    } catch (primaryErr) {
      if (!fallbackUrl) {
        throw primaryErr;
      }
      response = await fetch(fallbackUrl, requestInit);
    }

    if (!response.ok) {
      let errorDetail = "";
      try {
        const body = await response.json();
        errorDetail = body.detail || JSON.stringify(body);
      } catch {
        try {
          errorDetail = await response.text();
        } catch {
          errorDetail = response.statusText;
        }
      }
      throw new ApiError(errorDetail || `Request failed with status ${response.status}`, response.status);
    }

    if (response.status === 204) {
      return undefined as T;
    }
    return response.json() as Promise<T>;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof Error) {
      if (err.name === "AbortError") {
        throw new Error(`Request timeout: Prophet did not respond within ${Math.round(timeoutMs / 1000)}s for ${path}.`);
      }
      // Handle the generic "Failed to fetch" browser error for clarity
      if (err.message.toLocaleLowerCase().includes("failed to fetch")) {
        throw new Error(`Connectivity failure: unable to reach the Prophet backend at ${API_BASE}. Check that the local API is running.`);
      }
      throw err;
    }
    throw new Error("System transition error: An unexpected request failure occurred.");
  } finally {
    clearTimeout(timeout);
    detachAbort?.();
  }
}

export type ReconcileDiff = {
  ticker: string;
  kind: "missing_in_book" | "extra_in_book" | "quantity_mismatch";
  book_quantity: number;
  broker_quantity: number;
  delta: number;
};

export type CashDiscrepancy = {
  book_cash: number;
  broker_cash: number;
  delta: number;
};

export type ReconcileResponse = {
  in_sync: boolean;
  holdings_scope: "none" | "listed" | "complete";
  cash_status: "not_supplied" | "compared" | "book_unavailable";
  discrepancies: ReconcileDiff[];
  cash_discrepancy?: CashDiscrepancy | null;
  review_items_created: number;
};

export async function reconcileFromText(
  text: string,
  createReviewItems: boolean,
  listedOnly = false,
): Promise<ReconcileResponse> {
  return apiFetch<ReconcileResponse>("/portfolio/reconcile/text", {
    method: "POST",
    body: JSON.stringify({ text, create_review_items: createReviewItems, listed_only: listedOnly }),
  });
}

export async function correctTransaction(
  transactionId: string,
  payload: TransactionCorrectionRequest,
): Promise<Transaction> {
  return apiFetch<Transaction>(`/portfolio/transactions/${transactionId}/correct`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export type GraphSubjectList = {
  total: number;
  kinds: Array<{ kind: string; count: number }>;
  items: Array<{
    node_type: string;
    node_id: string;
    label: string;
    kind: string;
    connections: number;
    last_connected_at: string | null;
  }>;
};
