// SPDX-License-Identifier: Elastic-2.0
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react"
import { createRoot } from "react-dom/client"
import {
  ArrowUpFromLine, AudioWaveform, Bell, CircleAlert, Grab, Inbox, LoaderCircle,
  Mic, MoveVertical, Pencil, Power, Send, WandSparkles,
  Angry, CircleHelp, Eye, Frown, Ghost, Hand, Laugh, Meh, PartyPopper,
  Search, Sparkles, SmilePlus, Star, SunMedium, Zap, Orbit, Radar, CircleGauge,
  AudioLines, BriefcaseBusiness, Check, Columns2, Crosshair, Ear, Ellipsis, Keyboard,
  Maximize, Minimize, Moon, MoonStar, MousePointer2, Pause, Play, Repeat2, RotateCcw,
  ScanSearch, SkipBack, SkipForward, Smile, Sun, Sunrise,
} from "lucide-react"
import "../../src/index.css"
import "./lab.css"
import { StillArtwork } from "../../src/components/piko-bot/bot"
import { PikoBotPlayer, type Transport } from "../../src/components/piko-bot/player"
import styles from "../../src/components/piko-bot/piko-bot.module.css"
import { basics, enter, morphs, sample, states } from "../../src/components/piko-bot/motion"
import { products } from "../../src/components/piko-bot/product"
import { reactions } from "../../src/components/piko-bot/reactions"
import type { Gaze } from "../../src/components/piko-bot/pose"

const presentation = {
  sleeping: [MoonStar, "睡眠"], waking: [Sunrise, "苏醒"], idle: [Smile, "待机"], listening: [Ear, "倾听"], thinking: [Ellipsis, "思考"],
  searching: [ScanSearch, "搜索"], working: [BriefcaseBusiness, "工作"],
  excited: [Zap, "兴奋"], surprised: [Sparkles, "惊讶"], suspicious: [Eye, "怀疑"], angry: [Angry, "生气"], drowsy: [Moon, "困倦"],
  happy: [SunMedium, "开心"], curious: [Search, "好奇"], confused: [CircleHelp, "困惑"], bored: [Meh, "无聊"], proud: [Star, "得意"],
  shy: [Hand, "害羞"], sad: [Frown, "难过"], laughing: [Laugh, "大笑"], scared: [Ghost, "害怕"], playful: [SmilePlus, "调皮"], celebrate: [PartyPopper, "庆祝"],
  orbit: [Orbit, "轨道环绕"], radar: [Radar, "雷达扫描"], progress: [CircleGauge, "进度指示"],
  spawning: [WandSparkles, "出现"], humming: [AudioWaveform, "轻哼"], loading: [LoaderCircle, "加载"], dictating: [Mic, "听写"],
  writing: [Pencil, "书写"], sending: [Send, "发送"], receiving: [Inbox, "接收"], uploading: [ArrowUpFromLine, "上传"],
  notifying: [Bell, "通知"], alerting: [CircleAlert, "警告"], dragging: [Grab, "拖拽"], bouncing: [MoveVertical, "弹跳"], "powering-down": [Power, "关机"],
} as const
const shortcuts = "12345678ASDFGHJK"
const groups = [
  { id: "basics", label: "基础动作", clips: basics, initial: 2 },
  { id: "reactions", label: "情绪反应", clips: reactions, initial: 0 },
  { id: "morphs", label: "智能体形变", clips: morphs, initial: 0 },
  { id: "product", label: "产品交互", clips: products, initial: 0 },
].map(group => ({ ...group, start: states.indexOf(group.clips[0]) }))
const query = new URLSearchParams(location.search)
const initialGroup = groups.find(group => group.id === query.get("group")) ?? groups[0]
const requestedClip = states.findIndex(clip => clip.id === query.get("action"))
const initialIndex = requestedClip < 0 ? initialGroup.start + initialGroup.initial : requestedClip
const sizes = [24, 28, 32, 40, 48, 64]
const speeds = [.25, .5, 1, 2]
const reduce = matchMedia("(prefers-reduced-motion: reduce)")
const origin = states.find(clip => clip.id === query.get("from"))
const initialEntry = origin && !reduce.matches
  ? enter(sample(origin.id, 1.3), origin.id, states[initialIndex].id)
  : null
const fmt = (n: number) => n.toFixed(1).padStart(4, "0") + "s"

function Toggle({ label, icon, active, onClick }: {
  label: string; icon: ReactNode; active: boolean; onClick: () => void
}) {
  return <button className="toggle" role="switch" aria-checked={active} onClick={onClick}>
    {icon}{label}<span className="switch" />
  </button>
}

// Reuse one frame for all six size samples, with no extra animation clocks.
function Bot({ still = false, size }: { still?: boolean; size?: number }) {
  return <svg className={styles.bot + " bot"} aria-hidden viewBox="0 0 150 150" width={size} height={size}>
    {still ? <StillArtwork/> : <use href="#piko-frame" />}
  </svg>
}

function Lab() {
  const [index, setIndex] = useState(initialIndex)
  const activeGroup = groups.find(g => index >= g.start && index < g.start + g.clips.length)!
  const { clips: group, start } = activeGroup
  const compact = group.length > 8
  const step = useCallback((delta: number) =>
    start + (index - start + delta + group.length) % group.length, [start, index, group.length])
  const [playing, play] = useState(!reduce.matches)
  const [rate, setRate] = useState(1)
  const [auto, cycle] = useState(false)
  const [follow, track] = useState(false)
  const [guides, guide] = useState(false)
  const [compare, split] = useState(false)
  const [light, theme] = useState(false)
  const [expanded, expand] = useState(false)
  const [help, showHelp] = useState(false)
  const { id, seconds } = states[index]
  const [, label] = presentation[id]
  const scrub = useRef<HTMLInputElement>(null)
  const readout = useRef<HTMLSpanElement>(null)
  const player = useRef<Transport>(null)
  const pointer = useRef<Gaze | undefined>(undefined)

  const updateProgress = (t: number) => {
    if (!scrub.current || !readout.current) return
    scrub.current.value = String(t)
    scrub.current.style.setProperty("--progress", (t / seconds * 100) + "%")
    readout.current.textContent = fmt(t)
  }

  const replay = useCallback(() => {
    player.current?.seek(0)
    if (!reduce.matches) play(true)
  }, [])

  const choose = useCallback((i: number) => {
    cycle(false)
    if (i === index) return replay()
    setIndex(i)
    if (!reduce.matches) play(true)
  }, [index, replay])

  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key === "Escape") { showHelp(false); expand(false); return }
      if (help) return
      const key = shortcuts.indexOf(e.key.toUpperCase())
      if (key >= 0 && key < group.length && !e.repeat) choose(start + key)
      if (e.key === "r" || e.key === "R") replay()
      if (e.code === "Space" && !(e.target instanceof HTMLButtonElement && e.target.matches(":focus-visible"))) {
        e.preventDefault()
        if (!e.repeat) play(v => !v)
      }
      if (e.target instanceof HTMLInputElement) return
      if (e.key === "ArrowLeft") choose(step(-1))
      if (e.key === "ArrowRight") choose(step(1))
    }
    const pauseOnReduce = () => {
      if (reduce.matches) {
        play(false)
      }
    }
    window.addEventListener("keydown", keys)
    reduce.addEventListener("change", pauseOnReduce)
    return () => {
      window.removeEventListener("keydown", keys)
      reduce.removeEventListener("change", pauseOnReduce)
    }
  }, [choose, replay, help, group.length, start, step])

  const toggleTheme = () => {
    document.documentElement.classList.toggle("dark", light)
    theme(!light)
  }

  return <>
    <header><div className="wrap top">
      <div className="identity"><Bot still size={32}/><strong>PikoBot</strong><h1>动效实验室</h1></div>
      <div className="tools">
        <button className="shortcuts" aria-expanded={help} onClick={() => showHelp(!help)}>
          <Keyboard/>快捷键
        </button>
        <button aria-label={light ? "切换深色" : "切换浅色"} title={light ? "切换深色" : "切换浅色"} onClick={toggleTheme}>
          {light ? <Moon/> : <Sun/>}
        </button>
        {help && <>
          <div className="scrim" onClick={() => showHelp(false)} />
          <div className="help">
            {[["切换动作",compact ? `1–8 · ${shortcuts.slice(8, group.length)}` : `1 – ${group.length}`],["上一个 / 下一个","← →"],["播放 / 暂停","Space"],["重新播放","R"],["退出放大","Esc"]].map(([name,key]) =>
              <div key={name}>{name}<kbd>{key}</kbd></div>)}
          </div>
        </>}
      </div>
    </div></header>
    <main className="wrap">
      <div className="workbench">
        <section aria-label="动作预览" className={"player panel" + (expanded ? " expanded" : "")}>
          <div className="stage"
            onPointerMove={e => {
              if (!follow || e.pointerType === "touch") return
              const r = e.currentTarget.getBoundingClientRect()
              pointer.current = { x: 2 * (e.clientX - r.left) / r.width - 1, y: 2 * (e.clientY - r.top) / r.height - 1 }
            }}
            onPointerLeave={() => { pointer.current = undefined }}>
            <div className="stagebar">
              <h2 aria-live="polite"><i className={playing ? "live" : ""}/>{label}<span>{id}</span></h2>
              <div className="tools">
                <button title="原稿对照" aria-pressed={compare} onClick={() => split(!compare)}><Columns2/><span>原稿对照</span></button>
                <button title="锚点辅助线" aria-label="锚点辅助线" aria-pressed={guides} onClick={() => guide(!guides)}><Crosshair/></button>
                <button aria-label={expanded ? "退出放大" : "放大预览"} title={expanded ? "退出放大" : "放大预览"} onClick={() => expand(!expanded)}>
                  {expanded ? <Minimize/> : <Maximize/>}
                </button>
              </div>
            </div>
            <div className={"actors" + (compare ? " split" : "")}>
              {compare && <div className="actor"><Bot still/><span>原始造型</span></div>}
              <div className="actor">
                <PikoBotPlayer ref={player} state={id} frameId="piko-frame" className="bot"
                  initialEntry={initialEntry} speed={rate} playing={playing} loop={!auto}
                  getGaze={follow ? () => pointer.current : undefined}
                  onProgress={updateProgress} onComplete={() => setIndex(step(1))}/>
                {guides && <svg className="guides" viewBox="0 0 150 150" aria-label="原稿边界、中心、眼睛及底部支点">
                  <rect x="4" y="31" width="142" height="88" strokeDasharray="3 2"/>
                  <path d="M0 75H150 M75 0V150 M43 78H107"/>
                  {[[75,75],[60.5,78],[89.5,78],[75,119]].map(([x,y]) => <circle key={x+y} cx={x} cy={y} r="1.6"/>)}
                </svg>}
                {compare && <span>动态预览</span>}
              </div>
            </div>
          </div>
          <div className="transport">
            <input ref={scrub} type="range" defaultValue="0" min="0" max={seconds} step=".01" aria-label="播放进度（秒）"
              onPointerDown={() => play(false)} onInput={e => {
                play(false)
                player.current?.seek(Number(e.currentTarget.value))
              }}/>
            <div className="controls">
              <div className="playback">
                <button aria-label="重新播放" title="重新播放" onClick={replay}><RotateCcw/></button>
                <button aria-label="上一个动作" title="上一个动作" onClick={() => choose(step(-1))}><SkipBack fill="currentColor"/></button>
                <button className="play" aria-label={playing ? "暂停" : "播放"} title={playing ? "暂停" : "播放"} onClick={() => play(!playing)}>
                  {playing ? <Pause fill="currentColor"/> : <Play fill="currentColor"/>}
                </button>
                <button aria-label="下一个动作" title="下一个动作" onClick={() => choose(step(1))}><SkipForward fill="currentColor"/></button>
                <div className="elapsed"><span ref={readout}>{fmt(0)}</span> / {fmt(seconds)}</div>
              </div>
              <div className="speeds" role="group" aria-label="播放速度">
                {speeds.map(n => <button key={n} aria-pressed={rate === n} onClick={() => setRate(n)}>{n}×</button>)}
              </div>
            </div>
          </div>
        </section>
        <section className="panel list">
          <div className="groups" role="group" aria-label="动作分组">
            {groups.map(g =>
              <button key={g.id} aria-pressed={activeGroup === g}
                onClick={() => activeGroup !== g && choose(g.start + g.initial)}>
                {g.label}<span>{g.clips.length}</span>
              </button>)}
          </div>
          <div className={compact ? "rows compact" : "rows"} data-group={activeGroup.id}>
            {group.map((state, i) => {
              const [Icon, title] = presentation[state.id]
              return <button key={state.id} aria-pressed={index === start + i} onClick={() => choose(start + i)}>
                <Icon/>{title}{!compact && <span>{state.id}</span>}
                {index === start + i ? (playing ? <AudioLines/> : <Check/>) : <kbd>{shortcuts[i]}</kbd>}
              </button>
            })}
          </div>
          <div className="options">
            <Toggle icon={<Repeat2/>} label="自动轮播" active={auto} onClick={() => { cycle(!auto); if (!auto) play(true) }}/>
            <Toggle icon={<MousePointer2/>} label="视线跟随" active={follow} onClick={() => { pointer.current = undefined; track(!follow) }}/>
          </div>
        </section>
      </div>
      <section className="panel sizes">
        <h2>尺寸对照<span>实际像素 · 1:1</span></h2>
        <div className="samples">
          {sizes.map(size => <figure key={size}><Bot size={size}/><figcaption>{size} px</figcaption></figure>)}
        </div>
      </section>
    </main>
  </>
}

createRoot(document.getElementById("root")!).render(<Lab />)
