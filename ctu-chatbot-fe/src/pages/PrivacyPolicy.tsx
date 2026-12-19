import { useEffect, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import BrandLockup from '../components/BrandLockup'
import PrefToggles from '../components/PrefToggles'

/** Trang công khai /privacy-policy: chính sách bảo mật (Google OAuth yêu cầu khi xuất bản ứng dụng). */
export const CONTACT_EMAIL = 'kevinphan68.work@gmail.com'
const UPDATED = '19/12/2026'

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mt-8">
      <h2 id={id} className="m-0 text-xl">{title}</h2>
      <div className="mt-3 flex flex-col gap-3 leading-relaxed">{children}</div>
    </section>
  )
}

const list = 'm-0 flex list-disc flex-col gap-1.5 pl-6'
const mail = <a href={`mailto:${CONTACT_EMAIL}`} className="text-link hover:text-link-hover">{CONTACT_EMAIL}</a>

export default function PrivacyPolicy() {
  useEffect(() => {
    const previous = document.title
    document.title = 'Chính sách bảo mật · CTU Chatbot'
    return () => { document.title = previous }
  }, [])

  return (
    <div className="min-h-dvh bg-tint">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-4 px-5 py-3">
          <Link to="/" className="flex min-w-0 items-center text-heading no-underline" aria-label="Về trang chủ CTU Chatbot">
            <BrandLockup size={40} />
          </Link>
          <PrefToggles />
        </div>
      </header>

      <main className="mx-auto my-8 max-w-3xl rounded-xl border border-line bg-surface px-5 pb-12 pt-10 sm:px-10">
        <h1 className="m-0 text-3xl">Chính sách bảo mật</h1>
        <p className="mt-2 text-sm text-muted">Cập nhật lần cuối: {UPDATED}</p>

        <p className="mt-6 leading-relaxed">
          CTU Chatbot (<a href="https://ctu-chatbot.io.vn" className="text-link hover:text-link-hover">ctu-chatbot.io.vn</a>) là
          trợ lý giúp sinh viên Trường Đại học Cần Thơ tra cứu quy chế học vụ. Đây là dự án phi chính thức, không phải kênh
          thông tin chính thức của nhà trường. Trang này giải thích CTU Chatbot thu thập dữ liệu gì, dùng để làm gì và cách bạn
          yêu cầu xóa dữ liệu.
        </p>

        <Section id="google" title="1. Thông tin lấy từ tài khoản Google">
          <p className="m-0">
            Khi bạn đăng nhập bằng Google (Google OAuth), CTU Chatbot chỉ nhận <strong>tên</strong>, <strong>địa chỉ email</strong> và{' '}
            <strong>ảnh đại diện</strong> của bạn. Các thông tin này chỉ dùng để <strong>định danh tài khoản</strong>: tạo tài
            khoản, cho bạn đăng nhập lại và hiển thị tên, ảnh trong ứng dụng.
          </p>
          <p className="m-0">
            CTU Chatbot không đọc Gmail, Google Drive, danh bạ, lịch hay bất kỳ dữ liệu Google nào khác, và không nhận mật khẩu
            Google của bạn. Chỉ email có đuôi <code>ctu.edu.vn</code> mới đăng nhập được.
          </p>
        </Section>

        <Section id="usage" title="2. Dữ liệu phát sinh khi bạn dùng ứng dụng">
          <ul className={list}>
            <li>Các cuộc trò chuyện: câu hỏi bạn gửi và câu trả lời của chatbot, để bạn xem lại lịch sử.</li>
            <li>Tệp bạn tải lên (PDF, ảnh) và ảnh đại diện bạn tự đổi.</li>
            <li>Góp ý bạn gửi và các cài đặt như giao diện sáng/tối, ngôn ngữ, ngày sinh nếu bạn tự nhập.</li>
            <li>Thời điểm và số lượt hỏi, dùng để giới hạn tốc độ chống lạm dụng và thống kê tổng quát.</li>
          </ul>
        </Section>

        <Section id="share" title="3. Không bán, không chia sẻ dữ liệu cho bên thứ ba">
          <p className="m-0">
            CTU Chatbot <strong>không bán</strong> dữ liệu của bạn và <strong>không chia sẻ</strong> dữ liệu cho bên thứ ba vì
            mục đích quảng cáo hay thương mại. Ứng dụng không chạy quảng cáo.
          </p>
          <p className="m-0">Để vận hành, một số dịch vụ hạ tầng xử lý dữ liệu thay cho CTU Chatbot, chỉ trong phạm vi cần thiết:</p>
          <ul className={list}>
            <li>
              <strong>Google Gemini API</strong>: nhận nội dung câu hỏi và tệp đính kèm để tạo câu trả lời (không kèm tên hay
              email của bạn). Việc xử lý theo điều khoản của Google; vì vậy đừng gửi thông tin nhạy cảm như mật khẩu, số
              CCCD hay số tài khoản ngân hàng trong câu hỏi.
            </li>
            <li><strong>Cloudinary</strong>: lưu tệp và ảnh đại diện bạn tải lên.</li>
            <li><strong>Oracle Cloud</strong> và <strong>Cloudflare</strong>: máy chủ, cơ sở dữ liệu và đường truyền của trang web.</li>
            <li>
              <strong>DuckDuckGo</strong>: khi câu hỏi cần thông tin ngoài quy chế, chatbot gửi từ khóa tìm kiếm (không kèm
              thông tin tài khoản).
            </li>
          </ul>
          <p className="m-0">
            Cuộc trò chuyện chỉ hiện với người khác khi chính bạn chia sẻ nó; xóa cuộc trò chuyện thì liên kết chia sẻ cũng bị
            xóa theo. Quản trị viên của ứng dụng có thể xem dữ liệu để xử lý góp ý, lỗi hoặc hành vi lạm dụng.
          </p>
        </Section>

        <Section id="security" title="4. Lưu trữ và bảo mật">
          <p className="m-0">
            Dữ liệu được truyền qua HTTPS và lưu trên máy chủ có giới hạn quyền truy cập. Dữ liệu được giữ đến khi bạn tự xóa
            hoặc yêu cầu xóa tài khoản.
          </p>
        </Section>

        <Section id="delete" title="5. Cách yêu cầu xóa dữ liệu">
          <ul className={list}>
            <li>
              <strong>Tự xóa trong ứng dụng:</strong> bạn có thể xóa từng cuộc trò chuyện, tệp đã tải lên và ảnh đại diện bất cứ
              lúc nào.
            </li>
            <li>
              <strong>Xóa toàn bộ tài khoản:</strong> gửi email tới {mail} <strong>từ chính email bạn dùng để đăng nhập</strong>,
              tiêu đề “Yêu cầu xóa dữ liệu CTU Chatbot”. Tài khoản và toàn bộ dữ liệu liên quan (tên, email, ảnh đại diện, cuộc
              trò chuyện, tệp, góp ý) sẽ bị xóa trong vòng 30 ngày và bạn sẽ nhận được email xác nhận.
            </li>
            <li>
              <strong>Gỡ quyền Google:</strong> bạn có thể gỡ quyền truy cập của CTU Chatbot tại{' '}
              <a href="https://myaccount.google.com/permissions" target="_blank" rel="noopener noreferrer" className="text-link hover:text-link-hover">
                myaccount.google.com/permissions
              </a>
              . Việc này chặn đăng nhập mới nhưng không tự xóa dữ liệu đã lưu, nên hãy gửi email như trên nếu muốn xóa.
            </li>
          </ul>
        </Section>

        <Section id="changes" title="6. Thay đổi chính sách">
          <p className="m-0">
            Khi chính sách thay đổi, ngày “Cập nhật lần cuối” ở đầu trang sẽ được đổi. Nếu thay đổi quan trọng, ứng dụng sẽ
            thông báo cho người dùng.
          </p>
        </Section>

        <Section id="contact" title="7. Liên hệ">
          <p className="m-0">Mọi câu hỏi về quyền riêng tư, vui lòng gửi email tới {mail}.</p>
        </Section>

        <section aria-labelledby="en" lang="en" className="mt-10 rounded-xl border border-line bg-tint p-5">
          <h2 id="en" className="m-0 text-lg">Summary in English</h2>
          <p className="mb-0 mt-3 text-sm leading-relaxed">
            CTU Chatbot uses Google Sign-In only to receive your <strong>name, email address and profile picture</strong>, which
            are used solely to identify your account. We do not access any other Google data. We <strong>do not sell or share</strong>{' '}
            your data with third parties for advertising or commercial purposes; infrastructure providers (Google Gemini API,
            Cloudinary, Oracle Cloud, Cloudflare) process data only to run the service. To delete your account and all related
            data, email {mail} from the address you signed in with; we delete it within 30 days. You can also revoke access at
            myaccount.google.com/permissions.
          </p>
        </section>

        <p className="mt-10">
          <Link to="/" className="text-link hover:text-link-hover">← Về trang chủ</Link>
        </p>
      </main>
    </div>
  )
}
