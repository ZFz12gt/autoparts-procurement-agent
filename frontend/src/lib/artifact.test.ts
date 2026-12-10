import { describe, expect, it } from "vitest";

import { absoluteUrl, extensionOf, formatSize, parseArtifact } from "./artifact";

const PAYLOAD = JSON.stringify({
  ok: true,
  data: {
    kind: "artifact",
    title: "6 月采购分析",
    artifact: {
      id: "a1b2c3",
      filename: "6 月采购分析_20260610_120000.md",
      mediaType: "text/markdown; charset=utf-8",
      size: 2048,
      downloadUrl: "/api/artifacts/a1b2c3",
    },
  },
});

describe("parseArtifact", () => {
  it("从工具返回里抠出产物", () => {
    const artifact = parseArtifact(PAYLOAD);

    expect(artifact?.id).toBe("a1b2c3");
    expect(artifact?.size).toBe(2048);
    expect(artifact?.downloadUrl).toBe("/api/artifacts/a1b2c3");
    expect(artifact?.title).toBe("6 月采购分析");
  });

  it("普通工具返回、坏 JSON、缺字段都返回 null", () => {
    expect(parseArtifact('{"ok":true,"data":{"total":3}}')).toBeNull();
    expect(parseArtifact("not json")).toBeNull();
    expect(parseArtifact('{"ok":true,"data":{"artifact":{"id":"x"}}}')).toBeNull();
  });

  it("mediaType 缺失时给通用类型，不至于崩", () => {
    const payload = JSON.stringify({
      ok: true,
      data: { artifact: { id: "x", filename: "a.csv", size: 1, downloadUrl: "/api/artifacts/x" } },
    });

    expect(parseArtifact(payload)?.mediaType).toBe("application/octet-stream");
    expect(parseArtifact(payload)?.title).toBeNull();
  });
});

describe("absoluteUrl", () => {
  it("相对路径拼上 API 基址", () => {
    expect(absoluteUrl("/api/artifacts/x")).toMatch(/\/api\/artifacts\/x$/);
    expect(absoluteUrl("api/artifacts/x")).toMatch(/\/api\/artifacts\/x$/);
  });

  it("已经是绝对地址就不动", () => {
    expect(absoluteUrl("https://cdn.example.com/f.md")).toBe("https://cdn.example.com/f.md");
  });
});

describe("formatSize", () => {
  it("按量级换单位", () => {
    expect(formatSize(512)).toBe("512 B");
    expect(formatSize(2048)).toBe("2.0 KB");
    expect(formatSize(3 * 1024 * 1024)).toBe("3.0 MB");
  });

  it("负数与非数字不装作有大小", () => {
    expect(formatSize(-1)).toBe("未知大小");
    expect(formatSize(Number.NaN)).toBe("未知大小");
  });
});

describe("extensionOf", () => {
  it("取扩展名并大写", () => {
    expect(extensionOf("report.md")).toBe("MD");
    expect(extensionOf("a.b.csv")).toBe("CSV");
  });

  it("没有扩展名时给 FILE", () => {
    expect(extensionOf("report")).toBe("FILE");
    expect(extensionOf(".hidden")).toBe("FILE");
    expect(extensionOf("trailing.")).toBe("FILE");
  });
});
