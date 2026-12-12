"use client";

/**
 * 审批卡与补全表单。
 *
 * 这两块是「人机分工」的可见部分：写操作必须有人点一下，缺字段必须有人填。
 * 所以它们不做自动消失、不做默认选中——默认值一旦存在，用户就会一路点「下一步」，
 * 审批就变成了橡皮章。
 */

import { useState } from "react";

import { composeAnswer, validate, type FormSpec } from "@/lib/form";
import type { PendingApproval } from "@/lib/turn";
import type { PendingInterrupt } from "@/lib/types";

export function ApprovalCard({
  pending,
  disabled,
  onDecide,
}: {
  pending: PendingApproval;
  disabled: boolean;
  onDecide: (decision: "approve" | "reject") => void;
}) {
  return (
    <div className="card approval" role="group" aria-label="待审批操作">
      <div className="card-head">
        <span className="tag">需要确认</span>
        <span className="card-title">{pending.reason}</span>
      </div>
      <dl className="card-body">
        <dt>工具</dt>
        <dd className="mono">{pending.tool}</dd>
        <dt>参数</dt>
        <dd>
          <pre>{prettyArgs(pending.args)}</pre>
        </dd>
      </dl>
      <div className="card-actions">
        <button
          type="button"
          className="ghost"
          disabled={disabled}
          onClick={() => onDecide("reject")}
        >
          拒绝
        </button>
        <button type="button" disabled={disabled} onClick={() => onDecide("approve")}>
          批准执行
        </button>
      </div>
    </div>
  );
}

export function MissingForm({
  spec,
  disabled,
  onSubmit,
}: {
  spec: FormSpec;
  disabled: boolean;
  onSubmit: (text: string) => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});

  function submit() {
    const result = validate(spec, values);
    setErrors(result.errors);
    if (!result.ok) return;
    onSubmit(composeAnswer(spec, values));
  }

  return (
    <div className="card form" role="group" aria-label="补充信息">
      <div className="card-head">
        <span className="tag">需要补充</span>
        <span className="card-title">{spec.reason}</span>
      </div>
      <div className="fields">
        {spec.fields.map((field) => {
          const error = errors[field.name];
          const id = `field-${field.name}`;
          return (
            <label key={field.name} className="field" htmlFor={id}>
              <span className="field-label">
                {field.label}
                {field.required ? <span className="req">*</span> : null}
                {field.hint ? <span className="field-hint">{field.hint}</span> : null}
              </span>
              {field.kind === "enum" ? (
                <select
                  id={id}
                  value={values[field.name] ?? ""}
                  disabled={disabled}
                  onChange={(event) =>
                    setValues((current) => ({ ...current, [field.name]: event.target.value }))
                  }
                >
                  <option value="">请选择</option>
                  {field.options.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id={id}
                  type={field.kind === "number" ? "number" : field.kind === "date" ? "date" : "text"}
                  value={values[field.name] ?? ""}
                  placeholder={field.example ?? ""}
                  disabled={disabled}
                  onChange={(event) =>
                    setValues((current) => ({ ...current, [field.name]: event.target.value }))
                  }
                />
              )}
              {error ? <span className="field-error">{error}</span> : null}
            </label>
          );
        })}
      </div>
      <div className="card-actions">
        <button type="button" disabled={disabled} onClick={submit}>
          提交
        </button>
      </div>
    </div>
  );
}

/** 参数是模型给的任意结构：能缩进就缩进，缩不动就原样显示。 */
function prettyArgs(args: unknown): string {
  try {
    return JSON.stringify(args, null, 2) ?? String(args);
  } catch {
    return String(args);
  }
}

/** 补字段的顶层字段 ↔ 界面标签。后端 problems 里的 field 就是这些键。 */
const SCALAR_FIELDS: Record<string, { label: string; kind: "text" | "date" }> = {
  order_number: { label: "订单号", kind: "text" },
  create_by: { label: "创建人", kind: "text" },
  expected_arrival_date: { label: "预计到货日", kind: "date" },
};

interface LineRow {
  part_id: string;
  quantity: string;
  unit_price: string;
}

const EMPTY_ROW: LineRow = { part_id: "", quantity: "", unit_price: "" };

function draftOf(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
}

function rowsOf(draft: Record<string, unknown>): LineRow[] {
  const lines = Array.isArray(draft.lines) ? draft.lines : [];
  const rows = lines.flatMap((raw) => {
    const line = draftOf(raw);
    const text = (key: string) => (line[key] === undefined || line[key] === null ? "" : String(line[key]));
    return [{ part_id: text("part_id"), quantity: text("quantity"), unit_price: text("unit_price") }];
  });
  return rows.length > 0 ? rows : [{ ...EMPTY_ROW }];
}

/**
 * 中断卡：后端停下来等用户补数据（目前只有 order_info）。
 *
 * 它和补全表单（MissingForm，来自 ask_missing_fields 的工具返回）不同：这里是
 * 图**停在中断上**，必须把数据交回中断点（POST /api/chat/resume）才能继续，
 * 再发一条普通消息只会被 400 「上一轮操作还在等待审批」挡住。
 */
export function InterruptCard({
  pending,
  disabled,
  onSubmit,
}: {
  pending: PendingInterrupt;
  disabled: boolean;
  onSubmit: (data: Record<string, unknown>) => void;
}) {
  const draft = draftOf(pending.draft);
  const needsLines =
    pending.missingFields.some((field) => field.startsWith("lines")) ||
    pending.problems.some((problem) => problem.field.startsWith("lines"));
  const scalars = Object.entries(SCALAR_FIELDS).filter(([name]) =>
    pending.missingFields.includes(name),
  );

  const [rows, setRows] = useState<LineRow[]>(() => rowsOf(draft));
  const [values, setValues] = useState<Record<string, string>>(() => {
    const seeded: Record<string, string> = {};
    for (const name of pending.missingFields) {
      const current = draft[name];
      if (typeof current === "string" && current) seeded[name] = current;
    }
    return seeded;
  });
  const [answer, setAnswer] = useState("");

  // 认不出的中断类型：至少给一个输入口，不能把会话锁死
  const known = pending.kind === "order_info";

  function setRow(index: number, patch: Partial<LineRow>) {
    setRows((current) => current.map((row, at) => (at === index ? { ...row, ...patch } : row)));
  }

  function filledRows(): LineRow[] {
    return rows.filter((row) => row.part_id.trim() && row.quantity.trim() && row.unit_price.trim());
  }

  function submit() {
    if (!known) {
      const text = answer.trim();
      if (text) onSubmit({ answer: text });
      return;
    }
    const data: Record<string, unknown> = {};
    const lines = filledRows().map((row) => ({
      part_id: Number(row.part_id),
      quantity: Number(row.quantity),
      unit_price: Number(row.unit_price),
    }));
    if (lines.length > 0) data.lines = lines;
    for (const [name] of scalars) {
      const value = values[name]?.trim();
      if (value) data[name] = value;
    }
    onSubmit(data);
  }

  const nothingToSubmit = known
    ? filledRows().length === 0 && scalars.every(([name]) => !values[name]?.trim())
    : !answer.trim();

  return (
    <div className="card interrupt" role="group" aria-label="需要补充订单信息">
      <div className="card-head">
        <span className="tag">需要补充</span>
        <span className="card-title">{pending.message}</span>
      </div>
      {known ? (
        <div className="fields">
          {needsLines ? (
            <div className="field">
              <span className="field-label">
                采购明细<span className="req">*</span>
                <span className="field-hint">零件 ID、数量、单价</span>
              </span>
              {rows.map((row, index) => (
                <div key={index} className="line-row">
                  <input
                    aria-label={`第 ${index + 1} 行零件 ID`}
                    placeholder="零件 ID"
                    value={row.part_id}
                    disabled={disabled}
                    onChange={(event) => setRow(index, { part_id: event.target.value })}
                  />
                  <input
                    aria-label={`第 ${index + 1} 行数量`}
                    placeholder="数量"
                    type="number"
                    value={row.quantity}
                    disabled={disabled}
                    onChange={(event) => setRow(index, { quantity: event.target.value })}
                  />
                  <input
                    aria-label={`第 ${index + 1} 行单价`}
                    placeholder="单价"
                    type="number"
                    step="0.01"
                    value={row.unit_price}
                    disabled={disabled}
                    onChange={(event) => setRow(index, { unit_price: event.target.value })}
                  />
                </div>
              ))}
              <button
                type="button"
                className="ghost"
                disabled={disabled}
                onClick={() => setRows((current) => [...current, { ...EMPTY_ROW }])}
              >
                再加一行
              </button>
            </div>
          ) : null}
          {scalars.map(([name, spec]) => (
            <label key={name} className="field" htmlFor={`interrupt-${name}`}>
              <span className="field-label">{spec.label}</span>
              <input
                id={`interrupt-${name}`}
                type={spec.kind === "date" ? "date" : "text"}
                value={values[name] ?? ""}
                disabled={disabled}
                onChange={(event) =>
                  setValues((current) => ({ ...current, [name]: event.target.value }))
                }
              />
            </label>
          ))}
        </div>
      ) : (
        <div className="fields">
          <label className="field" htmlFor="interrupt-answer">
            <span className="field-label">补充内容</span>
            <textarea
              id="interrupt-answer"
              rows={3}
              value={answer}
              disabled={disabled}
              onChange={(event) => setAnswer(event.target.value)}
            />
          </label>
        </div>
      )}
      <div className="card-actions">
        <button type="button" disabled={disabled || nothingToSubmit} onClick={submit}>
          提交
        </button>
      </div>
    </div>
  );
}
