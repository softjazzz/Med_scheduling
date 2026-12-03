// Pure logic helpers for S43 Wave 3A (Caps 1, 2, 3, 5).

import type {
  LeaveRequestStatus,
  LeaveRequestType,
  S43ChangeRequestStatus,
  S43ScheduleChangeRequest,
} from "../api/s43aTypes";
import type { UserRole } from "../api/types";

export const MAX_LEAVE_ATTACHMENT_BYTES = 2 * 1024 * 1024; // 2 MiB

export const ALLOWED_ATTACHMENT_MIMES = [
  "image/png",
  "image/jpeg",
  "application/pdf",
] as const;

export const ALLOWED_ATTACHMENT_ACCEPT =
  ".png,.jpg,.jpeg,.pdf,image/png,image/jpeg,application/pdf";

const EXTENSIONS_BY_MIME: Record<string, readonly string[]> = {
  "image/png": ["", ".png"],
  "image/jpeg": ["", ".jpg", ".jpeg"],
  "application/pdf": ["", ".pdf"],
};

export const LEAVE_TYPE_TEXT: Record<LeaveRequestType, string> = {
  annual: "年假",
  sick: "病假",
  personal: "事假",
  maternity: "产假/陪产假",
  other: "其他",
};

export const LEAVE_STATUS_TEXT: Record<LeaveRequestStatus, string> = {
  pending_approval: "待审批",
  approved: "已通过",
  rejected: "已驳回",
  withdrawn: "已撤回",
};

export const LEAVE_STATUS_COLOR: Record<LeaveRequestStatus, string> = {
  pending_approval: "gold",
  approved: "green",
  rejected: "red",
  withdrawn: "default",
};

export const S43_CHANGE_REQUEST_STATUS_TEXT: Record<S43ChangeRequestStatus, string> = {
  pending_peer: "待同事确认",
  peer_declined: "同事已拒绝",
  pending: "待审批",
  approved: "已通过",
  rejected: "已驳回",
  withdrawn: "已撤回",
};

export const S43_CHANGE_REQUEST_STATUS_COLOR: Record<S43ChangeRequestStatus, string> = {
  pending_peer: "blue",
  peer_declined: "magenta",
  pending: "gold",
  approved: "green",
  rejected: "red",
  withdrawn: "default",
};

export const S43_BCC_EVENT_LABELS: Record<string, string> = {
  leave_request_approved: "请假申请已通过",
  leave_request_rejected: "请假申请已驳回",
  swap_peer_requested: "收到换班确认请求",
  swap_peer_accepted: "同事已同意换班",
  swap_peer_declined: "同事已拒绝换班",
  swap_auto_approved: "换班已自动生效",
  support_request_approved: "跨区支援申请已通过",
  support_request_rejected: "跨区支援申请已驳回",
};

export function formatBccEventLabel(
  eventType: string,
  baseLabels: Record<string, string>,
): string {
  return S43_BCC_EVENT_LABELS[eventType] ?? baseLabels[eventType] ?? eventType;
}

export function validateLeaveAttachmentFile(file: {
  name: string;
  type: string;
  size: number;
}): { valid: true } | { valid: false; message: string } {
  if (file.size <= 0) {
    return { valid: false, message: "附件内容为空，请上传有效的 PNG、JPEG 或 PDF 文件" };
  }
  if (file.size > MAX_LEAVE_ATTACHMENT_BYTES) {
    return { valid: false, message: "附件体积不能超过 2 MiB" };
  }
  const mime = (file.type || "").split(";", 1)[0]?.trim().toLowerCase() ?? "";
  const allowedExts = EXTENSIONS_BY_MIME[mime];
  if (!allowedExts) {
    return { valid: false, message: "仅支持 PNG、JPEG 或 PDF 格式的证明附件" };
  }
  const dotIdx = file.name.lastIndexOf(".");
  const ext = dotIdx >= 0 ? file.name.slice(dotIdx).toLowerCase() : "";
  if (!allowedExts.includes(ext)) {
    return { valid: false, message: "附件扩展名与格式不匹配，仅支持 .png、.jpg/.jpeg 或 .pdf" };
  }
  return { valid: true };
}

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function validatePasswordStrengthClient(password: string): string | null {
  if (password.length < 8) {
    return "新密码长度不能少于 8 位";
  }
  if (password.length > 128) {
    return "新密码长度不能超过 128 位";
  }
  if (!/[A-Za-z]/.test(password)) {
    return "新密码必须同时包含字母和数字（缺少字母）";
  }
  if (!/[0-9]/.test(password)) {
    return "新密码必须同时包含字母和数字（缺少数字）";
  }
  return null;
}

export type LoginSubmission =
  | { kind: "token"; token: string }
  | { kind: "password"; username: string; password: string }
  | { kind: "error"; message: string };

export function resolveLoginSubmission(input: {
  mode: "password" | "token";
  username: string;
  password: string;
  token: string;
}): LoginSubmission {
  const cleanUser = input.username.trim();
  const cleanToken = input.token.trim();

  if (input.mode === "token" || (cleanToken.length > 0 && cleanUser.length === 0)) {
    if (!cleanToken) {
      return { kind: "error", message: "请输入访问令牌" };
    }
    return { kind: "token", token: cleanToken };
  }

  if (!cleanUser) {
    return { kind: "error", message: "请输入登录账号" };
  }
  if (!input.password) {
    return { kind: "error", message: "请输入登录密码" };
  }
  return { kind: "password", username: cleanUser, password: input.password };
}

export function formatAuthLoginError(
  status: number,
  body: Record<string, unknown> | null,
): string {
  const code = typeof body?.code === "string" ? body.code : "";
  const title = typeof body?.title === "string" ? body.title : "";
  const detail = typeof body?.detail === "string" ? body.detail : "";

  if (status === 429 || code === "ACCOUNT_LOCKED") {
    const base = title || "密码连续错误次数过多，账号已暂时锁定 15 分钟";
    return detail ? `${base}：${detail}` : base;
  }
  if (status === 401 || code === "INVALID_CREDENTIALS") {
    return title || "账号或密码错误";
  }
  if (title) {
    return detail ? `${title}：${detail}` : title;
  }
  return "登录失败，请稍后重试";
}

export function canPeerRespondChangeRequest(
  req: S43ScheduleChangeRequest,
  isNurse: boolean,
  myStaffId: string | null,
): boolean {
  return (
    isNurse &&
    Boolean(myStaffId) &&
    req.status === "pending_peer" &&
    req.target_staff_id === myStaffId
  );
}

export function canWithdrawChangeRequest(
  req: S43ScheduleChangeRequest,
  canWrite: boolean,
  isNurse: boolean,
  myStaffId: string | null,
): boolean {
  if (req.status !== "pending" && req.status !== "pending_peer") return false;
  return canWrite || (isNurse && req.requester_staff_id === myStaffId);
}

export function canApproveChangeRequestOnH5(
  req: S43ScheduleChangeRequest,
  periodPublished: boolean,
): { allowed: boolean; pcOnlyReason: string | null } {
  if (req.status !== "pending") {
    return { allowed: false, pcOnlyReason: null };
  }
  if (req.request_type === "overtime_comp") {
    return { allowed: true, pcOnlyReason: null };
  }
  if (!periodPublished) {
    return { allowed: true, pcOnlyReason: null };
  }
  return {
    allowed: false,
    pcOnlyReason: "已发布班表的变更生效请在 PC 端批准（移动端可驳回）",
  };
}

export function isManagerRole(role: UserRole): boolean {
  return role === "head_nurse" || role === "dept_head_nurse" || role === "nursing_dept";
}

export function canDecideWeeklyApproval(role: UserRole): boolean {
  return role === "dept_head_nurse" || role === "nursing_dept";
}
