// S40 AC-03: the period toolbar shows at most one primary command, picked by workflow stage.
export type PrimaryCommand = "approve" | "publish" | "generate";

export function primaryCommand(state: { approveVisible: boolean; publishEnabled: boolean }): PrimaryCommand {
  if (state.approveVisible) return "approve";
  if (state.publishEnabled) return "publish";
  return "generate";
}
