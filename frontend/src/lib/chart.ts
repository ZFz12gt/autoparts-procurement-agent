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

export type ChartType = "bar" | "hbar" | "line" | "area" | "pie" | "donut";

/** 需要「合计有意义」的类型。 */
export const SHARE_TYPES: readonly ChartType[] = ["pie", "donut"];

export interface ChartSpec {
  chartType: ChartType;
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
  if (!isChartType(chartType)) return null;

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

const TYPES: readonly ChartType[] = ["bar", "hbar", "line", "area", "pie", "donut"];

export function isChartType(value: unknown): value is ChartType {
  return typeof value === "string" && (TYPES as readonly string[]).includes(value);
}

export const CHART_LABELS: Record<ChartType, string> = {
  bar: "柱状图",
  hbar: "条形图",
  line: "折线图",
  area: "面积图",
  pie: "饼图",
  donut: "环形图",
};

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

/** 条形图：横向排开，长度按占比。第一项在最上面（排名习惯）。 */
export function rowRects(points: readonly ChartPoint[], box: Box): Rect[] {
  const plotWidth = Math.max(box.width - box.padding * 2, 1);
  const plotHeight = Math.max(box.height - box.padding * 2, 1);
  const top = maxValue(points) || 1;
  const slot = plotHeight / Math.max(points.length, 1);
  const height = slot * 0.6;

  return points.map((point, index) => ({
    x: box.padding,
    y: box.padding + slot * index + (slot - height) / 2,
    width: (point.value / top) * plotWidth,
    height,
  }));
}

/** 面积图：折线下面填一块。多边形要把基线两端补回来，否则会变成一条闭合的怪形状。 */
export function areaPoints(points: readonly ChartPoint[], box: Box): string {
  const line = linePoints(points, box);
  if (!line) return "";
  const baseline = box.height - box.padding;
  const first = line.split(" ")[0]!.split(",")[0]!;
  const last = line.split(" ").at(-1)!.split(",")[0]!;
  return `${first},${baseline} ${line} ${last},${baseline}`;
}

export interface Slice {
  path: string;
  percent: number;
}

/** 饼/环的一块扇形路径。环只是把半径挖掉中心一块，其余算法完全一样。 */
export function pieSlices(
  points: readonly ChartPoint[],
  box: Box,
  innerRatio = 0,
): Slice[] {
  const total = points.reduce((sum, point) => sum + point.value, 0);
  if (total <= 0) return [];

  const cx = box.width / 2;
  const cy = box.height / 2;
  const outer = Math.min(box.width, box.height) / 2 - 6;
  const inner = outer * Math.min(Math.max(innerRatio, 0), 0.9);

  const slices: Slice[] = [];
  let angle = -Math.PI / 2; // 从 12 点方向开始，跟图例的阅读方向一致
  for (const point of points) {
    const fraction = point.value / total;
    const end = angle + fraction * Math.PI * 2;
    slices.push({
      path: sector(cx, cy, outer, inner, angle, end, fraction),
      percent: fraction * 100,
    });
    angle = end;
  }
  return slices;
}

function sector(
  cx: number,
  cy: number,
  outer: number,
  inner: number,
  start: number,
  end: number,
  fraction: number,
): string {
  // 一整块（单点 100%）的弧起止点重合，画不出弧——直接画两个圆
  if (fraction >= 0.9999) {
    const ring = inner > 0;
    const outerCircle = `M ${cx} ${cy} m -${outer} 0 a ${outer} ${outer} 0 1 0 ${outer * 2} 0 a ${outer} ${outer} 0 1 0 -${outer * 2} 0`;
    if (!ring) return outerCircle;
    return `${outerCircle} M ${cx} ${cy} m -${inner} 0 a ${inner} ${inner} 0 1 1 ${inner * 2} 0 a ${inner} ${inner} 0 1 1 -${inner * 2} 0`;
  }

  const large = end - start > Math.PI ? 1 : 0;
  const x0 = cx + outer * Math.cos(start);
  const y0 = cy + outer * Math.sin(start);
  const x1 = cx + outer * Math.cos(end);
  const y1 = cy + outer * Math.sin(end);
  const outerArc = `M ${cx} ${cy} L ${round(x0)} ${round(y0)} A ${outer} ${outer} 0 ${large} 1 ${round(x1)} ${round(y1)} Z`;

  if (inner <= 0) return outerArc;

  // 环：沿内圈倒着走回去，形成一条环带
  const ix0 = cx + inner * Math.cos(end);
  const iy0 = cy + inner * Math.sin(end);
  const ix1 = cx + inner * Math.cos(start);
  const iy1 = cy + inner * Math.sin(start);
  return `M ${round(x0)} ${round(y0)} A ${outer} ${outer} 0 ${large} 1 ${round(x1)} ${round(y1)} L ${round(ix0)} ${round(iy0)} A ${inner} ${inner} 0 ${large} 0 ${round(ix1)} ${round(iy1)} Z`;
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
