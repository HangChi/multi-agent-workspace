import { useCallback } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import {
  addGroupMember,
  type Agent,
  createGroup,
  deleteGroup,
  type Group,
  removeGroupMember,
  replaceGroupTopology,
} from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { useToast } from '../components/ui/useToast'

interface UseWorkflowGraphMutationsOptions {
  agents: Agent[]
  groups: Group[]
  onError: (message: string | null) => void
}

/**
 * 画布节点连线与控制节点增删动作集合。
 *
 * F-05：所有跨多步的编排拓扑变更（新建两节点串联流、合并两条串联流、
 * 在串联入口前插节点、将 fan_out 升级为 map_reduce、在 map_reduce 汇聚节点前新增并行分支）
 * 统一走单次原子事务接口（`createGroup(..., member_agent_ids)` / `replaceGroupTopology`），
 * 消除中途失败残留 0 成员或 1 成员孤儿组的问题。
 */
export function useWorkflowGraphMutations({
  agents,
  groups,
  onError,
}: UseWorkflowGraphMutationsOptions) {
  const qc = useQueryClient()
  const toast = useToast()

  const handleLinkNodes = useCallback(
    async (source: { kind: 'agent' | 'control'; id: string }, toAgent: Agent) => {
      onError(null)
      try {
        // 1. 控制节点（并行 ⑃ / 路由 ◇ / 汇聚 ⊕）连向单 Agent 节点
        if (source.kind === 'control') {
          const ctrl = groups.find((g) => g.id === source.id)
          if (!ctrl) return
          if (ctrl.members.some((m) => m.agent_id === toAgent.id)) {
            toast.info(`「${toAgent.name}」已连接在此控制节点下游`)
            return
          }
          const maxPos = ctrl.members.reduce((max, m) => Math.max(max, m.position), 0)
          if (ctrl.routing_strategy === 'map_reduce' && ctrl.members.length >= 2) {
            // 已存在汇聚节点时，从控制块拉出的新连线作为新增并行 Map 分支原子插入到汇聚节点之前
            const sorted = [...ctrl.members].sort((a, b) => a.position - b.position)
            const mappers = sorted.slice(0, -1).map((m) => m.agent_id)
            const reducerId = sorted[sorted.length - 1].agent_id
            await replaceGroupTopology(ctrl.id, {
              member_agent_ids: [...mappers, toAgent.id, reducerId],
            })
            await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
            toast.success(`已新增并行分支「${ctrl.name} → ${toAgent.name}」`)
            return
          }
          await addGroupMember(ctrl.id, {
            agent_id: toAgent.id,
            position: maxPos + 1,
          })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已连接分支「${ctrl.name} → ${toAgent.name}」`)
          return
        }

        // 2. 单 Agent 节点连向另一单 Agent 节点
        const fromAgent = agents.find((a) => a.id === source.id)
        if (!fromAgent || fromAgent.id === toAgent.id) return

        // 2.0 若源 Agent 是某个 Map-Reduce 控制块的分支，或某个 >=2 分支并行组的成员 → 原子绑定/升级为汇聚节点
        const pendingMr = groups.find(
          (g) =>
            g.routing_strategy === 'map_reduce' &&
            g.members.some((m) => m.agent_id === fromAgent.id) &&
            !g.members.some((m) => m.agent_id === toAgent.id)
        )
        if (pendingMr) {
          const maxPos = pendingMr.members.reduce((max, m) => Math.max(max, m.position), 0)
          await addGroupMember(pendingMr.id, { agent_id: toAgent.id, position: maxPos + 1 })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已将「${toAgent.name}」设为「${pendingMr.name}」的汇聚节点`)
          return
        }

        const upgradableFanOut = groups.find(
          (g) =>
            g.routing_strategy === 'fan_out' &&
            g.members.length >= 2 &&
            g.members.some((m) => m.agent_id === fromAgent.id) &&
            !g.members.some((m) => m.agent_id === toAgent.id)
        )
        if (upgradableFanOut) {
          const orderedIds = [...upgradableFanOut.members]
            .sort((a, b) => a.position - b.position)
            .map((m) => m.agent_id)
          await replaceGroupTopology(upgradableFanOut.id, {
            routing_strategy: 'map_reduce',
            member_agent_ids: [...orderedIds, toAgent.id],
          })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(
            '已升级为并行汇聚工作流',
            `${upgradableFanOut.members.length} 路并行分支完成后将自动汇聚至「${toAgent.name}」`
          )
          return
        }

        const pipelines = groups.filter((g) => g.routing_strategy === 'pipeline')
        // 情况 A：fromAgent 已是某条串联流的末尾节点 → 直接向后追加（若 toAgent 是另一条串联流入口，则原子合并并解散旧链）
        const tailPipe = pipelines.find((pg) => {
          const sorted = [...pg.members].sort((a, b) => a.position - b.position)
          return sorted.length > 0 && sorted[sorted.length - 1].agent_id === fromAgent.id
        })
        const headPipe = pipelines.find((pg) => {
          const sorted = [...pg.members].sort((a, b) => a.position - b.position)
          return sorted.length > 0 && sorted[0].agent_id === toAgent.id
        })

        if (tailPipe) {
          if (tailPipe.members.some((m) => m.agent_id === toAgent.id)) {
            toast.info('不能在同一条串联流中形成环路')
            return
          }
          const tailOrdered = [...tailPipe.members]
            .sort((a, b) => a.position - b.position)
            .map((m) => m.agent_id)
          if (headPipe && headPipe.id !== tailPipe.id) {
            const headOrdered = [...headPipe.members]
              .sort((a, b) => a.position - b.position)
              .map((m) => m.agent_id)
              .filter((aid) => !tailOrdered.includes(aid))
            await replaceGroupTopology(tailPipe.id, {
              member_agent_ids: [...tailOrdered, ...headOrdered],
              dissolve_group_id: headPipe.id,
            })
          } else {
            const maxPos = tailPipe.members.reduce((max, m) => Math.max(max, m.position), 0)
            await addGroupMember(tailPipe.id, {
              agent_id: toAgent.id,
              position: maxPos + 1,
            })
          }
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已串联节点「${fromAgent.name} → ${toAgent.name}」`)
          return
        }

        // 情况 B：toAgent 是某条串联流的入口节点，且 fromAgent 尚未入链 → 原子插到最前面作为新入口
        const fromInAnyPipe = pipelines.some((pg) =>
          pg.members.some((m) => m.agent_id === fromAgent.id)
        )
        if (headPipe && !fromInAnyPipe) {
          const headOrdered = [...headPipe.members]
            .sort((a, b) => a.position - b.position)
            .map((m) => m.agent_id)
          await replaceGroupTopology(headPipe.id, {
            member_agent_ids: [fromAgent.id, ...headOrdered],
          })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已将「${fromAgent.name}」设为工作流新入口`)
          return
        }

        // 情况 C：单请求原子新建一条包含两个初始节点的串联流
        const baseName = `${fromAgent.name} → ${toAgent.name}`.slice(0, 52)
        const uniqSuffix = groups.some((g) => g.name === baseName) ? ` #${groups.length + 1}` : ''
        await createGroup({
          name: `${baseName}${uniqSuffix}`,
          description: '画布节点连线工作流',
          routing_strategy: 'pipeline',
          member_agent_ids: [fromAgent.id, toAgent.id],
        })
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.success(`已建立工作流连线「${fromAgent.name} → ${toAgent.name}」`)
      } catch (e) {
        onError(extractError(e))
      }
    },
    [agents, groups, onError, qc, toast]
  )

  const handleDisconnectEdge = useCallback(
    async (groupId: string, targetAgentId: string) => {
      onError(null)
      try {
        const grp = groups.find((g) => g.id === groupId)
        if (!grp) return
        if (grp.routing_strategy === 'pipeline' && grp.members.length <= 2) {
          // 仅剩两个节点的串联边断开后，直接解散隐式串联组，两个 Agent 回归独立单节点
          await deleteGroup(groupId)
        } else if (grp.routing_strategy === 'map_reduce') {
          const sorted = [...grp.members].sort((a, b) => a.position - b.position)
          const isReducer =
            sorted.length >= 2 && sorted[sorted.length - 1].agent_id === targetAgentId
          if (isReducer && sorted.length - 1 >= 2) {
            // 断开汇聚节点后若仍保留多路并行分支，单事务平滑退回 fan_out 保持可运行
            await replaceGroupTopology(groupId, {
              routing_strategy: 'fan_out',
              member_agent_ids: sorted.slice(0, -1).map((m) => m.agent_id),
            })
          } else {
            await removeGroupMember(groupId, targetAgentId)
          }
        } else {
          await removeGroupMember(groupId, targetAgentId)
        }
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.info('已断开工作流连线')
      } catch (e) {
        onError(extractError(e))
      }
    },
    [groups, onError, qc, toast]
  )

  const handleCreateControlNode = useCallback(
    async (strategy: 'fan_out' | 'router' | 'map_reduce') => {
      onError(null)
      try {
        const existingCount = groups.filter((g) => g.routing_strategy === strategy).length
        const title =
          strategy === 'router'
            ? `智能路由 #${existingCount + 1}`
            : strategy === 'map_reduce'
              ? `并行汇聚 #${existingCount + 1}`
              : `并行分发 #${existingCount + 1}`
        await createGroup({
          name: title,
          description: '画布控制节点',
          routing_strategy: strategy,
        })
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.success(
          `已添加「${title}」节点`,
          strategy === 'map_reduce'
            ? '从右侧 ● 拉线连接并行分支，再从分支拉线到汇聚 Agent 形成分—合闭环'
            : '从它的右侧 ● 拉线连向各个 Agent 即可建立分支'
        )
      } catch (e) {
        onError(extractError(e))
      }
    },
    [groups, onError, qc, toast]
  )

  const handleDeleteControlNode = useCallback(
    async (groupId: string) => {
      onError(null)
      try {
        await deleteGroup(groupId)
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.info('已移除控制节点')
      } catch (e) {
        onError(extractError(e))
      }
    },
    [onError, qc, toast]
  )

  return {
    handleLinkNodes,
    handleDisconnectEdge,
    handleCreateControlNode,
    handleDeleteControlNode,
  }
}
