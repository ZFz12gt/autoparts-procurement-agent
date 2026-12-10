"use client";

/**
 * 待办面板：模型的计划，实时显示进度。
 *
 * 放在阶段条下面：阶段回答「现在大概在哪个环节」，待办回答「具体做完几步」。
 * 只有一个进行中的步骤会被高亮——同时进行两条时用户看不出该等哪个（后端也拦着）。
 */

import { statusMark, todoProgress, type Todo } from "@/lib/todos";

export default function TodoPanel({ todos }: { todos: readonly Todo[] }) {
  if (todos.length === 0) return null;
  const { done, total, percent, current } = todoProgress(todos);

  return (
    <section className="todo-panel" aria-label="执行计划">
      <header className="todo-head">
        <span className="todo-title">
          执行计划 {done}/{total}
        </span>
        <span className="todo-current">{current ? current.content : "已完成"}</span>
      </header>
      <div className="todo-bar" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${percent}%` }} />
      </div>
      <ol className="todo-list">
        {todos.map((todo, index) => (
          <li key={`${index}-${todo.content}`} className={`todo-item ${todo.status}`}>
            <span className="todo-mark" aria-hidden="true">
              {statusMark(todo.status)}
            </span>
            <span className="todo-text">{todo.content}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
