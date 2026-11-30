import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { attachLens, type LensOptions } from '../../hooks/useLiquidGlass'
import { useI18n } from '../../i18n'
import Icon from '../Icon'

const SHOW_AFTER_PX = 160
const LENS: LensOptions = { bend: 44, blur: 1.2, edge: 20 }

type Props = {
  scrollRef: RefObject<HTMLDivElement | null>
  /** Bật lại chế độ tự cuộn theo tin mới khi người dùng bấm nút */
  stickRef: RefObject<boolean>
  /** Đang trả lời: nhảy thẳng xuống cuối, vì cuộn mượt không đuổi kịp nội dung đang dài thêm */
  busy: boolean
}

/** Nút tròn nổi ngay trên ô nhập, chỉ hiện khi đã cuộn lên khỏi tin mới nhất. Đặt trong phần tử `relative`. */
export default function ScrollToLatest({ scrollRef, stickRef, busy }: Props) {
  const { t } = useI18n()
  const [visible, setVisible] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  const lensId = `lens${useId().replace(/[^\w-]/g, '')}`

  useLayoutEffect(() => (button.current ? attachLens(button.current, lensId, LENS) : undefined), [lensId])

  useEffect(() => {
    const log = scrollRef.current
    if (!log) return
    const update = () => setVisible(log.scrollHeight - log.scrollTop - log.clientHeight > SHOW_AFTER_PX)
    log.addEventListener('scroll', update, { passive: true })
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(update)
    observer?.observe(log)
    return () => {
      log.removeEventListener('scroll', update)
      observer?.disconnect()
    }
  }, [scrollRef])

  const scrollDown = () => {
    const log = scrollRef.current
    if (!log) return
    stickRef.current = true
    const instant = busy || window.matchMedia('(prefers-reduced-motion: reduce)').matches
    log.scrollTo({ top: log.scrollHeight, behavior: instant ? 'auto' : 'smooth' })
  }

  return (
    <button
      ref={button}
      type="button"
      onClick={scrollDown}
      inert={!visible}
      aria-label={t('chat.scrollToLatest')}
      title={t('chat.scrollToLatest')}
      className="chat-scroll-latest glass-btn"
    >
      <Icon name="arrow" size={18} strokeWidth={2} className="rotate-90" />
    </button>
  )
}
