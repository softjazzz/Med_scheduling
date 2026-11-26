import { createContext, useContext } from "react";

import type { Me, WardSummary } from "./api/types";

export interface Session {
  me: Me;
  ward: WardSummary;
  canWrite: boolean;
  /** Re-read ward versions (after rule or configuration changes). */
  refreshMe: () => Promise<void>;
  periodId: string | null;
  setPeriodId: (id: string | null) => void;
  /** Switch active ward (and optionally target period), e.g. from joint solve results. */
  selectWard: (wardId: string, periodId?: string | null) => void;
  /** The workbench reports whether it holds edits that leaving would discard (S21B). */
  setUnsaved: (unsaved: boolean) => void;
  /** Ask before discarding unsaved edits; resolves true when leaving may proceed. */
  confirmLeave: () => Promise<boolean>;
}

export const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("SessionContext missing");
  return session;
}

export function wardPath(session: Session, path = ""): string {
  return `/wards/${session.ward.id}${path}`;
}
