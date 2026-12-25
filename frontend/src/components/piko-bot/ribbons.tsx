// SPDX-License-Identifier: Elastic-2.0
import { rise, sin, type Pose } from "./pose"

const palette = [
  ["violet", "blue", "mint"],
  ["mint", "aqua", "blue"],
  ["pink", "lilac", "violet"],
  ["peach", "pink", "lilac"],
]

export function RibbonColors({ prefix }: { prefix: string }) {
  return <>{palette.map((colors, i) =>
    <linearGradient key={i} id={`${prefix}-silk-${i}`} gradientUnits="userSpaceOnUse">
      {colors.map((color, j) =>
        <stop key={color} offset={j / 2} stopColor={`var(--silk-${color})`} />)}
    </linearGradient>)}</>
}

export function Ribbons({ layer, prefix }: { prefix: string; layer: "front" | "back" }) {
  return <g data-belts={layer} visibility="hidden">
    {palette.map((_, i) => <path key={i} fill={`url(#${prefix}-silk-${i})`} />)}
  </g>
}

const point = (x: number, y: number) => `${x.toFixed(2)},${y.toFixed(2)}`

// Sweep a rounded, tapered strip along an ellipse. Only cap the two true ends,
// so the front and back pieces meet exactly at the silhouette.
function strip(rx: number, ry: number, width: number, start: number, span: number,
  from: number, to: number) {
  const outer = [], inner = []
  const steps = Math.ceil((to - from) * span * 15)
  if (!steps) return ""
  for (let j = 0; j <= steps; j++) {
    const u = from + (to - from) * j / steps
    const angle = start + u * span
    const s = Math.sin(angle), c = Math.cos(angle)
    const x = rx * s, y = -ry * c
    const half = width * (.56 + .44 * u)
    const scale = half / Math.hypot(ry * s, rx * c)
    const dx = scale * ry * s, dy = -scale * rx * c
    outer.push(point(x + dx, y + dy))
    inner.push(point(x - dx, y - dy))
  }
  const cap = (radius: number) => `A${radius} ${radius} 0 0 1 `
  const end = to === 1 ? cap(width) : "L"
  const tail = from === 0 ? cap(.56 * width) + outer[0] : ""
  return "M" + outer.join("L") + end + inner.reverse().join("L") + tail + "Z"
}

export function createRibbons(svg: SVGSVGElement) {
  const layers = ["back", "front"].map(side =>
    svg.querySelector<SVGGElement>(`[data-belts="${side}"]`)!)
  const gradients = svg.querySelectorAll<SVGLinearGradientElement>("linearGradient")
  const tracks = palette.map((_, i) => ({
    paths: layers.map(g => g.querySelectorAll("path")[i]),
    color: gradients[i],
  }))
  let visible = false
  return (f: Pose) => {
    const effect = f.effect
    const humming = effect?.id === "humming"
    const looping = humming || effect?.id === "loading"
    const amount = looping ? effect.amount : f.trail
    const active = amount > .001
    if (active !== visible) {
      for (const layer of layers) layer.setAttribute("visibility", active ? "visible" : "hidden")
      visible = active
    }
    if (!active) return

    const t = looping ? effect.time : 0
    const speed = humming ? 1.6 : 3
    const angle = looping ? speed * t + (7 - speed) * .5 * (1 - Math.exp(-2 * t)) : f.trailAngle
    const center = `translate(${75 + f.x} ${75 + f.y - (looping ? 0 : 10)})`
    const radius = looping ? (humming ? 61 : 44) : 68
    for (const layer of layers) layer.setAttribute("transform", center)

    tracks.forEach(({paths, color}, i) => {
      const strength = looping ? rise(amount, .085 * i, .74) : rise(amount, .135 * i, .56)
      for (const path of paths) path.setAttribute("opacity", String(strength))
      if (!strength) return

      const rx = radius + i * 2.4
      const ry = looping ? rx * (.48 + .04 * i) : 27 - i * 2.4
      const tilt = looping ? (i - 1.5) * (humming ? 24 : 39) + 8 * sin(t / 5) : 17 - i * 4
      const transform = `translate(0 ${looping ? 0 : 4 * i}) rotate(${tilt})${angle < 0 && !looping ? " scale(-1 1)" : ""}`
      for (const path of paths) path.setAttribute("transform", transform)
      const head = looping
        ? angle + i * (humming ? 1.14 : .91) + .16 * sin(t / 3 + i / 4)
        : Math.abs(angle) * .88 - i * .42 - .92
      const span = (looping ? 1.8 + i * .1 : 2.35 - i * .11) * strength
      const start = head - span
      const width = (looping ? 3.25 : 2.95) * (1 - i * .06) * (.58 + .42 * strength)
      color.setAttribute("x1", String(rx * Math.sin(start)))
      color.setAttribute("y1", String(-ry * Math.cos(start)))
      color.setAttribute("x2", String(rx * Math.sin(head)))
      color.setAttribute("y2", String(-ry * Math.cos(head)))

      // An arc shorter than half a turn crosses the depth plane at most once.
      const boundary = (Math.floor(start / Math.PI + .5) + .5) * Math.PI
      const split = Math.min(1, (boundary - start) / span)
      const first = Math.cos(start + split * span * .5) > 0 ? 1 : 0
      paths[first].setAttribute("d", strip(rx, ry, width, start, span, 0, split))
      paths[1 - first].setAttribute("d", strip(rx, ry, width, start, span, split, 1))
    })
  }
}
