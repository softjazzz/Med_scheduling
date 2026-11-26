// S34 T5 / AC-05: Card appearance customizer Popover persisted to localStorage.

import { SettingOutlined } from "@ant-design/icons";
import { Button, Popover, Segmented, Space, Switch, Typography } from "antd";

import { type CardAppearance, DEFAULT_APPEARANCE, type GridDensity } from "./appearance";

export interface CardAppearancePopoverProps {
  value: CardAppearance;
  onChange: (next: CardAppearance) => void;
}

export function CardAppearancePopover({ value, onChange }: CardAppearancePopoverProps) {
  const content = (
    <div style={{ width: 236 }} data-testid="appearance-popover-content">
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        <div>
          <Typography.Text type="secondary" style={{ display: "block", marginBottom: 6, fontSize: 12 }}>
            行高密度
          </Typography.Text>
          <Segmented
            block
            size="small"
            value={value.density}
            aria-label="行高密度"
            data-testid="appearance-density"
            onChange={(v) => onChange({ ...value, density: v as GridDensity })}
            options={[
              { value: "comfortable", label: "舒适 (41px)" },
              { value: "compact", label: "紧凑 (34px)" },
            ]}
          />
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span>显示工时列</span>
          <Switch
            size="small"
            checked={value.showHours}
            aria-label="显示工时列"
            data-testid="appearance-show-hours"
            onChange={(checked) => onChange({ ...value, showHours: checked })}
          />
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span>显示护理分组标签</span>
          <Switch
            size="small"
            checked={value.showGroupBadge}
            aria-label="显示护理分组标签"
            data-testid="appearance-show-group"
            onChange={(checked) => onChange({ ...value, showGroupBadge: checked })}
          />
        </div>
        <div style={{ textAlign: "right" }}>
          <Button
            size="small"
            type="link"
            onClick={() => onChange({ ...DEFAULT_APPEARANCE })}
            data-testid="appearance-reset"
          >
            恢复默认
          </Button>
        </div>
      </Space>
    </div>
  );

  return (
    <Popover content={content} title="卡片外观设置" trigger="click" placement="bottomRight">
      <Button size="small" icon={<SettingOutlined />} data-testid="appearance-trigger">
        外观
      </Button>
    </Popover>
  );
}
