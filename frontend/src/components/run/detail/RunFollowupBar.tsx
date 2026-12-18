/**
 * 已完成运行的底部追问输入条（030 多轮追问）。
 */

import { Button } from '../../ui/Button'
import { Input } from '../../ui/Field'

interface Props {
  message: string
  onMessageChange: (value: string) => void
  sending: boolean
  onSubmit: () => void
}

export function RunFollowupBar({ message, onMessageChange, sending, onSubmit }: Props) {
  return (
    <div className="shrink-0 border-t border-line-subtle bg-surface-muted/45 px-5 py-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Input
          value={message}
          onChange={(e) => onMessageChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
              e.preventDefault()
              onSubmit()
            }
          }}
          placeholder="基于当前产出继续追问或要求修改（按 Enter 发送）…"
          wrapperClassName="flex-1"
          aria-label="继续追问输入"
          disabled={sending}
        />
        <Button
          variant="primary"
          size="sm"
          leftIcon="send"
          loading={sending}
          disabled={!message.trim()}
          onClick={onSubmit}
        >
          发送追问
        </Button>
      </div>
    </div>
  )
}
