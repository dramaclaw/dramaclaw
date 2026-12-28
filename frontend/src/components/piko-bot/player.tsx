// SPDX-License-Identifier: Elastic-2.0
import { useImperativeHandle, useLayoutEffect, useRef, type Ref } from "react"
import { useReducedMotion } from "../../hooks/use-reduced-motion"
import { BotArtwork, createRig } from "./bot"
import { enter, sample, states, sustainedLoops, type Entry, type State } from "./motion"
import { applyOpeningCue, type PikoBotCue } from "./opening-cue"
import { rest, type Gaze, type Pose } from "./pose"
import styles from "./piko-bot.module.css"

export type PikoBotProps = {
  state?: State
  size?: number
  className?: string
  /** Without a label the bot decorates the adjacent status text. */
  "aria-label"?: string
  playing?: boolean
  loop?: boolean
  sustain?: boolean
  speed?: number
  openingCue?: PikoBotCue
  /** Start a new playback from the visible pose, even if the clip and cue match. */
  restartKey?: string
  /** Called once when a non-looping clip finishes. */
  onComplete?: () => void
}

export function PikoBot(props: PikoBotProps) {
  return <PikoBotPlayer {...props} />
}

export type Transport = { seek: (seconds: number) => void }

type PlayerProps = PikoBotProps & {
  ref?: Ref<Transport>
  frameId?: string
  initialEntry?: Entry | null
  getGaze?: () => Gaze | undefined
  onProgress?: (seconds: number) => void
}

// The lab uses this same player with extra transport controls. All mutable
// playback and SVG state belongs to one mounted instance.
export function PikoBotPlayer({
  state = "idle", size = 32, className, "aria-label": label,
  playing = true, loop = true, sustain = false, onComplete,
  ref, frameId, initialEntry = null, speed = 1, openingCue, restartKey, getGaze, onProgress,
}: PlayerProps) {
  const svg = useRef<SVGSVGElement>(null)
  const reduced = useReducedMotion()
  const seconds = states.find(clip => clip.id === state)!.seconds
  const sustainedLoop = loop && sustain ? sustainedLoops[state] : undefined
  const playback = useRef({
    state, openingCue, restartKey, firstCycle: true, elapsed: 0, finished: false, entry: initialEntry, pose: rest as Pose, gaze: { x: 0, y: 0 },
    draw: (_pose: Pose) => {}, onComplete, getGaze, onProgress,
  })

  function paint(p: typeof playback.current, dt: number) {
    const frame = sample(p.state, p.elapsed, p.entry)
    const pose = !reduced && p.firstCycle && p.openingCue ? applyOpeningCue(frame, p.elapsed, p.openingCue) : frame
    p.pose = pose
    const cursor = p.state !== "sleeping" && p.state !== "waking" ? p.getGaze?.() : undefined
    const g = p.gaze
    if (cursor || g.x || g.y) {
      const response = dt === 0 ? 1 : 1 - Math.exp(-dt * 17)
      g.x += ((cursor ? cursor.x * 11 - pose.gazeX : 0) - g.x) * response
      g.y += ((cursor ? cursor.y * 6 - pose.gazeY : 0) - g.y) * response
      p.draw({ ...pose, gazeX: pose.gazeX + g.x, gazeY: pose.gazeY + g.y })
    } else {
      p.draw(pose)
    }
    p.onProgress?.(p.elapsed)
  }

  useLayoutEffect(() => {
    playback.current.draw = createRig(svg.current!)
  }, [])

  // A changing callback or parent re-render must not restart the animation.
  useLayoutEffect(() => {
    Object.assign(playback.current, { onComplete, getGaze, onProgress })
  })

  useImperativeHandle(ref, () => ({
    seek(t) {
      const p = playback.current
      p.elapsed = Math.max(0, Math.min(seconds, t))
      p.finished = false
      paint(p, 0)
    },
  }), [seconds])

  useLayoutEffect(() => {
    const p = playback.current
    if (p.state !== state || p.openingCue !== openingCue || p.restartKey !== restartKey) {
      p.entry = playing && !reduced ? enter(p.pose, p.state, state, p.entry, p.elapsed) : null
      p.state = state
      p.openingCue = openingCue
      p.restartKey = restartKey
      p.firstCycle = true
      p.elapsed = 0
      p.finished = false
    }
    if (reduced) {
      p.entry = null
      p.elapsed = 0
      p.finished = false
    }
    paint(p, 0)
    if (!playing || reduced) return

    let raf = 0
    let then = performance.now()
    const tick = (now: number) => {
      const dt = Math.max(0, Math.min((now - then) / 1000, .08)) * speed
      then = now
      p.elapsed += dt
      if (sustainedLoop && p.elapsed >= sustainedLoop[1]) {
        const [start, end] = sustainedLoop
        p.elapsed = start + (p.elapsed - end) % (end - start)
        p.firstCycle = false
        p.entry = null
      } else if (p.elapsed >= seconds) {
        if (!loop) {
          p.elapsed = seconds
          p.finished = true
          paint(p, dt)
          p.onComplete?.()
          return
        }
        if (!initialEntry || p.entry !== initialEntry) {
          p.entry = enter(p.pose, state, state)
        }
        p.elapsed = 0
        p.firstCycle = false
        p.finished = false
      }
      paint(p, dt)
      raf = requestAnimationFrame(tick)
    }
    const sync = () => {
      cancelAnimationFrame(raf)
      then = performance.now()
      if (!document.hidden && (loop || !p.finished)) raf = requestAnimationFrame(tick)
    }
    sync()
    document.addEventListener("visibilitychange", sync)
    return () => {
      cancelAnimationFrame(raf)
      document.removeEventListener("visibilitychange", sync)
    }
  }, [state, seconds, playing, loop, sustainedLoop, reduced, speed, openingCue, restartKey, initialEntry])

  return <svg ref={svg} viewBox="0 0 150 150" width={size} height={size}
    className={[styles.bot, className].filter(Boolean).join(" ")}
    role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
    <BotArtwork frameId={frameId} />
  </svg>
}
