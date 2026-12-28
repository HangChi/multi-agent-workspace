/**
 * 技能包（SKILL.md）与 OpenAPI 声明式工具导入工作台（046）：/settings/skills
 */

import { useState, type ChangeEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import {
  createAgentSkill,
  createOpenAPIToolset,
  deleteAgentSkill,
  deleteOpenAPIToolset,
  fetchAgentSkills,
  fetchOpenAPIToolsets,
  updateAgentSkill,
  updateOpenAPIToolset,
  type AgentSkillItem,
  type OpenAPIAuthType,
  type OpenAPIToolsetItem,
} from '../api/skills'
import { useAuth } from '../hooks/useAuth'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select, Textarea } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { SegmentedControl } from '../components/ui/Segmented'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'

type TabKey = 'skills' | 'openapi'

const SAMPLE_SKILL_MD = `---
name: 代码审查 SOP
description: 对 Python/TypeScript 变更执行安全、性能与边界条件结构化审查
tags: [code-review, security]
---

# 审查步骤
1. 先检查认证、权限与输入校验边界；
2. 再检查 N+1 查询与并发竞态；
3. 按「阻断项 / 建议项 / 通过项」输出 Markdown 清单。
`

const SAMPLE_OPENAPI = `{
  "openapi": "3.0.3",
  "info": { "title": "内部工单系统 API", "version": "1.0.0" },
  "servers": [{ "url": "https://api.example.com" }],
  "paths": {
    "/v1/tickets/{ticket_id}": {
      "get": {
        "operationId": "get_ticket",
        "summary": "按 ID 查询工单详情",
        "parameters": [
          { "name": "ticket_id", "in": "path", "required": true, "schema": { "type": "string" } }
        ]
      }
    }
  }
}`

export function SkillsAndOpenApiPage() {
  const { user } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()

  const [tab, setTab] = useState<TabKey>('skills')
  const [error, setError] = useState<string | null>(null)

  // Skill Modal State
  const [openSkillModal, setOpenSkillModal] = useState(false)
  const [skillName, setSkillName] = useState('')
  const [skillDesc, setSkillDesc] = useState('')
  const [skillVisibility, setSkillVisibility] = useState<'private' | 'team'>('private')
  const [skillMd, setSkillMd] = useState(SAMPLE_SKILL_MD)
  const [scriptName, setScriptName] = useState('')
  const [scriptBody, setScriptBody] = useState('')
  const [refName, setRefName] = useState('')
  const [refBody, setRefBody] = useState('')

  // OpenAPI Modal State
  const [openApiModal, setOpenApiModal] = useState(false)
  const [apiName, setApiName] = useState('')
  const [apiBaseOverride, setApiBaseOverride] = useState('')
  const [apiAuthType, setApiAuthType] = useState<OpenAPIAuthType>('none')
  const [apiAuthHeader, setApiAuthHeader] = useState('X-API-Key')
  const [apiCredential, setApiCredential] = useState('')
  const [apiRawSpec, setApiRawSpec] = useState(SAMPLE_OPENAPI)

  const {
    data: skills = [],
    isLoading: loadingSkills,
    error: skillsError,
    refetch: refetchSkills,
  } = useQuery({
    queryKey: ['agentSkills'],
    queryFn: fetchAgentSkills,
  })
  const {
    data: toolsets = [],
    isLoading: loadingApi,
    error: toolsetsError,
    refetch: refetchToolsets,
  } = useQuery({
    queryKey: ['openapiToolsets'],
    queryFn: fetchOpenAPIToolsets,
  })

  const createSkillMut = useMutation({
    mutationFn: () =>
      createAgentSkill({
        name: skillName.trim() || null,
        description: skillDesc.trim() || null,
        visibility: skillVisibility,
        skill_md: skillMd,
        scripts: scriptName.trim() ? { [scriptName.trim()]: scriptBody } : {},
        references: refName.trim() ? { [refName.trim()]: refBody } : {},
      }),
    onSuccess: () => {
      setOpenSkillModal(false)
      setSkillName('')
      setSkillDesc('')
      setScriptName('')
      setScriptBody('')
      setRefName('')
      setRefBody('')
      setError(null)
      void qc.invalidateQueries({ queryKey: ['agentSkills'] })
      toast.success('已保存 Agent Skill，执行时将自动按需渐进加载')
    },
    onError: (e) => setError(extractError(e)),
  })

  const toggleSkillMut = useMutation({
    mutationFn: (item: AgentSkillItem) => updateAgentSkill(item.id, { enabled: !item.enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['agentSkills'] }),
    onError: (e) => setError(extractError(e)),
  })

  const deleteSkillMut = useMutation({
    mutationFn: (id: string) => deleteAgentSkill(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['agentSkills'] })
      toast.success('已删除技能包')
    },
    onError: (e) => setError(extractError(e)),
  })

  const createApiMut = useMutation({
    mutationFn: () =>
      createOpenAPIToolset({
        name: apiName.trim(),
        raw_spec: apiRawSpec,
        base_url_override: apiBaseOverride.trim() || null,
        auth_type: apiAuthType,
        auth_header: apiAuthType === 'api_key' ? apiAuthHeader.trim() : null,
        credential: apiAuthType !== 'none' ? apiCredential.trim() || null : null,
      }),
    onSuccess: (created) => {
      setOpenApiModal(false)
      setApiName('')
      setApiBaseOverride('')
      setApiCredential('')
      setError(null)
      void qc.invalidateQueries({ queryKey: ['openapiToolsets'] })
      toast.success(`已导入 OpenAPI 工具集，解析出 ${created.operations_json.length} 个可调用工具`)
    },
    onError: (e) => setError(extractError(e)),
  })

  const toggleApiMut = useMutation({
    mutationFn: (item: OpenAPIToolsetItem) =>
      updateOpenAPIToolset(item.id, { enabled: !item.enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['openapiToolsets'] }),
    onError: (e) => setError(extractError(e)),
  })

  const deleteApiMut = useMutation({
    mutationFn: (id: string) => deleteOpenAPIToolset(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['openapiToolsets'] })
      toast.success('已删除 OpenAPI 工具集')
    },
    onError: (e) => setError(extractError(e)),
  })

  const handleUploadSkillFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') setSkillMd(reader.result)
    }
    reader.readAsText(file)
    e.target.value = ''
  }

  const handleUploadOpenApiFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') setApiRawSpec(reader.result)
    }
    reader.readAsText(file)
    e.target.value = ''
  }

  return (
    <Page>
      <PageHeader
        title="技能包与 OpenAPI 扩展"
        description="上传符合 SKILL.md 标准的渐进式 SOP 技能包，或粘贴 OpenAPI 3.x / Swagger 文档一键将内部 REST API 转为 Agent 工具。"
      />

      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl<TabKey>
          ariaLabel="技能与 OpenAPI 切换"
          options={[
            { value: 'skills', label: `Agent 技能包 (${skills.length})` },
            { value: 'openapi', label: `OpenAPI 工具集 (${toolsets.length})` },
          ]}
          value={tab}
          onChange={setTab}
        />

        {tab === 'skills' ? (
          <Button
            variant="primary"
            size="sm"
            leftIcon="plus"
            onClick={() => setOpenSkillModal(true)}
          >
            新建 / 导入 SKILL.md
          </Button>
        ) : (
          <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenApiModal(true)}>
            导入 OpenAPI / Swagger
          </Button>
        )}
      </div>

      {tab === 'skills' && skillsError && (
        <ErrorBanner
          error={extractError(skillsError)}
          retry={() => void refetchSkills()}
          className="mb-4"
        />
      )}
      {tab === 'openapi' && toolsetsError && (
        <ErrorBanner
          error={extractError(toolsetsError)}
          retry={() => void refetchToolsets()}
          className="mb-4"
        />
      )}
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mb-4" />}

      {tab === 'skills' ? (
        loadingSkills ? (
          <CardSkeleton lines={3} />
        ) : skills.length === 0 ? (
          <EmptyState
            icon="sparkles"
            title="尚未创建 Agent 技能包"
            description="使用标准 SKILL.md 沉淀团队 SOP、脚本与参考资料。运行时仅注入轻量目录，匹配任务时再由 load_skill 按需加载全文。"
            action={
              <Button variant="primary" size="sm" onClick={() => setOpenSkillModal(true)}>
                创建首个技能包
              </Button>
            }
          />
        ) : (
          <div className="space-y-3">
            {skills.map((sk) => (
              <Card key={sk.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-ink">{sk.name}</span>
                      <code className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-xs text-ink-soft">
                        {sk.slug}
                      </code>
                      <Badge tone={sk.enabled ? 'emerald' : 'amber'}>
                        {sk.enabled ? '已启用' : '已停用'}
                      </Badge>
                      <Badge tone={sk.visibility === 'team' ? 'brand' : 'slate'}>
                        {sk.visibility === 'team' ? '团队共享' : '仅本人'}
                      </Badge>
                      {Object.keys(sk.scripts_json).length > 0 && (
                        <Badge tone="sky">scripts: {Object.keys(sk.scripts_json).length}</Badge>
                      )}
                      {Object.keys(sk.references_json).length > 0 && (
                        <Badge tone="slate">
                          references: {Object.keys(sk.references_json).length}
                        </Badge>
                      )}
                    </div>
                    <p className="text-xs text-ink-muted">{sk.description}</p>
                    {sk.tags.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {sk.tags.map((t) => (
                          <Badge key={t} tone="slate">
                            #{t}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {user && sk.owner_id === user.id ? (
                      <>
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => toggleSkillMut.mutate(sk)}
                        >
                          {sk.enabled ? '停用' : '启用'}
                        </Button>
                        <Button
                          variant="danger"
                          size="sm"
                          onClick={async () => {
                            const ok = await confirm({
                              title: '删除技能包',
                              description: `删除「${sk.name}」后，Agent 将不再加载该技能。`,
                              confirmText: '确认删除',
                              tone: 'danger',
                            })
                            if (ok) deleteSkillMut.mutate(sk.id)
                          }}
                        >
                          删除
                        </Button>
                      </>
                    ) : (
                      <Badge tone="slate">只读</Badge>
                    )}
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )
      ) : loadingApi ? (
        <CardSkeleton lines={3} />
      ) : toolsets.length === 0 ? (
        <EmptyState
          icon="plug"
          title="尚未导入 OpenAPI 工具集"
          description="粘贴或上传 OpenAPI 3.x / Swagger 2.0 文档，自动解析全部 REST 接口并安全加密鉴权凭证，无需开发 MCP Server。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenApiModal(true)}>
              导入首个 OpenAPI 规范
            </Button>
          }
        />
      ) : (
        <div className="space-y-3">
          {toolsets.map((ts) => (
            <Card key={ts.id} className="p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-ink">{ts.name}</span>
                    <Badge tone={ts.enabled ? 'emerald' : 'amber'}>
                      {ts.enabled ? '已启用' : '已停用'}
                    </Badge>
                    <Badge tone="brand">{ts.operations_json.length} 个接口工具</Badge>
                    <Badge tone="slate">鉴权：{ts.auth_type}</Badge>
                  </div>
                  <p className="truncate font-mono text-xs text-ink-soft">{ts.base_url}</p>
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {ts.operations_json.slice(0, 8).map((op) => (
                      <code
                        key={op.tool_name}
                        className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-ink-soft"
                        title={op.summary}
                      >
                        {op.method} {op.path}
                      </code>
                    ))}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <Button variant="secondary" size="sm" onClick={() => toggleApiMut.mutate(ts)}>
                    {ts.enabled ? '停用' : '启用'}
                  </Button>
                  <Button
                    variant="danger"
                    size="sm"
                    onClick={async () => {
                      const ok = await confirm({
                        title: '删除 OpenAPI 工具集',
                        description: `确认移除「${ts.name}」及其全部解析工具？`,
                        confirmText: '确认删除',
                        tone: 'danger',
                      })
                      if (ok) deleteApiMut.mutate(ts.id)
                    }}
                  >
                    删除
                  </Button>
                </div>
              </div>
            </Card>
          ))}
        </div>
      )}

      {/* 新建 / 导入 SKILL.md 弹窗 */}
      <Modal
        open={openSkillModal}
        onClose={() => setOpenSkillModal(false)}
        title="新建 / 导入 Agent Skill（SKILL.md）"
        size="xl"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenSkillModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createSkillMut.isPending}
              disabled={!skillMd.trim()}
              onClick={() => createSkillMut.mutate()}
            >
              保存技能包
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
            <span>支持 YAML frontmatter 自动解析 name / description / tags</span>
            <label className="cursor-pointer font-medium text-accent hover:underline">
              从本地选择 .md 文件
              <input
                type="file"
                accept=".md,.markdown,.txt"
                className="sr-only"
                onChange={handleUploadSkillFile}
              />
            </label>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Input
              label="名称（留空则从 frontmatter 提取）"
              value={skillName}
              onChange={(e) => setSkillName(e.target.value)}
            />
            <Input
              label="简介（可选覆盖）"
              value={skillDesc}
              onChange={(e) => setSkillDesc(e.target.value)}
            />
            <Select
              label="可见范围"
              value={skillVisibility}
              onChange={(e) => setSkillVisibility(e.target.value as 'private' | 'team')}
            >
              <option value="private">仅本人可见</option>
              <option value="team">团队共享（全员只读使用）</option>
            </Select>
          </div>
          <Textarea
            label="SKILL.md 内容"
            required
            rows={8}
            value={skillMd}
            onChange={(e) => setSkillMd(e.target.value)}
            className="font-mono text-xs"
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-2 rounded-lg border border-line p-2.5">
              <Input
                label="附带脚本文件名（可选，如 check.py）"
                value={scriptName}
                onChange={(e) => setScriptName(e.target.value)}
              />
              {scriptName.trim() && (
                <Textarea
                  label="脚本内容"
                  rows={3}
                  value={scriptBody}
                  onChange={(e) => setScriptBody(e.target.value)}
                  className="font-mono text-xs"
                />
              )}
            </div>
            <div className="space-y-2 rounded-lg border border-line p-2.5">
              <Input
                label="附带参考文档名（可选，如 rules.md）"
                value={refName}
                onChange={(e) => setRefName(e.target.value)}
              />
              {refName.trim() && (
                <Textarea
                  label="参考文档内容"
                  rows={3}
                  value={refBody}
                  onChange={(e) => setRefBody(e.target.value)}
                  className="font-mono text-xs"
                />
              )}
            </div>
          </div>
        </div>
      </Modal>

      {/* 导入 OpenAPI 弹窗 */}
      <Modal
        open={openApiModal}
        onClose={() => setOpenApiModal(false)}
        title="声明式导入 OpenAPI / Swagger 工具集"
        description="URL 强制经过 SSRF 安全校验，认证密钥经 Fernet 加密存储。"
        size="xl"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenApiModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createApiMut.isPending}
              disabled={!apiName.trim() || !apiRawSpec.trim()}
              onClick={() => createApiMut.mutate()}
            >
              解析并导入工具
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}
          <div className="flex items-center justify-between text-xs text-ink-muted">
            <span>支持 OpenAPI 3.x / Swagger 2.0（JSON 或 YAML）</span>
            <label className="cursor-pointer font-medium text-accent hover:underline">
              上传 .json / .yaml 文件
              <input
                type="file"
                accept=".json,.yaml,.yml"
                className="sr-only"
                onChange={handleUploadOpenApiFile}
              />
            </label>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="工具集名称"
              required
              placeholder="例如：内部工单系统"
              value={apiName}
              onChange={(e) => setApiName(e.target.value)}
            />
            <Input
              label="Base URL 覆盖（可选，留空从 servers 提取）"
              placeholder="https://api.example.com"
              value={apiBaseOverride}
              onChange={(e) => setApiBaseOverride(e.target.value)}
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Select
              label="认证方式"
              value={apiAuthType}
              onChange={(e) => setApiAuthType(e.target.value as OpenAPIAuthType)}
            >
              <option value="none">无认证</option>
              <option value="bearer">Bearer Token</option>
              <option value="api_key">自定义 API Key 请求头</option>
              <option value="basic">HTTP Basic (user:pass)</option>
            </Select>
            {apiAuthType === 'api_key' && (
              <Input
                label="请求头名称"
                value={apiAuthHeader}
                onChange={(e) => setApiAuthHeader(e.target.value)}
              />
            )}
            {apiAuthType !== 'none' && (
              <Input
                label="认证密钥（加密落库）"
                type="password"
                value={apiCredential}
                onChange={(e) => setApiCredential(e.target.value)}
              />
            )}
          </div>
          <Textarea
            label="OpenAPI JSON / YAML 规范"
            required
            rows={10}
            value={apiRawSpec}
            onChange={(e) => setApiRawSpec(e.target.value)}
            className="font-mono text-xs"
          />
        </div>
      </Modal>
    </Page>
  )
}
