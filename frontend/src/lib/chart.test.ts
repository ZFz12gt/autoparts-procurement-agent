import { describe, expect, it } from "vitest";

import {
  areaPoints,
  axisLabels,
  barRects,
  formatValue,
  linePoints,
  maxValue,
  parseChart,
  pieSlices,
  rowRects,
  type ChartPoint,
} from "./chart";

const BOX = { width: 300, height: 200, padding: 20 };

function points(...values: number[]): ChartPoint[] {
  return values.map((value, index) => ({ label: `L${index}`, value }));
}

describe("parseChart", () => {
  it("解析后端信封里的图表", () => {
    const preview = JSON.stringify({
      ok: true,
      data: {
        kind: "chart",
        chartType: "bar",
        title: "按状态统计的采购金额",
        unit: "元",
        points: [
          { label: "已审核", value: 1200 },
          { label: "已完成", value: 919 },
        ],
      },
    });

    const chart = parseChart(preview);

    expect(chart?.chartType).toBe("bar");
    expect(chart?.unit).toBe("元");
    expect(chart?.points).toHaveLength(2);
  });

  it("直接是 data 也能解析", () => {
    const chart = parseChart(
      JSON.stringify({
        kind: "chart",
        chartType: "line",
        title: "走势",
        points: [{ label: "5月", value: 3 }],
      }),
    );

    expect(chart?.chartType).toBe("line");
  });

  it("不是图表时返回 null（当普通工具卡片显示）", () => {
    expect(parseChart('{"kind":"form"}')).toBeNull();
    expect(parseChart("不是 JSON")).toBeNull();
    expect(parseChart("")).toBeNull();
  });

  it("未知图表类型返回 null", () => {
    expect(
      parseChart(
        JSON.stringify({ kind: "chart", chartType: "radar", points: [{ label: "a", value: 1 }] }),
      ),
    ).toBeNull();
  });

  it("丢掉坏点，保留好点", () => {
    const chart = parseChart(
      JSON.stringify({
        kind: "chart",
        chartType: "bar",
        points: [
          { label: "好", value: 1 },
          { label: "缺值" },
          { label: "NaN", value: Number.NaN },
          { label: "好2", value: 2 },
        ],
      }),
    );

    expect(chart?.points.map((point) => point.label)).toEqual(["好", "好2"]);
  });

  it("一个合法点都没有时返回 null", () => {
    expect(
      parseChart(JSON.stringify({ kind: "chart", chartType: "bar", points: [] })),
    ).toBeNull();
  });
});

describe("maxValue", () => {
  it("取最大值，空数组得 0", () => {
    expect(maxValue(points(1, 9, 3))).toBe(9);
    expect(maxValue([])).toBe(0);
  });
});

describe("barRects", () => {
  it("最大的柱子顶到绘图区顶部", () => {
    const rects = barRects(points(10), BOX);

    expect(rects[0]!.y).toBeCloseTo(BOX.padding);
    expect(rects[0]!.height).toBeCloseTo(BOX.height - BOX.padding * 2);
  });

  it("0 值柱子高度为 0 且落在基线上", () => {
    const [, zero] = barRects(points(10, 0), BOX);

    expect(zero!.height).toBe(0);
    expect(zero!.y).toBeCloseTo(BOX.height - BOX.padding);
  });

  it("柱子按顺序从左到右排列且不重叠", () => {
    const rects = barRects(points(1, 2, 3), BOX);

    expect(rects[0]!.x).toBeLessThan(rects[1]!.x);
    expect(rects[1]!.x).toBeLessThan(rects[2]!.x);
    expect(rects[0]!.x + rects[0]!.width).toBeLessThanOrEqual(rects[1]!.x);
  });

  it("全 0 数据不会除以 0", () => {
    const rects = barRects(points(0, 0), BOX);

    expect(rects.every((rect) => Number.isFinite(rect.height))).toBe(true);
  });

  it("空数据返回空数组", () => {
    expect(barRects([], BOX)).toEqual([]);
  });
});

describe("linePoints", () => {
  it("单点落在左侧基线上", () => {
    expect(linePoints(points(5), BOX)).toBe("20,20");
  });

  it("多点从左侧连到右侧", () => {
    const text = linePoints(points(1, 2, 3), BOX);
    const [first, , last] = text.split(" ");

    expect(first!.split(",")[0]).toBe("20");
    expect(last!.split(",")[0]).toBe("280");
  });

  it("最大值顶点贴住顶部内边距", () => {
    const text = linePoints(points(0, 10), BOX);
    const yValues = text.split(" ").map((pair) => Number(pair.split(",")[1]));

    expect(Math.min(...yValues)).toBeCloseTo(BOX.padding);
  });
});

describe("axisLabels", () => {
  it("两个点以内全标", () => {
    expect(axisLabels(points(1, 2))).toEqual(["L0", "L1"]);
  });

  it("点多时只标首尾（中间必然重叠）", () => {
    expect(axisLabels(points(1, 2, 3, 4))).toEqual(["L0", "L3"]);
  });
});

describe("formatValue", () => {
  it("整数不带小数，带单位时用空格隔开", () => {
    expect(formatValue(1200, "元")).toBe("1200 元");
  });

  it("小数保留两位", () => {
    expect(formatValue(12.345, null)).toBe("12.35");
  });
});

describe("新增图表类型", () => {
  const points = [
    { label: "A", value: 3 },
    { label: "B", value: 1 },
  ];
  const box = { width: 320, height: 180, padding: 24 };

  it("识别新类型，不认识的返回 null", () => {
    for (const chartType of ["bar", "hbar", "line", "area", "pie", "donut"]) {
      const preview = JSON.stringify({ ok: true, data: { kind: "chart", chartType, points } });
      expect(parseChart(preview)?.chartType).toBe(chartType);
    }
    expect(parseChart(JSON.stringify({ data: { kind: "chart", chartType: "radar", points } }))).toBe(
      null,
    );
  });

  it("条形图按占比给宽度，第一项在最上面", () => {
    const rects = rowRects(points, box);

    expect(rects[0]!.width).toBeCloseTo(320 - 48);
    expect(rects[1]!.width).toBeCloseTo((320 - 48) / 3);
    expect(rects[0]!.y).toBeLessThan(rects[1]!.y);
  });

  it("面积图把基线两端补回来", () => {
    const polygon = areaPoints(points, box).split(" ");

    expect(polygon[0]).toBe(`${box.padding},${box.height - box.padding}`);
    expect(polygon.at(-1)).toBe(`${box.width - box.padding},${box.height - box.padding}`);
  });

  it("饼图的扇区占比合计 100%", () => {
    const total = pieSlices(points, box).reduce((sum, slice) => sum + slice.percent, 0);

    expect(total).toBeCloseTo(100);
  });

  it("环图只是把中心挖掉，路径不同但占比一样", () => {
    const pie = pieSlices(points, box);
    const donut = pieSlices(points, box, 0.55);

    expect(donut[0]!.percent).toBeCloseTo(pie[0]!.percent);
    expect(donut[0]!.path).not.toBe(pie[0]!.path);
  });

  it("单点饼图不画弧（弧起止点重合画不出来）", () => {
    const [slice] = pieSlices([{ label: "A", value: 5 }], box);

    expect(slice!.percent).toBe(100);
    expect(slice!.path).toContain("a ");
  });
});
