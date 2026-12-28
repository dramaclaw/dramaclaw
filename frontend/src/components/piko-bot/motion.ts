// SPDX-License-Identifier: Elastic-2.0
import { blend, bump, clamp, look, rest, rise, sin, tau, turn, transitionSeconds, type Pose } from "./pose"
import { reactions, reactPose } from "./reactions"
import { isProduct, productPose, products } from "./product"

export const basics = [
  { id: "sleeping", seconds: 8 },
  { id: "waking", seconds: 4 },
  { id: "idle", seconds: 10 },
  { id: "listening", seconds: 8 },
  { id: "thinking", seconds: 6 },
  { id: "searching", seconds: 8 },
  { id: "working", seconds: 10 },
] as const

export const morphs = [
  { id: "orbit", seconds: 8 },
  { id: "radar", seconds: 6 },
  { id: "progress", seconds: 4 },
] as const

export const states = [...basics, ...reactions, ...morphs, ...products] as const
export type State = typeof states[number]["id"]

// Keep the active portion of these clips visible during a sustained chat status.
// The lab and one-shot playback still include each clip's original exit.
export const sustainedLoops: Partial<Record<State, readonly [start: number, end: number]>> = {
  thinking: [1.35, 4.95],
  progress: [2.13, 2.42],
  radar: [1.08, 3.68],
  orbit: [1.08, 1.08 + tau / 1.7],
  humming: [.85, .85 + tau / 1.36],
  writing: [1.18, 3.68],
  receiving: [1.64, 3.34],
}

export type Entry = {
  from: Pose
  spin?: { direction: number; offset: number }
  half: boolean
}

const spinDuration = 1.4

export function enter(from: Pose, current: State, next: State, previous: Entry | null = null, elapsed = 0): Entry {
  const entry: Entry = {
    from: {
      ...from, burst: 0,
      yaw: Math.atan2(Math.sin(from.yaw), Math.cos(from.yaw)),
      roll: from.roll - 360 * Math.round(from.roll / 360),
    },
    half: false,
  }
  if (current === next) return entry
  const finishing = current === "working" && (next === "happy" || next === "proud" || next === "excited")
  if (next === "searching" || next === "working" || finishing) {
    // Retarget an unfinished turn without reversing it or adding a second revolution.
    const active = previous?.spin
    const age = active ? active.offset + elapsed : -1
    if (active && age >= 0 && age < spinDuration) {
      entry.spin = { direction: active.direction, offset: age }
    } else {
      const delay = from.dots || from.orbit || from.radar || from.progress ||
        from.effect || from.trail || Math.abs(entry.from.yaw) > .01
      entry.spin = { direction: next === "searching" ? -1 : 1, offset: delay ? -transitionSeconds : 0 }
    }
  } else if (next === "thinking" || morphs.some(m => m.id === next)) {
    entry.half = true
  }
  return entry
}

// Closed-form critically damped motion. The same playhead always produces
// the same pose, including when stepping backwards or switching playback rates.
function spinPhase(t: number) {
  const u = 6.2 * t
  return 1 - (1 + u) * Math.exp(-u) * (1 - rise(t, .9, .35))
}

function spinIn(f: Pose, t: number, direction: number) {
  if (t < 0) return
  f.yaw = direction * tau * spinPhase(t)
  // The ribbons lag behind the turn, then keep moving as the head settles.
  const lagged = spinPhase(Math.max(0, t - .095))
  f.trailAngle = direction * (tau * lagged + 3.6 * (1 - Math.exp(-1.6 * t)))
  f.trail = Math.min(clamp((t - .03) / .51), clamp((spinDuration - t) / .5))
}

export function sample(id: State, t: number, entry: Entry | null = null): Pose {
  const target = clipPose(id, t, Boolean(entry?.spin))
  if (!entry) return target
  const frame = t < transitionSeconds ? blend(entry.from, target, t / transitionSeconds) : target
  if (entry.spin && (t < transitionSeconds || t + entry.spin.offset < spinDuration)) {
    spinIn(frame, t + entry.spin.offset, entry.spin.direction)
  } else if (entry.half && t < .9) {
    // Reset to the front only once the circular core has hidden the face.
    frame.yaw += Math.PI * rise(t, .2, .54)
  }
  return frame
}

function clipPose(id: State, t: number, turnedOnEntry: boolean): Pose {
  const f = { ...rest }
  let blink = 0
  switch (id) {
    case "orbit":
    case "radar":
    case "progress": {
      const exit = id === "progress" ? 2.5 : morphs.find(clip => clip.id === id)!.seconds - .52
      // Finish the previous clip's exit before starting the new effect clock.
      f[id] = rise(t, transitionSeconds, .42) - rise(t, exit, .48)
      f.morphTime = t
      break
    }
    case "sleeping": {
      const sleep = rise(t, 0, 1.15)
      f.left = f.right = 1 - sleep * .9
      f.roll = 4 * sleep + 2 * sin(t / 8)
      f.y = 5 * sleep + 2 * sin(t / 4) - 3 * bump(t, .28, .28)
      f.x = -1.3 * sleep
      f.stretch = 1 + .016 * sin(t / 4) + .04 * bump(t, .25, .25)
      f.gazeY = 4 * sleep
      break
    }
    case "waking": {
      const awake = rise(t, .47, .18)
      const lift = awake - rise(t, 1.15, .72)
      f.y = 5 * (1 - awake) - 5 * lift
      f.roll = 4 * (1 - awake) + 5 * sin((t - 2.2) * 1.8) * bump(t, 2.53, .38)
      f.stretch += .05 * lift
      f.eye += .12 * lift
      f.left = f.right = .1 + .9 * awake
      f.gazeY = 4 * (1 - awake) - 2 * lift
      f.burst = clamp((t - .5) / .79)
      blink = bump(t, 1.37, .117)
      break
    }
    case "idle":
      f.roll = 1.5 * sin(t / 10) + .55 * sin(t / 5)
      f.y = 1.15 * sin(t / 5)
      f.x = .7 * sin(t / 10)
      f.stretch += .008 * sin(t / 5)
      blink = bump(t, 3.42, .123) + bump(t, 8.38, .132)
      f.left -= .92 * bump(t, 6.23, .18)
      break
    case "listening": {
      const nod = bump(t, 1.6, .24) + bump(t, 4.1, .2) + bump(t, 6.34, .24)
      f.roll = 1.5 + .75 * sin(t / 8) + .75 * nod
      f.x = 1.5
      f.y = -2 + sin(t / 8) + 3.2 * nod
      f.stretch = 1.015 - nod * .018
      f.left += .09 * bump(t, 2.2, 1.4)
      f.right -= .08 * bump(t, 2.2, 1.4)
      Object.assign(f, look(t, [.3, 3, -1.6], [2.8, -2, 1], [5.5, 2, -1], [7.6, 0, 0]))
      blink = bump(t, 4.14, .11)
      break
    }
    case "thinking":
      f.roll = (-9 + sin(t / 6) * 5) * bump(t, .55, .55)
      f.gazeX = -7
      f.gazeY = -5
      f.dots = rise(t, .48, .72)
      f.pulse = (t - 1.2) / 1.2
      break
    case "searching":
      f.roll = 13 * sin(t / 4)
      f.x = 3.5 * sin(t / 4)
      f.y = 2 * sin(t / 4 + .1)
      Object.assign(f, look(t, [.13, 10, -4], [1, -9, 4], [1.85, 9, 3], [2.75, -8, -4],
        [3.7, 9, 1], [4.7, -9, 4], [5.4, 9, -2], [6.4, -9, -3], [7.54, 0, 0]))
      if (!turnedOnEntry) turn(f, t, 1.48, .91, -1)
      f.left -= .23 * bump(t, 4.34, .76)
      f.right -= .23 * bump(t, 5.93, .66)
      blink = bump(t, 3.68, .12) + bump(t, 6.28, .11)
      break
    case "working": {
      const beat = Math.max(0, sin(t * 1.6))
      f.roll = 4 + 2.5 * sin(t * 1.6)
      f.y = 1 + beat * 2.15
      f.x = 2
      f.stretch -= .023 * beat
      f.left = f.right = .8 + .07 * sin(t / 2.5)
      Object.assign(f, look(t, [.2, -3, 5], [1.8, 3, 3], [4, -2, 5], [6, 3, 5], [8.4, -3, 4], [9.65, 0, 0]))
      if (!turnedOnEntry) turn(f, t, 1.9, .85)
      blink = bump(t, 4.22, .11) + bump(t, 8.33, .12)
      break
    }
    default:
      return isProduct(id) ? productPose(id, t) : reactPose(id, t)
  }
  f.left *= 1 - .94 * blink
  f.right *= 1 - .94 * blink
  return f
}
