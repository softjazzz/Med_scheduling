"""S39 T2 (AC-04, AC-05, AC-06): 0022 head guard, full-DB 51-table dynamic RLS audit,
S19 privacy cipher fail-closed, S05 AC-09 save_rule_set AST guard, and 8-item sidebar invariant.
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

import psycopg
import pytest
from alembic.script import ScriptDirectory
from psycopg import sql

from nsched_api import migrate, upgrade_preflight
from nsched_api.errors import ApiError
from nsched_api.pgcluster import APP_ROLE
from nsched_api.privacy_crypto import PrivacyCipher

REPO_ROOT = Path(__file__).resolve().parents[2]
API_SRC_ROOT = REPO_ROOT / "api" / "src" / "nsched_api"
WEB_APP_TSX = REPO_ROOT / "web" / "src" / "App.tsx"

PRE_AUTH_IDENTITY_TABLES = frozenset({"tenant", "app_user", "user_ward", "api_token"})
NON_RLS_TABLES = frozenset({"alembic_version"}) | PRE_AUTH_IDENTITY_TABLES
WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")

ALLOWED_SAVE_RULE_SET_CALLERS = frozenset(
    {
        "domain/proposals.py",
        "routes/templates.py",
        "routes/rule_sets.py",
    }
)

EXPECTED_HEAD_NURSE_SIDEBAR_KEYS = [
    "workbench",
    "requests",
    "staff",
    "shifts",
    "rules",
    "statistics",
    "history",
    "assistant",
]


def test_s39_zero_new_migration_and_alembic_head_0022(owner: psycopg.Connection) -> None:
    """Alembic head and upgrade_preflight stay in lockstep at 0025 (Batch 2 finance/concurrency)."""
    cfg = migrate.config("postgresql+psycopg://localhost/unused")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == ["0025"], f"Expected single Alembic head '0025', got {heads}"

    row = owner.execute("SELECT version_num FROM alembic_version").fetchall()
    assert row == [("0025",)], f"Isolated test DB expected 0025, got {row}"

    assert upgrade_preflight.HEAD_REVISION == "0025"
    expected_revs = {f"{n:04d}" for n in range(7, 26)}
    assert expected_revs.issubset(upgrade_preflight.REVISIONS)


def test_s39_all_public_business_tables_enforce_fail_closed_rls(
    owner: psycopg.Connection,
    app_dsn: str,
) -> None:
    """Dynamically enumerate all public tables at 0022 and assert exact 5-table non-RLS whitelist,
    51-table RLS + policy + fail-closed empty-GUC SELECT count(*) == 0, and nsched_app safety.
    """
    # 1. Verify runtime role nsched_app properties
    role_row = owner.execute(
        "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
        (APP_ROLE,),
    ).fetchone()
    assert role_row is not None, f"Role {APP_ROLE} not found"
    rolsuper, rolbypassrls = role_row
    assert rolsuper is False, f"{APP_ROLE} must not be superuser"
    assert rolbypassrls is False, f"{APP_ROLE} must not have rolbypassrls"

    # 2. Dynamically enumerate every table in public schema
    table_rows = owner.execute(
        """
        SELECT t.tablename,
               t.tableowner,
               c.relrowsecurity,
               COALESCE(p.policy_count, 0) AS policy_count
          FROM pg_tables t
          JOIN pg_namespace n ON n.nspname = t.schemaname
          JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = t.tablename
          LEFT JOIN (
              SELECT tablename, count(*)::int AS policy_count
                FROM pg_policies
               WHERE schemaname = 'public'
               GROUP BY tablename
          ) p ON p.tablename = t.tablename
         WHERE t.schemaname = 'public'
         ORDER BY t.tablename
        """
    ).fetchall()

    assert len(table_rows) == 56, (
        f"Expected 56 public tables at migration 0022 (5 whitelist + 51 business), "
        f"got {len(table_rows)}: {[r[0] for r in table_rows]}"
    )

    non_rls_actual: set[str] = set()
    business_tables: list[str] = []

    for tablename, tableowner, relrowsecurity, policy_count in table_rows:
        assert tableowner != APP_ROLE, (
            f"Runtime role {APP_ROLE} must not own public.{tablename} (owner={tableowner})"
        )
        if not relrowsecurity:
            non_rls_actual.add(tablename)
        else:
            assert policy_count >= 1, f"RLS-enabled table public.{tablename} has 0 policies"
            business_tables.append(tablename)

    # Bidirectional strict equality check for non-RLS whitelist
    assert non_rls_actual == NON_RLS_TABLES, (
        f"Non-RLS table mismatch: extra={non_rls_actual - NON_RLS_TABLES}, "
        f"missing={NON_RLS_TABLES - non_rls_actual}"
    )
    assert len(business_tables) == 51, (
        f"Expected 51 RLS-protected business tables, got {len(business_tables)}"
    )

    # 3. Pre-auth identity tables must grant NO write privileges to nsched_app
    for table in sorted(PRE_AUTH_IDENTITY_TABLES):
        for priv in WRITE_PRIVILEGES:
            has_priv = owner.execute(
                "SELECT has_table_privilege(%s, %s, %s)",
                (APP_ROLE, f"public.{table}", priv),
            ).fetchone()
            assert has_priv is not None and has_priv[0] is False, (
                f"{APP_ROLE} must not have {priv} privilege on pre-auth table public.{table}"
            )

    # 4. Fail-closed verification: connect as nsched_app with empty GUCs and SELECT count(*) == 0
    with psycopg.connect(app_dsn, autocommit=True) as app_conn:
        for table in business_tables:
            query = sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table))
            cnt_row = app_conn.execute(query).fetchone()
            assert cnt_row is not None and cnt_row[0] == 0, (
                f"Fail-closed RLS violation: public.{table} returned {cnt_row} under empty GUCs"
            )


def test_s39_s19_privacy_cipher_fail_closed() -> None:
    """S19: PrivacyCipher.assert_can_seal() fails closed when keys or active_key_id are missing."""
    for cipher in (
        PrivacyCipher(),
        PrivacyCipher(active_key_id="k1", keys={}),
        PrivacyCipher(active_key_id=None, keys={"k1": os.urandom(32)}),
        PrivacyCipher(active_key_id="missing", keys={"k1": os.urandom(32)}),
        PrivacyCipher(active_key_id="short", keys={"short": b"too-short"}),
    ):
        with pytest.raises(ApiError) as exc_info:
            cipher.assert_can_seal()
        assert exc_info.value.status == 503
        assert exc_info.value.code == "PRIVACY_KEY_UNAVAILABLE"

    # Valid 32-byte key succeeds
    valid_cipher = PrivacyCipher(active_key_id="k1", keys={"k1": os.urandom(32)})
    valid_cipher.assert_can_seal()


def test_s39_s05_ac09_save_rule_set_static_guard() -> None:
    """S05 AC-09: save_rule_set may only be called from the exact 3 whitelisted API modules."""
    callers: set[str] = set()
    for py_file in sorted(API_SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(API_SRC_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called_name: str | None = None
            if isinstance(func, ast.Name):
                called_name = func.id
            elif isinstance(func, ast.Attribute):
                called_name = func.attr
            if called_name == "save_rule_set":
                callers.add(rel)

    assert callers == ALLOWED_SAVE_RULE_SET_CALLERS, (
        f"S05 AC-09 save_rule_set caller drift: actual={sorted(callers)}, "
        f"allowed={sorted(ALLOWED_SAVE_RULE_SET_CALLERS)}"
    )


def test_s39_frontend_sidebar_8_items_invariants() -> None:
    """head_nurse PC sidebar primary menu (PAGES in App.tsx) must remain strictly 8 items."""
    text = WEB_APP_TSX.read_text(encoding="utf-8")
    match = re.search(r"const\s+PAGES\s*=\s*\[(.*?)\]\s*as\s+const;", text, re.DOTALL)
    assert match is not None, "Could not locate `const PAGES = [...] as const;` in web/src/App.tsx"
    keys = re.findall(r'key:\s*"([^"]+)"', match.group(1))
    assert len(keys) == 8, f"Expected strictly 8 sidebar items, got {len(keys)}: {keys}"
    assert keys == EXPECTED_HEAD_NURSE_SIDEBAR_KEYS
