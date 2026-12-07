"use client";
import { DndContext, DragEndEvent, KeyboardSensor, PointerSensor, useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import { AlertTriangle, Lock, Package, PersonStanding } from "lucide-react";
import React, { useMemo, useRef } from "react";
import { fmtMin } from "@/lib/api";
import type { Block, Board } from "@/lib/types";
import { cx, STATUS_STYLE } from "./ui";

export interface GanttProps {
  board: Board;
  view: "tech" | "bay";
  ppm: number;                         // pixels per minute
  editable: boolean;
  highlight?: Set<number>;
  ghosts?: { job_id: number; tech_id: number; bay_id: number; start: number; end: number }[];
  filter?: (b: Block) => boolean;
  onSelect: (b: Block) => void;
  onMove?: (jobId: number, resourceId: number, start: number) => void;
  onResize?: (jobId: number, minutes: number) => void;
}

const ROW_H = 68;
const LABEL_W = 210;

export function Gantt({ board, view, ppm, editable, highlight, ghosts, filter, onSelect, onMove, onResize }: GanttProps) {
  const start = board.day_start, end = board.day_end;
  const width = (end - start) * ppm;
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }), useSensor(KeyboardSensor));
  const rows = view === "tech"
    ? board.technicians.map((t) => ({ id: t.id, kind: "tech" as const, t }))
    : board.bays.map((b) => ({ id: b.id, kind: "bay" as const, b }));
  const blocks = useMemo(() => [...board.blocks, ...board.completed].filter((b) => !filter || filter(b)), [board, filter]);
  const scroller = useRef<HTMLDivElement>(null);

  const onDragEnd = (e: DragEndEvent) => {
    if (!editable || !onMove) return;
    const b = e.active.data.current as Block | undefined;
    if (!b || b.start == null) return;
    const dm = Math.round(e.delta.x / ppm / 5) * 5;
    const overId = e.over?.id ? String(e.over.id) : null;
    const target = overId ? Number(overId.split("-")[1]) : view === "tech" ? b.tech_id! : b.bay_id!;
    const cur = view === "tech" ? b.tech_id : b.bay_id;
    if (dm === 0 && target === cur) return;
    onMove(b.job_id, target, b.start + dm);
  };

  const hours: number[] = [];
  for (let m = Math.ceil(start / 60) * 60; m <= end; m += 60) hours.push(m);
  const nowX = (board.now - start) * ppm;

  return (
    <DndContext sensors={sensors} onDragEnd={onDragEnd}>
      <div ref={scroller} className="scroll-thin relative overflow-x-auto rounded-xl border border-slate-200 bg-white">
        <div style={{ width: LABEL_W + width }} className="relative">
          {/* time header */}
          <div className="sticky top-0 z-20 flex h-8 border-b bg-white">
            <div style={{ width: LABEL_W }} className="sticky left-0 z-30 flex items-center border-r bg-white px-3 text-xs font-medium text-slate-500">
              {view === "tech" ? "Technician" : "Bay"}
            </div>
            <div className="relative" style={{ width }}>
              {hours.map((m) => (
                <div key={m} className="absolute top-0 h-full border-l border-slate-200 pl-1 text-[11px] text-slate-500" style={{ left: (m - start) * ppm }}>{fmtMin(m)}</div>
              ))}
            </div>
          </div>
          {rows.map((r) => (
            <Row key={`${r.kind}-${r.id}`} id={r.id} kind={r.kind} width={width} editable={editable}>
              <div style={{ width: LABEL_W, height: ROW_H }} className="sticky left-0 z-10 shrink-0 border-r bg-white px-3 py-1.5">
                {r.kind === "tech" ? <TechLabel t={r.t} /> : <BayLabel b={r.b} />}
              </div>
              <div className="relative" style={{ width, height: ROW_H, backgroundSize: `${15 * ppm}px 100%` }}>
                <div className="grid-bg absolute inset-0" style={{ backgroundSize: `${15 * ppm}px 100%` }} aria-hidden />
                {r.kind === "tech" && <Unavailable t={r.t} start={start} end={end} ppm={ppm} />}
                {r.kind === "bay" && r.b.hours && (
                  <>
                    <Hatch left={0} w={Math.max(0, (r.b.hours[0] - start) * ppm)} label="" />
                    <Hatch left={(r.b.hours[1] - start) * ppm} w={Math.max(0, (end - r.b.hours[1]) * ppm)} label="" />
                  </>
                )}
                {ghosts?.filter((g) => (view === "tech" ? g.tech_id : g.bay_id) === r.id).map((g) => (
                  <div key={`g${g.job_id}`} className="absolute top-2 rounded border-2 border-dashed border-slate-400/70 bg-slate-100/30"
                    style={{ left: (g.start - start) * ppm, width: (g.end - g.start) * ppm, height: ROW_H - 16 }} title="Published position (before)" />
                ))}
                {blocks.filter((b) => (view === "tech" ? b.tech_id : b.bay_id) === r.id && b.start != null).map((b) => (
                  <JobBlock key={`${b.job_id}-${b.status}-${b.start}`} b={b} start={start} ppm={ppm} editable={editable && b.status !== "active" && b.status !== "completed" && !b.locked}
                    highlight={!!highlight?.has(b.job_id)} onSelect={onSelect} onResize={onResize} />
                ))}
              </div>
            </Row>
          ))}
          {board.now >= start && board.now <= end && (
            <div className="pointer-events-none absolute bottom-0 top-0 z-10 w-0.5 bg-rose-500" style={{ left: LABEL_W + nowX }} aria-label={`Current time ${board.now_label}`}>
              <div className="absolute -left-7 top-1 rounded bg-rose-500 px-1 text-[10px] font-medium text-white">{board.now_label}</div>
            </div>
          )}
        </div>
      </div>
    </DndContext>
  );
}

function Row({ id, kind, width, editable, children }: { id: number; kind: string; width: number; editable: boolean; children: React.ReactNode }) {
  const { setNodeRef, isOver } = useDroppable({ id: `${kind}-${id}`, disabled: !editable });
  return <div ref={setNodeRef} className={cx("flex border-b last:border-b-0", isOver && "bg-brand-50/60")} style={{ minWidth: width }}>{children}</div>;
}

function TechLabel({ t }: { t: Board["technicians"][number] }) {
  const skills = Object.entries(t.skills).sort((a, b) => b[1] - a[1]).slice(0, 3);
  const loadTone = t.load_pct >= 90 ? "text-rose-600" : t.load_pct >= 70 ? "text-amber-600" : "text-emerald-700";
  return (
    <div className="flex h-full flex-col justify-center text-xs">
      <div className="flex items-center justify-between gap-1">
        <span className="truncate font-semibold text-slate-800">{t.name}</span>
        <span className={cx("rounded px-1 text-[10px] font-medium", t.availability === "available" ? "bg-emerald-50 text-emerald-700" : t.availability === "busy" ? "bg-sky-50 text-sky-700" : "bg-amber-50 text-amber-700")}>{t.availability}</span>
      </div>
      <div className="truncate text-[10px] text-slate-500">{skills.map(([k, v]) => `${k} ${v}`).join(" · ")}{t.certifications.length ? ` · ${t.certifications.join(", ")}` : ""}</div>
      <div className="text-[10px] text-slate-500"><span className={loadTone}>{t.load_pct}% load</span> · {t.remaining_allocated_minutes}/{t.remaining_capacity_minutes} min left{t.current_job ? ` · on ${t.current_job}` : ""}</div>
    </div>
  );
}

function BayLabel({ b }: { b: Board["bays"][number] }) {
  return (
    <div className="flex h-full flex-col justify-center text-xs">
      <div className="flex items-center justify-between"><span className="font-semibold text-slate-800">Bay {b.code}</span><span className={cx("rounded px-1 text-[10px]", b.held_by ? "bg-amber-100 text-amber-800" : b.busy_now ? "bg-sky-50 text-sky-700" : "bg-emerald-50 text-emerald-700")}>{b.held_by ? "vehicle on lift" : b.busy_now ? "busy" : "free"}</span></div>
      {b.held_by && <div className="truncate text-[10px] text-amber-800" title={b.held_by.reason}>{b.held_by.ro} until {b.held_by.until_label}</div>}
      <div className="text-[10px] text-slate-500">{b.capabilities.join(", ")}</div>
      <div className="text-[10px] text-slate-500">{b.hours_label}</div>
    </div>
  );
}

function Hatch({ left, w, label }: { left: number; w: number; label: string }) {
  if (w <= 0) return null;
  return (
    <div className="absolute top-0 h-full text-[10px] text-slate-500" title={label}
      style={{ left, width: w, backgroundImage: "repeating-linear-gradient(135deg, rgba(148,163,184,.28) 0 6px, transparent 6px 12px)" }}>
      {w > 50 && <span className="absolute bottom-0.5 left-1">{label}</span>}
    </div>
  );
}

function Unavailable({ t, start, end, ppm }: { t: Board["technicians"][number]; start: number; end: number; ppm: number }) {
  return (
    <>
      <Hatch left={0} w={Math.max(0, (t.shift[0] - start) * ppm)} label="off shift" />
      <Hatch left={(t.shift[1] - start) * ppm} w={Math.max(0, (end - t.shift[1]) * ppm)} label="off shift" />
      {t.break && <Hatch left={(t.break[0] - start) * ppm} w={(t.break[1] - t.break[0]) * ppm} label="break" />}
      {t.absences.map((a, i) => (
        <div key={i} className="absolute top-0 h-full border-x border-rose-300 text-[10px] font-medium text-rose-700" title={`${a.kind}: ${a.reason} (${a.label})`}
          style={{ left: (a.start - start) * ppm, width: (a.end - a.start) * ppm, backgroundImage: "repeating-linear-gradient(135deg, rgba(244,63,94,.18) 0 6px, transparent 6px 12px)" }}>
          <span className="absolute bottom-0.5 left-1 truncate">{a.kind.replace("_", " ")}</span>
        </div>
      ))}
    </>
  );
}

function JobBlock({ b, start, ppm, editable, highlight, onSelect, onResize }: { b: Block; start: number; ppm: number; editable: boolean; highlight: boolean; onSelect: (b: Block) => void; onResize?: (id: number, m: number) => void }) {
  const { attributes, listeners, setNodeRef, transform, isDragging } = useDraggable({ id: `job-${b.job_id}-${b.status}`, data: b, disabled: !editable });
  const resizeRef = useRef<{ x: number; w: number } | null>(null);
  const [previewW, setPreviewW] = React.useState<number | null>(null);
  const status = b.status === "completed" ? "completed" : b.display_status;
  const st = STATUS_STYLE[status] || STATUS_STYLE.scheduled;
  const left = (b.start! - start) * ppm;
  const w = Math.max(6, (previewW ?? (b.end! - b.start!)) * ppm);
  const style: React.CSSProperties = { left, width: w, height: ROW_H - 16, transform: transform ? `translate(${transform.x}px, ${transform.y}px)` : undefined, zIndex: isDragging ? 30 : 5 };
  const tooltip = `${b.customer ?? ""} · ${b.vehicle} (${b.registration})\n${b.name}\n${b.code} · ${b.ro}\n${b.start_label}–${b.end_label} (${b.end! - b.start!} min)\nStatus: ${status}${b.at_risk ? " · AT RISK" : ""}${b.waiting ? "\nCustomer waiting" : ""}${b.blocked_reasons.length ? "\n" + b.blocked_reasons.join("\n") : ""}${b.locked ? "\nLocked" : ""}`;
  const startResize = (e: React.PointerEvent) => {
    if (!editable || !onResize) return;
    e.stopPropagation();
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    resizeRef.current = { x: e.clientX, w: b.end! - b.start! };
  };
  const moveResize = (e: React.PointerEvent) => {
    if (!resizeRef.current) return;
    const mins = Math.max(5, Math.round((resizeRef.current.w + (e.clientX - resizeRef.current.x) / ppm) / 5) * 5);
    setPreviewW(mins);
  };
  const endResize = () => {
    if (!resizeRef.current) return;
    const m = previewW;
    resizeRef.current = null;
    setPreviewW(null);
    if (m && onResize && m !== b.end! - b.start!) onResize(b.job_id, m);
  };
  return (
    <>
      {b.overrun_from != null && (
        <div className="absolute top-2 rounded-r border border-dashed border-rose-400" title={`Overrun beyond planned finish ${b.overrun_from_label}`}
          style={{ left: (b.overrun_from - start) * ppm, width: Math.max(2, (b.end! - b.overrun_from) * ppm), height: ROW_H - 16, backgroundImage: "repeating-linear-gradient(45deg, rgba(244,63,94,.25) 0 5px, transparent 5px 10px)" }} />
      )}
      {b.projected_end != null && b.projected_end > b.end! && (
        <div className="absolute top-1 rounded border border-dashed border-amber-500" title={`Projected (if nothing changes): ${b.projected_start_label}–${b.projected_end_label}`}
          style={{ left: (b.end! - start) * ppm, width: (b.projected_end - b.end!) * ppm, height: ROW_H - 8, background: "rgba(245,158,11,.10)" }} />
      )}
      <div ref={setNodeRef} {...(editable ? listeners : {})} {...attributes} role="button" tabIndex={0} title={tooltip}
        onClick={() => onSelect(b)} onKeyDown={(e) => e.key === "Enter" && onSelect(b)}
        className={cx("absolute top-2 select-none overflow-hidden rounded-md border-l-4 px-1.5 py-1 text-[11px] leading-tight shadow-sm", st.bar,
          b.at_risk && "ring-2 ring-amber-400", highlight && "outline outline-2 outline-offset-1 outline-brand-600", editable ? "cursor-grab active:cursor-grabbing" : "cursor-pointer", isDragging && "opacity-80 shadow-lg")}
        style={style}>
        <div className="flex items-center gap-1 font-semibold">
          <span className="truncate">{b.customer ? b.customer.split(" ")[0] + " · " : ""}{b.vehicle}</span>
          {b.waiting && <PersonStanding className="h-3 w-3 shrink-0" aria-label="customer waiting" />}
          {!b.parts_ready && b.status !== "completed" && <Package className="h-3 w-3 shrink-0 text-rose-700" aria-label="parts not ready" />}
          {b.at_risk && <AlertTriangle className="h-3 w-3 shrink-0 text-amber-600" aria-label="at risk" />}
          {b.locked && <Lock className="h-3 w-3 shrink-0" aria-label="locked" />}
        </div>
        {w > 70 && <div className="truncate">{b.name}</div>}
        {w > 90 && <div className="truncate text-[10px] opacity-80">{b.start_label}–{b.end_label}{b.priority >= 4 ? " · P" + b.priority : ""}</div>}
        {editable && onResize && (
          <span onPointerDown={startResize} onPointerMove={moveResize} onPointerUp={endResize} onClick={(e) => e.stopPropagation()}
            className="absolute right-0 top-0 h-full w-2 cursor-ew-resize bg-black/10 hover:bg-black/25" aria-label="Resize duration" />
        )}
      </div>
    </>
  );
}
