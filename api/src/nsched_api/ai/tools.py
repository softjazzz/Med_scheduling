"""Tools the assistant may call (S05-Q5, AC-13 .. AC-16).

Every tool reads or proposes; none writes the rule set, publishes or edits a
roster (AC-09). Inputs arrive as ``nsched-tool-input/v1`` and are validated
strictly; outputs are ``nsched-tool-result/v1``. Tool output holds staff codes
and descriptions regenerated from structured rules, never stored free-text
explanations or quotations (S19 AC-05).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nsched_api.auth import WardScope
from nsched_api.db import Conn
from nsched_api.domain import proposals
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.privacy import rule_for_model
from nsched_api.domain.pseudonym import Pseudonymizer, addresses
from nsched_api.domain.rule_catalog import CATALOG
from nsched_api.domain.rule_text import describe
from nsched_api.domain.rules import RuleEntry, head_entries, validate_entries

INPUT_SCHEMA = "nsched-tool-input/v1"
RESULT_SCHEMA = "nsched-tool-result/v1"
IDENTITY_FIELDS = frozenset(
    {"tenant", "tenant_id", "hospital", "ward", "ward_id", "user", "user_id", "role"}
)
ROLE_TEXT = {
    "nursing_dept": "护理部",
    "dept_head_nurse": "科护士长",
    "head_nurse": "护士长",
    "scheduler_specialist": "排班专员",
    "nurse": "护士",
}


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ToolContext:
    conn: Conn
    scope: WardScope
    ai_session_id: uuid.UUID
    call_id: str
    pseudo: Pseudonymizer
    trace_id: str = ""
    names: dict[str, str] = field(default_factory=dict)  # shift code -> display name


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    model: type[ToolInput]
    parameters: dict[str, Any]  # DSH parameter spec, see harness/tool-catalog.json
    handler: Callable[[ToolContext, Any], list[dict[str, Any]]]
    write: bool = False  # creates proposals: head nurses only

    def catalog_entry(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


REGISTRY: dict[str, Tool] = {}


def tool(
    name: str, description: str, model: type[ToolInput], parameters: dict[str, Any], **kw: Any
) -> Callable[[Callable[[ToolContext, Any], list[dict[str, Any]]]], Any]:
    def register(fn: Callable[[ToolContext, Any], list[dict[str, Any]]]) -> Any:
        REGISTRY[name] = Tool(name, description, model, parameters, fn, **kw)
        return fn

    return register


# -- shared views ----------------------------------------------------------------------------


def rule_view(ctx: ToolContext, entry: RuleEntry, roles: dict[str, str]) -> dict[str, Any]:
    """A stored rule as the model sees it: codes only, sensitive reasons hidden."""
    meta = entry.meta
    projected = rule_for_model(entry.model_dump(mode="json"))
    rule = projected["rule"]
    rule["business_label"] = ctx.pseudo.outbound(rule["business_label"])
    return {
        "rule_id": entry.rule.get("id"),
        "rule": rule,
        "description": describe(entry.rule, ctx.names),
        "source_level": meta.source_level,
        "origin": meta.origin,
        "reason": projected["meta"]["reason"],
        "quote": None,
        "valid_from": meta.valid_from.isoformat() if meta.valid_from else None,
        "valid_until": meta.valid_until.isoformat() if meta.valid_until else None,
        "review_on": meta.review_on.isoformat() if meta.review_on else None,
        "confirmed_by_role": ROLE_TEXT.get(roles.get(meta.confirmed_by or "", "")),
    }


def confirmer_roles(conn: Conn, entries: list[RuleEntry]) -> dict[str, str]:
    ids = sorted({e.meta.confirmed_by for e in entries if e.meta.confirmed_by})
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id::text AS id, role FROM app_user WHERE id::text = ANY(%s)", (ids,)
    ).fetchall()
    return {r["id"]: r["role"] for r in rows}


def selected_ids(value: Any) -> set[str]:
    """Staff codes named in any ``ids`` selector inside a rule."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "ids" and isinstance(item, list):
                found |= {str(v) for v in item}
            else:
                found |= selected_ids(item)
    elif isinstance(value, list):
        for item in value:
            found |= selected_ids(item)
    return found


# -- read-only tools -------------------------------------------------------------------------


# How rule parameters are written (fields of kind staff / shifts / dates / ...).
FORMATS: dict[str, str] = {
    "rule": "{id: 小写字母数字和连字符, template: 规则类型的 template, "
    "priority: hard|high|normal|low, business_label: 护士长看得懂的名称, params: {...}}；"
    "类型 T05.forbid 等写 template T05 并在 params.kind 填 forbid。"
    "某人固定在某些日子不上（或必须上）某班，用 T11 并把 priority 设为 hard；"
    "工时上限用 T06，basis 填 minutes，min / max 以分钟计（40 小时 = 2400）",
    "staff": "人员条件，可组合：{ids: [S005]} 指定人员；{labels_any: [N3, N4]} 层级或技能；"
    "{pools_any: [rotating]} 人员池；不填表示所有人",
    "shifts": "班次条件：{codes: [N]} 指定班种代码；{tags_any: [night]} 班种标签；"
    "{states: [work|rest]}；用 ward_profile_get 返回的班种代码",
    "dates": "日期条件：{range: {start: YYYY-MM-DD, end: YYYY-MM-DD}}、{weekdays: [5, 6]}"
    "（周一为 0）、{dates: [YYYY-MM-DD]}、{holidays: true}；不填表示每天",
    "meta": "{source_level: ward|personal|hospital|national, "
    "reason: 理由（针对个人或配对的规则必填）, valid_from, valid_until, review_on: YYYY-MM-DD, "
    "reason_sensitive: true|false}",
}


FIELD_KEYS = frozenset({"name", "kind", "label", "required", "min", "max", "options"})


class NoInput(ToolInput):
    pass


@tool(
    "ward_profile_get",
    "读取本科室概况：班种、人员数量和层级分布、当前规则集版本，以及可用的规则类型（写规则草案前先看规则类型的字段）。",
    NoInput,
    {},
)
def ward_profile_get(ctx: ToolContext, _args: NoInput) -> list[dict[str, Any]]:
    shifts = load_shift_types(ctx.conn, ctx.scope.ward_id)
    staff = load_staff(ctx.conn, ctx.scope.ward_id)
    version, entries = head_entries(ctx.conn, ctx.scope.ward_id)
    labels: dict[str, int] = {}
    pools: dict[str, int] = {}
    for s in staff:
        for label in s["labels"]:
            labels[label] = labels.get(label, 0) + 1
        for pool in s["pools"]:
            pools[pool] = pools.get(pool, 0) + 1
    return [
        {
            "shift_types": [
                {"code": s["code"], "name": s["display_name"], "state": s["state"]} for s in shifts
            ],
            "staff_count": len(staff),
            "labels": labels,
            "pools": pools,
            "rule_set_version": version,
            "rule_count": len(entries),
            "formats": FORMATS,
            "rule_types": [
                {
                    "id": t.id,
                    "template": t.template,
                    "name": t.name,
                    "description": t.description,
                    "fields": [
                        {k: v for k, v in f.items() if k in FIELD_KEYS and v not in (None, [])}
                        for f in t.as_json()["fields"]
                    ],
                    "defaults": t.defaults,
                }
                for t in CATALOG.values()
            ],
        }
    ]


class RuleSearch(ToolInput):
    query: str | None = Field(default=None, max_length=100)
    staff_code: str | None = Field(default=None, max_length=16)
    template: str | None = Field(default=None, max_length=8)
    limit: int = Field(default=20, ge=1, le=100)


@tool(
    "rule_search",
    "查找本科室当前的规则。可按关键词（规则名称或说明）、人员代号（如 S005）"
    "或规则类型（如 T03）筛选；不填条件则列出全部。",
    RuleSearch,
    {
        "query": {"type": "string", "description": "关键词，匹配规则名称或说明"},
        "staff_code": {"type": "string", "description": "人员代号，如 S005"},
        "template": {"type": "string", "description": "规则类型，如 T02、T03"},
        "limit": {"type": "integer", "description": "最多返回几条，默认 20"},
    },
)
def rule_search(ctx: ToolContext, args: RuleSearch) -> list[dict[str, Any]]:
    _version, entries = head_entries(ctx.conn, ctx.scope.ward_id)
    roles = confirmer_roles(ctx.conn, entries)
    found = []
    for entry in entries:
        if args.template and entry.rule.get("template") != args.template:
            continue
        if args.staff_code and args.staff_code not in selected_ids(entry.rule.get("params")):
            continue
        view = rule_view(ctx, entry, roles)
        # The default head is already public-safe; never hydrate private labels for search.
        public_label = ctx.pseudo.outbound(entry.rule.get("business_label", ""))
        if args.query and args.query not in f"{public_label} {view['description']}":
            continue
        found.append(view)
    return found[: args.limit]


class StaffLookup(ToolInput):
    alias: str | None = Field(default=None, max_length=2000)
    code: str | None = Field(default=None, max_length=16)
    label: str | None = Field(default=None, max_length=32)


@tool(
    "staff_lookup",
    "查人员代号。用户说的姓名或称呼不唯一时（显示为〔待确认人员：S001、S002〕"
    "或〔待确认人员组：组代号〕），"
    "用 alias 填完整候选标记，列出候选人后请用户确认；也可按代号或层级查。"
    "只返回代号、层级和人员池，不返回姓名。",
    StaffLookup,
    {
        "alias": {
            "type": "string",
            "description": "消息中的完整候选或候选组标记，不拆分、不编造组代号",
        },
        "code": {"type": "string", "description": "人员代号，如 S005"},
        "label": {"type": "string", "description": "层级或技能，如 N3"},
    },
)
def staff_lookup(ctx: ToolContext, args: StaffLookup) -> list[dict[str, Any]]:
    if not (args.alias or args.code or args.label):
        raise ToolError("TOOL_INPUT_INVALID", "请至少填写 alias、code 或 label 之一")
    raw_alias = (args.alias or "").strip()
    candidates: set[str] | frozenset[str] | None = None
    if raw_alias.startswith("〔待确认人员组："):
        candidates = ctx.pseudo.candidate_groups.get(raw_alias)
        if candidates is None:
            raise ToolError(
                "STAFF_CANDIDATES_CHANGED", "候选人员已变化或标记无效，请重新预览或指定人员代号"
            )
        alias = ""
    elif raw_alias.startswith("〔待确认人员：") and raw_alias.endswith("〕"):
        candidates = set(raw_alias.removeprefix("〔待确认人员：").removesuffix("〕").split("、"))
        alias = ""
    else:
        # Compatibility for older explicitly provided addresses; output still contains codes only.
        alias = raw_alias.removeprefix("〔待确认：").removesuffix("〕")
    found = []
    for s in load_staff(ctx.conn, ctx.scope.ward_id, include_archived=True):
        if candidates is not None and s["code"] not in candidates:
            continue
        if alias and alias not in {s["name"], s["employee_no"], *addresses(s["name"])}:
            continue
        if args.code and s["code"] != args.code:
            continue
        if args.label and args.label not in s["labels"]:
            continue
        found.append(
            {
                "code": s["code"],
                "labels": sorted(s["labels"]),
                "pools": sorted(s["pools"]),
                "active": s["archived_at"] is None,
            }
        )
    return found


class DraftCompile(ToolInput):
    entry: dict[str, Any]
    replaces: str | None = Field(default=None, max_length=64)


DRAFT_PARAMETERS: dict[str, Any] = {
    "entry": {
        "type": "json",
        "required": True,
        "description": "规则草案：{rule: {id, template, priority, business_label, params}, "
        "meta: {source_level, reason, valid_from, valid_until, review_on, reason_sensitive}}。"
        "人员只用代号（如 S005），日期用 YYYY-MM-DD。",
    },
    "replaces": {"type": "string", "description": "修改已有规则时，填被修改规则的 rule_id"},
}


def parse_entry(raw: dict[str, Any]) -> RuleEntry:
    try:
        entry = RuleEntry.model_validate(raw)
    except ValidationError as err:
        detail = "；".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()[:5]
        )
        raise ToolError("DRAFT_INVALID", f"规则草案格式不对：{detail}") from err
    meta = entry.meta.model_copy(update={"confirmed_by": None, "confirmed_at": None})
    return entry.model_copy(update={"meta": meta})


def merged(
    ctx: ToolContext, entry: RuleEntry | None, target: str | None
) -> tuple[int, list[RuleEntry], int]:
    """Head entries with the draft applied: (head version, entries, index of the draft).
    ``entry`` None removes ``target``."""
    version, entries = head_entries(ctx.conn, ctx.scope.ward_id)
    ids = [e.rule.get("id") for e in entries]
    if target is not None and target not in ids:
        raise ToolError("RULE_NOT_FOUND", f"没有 rule_id 为 {target} 的规则")
    if entry is None:
        return version, [e for e in entries if e.rule.get("id") != target], -1
    new_id = entry.rule.get("id")
    if target is None and new_id in ids:
        raise ToolError("RULE_ID_EXISTS", f"rule_id {new_id} 已存在；修改已有规则请填 replaces")
    if target is not None and new_id != target and new_id in ids:
        raise ToolError("RULE_ID_EXISTS", f"rule_id {new_id} 已被其他规则使用")
    if target is None:
        return version, [*entries, entry], len(entries)
    index = ids.index(target)
    return version, [*entries[:index], entry, *entries[index + 1 :]], index


def compile_view(ctx: ToolContext, entries: list[RuleEntry], index: int) -> dict[str, Any]:
    errors, warnings = validate_entries(ctx.conn, ctx.scope.ward_id, entries)
    out: dict[str, Any] = {"valid": not errors, "errors": errors, "warnings": warnings}
    if index >= 0:
        out["description"] = describe(entries[index].rule, ctx.names)
    return out


@tool(
    "rule_draft_compile",
    "试编译规则草案：在当前规则集上校验，返回错误、警告和护理语言说明，不写入任何东西。提出提议前先用它检查。",
    DraftCompile,
    DRAFT_PARAMETERS,
)
def rule_draft_compile(ctx: ToolContext, args: DraftCompile) -> list[dict[str, Any]]:
    entry = parse_entry(args.entry)
    _version, entries, index = merged(ctx, entry, args.replaces)
    return [compile_view(ctx, entries, index)]


class ProposalStatus(ToolInput):
    proposal_id: uuid.UUID


@tool(
    "proposal_status",
    "查看某个提议现在的状态（待确认、已确认、修改后确认、已拒绝、已失效、已过期）。",
    ProposalStatus,
    {"proposal_id": {"type": "string", "required": True, "description": "提议编号"}},
)
def proposal_status(ctx: ToolContext, args: ProposalStatus) -> list[dict[str, Any]]:
    row = ctx.conn.execute(
        "SELECT * FROM proposal WHERE id = %s AND ward_id = %s",
        (args.proposal_id, ctx.scope.ward_id),
    ).fetchone()
    if row is None:
        raise ToolError("PROPOSAL_NOT_FOUND", "没有这个提议")
    return [proposals.model_view(row, ctx.pseudo, ctx.names)]


# -- the one tool that proposes --------------------------------------------------------------


class ProposeChange(ToolInput):
    kind: proposals.Kind
    entry: dict[str, Any] | None = None
    target_rule_id: str | None = Field(default=None, max_length=64)
    quote: str = Field(min_length=1, max_length=500)
    origin: proposals.Origin = "interview"


@tool(
    "propose_rule_change",
    "向护士长提出规则修改：新增（rule.create，填 entry）、修改（rule.update，填 entry，"
    "rule.id 与原规则相同）或停用（rule.disable，填 target_rule_id）。quote 填护士长的原话。"
    "提议需要护士长在卡片上确认后才生效；你不能直接修改规则。先用 rule_draft_compile 检查草案。",
    ProposeChange,
    {
        "kind": {
            "type": "string",
            "enum": ["rule.create", "rule.update", "rule.disable"],
            "required": True,
            "description": "新增、修改或停用",
        },
        "entry": {k: v for k, v in DRAFT_PARAMETERS["entry"].items() if k != "required"},
        "target_rule_id": {"type": "string", "description": "修改或停用的规则编号"},
        "quote": {"type": "string", "required": True, "description": "护士长的原话"},
        "origin": {
            "type": "string",
            "enum": ["interview", "history_pattern", "change_followup", "nurse_request"],
            "description": "规则从哪里来，默认 interview（访谈）",
        },
    },
    write=True,
)
def propose_rule_change(ctx: ToolContext, args: ProposeChange) -> list[dict[str, Any]]:
    try:
        row = proposals.create(
            ctx.conn,
            ctx.scope,
            ai_session_id=ctx.ai_session_id,
            call_id=ctx.call_id,
            kind=args.kind,
            target=args.target_rule_id,
            raw_entry=args.entry,
            quote=args.quote,
            origin=args.origin,
            pseudo=ctx.pseudo,
            trace_id=ctx.trace_id,
        )
    except proposals.ProposalError as err:
        raise ToolError(err.code, err.message) from err
    return [
        proposals.model_view(row, ctx.pseudo, ctx.names)
        | {"next": "提议已生成，等护士长在卡片上确认；确认前规则不会生效，请告诉护士长去确认。"}
    ]


# -- running a call --------------------------------------------------------------------------

Status = Literal["ok", "error"]


def result(
    status: Status, items: list[dict[str, Any]], trace: str, error: dict[str, str] | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"schema": RESULT_SCHEMA, "status": status, "items": items}
    if error:
        out["error"] = error
    out["trace_id"] = trace
    return out


def error_result(code: str, message: str, trace: str) -> dict[str, Any]:
    return result("error", [], trace, {"code": code, "message": message})


def run(ctx: ToolContext, name: str, raw_input: Any) -> dict[str, Any]:
    t = REGISTRY.get(name)
    if t is None:
        return error_result("TOOL_UNKNOWN", f"没有工具 {name}", ctx.trace_id)
    if not isinstance(raw_input, dict):
        return error_result("TOOL_INPUT_INVALID", "input 必须是对象", ctx.trace_id)
    identity = sorted(IDENTITY_FIELDS & set(raw_input))
    if identity:
        return error_result(
            "IDENTITY_FIELD_FORBIDDEN",
            f"工具参数不能包含身份字段：{', '.join(identity)}；身份由会话确定",
            ctx.trace_id,
        )
    if t.write and not ctx.scope.principal.can_write_ward(ctx.scope.ward_id):
        return error_result("ROLE_FORBIDDEN", "当前用户只能查看，不能提出规则修改", ctx.trace_id)
    try:
        args = t.model.model_validate(raw_input)
    except ValidationError as err:
        detail = "；".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}" for e in err.errors()[:5]
        )
        return error_result("TOOL_INPUT_INVALID", f"参数不对：{detail}", ctx.trace_id)
    try:
        return result("ok", t.handler(ctx, args), ctx.trace_id)
    except ToolError as err:
        return error_result(err.code, err.message, ctx.trace_id)
