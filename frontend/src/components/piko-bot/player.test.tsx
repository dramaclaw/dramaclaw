// SPDX-License-Identifier: Elastic-2.0
import { StrictMode } from "react"
import { act, cleanup, render } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { PikoBot } from "./index"

beforeEach(() => vi.useFakeTimers())
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function advance(ms: number) {
  act(() => { vi.advanceTimersByTime(ms) })
}

it("isolates resources, playback, and accessibility across instances", () => {
  const { container, getByRole } = render(<StrictMode>
    <PikoBot state="working" size={24} aria-label="Working" />
    <PikoBot state="listening" playing={false} />
  </StrictMode>)
  const [active, paused] = container.querySelectorAll("svg")
  expect(getByRole("img", { name: "Working" })).toBe(active)
  expect(active.getAttribute("width")).toBe("24")
  expect(paused.getAttribute("aria-hidden")).toBe("true")
  const ids = [...container.querySelectorAll("[id]")].map(el => el.id)
  expect(new Set(ids).size).toBe(ids.length)
  for (const svg of [active, paused]) {
    const local = [...svg.querySelectorAll("[id]")].map(el => el.id)
    for (const el of svg.querySelectorAll("[clip-path], [fill^='url']")) {
      const url = el.getAttribute("clip-path") ?? el.getAttribute("fill")!
      expect(local).toContain(url.slice(5, -1))
    }
  }
  const a = active.innerHTML, b = paused.innerHTML
  advance(250)
  expect(active.innerHTML).not.toBe(a)
  expect(paused.innerHTML).toBe(b)
})

it("continues a turn after pausing and cancels playback when hidden or unmounted", () => {
  const { container, rerender, unmount } = render(<PikoBot />)
  rerender(<PikoBot state="searching" />)
  advance(250)
  const ribbons = container.querySelector("[data-belts]")!
  expect(ribbons.getAttribute("visibility")).toBe("visible")
  rerender(<PikoBot state="searching" playing={false} />)
  const frame = container.innerHTML
  advance(2000)
  expect(container.innerHTML).toBe(frame)
  rerender(<PikoBot state="working" />)
  expect(ribbons.getAttribute("visibility")).toBe("visible")
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true)
  document.dispatchEvent(new Event("visibilitychange"))
  expect(vi.getTimerCount()).toBe(0)
  hidden.mockReturnValue(false)
  document.dispatchEvent(new Event("visibilitychange"))
  advance(1300)
  expect(ribbons.getAttribute("visibility")).toBe("hidden")
  unmount()
  document.dispatchEvent(new Event("visibilitychange"))
  expect(vi.getTimerCount()).toBe(0)
})

it("completes only the latest one-shot clip, once", () => {
  const first = vi.fn(), second = vi.fn()
  const { rerender } = render(<PikoBot state="idle" loop={false} onComplete={first}/>)
  advance(400)
  rerender(<PikoBot state="happy" loop={false} onComplete={second}/>)
  advance(6200)
  document.dispatchEvent(new Event("visibilitychange"))
  advance(500)
  expect(first).not.toHaveBeenCalled()
  expect(second).toHaveBeenCalledTimes(1)
  expect(vi.getTimerCount()).toBe(0)
})

it("restarts the same clip and cue from the visible pose at a new send", () => {
  const onComplete = vi.fn()
  const { container, rerender } = render(<PikoBot state="listening" openingCue="nod" loop={false} onComplete={onComplete} />)
  advance(650)
  const head = container.querySelector("[data-head]")!
  const previousPose = head.getAttribute("transform")
  rerender(<PikoBot state="listening" openingCue="nod" restartKey="turn-1" loop={false} onComplete={onComplete} />)
  expect(head.getAttribute("transform")).toBe(previousPose)
  advance(170)
  expect(head.getAttribute("transform")).not.toBe(previousPose)
  advance(7700)
  expect(onComplete).not.toHaveBeenCalled()
  advance(250)
  expect(onComplete).toHaveBeenCalledTimes(1)
})

it("respects reduced motion without scheduling a clock", () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  const { rerender } = render(<PikoBot state="searching" />)
  rerender(<PikoBot state="working" />)
  expect(vi.getTimerCount()).toBe(0)
})
