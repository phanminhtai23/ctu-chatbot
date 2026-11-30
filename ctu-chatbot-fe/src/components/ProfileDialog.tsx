import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../auth'
import { useI18n } from '../i18n'
import type { TranslationKey } from '../i18n/vi'
import { getDonateInfo, type DonateInfo } from '../lib/donate'
import { listFiles, type FileListing } from '../lib/files'
import type { ThemeMode } from '../lib/me'
import { useTheme } from '../theme'
import AvatarEditor from './AvatarEditor'
import DateField from './DateField'
import DonateSection from './DonateSection'
import Icon, { type IconName } from './Icon'
import MyFiles from './MyFiles'
import SourcePicker from './SourcePicker'

const themeOptions: { value: ThemeMode; label: TranslationKey }[] = [
  { value: 'system', label: 'profile.theme.system' },
  { value: 'light', label: 'profile.theme.light' },
  { value: 'dark', label: 'profile.theme.dark' },
]

const FALLBACK_TIMEZONES = ['Asia/Ho_Chi_Minh', 'UTC']

function listTimezones(current: string): string[] {
  let zones: string[]
  try {
    zones = Intl.supportedValuesOf('timeZone')
  } catch {
    zones = FALLBACK_TIMEZONES
  }
  // Intl không liệt kê "UTC" và có thể thiếu giá trị đang lưu — luôn đảm bảo có mặt.
  return [...new Set([...FALLBACK_TIMEZONES, ...zones, current])].sort((a, b) => a.localeCompare(b))
}

type SaveState = 'idle' | 'saving' | 'saved' | 'error'

const fieldClass =
  'box-border min-h-11 min-w-0 w-full rounded-xl border border-field bg-surface px-3.5 py-2 font-sans text-base text-heading outline-accent sm:rounded-lg sm:text-[15px]'
const labelClass = 'mb-1.5 block text-sm font-normal text-heading'

/** Biểu mẫu chỉnh thông tin: chỉ được gắn khi hộp thoại mở nên mỗi lần mở đều bắt đầu từ dữ liệu mới nhất của tài khoản. */
function ProfileForm({ onClose, maxAvatarBytes }: { onClose: () => void; maxAvatarBytes: number }) {
  const { t } = useI18n()
  const { setMode } = useTheme()
  const { user, updateProfile, logout } = useAuth()
  const navigate = useNavigate()

  const [name, setName] = useState(user?.name ?? '')
  const [birthday, setBirthday] = useState(user?.birthday ?? '')
  const [birthdayValid, setBirthdayValid] = useState(true) // false = đang gõ dở / ngày không hợp lệ: chặn nút Lưu
  const [theme, setTheme] = useState<ThemeMode>(user?.theme ?? 'system')
  const [timezone, setTimezone] = useState(user?.timezone ?? 'Asia/Ho_Chi_Minh')
  const [saveState, setSaveState] = useState<SaveState>('idle')

  // Đồng hồ xem trước múi giờ, cập nhật mỗi 30 giây.
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 30_000)
    return () => clearInterval(id)
  }, [])

  const zones = useMemo(() => listTimezones(timezone), [timezone])
  const timePreview = useMemo(() => {
    try {
      return new Intl.DateTimeFormat('vi-VN', { dateStyle: 'medium', timeStyle: 'short', timeZone: timezone }).format(now)
    } catch {
      return ''
    }
  }, [now, timezone])

  if (!user) return null

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!birthdayValid) return
    setSaveState('saving')
    try {
      await updateProfile({ name: name.trim(), birthday: birthday || null, timezone, theme })
      setMode(theme) // áp ngay giao diện vừa lưu
      setSaveState('saved')
    } catch {
      setSaveState('error')
    }
  }

  const handleLogout = () => {
    onClose()
    logout()
    navigate('/login', { replace: true })
  }

  return (
    <form onSubmit={handleSubmit} onChange={() => saveState !== 'idle' && setSaveState('idle')} className="flex h-full min-h-0 min-w-0 flex-col">
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-4 sm:space-y-7 sm:p-6 lg:p-8">
        <section aria-labelledby="profile-info-title" className="min-w-0">
          <div className="mb-3 sm:mb-5">
            <h3 id="profile-info-title" className="m-0 text-lg">{t('profile.sectionInfo')}</h3>
            <p className="mb-0 mt-1 hidden text-sm sm:block">{t('profile.infoHint')}</p>
          </div>
          <div className="mb-4 rounded-2xl border border-line bg-tint/40 p-3 sm:mb-6 sm:rounded-xl sm:p-5 [&>div]:mb-0">
            <AvatarEditor maxBytes={maxAvatarBytes} />
          </div>
          <div className="grid min-w-0 gap-4 sm:gap-5 lg:grid-cols-2">
            <div className="min-w-0 lg:col-span-2">
              <label htmlFor="profile-email" className={labelClass}>
                {t('profile.email')}
              </label>
              <input id="profile-email" type="email" value={user.email} readOnly className={`${fieldClass} cursor-not-allowed bg-tint`} />
            </div>

            <div className="min-w-0">
              <label htmlFor="profile-name" className={labelClass}>
                {t('profile.name')}
              </label>
              <input
                id="profile-name"
                type="text"
                value={name}
                maxLength={100}
                autoComplete="name"
                onChange={(e) => setName(e.target.value)}
                className={fieldClass}
              />
            </div>

            <div className="min-w-0">
              <label htmlFor="profile-birthday" className={labelClass}>
                {t('profile.birthday')}
              </label>
              <DateField
                id="profile-birthday"
                value={birthday}
                min="1900-01-01"
                max={now.toISOString().slice(0, 10)}
                onChange={(iso, valid) => {
                  setBirthday(iso)
                  setBirthdayValid(valid)
                }}
                className="min-w-0"
              />
            </div>
          </div>
        </section>

        <section aria-labelledby="profile-prefs-title" className="min-w-0 border-t border-line pt-4 sm:pt-6">
          <h3 id="profile-prefs-title" className="mb-4 mt-0 text-lg">{t('profile.sectionPrefs')}</h3>
          <div className="grid min-w-0 gap-5">
            <fieldset className="m-0 min-w-0 border-0 p-0">
              <legend className={`${labelClass} p-0`}>{t('profile.theme')}</legend>
              <div className="grid grid-cols-3 gap-2">
                {themeOptions.map((o) => (
                  <label
                    key={o.value}
                    className={`flex min-h-11 min-w-0 cursor-pointer items-center justify-center gap-2.5 rounded-xl border px-1.5 py-2 text-center text-xs has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent sm:min-h-12 sm:justify-start sm:rounded-lg sm:px-3 sm:text-left sm:text-sm ${
                      theme === o.value ? 'border-accent bg-tint text-heading' : 'border-line'
                    }`}
                  >
                    <input
                      type="radio"
                      name="profile-theme"
                      value={o.value}
                      checked={theme === o.value}
                      onChange={() => setTheme(o.value)}
                      className="sr-only accent-[var(--accent)] sm:not-sr-only sm:size-4 sm:flex-none"
                    />
                    {t(o.label)}
                  </label>
                ))}
              </div>
            </fieldset>

            <div className="min-w-0">
              <label htmlFor="profile-timezone" className={labelClass}>
                {t('profile.timezone')}
              </label>
              <select id="profile-timezone" value={timezone} onChange={(e) => setTimezone(e.target.value)} className={fieldClass}>
                {zones.map((z) => (
                  <option key={z} value={z}>
                    {z}
                  </option>
                ))}
              </select>
              {timePreview && (
                <p className="mb-0 mt-2 text-sm">
                  {t('profile.timezoneNow')} <strong className="font-semibold text-heading">{timePreview}</strong>
                </p>
              )}
            </div>
          </div>
        </section>
      </div>

      <div className="profile-safe-bottom grid shrink-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-2 border-t border-line bg-surface px-4 pt-3 sm:flex sm:flex-wrap sm:gap-3 sm:px-6 sm:py-4 lg:px-8">
        <button
          type="submit"
          disabled={saveState === 'saving' || !birthdayValid}
          className="min-h-11 w-full cursor-pointer rounded-xl border-0 bg-ctu-navy px-3 py-2.5 font-sans text-sm font-semibold text-white hover:bg-ctu-navy-dark disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto sm:rounded-lg sm:px-6 sm:text-base"
        >
          {t(saveState === 'saving' ? 'profile.saving' : 'profile.save')}
        </button>
        <span role="status" aria-live="polite" className={`-order-1 col-span-2 text-sm sm:order-none ${saveState === 'idle' || saveState === 'saving' ? 'sr-only' : ''}`}>
          {saveState === 'saved' && (
            <span className="inline-flex items-center gap-1.5 text-[#14602F] dark:text-[#8AD9A8]">
              <Icon name="check" size={18} strokeWidth={2.2} />
              {t('profile.saved')}
            </span>
          )}
          {saveState === 'error' && <span className="text-[#8A1216] dark:text-[#FFB4B7]">{t('profile.saveError')}</span>}
        </span>
        <button
          type="button"
          onClick={handleLogout}
          className="inline-flex min-h-11 cursor-pointer items-center justify-center gap-1.5 rounded-xl border border-line bg-surface px-3 py-2 font-sans text-sm font-semibold text-[#8A1216] hover:bg-tint sm:ml-auto sm:gap-2 sm:rounded-lg sm:border-0 sm:bg-[#B3261E] sm:px-4 sm:text-white sm:hover:bg-[#8C1D18] dark:text-[#FFB4B7] sm:dark:bg-[#C93C3C] sm:dark:text-white sm:dark:hover:bg-[#A82F2F]"
        >
          <Icon name="logout" size={18} />
          {t('profile.logout')}
        </button>
      </div>
    </form>
  )
}

type TabId = 'settings' | 'sources' | 'storage' | 'donate'

const tabLabels: Record<TabId, TranslationKey> = {
  settings: 'profile.tab.settings',
  sources: 'profile.tab.sources',
  storage: 'profile.tab.storage',
  donate: 'profile.tab.donate',
}

const tabIcons: Record<TabId, IconName> = {
  settings: 'settings',
  sources: 'doc',
  storage: 'clip',
  donate: 'heart',
}

const tabHints: Record<TabId, TranslationKey> = {
  settings: 'profile.tab.settingsHint',
  sources: 'profile.tab.sourcesHint',
  storage: 'profile.tab.storageHint',
  donate: 'profile.tab.donateHint',
}

const VERTICAL_TABS_QUERY = '(min-width: 40rem)'

function Tabs({ tabs, active, onChange }: { tabs: TabId[]; active: TabId; onChange: (tab: TabId) => void }) {
  const { t } = useI18n()
  const [vertical, setVertical] = useState(() => window.matchMedia(VERTICAL_TABS_QUERY).matches)
  useEffect(() => {
    const layout = window.matchMedia(VERTICAL_TABS_QUERY)
    const update = (event: MediaQueryListEvent) => setVertical(event.matches)
    layout.addEventListener('change', update)
    return () => layout.removeEventListener('change', update)
  }, [])

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const index = tabs.indexOf(active)
    let next = index
    if (e.key === (vertical ? 'ArrowDown' : 'ArrowRight')) next = (index + 1) % tabs.length
    else if (e.key === (vertical ? 'ArrowUp' : 'ArrowLeft')) next = (index - 1 + tabs.length) % tabs.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = tabs.length - 1
    else return
    e.preventDefault()
    onChange(tabs[next])
    document.getElementById(`profile-tab-${tabs[next]}`)?.focus()
  }
  return (
    <div role="tablist" aria-label={t('profile.dialogTitle')} aria-orientation={vertical ? 'vertical' : 'horizontal'} onKeyDown={onKeyDown} className="grid auto-cols-fr grid-flow-col gap-1 sm:flex sm:flex-col sm:gap-1.5">
      {tabs.map((id) => {
        const selected = id === active
        return (
          <button
            key={id}
            type="button"
            role="tab"
            id={`profile-tab-${id}`}
            aria-selected={selected}
            aria-controls={`profile-panel-${id}`}
            aria-label={t(tabLabels[id])}
            title={t(tabLabels[id])}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(id)}
            className={`flex min-h-12 min-w-0 cursor-pointer flex-col items-center justify-center gap-1 rounded-xl border-0 px-1 py-2 text-center font-sans outline-offset-2 focus-visible:outline-2 focus-visible:outline-accent sm:flex-row sm:justify-start sm:gap-3 sm:px-3 sm:py-3 sm:text-left ${
              selected ? 'bg-bubble-user text-accent sm:bg-ctu-navy sm:text-white sm:shadow-sm' : 'bg-transparent text-muted hover:bg-surface hover:text-heading'
            }`}
          >
            <Icon name={tabIcons[id]} size={21} className={`size-4 flex-none sm:size-[21px] ${selected ? 'sm:text-ctu-gold-active' : ''}`} />
            <span className="min-w-0">
              <span className="block text-[11px] font-semibold leading-tight min-[360px]:text-xs sm:text-sm">{t(tabLabels[id])}</span>
              <span className={`mt-0.5 hidden text-xs font-light sm:block ${selected ? 'text-white/75' : 'text-muted'}`}>{t(tabHints[id])}</span>
            </span>
          </button>
        )
      })}
    </div>
  )
}

/** Các tab của hộp thoại. Mọi tab đều giữ nguyên khi chuyển qua lại (chỉ ẩn) để không mất chỗ đang nhập dở. Dung lượng đã dùng lấy từ server mỗi lần mở hộp thoại. */
function ProfileBody({ onClose, initialTab }: { onClose: () => void; initialTab: TabId }) {
  const { t } = useI18n()
  const [tab, setTab] = useState<TabId>(initialTab)
  const [listing, setListing] = useState<FileListing | null>(null)
  const [listingFailed, setListingFailed] = useState(false)
  const [donate, setDonate] = useState<DonateInfo | null>(null)
  const { user } = useAuth()

  const refresh = useCallback(() => {
    listFiles()
      .then((next) => {
        setListing(next)
        setListingFailed(false)
      })
      .catch(() => setListingFailed(true)) // không lấy được thì tab Dung lượng báo lỗi, phần chỉnh hồ sơ vẫn dùng được
  }, [])
  useEffect(() => {
    refresh()
  }, [refresh])
  // Đổi ảnh đại diện làm thay đổi dung lượng đã dùng: tải lại khi ảnh đổi.
  const avatar = user?.avatar_url
  useEffect(() => {
    if (avatar) refresh()
  }, [avatar, refresh])

  useEffect(() => {
    let cancelled = false
    getDonateInfo()
      .then((info) => !cancelled && setDonate(info))
      .catch(() => {}) // không lấy được thì ẩn tab Ủng hộ
    return () => {
      cancelled = true
    }
  }, [])

  // Chưa có mã QR thì không có gì để hiện: ẩn hẳn tab Ủng hộ.
  const tabs: TabId[] = donate?.has_qr ? ['settings', 'sources', 'storage', 'donate'] : ['settings', 'sources', 'storage']
  const active = tabs.includes(tab) ? tab : 'settings'

  return (
    <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
      <aside className="shrink-0 border-b border-line bg-tint/50 px-3 py-2 sm:flex sm:w-56 sm:flex-col sm:gap-5 sm:overflow-y-auto sm:border-r sm:border-b-0 sm:p-4 lg:w-60 lg:p-5">
        <Tabs tabs={tabs} active={active} onChange={setTab} />
        <div className="mt-auto hidden min-w-0 border-t border-line px-2 pt-4 sm:block">
          <p className="m-0 truncate text-sm font-semibold text-heading">{user?.name || user?.email}</p>
          <p className="mb-0 mt-1 truncate text-xs" title={user?.email}>{user?.email}</p>
        </div>
      </aside>
      <div className="min-h-0 min-w-0 flex-1">
        <div id="profile-panel-settings" role="tabpanel" aria-labelledby="profile-tab-settings" tabIndex={0} hidden={active !== 'settings'} className="h-full min-w-0 outline-offset-[-2px] outline-accent">
          <ProfileForm onClose={onClose} maxAvatarBytes={listing?.max_upload_bytes ?? 5 * 1024 * 1024} />
        </div>
        <div id="profile-panel-sources" role="tabpanel" aria-labelledby="profile-tab-sources" tabIndex={0} hidden={active !== 'sources'} className="profile-safe-bottom h-full overflow-y-auto overscroll-contain px-4 pt-4 outline-offset-[-2px] outline-accent sm:p-6 lg:p-8">
          <SourcePicker />
        </div>
        <div id="profile-panel-storage" role="tabpanel" aria-labelledby="profile-tab-storage" tabIndex={0} hidden={active !== 'storage'} className="profile-safe-bottom h-full overflow-y-auto overscroll-contain px-4 pt-4 outline-offset-[-2px] outline-accent sm:p-6 lg:p-8">
          {listing ? (
            <MyFiles listing={listing} onChange={setListing} className="mt-0" />
          ) : (
            <p role={listingFailed ? 'alert' : 'status'} className="m-0 text-sm">
              {t(listingFailed ? 'files.loadError' : 'files.loading')}
            </p>
          )}
        </div>
        {donate?.has_qr && (
          <div id="profile-panel-donate" role="tabpanel" aria-labelledby="profile-tab-donate" tabIndex={0} hidden={active !== 'donate'} className="profile-safe-bottom h-full overflow-y-auto overscroll-contain px-4 pt-4 outline-offset-[-2px] outline-accent sm:p-6 lg:p-8">
            <DonateSection info={donate} className="mt-0" compact />
          </div>
        )}
      </div>
    </div>
  )
}

type Props = { open: boolean; onClose: () => void; /** true = mở thẳng tab Dung lượng */ scrollToFiles?: boolean }

/** Hộp thoại cài đặt với nội dung cuộn riêng. */
export default function ProfileDialog({ open, onClose, scrollToFiles = false }: Props) {
  const { t } = useI18n()
  const dialogRef = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    else if (!open && dialog.open) dialog.close()
  }, [open])

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="profile-dialog-title"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === dialogRef.current) onClose() // bấm ra ngoài thì đóng
      }}
      className="profile-dialog m-auto h-[min(92dvh,860px)] max-h-[92dvh] w-[calc(100%-24px)] max-w-[1280px] overflow-hidden rounded-2xl border border-line bg-surface p-0 text-muted shadow-[0_24px_60px_rgba(0,0,0,.35)] backdrop:bg-black/50"
    >
      <div className="flex h-full min-h-0 flex-col">
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-line px-4 py-2 sm:px-6 sm:py-4 lg:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <span className="hidden size-11 shrink-0 items-center justify-center rounded-xl bg-tint text-accent sm:inline-flex"><Icon name="settings" size={23} /></span>
            <div className="min-w-0">
              <h2 id="profile-dialog-title" className="m-0 text-lg sm:text-xl">{t('profile.dialogTitle')}</h2>
              <p className="mb-0 mt-0.5 hidden text-sm sm:block">{t('profile.dialogHint')}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t('ref.close')}
            className="inline-flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-xl border-0 bg-tint text-heading hover:bg-bubble-user sm:rounded-lg sm:bg-transparent"
          >
            <Icon name="close" />
          </button>
        </div>
        {open && <ProfileBody onClose={onClose} initialTab={scrollToFiles ? 'storage' : 'settings'} />}
      </div>
    </dialog>
  )
}
