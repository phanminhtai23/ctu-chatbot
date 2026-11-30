import { useCallback, type RefObject } from 'react'

export default function useChatViewport(scrollRef: RefObject<HTMLDivElement | null>, stickRef: RefObject<boolean>) {
  return useCallback((shell: HTMLDivElement | null) => {
    if (!shell) return

    const touch = window.matchMedia('(pointer: coarse)')
    const viewport = window.visualViewport

    const syncViewport = () => {
      // The iOS keyboard resizes the visual viewport while leaving the layout viewport intact.
      if (touch.matches && viewport && viewport.scale === 1) {
        const top = Math.max(0, viewport.offsetTop, viewport.pageTop - window.scrollY)
        shell.style.setProperty('--chat-visible-height', `${Math.floor(viewport.height)}px`)
        shell.style.setProperty('--chat-visible-top', `${top}px`)
      } else {
        shell.style.removeProperty('--chat-visible-height')
        shell.style.removeProperty('--chat-visible-top')
      }
    }
    let frame = 0
    const scheduleSync = () => {
      window.cancelAnimationFrame(frame)
      frame = window.requestAnimationFrame(syncViewport)
    }
    syncViewport()
    viewport?.addEventListener('resize', scheduleSync)
    viewport?.addEventListener('scroll', scheduleSync)
    touch.addEventListener('change', scheduleSync)

    // Keep the last message visible as the keyboard or the draft changes the available height.
    const log = scrollRef.current
    const observer = log && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => {
      if (stickRef.current) log.scrollTop = log.scrollHeight
    }) : null
    if (log) observer?.observe(log)

    return () => {
      window.cancelAnimationFrame(frame)
      viewport?.removeEventListener('resize', scheduleSync)
      viewport?.removeEventListener('scroll', scheduleSync)
      touch.removeEventListener('change', scheduleSync)
      observer?.disconnect()
    }
  }, [scrollRef, stickRef])
}
