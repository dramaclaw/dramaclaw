// SPDX-License-Identifier: Elastic-2.0
import { describe, expect, it } from "vitest"
import { enter, sample, sustainedLoops } from "./motion"
import { tau, transitionSeconds } from "./pose"

describe("PikoBot transitions", () => {
  const idle = sample("idle", 1)

  it("keeps the chat progress ring and writing effect visible at loop boundaries", () => {
    const progress = sustainedLoops.progress!
    const writing = sustainedLoops.writing!
    expect(progress.map(t => sample("progress", t).progress)).toEqual([1, 1])
    expect(writing.map(t => sample("writing", t).effect?.amount)).toEqual([1, 1])
    expect(sample("writing", writing[0]).x).toBeCloseTo(sample("writing", writing[1]).x)
    expect(sample("writing", writing[0]).y).toBeCloseTo(sample("writing", writing[1]).y)
  })

  it("keeps quiet changes clear and hides the face during shape changes", () => {
    const listen = enter(idle, "idle", "listening")
    expect(sample("listening", .2, listen)).toMatchObject({ yaw: 0, trail: 0 })
    const smile = enter(sample("happy", 1), "happy", "proud")
    expect(sample("proud", .2, smile)).toMatchObject({ yaw: 0, trail: 0 })
    for (const id of ["thinking", "orbit", "radar", "progress"] as const) {
      const frame = sample(id, .85, enter(idle, "idle", id))
      expect(frame.yaw).toBeCloseTo(Math.PI)
      expect(frame[id === "thinking" ? "dots" : id]).toBeGreaterThan(.5)
    }
  })

  it("turns once, lets ribbons coast, and keeps standalone clips intact", () => {
    for (const id of ["searching", "working"] as const) {
      const entry = enter(idle, "idle", id)
      const at = (t: number) => sample(id, t, entry)
      const back = at(.27)
      expect(Math.abs(back.yaw)).toBeCloseTo(Math.PI, 1)
      expect(Math.abs(at(1.25).yaw)).toBeCloseTo(tau)
      expect(Math.abs(at(1.25).trailAngle)).toBeGreaterThan(Math.abs(at(.95).trailAngle))
      expect(at(1.25).trail).toBeGreaterThan(0)
      expect(at(1.4).trail).toBe(0)
      const middle = id === "searching" ? 1.95 : 2.32
      expect(at(middle).trail).toBe(0)
      expect(sample(id, middle).trail).toBeGreaterThan(0)
      expect(at(.27)).toEqual(back)
    }
  })

  it("lets thinking dots and looping effects clear before spinning", () => {
    for (const id of ["thinking", "loading", "humming", "radar"] as const) {
      const entry = enter(sample(id, 1.5), id, "searching")
      expect(sample("searching", .18, entry).trail).toBe(0)
      const turn = sample("searching", transitionSeconds + .27, entry)
      expect(turn.effect).toBeUndefined()
      expect(turn.dots + turn.radar).toBe(0)
      expect(turn.trail).toBeGreaterThan(0)
    }
  })

  it("continues the same rotation through rapid changes", () => {
    const first = enter(idle, "idle", "searching")
    const second = enter(sample("searching", .24, first), "searching", "working", first, .24)
    const finish = enter(sample("working", .2, second), "working", "happy", second, .2)
    for (const t of [0, .12, .6, 1.1]) {
      const frame = sample("happy", t, finish)
      const uninterrupted = sample("searching", t + .44, first)
      expect(frame.yaw).toBeCloseTo(uninterrupted.yaw)
      expect(frame.trail).toBeCloseTo(uninterrupted.trail)
    }
  })
})
