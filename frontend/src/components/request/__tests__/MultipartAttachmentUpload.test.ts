import { beforeEach, describe, expect, it, vi } from 'vitest'

const requestSingleMock = vi.hoisted(() => vi.fn())
const initMultipartMock = vi.hoisted(() => vi.fn())
const completeMultipartMock = vi.hoisted(() => vi.fn())

vi.mock('../../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/endpoints')>()),
  requestAttachmentUpload: requestSingleMock,
  initMultipartAttachmentUpload: initMultipartMock,
  completeMultipartAttachmentUpload: completeMultipartMock,
}))

import {
  MAX_ATTACHMENT_SIZE,
  SINGLE_UPLOAD_THRESHOLD,
  uploadAttachmentFile,
} from '../attachmentUpload'

describe('038 Multipart Resumable Attachment Upload', () => {
  const sentRequests: { method: string; url: string }[] = []

  beforeEach(() => {
    vi.clearAllMocks()
    window.sessionStorage.clear()
    sentRequests.length = 0

    class FakeXHR {
      method = ''
      url = ''
      status = 200
      upload: {
        onprogress:
          ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null
      } = {
        onprogress: null,
      }
      onload: (() => void) | null = null
      onerror: (() => void) | null = null

      open(method: string, url: string) {
        this.method = method
        this.url = url
      }

      getResponseHeader(name: string) {
        if (name.toLowerCase() === 'etag') {
          return `"etag-for-${this.url.split('partNumber=')[1] ?? 'single'}"`
        }
        return null
      }

      send(body?: Blob | FormData) {
        sentRequests.push({ method: this.method, url: this.url })
        const size = body instanceof Blob ? body.size : 1024
        this.upload.onprogress?.({ lengthComputable: true, loaded: size, total: size })
        this.onload?.()
      }
    }

    vi.stubGlobal('XMLHttpRequest', FakeXHR)
  })

  it('≤20MB 小文件保持单次 POST Policy 直传', async () => {
    expect(SINGLE_UPLOAD_THRESHOLD).toBe(20 * 1024 * 1024)
    expect(MAX_ATTACHMENT_SIZE).toBe(200 * 1024 * 1024)

    requestSingleMock.mockResolvedValueOnce({
      key: 'attachments/req-1/small.txt',
      name: 'small.txt',
      size: 1024,
      mime: 'text/plain',
      upload_url: 'http://minio.local/agent-workbench',
      upload_fields: { key: 'attachments/req-1/small.txt', policy: 'p' },
    })

    const smallFile = new File(['hello'], 'small.txt', { type: 'text/plain' })
    await uploadAttachmentFile('req-1', smallFile)

    expect(requestSingleMock).toHaveBeenCalledTimes(1)
    expect(initMultipartMock).not.toHaveBeenCalled()
    expect(sentRequests).toEqual([{ method: 'POST', url: 'http://minio.local/agent-workbench' }])
  })

  it('>20MB 大文件自动分片上传，并支持 sessionStorage 断点续传跳过已传分片', async () => {
    const bigSize = 22 * 1024 * 1024
    const bigFile = new File([new Uint8Array(16)], 'archive.zip', {
      type: 'application/zip',
      lastModified: 1700000000000,
    })
    Object.defineProperty(bigFile, 'size', { value: bigSize })

    // 预置断点续传缓存（模拟前一次上传第 1 片后断网）
    const resumeStorageKey = `aw.multipart.req-1.archive.zip.${bigSize}.1700000000000`
    window.sessionStorage.setItem(
      resumeStorageKey,
      JSON.stringify({ upload_id: 'up-resume-1', key: 'attachments/req-1/archive.zip' })
    )

    initMultipartMock.mockResolvedValueOnce({
      key: 'attachments/req-1/archive.zip',
      upload_id: 'up-resume-1',
      chunk_size_bytes: 10 * 1024 * 1024,
      total_parts: 3,
      uploaded_parts: [{ part_number: 1, etag: 'already-uploaded-etag-1' }],
      parts: [
        { part_number: 2, upload_url: 'http://minio.local/put?partNumber=2' },
        { part_number: 3, upload_url: 'http://minio.local/put?partNumber=3' },
      ],
    })
    completeMultipartMock.mockResolvedValueOnce({
      key: 'attachments/req-1/archive.zip',
      name: 'archive.zip',
      size: bigSize,
      mime: 'application/zip',
    })

    const progressMarks: number[] = []
    await uploadAttachmentFile('req-1', bigFile, (pct) => progressMarks.push(pct))

    expect(initMultipartMock).toHaveBeenCalledWith('req-1', {
      filename: 'archive.zip',
      size: bigSize,
      mime_type: 'application/zip',
      upload_id: 'up-resume-1',
      key: 'attachments/req-1/archive.zip',
    })
    // 只发第 2、3 片 PUT，跳过了第 1 片
    expect(sentRequests).toEqual([
      { method: 'PUT', url: 'http://minio.local/put?partNumber=2' },
      { method: 'PUT', url: 'http://minio.local/put?partNumber=3' },
    ])
    expect(completeMultipartMock).toHaveBeenCalledWith('req-1', {
      key: 'attachments/req-1/archive.zip',
      upload_id: 'up-resume-1',
      filename: 'archive.zip',
      size: bigSize,
      mime_type: 'application/zip',
      parts: [
        { part_number: 1, etag: 'already-uploaded-etag-1' },
        { part_number: 2, etag: 'etag-for-2' },
        { part_number: 3, etag: 'etag-for-3' },
      ],
    })
    expect(window.sessionStorage.getItem(resumeStorageKey)).toBeNull()
    expect(progressMarks[progressMarks.length - 1]).toBe(100)
  })
})
