"use client";

/**
 * 图表卡片：柱状 / 折线，纯 SVG。
 *
 * 比例尺和坐标都在 lib/chart.ts 里算好（有单测），这里只负责把坐标贴到元素上。
 * 每个柱子/点都带 <title>：数值挂在原生 tooltip 上，比自绘浮层少一堆定位代码。
 */

import {
  axisLabels,
  barRects,
  formatValue,
  linePoints,
  maxValue,
  type ChartSpec,
} from "@/lib/chart";

const BOX = { width: 320, height: 180, padding: 24 };

export default function Chart({ spec }: { spec: ChartSpec }) {
  const labels = axisLabels(spec.points);
  const top = maxValue(spec.points);

  return (
    <figure className="card chart">
      <figcaption>
        <span className="card-title">{spec.title}</span>
        <span className="chart-scale">
          0 – {formatValue(top, spec.unit ?? null)}
        </span>
      </figcaption>

      <svg
        viewBox={`0 0 ${BOX.width} ${BOX.height}`}
        role="img"
        aria-label={`${spec.title}（${spec.chartType === "bar" ? "柱状图" : "折线图"}）`}
      >
        {/* 基线：没有它，柱子看起来像飘着 */}
        <line
          x1={BOX.padding}
          y1={BOX.height - BOX.padding}
          x2={BOX.width - BOX.padding}
          y2={BOX.height - BOX.padding}
          stroke="var(--border)"
          strokeWidth={1}
        />

        {spec.chartType === "bar"
          ? barRects(spec.points, BOX).map((rect, index) => (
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
            ))
          : (
              <>
                <polyline
                  points={linePoints(spec.points, BOX)}
                  fill="none"
                  stroke="var(--accent)"
                  strokeWidth={2}
                />
                {linePoints(spec.points, BOX)
                  .split(" ")
                  .map((pair, index) => {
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
              </>
            )}

        {labels.map((label, index) => (
          <text
            key={label}
            x={index === 0 ? BOX.padding : BOX.width - BOX.padding}
            y={BOX.height - 6}
            fill="var(--muted)"
            fontSize={10}
            textAnchor={index === 0 ? "start" : "end"}
          >
            {label}
          </text>
        ))}
      </svg>
    </figure>
  );
}
