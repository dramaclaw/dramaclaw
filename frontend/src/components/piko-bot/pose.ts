// SPDX-License-Identifier: Elastic-2.0
// Independent PikoBot motion study. All distances use the original 150-unit artboard.
import type { ProductId } from "./product"

export type Gaze = { x: number; y: number }

export const rest = {
  x: 0, y: 0, roll: 0, stretch: 1, gazeX: 0, gazeY: 0, eye: 1,
  arch: 0, slope: 0, offset: 0, eyeWidth: 1,
  left: 1, right: 1, yaw: 0, dots: 0, pulse: 0, burst: 0,
  orbit: 0, radar: 0, progress: 0, morphTime: 0,
  round: 0, size: 1, opacity: 1,
  trail: 0, trailAngle: 0,
}
export type Pose = typeof rest & {
  effect?: { id: ProductId; time: number; amount: number }
}
export const transitionSeconds = .36
export const tau = Math.PI * 2
export const sin = (cycles: number) => Math.sin(tau * cycles)
export const clamp = (x: number) => Math.max(0, Math.min(1, x))
const ease = (x: number) => clamp(x) ** 2 * (3 - 2 * clamp(x))
export const rise = (t: number, start: number, duration: number) => ease((t - start) / duration)
export const bump = (t: number, peak: number, width: number) => ease(1 - Math.abs(t - peak) / width)

export function turn(f: Pose, t: number, start: number, duration: number, direction = 1) {
  const phase = rise(t, start, duration)
  f.yaw = direction * tau * phase
  f.trail = rise(phase, 0, .22) - rise(phase, .75, .25)
  f.trailAngle = f.yaw
}

export function blend(a: Pose, b: Pose, weight: number): Pose {
  const frame = { ...a }
  const mix = ease(weight)
  for (const key of Object.keys(rest) as (keyof typeof rest)[]) {
    frame[key] += (b[key] - a[key]) * mix
  }
  if (a.trail) {
    // Let any visible tail coast out, even if the next clip faces the other way.
    frame.trailAngle = a.trailAngle + mix * Math.sign(a.trailAngle) * .7
  }
  // Product effects enter after the handoff. Fade the old glyph at its last time.
  if (a.effect) frame.effect = { ...a.effect, amount: a.effect.amount * (1 - mix) }
  else if (b.effect) frame.effect = b.effect
  // The outgoing dots should shrink without replaying past pulse cycles.
  if (a.dots && !b.dots) frame.pulse = a.pulse
  // Keep the outgoing effect at its current phase while the body reforms.
  frame.morphTime = a.orbit || a.radar || a.progress ? a.morphTime : b.morphTime
  return frame
}

// Fixed cue times keep scrubbing, replay and all six scale samples frame-identical.
export function look(t: number, ...cues: [number, number, number][]) {
  let gazeX = 0, gazeY = 0
  for (const [at, x, y] of cues) {
    const k = rise(t, at, .24)
    gazeX += (x - gazeX) * k
    gazeY += (y - gazeY) * k
  }
  return { gazeX, gazeY }
}
