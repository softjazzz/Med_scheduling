import "./styles.css";
import "./aurora.css";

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
      token: {
        colorPrimary: "#2f6bff", colorText: "#0e1630", colorTextSecondary: "#5c6689",
        borderRadius: 12, fontSize: 14,
        fontFamily: "'Inter Variable', 'Noto Sans SC Variable', 'PingFang SC', 'Microsoft YaHei', sans-serif",
      },
      components: {
        Layout: { headerBg: "transparent", siderBg: "transparent", bodyBg: "transparent" },
        Menu: { itemBg: "transparent", itemSelectedBg: "rgba(255,255,255,.92)", itemSelectedColor: "#2f6bff", itemBorderRadius: 14 },
      },
    }}>
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>
  </StrictMode>,
);
