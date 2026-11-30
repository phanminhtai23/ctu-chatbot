import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useI18n } from '../i18n'
import type { TranslationKey } from '../i18n/vi'
import { copyText } from '../lib/clipboard'
import {
  addPerson,
  chatUrl,
  deleteLink,
  getShares,
  putLink,
  removePerson,
  shareErrorCode,
  shareUrl,
  suggestPeople,
  updatePerson,
  type ShareState,
  type SharePermission,
  type Suggestion,
} from '../lib/shares'
import Icon from './Icon'

const errorKeys: Record<string, TranslationKey> = {
  INVALID_EMAIL: 'share.errInvalidEmail',
  CANNOT_SHARE_WITH_SELF: 'share.errSelf',
  EMAIL_NOT_ALLOWED: 'share.errNotAllowed',
}

const selectClass =
  'min-h-11 w-full min-w-0 cursor-pointer appearance-none rounded-xl border border-line bg-surface py-2 pr-8 pl-3 font-sans text-base text-heading outline-accent disabled:cursor-not-allowed disabled:opacity-60 sm:rounded-lg sm:text-sm'

function PermissionSelect({
  value,
  onChange,
  label,
  compact,
  disabled,
}: {
  value: SharePermission
  onChange: (value: SharePermission) => void
  label: string
  compact?: boolean
  disabled?: boolean
}) {
  const { t } = useI18n()
  return (
    <span className="relative block min-w-0">
      <select
        aria-label={label}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value as SharePermission)}
        className={`${selectClass} ${compact ? 'sm:min-h-9 sm:py-1 sm:pl-2' : ''}`}
      >
        <option value="view">{t('share.perm.view')}</option>
        <option value="chat">{t('share.perm.chat')}</option>
      </select>
      <span aria-hidden="true" className="pointer-events-none absolute top-1/2 right-3 size-2 -translate-y-2/3 rotate-45 border-r border-b border-current" />
    </span>
  )
}

function ShareLinkField({ value, label }: { value: string; label: string }) {
  const { t } = useI18n()
  const input = useRef<HTMLInputElement>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 2000)
    return () => window.clearTimeout(timer)
  }, [copied])

  const copy = async () => {
    try {
      await copyText(value)
      setCopied(true)
    } catch {
      input.current?.focus()
      input.current?.select()
    }
  }

  return (
    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-2">
      <input
        ref={input}
        readOnly
        value={value}
        aria-label={label}
        onFocus={(e) => e.currentTarget.select()}
        className="box-border min-h-11 min-w-0 rounded-xl border border-line bg-surface px-2.5 font-mono text-base text-heading sm:rounded-lg sm:px-3 sm:text-xs"
      />
      <button
        type="button"
        onClick={copy}
        className="chat-glass-button inline-flex min-h-11 min-w-[6.5rem] cursor-pointer items-center justify-center gap-1.5 rounded-xl px-2 font-sans text-xs font-semibold whitespace-nowrap text-accent sm:rounded-lg sm:px-3 sm:text-sm"
      >
        <Icon name={copied ? 'check' : 'copy'} size={16} className="shrink-0" />
        <span aria-live="polite">{copied ? t('share.copied') : t('share.copy')}</span>
      </button>
    </div>
  )
}

function Body({ conversationId }: { conversationId: string }) {
  const { t } = useI18n()
  const [state, setState] = useState<ShareState | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [email, setEmail] = useState('')
  const [permission, setPermission] = useState<SharePermission>('view')
  const [suggestions, setSuggestions] = useState<Suggestion[]>([])
  const [active, setActive] = useState(-1)
  const [inviting, setInviting] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [linkBusy, setLinkBusy] = useState(false)
  const [channel, setChannel] = useState<'email' | 'link' | null>(null)
  const scrollArea = useRef<HTMLDivElement>(null)
  const emailInput = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    setLoadError(false)
    try {
      const result = await getShares(conversationId)
      setState(result)
      setChannel((current) => current ?? (result.link ? 'link' : 'email'))
    } catch {
      setLoadError(true)
    }
  }, [conversationId])

  useEffect(() => {
    load()
  }, [load])

  // Gợi ý người dùng khi gõ email/tên (đợi 250ms sau lần gõ cuối).
  useEffect(() => {
    const q = email.trim()
    if (q.length < 2) {
      setSuggestions([])
      return
    }
    let cancelled = false
    const id = setTimeout(() => {
      suggestPeople(q)
        .then((items) => {
          if (cancelled) return
          const shared = new Set(state?.people.map((p) => p.email) ?? [])
          setSuggestions(items.filter((s) => !shared.has(s.email)))
          setActive(-1)
        })
        .catch(() => !cancelled && setSuggestions([]))
    }, 250)
    return () => {
      cancelled = true
      clearTimeout(id)
    }
  }, [email, state])

  const invite = async (address: string) => {
    const value = address.trim()
    if (!value || inviting) return
    setInviting(true)
    setError('')
    setNotice('')
    try {
      const person = await addPerson(conversationId, value, permission)
      setState((s) => (s ? { ...s, people: [...s.people.filter((p) => p.id !== person.id), person] } : s))
      setEmail('')
      setSuggestions([])
      setActive(-1)
      if (window.matchMedia('(pointer: coarse)').matches) emailInput.current?.blur()
      setNotice(`${t('share.invited')} ${person.email}`)
    } catch (err) {
      const key = errorKeys[shareErrorCode(err)]
      setError(key ? t(key) : t('share.errGeneric'))
    } finally {
      setInviting(false)
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown' && suggestions.length) {
      e.preventDefault()
      setActive((i) => (i + 1) % suggestions.length)
    } else if (e.key === 'ArrowUp' && suggestions.length) {
      e.preventDefault()
      setActive((i) => (i <= 0 ? suggestions.length - 1 : i - 1))
    } else if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
      e.preventDefault()
      invite(suggestions[active]?.email ?? email)
    } else if (e.key === 'Escape' && suggestions.length) {
      e.preventDefault()
      e.stopPropagation()
      setSuggestions([])
      setActive(-1)
    }
  }

  const changePerson = async (id: string, next: SharePermission) => {
    setError('')
    try {
      const updated = await updatePerson(conversationId, id, next)
      setState((s) => (s ? { ...s, people: s.people.map((p) => (p.id === id ? updated : p)) } : s))
    } catch {
      setError(t('share.errGeneric'))
    }
  }

  const remove = async (id: string) => {
    setError('')
    try {
      await removePerson(conversationId, id)
      setState((s) => (s ? { ...s, people: s.people.filter((p) => p.id !== id) } : s))
    } catch {
      setError(t('share.errGeneric'))
    }
  }

  const toggleLink = async (on: boolean) => {
    setLinkBusy(true)
    setError('')
    try {
      if (on) {
        const link = await putLink(conversationId, 'view')
        setState((s) => (s ? { ...s, link } : s))
      } else {
        await deleteLink(conversationId)
        setState((s) => (s ? { ...s, link: null } : s))
      }
    } catch {
      setError(t('share.errGeneric'))
    } finally {
      setLinkBusy(false)
    }
  }

  const changeLink = async (next: SharePermission, regenerate = false) => {
    setLinkBusy(true)
    setError('')
    try {
      const link = await putLink(conversationId, next, regenerate)
      setState((s) => (s ? { ...s, link } : s))
      if (regenerate) setNotice(t('share.regenerated'))
    } catch {
      setError(t('share.errGeneric'))
    } finally {
      setLinkBusy(false)
    }
  }

  const selectChannel = (next: 'email' | 'link') => {
    if (channel === next) return
    emailInput.current?.blur()
    setChannel(next)
    setError('')
    setNotice('')
    scrollArea.current?.scrollTo({ top: 0 })
  }

  if (loadError)
    return (
      <div role="alert" className="share-dialog-content flex items-center gap-3 px-4 pt-4 text-sm sm:px-6 sm:pb-6">
        {t('share.errLoad')}
        <button type="button" onClick={load} className="min-h-11 cursor-pointer rounded-lg border border-ctu-cyan bg-surface px-4 font-sans text-sm text-accent hover:bg-tint">
          {t('admin.doc.retry')}
        </button>
      </div>
    )
  if (!state) return <p role="status" className="share-dialog-content m-0 px-4 pt-4 text-sm sm:px-6 sm:pb-6">{t('admin.dash.loading')}</p>

  return (
    <div className="flex min-h-0 flex-col">
      <div role="group" aria-label={t('share.title')} className="grid shrink-0 grid-cols-2 gap-1.5 border-b border-line bg-tint/50 px-3 py-2 sm:hidden">
        {([
          ['email', 'share.inviteTitle', 'users'],
          ['link', 'share.linkTitle', 'share'],
        ] as const).map(([id, label, icon]) => (
          <button
            key={id}
            type="button"
            aria-pressed={channel === id}
            onClick={() => selectChannel(id)}
            className={`flex min-h-11 cursor-pointer items-center justify-center gap-1.5 rounded-xl border-0 px-1 font-sans text-[13px] font-semibold focus-visible:outline-2 focus-visible:outline-accent ${channel === id ? 'bg-bubble-user text-accent' : 'bg-transparent text-muted'}`}
          >
            <Icon name={icon} size={16} className="shrink-0" />
            {t(label)}
          </button>
        ))}
      </div>
      <div ref={scrollArea} className="share-dialog-content flex min-h-0 flex-col gap-4 overflow-y-auto overscroll-contain px-4 pt-4 sm:gap-6 sm:px-6 sm:pb-6">
        {error && <p role="alert" className="m-0 text-sm font-semibold text-[#9B1C1C] dark:text-[#F5A3A3]">{error}</p>}
        {notice && <p role="status" className="m-0 text-sm font-semibold text-[#14602F] dark:text-[#8AD9A8]">{notice}</p>}
        <div className={`flex-col gap-4 sm:gap-6 ${channel === 'link' ? 'hidden sm:flex' : 'flex'}`}>
          <section aria-labelledby="share-invite" className="rounded-2xl border border-line bg-tint/50 p-3 sm:rounded-none sm:border-0 sm:bg-transparent sm:p-0">
            <h3 id="share-invite" className="m-0 mb-2 text-base">{t('share.inviteTitle')}</h3>
            <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 sm:flex sm:flex-wrap">
              <div className="relative col-span-2 min-w-0 sm:min-w-[200px] sm:flex-1">
                <input
                  id="share-email"
                  ref={emailInput}
                  type="text"
                  inputMode="email"
                  autoComplete="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  role="combobox"
                  aria-expanded={suggestions.length > 0}
                  aria-controls="share-suggestions"
                  aria-label={t('share.emailLabel')}
                  aria-activedescendant={active >= 0 ? `share-sug-${active}` : undefined}
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value)
                    setError('')
                    setNotice('')
                  }}
                  onKeyDown={onKeyDown}
                  placeholder={t('share.emailPlaceholder')}
                  className="box-border min-h-11 w-full rounded-xl border border-line bg-surface px-3 py-2 font-sans text-base text-heading outline-accent sm:rounded-lg sm:text-[15px]"
                />
                {suggestions.length > 0 && (
                  <ul
                    id="share-suggestions"
                    role="listbox"
                    className="absolute left-0 right-0 top-full z-10 m-0 mt-1 max-h-44 list-none overflow-auto rounded-xl border border-line bg-surface p-1 shadow-[0_8px_24px_rgba(0,0,0,.18)] sm:max-h-56"
                  >
                    {suggestions.map((s, i) => (
                      <li
                        key={s.email}
                        id={`share-sug-${i}`}
                        role="option"
                        aria-selected={i === active}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => invite(s.email)}
                        className={`flex min-h-11 cursor-pointer flex-col justify-center rounded-lg px-2.5 py-2 text-sm ${i === active ? 'bg-tint' : 'hover:bg-tint'}`}
                      >
                        <span className="break-all text-heading">{s.name || s.email}</span>
                        {s.name && <span className="break-all text-xs text-muted">{s.email}</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              <PermissionSelect value={permission} onChange={setPermission} label={t('share.permLabel')} />
              <button
                type="button"
                onClick={() => invite(email)}
                disabled={inviting || !email.trim()}
                className="chat-glass-button chat-glass-primary min-h-11 min-w-[5rem] cursor-pointer rounded-xl px-4 font-sans text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50 sm:rounded-lg"
              >
                {t('share.invite')}
              </button>
            </div>
            <p className="m-0 mt-2 text-xs text-muted">{t('share.inviteHint')}</p>
          </section>

          <section aria-labelledby="share-people" className="rounded-2xl border border-line p-3 sm:rounded-none sm:border-0 sm:p-0">
            <h3 id="share-people" className="m-0 mb-2 text-base">{t('share.peopleTitle')}</h3>
            {state.people.length > 0 && (
              <div className="mb-3 rounded-xl bg-tint p-2.5 sm:p-3">
                <div className="mb-1.5 text-sm font-semibold text-heading">{t('share.inviteLink')}</div>
                <ShareLinkField value={chatUrl(conversationId)} label={t('share.inviteLink')} />
                <p className="m-0 mt-1.5 text-xs text-muted">{t('share.inviteLinkHint')}</p>
              </div>
            )}
            {state.people.length === 0 ? (
              <p className="m-0 text-sm">{t('share.peopleEmpty')}</p>
            ) : (
              <ul className="m-0 flex list-none flex-col gap-2 p-0">
                {state.people.map((p) => (
                  <li key={p.id} className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-2 rounded-xl border border-line px-2.5 py-2 sm:flex sm:flex-wrap sm:gap-3 sm:px-3">
                    <span className="flex size-9 flex-none items-center justify-center rounded-full bg-ctu-cyan text-sm font-semibold text-ctu-navy-dark">
                      {(p.name || p.email).charAt(0).toUpperCase()}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm text-heading">{p.name || p.email}</span>
                      <span className="block truncate text-xs text-muted">
                        {p.name ? p.email : ''}
                        {!p.registered && ` ${p.name ? '· ' : ''}${t('share.notRegistered')}`}
                      </span>
                    </span>
                    <div className="col-start-2 flex min-w-0 items-center gap-1.5">
                      <PermissionSelect compact value={p.permission} onChange={(v) => changePerson(p.id, v)} label={`${t('share.permLabel')}: ${p.email}`} />
                      <button
                        type="button"
                        onClick={() => remove(p.id)}
                        aria-label={`${t('share.remove')}: ${p.email}`}
                        title={t('share.remove')}
                        className="inline-flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent text-heading hover:bg-tint sm:size-9"
                      >
                        <Icon name="close" size={18} />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>

        <section aria-labelledby="share-link" className={`rounded-2xl border border-line bg-tint/50 p-3 sm:block sm:bg-transparent sm:p-4 ${channel === 'email' ? 'hidden' : ''}`}>
          <div className="flex items-start justify-between gap-3">
            <div>
              <h3 id="share-link" className="m-0 text-base">{t('share.linkTitle')}</h3>
              <p className="m-0 mt-1 text-xs text-muted">{t('share.linkHint')}</p>
            </div>
            <label className="inline-flex min-h-11 shrink-0 cursor-pointer items-center gap-2 text-sm text-heading">
              <input
                type="checkbox"
                role="switch"
                aria-label={t('share.linkTitle')}
                checked={state.link !== null}
                disabled={linkBusy}
                onChange={(e) => toggleLink(e.target.checked)}
                className="peer sr-only"
              />
              <span
                aria-hidden="true"
                className="relative h-6 w-11 rounded-full bg-field peer-checked:bg-ctu-navy peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent peer-disabled:opacity-60 after:absolute after:top-0.5 after:left-0.5 after:size-5 after:rounded-full after:bg-white after:shadow-sm peer-checked:after:translate-x-5"
              />
              <span className="hidden sm:inline">{state.link ? t('share.linkOn') : t('share.linkOff')}</span>
            </label>
          </div>
          {state.link && (
            <div className="mt-3 flex flex-col gap-3">
              <ShareLinkField key={state.link.token} value={shareUrl(state.link.token)} label={t('share.linkTitle')} />
              <div className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-2">
                <div className="flex min-w-0 flex-col gap-1">
                  <span className="text-xs text-heading sm:text-sm">{t('share.linkCan')}</span>
                  <PermissionSelect value={state.link.permission} onChange={(v) => changeLink(v)} label={t('share.permLabel')} disabled={linkBusy} />
                </div>
                <button
                  type="button"
                  onClick={() => changeLink(state.link!.permission, true)}
                  disabled={linkBusy}
                  className="chat-glass-button min-h-11 cursor-pointer rounded-xl px-2.5 font-sans text-xs font-semibold whitespace-nowrap text-accent disabled:cursor-not-allowed disabled:opacity-60 sm:px-3 sm:text-[13px]"
                >
                  {t('share.regenerate')}
                </button>
              </div>
              <p className="m-0 text-xs text-muted">
                {state.link.permission === 'chat' ? t('share.linkChatHint') : t('share.linkViewHint')}
              </p>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}

type Props = { open: boolean; conversationId: string | null; onClose: () => void }

/** Hộp thoại chia sẻ cuộc trò chuyện: mời theo email (có gợi ý), đặt quyền xem / chat tiếp, bật liên kết công khai. */
export default function ShareDialog({ open, conversationId, onClose }: Props) {
  const { t } = useI18n()
  const ref = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    else if (!open && dialog.open) dialog.close()
  }, [open])

  return (
    <dialog
      ref={ref}
      aria-labelledby="share-dialog-title"
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
      className="share-dialog m-auto max-h-[92dvh] w-[calc(100%-32px)] max-w-[580px] overflow-hidden rounded-2xl border border-line bg-surface p-0 text-muted shadow-[0_24px_60px_rgba(0,0,0,.35)] backdrop:bg-black/50"
    >
      <div className="flex max-h-[inherit] min-h-0 flex-col">
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line px-4 py-2 sm:gap-3 sm:px-6 sm:py-3">
          <h2 id="share-dialog-title" className="m-0 min-w-0 text-lg sm:text-xl">{t('share.title')}</h2>
          <button type="button" onClick={onClose} aria-label={t('ref.close')} className="chat-glass-button inline-flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-xl text-heading">
            <Icon name="close" />
          </button>
        </div>
        {open && conversationId && <Body key={conversationId} conversationId={conversationId} />}
      </div>
    </dialog>
  )
}
