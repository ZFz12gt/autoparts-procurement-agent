import { describe, expect, it } from "vitest";

import { composeAnswer, parseForm, validate, type FormSpec } from "./form";

const ENVELOPE = JSON.stringify({
  ok: true,
  code: 0,
  data: {
    kind: "form",
    reason: "下单还缺数量和供应商",
    fields: [
      { name: "quantity", label: "数量", kind: "number", required: true, options: [], hint: "采购多少件" },
      { name: "supplier_id", label: "供应商", kind: "number", required: true, options: [], example: "4" },
      { name: "note", label: "备注", kind: "text", required: false, options: [] },
    ],
  },
});

const SPEC: FormSpec = {
  reason: "缺字段",
  fields: [
    { name: "quantity", label: "数量", kind: "number", required: true, options: [], example: null, hint: null },
    { name: "pay", label: "付款方式", kind: "enum", required: true, options: ["现结", "月结"], example: null, hint: null },
    { name: "note", label: "备注", kind: "text", required: false, options: [], example: null, hint: null },
  ],
};

describe("parseForm", () => {
  it("从信封里解析出字段", () => {
    const spec = parseForm(ENVELOPE);

    expect(spec?.reason).toBe("下单还缺数量和供应商");
    expect(spec?.fields.map((field) => field.name)).toEqual(["quantity", "supplier_id", "note"]);
    expect(spec?.fields[0]).toMatchObject({ label: "数量", kind: "number", required: true });
  });

  it("直接是 data（不带信封）也能解析", () => {
    const bare = JSON.stringify({
      kind: "form",
      reason: "缺字段",
      fields: [{ name: "a", label: "A", kind: "text" }],
    });

    expect(parseForm(bare)?.fields).toHaveLength(1);
  });

  it("required 省略时默认必填（宁可多问一次）", () => {
    const spec = parseForm(
      JSON.stringify({ kind: "form", reason: "r", fields: [{ name: "a", label: "A" }] }),
    );

    expect(spec?.fields[0]?.required).toBe(true);
  });

  it("不是表单的预览返回 null（当普通工具卡片显示）", () => {
    expect(parseForm('{"ok":true,"data":{"records":[]}}')).toBeNull();
    expect(parseForm("不是 JSON")).toBeNull();
    expect(parseForm("")).toBeNull();
  });

  it("字段定义坏掉时只丢那一个字段，不整张表作废", () => {
    const spec = parseForm(
      JSON.stringify({
        kind: "form",
        reason: "r",
        fields: [
          { name: "ok_field", label: "好字段", kind: "text" },
          { label: "没有名字", kind: "text" },
          { name: "bad_kind", label: "怪控件", kind: "slider" },
        ],
      }),
    );

    expect(spec?.fields.map((field) => field.name)).toEqual(["ok_field"]);
  });

  it("一个字段都不合法时返回 null", () => {
    expect(parseForm(JSON.stringify({ kind: "form", reason: "r", fields: [] }))).toBeNull();
  });
});

describe("validate", () => {
  it("必填为空时报错，未填的非必填不报", () => {
    const result = validate(SPEC, { quantity: "", pay: "现结" });

    expect(result.ok).toBe(false);
    expect(result.errors.quantity).toBe("请填写数量");
    expect(result.errors.note).toBeUndefined();
  });

  it("数字字段收到非数字时报错", () => {
    const result = validate(SPEC, { quantity: "二十", pay: "现结" });

    expect(result.errors.quantity).toBe("数量必须是数字");
  });

  it("下拉框的值必须在选项里", () => {
    const result = validate(SPEC, { quantity: "20", pay: "赊账" });

    expect(result.errors.pay).toBe("请从选项中选择付款方式");
  });

  it("全部合法时通过", () => {
    expect(validate(SPEC, { quantity: "20", pay: "月结" }).ok).toBe(true);
  });

  it("空白字符算没填", () => {
    expect(validate(SPEC, { quantity: "   ", pay: "月结" }).ok).toBe(false);
  });
});

describe("composeAnswer", () => {
  it("按字段顺序拼成一句人话", () => {
    const text = composeAnswer(SPEC, { quantity: "20", pay: "月结", note: "发顺丰" });

    expect(text).toBe("补充信息——数量：20；付款方式：月结；备注：发顺丰");
  });

  it("没填的非必填字段不出现（不制造空值）", () => {
    const text = composeAnswer(SPEC, { quantity: "20", pay: "现结", note: "  " });

    expect(text).toBe("补充信息——数量：20；付款方式：现结");
  });
});
