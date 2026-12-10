/**
 * 图表数据与坐标计算。
 *
 * 后端只给「标签 + 数值」，比例、坐标、折线点全在前端算——但都算在纯函数里，
 * 这样「最大值顶到顶、0 落到基线、单点不出界」这些都能用单测钉住，
 * 而不是靠肉眼在浏览器里看。
 *
 * 不引图表库：柱状/折线各十来行 SVG 就够，而图表库会带来主题、响应式、动画一整套
 * 需要对齐的默认样式——为一个工具卡片引一套，不划算。
 */

export interface ChartPoint {
  label: string;
  value: number;
}

export interface ChartSpec {
  chartType: "bar" | "line";
  title: string;
  unit: string | null;
  points: ChartPoint[];
}

export interface Box {
  width: number;
  height: number;
  padding: number;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** 从工具返回里抠图表。认不出返回 null（按普通工具卡片展示）。 */
export function parseChart(preview: string): ChartSpec | null {
  let payload: unknown;
  try {
    payload = JSON.parse(preview);
  } catch {
    return null;
  }
  if (typeof payload !== "object" || payload === null) return null;

  const envelope = payload as { data?: unknown };
  const data =
    envelope.data && typeof envelope.data === "object"
      ? (envelope.data as Record<string, unknown>)
      : (payload as Record<string, unknown>);

  if (data.kind !== "chart") return null;
  const chartType = data.chartType;
  if (chartType !== "bar" && chartType !== "line") return null;

  const rawPoints = Array.isArray(data.points) ? data.points : [];
  const points: ChartPoint[] = [];
  for (const item of rawPoints) {
    if (typeof item !== "object" || item === null) continue;
    const point = item as Record<string, unknown>;
    if (typeof point.label !== "string" || typeof point.value !== "number") continue;
    if (!Number.isFinite(point.value)) continue;
    points.push({ label: point.label, value: point.value });
  }
  if (points.length === 0) return null;

  return {
    chartType,
    title: typeof data.title === "string" && data.title.trim() ? data.title : "统计图",
    unit: typeof data.unit === "string" && data.unit.trim() ? data.unit : null,
    points,
  };
}

/** 比例尺用最大值：负值后端已经拦掉，所以基线就是 0。 */
export function maxValue(points: readonly ChartPoint[]): number {
  return points.reduce((top, point) => Math.max(top, point.value), 0);
}

/** 柱状图：每根柱子的矩形。柱宽按槽位均分，柱与柱之间留 25% 槽宽的间隙。 */
export function barRects(points: readonly ChartPoint[], box: Box): Rect[] {
  const plotWidth = Math.max(box.width - box.padding * 2, 1);
  const plotHeight = Math.max(box.height - box.padding * 2, 1);
  const top = maxValue(points) || 1;
  const slot = plotWidth / Math.max(points.length, 1);
  const width = slot * 0.6;

  return points.map((point, index) => {
    const height = (point.value / top) * plotHeight;
    return {
      x: box.padding + slot * index + (slot - width) / 2,
      // SVG 的 y 轴朝下：柱子从基线往上长，所以 y 是「底部 − 高度」
      y: box.height - box.padding - height,
      width,
      height,
    };
  });
}

/** 折线图：连成一条 polyline 的 "x,y" 序列。 */
export function linePoints(points: readonly ChartPoint[], box: Box): string {
  const plotWidth = Math.max(box.width - box.padding * 2, 1);
  const plotHeight = Math.max(box.height - box.padding * 2, 1);
  const top = maxValue(points) || 1;
  const step = points.length > 1 ? plotWidth / (points.length - 1) : 0;

  return points
    .map((point, index) => {
      const x = box.padding + step * index;
      const y = box.height - box.padding - (point.value / top) * plotHeight;
      return `${round(x)},${round(y)}`;
    })
    .join(" ");
}

/** 坐标轴只标首尾和最大值，标签多了必然重叠——中间的交给悬停（title 属性）。 */
export function axisLabels(points: readonly ChartPoint[]): string[] {
  if (points.length <= 2) return points.map((point) => point.label);
  return [points[0]!.label, points[points.length - 1]!.label];
}

export function formatValue(value: number, unit: string | null): string {
  const text = Number.isInteger(value) ? String(value) : value.toFixed(2);
  return unit ? `${text} ${unit}` : text;
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}
