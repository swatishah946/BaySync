import type { Card as JC } from "@/components/TechJob";
export interface PartState { id: number; part: string; sku: string; qty: number; status: string; eta: string | null; supplier: string | null; note: string | null; available: number }
export interface Block {
  job_id: number; code: string; name: string; ro_id: number; ro: string; vehicle: string; registration: string; customer?: string | null; bay_hold?: boolean;
  status: string; display_status: string; at_risk: boolean; priority: number; waiting: boolean; skill: string;
  min_proficiency: number; certification: string | null; bay_capability: string; est_minutes: number; remaining_minutes: number;
  parts: PartState[]; parts_ready: boolean; blocked_reasons: string[]; vehicle_arrived: boolean; verification: string;
  authorized: boolean; interruptible: boolean; depends_on: string | null; dependency_done: boolean;
  promised_pickup: string | null; committed_pickup: string | null; actual_start: string | null; actual_end: string | null;
  instructions: string | null; defer_reason: string | null; pause_reason: string | null;
  tech_id?: number; bay_id?: number; start?: number; end?: number; start_label?: string; end_label?: string; locked?: boolean;
  projected_end?: number; projected_end_label?: string; projected_start_label?: string; overrun_from?: number; overrun_from_label?: string;
  unassigned_reason?: string | null; segments?: { start: number; end: number }[];
}
export interface TechRow {
  id: number; name: string; short: string; active: boolean; skills: Record<string, number>; certifications: string[];
  shift: [number, number]; shift_label: string; break: [number, number] | null; break_label: string | null;
  absences: { start: number; end: number; kind: string; reason: string; label: string }[];
  capacity_minutes: number; allocated_minutes: number; remaining_capacity_minutes: number; remaining_allocated_minutes: number;
  load_pct: number; availability: string; current_job: string | null;
}
export interface BayRow { id: number; code: string; capabilities: string[]; active: boolean; hours: [number, number]; hours_label: string; busy_now: boolean; allocated_minutes: number; held_by?: { ro_id: number; ro: string; reason: string; until_label: string } | null }
export interface Visit {
  ro_id: number; ro: string; customer: string | null; phone?: string | null; vehicle: string | null; registration: string | null;
  services: string[]; waiting: boolean; arrived: boolean; status: string; promise_label: string | null; estimate_label: string | null;
  requested_deadline_label?: string | null; bay_hold?: boolean;
}
export interface PlanVisit extends Visit {
  changes: { service: string; job: string; change: string[]; before: string | null; after: string | null; unassigned_reason: string | null }[];
  pickup: { promise: string | null; before: string | null; after: string | null; waiting: boolean } | null;
  effect: "better" | "worse" | "same" | "unscheduled"; needs_call: boolean; pre_existing: string | null;
}
export interface Outcome { kind?: string; label?: string; version?: number; actor?: string | null; at?: string | null; reason?: string; owner?: string; next_action?: string; affected?: { ro: string | null; service?: string; blocker?: string }[]; earliest_alternative?: string | null; proposal_ids?: number[]; recommended_id?: number; partial?: boolean }
export interface Disruption {
  id: number; family: string; family_label: string; source: string; severity: string; reason: string; status: string;
  status_label: string; pending: boolean; outcome: Outcome; owner: string | null; owner_label: string | null; next_action: string | null;
  resolved_version: number | null; resolved_by: string | null; visit: Visit | null; title: string; date: string; resolved_at: string | null;
  impact: { violations?: { rule: string; message: string; job_id: number }[]; predicted_late?: { ro: string; promised_label: string; predicted_label: string; delay: number }[]; affected_jobs?: number[]; proposal_ids?: number[] };
  facts: { type: string; reason: string; at: string }[]; entity: Record<string, unknown>; resolution: string | null; created_at: string; updated_at: string;
}
export interface Board {
  date: string; now: number; now_label: string; day_start: number; day_end: number; version: number; ops_revision: number;
  mode: "published" | "proposal"; proposal_id: number | null; technicians: TechRow[]; bays: BayRow[]; blocks: Block[]; completed: Block[];
  unassigned: Block[]; impact: { violations: { rule: string; message: string; job_id: number }[]; predicted_late: { ro_id: number; ro: string; promised_label: string; predicted_label: string; delay: number }[]; affected_jobs: number[] };
  disruptions: Disruption[]; validation: { rule: string; message: string; job_id?: number; resource?: string }[];
}
export interface DiffRow {
  job_id: number; job: string; ro: string; change: string[]; unassigned_reason: string | null;
  before: { tech: string; bay: string; start_label: string; end_label: string } | null;
  after: { tech: string; bay: string; start_label: string; end_label: string } | null;
}
export interface PlanSummary {
  id: number; kind: string; strategy: string; label: string; engine: string; status: string; recommended: boolean; base_version: number;
  draft_revision: number; valid: boolean; violations: number; jobs_moved: number; technician_changes: number; on_time: string;
  on_time_prob: number | null; late_minutes: number; unassigned_count: number; idle_minutes: number; sourcing_cost_paise: number;
  disruption_ids: number[]; created_at: string; updated_at: string;
  valid_until_label: string | null; pickups_changed: { ro: string; promised_label: string; before_label: string | null; after_label: string; waiting: boolean }[];
  unassigned_reasons: { job_id: number; job: string; reason: string }[]; superseded_reason: string[]; revised_by: number | null;
  source_proposal_id: number | null; explanation: string[];
  date: string; superseded_by?: { version: number; actor: string; at: string; proposal_id: number } | null;
  comparison?: { keep_order: Record<string, number | null>; recovery: Record<string, number | null> } | null;
  waiting_late_minutes?: number; move_cost?: number; imminent_moved?: number; staged_moved?: number; late_max?: number;
  cases: { id: number; family_label: string; reason: string; title: string; status: string }[];
  visits: PlanVisit[]; summary_line: string; benefits: string[]; worse: string[]; calls: string[];
}
export interface PlanDetail extends PlanSummary {
  assignments: { job_id: number; tech_id: number; bay_id: number; start: number; end: number }[];
  unassigned: Record<string, string>; locks: Record<string, string>; duration_overrides: Record<string, number>;
  metrics: { risk?: { mean_on_time_prob: number | null; expected_total_delay_min: number; p90_max_delay_min: number; samples: number; label: string; per_ro: Record<string, { on_time_prob: number; p90_completion: number | null }> }; pickups_changed?: { ro: string; promised_label: string; before_label: string | null; after_label: string; waiting: boolean }[]; solve_ms?: Record<string, number | string>; [k: string]: unknown };
  validation: { rule: string; message: string; job_id?: number; resource?: string }[];
  diff: DiffRow[];
}

export interface Day { date: string; is_today: boolean; technician: { name: string; skills: Record<string, number>; certifications: string[]; shift_label: string; break_label: string | null }; now_label: string; version: number; current: JC | null; queue: JC[]; completed: JC[]; availability: { kind: string; label: string; reason: string; active_now: boolean }[]; workload: { allocated_minutes: number; capacity_minutes: number; pct: number } }
