import { useAuth } from '../auth'
import { useI18n } from '../i18n'
import { useTheme } from '../theme'
import Icon from './Icon'

type Props = {
  /** on-navy: đặt trên nền navy (chữ trắng); default: đặt trên nền theo theme */
  tone?: 'on-navy' | 'default'
  compact?: boolean
  className?: string
}

export default function PrefToggles({ tone = 'default', compact = false, className = '' }: Props) {
  const { theme, toggleTheme } = useTheme()
  const { t } = useI18n()
  const { user, updateProfile } = useAuth()

  // Đã đăng nhập thì lưu lựa chọn vào tài khoản; lỗi mạng không chặn việc đổi giao diện tại chỗ.
  const handleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark'
    toggleTheme()
    if (user) updateProfile({ theme: next }).catch(() => {})
  }

  const frame =
    tone === 'on-navy' ? 'border-white/40 text-white hover:bg-white/10' : 'border-field text-accent hover:bg-tint'

  return (
    <button
      type="button"
      onClick={(e) => {
        if (e.detail > 0) e.currentTarget.blur() // bấm chuột/chạm thì không giữ viền focus; bàn phím (detail = 0) vẫn giữ
        handleTheme()
      }}
      aria-label={theme === 'dark' ? t('toggle.toLight') : t('toggle.toDark')}
      className={`inline-flex ${compact ? 'size-10' : 'size-10 sm:size-11'} cursor-pointer items-center justify-center rounded-lg border bg-transparent ${frame} ${className}`}
    >
      <Icon name={theme === 'dark' ? 'sun' : 'moon'} />
    </button>
  )
}
