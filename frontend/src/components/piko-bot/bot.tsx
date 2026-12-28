// SPDX-License-Identifier: Elastic-2.0
import original from "./pikobot.svg?raw"
import { useId } from "react"
import type { Pose } from "./pose"
import { ProductShapes, createProductShapes } from "./product-shapes"
import { createRibbons, RibbonColors, Ribbons } from "./ribbons"
import { AgentShapes, createAgentShapes } from "./agent-shapes"

// Read the two named paths without requiring a DOM at module load.
function pathData(id: "body" | "eyes") {
  const tag = original.match(new RegExp('<path\\b[^>]*\\bid="' + id + '"[^>]*>'))![0]
  return tag.match(/\bd="([^"]+)"/)![1]
}
const body = pathData("body")
const eyes = pathData("eyes").match(/M[^Z]+Z/g)!
const eyeCenters = [60.5, 89.5]
const pivot = (x: number, y: number, op: string) => `translate(${x} ${y}) ${op} translate(${-x} ${-y})`

// The thinking dots and agent shapes share the same circular core.
function outline(path: SVGPathElement) {
  const length = path.getTotalLength()
  const points = Array.from({ length: 96 }, (_, i) => {
    const { x, y } = path.getPointAtLength(i * length / 96)
    const angle = Math.atan2(y - 44, x - 71)
    return { x, y, dx: 71 + 15 * Math.cos(angle) - x, dy: 44 + 15 * Math.sin(angle) - y }
  })
  return (k: number) => k === 0 ? body
    : "M" + points.map(p => `${p.x + k * p.dx},${p.y + k * p.dy}`).join("L") + "Z"
}

const pulse = (phase: number) => .92 + .13 * Math.cos(phase * Math.PI * 2)

// Bend the upper and lower lids into a smiling arc, keeping rounded ends.
function smile(k: number) {
  const w = 6.5 + 3.5 * k
  const top = -12 + 13 * k, bottom = 12 - 11 * k
  const outer = -16 + 9 * k, inner = 16 - 13 * k
  const end = 2.5 + k
  return `M${-w} ${top} Q${-w + 3*k} ${outer} ${-2.5 + 2.5*k} ${outer}
    H${2.5 - 2.5*k} Q${w - 3*k} ${outer} ${w} ${top}
    V${bottom} C${w + 1.5*k} ${inner + 2*k} ${end + 2*k} ${inner + 4*k} ${end} ${inner}
    Q0 ${inner - 7*k} ${-end} ${inner}
    C${-end - 2*k} ${inner + 4*k} ${-w - 1.5*k} ${inner + 2*k} ${-w} ${bottom} Z`
}

export function createRig(svg: SVGSVGElement) {
  const shape = svg.querySelector<SVGPathElement>("[data-body]")!
  const mask = svg.querySelector<SVGPathElement>("[data-mask]")!
  const face = svg.querySelector<SVGGElement>("[data-face]")!
  const head = svg.querySelector<SVGGElement>("[data-head]")!
  const lids = svg.querySelectorAll<SVGPathElement>("[data-eye]")
  const dots = svg.querySelectorAll<SVGCircleElement>("[data-dot]")
  const particles = svg.querySelectorAll<SVGPathElement>("[data-spark]")
  let morph: ReturnType<typeof outline> | undefined
  const drawShapes = createAgentShapes(svg)
  const drawProduct = createProductShapes(svg)
  const drawRibbons = createRibbons(svg)
  let lastMorph = 0
  let lastArch = 0

  return (f: Pose) => {
    const { dots: k, stretch, burst } = f
    const roundness = Math.min(1, k + f.orbit + f.radar + f.progress + f.round)
    if (lastMorph !== roundness) {
      morph ??= outline(shape)
      const path = morph(roundness)
      shape.setAttribute("d", path)
      mask.setAttribute("d", path)
      lastMorph = roundness
    }
    drawShapes(f)
    drawProduct(f)
    drawRibbons(f)

    // Orthographic turn with depth, rear-face culling, and an eye safety mask.
    const front = Math.cos(f.yaw)
    const side = Math.sin(f.yaw)
    const width = Math.hypot(front, .82 * side)
    head.setAttribute("opacity", String(f.opacity))
    const size = f.size + k * (pulse(f.pulse) - 1)
    head.setAttribute("transform", [
      `translate(${f.x} ${f.y}) rotate(${f.roll} 75 75)`,
      pivot(75, 75, `scale(${width * size} ${size})`),
      pivot(75, 119, `scale(${1 / Math.sqrt(stretch)} ${stretch})`),
    ].join(" "))
    face.setAttribute("opacity", String(Math.max(0, 1 - roundness * 2)))
    const arc = f.arch !== lastArch && f.arch > 0 ? smile(f.arch) : null
    lids.forEach((lid, i) => {
      if (f.arch !== lastArch) lid.setAttribute("d", arc ?? eyes[i])
      const eyeX = eyeCenters[i]
      const sideSign = i === 0 ? 1 : -1
      // Project each eye separately so the far eye disappears first at the rim.
      const x = eyeX - 75 + f.gazeX
      const depth = Math.sqrt(Math.max(1, 50 ** 2 - x ** 2))
      const facing = front - side * x / depth
      const shift = x * front + depth * side
      const scaleX = f.eye * f.eyeWidth * Math.max(.01, facing)
      lid.setAttribute("opacity", String(Math.max(0, Math.min(1, facing * 4))))
      const scaleY = f.eye * (i === 0 ? f.left : f.right)
      const center = f.arch ? "" : `translate(${4 - eyeX} -47)`
      const tilt = f.slope ? `skewY(${sideSign * f.slope})` : ""
      const y = 78 + f.gazeY + sideSign * f.offset + side * side * 5
      lid.setAttribute("transform", `translate(${75 + shift} ${y}) ${tilt} scale(${scaleX} ${scaleY}) ${center}`)
    })
    lastArch = f.arch
    dots.forEach((dot, i) => {
      const dir = i === 0 ? -1 : 1
      dot.setAttribute("cx", String(75 + dir * 44 * k))
      dot.setAttribute("r", String(15 * k * pulse(f.pulse - dir * .2)))
    })
    if (burst > 0 && burst < 1) {
      particles.forEach((p, i) => {
        const angle = i * 36 + 17
        const distance = (48 + 20 * (1 - (1 - burst) ** 3)) * (i % 2 ? .97 : 1)
        p.setAttribute("transform", `translate(75 75) rotate(${angle}) translate(0 -${distance}) scale(${Math.sin(Math.PI * burst)})`)
      })
    }
    particles[0].parentElement!.setAttribute("visibility", burst > 0 && burst < 1 ? "visible" : "hidden")
  }
}

export function BotArtwork({ frameId }: { frameId?: string }) {
  const prefix = useId()
  return <>
    <defs>
      <RibbonColors prefix={prefix}/>
      <clipPath id={prefix + "-mask"}><path transform="translate(4 31)" data-mask="" d={body} /></clipPath>
    </defs>
    <g id={frameId}>
      <AgentShapes/>
      <Ribbons prefix={prefix} layer="back"/>
      <g data-head="">
        <path data-body="" transform="translate(4 31)" fill="currentColor" d={body} />
        <g clipPath={`url(#${prefix}-mask)`}>
          <g data-face="" fill="var(--piko-eye)">
            {eyes.map(d => <path key={d} data-eye="" d={d} transform="translate(4 31)" />)}
          </g>
        </g>
      </g>
      <Ribbons prefix={prefix} layer="front"/>
      <ProductShapes/>
      {[0, 1].map(i => <circle data-dot="" key={i} cy="75" r="0" fill="currentColor" />)}
      <g visibility="hidden" fill="var(--primary)">
        {Array.from({ length: 10 }, (_, i) => <path data-spark="" key={i} d="M0 -4 Q0 0 3 0 Q0 0 0 4 Q0 0 -3 0 Q0 0 0 -4" />)}
      </g>
    </g>
  </>
}

export function StillArtwork() {
  return <g transform="translate(4 31)">
    <path d={body} fill="currentColor" />
    {eyes.map(d => <path key={d} d={d} fill="var(--piko-eye)" />)}
  </g>
}
