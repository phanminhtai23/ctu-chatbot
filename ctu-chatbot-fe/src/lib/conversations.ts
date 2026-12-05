import { apiFetch, apiStream } from './api'

/** Một Điều của quy định mà câu trả lời đã dựa vào (bấm để xem trong PDF). */
export type SourceRef = { article: number; title: string; document_url?: string | null }

export const referenceKey = (source: SourceRef) => `${source.document_url ?? ''}#${source.article}`

/** Một trang web mà câu trả lời (về chuyện ngoài quy chế) đã tra cứu. */
export type WebSourceRef = { title: string; url: string; n?: number | null }

/** Nguồn BE trả về: có `article` là Điều của quy chế, có `url` là trang web. */
export type AnySourceRef = {
  article?: number | null
  title: string
  url?: string | null
  document_url?: string | null
  n?: number | null
}

export const referenceSources = (sources: AnySourceRef[] = []): SourceRef[] =>
  sources.filter(
    (s): s is SourceRef =>
      typeof s.article === 'number' &&
      (!s.document_url ||
        /^\/api\/v1\/documents\/catalog\/[a-z][a-z0-9-]{1,39}\/[0-9]{14}-[0-9a-f]{6}\/source$/.test(s.document_url)),
  )

/** Chỉ nhận http(s): không để `javascript:` hay scheme lạ lọt vào href. */
export const webSources = (sources: AnySourceRef[] = []): WebSourceRef[] =>
  sources.filter((s): s is WebSourceRef => typeof s.url === 'string' && /^https?:\/\//i.test(s.url))

/** Tệp (PDF / ảnh) đính kèm một tin nhắn của người dùng; `url` mở được trong tab mới để xem lại. */
export type MessageAttachment = {
  id: string
  filename: string
  content_type: string
  size_bytes: number
  url: string
}

/**
 * Một bước suy luận của bot (BE: app/services/chat/trace.py). Stream về theo sự kiện `step`; cùng `id` thì thay bước cũ.
 * kind: analyze (phân tích câu hỏi) | knowledge (kiến thức bổ sung) | think (suy nghĩ) | tool (gọi công cụ) | answer (viết câu trả lời)
 */
export type TraceStep = {
  id: string
  kind: 'analyze' | 'knowledge' | 'think' | 'tool' | 'answer' | string
  label: string
  status: 'running' | 'done' | 'error' | string
  ms: number | null
  tool?: string
  args?: Record<string, unknown>
  result?: string | null
  summary?: string | null
  thought?: string
}

/** Thêm bước mới hoặc thay bước cùng `id` (bước đang chạy được cập nhật khi xong). */
export const upsertStep = (steps: TraceStep[] = [], step: TraceStep): TraceStep[] =>
  steps.some((s) => s.id === step.id) ? steps.map((s) => (s.id === step.id ? step : s)) : [...steps, step]

export type ChatMessage = {
  id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string | null
  /** Thời gian chờ chatbot trả lời (giây); chỉ tin của bot, tin cũ có thể không có */
  duration_seconds: number | null
  first_token_seconds?: number | null
  /** Tham chiếu quy định; chỉ tin của bot, tin cũ có thể không có */
  sources?: AnySourceRef[]
  /** Câu trả lời có sẵn của câu hỏi gợi ý (trả ngay, không gọi LLM) */
  cached?: boolean
  /** Tin của người dùng do NGƯỜI KHÁC gửi trong cuộc trò chuyện được chia sẻ (tin của chủ thì không có) */
  author_name?: string | null
  /** Tệp đính kèm (chỉ tin của người dùng) */
  attachments?: MessageAttachment[]
  /** Nhật ký suy luận (chỉ tin của bot; tin cũ / câu trả lời có sẵn thì rỗng) */
  trace?: TraceStep[]
}

export type Conversation = {
  id: string
  title: string // rỗng nếu chưa có tin nhắn nào
  created_at: string
  updated_at: string
}

/** Quyền của người đang xem: chủ sở hữu, được chat tiếp, hoặc chỉ xem */
export type Access = 'owner' | 'chat' | 'view'

export type ConversationDetail = Conversation & {
  messages: ChatMessage[]
  access: Access
  owner_name: string
  /** Đang được chia sẻ cho ai đó: có thể có tin mới của người khác */
  shared: boolean
}

export const listConversations = (): Promise<Conversation[]> => apiFetch('/api/v1/conversations')

export const createConversation = (): Promise<Conversation> => apiFetch('/api/v1/conversations', { method: 'POST' })

export const getConversation = (id: string): Promise<ConversationDetail> => apiFetch(`/api/v1/conversations/${id}`)

export const renameConversation = (id: string, title: string): Promise<Conversation> =>
  apiFetch(`/api/v1/conversations/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) })

export const deleteConversation = (id: string): Promise<null> =>
  apiFetch(`/api/v1/conversations/${id}`, { method: 'DELETE' })

/** Lỗi trong lúc stream; `code` khớp với BE: LLM_RATE_LIMITED | SERVER_BUSY | LLM_NOT_CONFIGURED | LLM_ERROR | INTERNAL_ERROR | PROFANITY | STREAM_INTERRUPTED */
export class ChatStreamError extends Error {
  code: string
  retryAfter?: number

  constructor(code: string, retryAfter?: number) {
    super(code)
    this.name = 'ChatStreamError'
    this.code = code
    this.retryAfter = retryAfter
  }
}

export type StreamHandlers = {
  /** Server đang đông: lượt này xếp hàng, `position` = vị trí trong hàng (1 = kế tiếp) */
  onQueued?: (position: number) => void
  onStart: (userMessage: ChatMessage) => void
  onToken: (text: string) => void
  /** Một bước suy luận vừa bắt đầu hoặc vừa thay đổi */
  onStep?: (step: TraceStep) => void
  onDone: (result: { assistant_message: ChatMessage; conversation: Conversation | null }) => void
}

/** Đọc Server-Sent Events: mỗi khối cách nhau bằng dòng trống, có dòng `event:` và `data:` (JSON). */
function parseBlock(block: string): { event: string; data: unknown } | null {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
  }
  if (dataLines.length === 0) return null
  return { event, data: JSON.parse(dataLines.join('\n')) }
}

/**
 * Gửi tin nhắn và nhận câu trả lời theo từng đoạn.
 * Ném ChatStreamError nếu server báo lỗi hoặc stream đứt giữa chừng; ném ApiError (404/422/401...)
 * nếu bị từ chối trước khi stream bắt đầu; AbortError nếu `signal` bị huỷ.
 */
export const streamMessage = (
  conversationId: string,
  content: string,
  handlers: StreamHandlers,
  signal?: AbortSignal,
  attachmentIds: string[] = [],
) => streamTo(`/api/v1/conversations/${conversationId}/messages/stream`, content, handlers, signal, attachmentIds)

/** Như streamMessage nhưng gửi tới một đường dẫn stream bất kỳ (ví dụ chat tiếp qua liên kết chia sẻ). */
export async function streamTo(
  path: string,
  content: string,
  handlers: StreamHandlers,
  signal?: AbortSignal,
  attachmentIds: string[] = [],
): Promise<void> {
  const res = await apiStream(path, {
    method: 'POST',
    body: JSON.stringify({ content, attachment_ids: attachmentIds }),
    signal,
  })
  if (!res.body) throw new ChatStreamError('STREAM_INTERRUPTED')

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let finished = false

  const dispatch = (block: string) => {
    const parsed = parseBlock(block)
    if (!parsed) return
    const data = parsed.data as Record<string, unknown>
    if (parsed.event === 'queued') handlers.onQueued?.(Number(data.position))
    else if (parsed.event === 'start') handlers.onStart(data.user_message as ChatMessage)
    else if (parsed.event === 'token') handlers.onToken(data.text as string)
    else if (parsed.event === 'step') handlers.onStep?.(data.step as TraceStep)
    else if (parsed.event === 'done') {
      finished = true
      handlers.onDone(data as { assistant_message: ChatMessage; conversation: Conversation | null })
    } else if (parsed.event === 'error') {
      throw new ChatStreamError(String(data.code), typeof data.retry_after === 'number' ? data.retry_after : undefined)
    }
  }

  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let boundary: number
    while ((boundary = buffer.indexOf('\n\n')) !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      dispatch(block)
    }
  }
  if (buffer.trim()) dispatch(buffer)
  if (!finished) throw new ChatStreamError('STREAM_INTERRUPTED')
}
