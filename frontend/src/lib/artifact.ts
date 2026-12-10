/**
 * 产物（生成的文件）解析与展示辅助。
 *
 * 后端在工具返回里给一个 `data.artifact`：id、文件名、大小、下载地址。
 * 解析成 null 时按普通工具卡片展示——这是「认不出就别猜」的一贯做法，
 * 猜错的样子是给用户一个点了没反应的下载按钮。
 */

import { API_BASE } from "./api";

export interface Artifact {
  id: string;
  /** 卡片标题（后端给的文档标题）；没有就用文件名。 */
  title: string | null;
  filename: string;
  mediaType: string;
  size: number;
  downloadUrl: string;
}

/** 后端给的是相对路径（同源部署也不关心端口）；拼上 API 基址才能直接点。 */
export function absoluteUrl(downloadUrl: string): string {
  if (/^https?:\/\//i.test(downloadUrl)) return downloadUrl;
  const path = downloadUrl.startsWith("/") ? downloadUrl : `/${downloadUrl}`;
  return `${API_BASE}${path}`;
}

/** 1_234_567 → "1.2 MB"。人去判断「这个文件要不要点」靠的是量级，不是字节数。 */
export function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "未知大小";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 扩展名大写，用来当卡片上的角标。没有扩展名时返回 "FILE"。 */
export function extensionOf(filename: string): string {
  const index = filename.lastIndexOf(".");
  if (index <= 0 || index === filename.length - 1) return "FILE";
  return filename.slice(index + 1).toUpperCase();
}

function isArtifact(value: unknown): value is Artifact {
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.id === "string" &&
    typeof record.filename === "string" &&
    typeof record.downloadUrl === "string" &&
    typeof record.size === "number"
  );
}

/** 从工具返回的预览里抠产物。认不出返回 null。 */
export function parseArtifact(preview: string): Artifact | null {
  let payload: unknown;
  try {
    payload = JSON.parse(preview);
  } catch {
    return null;
  }
  if (typeof payload !== "object" || payload === null) return null;

  const data = (payload as Record<string, unknown>).data;
  if (typeof data !== "object" || data === null) return null;

  const artifact = (data as Record<string, unknown>).artifact;
  if (!isArtifact(artifact)) return null;

  const rawTitle = (data as Record<string, unknown>).title;
  return {
    id: artifact.id,
    title: typeof rawTitle === "string" && rawTitle.trim() ? rawTitle.trim() : null,
    filename: artifact.filename,
    mediaType: typeof artifact.mediaType === "string" ? artifact.mediaType : "application/octet-stream",
    size: artifact.size,
    downloadUrl: artifact.downloadUrl,
  };
}
