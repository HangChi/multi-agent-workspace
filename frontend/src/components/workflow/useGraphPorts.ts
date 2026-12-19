/**
 * 画布端口注册表：节点把自己的输入 ◉ / 输出 ● 端口 DOM 注册进来，
 * 连线测量与拖拽磁吸都从这里按 key（`agent:<id>` / `group:<id>` / `user:<id>`）取元素。
 * 用 ref 而不是 state：端口注册发生在节点 ref 回调里，不应触发整个画布重渲染。
 */

import { useCallback, useRef } from 'react'

export function useGraphPorts() {
  const inputPortsRef = useRef(new Map<string, HTMLElement>())
  const outputPortsRef = useRef(new Map<string, HTMLElement>())

  const registerInputPort = useCallback((key: string, el: HTMLElement | null) => {
    if (el) inputPortsRef.current.set(key, el)
    else inputPortsRef.current.delete(key)
  }, [])

  const registerOutputPort = useCallback((key: string, el: HTMLElement | null) => {
    if (el) outputPortsRef.current.set(key, el)
    else outputPortsRef.current.delete(key)
  }, [])

  return { inputPortsRef, outputPortsRef, registerInputPort, registerOutputPort }
}

export type GraphPorts = ReturnType<typeof useGraphPorts>
