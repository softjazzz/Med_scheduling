"""S29 (2A): hospital shift templates, winter/summer schedules, rule governance switches, and RLS.

Revision ID: 0014
Revises: 0013
"""

from __future__ import annotations

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

SCHEMA_UP = """
-- 1. Hospital-level locked shift templates (managed by nursing_dept).
CREATE TABLE hospital_shift_template (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    code text NOT NULL,
    display_name text NOT NULL,
    color text NOT NULL DEFAULT '#4096ff',
    state text NOT NULL CHECK (state IN ('work', 'rest', 'leave')),
    segments jsonb NOT NULL DEFAULT '[]'::jsonb,
    summer_segments jsonb,
    winter_summer_schedule jsonb,
    paid_minutes integer NOT NULL DEFAULT 0 CHECK (paid_minutes >= 0 AND paid_minutes <= 1440),
    tags text[] NOT NULL DEFAULT '{}'::text[],
    counts_as_rest_day boolean,
    counts_as_work_day boolean,
    is_night boolean NOT NULL DEFAULT false,
    night_allowance_eligible boolean NOT NULL DEFAULT false,
    overtime_eligible boolean NOT NULL DEFAULT false,
    perf_eligible boolean NOT NULL DEFAULT true,
    perf_group text,
    note text,
    sort_order integer NOT NULL DEFAULT 0,
    version integer NOT NULL DEFAULT 1,
    archived_at timestamptz,
    created_by uuid,
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);

-- 2. Extend shift_type with template link, winter/summer baseline, and perf/allowance flags.
ALTER TABLE shift_type
    ADD COLUMN template_id uuid,
    ADD COLUMN template_version integer,
    ADD COLUMN note text,
    ADD COLUMN summer_segments jsonb,
    ADD COLUMN winter_summer_schedule jsonb,
    ADD COLUMN is_night boolean NOT NULL DEFAULT false,
    ADD COLUMN night_allowance_eligible boolean NOT NULL DEFAULT false,
    ADD COLUMN overtime_eligible boolean NOT NULL DEFAULT false,
    ADD COLUMN perf_eligible boolean NOT NULL DEFAULT true,
    ADD COLUMN perf_group text,
    ADD CONSTRAINT shift_type_tenant_template_fkey
        FOREIGN KEY (tenant_id, template_id) REFERENCES hospital_shift_template (tenant_id, id);

CREATE INDEX shift_type_template_idx
    ON shift_type (tenant_id, template_id)
    WHERE template_id IS NOT NULL;

-- 3. Hierarchical hard-rule governance switches and core parameters.
CREATE TABLE rule_governance_switch (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    pregnancy_prohibition_enabled boolean,
    independent_duty_check_enabled boolean,
    department_load_balance_enabled boolean,
    emergency_tier2_tier3_enabled boolean,
    night_interval_hours integer
        CHECK (night_interval_hours IS NULL OR night_interval_hours BETWEEN 12 AND 96),
    monthly_night_max integer
        CHECK (monthly_night_max IS NULL OR monthly_night_max BETWEEN 1 AND 31),
    daily_work_minutes_max integer
        CHECK (daily_work_minutes_max IS NULL OR daily_work_minutes_max BETWEEN 240 AND 1440),
    consecutive_night_max integer
        CHECK (consecutive_night_max IS NULL OR consecutive_night_max BETWEEN 1 AND 7),
    mentor_capacity integer
        CHECK (mentor_capacity IS NULL OR mentor_capacity BETWEEN 1 AND 5),
    ward_overridable_keys text[] NOT NULL DEFAULT '{}'::text[],
    version integer NOT NULL DEFAULT 1,
    updated_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, scope_level, scope_id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);
"""

RLS_UP = """
ALTER TABLE hospital_shift_template ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON hospital_shift_template TO nsched_app;

CREATE POLICY org_hospital_shift_template_select ON hospital_shift_template FOR SELECT
    USING (tenant_id = app_current_tenant());

CREATE POLICY org_hospital_shift_template_insert ON hospital_shift_template FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');

CREATE POLICY org_hospital_shift_template_update ON hospital_shift_template FOR UPDATE
    USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');

ALTER TABLE rule_governance_switch ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON rule_governance_switch TO nsched_app;

CREATE POLICY org_rule_governance_select ON rule_governance_switch FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR scope_level = 'tenant'
            OR (scope_level = 'campus' AND scope_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND scope_id = ANY(app_read_department_ids()))
            OR (scope_level = 'ward' AND scope_id = ANY(app_read_ward_ids()))
        )
    );

CREATE POLICY org_rule_governance_insert ON rule_governance_switch FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    );

CREATE POLICY org_rule_governance_update ON rule_governance_switch FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    );
"""

SYNC_FUNCTION_UP = """
CREATE FUNCTION sync_hospital_shift_template_to_wards(
    p_template_id uuid,
    p_ward_ids uuid[] DEFAULT NULL
)
RETURNS TABLE (ward_id uuid, action text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_actor uuid := app_actor_user_id();
    v_tmpl hospital_shift_template%ROWTYPE;
    v_wid uuid;
    v_existing_id uuid;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'Missing actor context for shift template sync'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may sync shift templates'
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_tmpl
      FROM hospital_shift_template
     WHERE id = p_template_id AND tenant_id = v_tenant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'TEMPLATE_NOT_FOUND'
            USING ERRCODE = 'P0002';
    END IF;

    IF p_ward_ids IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM unnest(p_ward_ids) AS req_wid
             WHERE NOT EXISTS (
                 SELECT 1 FROM ward w
                  WHERE w.id = req_wid AND w.tenant_id = v_tenant
             )
        ) THEN
            RAISE EXCEPTION 'WARD_OUT_OF_TENANT'
                USING ERRCODE = '42501';
        END IF;

        FOR v_wid IN
            SELECT w.id
              FROM ward w
             WHERE w.tenant_id = v_tenant AND w.id = ANY(p_ward_ids)
             ORDER BY w.id
               FOR UPDATE
        LOOP
            SELECT st.id INTO v_existing_id
              FROM shift_type st
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL
             LIMIT 1;

            IF v_existing_id IS NOT NULL THEN
                UPDATE shift_type
                   SET state = v_tmpl.state,
                       segments = v_tmpl.segments,
                       summer_segments = v_tmpl.summer_segments,
                       winter_summer_schedule = v_tmpl.winter_summer_schedule,
                       paid_minutes = v_tmpl.paid_minutes,
                       tags = v_tmpl.tags,
                       counts_as_rest_day = v_tmpl.counts_as_rest_day,
                       counts_as_work_day = v_tmpl.counts_as_work_day,
                       is_night = v_tmpl.is_night,
                       night_allowance_eligible = v_tmpl.night_allowance_eligible,
                       overtime_eligible = v_tmpl.overtime_eligible,
                       perf_eligible = v_tmpl.perf_eligible,
                       perf_group = v_tmpl.perf_group,
                       template_version = v_tmpl.version,
                       version = version + 1,
                       updated_at = now()
                 WHERE id = v_existing_id AND tenant_id = v_tenant;

                UPDATE ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'updated';
                RETURN NEXT;
            ELSE
                IF EXISTS (
                    SELECT 1 FROM shift_type st
                     WHERE st.tenant_id = v_tenant
                       AND st.ward_id = v_wid
                       AND st.code = v_tmpl.code
                       AND st.archived_at IS NULL
                ) THEN
                    RAISE EXCEPTION 'SHIFT_CODE_CONFLICT:%', v_wid
                        USING ERRCODE = '23505';
                END IF;

                INSERT INTO shift_type (
                    id, tenant_id, ward_id, code, display_name, color, state, segments,
                    summer_segments, winter_summer_schedule, paid_minutes, tags,
                    counts_as_rest_day, counts_as_work_day, is_night,
                    night_allowance_eligible, overtime_eligible, perf_eligible, perf_group,
                    note, sort_order, template_id, template_version
                )
                VALUES (
                    gen_random_uuid(), v_tenant, v_wid, v_tmpl.code, v_tmpl.display_name,
                    v_tmpl.color, v_tmpl.state, v_tmpl.segments, v_tmpl.summer_segments,
                    v_tmpl.winter_summer_schedule, v_tmpl.paid_minutes, v_tmpl.tags,
                    v_tmpl.counts_as_rest_day, v_tmpl.counts_as_work_day, v_tmpl.is_night,
                    v_tmpl.night_allowance_eligible, v_tmpl.overtime_eligible,
                    v_tmpl.perf_eligible, v_tmpl.perf_group, v_tmpl.note, v_tmpl.sort_order,
                    v_tmpl.id, v_tmpl.version
                );

                UPDATE ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'created';
                RETURN NEXT;
            END IF;
        END LOOP;
    ELSE
        FOR v_wid IN
            SELECT w.id
              FROM ward w
             WHERE w.tenant_id = v_tenant
               AND EXISTS (
                   SELECT 1 FROM shift_type st
                    WHERE st.tenant_id = v_tenant
                      AND st.ward_id = w.id
                      AND st.template_id = p_template_id
                      AND st.archived_at IS NULL
               )
             ORDER BY w.id
               FOR UPDATE
        LOOP
            UPDATE shift_type st
               SET state = v_tmpl.state,
                   segments = v_tmpl.segments,
                   summer_segments = v_tmpl.summer_segments,
                   winter_summer_schedule = v_tmpl.winter_summer_schedule,
                   paid_minutes = v_tmpl.paid_minutes,
                   tags = v_tmpl.tags,
                   counts_as_rest_day = v_tmpl.counts_as_rest_day,
                   counts_as_work_day = v_tmpl.counts_as_work_day,
                   is_night = v_tmpl.is_night,
                   night_allowance_eligible = v_tmpl.night_allowance_eligible,
                   overtime_eligible = v_tmpl.overtime_eligible,
                   perf_eligible = v_tmpl.perf_eligible,
                   perf_group = v_tmpl.perf_group,
                   template_version = v_tmpl.version,
                   version = st.version + 1,
                   updated_at = now()
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL;

            UPDATE ward
               SET config_version = config_version + 1
             WHERE id = v_wid AND tenant_id = v_tenant;

            ward_id := v_wid;
            action := 'updated';
            RETURN NEXT;
        END LOOP;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION sync_hospital_shift_template_to_wards(uuid, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION sync_hospital_shift_template_to_wards(uuid, uuid[]) TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(SYNC_FUNCTION_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE rule_governance_switch, shift_type, hospital_shift_template
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM hospital_shift_template)
               OR EXISTS (SELECT 1 FROM rule_governance_switch)
               OR EXISTS (
                   SELECT 1 FROM shift_type
                    WHERE template_id IS NOT NULL
                       OR template_version IS NOT NULL
                       OR note IS NOT NULL
                       OR summer_segments IS NOT NULL
                       OR winter_summer_schedule IS NOT NULL
                       OR is_night
                       OR night_allowance_eligible
                       OR overtime_eligible
                       OR NOT perf_eligible
                       OR perf_group IS NOT NULL
               )
            THEN
                RAISE EXCEPTION
                    'S29 shift template or rule governance data exists; '
                    'restore a compatible backup instead';
            END IF;
        END $$;
    """)

    op.execute("""
        DROP FUNCTION IF EXISTS sync_hospital_shift_template_to_wards(uuid, uuid[]);

        DROP POLICY IF EXISTS org_rule_governance_select ON rule_governance_switch;
        DROP POLICY IF EXISTS org_rule_governance_insert ON rule_governance_switch;
        DROP POLICY IF EXISTS org_rule_governance_update ON rule_governance_switch;
        DROP TABLE IF EXISTS rule_governance_switch;

        DROP INDEX IF EXISTS shift_type_template_idx;
        ALTER TABLE shift_type
            DROP CONSTRAINT IF EXISTS shift_type_tenant_template_fkey,
            DROP COLUMN IF EXISTS perf_group,
            DROP COLUMN IF EXISTS perf_eligible,
            DROP COLUMN IF EXISTS overtime_eligible,
            DROP COLUMN IF EXISTS night_allowance_eligible,
            DROP COLUMN IF EXISTS is_night,
            DROP COLUMN IF EXISTS winter_summer_schedule,
            DROP COLUMN IF EXISTS summer_segments,
            DROP COLUMN IF EXISTS note,
            DROP COLUMN IF EXISTS template_version,
            DROP COLUMN IF EXISTS template_id;

        DROP POLICY IF EXISTS org_hospital_shift_template_select ON hospital_shift_template;
        DROP POLICY IF EXISTS org_hospital_shift_template_insert ON hospital_shift_template;
        DROP POLICY IF EXISTS org_hospital_shift_template_update ON hospital_shift_template;
        DROP TABLE IF EXISTS hospital_shift_template;
    """)
