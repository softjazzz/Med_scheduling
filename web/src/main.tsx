import "./styles.css";
import "./tokens.css";
import "./aurora.css";
import "./shell.css";
import "./pages.css";

import { App as AntApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";

dayjs.locale("zh-cn");

const root = document.getElementById("root");
if (!root) throw new Error("missing #root");

createRoot(root).render(
  <StrictMode>
    <ConfigProvider locale={zhCN} theme={{
      // Mirrors web/src/tokens.css — keep both in sync.
      token: {
        colorPrimary: "#2f6bff", colorText: "#0e1630", colorTextSecondary: "#5c6689",
        colorTextTertiary: "#8a93b0", colorBorder: "#dce4f0", colorBorderSecondary: "#e3e9f5",
        colorSuccess: "#259a4f", colorInfo: "#1677c8",
        colorBgLayout: "#deedff", colorFillAlter: "#f7faff",
        borderRadius: 12, borderRadiusLG: 16, borderRadiusSM: 8, fontSize: 14,
        fontFamily: "'Inter Variable', 'Noto Sans SC Variable', 'PingFang SC', 'Microsoft YaHei', sans-serif",
        boxShadowSecondary: "0 12px 30px -10px rgba(36,60,140,.3)",
      },
      components: {
        Layout: { headerBg: "transparent", siderBg: "transparent", bodyBg: "transparent" },
        Menu: { itemBg: "transparent", itemSelectedBg: "rgba(255,255,255,.92)", itemSelectedColor: "#2f6bff", itemBorderRadius: 14 },
        Card: { headerFontSize: 15, headerHeight: 52, bodyPadding: 20, headerPadding: 20 },
        Table: {
          headerBg: "#f7faff", headerColor: "#38426a", headerSplitColor: "transparent",
          rowHoverBg: "#f4f8ff", borderColor: "#e3e9f5", headerBorderRadius: 12,
        },
        Modal: { borderRadiusLG: 20, titleFontSize: 16 },
        Tag: { defaultBg: "#f3f6fb" },
        Segmented: { trackBg: "rgba(14,22,48,.06)" },
        Alert: { borderRadiusLG: 12 },
      },
    }}>
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>
  </StrictMode>,
);
