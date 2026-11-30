import { useEffect, useState } from 'react'
import donateGif from '../assets/donate_fee.gif'
import { useI18n } from '../i18n'
import { donateQrUrl, getDonateInfo, type DonateInfo } from '../lib/donate'
import Icon from './Icon'

type Props = {
  /** Truyền vào = dùng luôn thông tin này (trang admin xem trước). Không truyền = tự hỏi server khi hiện ra. */
  info?: DonateInfo | null
  /** Lề ngoài; mặc định cách phần trên 1.5rem (dùng trong hộp thoại hồ sơ) */
  className?: string
  compact?: boolean
}

/** Lời kêu gọi ủng hộ + mã QR do admin tải lên + GIF. Chưa có QR (hoặc ảnh hỏng) thì không hiện gì. */
export default function DonateSection({ info: provided, className = 'mt-6', compact = false }: Props) {
  const { t } = useI18n()
  const [fetched, setFetched] = useState<DonateInfo | null>(null)
  // Nhớ phiên bản ảnh bị lỗi (thay vì true/false) để khi admin đổi ảnh mới thì tự thử lại, không cần effect đặt lại.
  const [brokenVersion, setBrokenVersion] = useState<string | null>(null)

  useEffect(() => {
    if (provided !== undefined) return
    let cancelled = false
    getDonateInfo()
      .then((result) => !cancelled && setFetched(result))
      .catch(() => {}) // không lấy được thì thôi, mục này chỉ là phần thêm
    return () => {
      cancelled = true
    }
  }, [provided])

  const info = provided !== undefined ? provided : fetched

  if (!info?.has_qr || (info.version !== null && info.version === brokenVersion)) return null

  return (
    <section aria-labelledby="donate-title" className={`${className} rounded-2xl border border-line bg-tint p-4 sm:p-5`}>
      <div className="mb-2 flex items-center gap-2 text-heading">
        <Icon name="heart" size={20} className="flex-none text-[#C2185B] dark:text-[#F48FB1]" />
        <h3 id="donate-title" className="m-0 text-base">
          {t('donate.title')}
        </h3>
      </div>
      <p className="mb-4 mt-0 text-sm">{t('donate.text')}</p>

      <div className="flex flex-col items-center gap-4">
        {/* GIF chỉ để trang trí nên không có chữ thay thế. */}
        <img src={donateGif} loading="lazy" alt="" className={`h-28 w-auto max-w-full rounded-2xl object-cover sm:h-36 ${compact ? 'hidden sm:block' : ''}`} />
        <figure className="m-0 flex w-full flex-col items-center gap-2">
          {/* Nền trắng cố định: mã QR nằm trên nền tối (dark mode) rất khó quét. */}
          <img
            src={donateQrUrl(info.version)}
            alt={t('donate.qrAlt')}
            onError={() => setBrokenVersion(info.version)}
            className={`aspect-square max-w-full rounded-[28px] border border-line bg-white object-contain p-3 shadow-sm sm:w-64 ${compact ? 'w-52' : 'w-48'}`}
          />
          <figcaption className="max-w-60 text-center text-xs">{t('donate.scan')}</figcaption>
        </figure>
      </div>

      <p className="mb-0 mt-3 text-center text-xs">{t('donate.thanks')}</p>
    </section>
  )
}
