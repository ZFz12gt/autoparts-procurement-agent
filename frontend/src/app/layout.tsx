import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "汽车零部件智能采购助手",
  description: "用自然语言查零部件、看库存、下单，写操作需人工审批",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
