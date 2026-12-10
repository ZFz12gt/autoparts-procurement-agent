"use client";

/**
 * 图表卡片：柱状 / 条形 / 折线 / 面积 / 饼 / 环，纯 SVG。
 *
 * 比例尺和坐标都在 lib/chart.ts 里算好（有单测），这里只负责把坐标贴到元素上。
 * 每个柱子/点/扇区都带 <title>：数值挂在原生 tooltip 上，比自绘浮层少一堆定位代码。
 */

import {
  areaPoints,
  axisLabels,
  barRects,
  CHART_LABELS,
  formatValue,
  linePoints,
  maxValue,
  pieSlices,
  rowRects,
  SHARE_TYPES,
  type ChartSpec,
} from "@/lib/chart";

const BOX = { width: 320, height: 180, padding: 24 };

export default function Chart({ spec }: { spec: ChartSpec }) {
  const isShare = SHARE_TYPES.includes(spec.chartType);
  const top = maxValue(spec.points);

  return (
    <figure className="card chart">
      <figcaption>
        <span className="card-title">{spec.title}</span>
        <span className="chart-scale">
          {isShare ? "占比" : `0 – ${formatValue(top, spec.unit ?? null)}`}
        </span>
      </figcaption>

      <svg
        viewBox={`0 0 ${BOX.width} ${BOX.height}`}
        role="img"
        aria-label={`${spec.title}（${CHART_LABELS[spec.chartType]}）`}
      >
        {spec.chartType === "pie" || spec.chartType === "donut" ? (
          <Share spec={spec} />
        ) : (
          <>
            {/* 基线：没有它，柱子看起来像飘着 */}
            <line
              x1={BOX.padding}
              y1={BOX.height - BOX.padding}
              x2={BOX.width - BOX.padding}
              y2={BOX.height - BOX.padding}
              stroke="var(--border)"
              strokeWidth={1}
            />
            <Cartesian spec={spec} />
          </>
        )}
      </svg>
    </figure>
  );
}

function Cartesian({ spec }: { spec: ChartSpec }) {
  if (spec.chartType === "hbar") {
    const rects = rowRects(spec.points, BOX);
    return (
      <>
        {rects.map((rect, index) => (
          <rect
            key={index}
            x={rect.x}
            y={rect.y}
            width={Math.max(rect.width, 0.5)}
            height={rect.height}
            rx={3}
            fill="var(--accent)"
            opacity={0.85}
          >
            <title>
              {spec.points[index]?.label}：
              {formatValue(spec.points[index]?.value ?? 0, spec.unit)}
            </title>
          </rect>
        ))}
        {spec.points.map((point, index) => (
          <text
            key={point.label}
            x={BOX.padding}
            y={(rowRects(spec.points, BOX)[index]?.y ?? 0) - 2}
            fill="var(--muted)"
            fontSize={9}
            textAnchor="start"
          >
            {point.label}
          </text>
        ))}
      </>
    );
  }

  if (spec.chartType === "bar") {
    return (
      <>
        {barRects(spec.points, BOX).map((rect, index) => (
          <rect
            key={index}
            x={rect.x}
            y={rect.y}
            width={rect.width}
            height={Math.max(rect.height, 0.5)}
            rx={3}
            fill="var(--accent)"
            opacity={0.85}
          >
            <title>
              {spec.points[index]?.label}：{formatValue(spec.points[index]?.value ?? 0, spec.unit)}
            </title>
          </rect>
        ))}
        <AxisLabels spec={spec} />
      </>
    );
  }

  const line = linePoints(spec.points, BOX);
  return (
    <>
      {spec.chartType === "area" ? (
        <polygon points={areaPoints(spec.points, BOX)} fill="var(--accent)" opacity={0.18} />
      ) : null}
      <polyline points={line} fill="none" stroke="var(--accent)" strokeWidth={2} />
      {line.split(" ").map((pair, index) => {
        const [x, y] = pair.split(",").map(Number);
        return (
          <circle key={index} cx={x} cy={y} r={3} fill="var(--accent)">
            <title>
              {spec.points[index]?.label}：
              {formatValue(spec.points[index]?.value ?? 0, spec.unit)}
            </title>
          </circle>
        );
      })}
      <AxisLabels spec={spec} />
    </>
  );
}

function AxisLabels({ spec }: { spec: ChartSpec }) {
  return (
    <>
      {axisLabels(spec.points).map((label, index, all) => (
        <text
          key={label}
          x={index === 0 ? BOX.padding : BOX.width - BOX.padding}
          y={BOX.height - 6}
          fill="var(--muted)"
          fontSize={10}
          textAnchor={index === 0 && all.length > 1 ? "start" : "end"}
        >
          {label}
        </text>
      ))}
    </>
  );
}

function Share({ spec }: { spec: ChartSpec }) {
  const slices = pieSlices(spec.points, BOX, spec.chartType === "donut" ? 0.55 : 0);
  return (
    <>
      {slices.map((slice, index) => (
        <path key={index} d={slice.path} fill="var(--accent)" opacity={0.85 - index * 0.1}>
          <title>
            {spec.points[index]?.label}：{formatValue(spec.points[index]?.value ?? 0, spec.unit)}（
            {slice.percent.toFixed(1)}%）
          </title>
        </path>
      ))}
    </>
  );
}
