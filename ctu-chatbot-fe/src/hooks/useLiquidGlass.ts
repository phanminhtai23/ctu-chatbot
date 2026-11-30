import { useLayoutEffect, type RefObject } from 'react'

const SVG_NS = 'http://www.w3.org/2000/svg'
const BEND = 70 // độ uốn ở mép (px)
const BLUR = 3 // độ nhòe ở giữa (px)
const EDGE = 26 // bề rộng vành bị uốn (px)
export type LensOptions = { bend: number; blur: number; edge: number }
const COMPOSER_LENS: LensOptions = { bend: BEND, blur: BLUR, edge: EDGE }
const STICK_PX = 120

// Chỉ Chromium vẽ được url() trong backdrop-filter. Safari/Firefox (và mọi trình duyệt trên iOS) giữ blur trong CSS.
const canRefract = () => 'userAgentData' in navigator || /Chrome\//.test(navigator.userAgent)

/** Bản đồ dịch chuyển: trung tính ở giữa, càng sát viền bo góc càng kéo nền vào trong như thấu kính. */
function displacementMap(width: number, height: number, radius: number, edge: number): string {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const context = canvas.getContext('2d')
  if (!context) return ''
  const image = context.createImageData(width, height)
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const px = x + 0.5 - width / 2
      const py = y + 0.5 - height / 2
      const qx = Math.abs(px) - (width / 2 - radius)
      const qy = Math.abs(py) - (height / 2 - radius)
      const ox = Math.max(qx, 0)
      const oy = Math.max(qy, 0)
      const length = Math.hypot(ox, oy)
      const depth = radius - (length + Math.min(Math.max(qx, qy), 0))
      let nx = 0
      let ny = 0
      if (length > 0) {
        nx = (ox / length) * Math.sign(px)
        ny = (oy / length) * Math.sign(py)
      } else if (qx > qy) nx = Math.sign(px)
      else ny = Math.sign(py)
      const strength = Math.min(Math.max(1 - depth / edge, 0), 1) ** 3
      const i = (y * width + x) * 4
      image.data[i] = 128 - nx * strength * 127
      image.data[i + 1] = 128 - ny * strength * 127
      image.data[i + 2] = 128
      image.data[i + 3] = 255
    }
  }
  context.putImageData(image, 0, 0)
  return canvas.toDataURL()
}

/** Gắn bộ lọc uốn nền vào một phần tử và tự dựng lại khi kích thước đổi; trả về hàm gỡ. */
export function attachLens(lens: HTMLElement, filterId: string, options: LensOptions): () => void {
  if (!canRefract() || typeof ResizeObserver === 'undefined') return () => {}
  let svg: SVGSVGElement | null = null
  let lastSize = ''
  let frame = 0

  const refract = () => {
    const width = lens.offsetWidth
    const height = lens.offsetHeight
    const size = `${width}x${height}`
    if (!width || !height || size === lastSize) return
    lastSize = size
    const radius = Math.min(parseFloat(getComputedStyle(lens).borderTopLeftRadius) || 0, height / 2)
    const map = displacementMap(width, height, radius, options.edge)
    if (!map) return

    const add = (name: string, attributes: Record<string, string | number>, parent: Element) => {
      const node = document.createElementNS(SVG_NS, name)
      for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value))
      parent.append(node)
      return node
    }
    svg?.remove()
    svg = document.createElementNS(SVG_NS, 'svg')
    svg.setAttribute('aria-hidden', 'true')
    svg.style.cssText = 'position:absolute;width:0;height:0'
    // id đổi theo kích thước để Chromium không dùng lại bộ lọc cũ.
    const id = `${filterId}-${size}`
    const filter = add('filter', {
      id, x: 0, y: 0, width, height,
      filterUnits: 'userSpaceOnUse', primitiveUnits: 'userSpaceOnUse', 'color-interpolation-filters': 'sRGB',
    }, svg)
    add('feImage', { href: map, x: 0, y: 0, width, height, preserveAspectRatio: 'none', result: 'map' }, filter)
    add('feGaussianBlur', { in: 'SourceGraphic', stdDeviation: options.blur, result: 'soft' }, filter)
    add('feDisplacementMap', { in: 'soft', in2: 'map', scale: options.bend, xChannelSelector: 'R', yChannelSelector: 'G' }, filter)
    document.body.append(svg)
    lens.style.backdropFilter = `url(#${id}) saturate(var(--lq-saturate))`
  }

  const observer = new ResizeObserver(() => {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(refract)
  })
  observer.observe(lens)
  return () => {
    cancelAnimationFrame(frame)
    observer.disconnect()
    svg?.remove()
    lens.style.removeProperty('backdrop-filter')
  }
}

/**
 * Kính lỏng cho ô nhập: dựng bộ lọc uốn nền khớp kích thước lớp kính, và cho vùng tin nhắn kéo dài tới đáy
 * ô nhập (`--chat-composer-overlap`) để chữ lướt hết ra sau kính thay vì bị cắt ngang.
 */
export default function useLiquidGlass(lensRef: RefObject<HTMLElement | null>, filterId: string, enabled: boolean) {
  useLayoutEffect(() => {
    const lens = lensRef.current
    const dock = lens?.closest<HTMLElement>('.chat-composer-dock')
    const main = dock?.parentElement
    if (!enabled || !lens || !dock || !main || typeof ResizeObserver === 'undefined') return

    const extendLog = () => {
      const log = main.querySelector<HTMLElement>(':scope > [role="log"]')
      const atBottom = log ? log.scrollHeight - log.scrollTop - log.clientHeight < STICK_PX : false
      const overlap = Math.round(lens.getBoundingClientRect().bottom - dock.getBoundingClientRect().top)
      main.style.setProperty('--chat-composer-overlap', `${overlap}px`)
      if (log && atBottom) log.scrollTop = log.scrollHeight
    }

    extendLog()
    const observer = new ResizeObserver(extendLog)
    observer.observe(lens)
    const detach = attachLens(lens, filterId, COMPOSER_LENS)
    return () => {
      observer.disconnect()
      detach()
      main.style.removeProperty('--chat-composer-overlap')
    }
  }, [lensRef, filterId, enabled])
}
