"""Administrative command line (owner role): migrations, tenants, users, tokens, demo data.

Usage (owner connection string in NSCHED_OWNER_DSN):
    python -m nsched_api.cli migrate
    python -m nsched_api.cli create-tenant 演示医院
    python -m nsched_api.cli create-site <tenant> main 本部
    python -m nsched_api.cli create-ward <tenant> W1 心内一病区 --sites main,branch
    python -m nsched_api.cli create-user <tenant> 护士长 head_nurse --wards <ward>
    python -m nsched_api.cli issue-token <user> [--days 30]
    python -m nsched_api.cli seed-demo --tokens-file <path>

Tokens are printed (issue-token) or written to a file (seed-demo); only hashes
are stored in the database.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from psycopg.types.json import Jsonb

from nsched_api import admin, migrate
from nsched_api.db import Conn, connect_dicts
from nsched_api.domain.rule_memory import stamp
from nsched_api.domain.rules import RuleEntry
from nsched_api.domain.templates import TEMPLATES
from nsched_api.routes.shift_types import insert_shift_type
from nsched_api.routes.staff import insert_staff


def owner_dsn() -> str:
    dsn = os.environ.get("NSCHED_OWNER_DSN")
    if not dsn:
        raise SystemExit("NSCHED_OWNER_DSN is not set")
    return dsn


def connect() -> Conn:
    return connect_dicts(owner_dsn())


def _sqlalchemy_url(dsn: str) -> str:
    parts = dict(p.split("=", 1) for p in dsn.split())
    return (
        f"postgresql+psycopg://{parts['user']}@{parts.get('host', '127.0.0.1')}:"
        f"{parts.get('port', '5432')}/{parts['dbname']}"
    )


LEVELS = ["N0", "N1", "N1", "N2", "N2", "N2", "N3", "N3", "N4"]


def seed_demo(conn: Conn, n_staff: int, template: str, seed: int) -> dict:
    """A synthetic hospital: two sites, one ward on both, a head nurse and a nurse."""
    rng = random.Random(seed)
    tenant = admin.create_tenant(conn, "演示医院（合成数据）")
    main = admin.create_site(conn, tenant, "main", "本部")
    branch = admin.create_site(conn, tenant, "branch", "分院")
    ward = admin.create_ward(conn, tenant, "W1", "心内一病区", [main, branch])
    head = admin.create_user(conn, tenant, "演示护士长", "head_nurse", [ward])
    nurse = admin.create_user(conn, tenant, "演示护士", "nurse", [ward])
    for i in range(n_staff):
        insert_staff(
            conn,
            tenant,
            ward,
            {
                "code": f"S{i + 1:03d}",
                "employee_no": f"D{i + 1:04d}",
                "name": f"合成护士{i + 1:02d}",
                "labels": [LEVELS[rng.randrange(len(LEVELS))]],
                "pools": ["rotating"],
                "target_minutes": 160 * 60,
            },
        )
    t = TEMPLATES[template]
    for i, shift in enumerate(t["shift_types"]):
        insert_shift_type(conn, tenant, ward, {"sort_order": i * 10} | shift)
    seeded = [RuleEntry.model_validate(e) for e in t["rules"]]
    entries = [e.model_dump(mode="json") for e in stamp(seeded, [], str(head), datetime.now(UTC))]
    conn.execute(
        "INSERT INTO rule_set_version "
        "(tenant_id, ward_id, version, rules, note, created_by, public_note) "
        "VALUES (%s, %s, 1, %s, %s, %s, true)",
        (tenant, ward, Jsonb(entries), f"套用模板：{t['name']}", head),
    )
    conn.execute("UPDATE ward SET rule_set_version = 1, config_version = 1 WHERE id = %s", (ward,))
    return {
        "tenant": str(tenant),
        "ward": str(ward),
        "head_nurse_token": admin.issue_token(conn, head),
        "nurse_token": admin.issue_token(conn, nurse),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nsched_api.cli", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    p = sub.add_parser("create-tenant")
    p.add_argument("name")
    p = sub.add_parser("create-site")
    p.add_argument("tenant", type=uuid.UUID)
    p.add_argument("code")
    p.add_argument("name")
    p = sub.add_parser("create-department")
    p.add_argument("tenant", type=uuid.UUID)
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("--campus", default=None)
    p = sub.add_parser("create-ward")
    p.add_argument("tenant", type=uuid.UUID)
    p.add_argument("code")
    p.add_argument("name")
    p.add_argument("--sites", default="")
    p.add_argument("--department", default=None)
    p = sub.add_parser("create-user")
    p.add_argument("tenant", type=uuid.UUID)
    p.add_argument("display_name")
    p.add_argument(
        "role",
        choices=["nursing_dept", "dept_head_nurse", "head_nurse", "scheduler_specialist", "nurse"],
    )
    p.add_argument("--wards", default="")
    p.add_argument("--staff-id", type=uuid.UUID, default=None)
    p.add_argument("--employee-no", default=None)
    p.add_argument("--job-title", default=None)
    p.add_argument("--department", default=None)
    p = sub.add_parser("issue-token")
    p.add_argument("user", type=uuid.UUID)
    p.add_argument("--days", type=int, default=30)
    p = sub.add_parser("seed-demo")
    p.add_argument("--tokens-file", type=Path, required=True)
    p.add_argument("--staff", type=int, default=30)
    p.add_argument("--template", default="apn", choices=sorted(TEMPLATES))
    p.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    if args.command == "migrate":
        migrate.upgrade(_sqlalchemy_url(owner_dsn()))
        print("migrated")
        return
    with connect() as conn:
        if args.command == "create-tenant":
            print(admin.create_tenant(conn, args.name))
        elif args.command == "create-site":
            print(admin.create_site(conn, args.tenant, args.code, args.name))
        elif args.command == "create-department":
            campus_id: uuid.UUID | None = None
            if args.campus:
                campus_row = conn.execute(
                    "SELECT id FROM site WHERE tenant_id = %s AND (code = %s OR id::text = %s)",
                    (args.tenant, args.campus, args.campus),
                ).fetchone()
                if campus_row is None:
                    raise SystemExit("unknown campus")
                campus_id = campus_row["id"]
            print(admin.create_department(conn, args.tenant, args.code, args.name, campus_id))
        elif args.command == "create-ward":
            codes = [c for c in args.sites.split(",") if c]
            rows = conn.execute(
                "SELECT id FROM site WHERE tenant_id = %s AND code = ANY(%s)", (args.tenant, codes)
            ).fetchall()
            if len(rows) != len(codes):
                raise SystemExit("unknown site code")
            dept_id: uuid.UUID | None = None
            if args.department:
                dept_row = conn.execute(
                    "SELECT id FROM department "
                    "WHERE tenant_id = %s AND (code = %s OR id::text = %s)",
                    (args.tenant, args.department, args.department),
                ).fetchone()
                if dept_row is None:
                    raise SystemExit("unknown department")
                dept_id = dept_row["id"]
            print(
                admin.create_ward(
                    conn,
                    args.tenant,
                    args.code,
                    args.name,
                    [r["id"] for r in rows],
                    department_id=dept_id,
                )
            )
        elif args.command == "create-user":
            wards = [uuid.UUID(w) for w in args.wards.split(",") if w]
            user_id = admin.create_user(
                conn,
                args.tenant,
                args.display_name,
                args.role,
                wards,
                staff_id=args.staff_id,
                employee_no=args.employee_no,
                job_title=args.job_title,
            )
            if args.department:
                dept_row = conn.execute(
                    "SELECT id FROM department "
                    "WHERE tenant_id = %s AND (code = %s OR id::text = %s)",
                    (args.tenant, args.department, args.department),
                ).fetchone()
                if dept_row is None:
                    raise SystemExit("unknown department")
                admin.grant_org_scope(
                    conn, args.tenant, user_id, "department", dept_row["id"], "read"
                )
            print(user_id)
        elif args.command == "issue-token":
            expires = datetime.now(UTC) + timedelta(days=args.days)
            print(admin.issue_token(conn, args.user, expires))
        elif args.command == "seed-demo":
            result = seed_demo(conn, args.staff, args.template, args.seed)
            args.tokens_file.parent.mkdir(parents=True, exist_ok=True)
            args.tokens_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
            print(f"demo ward {result['ward']}; tokens written to {args.tokens_file}")


if __name__ == "__main__":
    main()
