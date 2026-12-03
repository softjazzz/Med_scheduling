import {
  AccountBookOutlined,
  ApartmentOutlined,
  BarChartOutlined,
  CalendarOutlined,
  DashboardOutlined,
  FileTextOutlined,
  FundProjectionScreenOutlined,
  HistoryOutlined,
  KeyOutlined,
  LogoutOutlined,
  MenuOutlined,
  MobileOutlined,
  PhoneOutlined,
  RobotOutlined,
  ScheduleOutlined,
  TeamOutlined,
  UnorderedListOutlined,
} from "@ant-design/icons";
import { App as AntApp, Badge, Button, Drawer, Grid, Layout, Menu, Select, Spin, Tooltip, Typography } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError, getToken, setToken, setUnauthorizedHandler } from "./api/client";
import type { Me, Proposal } from "./api/types";
import type { S43Me } from "./api/s43aTypes";
import { ChangePasswordModal } from "./components/ChangePasswordModal";
import { type Session, SessionContext } from "./context";
import { ROLE_TEXT } from "./labels";
import { NotificationBell } from "./components/NotificationBell";
import { Assistant } from "./pages/Assistant";
import { DeptDashboard } from "./pages/DeptDashboard";
import { History } from "./pages/History";
import { HoursPayroll } from "./pages/HoursPayroll";
import { Login } from "./pages/Login";
import { MobilePortal } from "./pages/MobilePortal";
import { OncallLedger } from "./pages/OncallLedger";
import { OrgReports } from "./pages/OrgReports";
import { PrintMonthlyView } from "./pages/PrintMonthlyView";
import { PrintView } from "./pages/PrintView";
import { Requests } from "./pages/Requests";
import { Rules } from "./pages/Rules";
import { ShiftTypes } from "./pages/ShiftTypes";
import { StaffPage } from "./pages/StaffPage";
import { Statistics } from "./pages/Statistics";
import { TodayOverview } from "./pages/TodayOverview";
import { Workbench } from "./pages/Workbench";

const PAGES = [
  { key: "workbench", label: "排班工作台", icon: <ScheduleOutlined /> },
  { key: "requests", label: "请假与意愿", icon: <CalendarOutlined /> },
  { key: "staff", label: "人员", icon: <TeamOutlined /> },
  { key: "shifts", label: "班种", icon: <UnorderedListOutlined /> },
  { key: "rules", label: "规则", icon: <FileTextOutlined /> },
  { key: "statistics", label: "统计与台账", icon: <BarChartOutlined /> },
  { key: "history", label: "历史与规律", icon: <HistoryOutlined /> },
  { key: "assistant", label: "AI 助手", icon: <RobotOutlined /> },
] as const;

const EXTRA_PAGES = [
  { key: "today", label: "今日概览", icon: <DashboardOutlined /> },
  { key: "dept-dashboard", label: "护理部看板", icon: <ApartmentOutlined /> },
  { key: "oncall", label: "分级听班", icon: <PhoneOutlined /> },
  { key: "hours-payroll", label: "工时与夜班费", icon: <AccountBookOutlined /> },
  { key: "org-reports", label: "组织报表与接口", icon: <FundProjectionScreenOutlined /> },
] as const;

const ALL_PAGES = [...PAGES, ...EXTRA_PAGES] as const;

type PageKey = (typeof ALL_PAGES)[number]["key"];

const currentHash = () => window.location.hash.replace(/^#\/?/, "");
const historyIndex = (): number | undefined => {
  const value: unknown = (window.history.state as { nschedIndex?: unknown } | null)?.nschedIndex;
  return typeof value === "number" ? value : undefined;
};
const stampHistory = (index: number) =>
  window.history.replaceState({ ...(window.history.state as object | null), nschedIndex: index }, "");

// Every hash change (menu, typed hash, back/forward) passes `confirmLeave` before the page
// switches (S21B). Entries are numbered in history.state, so a cancelled back/forward
// returns to the very same entry instead of rewriting the address.
function useGuardedHash(confirmLeave: () => Promise<boolean>): string {
  const [hash, setHash] = useState(currentHash);
  const committed = useRef(hash);
  const index = useRef(0);
  const observedIndex = useRef(0);
  const pending = useRef(false);
  const originLost = useRef(false);
  const restoring = useRef(false);
  const confirm = useRef(confirmLeave);
  confirm.current = confirmLeave;
  useEffect(() => {
    const initial = historyIndex();
    if (initial === undefined) stampHistory(index.current);
    else index.current = initial;
    observedIndex.current = index.current;
    const onChange = () => {
      const next = currentHash();
      let target = historyIndex();
      if (target === undefined) {
        target = observedIndex.current + 1;
        stampHistory(target);
        if (pending.current && target <= index.current) originLost.current = true;
      }
      observedIndex.current = target;
      if (pending.current) return;
      if (restoring.current || next === committed.current) {
        restoring.current = false;
        index.current = target;
        return;
      }
      const from = index.current;
      pending.current = true;
      originLost.current = false;
      void confirm.current().then((leave) => {
        pending.current = false;
        const latest = currentHash();
        const latestIndex = historyIndex() ?? observedIndex.current;
        if (leave) {
          committed.current = latest;
          index.current = latestIndex;
          setHash(latest);
        } else if (originLost.current) {
          // A new hash from an older entry has removed the original forward entry.
          // Replace the current branch tip; history.go cannot reach that deleted entry.
          window.history.replaceState(window.history.state, "", `#/${committed.current}`);
          index.current = latestIndex;
        } else if (from !== latestIndex) {
          restoring.current = true;
          window.history.go(from - latestIndex);
        }
      });
    };
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return hash;
}

export function App() {
  const { message, modal } = AntApp.useApp();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(() => getToken() !== null);
  const [wardId, setWardId] = useState<string | null>(null);
  const [periodId, setPeriodId] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [pwdOpen, setPwdOpen] = useState(false);
  const unsaved = useRef(false);
  const setUnsaved = useCallback((value: boolean) => {
    unsaved.current = value;
  }, []);
  const confirmLeave = useCallback(
    () =>
      unsaved.current
        ? new Promise<boolean>((resolve) => {
            modal.confirm({
              title: "放弃未保存的修改？",
              okText: "放弃并离开",
              cancelText: "留在当前页面",
              onOk: () => resolve(true),
              onCancel: () => resolve(false),
            });
          })
        : Promise.resolve(true),
    [modal],
  );
  const hash = useGuardedHash(confirmLeave);
  const screens = Grid.useBreakpoint();
  const narrow = !screens.md;

  const loadMe = useCallback(async () => {
    const fresh = await api.get<Me>("/me");
    setMe(fresh);
    setWardId((current) =>
      current && fresh.wards.some((w) => w.id === current) ? current : (fresh.wards[0]?.id ?? null),
    );
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setMe(null);
      message.warning("登录已失效，请重新登录");
    });
    if (getToken()) {
      loadMe()
        .catch((err: unknown) => {
          if (!(err instanceof ApiError && err.status === 401)) message.error("无法连接服务");
        })
        .finally(() => setLoading(false));
    }
  }, [loadMe, message]);

  const ward = me?.wards.find((w) => w.id === wardId) ?? null;
  const [pendingProposals, setPendingProposals] = useState(0);

  // Number of AI proposals waiting for a head nurse, shown on the menu (S05 AC-20).
  useEffect(() => {
    if (!ward) return;
    let alive = true;
    const load = () => {
      api
        .get<Proposal[]>(`/wards/${ward.id}/ai/proposals?status=pending`)
        .then((found) => alive && setPendingProposals(found.length))
        .catch(() => alive && setPendingProposals(0));
    };
    load();
    const timer = setInterval(load, 30_000);
    window.addEventListener("nsched:proposals-changed", load);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener("nsched:proposals-changed", load);
    };
  }, [ward]);
  const selectWard = useCallback((nextWardId: string, nextPeriodId: string | null = null) => {
    setWardId(nextWardId);
    setPeriodId(nextPeriodId);
  }, []);

  const session = useMemo<Session | null>(
    () =>
      me && ward
        ? {
            me,
            ward,
            canWrite: me.scopes ? me.scopes.write_ward_ids.includes(ward.id) : me.role === "head_nurse",
            refreshMe: loadMe,
            periodId,
            setPeriodId,
            selectWard,
            setUnsaved,
            confirmLeave,
          }
        : null,
    [me, ward, loadMe, periodId, selectWard, setUnsaved, confirmLeave],
  );

  if (loading) return <Spin fullscreen tip="加载中" />;
  if (!me) {
    return (
      <Login
        onLogin={async (token) => {
          setToken(token);
          await loadMe();
        }}
      />
    );
  }
  if (!session) {
    return (
      <div className="centered">
        <Typography.Text>当前账号没有可访问的科室，请联系实施人员。</Typography.Text>
      </div>
    );
  }

  const [route = "workbench", ...params] = hash.split("/");
  // #/print/<ward>/<period>/<version>; the older #/print/<period>/<version> uses the session ward.
  if (route === "print" && (params.length === 2 || params.length === 3)) {
    const [printWard, printPeriod, printVersion] = params.length === 3 ? params : [undefined, ...params];
    return (
      <SessionContext.Provider value={session}>
        <PrintView wardId={printWard} periodId={printPeriod ?? ""} version={Number(printVersion)} />
      </SessionContext.Provider>
    );
  }
  // #/print-monthly/<ward>/<month> (S34 T5 / AC-02)
  if (route === "print-monthly" && params.length === 2) {
    const [printWard, printMonth] = params;
    return (
      <SessionContext.Provider value={session}>
        <PrintMonthlyView wardId={printWard ?? ""} month={printMonth ?? ""} />
      </SessionContext.Provider>
    );
  }
  // #/mobile (S35 AC-07: 390px H5 portal without desktop sider)
  if (route === "mobile") {
    return (
      <SessionContext.Provider value={session}>
        <MobilePortal />
      </SessionContext.Provider>
    );
  }
  const page: PageKey = ALL_PAGES.some((p) => p.key === route) ? (route as PageKey) : "workbench";
  const showSiderDashboards = me.role === "nursing_dept" || me.role === "dept_head_nurse";
  const showHeaderTodayLink = me.role === "head_nurse" || me.role === "scheduler_specialist";
  const siderDashboardPages = EXTRA_PAGES.filter(
    (p) => p.key !== "oncall" && p.key !== "hours-payroll" && p.key !== "org-reports",
  );
  const visibleMenuPages = showSiderDashboards ? [...PAGES, ...siderDashboardPages] : PAGES;
  const menu = (
    <Menu
      mode="inline"
      selectedKeys={[page]}
      items={visibleMenuPages.map((p) => ({
        key: p.key,
        icon: p.icon,
        label:
          p.key === "assistant" && pendingProposals > 0 ? (
            <span>
              {p.label} <Badge count={pendingProposals} size="small" aria-label={`${pendingProposals} 条待确认提议`} />
            </span>
          ) : (
            p.label
          ),
      }))}
      onClick={({ key }) => {
        window.location.hash = `#/${key}`;
        setMenuOpen(false);
      }}
    />
  );
  const logout = () => {
    const currentToken = getToken();
    if (currentToken) {
      void fetch("/api/v1/auth/logout", {
        method: "POST",
        headers: { Authorization: `Bearer ${currentToken}` },
      }).catch(() => undefined);
    }
    setToken(null);
    setMe(null);
  };

  return (
    <SessionContext.Provider value={session}>
      <Layout className="app">
        <Layout.Header className="app-header">
          {narrow && (
            <Button
              type="text"
              aria-label="打开导航"
              icon={<MenuOutlined />}
              onClick={() => setMenuOpen(true)}
              className="header-icon"
            />
          )}
          <div className="app-heading">
            <h1 className="app-title">{ALL_PAGES.find((p) => p.key === page)?.label}</h1>
            <span className="app-subtitle">{session.ward.name} · {session.canWrite ? "护士长工作台" : "只读查班"}</span>
          </div>
          <Select
            className="ward-select"
            value={session.ward.id}
            options={me.wards.map((w) => ({ value: w.id, label: w.name }))}
            onChange={(id: string) => {
              void confirmLeave().then((leave) => {
                if (!leave) return;
                setWardId(id);
                setPeriodId(null);
              });
            }}
            aria-label="科室"
          />
          <nav className="header-quick" aria-label="快捷入口">
            {showHeaderTodayLink && (
              <Button
                size="small"
                type="text"
                icon={<DashboardOutlined />}
                className={page === "today" ? "is-current" : undefined}
                data-testid="header-today-link"
                onClick={() => {
                  window.location.hash = "#/today";
                }}
              >
                {narrow ? "今日" : "今日概览"}
              </Button>
            )}
            <Tooltip title={narrow ? "分级听班" : undefined}>
              <Button
                size="small"
                type="text"
                icon={<PhoneOutlined />}
                aria-label="分级听班"
                className={page === "oncall" ? "is-current" : undefined}
                data-testid="header-oncall-link"
                onClick={() => {
                  window.location.hash = "#/oncall";
                }}
              >
                {!narrow && "分级听班"}
              </Button>
            </Tooltip>
            <Tooltip title={narrow ? "工时与夜班费" : undefined}>
              <Button
                size="small"
                type="text"
                icon={<AccountBookOutlined />}
                aria-label="工时与夜班费"
                className={page === "hours-payroll" ? "is-current" : undefined}
                data-testid="header-hours-payroll-link"
                onClick={() => {
                  window.location.hash = "#/hours-payroll";
                }}
              >
                {!narrow && "工时与夜班费"}
              </Button>
            </Tooltip>
            <Tooltip title={narrow ? "组织报表与接口" : undefined}>
              <Button
                size="small"
                type="text"
                icon={<FundProjectionScreenOutlined />}
                aria-label="组织报表与接口"
                className={page === "org-reports" ? "is-current" : undefined}
                data-testid="header-org-reports-link"
                onClick={() => {
                  window.location.hash = "#/org-reports";
                }}
              >
                {!narrow && "组织报表"}
              </Button>
            </Tooltip>
            <Button
              size="small"
              type="text"
              icon={<MobileOutlined />}
              data-testid="header-mobile-link"
              onClick={() => {
                window.location.hash = "#/mobile";
              }}
            >
              {narrow ? "移动" : "移动门户"}
            </Button>
          </nav>
          <span className="header-spacer" />
          <NotificationBell />
          {!narrow && (
            <span className="header-user">
              {me.user.display_name}（{ROLE_TEXT[me.role] ?? me.role}）
            </span>
          )}
          <Tooltip title="修改密码">
            <Button
              type="text"
              className="header-icon"
              icon={<KeyOutlined />}
              onClick={() => setPwdOpen(true)}
              aria-label="修改密码"
              data-testid="change-password-btn"
            />
          </Tooltip>
          <Button
            type="text"
            className="header-icon"
            icon={<LogoutOutlined />}
            onClick={logout}
            aria-label="退出登录"
            data-testid="logout-btn"
          />
        </Layout.Header>
        <Layout className="app-body">
          {!narrow && (
            <Layout.Sider width={220} theme="light" className="app-sider">
              <div className="app-brand">
                <span className="brand-icon"><CalendarOutlined aria-hidden /></span>
                <div><strong>护理排班</strong><span>护士长工作台</span></div>
              </div>
              {menu}
              <div className="sider-footer">
                <span className="user-avatar" aria-hidden>{me.user.display_name.slice(0, 1)}</span>
                <div>
                  <strong>{me.user.display_name}</strong>
                  <span>{session.canWrite ? (ROLE_TEXT[me.role] ?? "护士长") : `${ROLE_TEXT[me.role] ?? "护士"} · 只读`}</span>
                </div>
              </div>
            </Layout.Sider>
          )}
          <Drawer
            open={narrow && menuOpen}
            onClose={() => setMenuOpen(false)}
            placement="left"
            size={220}
            title="导航"
          >
            {menu}
          </Drawer>
          <Layout.Content className="app-content">
            {page === "workbench" && <Workbench key={session.ward.id} />}
            {page === "requests" && <Requests key={session.ward.id} />}
            {page === "staff" && <StaffPage key={session.ward.id} />}
            {page === "shifts" && <ShiftTypes key={session.ward.id} />}
            {page === "rules" && <Rules key={session.ward.id} />}
            {page === "statistics" && <Statistics key={session.ward.id} />}
            {page === "history" && <History key={session.ward.id} />}
            {page === "assistant" && <Assistant key={session.ward.id} />}
            {page === "today" && <TodayOverview />}
            {page === "dept-dashboard" && <DeptDashboard />}
            {page === "oncall" && <OncallLedger />}
            {page === "hours-payroll" && <HoursPayroll key={session.ward.id} />}
            {page === "org-reports" && <OrgReports key={session.ward.id} />}
          </Layout.Content>
        </Layout>
      </Layout>
      <ChangePasswordModal
        open={pwdOpen}
        username={(me as unknown as S43Me).user.username}
        onClose={() => setPwdOpen(false)}
      />
    </SessionContext.Provider>
  );
}
