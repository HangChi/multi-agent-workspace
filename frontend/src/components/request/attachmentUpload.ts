/**
 * 需求附件直传对象存储公共辅助函数（038）：
 * - ≤ 20MB：单次 S3 POST Policy + FormData + XHR 进度回调；
 * - 20MB ~ 200MB：自动启用 S3 分片上传，并在 sessionStorage 保存 {upload_id, key} 支持断点续传。
 */

import {
  completeMultipartAttachmentUpload,
  initMultipartAttachmentUpload,
  requestAttachmentUpload,
} from '../../api/endpoints'

export const SINGLE_UPLOAD_THRESHOLD = 20 * 1024 * 1024 // 20MB
export const MAX_ATTACHMENT_SIZE = 200 * 1024 * 1024 // 200MB

function buildResumeKey(requestId: string, file: File): string {
  return `aw.multipart.${requestId}.${file.name}.${file.size}.${file.lastModified}`
}

function loadResumeSession(storageKey: string): { upload_id: string; key: string } | null {
  try {
    const raw = window.sessionStorage.getItem(storageKey)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { upload_id?: unknown; key?: unknown }
    if (typeof parsed.upload_id === 'string' && typeof parsed.key === 'string') {
      return { upload_id: parsed.upload_id, key: parsed.key }
    }
  } catch {
    // ignore storage errors
  }
  return null
}

function saveResumeSession(storageKey: string, session: { upload_id: string; key: string }): void {
  try {
    window.sessionStorage.setItem(storageKey, JSON.stringify(session))
  } catch {
    // ignore storage errors
  }
}

function clearResumeSession(storageKey: string): void {
  try {
    window.sessionStorage.removeItem(storageKey)
  } catch {
    // ignore storage errors
  }
}

async function uploadSinglePart(
  url: string,
  chunk: Blob,
  onLoaded: (loaded: number) => void
): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', url)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onLoaded(e.loaded)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        const rawEtag = (
          xhr.getResponseHeader('ETag') ||
          xhr.getResponseHeader('etag') ||
          ''
        ).replace(/^"+|"+$/g, '')
        resolve(rawEtag || 'part-ok')
      } else {
        reject(new Error(`分片上传失败（对象存储返回 ${xhr.status}）`))
      }
    }
    xhr.onerror = () => reject(new Error('分片上传时网络中断（重新选择同一文件可自动断点续传）'))
    xhr.send(chunk)
  })
}

export async function uploadAttachmentFile(
  requestId: string,
  file: File,
  onProgress?: (pct: number) => void
): Promise<void> {
  if (file.size > MAX_ATTACHMENT_SIZE) {
    throw new Error(`「${file.name}」超过 200MB 限制（${(file.size / 1024 / 1024).toFixed(1)}MB）`)
  }
  const mimeType = file.type || 'application/octet-stream'

  if (file.size > SINGLE_UPLOAD_THRESHOLD) {
    const resumeKey = buildResumeKey(requestId, file)
    const cached = loadResumeSession(resumeKey)
    const session = await initMultipartAttachmentUpload(requestId, {
      filename: file.name,
      size: file.size,
      mime_type: mimeType,
      ...(cached ? { upload_id: cached.upload_id, key: cached.key } : {}),
    })
    saveResumeSession(resumeKey, { upload_id: session.upload_id, key: session.key })

    const completedParts = new Map<number, string>()
    for (const done of session.uploaded_parts) {
      completedParts.set(done.part_number, done.etag)
    }

    const partSizeOf = (partNo: number) => {
      const start = (partNo - 1) * session.chunk_size_bytes
      const end = Math.min(file.size, start + session.chunk_size_bytes)
      return Math.max(0, end - start)
    }

    let finishedBytes = Array.from(completedParts.keys()).reduce(
      (sum, pno) => sum + partSizeOf(pno),
      0
    )
    if (onProgress && file.size > 0) {
      onProgress(Math.min(99, Math.round((finishedBytes / file.size) * 100)))
    }

    for (const part of session.parts) {
      const start = (part.part_number - 1) * session.chunk_size_bytes
      const end = Math.min(file.size, start + session.chunk_size_bytes)
      const chunk = file.slice(start, end)
      const expectedBytes = partSizeOf(part.part_number)
      const etag = await uploadSinglePart(part.upload_url, chunk, (loaded) => {
        if (onProgress && file.size > 0) {
          const pct = Math.min(99, Math.round(((finishedBytes + loaded) / file.size) * 100))
          onProgress(pct)
        }
      })
      completedParts.set(part.part_number, etag)
      finishedBytes += expectedBytes
    }

    const orderedParts = Array.from(completedParts.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([part_number, etag]) => ({ part_number, etag }))

    await completeMultipartAttachmentUpload(requestId, {
      key: session.key,
      upload_id: session.upload_id,
      filename: file.name,
      size: file.size,
      mime_type: mimeType,
      parts: orderedParts,
    })
    clearResumeSession(resumeKey)
    onProgress?.(100)
    return
  }

  const put = await requestAttachmentUpload(requestId, {
    filename: file.name,
    size: file.size,
    mime_type: mimeType,
  })

  const form = new FormData()
  for (const [k, v] of Object.entries(put.upload_fields)) {
    form.append(k, v)
  }
  form.append('file', file)

  await new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', put.upload_url)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) {
        onProgress(Math.round((e.loaded / e.total) * 100))
      }
    }
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300
        ? resolve()
        : reject(
            new Error(
              xhr.status === 400
                ? `「${file.name}」超过大小限制或类型不符，上传被对象存储拒绝`
                : `「${file.name}」上传失败（对象存储返回 ${xhr.status}）`
            )
          )
    xhr.onerror = () => reject(new Error(`「${file.name}」上传时网络中断`))
    xhr.send(form)
  })
}
