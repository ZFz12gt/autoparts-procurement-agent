"use client";

/**
 * 产物卡片：模型生成的文件，点一下就下载。
 *
 * 用 <a download> 而不是 fetch + Blob：文件名由后端的 Content-Disposition 决定
 * （含中文与时间戳），走原生下载既能保住文件名，也不用把文件内容读进 JS 内存。
 *
 * 卡片上给「类型 + 大小」两个信息：用户判断要不要点，靠的是这两个，不是文件名。
 */

import { absoluteUrl, extensionOf, formatSize, type Artifact } from "@/lib/artifact";

export default function ArtifactCard({
  artifact,
  title,
}: {
  artifact: Artifact;
  title?: string;
}) {
  return (
    <a
      className="card artifact"
      href={absoluteUrl(artifact.downloadUrl)}
      download={artifact.filename}
      aria-label={`下载 ${artifact.filename}`}
    >
      <span className="artifact-badge">{extensionOf(artifact.filename)}</span>
      <span className="artifact-body">
        <span className="card-title">{title?.trim() || artifact.filename}</span>
        <span className="artifact-meta">
          {artifact.filename} · {formatSize(artifact.size)}
        </span>
      </span>
      <span className="artifact-action">下载</span>
    </a>
  );
}
