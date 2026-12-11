import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

/**
 * 组件测试需要两件 Next 平时替我们做的事：
 * 1. tsconfig 里 `jsx` 是 `preserve`（交给 Next 转译），vitest 走 esbuild——
 *    不显式指定 automatic 的话组件测试会报「React is not defined」；
 * 2. `@/*` 这个路径别名来自 tsconfig 的 paths，vitest 不认，单独映射一次。
 */
export default defineConfig({
  esbuild: { jsx: "automatic" },
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
});
