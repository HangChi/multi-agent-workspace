import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useRef, useState } from 'react'
import { describe, expect, it } from 'vitest'

import { useFocusTrap } from './useFocusTrap'

function ModalInputHarness() {
  const [text, setText] = useState('')
  const panelRef = useRef<HTMLDivElement>(null)
  // 每次渲染都创建新的内联 onClose 闭包，模拟真实页面在受控输入或轮询时的重渲染
  useFocusTrap(true, () => setText(''), panelRef)

  return (
    <div ref={panelRef} tabIndex={-1} data-testid="modal-panel">
      <input aria-label="模板名称" value={text} onChange={(e) => setText(e.target.value)} />
    </div>
  )
}

describe('useFocusTrap', () => {
  it('父组件因受控输入重渲染产生新 onClose 引用时，不会抢走输入框焦点', async () => {
    render(<ModalInputHarness />)
    await waitFor(() => {
      expect(document.activeElement).toBe(screen.getByTestId('modal-panel'))
    })

    const input = screen.getByLabelText('模板名称')
    input.focus()
    expect(document.activeElement).toBe(input)

    fireEvent.change(input, { target: { value: 'A' } })
    await new Promise((r) => setTimeout(r, 20))

    expect(document.activeElement).toBe(input)
  })
})
