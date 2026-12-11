import { useEffect, useId, useState, type ReactNode } from 'react'
import { useI18n } from '../../i18n'
import type { TraceStep } from '../../lib/conversations'
import { formatSeconds } from '../../lib/format'
import Icon, { type IconName } from '../Icon'

type Props = {
  steps: TraceStep[]
  /** Bot đang trả lời: header hiện thời gian + bước đang chạy; xong thì chỉ còn "Xem chi tiết ⌄" */
  pending: boolean
  /** Chữ đầu tiên đã hiện: đồng hồ dừng ở thời gian chờ (khớp số dưới tin khi xong) */
  answering?: boolean
  queuePosition?: number
}

const STEP_ICON: Record<string, IconName> = {
  analyze: 'shield',
  knowledge: 'book',
  think: 'sparkles',
  answer: 'pencil',
}
const TOOL_ICON: Record<string, IconName> = {
  search_documents: 'search',
  web_search: 'search',
  calculate: 'calc',
  compare_numbers: 'calc',
  project_gpa: 'calc',
  plan_gpa_grades: 'calc',
}

const stepIcon = (step: TraceStep): IconName =>
  step.kind === 'tool' ? TOOL_ICON[step.tool ?? ''] ?? 'settings' : STEP_ICON[step.kind] ?? 'info'

function Elapsed({ stopped }: { stopped: boolean }) {
  const { t } = useI18n()
  const [startedAt] = useState(() => performance.now())
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    if (stopped) return // giữ số cuối cùng (lệch tối đa 0,1 s)
    const interval = setInterval(() => setSeconds((performance.now() - startedAt) / 1000), 100)
    return () => clearInterval(interval)
  }, [startedAt, stopped])
  return (
    <span className="flex-none font-mono text-xs tabular-nums text-muted" title={t('reason.elapsed')}>
      {formatSeconds(seconds)}
    </span>
  )
}

function Dots() {
  return (
    <span className="chat-thinking-dots" aria-hidden="true">
      <span className="chat-thinking-dot" />
      <span className="chat-thinking-dot" />
      <span className="chat-thinking-dot" />
    </span>
  )
}

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-medium text-muted">{label}</span>
      {children}
    </div>
  )
}

function StepItem({ step, last }: { step: TraceStep; last: boolean }) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const running = step.status === 'running'
  const failed = step.status === 'error'
  const args = step.args && Object.keys(step.args).length > 0 ? JSON.stringify(step.args, null, 2) : null
  const hasDetails = Boolean(step.thought || args || step.result || step.tool)
  const summary = step.summary || (step.kind === 'think' ? step.thought?.split('\n')[0] : '')

  return (
    <li className="relative">
      {!last && <span className="chat-reason-line" aria-hidden="true" />}
      <button
        type="button"
        onClick={() => hasDetails && setOpen((value) => !value)}
        aria-expanded={hasDetails ? open : undefined}
        aria-controls={hasDetails && open ? detailsId : undefined}
        className={`flex min-h-11 w-full items-start gap-2.5 rounded-xl border-0 bg-transparent px-2 py-1.5 text-left font-sans ${hasDetails ? 'cursor-pointer' : 'cursor-default'}`}
      >
        <span
          className={`relative z-[1] mt-0.5 flex size-[22px] flex-none items-center justify-center rounded-full bg-tint ${failed ? 'text-[#c0392b]' : running ? 'text-accent' : 'text-muted'}`}
        >
          <Icon name={failed ? 'warn' : stepIcon(step)} size={13} />
        </span>
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex min-w-0 items-center gap-2">
            <span className={`min-w-0 truncate text-[14px] font-medium ${running ? 'chat-shimmer' : 'text-heading'}`}>{step.label}</span>
            {step.ms != null && !running && (
              <span className="flex-none font-mono text-[11px] tabular-nums text-muted">{formatSeconds(step.ms / 1000)}</span>
            )}
            {running && <span className="sr-only">{t('reason.running')}</span>}
            {hasDetails && (
              <Icon
                name="chevronDown"
                size={14}
                className={`flex-none text-muted transition-transform duration-200 ${open ? 'rotate-180' : ''}`}
              />
            )}
          </span>
          {summary && <span className="break-words text-[13px] leading-snug text-muted">{summary}</span>}
        </span>
      </button>
      {hasDetails && open && (
        <div id={detailsId} className="mb-2 ml-[42px] flex flex-col gap-2.5 text-[13px] text-heading">
          {step.tool && (
            <Detail label={t('reason.tool')}>
              <code className="w-fit rounded-md bg-tint px-1.5 py-0.5 font-mono text-xs">{step.tool}</code>
            </Detail>
          )}
          {step.thought && (
            <Detail label={t('reason.thought')}>
              <p className="m-0 whitespace-pre-wrap break-words leading-relaxed text-muted">{step.thought}</p>
            </Detail>
          )}
          {args && (
            <Detail label={t('reason.args')}>
              <pre className="m-0 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-tint px-2.5 py-2 font-mono text-xs">{args}</pre>
            </Detail>
          )}
          {step.result && (
            <Detail label={failed ? t('reason.error') : t('reason.result')}>
              <pre className="m-0 max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-tint px-2.5 py-2 font-mono text-xs">{step.result}</pre>
            </Detail>
          )}
        </div>
      )}
    </li>
  )
}

/** Timeline suy luận của một câu trả lời: bot đang làm bước nào, gọi công cụ gì với tham số gì, ra kết quả gì. */
export default function ReasoningPanel({ steps, pending, answering = false, queuePosition }: Props) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const listId = useId()
  const current = [...steps].reverse().find((step) => step.status === 'running')
  const canOpen = steps.length > 0

  return (
    <div className="flex flex-col">
      <button
        type="button"
        onClick={() => canOpen && setOpen((value) => !value)}
        aria-expanded={canOpen ? open : undefined}
        aria-controls={canOpen && open ? listId : undefined}
        aria-label={canOpen ? (open ? t('reason.hideAria') : t('reason.showAria')) : undefined}
        className={`inline-flex max-w-full items-center self-start rounded-lg border-0 bg-transparent text-left font-sans ${
          pending ? 'min-h-10 gap-2 py-1.5 pr-2.5 pl-0.5' : 'min-h-6 gap-1 py-0 pr-1 pl-0.5'
        } ${canOpen ? 'cursor-pointer' : 'cursor-default'}`}
      >
        {pending ? (
          <>
            <Elapsed stopped={answering} />
            <span role="status" aria-live="polite" className="inline-flex min-w-0 items-center">
              {queuePosition != null ? (
                <span className="text-[13px] text-muted">{t('chat.queued')} {queuePosition}</span>
              ) : current ? (
                <span className="chat-shimmer min-w-0 truncate text-[14px] font-medium">{current.label}…</span>
              ) : (
                <>
                  <Dots />
                  <span className="sr-only">{t('chat.thinking')}</span>
                </>
              )}
            </span>
          </>
        ) : (
          <span className="text-[13px] text-muted">{open ? t('reason.hide') : t('reason.show')}</span>
        )}
        {canOpen && (
          <Icon
            name="chevronDown"
            size={16}
            className={`flex-none text-muted transition-transform duration-200 ${open ? 'rotate-180' : ''}`}
          />
        )}
      </button>
      {canOpen && open && (
        <ol id={listId} aria-label={t('reason.label')} className="m-0 flex list-none flex-col gap-1.5 py-1 pr-0 pl-0.5">
          {steps.map((step, index) => (
            <StepItem key={step.id} step={step} last={index === steps.length - 1} />
          ))}
        </ol>
      )}
    </div>
  )
}
