import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ChangeEvent, type KeyboardEvent, type ReactNode } from 'react'
import useLiquidGlass from '../../hooks/useLiquidGlass'
import { useI18n } from '../../i18n'
import type { UserFile } from '../../lib/files'
import { fillTemplate, formatBytes } from '../../lib/format'
import Icon from '../Icon'

/** Tệp đang chuẩn bị đính kèm: tải lên ngay khi chọn, gửi cùng tin nhắn. */
export type PendingFile = {
  key: string
  name: string
  size: number
  kind: 'pdf' | 'image'
  status: 'uploading' | 'ready' | 'error'
  /** Tệp đã lưu trên server (khi status = ready) */
  file?: UserFile
  error?: string
}

const PDF_TYPE = 'application/pdf'
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp']
export const ATTACH_ACCEPT_TYPES = [PDF_TYPE, ...IMAGE_TYPES]
export const MAX_ATTACHMENTS = 3

type Props = {
  value: string
  onChange: (value: string) => void
  onSend: () => void
  onStop: () => void
  busy: boolean
  /** Có giá trị = không cho gửi (ví dụ chỉ có quyền xem): hiện câu giải thích thay cho ô nhập */
  disabledReason?: string
  /** Ẩn menu đính kèm ở các cuộc trò chuyện không hỗ trợ tải tệp lên. */
  attachments?: PendingFile[]
  onAddFiles?: (files: File[]) => void
  onRemoveAttachment?: (key: string) => void
  maxUploadBytes?: number
  /** Nút nổi phía trên ô nhập (xuống tin mới nhất) */
  floating?: ReactNode
}

const MAX_LENGTH = 4000

export default function Composer({
  value,
  onChange,
  onSend,
  onStop,
  busy,
  disabledReason,
  attachments = [],
  onAddFiles,
  onRemoveAttachment,
  maxUploadBytes = 5 * 1024 * 1024,
  floating,
}: Props) {
  const { t } = useI18n()
  const layout = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const imageInput = useRef<HTMLInputElement>(null)
  const attachGroup = useRef<HTMLDivElement>(null)
  const attachButton = useRef<HTMLButtonElement>(null)
  const sendGroup = useRef<HTMLDivElement>(null)
  const attachMenuId = useId()
  const lens = useRef<HTMLSpanElement>(null)
  const lensId = `lens${useId().replace(/[^\w-]/g, '')}`
  useLiquidGlass(lens, lensId, !disabledReason)
  const [attachOpen, setAttachOpen] = useState(false)
  const hasAttachments = !!onAddFiles
  const canAttach = hasAttachments && !busy && attachments.length < MAX_ATTACHMENTS
  const showAttachMenu = canAttach && !disabledReason && attachOpen
  const uploading = attachments.some((a) => a.status === 'uploading')
  const hasReadyFile = attachments.some((a) => a.status === 'ready')

  const fitDraft = useCallback((focused = document.activeElement === input.current) => {
    const row = layout.current
    const el = input.current
    if (!row || !el || !sendGroup.current) return

    el.style.height = 'auto'
    const editing = focused && window.matchMedia('(pointer: coarse)').matches
    row.toggleAttribute('data-editing', editing)
    let expanded = editing || el.value.includes('\n')
    if (el.value && !expanded) {
      // Measure at the width between the buttons so both layouts use the same wrapping threshold.
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0
      const attachWidth = attachGroup.current ? attachGroup.current.offsetWidth + gap : 0
      const compactWidth = row.clientWidth - attachWidth - sendGroup.current.offsetWidth - gap
      el.style.width = `${Math.max(1, compactWidth)}px`
      el.style.overflowY = 'hidden'
      expanded = el.scrollHeight > el.clientHeight
      el.style.removeProperty('width')
      el.style.removeProperty('overflow-y')
    }
    row.toggleAttribute('data-expanded', expanded)
    if (expanded) el.style.height = `${el.scrollHeight}px`
  }, [])

  useLayoutEffect(fitDraft, [fitDraft, value, disabledReason, hasAttachments])

  useLayoutEffect(() => {
    const row = layout.current
    if (!row || typeof ResizeObserver === 'undefined') return
    let width = row.clientWidth
    const observer = new ResizeObserver(() => {
      if (row.clientWidth === width) return
      width = row.clientWidth
      fitDraft()
    })
    observer.observe(row)
    void document.fonts?.ready.then(() => fitDraft())
    return () => observer.disconnect()
  }, [disabledReason, fitDraft])

  useEffect(() => {
    if (!showAttachMenu) return
    const dismiss = (e: PointerEvent) => {
      if (e.target instanceof Node && !attachGroup.current?.contains(e.target)) setAttachOpen(false)
    }
    const escape = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      setAttachOpen(false)
      if (attachGroup.current?.contains(document.activeElement)) attachButton.current?.focus({ preventScroll: true })
    }
    document.addEventListener('pointerdown', dismiss)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown', dismiss)
      document.removeEventListener('keydown', escape)
    }
  }, [showAttachMenu])

  useEffect(() => {
    if (disabledReason) return
    const focusOnEnter = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Enter' || event.defaultPrevented || event.isComposing || event.repeat) return
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
      if (event.target !== document.body && event.target !== document.documentElement) return
      if (window.matchMedia('(pointer: coarse)').matches || document.querySelector('dialog[open]')) return

      const field = input.current
      if (!field) return
      event.preventDefault()
      field.focus({ preventScroll: true })
      field.setSelectionRange(field.value.length, field.value.length)
    }
    document.addEventListener('keydown', focusOnEnter)
    return () => document.removeEventListener('keydown', focusOnEnter)
  }, [disabledReason])

  const canSend = !busy && !uploading && (value.trim().length > 0 || hasReadyFile)
  const send = () => {
    if (!canSend) return
    if (window.matchMedia('(pointer: coarse)').matches) input.current?.blur()
    setAttachOpen(false)
    onSend()
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Bàn phím cảm ứng dùng Return để xuống hàng. Desktop vẫn dùng Enter để gửi.
    if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || window.matchMedia('(pointer: coarse)').matches) return
    e.preventDefault()
    if (!e.repeat) send()
  }

  const handleFiles = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.currentTarget.files ?? [])
    e.currentTarget.value = '' // cho phép chọn lại đúng tệp vừa bỏ
    if (files.length > 0) onAddFiles?.(files)
  }

  if (disabledReason) {
    return (
      <div className="relative z-10 flex justify-center px-4 pb-6 pt-2 sm:px-8">
        {floating}
        <p role="status" className="m-0 w-full max-w-[860px] rounded-2xl border border-line bg-tint px-5 py-3.5 text-center text-sm text-heading">
          {disabledReason}
        </p>
      </div>
    )
  }

  return (
    <div className="chat-composer-dock relative z-10 flex min-w-0 shrink-0 flex-col items-center gap-2 px-3 pt-2 pb-3 sm:px-8">
      {floating}
      <div
        className="chat-composer-glass relative box-border flex w-full max-w-[860px] min-w-0 flex-col gap-1 p-2.5 sm:gap-1.5"
        onMouseDown={(e) => {
          if (!(e.target instanceof Element)) return
          // Keep the toolbar in place between pressing a button and its click on touch devices.
          if (layout.current?.hasAttribute('data-editing') && e.target.closest('button')) {
            e.preventDefault()
            return
          }
          // Bấm vào phần trống của khung (viền, khoảng đệm) thì đưa con trỏ vào ô nhập,
          // thay vì để trình duyệt đặt dấu nháy lạc ngoài ô nhập.
          if (!e.target.closest('textarea, button, a, input, li, [role="group"]')) {
            e.preventDefault()
            input.current?.focus()
          }
        }}
      >
        <span ref={lens} aria-hidden="true" className="chat-composer-lens" />
        {attachments.length > 0 && (
          <ul className="m-0 flex max-h-24 list-none flex-wrap gap-2 overflow-y-auto p-0" aria-label={t('chat.attach')}>
            {attachments.map((a) => (
              <li
                key={a.key}
                className={`flex min-w-0 max-w-full items-center gap-2 rounded-xl border py-1 pr-1 pl-2.5 text-[13px] ${
                  a.status === 'error' ? 'border-[#E7B4B6] bg-[#FDF3F3] text-[#8A1216] dark:border-[#7A2A2E] dark:bg-[#2A1416] dark:text-[#FFB4B7]' : 'border-line bg-tint text-heading'
                }`}
              >
                <Icon name={a.kind === 'pdf' ? 'doc' : 'image'} size={16} className="flex-none" />
                <div className="min-w-0 max-w-[13rem] leading-snug">
                  <span className="block truncate" title={a.name}>{a.name}</span>
                  <span className="block text-xs [overflow-wrap:anywhere]">
                    {a.status === 'uploading' ? t('chat.attach.uploading') : a.status === 'error' ? a.error : formatBytes(a.size)}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => onRemoveAttachment?.(a.key)}
                  aria-label={`${t('chat.attach.remove')}: ${a.name}`}
                  title={t('chat.attach.remove')}
                  className="chat-glass-button inline-flex size-9 flex-none cursor-pointer items-center justify-center rounded-xl text-current"
                >
                  <Icon name="close" size={14} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div ref={layout} data-attachments={hasAttachments ? '' : undefined} className="chat-composer-layout grid min-w-0 items-center gap-x-2 gap-y-1">
          <label htmlFor="question" className="sr-only">{t('chat.questionLabel')}</label>
          <textarea
            ref={input}
            id="question"
            rows={1}
            value={value}
            maxLength={MAX_LENGTH}
            placeholder={t('chat.placeholder')}
            onChange={(e) => onChange(e.target.value)}
            onFocus={() => fitDraft(true)}
            onBlur={() => fitDraft(false)}
            onKeyDown={handleKeyDown}
            className="chat-composer-input block min-h-10 min-w-0 w-full resize-none overflow-y-auto border-0 bg-transparent px-2 py-2 font-sans text-base font-normal leading-6 text-heading outline-0 placeholder:text-muted"
          />
          {onAddFiles && (
            <div
              ref={attachGroup}
              className="chat-composer-attach flex"
              onBlur={(e) => {
                if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) setAttachOpen(false)
              }}
            >
              <button
                ref={attachButton}
                type="button"
                disabled={!canAttach}
                onClick={() => setAttachOpen((open) => !open)}
                aria-label={t('chat.attach')}
                aria-expanded={showAttachMenu}
                aria-controls={showAttachMenu ? attachMenuId : undefined}
                title={fillTemplate(t('chat.attachHint'), { max: formatBytes(maxUploadBytes), count: MAX_ATTACHMENTS })}
                className="glass-btn chat-composer-btn disabled:opacity-50"
              >
                <Icon name={showAttachMenu ? 'close' : 'plus'} size={22} />
              </button>
              {showAttachMenu && (
                <div id={attachMenuId} role="group" aria-label={t('chat.attach')} className="chat-glass-panel absolute bottom-full left-0 z-20 mb-2 grid w-52 max-w-full gap-1 rounded-2xl p-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      setAttachOpen(false)
                      fileInput.current?.click()
                    }}
                    className="chat-glass-button flex min-h-11 cursor-pointer items-center gap-3 rounded-xl px-3 text-left font-sans text-sm text-heading"
                  >
                    <Icon name="doc" size={18} className="flex-none text-accent" />
                    {t('chat.attach.file')}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setAttachOpen(false)
                      imageInput.current?.click()
                    }}
                    className="chat-glass-button flex min-h-11 cursor-pointer items-center gap-3 rounded-xl px-3 text-left font-sans text-sm text-heading"
                  >
                    <Icon name="image" size={18} className="flex-none text-accent" />
                    {t('chat.attach.photo')}
                  </button>
                </div>
              )}
              <input ref={fileInput} type="file" multiple accept={PDF_TYPE} className="hidden" onChange={handleFiles} />
              <input
                ref={imageInput} type="file" multiple accept={IMAGE_TYPES.join(',')} className="hidden" onChange={handleFiles}
              />
            </div>
          )}
          <div ref={sendGroup} className="chat-composer-send flex">
            {busy ? (
              <button
                type="button"
                onClick={() => {
                  setAttachOpen(false)
                  onStop()
                }}
                aria-label={t('chat.stop')}
                title={t('chat.stop')}
                className="glass-btn chat-composer-btn chat-send-glass"
              >
                <Icon name="stop" size={18} fill="currentColor" />
              </button>
            ) : (
              <button
                type="button"
                onClick={send}
                disabled={!canSend}
                aria-label={t('chat.send')}
                className="glass-btn chat-composer-btn chat-send-glass"
              >
                <Icon name="arrow" size={18} strokeWidth={2} />
              </button>
            )}
          </div>
        </div>
      </div>
      <p className="chat-composer-disclaimer m-0 max-w-[860px] text-center text-xs leading-normal">{t('chat.disclaimer')}</p>
    </div>
  )
}
