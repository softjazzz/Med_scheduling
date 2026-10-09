import {
  BarChartOutlined,
  CalendarOutlined,
  FileTextOutlined,
  HistoryOutlined,
  LogoutOutlined,
  MenuOutlined,
  RobotOutlined,
  ScheduleOutlined,
  TeamOutlined,
  UnorderedListOutlined,
} from "@ant-design/icons";
import { App as AntApp, Badge, Button, Drawer, Grid, Layout, Menu, Select, Spin, Typography } from "antd";
import { useCallback, useEffect, useMemo, useState } from "react";

import { api, ApiError, getToken, setToken, setUnauthorizedHandler } from "./api/client";
import type { Me, Proposal } from "./api/types";
import { type Session, SessionContext } from "./context";
import { Assistant } from "./pages/Assistant";
import { History } from "./pages/History";
import { Login } from "./pages/Login";
import { PrintView } from "./pages/PrintView";
import { Requests } from "./pages/Requests";
import { Rules } from "./pages/Rules";
import { ShiftTypes } from "./pages/ShiftTypes";
import { StaffPage } from "./pages/StaffPage";
import { Statistics } from "./pages/Statistics";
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

type PageKey = (typeof PAGES)[number]["key"];

function useHash(): string {
  const [hash, setHash] = useState(() => window.location.hash.replace(/^#\/?/, ""));
  useEffect(() => {
    const onChange = () => setHash(window.location.hash.replace(/^#\/?/, ""));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return hash;
}

export function App() {
  const { message } = AntApp.useApp();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(() => getToken() !== null);
  const [wardId, setWardId] = useState<string | null>(null);
  const [periodId, setPeriodId] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const hash = useHash();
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
  const session = useMemo<Session | null>(
    () =>
      me && ward
        ? {
            me,
            ward,
            canWrite: me.role === "head_nurse",
            refreshMe: loadMe,
            periodId,
            setPeriodId,
          }
        : null,
    [me, ward, loadMe, periodId],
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
  if (route === "print" && params.length === 2) {
    return (
      <SessionContext.Provider value={session}>
        <PrintView periodId={params[0] ?? ""} version={Number(params[1])} />
      </SessionContext.Provider>
    );
  }
  const page: PageKey = PAGES.some((p) => p.key === route) ? (route as PageKey) : "workbench";
  const menu = (
    <Menu
      mode="inline"
      selectedKeys={[page]}
      items={PAGES.map((p) => ({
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
          <span className="app-title">护理排班</span>
          <Select
            className="ward-select"
            value={session.ward.id}
            options={me.wards.map((w) => ({ value: w.id, label: w.name }))}
            onChange={(id: string) => {
              setWardId(id);
              setPeriodId(null);
            }}
            aria-label="科室"
          />
          <span className="header-spacer" />
          {!narrow && (
            <span className="header-user">
              {me.user.display_name}（{me.role === "head_nurse" ? "护士长" : "护士"}）
            </span>
          )}
          <Button
            type="text"
            className="header-icon"
            icon={<LogoutOutlined />}
            onClick={logout}
            aria-label="退出登录"
          />
        </Layout.Header>
        <Layout>
          {!narrow && (
            <Layout.Sider width={168} theme="light" className="app-sider">
              {menu}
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
          </Layout.Content>
        </Layout>
      </Layout>
    </SessionContext.Provider>
  );
}
