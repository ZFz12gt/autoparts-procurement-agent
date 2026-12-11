---
name: report-generator
description: 生成可下载的采购分析报告（用户说「出个报告 / 导出一下」时用）
---

# 采购报告

## 结构
1. **结论**：一句话，含关键数字与时间范围。
2. **数据**：表格（按状态、按供应商或按件），每格标注取数工具。
3. **异常**：库存预警、暂停合作的供应商、交期异常。
4. **建议**：只写有数据支撑的，控制在 3 条内。

## 产出方式
- 正文报告用 `generate_document`（`format`: markdown / html），文件名带主题与日期。
- 纯数据表用 `generate_table_report`（CSV，方便再加工）。
- 图表用 `render_chart`，最多 20 个点；先汇总再画。

## 红线
- 报告里的每个数字都要能追到某次工具调用，不允许「约」「大概」。
- 不生成 PDF（当前只支持 markdown/html/csv/json/text），用户要 PDF 就说明并给 markdown。
