// SPDX-License-Identifier: Elastic-2.0
import { clamp, rise, sin, type Pose } from "./pose"
import { penPoint, penPose } from "./product"

const pathCenter = "translate(75 75)"

export function ProductShapes() {
  return <g transform={pathCenter} fill="currentColor" data-product="">
    <g data-specks="" visibility="hidden">
      {Array.from({ length: 5 }, (_, i) => <circle key={i} />)}
      <circle data-wave="" fill="none" stroke="currentColor" strokeWidth="3" />
    </g>
    <g data-pen="" visibility="hidden">
      <path data-ink="" fill="none" stroke="currentColor" strokeLinecap="round" strokeWidth="5" />
      <path data-pencil="" d="M-10 -66 Q-10 -72 -4 -72 H4 Q10 -72 10 -66 V-59 H-10 Z
        M-10 -54 H10 V-16 L2 0 Q0 3 -2 0 L-10 -16 Z" />
    </g>
    <path data-alert="" visibility="hidden" d="M-12 -37 Q-13 -48 -2 -48 H2 Q13 -48 12 -37 L8 12 Q7 20 0 20 Q-7 20 -8 12 Z" />
    <circle data-badge="" visibility="hidden" fill="var(--primary)" stroke="var(--background)" strokeWidth="3" />
  </g>
}

function place(el: SVGCircleElement, x: number, y: number, r: number, opacity = 1) {
  el.setAttribute("cx", String(x))
  el.setAttribute("cy", String(y))
  el.setAttribute("r", String(r))
  el.setAttribute("opacity", String(opacity))
}

export function createProductShapes(svg: SVGSVGElement) {
  const root = svg.querySelector<SVGGElement>("[data-product]")!
  const specks = root.querySelector<SVGGElement>("[data-specks]")!
  const dots = specks.querySelectorAll<SVGCircleElement>("circle:not([data-wave])")
  const wave = specks.querySelector<SVGCircleElement>("[data-wave]")!
  const pen = root.querySelector<SVGGElement>("[data-pen]")!
  const ink = pen.querySelector<SVGPathElement>("[data-ink]")!
  const pencil = pen.querySelector<SVGPathElement>("[data-pencil]")!
  const alert = root.querySelector<SVGPathElement>("[data-alert]")!
  const badge = root.querySelector<SVGCircleElement>("[data-badge]")!
  let last: Pose["effect"]

  return (f: Pose) => {
    const effect = f.effect
    if (!effect && !last) return
    if (last?.id !== effect?.id) {
      for (const el of [pen, alert, badge, specks]) el.setAttribute("visibility", "hidden")
      for (const dot of [...dots, wave]) dot.setAttribute("r", "0")
      if (effect) {
        const group = effect.id === "writing" ? pen : effect.id === "alerting" ? alert
          : effect.id === "notifying" ? badge : specks
        group.setAttribute("visibility", "visible")
      }
    }
    last = effect
    if (!effect) return
    const { id, time: t, amount: k } = effect
    root.setAttribute("opacity", String(k))
    switch (id) {
      case "spawning":
        dots.forEach((dot, i) => {
          const p = clamp((t - i * .15) / 1.04)
          const d = 69 * (1 - p) ** 2
          const angle = i * 2.4 + p * 2.2
          place(dot, d * Math.cos(angle), .8 * d * Math.sin(angle), 4 + 4 * p, rise(p, 0, .16))
        })
        break
      case "humming":
        for (let i = 0; i < 2; i++) {
          const a = t * 1.36 + i * Math.PI
          place(dots[i], 65 * Math.sin(a), -23 * Math.cos(a) - 5, 4 + Math.cos(a))
        }
        break
      case "dictating":
        [-2, -1, 1, 2].forEach((n, i) => {
          const level = (.5 + .5 * sin(t * 1.9 - Math.abs(n) * .17)) * (.76 + .24 * sin(t * 3.2))
          place(dots[i], n * 29 * k, -4 * level, (5 + 6 * level) * k)
        })
        break
      case "sending":
      case "receiving": {
        const outgoing = id === "sending"
        const phase = (t / (outgoing ? 1.5 : 1.7)) % 1
        if (outgoing) {
          for (let i = 0; i < 2; i++) {
            const d = clamp((phase - .18 - i * .08) / .55) ** 2.5
            place(dots[i], 58 * d, -49 * d, (i ? 4 : 8) * (1 - d * .56), (i ? .35 : 1) * (1 - d ** 2))
          }
        } else {
          const p = clamp(phase / .6)
          const a = [-2.65, -.65, -1.8][Math.floor(t / 1.7) % 3] + .64 * Math.sin(Math.PI * p)
          const d = 74 * (1 - p) ** 2
          place(dots[0], d * Math.cos(a), d * Math.sin(a), 3 + 6 * p, rise(p, 0, .28))
        }
        const ripple = clamp((phase - (outgoing ? .18 : .58)) / .31)
        place(wave, 0, 0, 15 + 24 * (1 - (1 - ripple) ** 3), rise(ripple, 0, .08) * (1 - ripple))
        break
      }
      case "uploading":
        for (let i = 0; i < 2; i++) {
          const p = clamp((t - i * 1.3) / .9)
          const a = 1.1 * t + Math.PI * i
          const d = (1 - p) ** 3
          place(dots[i], (-64 + i * 14) * d + 36 * Math.sin(a) * (1 - d),
            61 * d + 19 * Math.cos(a) * (1 - d), 5 + 3 * p, rise(p, 0, .15))
        }
        break
      case "writing": {
        const { drawn, lift, angle } = penPose(t)
        pencil.setAttribute("transform", `translate(${f.x} ${f.y}) rotate(${angle}) scale(${k})`)
        const line = []
        for (let i = 0; i <= 64; i++) {
          const point = penPoint(lift + (drawn - lift) * i / 64)
          line.push(`${point.x.toFixed(2)},${point.y.toFixed(2)}`)
        }
        ink.setAttribute("d", "M" + line.join("L"))
        ink.setAttribute("opacity", String(rise(drawn, 0, .06) * (1 - lift) * rise(k, .6, .4)))
        break
      }
      case "notifying":
        place(badge, 49, -23 + f.y, 12 * k)
        break
      case "alerting": {
        const shake = t % 2.2
        alert.setAttribute("transform", `translate(0 ${-23 * (1-k)}) rotate(${3 * sin(shake * 6.7) * Math.exp(-5 * shake)} 0 -48) scale(${k})`)
        break
      }
      case "powering-down":
        place(dots[0], 0, 0, 23 + 3 * sin(t / 4), .11 + .05 * sin(t / 4))
        place(wave, 0, 0, 68 - 53 * k, .56 * (1 - k))
        break
    }
  }
}
