/**
 * 审批卡的人话化。
 *
 * 卡片的读者是采购员，不是开发。把 `{"lines":[{"part_id":9,"quantity":5}]}`
 * 原样铺给他看，等于让他自己拼金额、自己对字段名——而点「批准」的正是他。
 * 所以这里把工具参数翻成「数量 5 / 单价 ¥385.00 / 合计 ¥1,925.00」。
 *
 * 两条纪律：
 * - **只做展示，不做决策**：认不出的字段原样留着，绝不猜值；
 * - 原始参数永远可查（折叠在卡底）：翻译错了要能一眼看出来，而不是让人盲点批准。
 */

export interface ApprovalField {
  label: string;
  value: string;
}

export interface ApprovalLine {
  part: string;
  quantity: string;
  unitPrice: string;
  amount: string;
}

export interface ApprovalView {
  /** 明细之外的字段，按后端给的顺序 */
  fields: ApprovalField[];
  /** 明细行（订单类工具才有） */
  lines: ApprovalLine[];
  /** 合计金额；算不出来就是 null（缺单价时不编数字） */
  total: string | null;
  /** 原始参数，折叠区里给想核对的人看 */
  raw: string;
}

/** 字段名 → 中文标签。认不出的字段直接显示原字段名，不硬翻。 */
const LABELS: Record<string, string> = {
  id: "编号",
  part_id: "零部件编号",
  part_name: "零部件",
  part_code: "零件编码",
  oem_number: "OEM 号",
  name: "名称",
  brand: "品牌",
  model: "型号",
  specification: "规格",
  unit: "单位",
  category: "分类",
  quantity: "数量",
  unit_price: "单价",
  amount: "金额",
  purchase_price: "采购价",
  suggested_retail_price: "建议零售价",
  stock_warning_value: "安全库存",
  order_number: "订单号",
  create_by: "创建人",
  expected_arrival_date: "预计到货",
  status: "状态",
  supplier_id: "供应商编号",
  supplier_name: "供应商",
  warehouse_location: "库位",
  batch_no: "批次",
  contact_person: "联系人",
  phone: "电话",
  credit_rating: "信用等级",
  lead_time_days: "交期（天）",
};

/** 金额类字段：统一 ¥ + 两位小数，别让「385」和「¥385.00」同时出现在一屏。 */
const MONEY = new Set(["unit_price", "amount", "purchase_price", "suggested_retail_price"]);

function money(value: unknown): string | null {
  const number = typeof value === "number" ? value : Number(value);
  if (value === null || value === "" || !Number.isFinite(number)) return null;
  return `¥${number.toLocaleString("zh-CN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function text(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** 金额字段走 money()；解析不出来就退回原文，不显示 ¥0.00 这种假数。 */
function fieldValue(key: string, value: unknown): string {
  return MONEY.has(key) ? (money(value) ?? text(value)) : text(value);
}

interface Line {
  view: ApprovalLine;
  /** 数量 × 单价；任一缺失就是 null，合计宁可空着 */
  amount: number | null;
}

function toLines(raw: unknown): Line[] {
  if (!Array.isArray(raw)) return [];
  return raw.map((item, index) => {
    const row = (typeof item === "object" && item !== null ? item : {}) as Record<string, unknown>;
    const quantity = Number(row.quantity);
    const price = Number(row.unit_price);
    const amount =
      Number.isFinite(quantity) && Number.isFinite(price) && row.unit_price !== undefined
        ? quantity * price
        : null;
    const named = row.part_name ?? row.part_code ?? row.name;
    const part =
      text(named) !== "—"
        ? text(named)
        : row.part_id !== undefined
          ? `编号 ${text(row.part_id)}`
          : `第 ${index + 1} 行`;
    return {
      view: {
        part,
        quantity: text(row.quantity),
        unitPrice: money(row.unit_price) ?? text(row.unit_price),
        amount: amount === null ? "—" : (money(amount) ?? "—"),
      },
      amount,
    };
  });
}

export function describeApproval(args: unknown): ApprovalView {
  let raw: string;
  try {
    raw = JSON.stringify(args, null, 2) ?? String(args);
  } catch {
    raw = String(args);
  }

  if (typeof args !== "object" || args === null || Array.isArray(args)) {
    return { fields: [], lines: [], total: null, raw };
  }

  const fields: ApprovalField[] = [];
  const lines: Line[] = [];

  for (const [key, value] of Object.entries(args as Record<string, unknown>)) {
    if (key === "lines") {
      lines.push(...toLines(value));
      continue;
    }
    fields.push({ label: LABELS[key] ?? key, value: fieldValue(key, value) });
  }

  const amounts = lines.map((line) => line.amount);
  const total =
    amounts.length > 0 && amounts.every((amount): amount is number => amount !== null)
      ? amounts.reduce((sum, amount) => sum + amount, 0)
      : null;

  return {
    fields,
    lines: lines.map((line) => line.view),
    total: total === null ? null : money(total),
    raw,
  };
}
