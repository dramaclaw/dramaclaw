// SPDX-License-Identifier: Elastic-2.0
import { bump, clamp, look, rest, rise, sin, transitionSeconds, type Pose } from "./pose"

export const products = [
  { id: "spawning", seconds: 3.5 },
  { id: "humming", seconds: 6 },
  { id: "loading", seconds: 6 },
  { id: "dictating", seconds: 6 },
  { id: "writing", seconds: 6.2 },
  { id: "sending", seconds: 5.7 },
  { id: "receiving", seconds: 6.3 },
  { id: "uploading", seconds: 5 },
  { id: "notifying", seconds: 4 },
  { id: "alerting", seconds: 5.6 },
  { id: "dragging", seconds: 3.4 },
  { id: "bouncing", seconds: 5.2 },
  { id: "powering-down", seconds: 5 },
] as const

export type ProductId = typeof products[number]["id"]
const durations = new Map<string, number>(products.map(p => [p.id, p.seconds]))
export const isProduct = (id: string): id is ProductId => durations.has(id)

// Position is derived from the playhead, including the return stroke.
export function penPoint(u: number) {
  const x = -46 + 87 * rise(u, 0, 1)
  const y = 33 + 3.6 * sin(4 * u) * Math.sin(Math.PI * u)
  return { x, y }
}

export function penPose(t: number) {
  const phase = Math.min(t, 5) % 2.5
  const drawn = clamp(phase / 1.7)
  const lift = rise(phase, 1.7, .8)
  const point = penPoint(drawn - lift)
  const height = Math.sin(lift * Math.PI)
  return { x: point.x, y: point.y - 17 * height, angle: 17 + sin(t / 2.5) - 2 * height, drawn, lift }
}

export function productPose(id: ProductId, t: number): Pose {
  const f: Pose = { ...rest }
  const exit = id === "spawning" ? 2.06 : durations.get(id)! - .48
  const k = rise(t, transitionSeconds, .4) - rise(t, exit, .44)
  if (k <= 0) return f

  const time = Math.max(0, t - .68)
  f.effect = { id, amount: k, time }
  if (id === "humming" || id === "loading") f.effect.time = t - transitionSeconds
  if (id !== "humming" && id !== "dragging" && id !== "notifying") f.round = k
  switch (id) {
    case "spawning":
      f.effect.time = t - transitionSeconds
      f.size -= .25 * k * (1 - rise(t, .7, 1))
      break
    case "humming":
      f.size -= .32 * k
      f.roll = 2 * sin(t / 6) * k
      f.y = 1.5 * sin(t / 6) * k
      f.left = f.right = 1 - .92 * bump(t, 3.2, .13)
      break
    case "loading":
      f.size -= .24 * k
      f.x = k * 2 * sin(time / 5)
      f.y = k * 2 * sin(time / 3)
      break
    case "dictating":
      f.size += k * (.26 * sin(1.9 * time) + .16 * sin(3.2 * time) - .24)
      f.y = -k * 2 * (1 + sin(1.9 * time))
      break
    case "writing": {
      const pen = penPose(time)
      f.x = pen.x * k
      f.y = pen.y * k
      f.size -= .76 * k
      break
    }
    case "sending":
      f.size += k * (.06 * bump(time % 1.5, .46, .2) - .08 * bump(time % 1.5, .14, .13))
      break
    case "receiving":
      f.size += k * .14 * bump(time % 1.7, 1.14, .24)
      break
    case "notifying": {
      const pop = bump(t, .65, .23)
      f.roll = 3 * k
      f.y = -7 * pop
      f.eye += .07 * pop
      f.left = f.right = 1 - .92 * bump(t, .52, .12)
      Object.assign(f, look(t, [.52, 8, -5], [2.48, 0, 0]))
      break
    }
    case "alerting":
      f.size -= .3 * k
      f.y = 42 * k
      break
    case "dragging": {
      const lifted = rise(t, .36, .23) - rise(t, 2.12, .2)
      f.x = (-12 + 24 * rise(t, .59, 1.53)) * k
      f.y = lifted * (-18 + 2 * sin(t / 2)) + 2 * bump(t, 2.36, .12)
      f.roll = lifted * 6 * sin(t / 2.5)
      f.eye += .06 * lifted
      f.stretch += .03 * lifted - .06 * bump(t, 2.36, .12)
      f.size -= .16 * k
      f.gazeX = 6 * lifted
      break
    }
    case "bouncing": {
      const period = .62
      const height = 43
      const floor = 34
      const gravity = 8 * height / period ** 2
      const drop = Math.sqrt(2 * floor / gravity)
      const flight = (time - drop) % period
      f.y = k * (time < drop ? gravity * time ** 2 / 2
        : floor - gravity * flight * (period - flight) / 2)
      break
    }
    case "powering-down":
      f.opacity -= k * (.32 + .2 * sin(time / 4))
      f.size -= .27 * k
      break
  }
  return f
}
