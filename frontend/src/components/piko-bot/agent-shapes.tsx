// SPDX-License-Identifier: Elastic-2.0
import { clamp, rest, rise, tau, type Pose } from "./pose"

export function AgentShapes() {
  return (
    <g data-morphs="" visibility="hidden" transform="translate(75 75)" fill="currentColor">
      {Array.from({ length: 5 }, (_, i) => <circle key={i} data-orbit="" />)}
      <g fill="none" stroke="currentColor">
        {Array.from({ length: 3 }, (_, i) => <circle key={i} data-radar="" />)}
        <g data-progress="" opacity="0" strokeWidth="5" transform="rotate(-90)">
          <circle r="49" opacity=".16" />
          <circle r="49" pathLength="1" strokeDasharray="1" strokeLinecap="round" />
        </g>
      </g>
    </g>
  )
}

export function createAgentShapes(svg: SVGSVGElement) {
  const root = svg.querySelector<SVGGElement>("[data-morphs]")!
  const satellites = root.querySelectorAll<SVGCircleElement>("[data-orbit]")
  const waves = root.querySelectorAll<SVGCircleElement>("[data-radar]")
  const meter = root.querySelector<SVGGElement>("[data-progress]")!
  const arc = meter.lastElementChild!
  let previous = rest

  return (frame: Pose) => {
    const { orbit, radar, progress, morphTime: t } = frame
    const active = Boolean(orbit || radar || progress)
    const visible = Boolean(previous.orbit || previous.radar || previous.progress)
    if (!active && !visible) return
    if (active !== visible) root.setAttribute("visibility", active ? "visible" : "hidden")

    // The core conceals the small satellites until the silhouette contracts.
    if (orbit || previous.orbit) satellites.forEach((dot, i) => {
      const angle = t * 1.7 + tau * i / satellites.length
      const depth = Math.cos(angle)
      dot.setAttribute("cx", String(45 * orbit * Math.sin(angle)))
      dot.setAttribute("cy", String(-19 * orbit * depth))
      dot.setAttribute("r", String(5 * orbit * (1 + Math.max(0, depth))))
      dot.setAttribute("opacity", String(orbit * (.18 + .82 * rise(depth, -.45, .68))))
    })
    if (radar || previous.radar) waves.forEach((wave, i) => {
      const phase = (t / 1.3 + i / waves.length) % 1
      wave.setAttribute("r", String(15 + 54 * phase))
      wave.setAttribute("stroke-width", String(4 - 2 * phase))
      wave.setAttribute("opacity", String(radar * (1 - phase) * rise(phase, 0, .08)))
    })
    if (progress || previous.progress) {
      meter.setAttribute("opacity", String(progress))
      meter.setAttribute("transform", `rotate(-90) scale(${progress})`)
      arc.setAttribute("stroke-dashoffset", String(1 - clamp(t / 2.125)))
    }
    previous = frame
  }
}
