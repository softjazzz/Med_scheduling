import { describe, expect, it } from "vitest";

import type { S43ScheduleChangeRequest } from "../../api/s43aTypes";
import {
  canApproveChangeRequestOnH5,
  canDecideWeeklyApproval,
  canPeerRespondChangeRequest,
  canWithdrawChangeRequest,
  formatAuthLoginError,
  formatBccEventLabel,
  formatFileSize,
  isManagerRole,
  MAX_LEAVE_ATTACHMENT_BYTES,
  resolveLoginSubmission,
  validateLeaveAttachmentFile,
  validatePasswordStrengthClient,
} from "../s43aHelpers";

function makeChangeReq(overrides: Partial<S43ScheduleChangeRequest> = {}): S43ScheduleChangeRequest {
  return {
    id: "req-1",
    ward_id: "ward-1",
    period_id: "period-1",
    request_type: "shift_swap",
    requester_staff_id: "staff-a",
    requester_staff_code: "S001",
    requester_staff_name: "合成护士01",
    target_staff_id: "staff-b",
    target_staff_code: "S002",
    target_staff_name: "合成护士02",
    target_date: "2027-06-08",
    end_date: null,
    base_roster_version: 1,
    payload: {},
    note: null,
    status: "pending_peer",
    submitted_by: "user-a",
    submitted_at: "2027-06-01T00:00:00Z",
    decided_by: null,
    decided_at: null,
    decision_note: null,
    peer_responded_by: null,
    peer_responded_at: null,
    peer_note: null,
    auto_approved: false,
    auto_approve_fallback_reason: null,
    applied_roster_version: null,
    version: 1,
    ...overrides,
  };
}

describe("validateLeaveAttachmentFile", () => {
  it("accepts valid PNG, JPEG, and PDF files within 2 MiB", () => {
    expect(validateLeaveAttachmentFile({ name: "proof.png", type: "image/png", size: 1024 })).toEqual({
      valid: true,
    });
    expect(validateLeaveAttachmentFile({ name: "photo.jpg", type: "image/jpeg", size: 4096 })).toEqual({
      valid: true,
    });
    expect(
      validateLeaveAttachmentFile({
        name: "note.pdf",
        type: "application/pdf",
        size: MAX_LEAVE_ATTACHMENT_BYTES,
      }),
    ).toEqual({ valid: true });
  });

  it("rejects empty files, oversized files, and unsupported types or extensions", () => {
    const empty = validateLeaveAttachmentFile({ name: "empty.png", type: "image/png", size: 0 });
    expect(empty.valid).toBe(false);

    const big = validateLeaveAttachmentFile({
      name: "big.png",
      type: "image/png",
      size: MAX_LEAVE_ATTACHMENT_BYTES + 1,
    });
    expect(big.valid).toBe(false);
    if (!big.valid) expect(big.message).toContain("2 MiB");

    const badMime = validateLeaveAttachmentFile({ name: "evil.svg", type: "image/svg+xml", size: 100 });
    expect(badMime.valid).toBe(false);

    const badExt = validateLeaveAttachmentFile({ name: "script.exe", type: "image/png", size: 100 });
    expect(badExt.valid).toBe(false);
  });
});

describe("formatFileSize", () => {
  it("formats bytes, kilobytes, and megabytes cleanly", () => {
    expect(formatFileSize(null)).toBe("—");
    expect(formatFileSize(512)).toBe("512 B");
    expect(formatFileSize(1536)).toBe("1.5 KB");
    expect(formatFileSize(1.5 * 1024 * 1024)).toBe("1.50 MB");
  });
});

describe("validatePasswordStrengthClient", () => {
  it("requires at least 8 chars with both letters and digits", () => {
    expect(validatePasswordStrengthClient("Abc12345")).toBeNull();
    expect(validatePasswordStrengthClient("short1a")).toContain("8");
    expect(validatePasswordStrengthClient("12345678")).toContain("字母");
    expect(validatePasswordStrengthClient("abcdefgh")).toContain("数字");
  });
});

describe("resolveLoginSubmission", () => {
  it("uses token mode when token input is filled and username is empty even in password mode", () => {
    expect(
      resolveLoginSubmission({
        mode: "password",
        username: "",
        password: "",
        token: "  nst_abc123  ",
      }),
    ).toEqual({ kind: "token", token: "nst_abc123" });
  });

  it("uses password mode when username and password are provided", () => {
    expect(
      resolveLoginSubmission({
        mode: "password",
        username: " s43_head_a1 ",
        password: "S43Head123",
        token: "",
      }),
    ).toEqual({ kind: "password", username: "s43_head_a1", password: "S43Head123" });
  });

  it("returns validation errors when required fields are empty", () => {
    const noToken = resolveLoginSubmission({ mode: "token", username: "", password: "", token: "  " });
    expect(noToken.kind).toBe("error");
    const noUser = resolveLoginSubmission({ mode: "password", username: "", password: "", token: "" });
    expect(noUser.kind).toBe("error");
    const noPass = resolveLoginSubmission({
      mode: "password",
      username: "s43_head_a1",
      password: "",
      token: "",
    });
    expect(noPass.kind).toBe("error");
  });
});

describe("formatAuthLoginError", () => {
  it("formats 429 ACCOUNT_LOCKED and 401 INVALID_CREDENTIALS clearly", () => {
    expect(
      formatAuthLoginError(429, {
        code: "ACCOUNT_LOCKED",
        title: "密码连续错误次数过多，账号已暂时锁定 15 分钟",
        detail: "请于 2027-06-01T12:15:00Z 后重试",
      }),
    ).toContain("暂时锁定");

    expect(
      formatAuthLoginError(401, {
        code: "INVALID_CREDENTIALS",
        title: "账号或密码错误",
      }),
    ).toBe("账号或密码错误");
  });
});

describe("change request & H5 permission helpers", () => {
  it("only lets the target nurse respond to pending_peer requests", () => {
    const req = makeChangeReq({ status: "pending_peer", target_staff_id: "staff-b" });
    expect(canPeerRespondChangeRequest(req, true, "staff-b")).toBe(true);
    expect(canPeerRespondChangeRequest(req, true, "staff-a")).toBe(false);
    expect(canPeerRespondChangeRequest(req, false, "staff-b")).toBe(false);
    expect(canPeerRespondChangeRequest({ ...req, status: "pending" }, true, "staff-b")).toBe(false);
  });

  it("allows requester or writer to withdraw pending_peer and pending requests", () => {
    const peerReq = makeChangeReq({ status: "pending_peer", requester_staff_id: "staff-a" });
    expect(canWithdrawChangeRequest(peerReq, false, true, "staff-a")).toBe(true);
    expect(canWithdrawChangeRequest(peerReq, false, true, "staff-b")).toBe(false);
    expect(canWithdrawChangeRequest(peerReq, true, false, null)).toBe(true);
    expect(canWithdrawChangeRequest({ ...peerReq, status: "approved" }, true, false, null)).toBe(false);
  });

  it("guards published roster-mutating approvals on H5 while permitting draft and overtime_comp", () => {
    const swap = makeChangeReq({ status: "pending", request_type: "shift_swap" });
    const overtime = makeChangeReq({ status: "pending", request_type: "overtime_comp" });

    expect(canApproveChangeRequestOnH5(swap, false)).toEqual({ allowed: true, pcOnlyReason: null });
    const pubSwap = canApproveChangeRequestOnH5(swap, true);
    expect(pubSwap.allowed).toBe(false);
    expect(pubSwap.pcOnlyReason).toContain("PC");

    expect(canApproveChangeRequestOnH5(overtime, true)).toEqual({ allowed: true, pcOnlyReason: null });
  });

  it("checks manager roles and weekly approval decision roles", () => {
    expect(isManagerRole("head_nurse")).toBe(true);
    expect(isManagerRole("dept_head_nurse")).toBe(true);
    expect(isManagerRole("nursing_dept")).toBe(true);
    expect(isManagerRole("scheduler_specialist")).toBe(false);
    expect(isManagerRole("nurse")).toBe(false);

    expect(canDecideWeeklyApproval("dept_head_nurse")).toBe(true);
    expect(canDecideWeeklyApproval("nursing_dept")).toBe(true);
    expect(canDecideWeeklyApproval("head_nurse")).toBe(false);
  });

  it("resolves S43 BCC event labels with fallback", () => {
    expect(formatBccEventLabel("leave_request_approved", {})).toBe("请假申请已通过");
    expect(formatBccEventLabel("swap_auto_approved", {})).toBe("换班已自动生效");
    expect(formatBccEventLabel("roster_published", { roster_published: "班表发布通知" })).toBe(
      "班表发布通知",
    );
  });
});
