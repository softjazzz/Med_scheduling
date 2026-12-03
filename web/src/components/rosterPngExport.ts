// S43 Cap 4B (AC-05): Pure HTML5 Canvas PNG roster export (0 new npm dependencies).
// Enforces Constitution §2.5: any unpublished, dirty, or hard_violations > 0 roster MUST carry
// a mandatory diagonal "草案" watermark; clean published rosters render cleanly with no watermark.

import type { Cells, OncallEntry, ShiftType } from "../api/types";
import { dayLabel, ONCALL_SLOT_TEXT } from "../labels";
import { buildRosterPngFilename, shouldDrawDraftWatermark } from "./s43bHelpers";

export interface RosterPngRow {
  code: string;
  name: string;
  level?: string;
}

export interface RosterPngExportParams {
  wardName: string;
  startDate: string;
  endDate: string;
  version: number;
  published: boolean;
  hardViolations: number;
  dirty: boolean;
  rows: readonly RosterPngRow[];
  dates: readonly string[];
  holidays: ReadonlySet<string>;
  cells: Cells;
  oncallByCell: Record<string, OncallEntry[]>;
  shifts: ReadonlyMap<string, ShiftType>;
}

export interface RosterPngExportResult {
  blob: Blob;
  filename: string;
  isDraft: boolean;
  width: number;
  height: number;
}

function parseHexLuminance(hex: string): number {
  const cleaned = hex.replace("#", "").trim();
  const full =
    cleaned.length === 3
      ? cleaned
          .split("")
          .map((c) => c + c)
          .join("")
      : cleaned;
  if (!/^[0-9a-fA-F]{6}$/.test(full)) return 240;
  const r = parseInt(full.slice(0, 2), 16);
  const g = parseInt(full.slice(2, 4), 16);
  const b = parseInt(full.slice(4, 6), 16);
  return 0.299 * r + 0.587 * g + 0.114 * b;
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

export async function renderRosterToPngBlob(
  params: RosterPngExportParams,
): Promise<RosterPngExportResult> {
  const isDraft = shouldDrawDraftWatermark({
    published: params.published,
    hardViolations: params.hardViolations,
    dirty: params.dirty,
  });
  const filename = buildRosterPngFilename({
    startDate: params.startDate,
    version: params.version,
    isDraft,
  });

  const pad = 24;
  const titleHeight = 52;
  const legendHeight = 28;
  const headerHeight = 44;
  const rowHeight = 36;
  const nameColWidth = 164;
  const dayColWidth = Math.max(66, Math.min(86, Math.floor(860 / Math.max(params.dates.length, 1))));

  const tableWidth = nameColWidth + params.dates.length * dayColWidth;
  const tableHeight = headerHeight + Math.max(params.rows.length, 1) * rowHeight;
  const logicalWidth = Math.max(760, tableWidth + pad * 2);
  const logicalHeight = pad + titleHeight + legendHeight + tableHeight + pad + 24;

  // Keep high-DPI 2x clarity while respecting browser canvas pixel caps for very large wards
  const maxDim = 8192;
  const scale =
    logicalWidth * 2 <= maxDim && logicalHeight * 2 <= maxDim
      ? 2
      : Math.max(1, Math.min(maxDim / logicalWidth, maxDim / logicalHeight));

  const canvas = document.createElement("canvas");
  canvas.width = Math.round(logicalWidth * scale);
  canvas.height = Math.round(logicalHeight * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("当前浏览器环境不支持 Canvas 2D 图片导出");
  }
  ctx.scale(scale, scale);

  const fontFamily = '"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif';

  // White background
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, logicalWidth, logicalHeight);

  // Title header
  ctx.fillStyle = "#0e1630";
  ctx.font = `600 18px ${fontFamily}`;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  const statusSuffix = isDraft ? "草案" : "已发布";
  ctx.fillText(
    `${params.wardName} 排班表（${params.startDate} 至 ${params.endDate} · 第 ${params.version} 版 · ${statusSuffix}）`,
    pad,
    pad + 18,
  );

  // Subtle status caption
  ctx.fillStyle = isDraft ? "#d4380d" : "#259a4f";
  ctx.font = `500 12px ${fontFamily}`;
  const subText = isDraft
    ? params.hardViolations > 0
      ? `草案版本（存在 ${params.hardViolations} 处硬规则违规，不可作为正式发布班表）`
      : params.dirty
        ? "草案版本（含未保存修改，不可作为正式发布班表）"
        : "未发布草案版本（仅供参考，正式班表以发布版为准）"
    : "已发布正式班表（硬规则 0 违规）";
  ctx.fillText(subText, pad, pad + 40);

  // Legend row
  const legendY = pad + titleHeight + 8;
  let lx = pad;
  ctx.font = `500 11px ${fontFamily}`;
  for (const s of params.shifts.values()) {
    if (s.archived) continue;
    const text = `${s.code} ${s.display_name}`;
    const textW = ctx.measureText(text).width;
    if (lx + 14 + textW + 14 > logicalWidth - pad) break;
    ctx.fillStyle = s.color || "#eaf1ff";
    drawRoundedRect(ctx, lx, legendY - 5, 11, 11, 3);
    ctx.fill();
    ctx.strokeStyle = "#dce4f0";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = "#38426a";
    ctx.fillText(text, lx + 15, legendY + 1);
    lx += 15 + textW + 14;
  }

  // Table origin
  const tableX = pad;
  const tableY = pad + titleHeight + legendHeight;

  // Table outer border
  ctx.strokeStyle = "#dce4f0";
  ctx.lineWidth = 1;

  // Header row background
  ctx.fillStyle = "#f7faff";
  ctx.fillRect(tableX, tableY, tableWidth, headerHeight);

  // Corner cell
  ctx.fillStyle = "#0e1630";
  ctx.font = `600 13px ${fontFamily}`;
  ctx.textAlign = "left";
  ctx.fillText("人员", tableX + 12, tableY + headerHeight / 2);

  // Date headers
  params.dates.forEach((iso, cIdx) => {
    const cx = tableX + nameColWidth + cIdx * dayColWidth;
    const info = dayLabel(iso);
    const isHoliday = params.holidays.has(iso);
    if (isHoliday) {
      ctx.fillStyle = "#fff1ec";
      ctx.fillRect(cx, tableY, dayColWidth, headerHeight);
    } else if (info.weekend) {
      ctx.fillStyle = "#edf5ff";
      ctx.fillRect(cx, tableY, dayColWidth, headerHeight);
    }
    ctx.fillStyle = isHoliday ? "#d4380d" : "#0e1630";
    ctx.font = `600 12px ${fontFamily}`;
    ctx.textAlign = "center";
    ctx.fillText(info.day, cx + dayColWidth / 2, tableY + 15);
    ctx.fillStyle = isHoliday ? "#d4380d" : "#5c6689";
    ctx.font = `500 11px ${fontFamily}`;
    ctx.fillText(`周${info.weekday}${isHoliday ? "·节" : ""}`, cx + dayColWidth / 2, tableY + 31);

    ctx.strokeStyle = "#e3e9f5";
    ctx.beginPath();
    ctx.moveTo(cx, tableY);
    ctx.lineTo(cx, tableY + tableHeight);
    ctx.stroke();
  });

  // Header bottom rule
  ctx.strokeStyle = "#dce4f0";
  ctx.beginPath();
  ctx.moveTo(tableX, tableY + headerHeight);
  ctx.lineTo(tableX + tableWidth, tableY + headerHeight);
  ctx.stroke();

  // Body rows
  params.rows.forEach((row, rIdx) => {
    const ry = tableY + headerHeight + rIdx * rowHeight;

    // Name cell
    ctx.fillStyle = rIdx % 2 === 1 ? "#fafcff" : "#ffffff";
    ctx.fillRect(tableX, ry, nameColWidth, rowHeight);

    ctx.fillStyle = "#0e1630";
    ctx.font = `600 13px ${fontFamily}`;
    ctx.textAlign = "left";
    ctx.fillText(row.name, tableX + 12, ry + rowHeight / 2 - 5);

    ctx.fillStyle = "#5c6689";
    ctx.font = `400 11px ${fontFamily}`;
    const meta = row.level ? `${row.code} · ${row.level}` : row.code;
    ctx.fillText(meta, tableX + 12, ry + rowHeight / 2 + 9);

    const rowCells = params.cells[row.code] ?? [];
    params.dates.forEach((iso, cIdx) => {
      const cx = tableX + nameColWidth + cIdx * dayColWidth;
      const info = dayLabel(iso);
      const isHoliday = params.holidays.has(iso);
      ctx.fillStyle = isHoliday
        ? "#fff8f5"
        : info.weekend
          ? "#f6f9ff"
          : rIdx % 2 === 1
            ? "#fafcff"
            : "#ffffff";
      ctx.fillRect(cx + 0.5, ry + 0.5, dayColWidth - 1, rowHeight - 1);

      const code = rowCells[cIdx] ?? "";
      const oncall = params.oncallByCell[`${row.code}|${iso}`] ?? [];
      if (code) {
        const shift = params.shifts.get(code);
        const bg = shift?.color || "#eaf1ff";
        const pillW = dayColWidth - 12;
        const pillH = oncall.length > 0 ? 18 : 24;
        const pillX = cx + 6;
        const pillY = oncall.length > 0 ? ry + 3 : ry + (rowHeight - pillH) / 2;

        ctx.fillStyle = bg;
        drawRoundedRect(ctx, pillX, pillY, pillW, pillH, 6);
        ctx.fill();

        const lum = parseHexLuminance(bg);
        ctx.fillStyle = lum < 135 ? "#ffffff" : "#0e1630";
        ctx.font = `600 ${oncall.length > 0 ? 11 : 12}px ${fontFamily}`;
        ctx.textAlign = "center";
        ctx.fillText(code, cx + dayColWidth / 2, pillY + pillH / 2 + 0.5);
      }

      if (oncall.length > 0) {
        const tagText = oncall
          .map((o) => ONCALL_SLOT_TEXT[o.slot] ?? o.shift_code)
          .join("+");
        ctx.fillStyle = "#7a5af8";
        ctx.font = `600 9px ${fontFamily}`;
        ctx.textAlign = "center";
        ctx.fillText(`+${tagText}`, cx + dayColWidth / 2, ry + rowHeight - 6);
      }
    });

    // Row divider
    ctx.strokeStyle = "#eef2f8";
    ctx.beginPath();
    ctx.moveTo(tableX, ry + rowHeight);
    ctx.lineTo(tableX + tableWidth, ry + rowHeight);
    ctx.stroke();
  });

  // Outer table border
  ctx.strokeStyle = "#dce4f0";
  ctx.lineWidth = 1;
  ctx.strokeRect(tableX, tableY, tableWidth, tableHeight);

  // Footer
  ctx.fillStyle = "#8a93b0";
  ctx.font = `400 11px ${fontFamily}`;
  ctx.textAlign = "left";
  ctx.fillText(
    `共 ${params.rows.length} 名人员 · 导出时间 ${new Date().toLocaleString("zh-CN")}`,
    pad,
    tableY + tableHeight + 14,
  );

  // Mandatory diagonal "草案" watermark when unpublished / hard_violations > 0 / dirty
  if (isDraft) {
    ctx.save();
    ctx.translate(logicalWidth / 2, logicalHeight / 2);
    ctx.rotate((-28 * Math.PI) / 180);
    ctx.fillStyle = "rgba(212, 56, 13, 0.24)";
    ctx.font = `700 44px ${fontFamily}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const stepX = 240;
    const stepY = 140;
    const span = Math.max(logicalWidth, logicalHeight) + 240;
    for (let y = -span; y <= span; y += stepY) {
      for (let x = -span; x <= span; x += stepX) {
        ctx.fillText("草案", x, y);
      }
    }
    ctx.restore();
  }

  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((out) => {
      if (out) resolve(out);
      else reject(new Error("生成 PNG 图片失败"));
    }, "image/png");
  });

  return {
    blob,
    filename,
    isDraft,
    width: canvas.width,
    height: canvas.height,
  };
}

export async function exportRosterPng(
  params: RosterPngExportParams,
): Promise<RosterPngExportResult> {
  const result = await renderRosterToPngBlob(params);
  const url = URL.createObjectURL(result.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = result.filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return result;
}
