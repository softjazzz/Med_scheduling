import { describe, expect, it } from "vitest";

import { primaryCommand } from "./workbenchCommands";

// S40 AC-03: at most one primary command in the period toolbar, chosen by workflow stage.
describe("primaryCommand", () => {
  it("defaults to generating when nothing further along is actionable", () => {
    expect(primaryCommand({ approveVisible: false, publishEnabled: false })).toBe("generate");
  });

  it("promotes publish once the viewed version can actually be published", () => {
    expect(primaryCommand({ approveVisible: false, publishEnabled: true })).toBe("publish");
  });

  it("puts a pending approval decision ahead of everything else", () => {
    expect(primaryCommand({ approveVisible: true, publishEnabled: false })).toBe("approve");
    expect(primaryCommand({ approveVisible: true, publishEnabled: true })).toBe("approve");
  });
});
