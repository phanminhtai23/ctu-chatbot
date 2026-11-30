import { useEffect, useId, useMemo, useRef, useState, type ComponentProps } from 'react'
import { useFormatDate } from '../../hooks/useFormatDate'
import { useI18n } from '../../i18n'
import { referenceKey, referenceSources, webSources, type ChatMessage, type SourceRef } from '../../lib/conversations'
import { fillTemplate, formatBytes, formatSeconds } from '../../lib/format'
import Icon, { type IconName } from '../Icon'
import Markdown from './Markdown'

export type UiMessage = ChatMessage & {
  /** Bot đang trả lời (tin tạm, nội dung tăng dần theo từng đoạn stream) */
  pending?: boolean
  /** Đang xếp hàng chờ tới lượt (server đông); undefined khi không phải chờ */
  queuePosition?: number
}

type Props = {
  message: UiMessage
  /** Không truyền = ẩn nút báo cáo (ví dụ khách xem qua liên kết chia sẻ) */
  onReport?: (message: UiMessage) => void
  /** Mở cửa sổ xem Điều được tham chiếu */
  onOpenReference: (source: SourceRef) => void
  /** Điều đang mở trong cửa sổ tham chiếu (null nếu đang đóng) */
  activeSource: SourceRef | null
}

function WaitingClock() {
  const { t } = useI18n()
  const [startedAt] = useState(() => performance.now())
  const [seconds, setSeconds] = useState(0)

  useEffect(() => {
    const interval = setInterval(() => setSeconds((performance.now() - startedAt) / 1000), 100)
    return () => clearInterval(interval)
  }, [startedAt])

  return (
    <span className="inline-flex items-center gap-1.5 tabular-nums" title={t('chat.waited')}>
      <Icon name="clock" size={14} />
      <span className="sr-only">{t('chat.waited')}: </span>
      {formatSeconds(seconds)}
    </span>
  )
}

function ThinkingIndicator({ queuePosition }: { queuePosition?: number }) {
  const { t } = useI18n()
  return (
    <span role="status" aria-atomic="true" className="inline-flex min-h-9 max-w-full items-center gap-3 py-2">
      <span className="chat-thinking-dots" aria-hidden="true">
        <span className="chat-thinking-dot" />
        <span className="chat-thinking-dot" />
        <span className="chat-thinking-dot" />
      </span>
      {queuePosition != null ? (
        <span className="text-[13px] text-muted">{t('chat.queued')} {queuePosition}</span>
      ) : (
        <span className="sr-only">{t('chat.thinking')}</span>
      )}
    </span>
  )
}

/** "Điều 34" trong câu trả lời -> "[Điều 34](#ref-34)" cho những Điều có tham chiếu, để bấm vào xem được ngay. */
function linkifyArticles(text: string, articles: Set<number>): string {
  if (articles.size === 0) return text
  return text.replace(/(Điều|điều)\s+(\d{1,2})\b/g, (match, _word: string, num: string) =>
    articles.has(Number(num)) ? `[${match}](#ref-${num})` : match,
  )
}

function MessageAction({
  icon, label, hint, ...buttonProps
}: Pick<ComponentProps<'button'>, 'onClick' | 'aria-expanded' | 'aria-controls'> & {
  icon: IconName
  label: string
  hint?: string
}) {
  return (
    <button
      {...buttonProps}
      type="button"
      aria-label={label}
      className="chat-message-action relative inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent text-muted aria-expanded:text-accent"
    >
      <Icon name={icon} size={16} />
      {hint && (
        <span
          aria-hidden="true"
          className="chat-message-action-hint pointer-events-none absolute top-full left-1/2 z-10 mt-1 -translate-x-1/2 whitespace-nowrap rounded-full border border-line bg-tint px-2.5 py-1 font-sans text-xs text-heading shadow-sm"
        >
          {hint}
        </span>
      )}
    </button>
  )
}

function MessageTimeButton({ iso, align }: { iso: string; align: 'start' | 'end' }) {
  const { t } = useI18n()
  const formatDate = useFormatDate()
  const id = useId()
  const anchor = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (!open) return
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !anchor.current?.contains(event.target)) setOpen(false)
    }
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', dismiss)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown', dismiss)
      document.removeEventListener('keydown', escape)
    }
  }, [open])

  return (
    <div ref={anchor} className="flex sm:relative">
      <MessageAction
        icon="ellipsis"
        label={t('chat.messageSentAt')}
        onClick={() => setOpen((current) => !current)}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
      />
      {open && (
        <time
          id={id}
          dateTime={iso}
          className={`chat-glass-panel absolute bottom-full z-10 mb-1 w-max max-w-[90vw] rounded-xl px-3 py-1.5 text-xs text-heading ${align === 'end' ? 'right-0' : 'left-0'}`}
        >
          {fillTemplate(t('chat.sentAt'), { time: formatDate(iso) })}
        </time>
      )}
    </div>
  )
}

async function copyText(text: string) {
  if (navigator.clipboard) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // Try the copy command when the browser rejects Clipboard API access.
    }
  }

  // The Wi-Fi preview runs on HTTP, where navigator.clipboard is unavailable.
  const focused = document.activeElement
  const field = document.createElement('textarea')
  field.value = text
  field.readOnly = true
  field.tabIndex = -1
  field.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none;font-size:16px'
  document.body.append(field)
  try {
    field.select()
    field.setSelectionRange(0, field.value.length)
    if (!document.execCommand('copy')) throw new Error('Copy unavailable')
  } finally {
    field.remove()
    if (focused instanceof HTMLElement && focused !== document.body) focused.focus({ preventScroll: true })
  }
}

function CopyMessageButton({ content }: { content: string }) {
  const { t } = useI18n()
  const [result, setResult] = useState<'copied' | 'error' | null>(null)

  useEffect(() => {
    if (!result) return
    const timer = window.setTimeout(() => setResult(null), 2000)
    return () => window.clearTimeout(timer)
  }, [result])

  const copy = async () => {
    try {
      await copyText(content)
      setResult('copied')
    } catch {
      setResult('error')
    }
  }

  const status = result === 'copied' ? t('chat.copiedMessage') : result === 'error' ? t('chat.copyFailed') : ''
  return (
    <>
      <MessageAction
        icon={result === 'copied' ? 'check' : result === 'error' ? 'warn' : 'copy'}
        label={t('chat.copyMessage')}
        hint={status || t('chat.copy')}
        onClick={copy}
      />
      <span role="status" className="sr-only">{status}</span>
    </>
  )
}

export default function MessageBubble({ message, onReport, onOpenReference, activeSource }: Props) {
  const { t } = useI18n()
  const sources = useMemo(() => referenceSources(message.sources), [message.sources])
  const web = useMemo(() => webSources(message.sources), [message.sources])
  // Chỉ gắn liên kết trong câu trả lời nếu số Điều xác định được một nguồn duy nhất.
  const inlineSources = useMemo(() => {
    const byArticle = new Map<number, SourceRef | null>()
    for (const source of sources) {
      byArticle.set(source.article, byArticle.has(source.article) ? null : source)
    }
    return byArticle
  }, [sources])
  const content = useMemo(
    () => (message.pending ? message.content : linkifyArticles(
      message.content,
      new Set([...inlineSources].filter(([, source]) => source !== null).map(([article]) => article)),
    )),
    [message.content, message.pending, inlineSources],
  )

  if (message.role === 'user') {
    return (
      <div className="chat-message relative flex max-w-[85%] flex-col items-end gap-1 self-end">
        {message.author_name && <span className="px-1 text-xs text-muted">{message.author_name}</span>}
        {message.attachments && message.attachments.length > 0 && (
          <ul className="m-0 flex list-none flex-wrap justify-end gap-2 p-0" aria-label={t('chat.attach')}>
            {message.attachments.map((file) => (
              <li key={file.id} className="max-w-full">
                {/* Mở tab mới: trình duyệt tự xem trước PDF / ảnh. Chỉ nhận http(s). */}
                <a
                  href={/^https?:\/\//i.test(file.url) ? file.url : undefined}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={`${t('chat.attach.open')}: ${file.filename}`}
                  className="chat-glass-button flex max-w-full items-center gap-2 rounded-2xl px-3 py-2 text-[13px] text-heading no-underline"
                >
                  <Icon name={file.content_type === 'application/pdf' ? 'doc' : 'image'} size={18} className="flex-none text-accent" />
                  <span className="min-w-0 max-w-[16rem] truncate font-normal">{file.filename}</span>
                  <span className="flex-none text-xs text-muted">{formatBytes(file.size_bytes)}</span>
                </a>
              </li>
            ))}
          </ul>
        )}
        {message.content && (
          <div className="whitespace-pre-wrap break-words rounded-[1.25rem] rounded-br-xl bg-bubble-user px-[18px] py-3 text-[15px] font-normal text-heading">
            {message.content}
          </div>
        )}
        <div className="relative flex items-center gap-0.5">
          {message.content && <CopyMessageButton content={message.content} />}
          {message.created_at && <MessageTimeButton iso={message.created_at} align="end" />}
        </div>
      </div>
    )
  }

  const seconds = message.pending ? null : message.first_token_seconds
  const activeKey = activeSource ? referenceKey(activeSource) : null
  const openInline = (article: number) => {
    const source = inlineSources.get(article)
    if (source) onOpenReference(source)
  }
  const activeInline = activeSource ? inlineSources.get(activeSource.article) : null
  return (
    <div className="chat-message relative flex w-full min-w-0 flex-col items-start">
      <div className="w-full min-w-0">
        <div className="break-words text-[15px] leading-[1.6] text-heading">
          <div className="[&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
            {message.content ? (
              <Markdown
                onReference={sources.length > 0 ? openInline : undefined}
                activeArticle={activeInline && referenceKey(activeInline) === activeKey ? activeInline.article : null}
              >
                {content}
              </Markdown>
            ) : message.pending ? (
              <ThinkingIndicator queuePosition={message.queuePosition} />
            ) : null}
          </div>
        </div>

        {!message.pending && sources.length > 0 && (
          <div className="mt-2 flex flex-col gap-1.5" aria-label={t('ref.label')}>
            <span className="text-[13px] text-muted">{t('ref.label')}</span>
            <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
              {sources.map((source) => {
                const active = referenceKey(source) === activeKey
                return (
                  <li key={referenceKey(source)}>
                    <button
                      type="button"
                      onClick={() => onOpenReference(source)}
                      aria-pressed={active}
                      title={`${t('ref.open')}: ${t('ref.articlePrefix')} ${source.article}. ${source.title}`}
                      className="chat-glass-button flex min-h-9 w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-1.5 text-left font-sans text-[13px] font-normal text-accent"
                    >
                      <Icon name="doc" size={14} className="flex-none" />
                      <span className="min-w-0 flex-1 truncate">
                        <strong className="font-semibold">
                          {t('ref.articlePrefix')} {source.article}
                        </strong>
                        {`. ${source.title}`}
                      </span>
                      <span className="flex-none text-xs text-muted">{active ? t('ref.viewing') : t('ref.view')}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </div>
        )}

        {!message.pending && web.length > 0 && (
          <div className="mt-2 flex flex-col gap-1.5" aria-label={t('ref.webLabel')}>
            <span className="text-[13px] text-muted">{t('ref.webLabel')}</span>
            <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
              {web.map((source) => (
                <li key={source.url}>
                  <a
                    href={source.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={source.url}
                    className="chat-glass-button flex min-h-9 w-full items-center gap-2 rounded-xl px-3 py-1.5 text-left font-sans text-[13px] font-normal text-accent no-underline"
                  >
                    {source.n != null ? (
                      <span className="flex-none rounded bg-tint px-1.5 text-xs font-semibold text-accent">[{source.n}]</span>
                    ) : (
                      <Icon name="doc" size={14} className="flex-none" />
                    )}
                    <span className="min-w-0 flex-1 truncate">{source.title || source.url}</span>
                    <span className="flex-none text-xs text-muted">{new URL(source.url).hostname}</span>
                  </a>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="relative mt-1 flex flex-wrap items-center gap-0.5 text-[13px]">
          {message.pending && !message.content && <WaitingClock />}
          {seconds != null && (
            <span className="mr-1 inline-flex items-center gap-1.5 tabular-nums" title={t('chat.waited')}>
              <Icon name="clock" size={14} />
              <span className="sr-only">{t('chat.waited')}: </span>
              {formatSeconds(seconds)}
            </span>
          )}
          {!message.pending && onReport && (
            <MessageAction
              icon="flag"
              label={t('chat.reportAnswer')}
              hint={t('chat.reportAnswer')}
              onClick={() => onReport(message)}
            />
          )}
          {!message.pending && message.content && <CopyMessageButton content={message.content} />}
          {!message.pending && message.created_at && <MessageTimeButton iso={message.created_at} align="start" />}
        </div>
      </div>
    </div>
  )
}
