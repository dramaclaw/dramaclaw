// SPDX-License-Identifier: Elastic-2.0
import { bump, type Pose } from "./pose"

export type PikoBotCue = "lift" | "tilt" | "nod" | "glance" | "wink"

/** A single gesture with a readable early silhouette at chat-icon sizes. */
export function applyOpeningCue(pose: Pose, time: number, cue: PikoBotCue): Pose {
  const amount = bump(time, .32, .32)
  if (!amount) return pose
  switch (cue) {
    case "lift":
      return { ...pose, y: pose.y - 15 * amount, stretch: pose.stretch + .1 * amount }
    case "tilt":
      return { ...pose, roll: pose.roll - 20 * amount, x: pose.x - 8 * amount }
    case "nod":
      return { ...pose, y: pose.y + 12 * amount, stretch: pose.stretch - .14 * amount }
    case "glance":
      return { ...pose, x: pose.x + 14 * amount, gazeX: pose.gazeX + 11 * amount }
    case "wink":
      return { ...pose, left: pose.left * (1 - .93 * amount), roll: pose.roll + 14 * amount }
  }
}
