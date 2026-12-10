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
