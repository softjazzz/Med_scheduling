// Inline cell shift picker with server-computed 150ms compliance dots and same-day oncall slots (S31 AC-05, AC-06).
// Preserves `.cell-editor`, `role="dialog"`, `aria-label="选择班次"`, and `.shift-option` text prefix `^${code} `.

import { useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api/client";
import type {
  CellCandidateOption,
  CellCandidatesResponse,
  OncallEntry,
  OncallSlot,
  RosterVersion,
  ShiftType,
} from "../api/types";
import { ONCALL_SLOT_TEXT } from "../labels";
import { buildRosterPayload, type Draft, shiftSlotFromTags } from "../state/draft";

export interface CellPopoverProps {
  pbase: string;
  wardId: string;
  roster: RosterVersion;
  draft: Draft;
  staffCode: string;
  staffName: string;
  dateIndex: number;
  top: number;
  left: number;
  shifts: ReadonlyMap<string, ShiftType>;
  onSelectPrimary: (shiftCode: string) => void;
  onSelectOncall: (slot: OncallSlot, shiftCode: string | null) => void;
  onClearAllOncall: () => void;
  onClose: () => void;
}

export function CellPopover({
  pbase,
  wardId,
  roster,
  draft,
  staffCode,
  staffName,
  dateIndex,
  top,
  left,
  shifts,
  onSelectPrimary,
  onSelectOncall,
  onClearAllOncall,
  onClose,
}: CellPopoverProps) {
  const date = roster.dates[dateIndex] ?? "";
  const currentPrimary = draft.cells[staffCode]?.[dateIndex] ?? "";
  const currentOncall: readonly OncallEntry[] = draft.oncall[`${staffCode}|${date}`] ?? [];

  const { primaryShifts, oncallShifts } = useMemo(() => {
    const primary: ShiftType[] = [];
    const oncall: { shift: ShiftType; slot: OncallSlot }[] = [];
    for (const s of shifts.values()) {
      const slot = shiftSlotFromTags(s.tags);
      if (slot === "primary") primary.push(s);
      else oncall.push({ shift: s, slot });
    }
    return { primaryShifts: primary, oncallShifts: oncall };
  }, [shifts]);

  const [candidates, setCandidates] = useState<Map<string, CellCandidateOption>>(() => new Map());
  const [loading, setLoading] = useState(false);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);
  const reqSeq = useRef(0);

  useEffect(() => {
    if (!date) return;
    const seq = ++reqSeq.current;
    setLoading(true);
    const payload = buildRosterPayload(draft, roster, wardId);
    api
      .query<CellCandidatesResponse>(`${pbase}/rosters/cell-candidates`, {
        base_version: roster.version,
        staff: staffCode,
        date,
        ...payload,
      })
      .then((res) => {
        if (seq !== reqSeq.current) return;
        const map = new Map<string, CellCandidateOption>();
        for (const opt of res.options) {
          map.set(`${opt.slot}|${opt.shift_code}`, opt);
        }
        setCandidates(map);
        setElapsedMs(res.elapsed_ms);
      })
      .catch(() => {
        // Non-blocking: draft editing still works if compliance check fails
      })
      .finally(() => {
        if (seq === reqSeq.current) setLoading(false);
      });
  }, [pbase, wardId, roster, draft, staffCode, date]);

  const popoverWidth = Math.min(256, Math.max(220, window.innerWidth - 16));
  const clampedLeft = Math.max(8, Math.min(left, window.innerWidth - popoverWidth - 8));
  const maxTop = Math.max(8, window.innerHeight - (oncallShifts.length > 0 ? 320 : 240));
  const clampedTop = Math.max(8, Math.min(top, maxTop));

  return (
    <>
      <div className="editor-mask" onClick={onClose} />
      <div
        className="cell-editor"
        style={{ top: clampedTop, left: clampedLeft, width: popoverWidth }}
        role="dialog"
        aria-label="选择班次"
        data-candidates-loading={loading ? "true" : "false"}
        data-candidates-ms={elapsedMs !== null ? String(elapsedMs) : undefined}
      >
        <div className="cell-editor-title">
          <span>{staffName} · {date}</span>
          {loading && <span className="cell-editor-hint">校验中…</span>}
        </div>
        <div className="cell-editor-options">
          {primaryShifts.map((s) => {
            const cand = candidates.get(`primary|${s.code}`);
            const reasonText = cand
              ? cand.compliant
                ? "合规"
                : `违规：${cand.reasons.join("；") || `${cand.hard_violations} 处硬违规`}`
              : undefined;
            return (
              <button
                key={s.code}
                type="button"
                className={`shift-option${currentPrimary === s.code ? " active" : ""}`}
                style={{ borderColor: s.color }}
                title={reasonText}
                data-shift-code={s.code}
                data-compliant={cand ? String(cand.compliant) : undefined}
                onClick={() => {
                  onSelectPrimary(s.code);
                  onClose();
                }}
              >
                <i style={{ background: s.color }} />
                {s.code} {s.display_name}
                {cand && (
                  <span
                    className={`compliance-dot ${cand.compliant ? "ok" : "violated"}`}
                    aria-hidden="true"
                  />
                )}
              </button>
            );
          })}
        </div>
        {oncallShifts.length > 0 && (
          <div className="cell-editor-oncall">
            <div className="cell-editor-subtitle">同日附加听班</div>
            <div className="cell-editor-options">
              {oncallShifts.map(({ shift: s, slot }) => {
                const cand = candidates.get(`${slot}|${s.code}`);
                const active = currentOncall.some((o) => o.slot === slot && o.shift_code === s.code);
                const reasonText = cand
                  ? cand.compliant
                    ? `${ONCALL_SLOT_TEXT[slot]}：合规`
                    : `${ONCALL_SLOT_TEXT[slot]}违规：${cand.reasons.join("；") || `${cand.hard_violations} 处硬违规`}`
                  : ONCALL_SLOT_TEXT[slot];
                return (
                  <button
                    key={`${slot}-${s.code}`}
                    type="button"
                    className={`oncall-option${active ? " active" : ""}`}
                    style={{ borderColor: s.color }}
                    title={reasonText}
                    data-oncall-code={s.code}
                    data-oncall-slot={slot}
                    data-compliant={cand ? String(cand.compliant) : undefined}
                    onClick={() => onSelectOncall(slot, active ? null : s.code)}
                  >
                    <i style={{ background: s.color }} />
                    {s.code} {s.display_name}
                    {cand && (
                      <span
                        className={`compliance-dot ${cand.compliant ? "ok" : "violated"}`}
                        aria-hidden="true"
                      />
                    )}
                  </button>
                );
              })}
              {currentOncall.length > 0 && (
                <button
                  type="button"
                  className="oncall-option oncall-clear"
                  onClick={onClearAllOncall}
                >
                  清除听班
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </>
  );
}
