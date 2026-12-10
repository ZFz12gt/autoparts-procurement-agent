import Workspace from "@/components/Workspace";

export default function Page() {
  return (
    <main className="shell">
      <header className="header">
        <h1>汽车零部件智能采购助手</h1>
        <p className="subtitle">查零部件、看库存、下采购单。写操作会先停下来等你确认。</p>
      </header>
      <Workspace />
    </main>
  );
}
