/**
 * 补全表单的解析与提交。
 *
 * 表单不是前端硬编码的：模型调 `ask_missing_fields` 时，工具返回里带着要问哪些字段
 * （名字、标签、控件类型、可选项）。前端照着渲染，用户填完再拼成一句话发回去。
 *
 * 两条约束：
 * - **解析要宽容**：认不出就返回 null（当普通工具调用展示），不要让整轮对话炸掉；
 * - **提交要严格**：必填没填、数字不是数字、选项不在列表里，都不许提交——
 *   让模型收到脏数据，比让用户重填更糟糕。
 */

export type FieldKind = "text" | "number" | "date" | "enum";

export interface FormField {
  name: string;
  label: string;
  kind: FieldKind;
  required: boolean;
  options: string[];
  example: string | null;
  hint: string | null;
}

export interface FormSpec {
  reason: string;
  fields: FormField[];
}

const KINDS: readonly FieldKind[] = ["text", "number", "date", "enum"];

function asString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

/**
 * 从工具返回的预览里抠出表单。预览是后端信封里的 `data`（紧凑 JSON）。
 * 认不出 → null，调用方按普通工具卡片渲染。
 */
export function parseForm(preview: string): FormSpec | null {
  let payload: unknown;
  try {
    payload = JSON.parse(preview);
  } catch {
    return null;
  }
  if (typeof payload !== "object" || payload === null) return null;

  // 信封有两种可能：{ok, data:{...}} 或直接是 data
  const envelope = payload as { data?: unknown; ok?: unknown; kind?: unknown };
  const data =
    envelope.data && typeof envelope.data === "object"
      ? (envelope.data as Record<string, unknown>)
      : (payload as Record<string, unknown>);

  if (data.kind !== "form") return null;
  const rawFields = Array.isArray(data.fields) ? data.fields : [];
  const fields: FormField[] = [];

  for (const item of rawFields) {
    if (typeof item !== "object" || item === null) continue;
    const raw = item as Record<string, unknown>;
    const name = asString(raw.name);
    const label = asString(raw.label);
    // kind 缺省按 text 处理：少一个控件类型的提示，不该让整个字段消失
    const kind = (asString(raw.kind) ?? "text") as FieldKind;
    if (!name || !label || !KINDS.includes(kind)) continue;
    fields.push({
      name,
      label,
      kind,
      required: raw.required !== false,
      options: Array.isArray(raw.options)
        ? raw.options.filter((option): option is string => typeof option === "string")
        : [],
      example: asString(raw.example),
      hint: asString(raw.hint),
    });
  }

  if (fields.length === 0) return null;
  return { reason: asString(data.reason) ?? "还需要补充信息", fields };
}

export interface ValidationResult {
  ok: boolean;
  errors: Record<string, string>;
}

/** 提交前校验。`values` 是 input 里的原始字符串。 */
export function validate(spec: FormSpec, values: Record<string, string>): ValidationResult {
  const errors: Record<string, string> = {};

  for (const field of spec.fields) {
    const value = (values[field.name] ?? "").trim();
    if (!value) {
      if (field.required) errors[field.name] = `请填写${field.label}`;
      continue;
    }
    if (field.kind === "number" && !Number.isFinite(Number(value))) {
      errors[field.name] = `${field.label}必须是数字`;
    }
    if (field.kind === "enum" && !field.options.includes(value)) {
      errors[field.name] = `请从选项中选择${field.label}`;
    }
  }

  return { ok: Object.keys(errors).length === 0, errors };
}

/**
 * 拼成一句发回给模型的话。
 *
 * 用「标签：值」而不是 JSON：模型读自然语言比读 {} 稳，而且这一句也会进对话历史，
 * 将来用户翻记录时看得懂。
 */
export function composeAnswer(spec: FormSpec, values: Record<string, string>): string {
  const parts = spec.fields
    .map((field) => {
      const value = (values[field.name] ?? "").trim();
      return value ? `${field.label}：${value}` : null;
    })
    .filter((part): part is string => part !== null);

  return `补充信息——${parts.join("；")}`;
}
