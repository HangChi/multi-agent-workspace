/**
 * 需求附件直传对象存储公共辅助函数（POST Policy + FormData + XHR 进度回调）。
 * 独立为纯 TS 模块，满足 Vite React Fast Refresh 仅导出组件的约束。
 */

import { requestAttachmentUpload } from '../../api/endpoints'

export const MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024 // 20MB

export async function uploadAttachmentFile(
  requestId: string,
  file: File,
  onProgress?: (pct: number) => void
): Promise<void> {
  if (file.size > MAX_ATTACHMENT_SIZE) {
    throw new Error(`「${file.name}」超过 20MB 限制（${(file.size / 1024 / 1024).toFixed(1)}MB）`)
  }
  const put = await requestAttachmentUpload(requestId, {
    filename: file.name,
    size: file.size,
    mime_type: file.type || 'application/octet-stream',
  })

  const form = new FormData()
  for (const [k, v] of Object.entries(put.upload_fields)) {
    form.append(k, v)
  }
  // 文件字段名必须是 file，且放在最后（S3/MinIO 表单约定）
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
