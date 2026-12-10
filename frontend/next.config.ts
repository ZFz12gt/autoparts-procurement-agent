import type { NextConfig } from "next";

/**
 * 前端只做展示：所有数据都从后端拿。
 * 不配 rewrites 代理——基址通过环境变量给，测试/预览/同桌部署都不用改代码。
 */
const nextConfig: NextConfig = {
  reactStrictMode: true,
};

export default nextConfig;
