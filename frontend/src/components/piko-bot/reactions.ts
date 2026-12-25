// SPDX-License-Identifier: Elastic-2.0
import { bump, clamp, look, rest, rise, sin, tau, turn, type Pose } from "./pose"

export const reactions = [
  { id: "excited", seconds: 6 },
  { id: "surprised", seconds: 4 },
  { id: "suspicious", seconds: 7 },
  { id: "angry", seconds: 6 },
  { id: "drowsy", seconds: 8 },
  { id: "happy", seconds: 6 },
  { id: "curious", seconds: 8 },
  { id: "confused", seconds: 8 },
  { id: "bored", seconds: 9 },
  { id: "proud", seconds: 7 },
  { id: "shy", seconds: 7 },
  { id: "sad", seconds: 8 },
  { id: "laughing", seconds: 5 },
  { id: "scared", seconds: 5 },
  { id: "playful", seconds: 7 },
  { id: "celebrate", seconds: 6.2 },
] as const

type Reaction = typeof reactions[number]["id"]
const hold = (t: number, start: number, end: number) =>
  rise(t, start, .22) - rise(t, end, .22)

export function reactPose(id: Reaction, t: number): Pose {
  const f = { ...rest }
  let blink = 0
  switch (id) {
    case "excited": {
      const jump = Math.abs(sin(1.1 * t))
      f.y = 2 - 10 * jump
      f.x = 3 * sin(t / 6)
      f.roll = 7 * sin(1.1 * t)
      f.stretch = .93 + .12 * jump
      f.eye = 1.06
      f.arch = 1 - hold(t, 1.26, 3.1) - hold(t, 4.52, 5.45)
      turn(f, t, 2.35, .78)
      f.right -= .92 * bump(t, 4.95, .18)
      Object.assign(f, look(t, [.65, 6, -4], [1.9, -6, -2], [3.35, 7, -4], [4.6, 0, 0]))
      break
    }
    case "surprised": {
      const startle = rise(t, .18, .14) - rise(t, .34, 1.05)
      f.x = -4 * startle
      f.y = -9 * startle
      f.stretch += .08 * bump(t, .34, .2)
      f.roll = 2 * startle * sin(1.75 * t)
      f.eye = 1.07 + .1 * startle
      f.eyeWidth = 1.15 + .14 * startle
      blink = bump(t, 2.38, .12) + bump(t, 2.72, .12)
      break
    }
    case "suspicious": {
      const glance = 1 - 2 * rise(t, 3.18, .22) + 2 * rise(t, 6.48, .22)
      f.roll = -6 + 2 * sin(t / 7) + 4 * bump(t, 3.52, .25)
      f.x = -3 * sin(t / 7)
      f.y = 1 + sin(t / 7)
      f.gazeX = glance * 11
      f.gazeY = 2
      f.left = .55 + .18 * glance
      f.right = .55 - .18 * glance
      f.offset = -2 * glance
      f.slope = 11
      blink = bump(t, 5.47, .12)
      break
    }
    case "angry": {
      const shake = bump(t, .68, .25) + bump(t, 2.83, .25) + bump(t, 5.1, .25)
      f.roll = shake * 4.5 * sin(8 * t)
      f.y = 3 + 4 * shake
      f.stretch = .975 - .025 * shake
      f.left = f.right = .55 - .1 * shake
      f.slope = 29
      f.eyeWidth = 1.22
      f.gazeY = 2
      f.gazeX = 1.7 * sin(t / 3)
      break
    }
    case "drowsy": {
      const slump = rise(t, 2.2, 1.7) ** 2 - rise(t, 4.2, 1.5)
      const jerk = bump(t, 4.05, .15)
      f.roll = 2 * sin(t / 8) + 10 * slump - 4 * jerk
      f.y = 5 + 13 * slump - 5 * jerk + sin(t / 8)
      f.gazeY = 5
      f.stretch -= .045 * slump
      f.left = f.right = .36 - .26 * slump + .42 * jerk + .06 * sin(t / 8)
      blink = bump(t, 4.85, .14)
      break
    }
    case "happy":
      f.roll = 3 * sin(t / 6)
      f.x = 2.5 * sin(t / 6)
      f.y = -3 * Math.abs(sin(t / 3))
      f.stretch += .02 * sin(t / 3)
      f.eye = 1.05
      f.arch = 1 - hold(t, 2.45, 3.86)
      f.left -= .91 * bump(t, 3.12, .18)
      Object.assign(f, look(t, [.4, 3, -3], [2.7, -4, -2], [4.2, 0, 0]))
      break
    case "curious": {
      const peek = bump(t, 1.95, .25) + bump(t, 4.48, .25) + bump(t, 6.72, .25)
      f.roll = 10 + 6 * sin(t / 8) + 5 * peek
      f.x = 4 * sin(t / 8) + 5 * peek
      f.y = -2 + 1.5 * sin(t / 4)
      f.stretch = 1.01
      f.eye = 1.08
      f.right = .86
      f.offset = -1.5
      Object.assign(f, look(t, [.26, 9, -4], [1.7, 10, 3], [3.16, -8, 4], [4.35, 9, -4], [6, -8, -3], [7.4, 0, 0]))
      blink = bump(t, 3.1, .12)
      break
    }
    case "confused": {
      const lean = sin(t / 8)
      f.roll = 12 * lean + 3 * bump(t, 3.32, .25) - 3 * bump(t, 6.54, .25)
      f.x = 3 * lean
      f.y = 2 * lean
      f.left = .78 - .25 * lean
      f.right = .78 + .25 * lean
      f.offset = 4 * lean
      Object.assign(f, look(t, [.26, -8, -2], [1.8, 9, 4], [3.42, -7, 4], [5.15, 9, -3], [6.75, 0, 0]))
      blink = bump(t, 3.96, .12)
      break
    }
    case "bored": {
      const sigh = bump(t, 4.22, .32)
      f.roll = -3 + 4 * sin(t / 9)
      f.x = 3 * sin(t / 9)
      f.y = 5 + 1.5 * sin(t / 9) + 3 * sigh
      f.stretch = .99 + .05 * sigh
      f.left = f.right = .42
      f.eyeWidth = 1.2
      Object.assign(f, look(t, [0, -10, 5], [4, 9, 6], [8.5, 0, 0]))
      blink = bump(t, 4.24, .28)
      break
    }
    case "proud":
      f.roll = 2.5 * sin(t / 7)
      f.x = 2 * sin(t / 7)
      f.y = -4 + sin(t / 7)
      f.stretch = 1.03
      f.gazeY = -6
      f.left = f.right = .85
      f.arch = hold(t, 1.4, 3.5) + hold(t, 5.2, 6.45)
      turn(f, t, 3.8, 1.08)
      break
    case "shy":
      f.roll = -8 + 3 * sin(t / 7)
      f.x = -3 + 2 * sin(t / 7)
      f.y = 3
      f.stretch = .98
      f.eye = .95
      f.left = f.right = .82 - .46 * hold(t, 2.48, 3.6)
      Object.assign(f, look(t, [0, -9, 7], [2.2, 2, 1], [2.68, 9, 8], [5.26, -9, 7]))
      blink = bump(t, 2.6, .16) + bump(t, 5.31, .13)
      break
    case "sad":
      f.roll = 3 + 2 * sin(t / 8)
      f.x = 1.5 * sin(t / 8)
      f.y = 7 + sin(t / 8)
      f.stretch = .97
      f.left = f.right = .64
      f.slope = -23
      f.gazeY = 7
      f.gazeX = 2 * sin(t / 8)
      blink = bump(t, 3.22, .24) + bump(t, 6.82, .16)
      break
    case "laughing": {
      const laugh = sin(t * 3.2)
      f.roll = 4 * laugh
      f.x = 2 * sin(t / 2.5)
      f.y = -4.8 * Math.abs(laugh)
      f.stretch += .03 * laugh
      f.arch = 1
      f.left = f.right = .75 + .09 * laugh
      f.gazeY = -3
      break
    }
    case "scared":
      f.roll = 2 * sin(t * 6.4)
      f.x = -2 + 1.5 * sin(t * 8)
      f.y = 2 + sin(t / 5)
      f.stretch = .97
      f.eye = 1.12
      f.left = f.right = 1.05
      Object.assign(f, look(t, [.18, -10, -2], [.86, 10, 2], [1.75, -9, 2], [2.39, 10, -3], [3.1, -9, 3], [4, 9, 2], [4.73, 0, 0]))
      blink = bump(t, 3.04, .1)
      break
    case "playful":
      f.roll = 8 * sin(t / 3.5)
      f.x = 4 * sin(t / 7)
      f.y = -3 * Math.abs(sin(t * 3 / 7))
      f.stretch += .015 * sin(t * 3 / 7)
      f.eye = 1.06
      f.arch = hold(t, 1.5, 2.8) + hold(t, 5.3, 6.36)
      f.left -= .92 * bump(t, .85, .2)
      f.right -= .92 * bump(t, 4.8, .2)
      turn(f, t, 3.07, .85, -1)
      Object.assign(f, look(t, [.15, 7, -3], [1.6, -6, -2], [3.8, 8, -3], [5.2, -5, -1], [6.55, 0, 0]))
      break
    case "celebrate": {
      // Ease into a fast spin and coast to a stop before regaining balance.
      const windup = bump(t, .38, .24)
      const spin = clamp((t - .38) / 3.55)
      const turns = 1 - (1 - spin) ** 3 * (1 + 3 * spin)
      const settle = rise(t, 3.25, .68) - rise(t, 3.93, 1.7)
      f.yaw = tau * turns * 9 - .48 * windup
      f.trail = rise(spin, 0, .16) - rise(spin, .68, .27)
      f.trailAngle = tau * turns * 3
      f.roll = 360 * turns * 3 + 10 * settle * sin((t - 3.92) * 1.5)
      f.y = -2.5 * Math.abs(sin(t / 4)) - 3 * settle
      f.x = 4 * settle * sin((t - 3.9) * 2.8)
      f.eye = 1.1
      f.arch = 1 - hold(t, .38, 4.45)
      f.left = f.right = 1.1 - .46 * settle
      break
    }
  }
  f.left *= 1 - .92 * blink
  f.right *= 1 - .92 * blink
  return f
}
