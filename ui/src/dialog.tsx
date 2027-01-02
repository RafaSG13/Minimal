/** Questions to the user, in the place of the prompt so the conversation stays in view. */
import type { InputRenderable, KeyEvent, ScrollBoxRenderable } from "@opentui/core"
import { useTerminalDimensions } from "@opentui/react"
import { createContext, type ReactNode, useContext, useEffect, useRef, useState } from "react"
import { InView } from "./api.tsx"
import { send } from "./connection.ts"
import { afterTyping, isKey, useKeys } from "./keys.ts"
import { Lines, useColors } from "./kit.tsx"
import { Measured, PanelContent, widthOf } from "./node.tsx"
import type { DialogOpen, Option } from "./protocol.gen.ts"
import { store, useStore } from "./store.ts"

type Props = { dialog: DialogOpen; answer: (value: unknown) => void }

/** Whether the dialog is the one on top: the others are hidden, as they were left, and get no keys. */
const OnTop = createContext(true)

function useDialogKeys(handler: (key: KeyEvent) => boolean) {
  const top = useContext(OnTop)
  useKeys("dialog", (key) => top && handler(key))
}

export function Dialog({ dialog, top }: { dialog: DialogOpen; top: boolean }) {
  const place = dialog.kind === "view" ? ({ position: "absolute", top: 0, left: 0, zIndex: 1 } as const) : { flexShrink: 0 }
  return <OnTop value={top}><box {...place} visible={top}><Kind dialog={dialog} /></box></OnTop>
}

function Kind({ dialog }: { dialog: DialogOpen }) {
  const answer = (value: unknown) => {
    send({ type: "dialog.answer", id: dialog.id, value })
    store.closeDialog(dialog.id)
  }
  useDialogKeys((key) => {
    const cancel = isKey(key, "escape") || isKey(key, "ctrl+c")
    if (cancel) answer(null)
    return cancel
  })
  switch (dialog.kind) {
    case "text":
      return <Ask dialog={dialog} answer={answer} />
    case "view":
      return <View dialog={dialog} answer={answer} />
    case "overlay":
      return <Overlay dialog={dialog} answer={answer} />
    case "ask":
    case "permission":
      return <Question dialog={dialog} answer={answer} />
    default:
      return <Choice dialog={dialog} answer={answer} />
  }
}

function Frame({ title, keys, children }: { title: string; keys: string; children: ReactNode }) {
  const color = useColors()
  return (
    <box flexShrink={0} border borderStyle="rounded" borderColor={color("accent")} paddingLeft={1} paddingRight={1} bottomTitle={` ${keys} `} bottomTitleAlignment="right">
      <text fg={color("accent")}>{title}</text>
      {children}
    </box>
  )
}

/** A yes or no, or whether a tool may run: one key each. */
function Question({ dialog, answer }: Props) {
  const color = useColors()
  const { rule, saved_in: file } = dialog
  const options: [key: string, label: string, value: unknown][] =
    dialog.kind === "ask"
      ? [["y", "yes", true], ["n", "no", false]]
      : [
          ["y", "yes, once", "once"],
          ...(rule ? [["s", `yes, and allow ${rule} in this session`, "session"] satisfies [string, string, unknown]] : []),
          ...(rule && file ? [["a", `yes, and always allow ${rule} (saved in ${file})`, "always"] satisfies [string, string, unknown]] : []),
          ["n", "no", "deny"],
        ]
  const [selected, setSelected] = useState(0)
  const [meant] = useState(() => afterTyping())
  useDialogKeys((key) => {
    if (!meant()) return true
    const pressed = options.find(([name]) => isKey(key, name))
    if (pressed) answer(pressed[2])
    else if (isKey(key, "enter")) answer(options[selected]![2])
    else if (isKey(key, "up")) setSelected((selected - 1 + options.length) % options.length)
    else if (isKey(key, "down") || isKey(key, "tab")) setSelected((selected + 1) % options.length)
    else return false
    return true
  })
  return (
    <Frame title={dialog.title} keys="↑↓ enter · esc no">
      {options.map(([name, label, value], i) => (
        <text key={name} fg={color(i === selected ? "accent" : "muted")} onMouseDown={() => answer(value)}>{i === selected ? "▸ " : "  "}<strong>{name}</strong>  {label}</text>
      ))}
    </Frame>
  )
}

function Ask({ dialog, answer }: Props) {
  const color = useColors()
  const input = useRef<InputRenderable>(null)
  useDialogKeys((key) => {
    if (!isKey(key, "enter")) return false
    answer(input.current?.value ?? "")
    return true
  })
  return (
    <Frame title={dialog.title} keys="enter · esc cancels">
      <box flexDirection="row"><text fg={color("accent")}>❯ </text><Input ref={input} /></box>
    </Frame>
  )
}

function Input({ ref, onInput }: { ref?: React.Ref<InputRenderable>; onInput?: (value: string) => void }) {
  const color = useColors()
  const top = useContext(OnTop)
  return (
    <input
      ref={ref} flexGrow={1} focused={top} onInput={onInput} textColor={color("foreground")} focusedTextColor={color("foreground")}
      backgroundColor={color("background")} focusedBackgroundColor={color("background")} cursorColor={color("accent")}
    />
  )
}

/** Whether the letters of `query` are in `text`, in order; lower is a better match, `-1` none. */
export function score(query: string, text: string) {
  const low = text.toLowerCase()
  const at = low.indexOf(query)
  if (at >= 0) return at ? 1 : 0
  let from = 0
  for (const letter of query) {
    from = low.indexOf(letter, from) + 1
    if (!from) return -1
  }
  return 2
}

/** The options every word of `query` matches, the best first. */
export function matching(options: Option[], query: string) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  return options
    .flatMap((option) => {
      const scores = words.map((word) => score(word, `${option.label} ${option.detail ?? ""}`))
      return scores.includes(-1) ? [] : [{ option, rank: scores.reduce((total: number, s) => total + s, 0) }]
    })
    .sort((a, b) => a.rank - b.rank)
    .map(({ option }) => option)
}

/** Pick one option, or tick several. */
function Choice({ dialog, answer }: Props) {
  const color = useColors()
  const { height, width } = useTerminalDimensions()
  const preview = useStore((s) => s.preview)
  const options = dialog.options ?? []
  const many = dialog.kind === "choose_many"
  const filter = dialog.filter ?? dialog.kind === "pick"
  const [query, setQuery] = useState("")
  const [selected, setSelected] = useState(0)
  const [ticked, setTicked] = useState<Record<string, boolean>>(() => Object.fromEntries(options.map((o) => [o.value, o.checked ?? false])))
  const shown = query ? matching(options, query) : options
  const current = shown[Math.min(selected, shown.length - 1)]
  useEffect(() => {
    if (dialog.follow && current) send({ type: "dialog.highlight", id: dialog.id, value: current.value })
  }, [current?.value])
  const rows = Math.max(4, Math.floor(height / 2) - 4)
  const take = (option: Option | undefined) => {
    if (!option) return
    if (many) setTicked({ ...ticked, [option.value]: !ticked[option.value] })
    else answer(option.value)
  }
  useDialogKeys((key) => {
    const move = (step: number) => setSelected(Math.max(0, Math.min(shown.length - 1, selected + step)))
    if (isKey(key, "up")) move(-1)
    else if (isKey(key, "down")) move(1)
    else if (isKey(key, "pageup")) move(-rows)
    else if (isKey(key, "pagedown")) move(rows)
    else if (isKey(key, "enter")) many ? answer(options.filter((o) => ticked[o.value]).map((o) => o.value)) : take(current)
    else if (many && isKey(key, "space")) take(current)
    else return false
    return true
  })
  const first = Math.max(0, Math.min(selected - Math.floor(rows / 2), shown.length - rows))
  const side = preview && preview.value === current?.value && width >= 80 ? preview.text : null
  return (
    <Frame title={dialog.title} keys={many ? "space ticks · enter applies · esc cancels" : "↑↓ enter · esc cancels"}>
      {filter ? <box flexDirection="row"><text fg={color("accent")}>❯ </text><Input onInput={(value) => { setQuery(value); setSelected(0) }} /></box> : null}
      <box flexDirection="row" columnGap={2}>
        <box flexGrow={1} flexShrink={1} flexBasis={0}>
          {shown.slice(first, first + rows).map((option, i) => {
            const on = option === current
            return (
              <text key={option.value} wrapMode="none" fg={color(on ? "accent" : "muted")} onMouseDown={() => { setSelected(first + i); take(option) }}>
                {on ? "▸ " : "  "}{many ? (ticked[option.value] ? "☑ " : "☐ ") : ""}
                {option.swatch ? <>{option.swatch.map((swatch, n) => <span key={n} fg={swatch}>█</span>)}{"  "}</> : null}
                {option.label}<span fg={color("dim")}>{option.detail ? `  ${option.detail}` : ""}</span>
              </text>
            )
          })}
          {shown.length ? null : <text fg={color("dim")}>nothing matches</text>}
          {shown.length > rows ? <text fg={color("dim")}>{`  ${Math.min(selected, shown.length - 1) + 1} of ${shown.length}`}</text> : null}
        </box>
        {side === null ? null : <box width="50%" maxHeight={rows} overflow="hidden" border={["left"]} borderColor={color("border")} paddingLeft={1}><text fg={color("foreground")}>{side}</text></box>}
      </box>
    </Frame>
  )
}

/** What an extension fills the screen with (`ctx.ui.view`). */
function View({ dialog, answer }: Props) {
  const color = useColors()
  const { width, height } = useTerminalDimensions()
  const scroll = useRef<ScrollBoxRenderable>(null)
  const name = dialog.panel ?? ""
  const node = useStore((s) => s.panels[name])
  useDialogKeys((key) => {
    const step = { up: -1, down: 1, pageup: 2 - height, pagedown: height - 2 }[key.name]
    if (step === undefined || !scroll.current) return false
    scroll.current.scrollBy(step)
    return true
  })
  const content = node ? <PanelContent panel={name} node={node} width={width - 4} height={height - 2} close={(value = null) => answer(value)} /> : null
  return (
    <box
      width={width} height={height} backgroundColor={color("background")} paddingLeft={1} paddingRight={1}
      border borderStyle="rounded" borderColor={color("border")} title={dialog.title ? ` ${dialog.title} ` : undefined} bottomTitle=" esc closes " bottomTitleAlignment="right"
    >
      <InView value={useContext(OnTop)}>
        {node?.kind === "component" ? content : <scrollbox ref={scroll} flexGrow={1} focusable={false}>{content}</scrollbox>}
      </InView>
    </box>
  )
}

function Overlay({ dialog, answer }: Props) {
  const { height } = useTerminalDimensions()
  const scroll = useRef<ScrollBoxRenderable>(null)
  const lines = dialog.lines ?? []
  const rowsIn = (width: number) => lines.reduce((n, line) => n + Math.max(1, Math.ceil(widthOf(line) / width)), 0)
  useDialogKeys((key) => {
    const box = scroll.current
    if (!box) return false
    if (isKey(key, "q") || isKey(key, "enter")) answer(null)
    else if (isKey(key, "up") || isKey(key, "k")) box.scrollBy(-1)
    else if (isKey(key, "down") || isKey(key, "j")) box.scrollBy(1)
    else if (isKey(key, "pageup")) box.scrollBy(-box.height)
    else if (isKey(key, "pagedown")) box.scrollBy(box.height)
    else if (isKey(key, "home")) box.scrollTo(0)
    else if (isKey(key, "end")) box.scrollTo(Infinity)
    else return false
    return true
  })
  return <Frame title={dialog.title} keys="↑↓ scroll · esc closes"><Measured>{(width) => <scrollbox ref={scroll} height={Math.min(rowsIn(width - 1), height - 8)} focusable={false}><Lines lines={lines} /></scrollbox>}</Measured></Frame>
}
