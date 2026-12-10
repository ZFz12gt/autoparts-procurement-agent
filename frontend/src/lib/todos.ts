/**
 * 待办清单的解析与进度计算。
 *
 * 后端每次下发的是**完整清单**（不是增量），所以这里只做两件事：校验形状、算进度。
 * 进度按「已完成 / 总数」算，`in_progress` 单独标出来给当前步骤用——不把
 * 「进行中」算成半格：用户看到 2/3 就是 2/3，不想要 2.5/3。
 */

export type TodoStatus = "pending" | "in_progress" | "completed";

export interface Todo {
  content: string;
  status: TodoStatus;
}

const STATUSES: readonly TodoStatus[] = ["pending", "in_progress", "completed"];

function toTodo(value: unknown): Todo | null {
  if (typeof value !== "object" || value === null) return null;
  const record = value as Record<string, unknown>;
  const content = typeof record.content === "string" ? record.content.trim() : "";
  const status = record.status as TodoStatus;
  if (!content || !STATUSES.includes(status)) return null;
  return { content, status };
}

/** 解析 SSE 里的 todos 数组。认不出的条目直接丢掉，不整份作废。 */
export function parseTodos(raw: unknown): Todo[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(toTodo).filter((todo): todo is Todo => todo !== null);
}

export interface TodoProgress {
  done: number;
  total: number;
  /** 0..100，用于进度条宽度。空清单返回 0。 */
  percent: number;
  current: Todo | null;
}

export function todoProgress(todos: readonly Todo[]): TodoProgress {
  const done = todos.filter((todo) => todo.status === "completed").length;
  const total = todos.length;
  return {
    done,
    total,
    percent: total === 0 ? 0 : Math.round((done / total) * 100),
    current: todos.find((todo) => todo.status === "in_progress") ?? null,
  };
}

/** 状态图标：文字符号比 SVG 更省事，也不怕字体缺字。 */
export function statusMark(status: TodoStatus): string {
  if (status === "completed") return "✓";
  if (status === "in_progress") return "▸";
  return "·";
}
