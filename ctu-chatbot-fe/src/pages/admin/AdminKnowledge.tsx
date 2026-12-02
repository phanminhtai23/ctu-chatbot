import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import ConfirmDialog from '../../components/ConfirmDialog'
import Icon from '../../components/Icon'
import { useFormatDate } from '../../hooks/useFormatDate'
import { useI18n } from '../../i18n'
import type { TranslationKey } from '../../i18n/vi'
import {
  MAX_ANSWER,
  MAX_QUESTION,
  MAX_VARIANTS,
  createEntry,
  deleteEntry,
  embedOne,
  embedPending,
  exportKnowledge,
  knowledgeErrorCode,
  listKnowledge,
  syncKnowledge,
  testQuery,
  updateEntry,
  type KnowledgeEntry,
  type KnowledgeErrorCode,
  type KnowledgeList,
  type KnowledgeState,
  type KnowledgeTest,
} from '../../lib/adminKnowledge'
import { fillTemplate } from '../../lib/format'
import AdminLayout from './AdminLayout'

type Notice = { kind: 'ok' | 'error'; text: string }

const errorKeys: Record<KnowledgeErrorCode, TranslationKey> = {
  DUPLICATE_QUESTION: 'admin.kb.err.duplicate',
  EMBEDDING_UNAVAILABLE: 'admin.kb.err.embedding',
  KNOWLEDGE_UNAVAILABLE: 'admin.kb.err.unavailable',
  EMPTY_FIELD: 'admin.kb.err.empty',
  TOO_LONG: 'admin.kb.err.tooLong',
  KNOWLEDGE_EXPORT_UNAVAILABLE: 'admin.kb.err.export',
  KNOWLEDGE_SYNC_DISABLED: 'admin.kb.err.syncDisabled',
  KNOWLEDGE_SNAPSHOT_MISSING: 'admin.kb.snapshotMissing',
  KNOWLEDGE_SNAPSHOT_INVALID: 'admin.kb.err.snapshotInvalid',
  KNOWLEDGE_SYNC_CONFLICT: 'admin.kb.err.syncConflict',
  UNKNOWN: 'admin.kb.err.unknown',
}

const fieldClass =
  'box-border w-full rounded-lg border border-field bg-surface px-3.5 py-2.5 font-sans text-[15px] text-heading outline-accent'
const primaryButton =
  'inline-flex min-h-11 cursor-pointer items-center justify-center gap-2 rounded-lg border-0 bg-ctu-navy px-5 py-2.5 font-sans text-[15px] font-semibold text-white hover:bg-ctu-navy-dark disabled:cursor-not-allowed disabled:opacity-50'
const secondaryButton =
  'inline-flex min-h-11 cursor-pointer items-center justify-center gap-2 rounded-lg border border-field bg-transparent px-5 py-2.5 font-sans text-[15px] font-normal text-heading hover:bg-tint disabled:cursor-not-allowed disabled:opacity-50'
const smallButton =
  'inline-flex min-h-9 cursor-pointer items-center gap-1.5 rounded-md border border-line bg-surface px-3 font-sans text-[13px] text-heading hover:bg-tint disabled:cursor-not-allowed disabled:opacity-50'

const questionKey = (text: string) => text.trim().replace(/\s+/g, ' ').toLowerCase().replace(/[ ?!.]+$/, '')

/** Một ô nhập câu hỏi; `id` cố định để thêm/bớt ô không làm mất chỗ đang gõ. */
type QuestionBox = { id: number; text: string }
let nextBoxId = 1
const box = (text = ''): QuestionBox => ({ id: nextBoxId++, text })

function StatusBadge({ state }: { state: KnowledgeState }) {
  const { t } = useI18n()
  const tone =
    state === 'embedded'
      ? 'bg-[#E3F4EA] text-[#14602F] dark:bg-[#12301F] dark:text-[#8AD9A8]'
      : 'bg-[#FFF2D6] text-[#7A5200] dark:bg-[#3A2D0E] dark:text-[#F5D28A]'
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${tone}`}>
      {t(state === 'embedded' ? 'admin.kb.state.embedded' : 'admin.kb.state.pending')}
    </span>
  )
}

export default function AdminKnowledge() {
  const { t } = useI18n()
  const formatDate = useFormatDate()
  const formRef = useRef<HTMLFormElement>(null)

  const [data, setData] = useState<KnowledgeList | null>(null)
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [query, setQuery] = useState('')
  const [state, setState] = useState<'all' | KnowledgeState>('all')
  const [notice, setNotice] = useState<Notice | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const [editingId, setEditingId] = useState<string | null>(null)
  const [boxes, setBoxes] = useState<QuestionBox[]>(() => [box()])
  const focusBox = useRef<number | null>(null) // ô vừa thêm: đưa con trỏ vào sau khi vẽ xong
  const [answer, setAnswer] = useState('')

  const [deleteTarget, setDeleteTarget] = useState<KnowledgeEntry | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [confirmAll, setConfirmAll] = useState(false)

  const [testText, setTestText] = useState('')
  const [testResult, setTestResult] = useState<KnowledgeTest | null>(null)
  const [testing, setTesting] = useState(false)

  const load = useCallback(async () => {
    try {
      setData(await listKnowledge(query, state))
      setLoadState('ready')
    } catch {
      setLoadState('error')
    }
  }, [query, state])

  useEffect(() => {
    const id = setTimeout(load, query ? 250 : 0) // gõ tìm kiếm thì chờ một chút rồi mới hỏi server
    return () => clearTimeout(id)
  }, [load, query])

  const stats = data?.stats
  const snapshot = data?.snapshot
  const mismatch = stats && stats.vector_count !== null && stats.vector_count < stats.expected_vectors

  const fail = (err: unknown) => setNotice({ kind: 'error', text: t(errorKeys[knowledgeErrorCode(err)]) })

  const resetForm = () => {
    setEditingId(null)
    setBoxes([box()])
    setAnswer('')
  }

  const [main, ...others] = boxes
  const filled = boxes.filter((b) => b.text.trim())
  const duplicates = new Set(
    filled.filter((b, i) => filled.findIndex((other) => questionKey(other.text) === questionKey(b.text)) < i).map((b) => b.id),
  )
  const canAddBox = others.length < MAX_VARIANTS

  const addBox = () => {
    if (!canAddBox) return
    const added = box()
    focusBox.current = added.id
    setBoxes((list) => [...list, added])
  }
  useEffect(() => {
    if (focusBox.current === null) return
    const el = document.getElementById(`kb-question-${focusBox.current}`)
    focusBox.current = null
    el?.focus({ preventScroll: true })
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, [boxes])

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy('save')
    setNotice(null)
    try {
      const variants = others.map((b) => b.text.trim()).filter(Boolean)
      if (editingId) await updateEntry(editingId, main.text.trim(), answer.trim(), variants)
      else await createEntry(main.text.trim(), answer.trim(), variants)
      setNotice({ kind: 'ok', text: t(editingId ? 'admin.kb.savedEdit' : 'admin.kb.savedNew') })
      resetForm()
      await load()
    } catch (err) {
      fail(err)
    } finally {
      setBusy(null)
    }
  }

  const startEdit = (entry: KnowledgeEntry, addVariant = false) => {
    setEditingId(entry.id)
    const list = [entry.question, ...entry.variants].map((text) => box(text))
    if (addVariant && entry.variants.length < MAX_VARIANTS) {
      const added = box()
      focusBox.current = added.id
      list.push(added)
    }
    setBoxes(list)
    setAnswer(entry.answer)
    setNotice(null)
    if (!addVariant) formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  const runAction = async (mode: string, action: () => Promise<string>) => {
    setBusy(mode)
    setNotice(null)
    try {
      setNotice({ kind: 'ok', text: await action() })
    } catch (err) {
      fail(err)
    } finally {
      await load()
      setBusy(null)
    }
  }

  const runEmbed = (mode: string, action: () => Promise<{ embedded: number }>) =>
    runAction(mode, async () => fillTemplate(t('admin.kb.embedded'), { n: (await action()).embedded }))

  const runExport = () =>
    runAction('export', async () => fillTemplate(t('admin.kb.exported'), { n: (await exportKnowledge()).count }))

  const runSync = () =>
    runAction('sync', async () => fillTemplate(t('admin.kb.synced'), await syncKnowledge()))

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await deleteEntry(deleteTarget.id)
      if (editingId === deleteTarget.id) resetForm()
      setDeleteTarget(null)
      setDeleteError(null)
      await load()
    } catch (err) {
      setDeleteError(t(errorKeys[knowledgeErrorCode(err)]))
    }
  }

  const handleTest = async (e: FormEvent) => {
    e.preventDefault()
    if (!testText.trim()) return
    setTesting(true)
    setNotice(null)
    try {
      setTestResult(await testQuery(testText.trim()))
    } catch (err) {
      setTestResult(null)
      fail(err)
    } finally {
      setTesting(false)
    }
  }

  const statCards = useMemo(
    () =>
      [
        ['admin.kb.stat.total', stats?.total ?? 0],
        ['admin.kb.stat.embedded', stats?.embedded ?? 0],
        ['admin.kb.stat.pending', stats?.pending ?? 0],
      ] as const,
    [stats],
  )

  return (
    <AdminLayout title={t('admin.kb.title')} subtitle={t('admin.kb.subtitle')}>
      <dl className="mb-5 mt-0 grid max-w-xl grid-cols-3 gap-3">
        {statCards.map(([label, value]) => (
          <div key={label} className="rounded-xl border border-line bg-tint px-4 py-3">
            <dt className="text-xs">{t(label)}</dt>
            <dd className="m-0 mt-1 text-2xl font-semibold text-heading">{value}</dd>
          </div>
        ))}
      </dl>

      {mismatch && (
        <div role="alert" className="mb-5 flex flex-wrap items-center gap-3 rounded-lg border border-[#E7C98A] bg-[#FFF8E8] px-4 py-3 text-sm text-[#6B4A00] dark:border-[#6B5320] dark:bg-[#2A2210] dark:text-[#F5D28A]">
          <Icon name="warn" className="flex-none" />
          <span className="flex-1">{fillTemplate(t('admin.kb.mismatch'), { vectors: stats?.vector_count ?? 0, expected: stats?.expected_vectors ?? 0 })}</span>
        </div>
      )}

      <form
        ref={formRef}
        onSubmit={handleSubmit}
        className="mb-6 flex flex-col gap-4 rounded-2xl border border-line bg-surface p-5"
        aria-label={t(editingId ? 'admin.kb.formEdit' : 'admin.kb.formNew')}
      >
        <h2 className="m-0 text-lg">{t(editingId ? 'admin.kb.formEdit' : 'admin.kb.formNew')}</h2>
        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className="p-0 text-sm font-semibold text-heading">{t('admin.kb.questions')}</legend>
          <p className="mb-3 mt-0.5 text-sm">{t('admin.kb.questionsHint')}</p>
          <div className="flex flex-col gap-3">
            {boxes.map((item, index) => {
              const label = index === 0 ? t('admin.kb.mainQuestion') : fillTemplate(t('admin.kb.variantN'), { n: index })
              const duplicate = duplicates.has(item.id)
              return (
                <div key={item.id}>
                  <label htmlFor={`kb-question-${item.id}`} className="mb-1.5 block text-sm font-normal text-heading">{label}</label>
                  <div className="flex items-start gap-2">
                    <textarea
                      id={`kb-question-${item.id}`}
                      value={item.text}
                      onChange={(e) => {
                        const text = e.target.value
                        setBoxes((list) => list.map((b) => (b.id === item.id ? { ...b, text } : b)))
                      }}
                      maxLength={MAX_QUESTION}
                      rows={index === 0 ? 2 : 1}
                      required={index === 0}
                      aria-invalid={duplicate}
                      aria-describedby={duplicate ? `kb-duplicate-${item.id}` : undefined}
                      className={`${fieldClass} min-h-11 min-w-0 flex-1 resize-y aria-[invalid=true]:border-[#D64545]`}
                    />
                    {index > 0 && (
                      <button
                        type="button"
                        onClick={() => setBoxes((list) => list.filter((b) => b.id !== item.id))}
                        aria-label={`${t('admin.kb.removeVariant')} ${index}`}
                        title={t('admin.kb.removeVariant')}
                        className="inline-flex size-11 flex-none cursor-pointer items-center justify-center rounded-lg border border-line bg-transparent text-heading hover:bg-tint"
                      >
                        <Icon name="close" size={18} />
                      </button>
                    )}
                  </div>
                  <div className="mt-1 flex justify-between gap-3 text-xs">
                    <span id={`kb-duplicate-${item.id}`} role={duplicate ? 'alert' : undefined} className="text-[#8A1216] dark:text-[#FFB4B7]">
                      {duplicate ? t('admin.kb.duplicateInForm') : ''}
                    </span>
                    <span>{item.text.length}/{MAX_QUESTION}</span>
                  </div>
                </div>
              )
            })}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <button type="button" onClick={addBox} disabled={!canAddBox} className={secondaryButton}>
              <Icon name="plus" size={18} />
              {t('admin.kb.addVariant')}
            </button>
            {!canAddBox && <span className="text-sm">{fillTemplate(t('admin.kb.variantLimit'), { n: MAX_VARIANTS })}</span>}
          </div>
        </fieldset>
        <div>
          <label htmlFor="kb-answer" className="mb-1.5 block text-sm font-normal text-heading">{t('admin.kb.answer')}</label>
          <textarea id="kb-answer" value={answer} onChange={(e) => setAnswer(e.target.value)} maxLength={MAX_ANSWER} rows={5} required className={`${fieldClass} resize-y`} />
          <div className="mt-1 text-right text-xs">{answer.length}/{MAX_ANSWER}</div>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" disabled={busy !== null || !main.text.trim() || !answer.trim() || duplicates.size > 0} className={primaryButton}>
            <Icon name={editingId ? 'check' : 'plus'} size={18} />
            {t(busy === 'save' ? 'admin.kb.saving' : editingId ? 'admin.kb.saveEdit' : 'admin.kb.add')}
          </button>
          {editingId && (
            <button type="button" onClick={resetForm} className={secondaryButton}>
              {t('admin.kb.cancelEdit')}
            </button>
          )}
          <span className="text-sm">{t('admin.kb.pendingHint')}</span>
        </div>
      </form>

      {(snapshot?.can_export || snapshot?.sync_enabled) && (
        <section aria-labelledby="kb-sync-title" className="mb-5 rounded-2xl border border-line bg-surface p-5">
          <h2 id="kb-sync-title" className="mb-1 mt-0 text-lg">{t('admin.kb.syncTitle')}</h2>
          <p className="mb-3 mt-0 text-sm">
            {t(snapshot.can_export ? 'admin.kb.exportHint' : 'admin.kb.syncHint')}
          </p>
          <div className="flex flex-wrap items-center gap-3">
            {snapshot.can_export && (
              <button type="button" onClick={runExport} disabled={busy !== null} className={secondaryButton}>
                <Icon name="doc" size={18} />
                {t(busy === 'export' ? 'admin.kb.exporting' : 'admin.kb.export')}
              </button>
            )}
            {snapshot.sync_enabled && (
              <button
                type="button"
                onClick={runSync}
                disabled={busy !== null || !snapshot.available || stats?.vector_count == null}
                className={primaryButton}
              >
                <Icon name="swap" size={18} />
                {t(busy === 'sync' ? 'admin.kb.syncing' : 'admin.kb.sync')}
              </button>
            )}
            {snapshot.sync_enabled && !snapshot.available && <span className="text-sm">{t('admin.kb.snapshotMissing')}</span>}
            {snapshot.sync_enabled && snapshot.available && stats?.vector_count == null && (
              <span className="text-sm">{t('admin.kb.err.unavailable')}</span>
            )}
          </div>
        </section>
      )}

      {notice && (
        <p
          role={notice.kind === 'error' ? 'alert' : 'status'}
          className={`mb-5 mt-0 flex items-center gap-2 rounded-lg px-4 py-3 text-sm ${
            notice.kind === 'error'
              ? 'border border-[#E7B4B6] bg-[#FDF3F3] text-[#8A1216] dark:border-[#7A2A2E] dark:bg-[#2A1416] dark:text-[#FFB4B7]'
              : 'border border-[#B9DEC6] bg-[#EDF8F1] text-[#14602F] dark:border-[#25573A] dark:bg-[#12301F] dark:text-[#8AD9A8]'
          }`}
        >
          <Icon name={notice.kind === 'error' ? 'warn' : 'check'} size={18} className="flex-none" />
          {notice.text}
        </p>
      )}

      <section aria-labelledby="kb-test-title" className="mb-6 rounded-2xl border border-line bg-tint p-5">
        <h2 id="kb-test-title" className="mb-1 mt-0 text-lg">{t('admin.kb.testTitle')}</h2>
        <p className="mb-3 mt-0 text-sm">{t('admin.kb.testHint')}</p>
        <form onSubmit={handleTest} className="flex flex-wrap gap-3">
          <input
            type="text"
            value={testText}
            onChange={(e) => setTestText(e.target.value)}
            maxLength={MAX_QUESTION}
            placeholder={t('admin.kb.testPlaceholder')}
            aria-label={t('admin.kb.testTitle')}
            className={`${fieldClass} min-h-11 flex-1 basis-64`}
          />
          <button type="submit" disabled={testing || !testText.trim()} className={secondaryButton}>
            <Icon name="search" size={18} />
            {t(testing ? 'admin.kb.testing' : 'admin.kb.test')}
          </button>
        </form>
        {testResult && (
          <div className="mt-4">
            {testResult.hits.length === 0 ? (
              <p className="m-0 text-sm">{t('admin.kb.testEmpty')}</p>
            ) : (
              <ul className="m-0 flex list-none flex-col gap-2 p-0">
                {testResult.hits.map((hit) => (
                  <li key={hit.id} className="rounded-lg border border-line bg-surface px-4 py-3">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <strong className="tabular-nums text-heading">{hit.score.toFixed(3).replace('.', ',')}</strong>
                      <span
                        className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                          hit.used ? 'bg-[#E3F4EA] text-[#14602F] dark:bg-[#12301F] dark:text-[#8AD9A8]' : 'bg-tint text-muted'
                        }`}
                      >
                        {t(hit.used ? 'admin.kb.hitUsed' : 'admin.kb.hitUnused')}
                      </span>
                      {hit.score >= testResult.strong_score && <span className="text-xs font-semibold text-accent">{t('admin.kb.hitStrong')}</span>}
                    </div>
                    <div className="mt-1.5 text-sm font-semibold text-heading">{hit.question}</div>
                    <div className="mt-0.5 line-clamp-2 text-sm">{hit.answer}</div>
                  </li>
                ))}
              </ul>
            )}
            <p className="mb-0 mt-3 text-xs">
              {fillTemplate(t('admin.kb.thresholds'), {
                min: testResult.min_score.toFixed(2).replace('.', ','),
                strong: testResult.strong_score.toFixed(2).replace('.', ','),
              })}
            </p>
          </div>
        )}
      </section>

      <div className="mb-4 flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="kb-search" className="text-sm font-normal text-heading">{t('admin.kb.search')}</label>
          <input id="kb-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} className={`${fieldClass} min-h-11 w-64`} />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="kb-state" className="text-sm font-normal text-heading">{t('admin.kb.filterState')}</label>
          <select id="kb-state" value={state} onChange={(e) => setState(e.target.value as 'all' | KnowledgeState)} className={`${fieldClass} min-h-11 w-48`}>
            <option value="all">{t('admin.fb.all')}</option>
            <option value="pending">{t('admin.kb.state.pending')}</option>
            <option value="embedded">{t('admin.kb.state.embedded')}</option>
          </select>
        </div>
        <div className="ml-auto flex flex-wrap gap-3">
          <button
            type="button"
            disabled={busy !== null || !stats || stats.pending === 0}
            onClick={() => runEmbed('embed', () => embedPending(false))}
            className={primaryButton}
          >
            <Icon name="sparkles" size={18} />
            {busy === 'embed' ? t('admin.kb.embedding') : fillTemplate(t('admin.kb.embedPending'), { n: stats?.pending ?? 0 })}
          </button>
          <button type="button" disabled={busy !== null || !stats || stats.total === 0} onClick={() => setConfirmAll(true)} className={secondaryButton}>
            {busy === 'embedAll' ? t('admin.kb.embedding') : t('admin.kb.embedAll')}
          </button>
        </div>
      </div>

      {loadState === 'loading' && <p role="status">{t('admin.fb.loading')}</p>}
      {loadState === 'error' && (
        <div role="alert" className="flex flex-wrap items-center gap-4 rounded-lg border border-[#E7B4B6] bg-[#FDF3F3] px-4 py-3 text-sm text-[#8A1216] dark:border-[#7A2A2E] dark:bg-[#2A1416] dark:text-[#FFB4B7]">
          <Icon name="warn" className="flex-none" />
          <span className="flex-1">{t('admin.kb.loadError')}</span>
          <button type="button" onClick={load} className="min-h-11 cursor-pointer rounded-lg border border-current bg-transparent px-5 py-2 font-sans text-sm font-semibold text-inherit">
            {t('admin.fb.retry')}
          </button>
        </div>
      )}
      {loadState === 'ready' && data?.items.length === 0 && <p>{t(query || state !== 'all' ? 'admin.kb.noMatch' : 'admin.kb.empty')}</p>}

      <ul className="m-0 flex list-none flex-col gap-3 p-0">
        {data?.items.map((entry) => (
          <li key={entry.id} className={`rounded-xl border bg-surface px-5 py-4 ${editingId === entry.id ? 'border-accent' : 'border-line'}`}>
            <div className="flex flex-wrap items-center gap-3">
              <StatusBadge state={entry.status} />
              {entry.variants.length > 0 && (
                <span className="rounded-full bg-tint px-2.5 py-0.5 text-xs font-semibold text-accent">
                  {fillTemplate(t('admin.kb.variantCount'), { n: entry.variants.length + 1 })}
                </span>
              )}
              <span className="text-xs">
                {entry.embedded_at ? `${t('admin.kb.embeddedAt')} ${formatDate(entry.embedded_at)}` : t('admin.kb.notEmbedded')}
              </span>
            </div>
            <p className="mb-1 mt-2.5 break-words text-[15px] font-semibold text-heading">{entry.question}</p>
            {entry.variants.length > 0 && (
              <ul aria-label={t('admin.kb.questions')} className="mb-2 mt-1 list-disc break-words pl-5 text-sm text-heading">
                {entry.variants.map((text) => (
                  <li key={text}>{text}</li>
                ))}
              </ul>
            )}
            <p className="m-0 whitespace-pre-wrap break-words text-[15px]">{entry.answer}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              {entry.status === 'pending' && (
                <button type="button" disabled={busy !== null} onClick={() => runEmbed(entry.id, () => embedOne(entry.id))} className={smallButton}>
                  <Icon name="sparkles" size={16} />
                  {busy === entry.id ? t('admin.kb.embedding') : t('admin.kb.embedOne')}
                </button>
              )}
              <button
                type="button"
                disabled={busy !== null || entry.variants.length >= MAX_VARIANTS}
                onClick={() => startEdit(entry, true)}
                className={smallButton}
              >
                <Icon name="plus" size={16} />
                {t('admin.kb.addVariant')}
              </button>
              <button type="button" disabled={busy !== null} onClick={() => startEdit(entry)} className={smallButton}>
                <Icon name="pencil" size={16} />
                {t('admin.kb.edit')}
              </button>
              <button type="button" disabled={busy !== null} onClick={() => { setDeleteError(null); setDeleteTarget(entry) }} className={smallButton}>
                <Icon name="trash" size={16} />
                {t('files.delete')}
              </button>
            </div>
          </li>
        ))}
      </ul>

      <ConfirmDialog
        open={deleteTarget !== null}
        title={t('admin.kb.deleteTitle')}
        message={deleteTarget ? `${t('admin.kb.deleteText')}\n\n“${deleteTarget.question}”` : ''}
        confirmLabel={t('files.delete')}
        error={deleteError}
        onConfirm={handleDelete}
        onCancel={() => {
          setDeleteTarget(null)
          setDeleteError(null)
        }}
      />
      <ConfirmDialog
        open={confirmAll}
        title={t('admin.kb.embedAllTitle')}
        message={t('admin.kb.embedAllText')}
        confirmLabel={t('admin.kb.embedAll')}
        onConfirm={async () => {
          setConfirmAll(false)
          await runEmbed('embedAll', () => embedPending(true))
        }}
        onCancel={() => setConfirmAll(false)}
      />
    </AdminLayout>
  )
}
