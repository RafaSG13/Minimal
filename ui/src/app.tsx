/** The screen: the conversation, the prompt and the status line, and around them what extensions add. */
import { useBlur, useFocus, useRenderer, useSelectionHandler, useTerminalDimensions } from "@opentui/react"
import { Fragment, useEffect, useRef, useState } from "react"
import { Area } from "./areas.tsx"
import { Composer } from "./composer.tsx"
import { send } from "./connection.ts"
import { Dialog } from "./dialog.tsx"
import { isKey, useKeys } from "./keys.ts"
import { Pieces, useColors } from "./kit.tsx"
import type { Styled } from "./protocol.gen.ts"
import { store, useStore } from "./store.ts"
import { Transcript } from "./transcript.tsx"

/** Columns under which the sidebars make room for the conversation, until the user asks for them. */
const WIDE = 100
/** The smallest screen everything fits in. */
const SMALLEST = { width: 40, height: 10 }
/** Milliseconds in which a second Ctrl+C quits. */
const AGAIN = 2000

export function App() {
  const color = useColors()
  const renderer = useRenderer()
  const { width, height } = useTerminalDimensions()
  const layout = useStore((s) => s.layout)
  const dialogs = useStore((s) => s.dialogs)
  const dialog = dialogs.at(-1)
  const [sidebars, setSidebars] = useState<boolean | null>(null) // null: when there is room
  const interrupted = useRef(0)
  const background = color("background")
  useEffect(() => renderer.setBackgroundColor(background), [renderer, background])
  useFocus(() => send({ type: "focus", focused: true }))
  useBlur(() => send({ type: "focus", focused: false }))
  useSelectionHandler((selection) => {
    const text = selection.getSelectedText()
    if (!selection.isDragging && text.trim() && renderer.copyToClipboardOSC52(text)) store.notice({ text: "Copied", kind: "info" })
  })
  useKeys("app", (key) => {
    if (isKey(key, "ctrl+q")) send({ type: "quit" })
    else if (isKey(key, "ctrl+c")) {
      if (Date.now() - interrupted.current < AGAIN) send({ type: "quit" })
      else store.notice({ text: "Press ctrl+c again to quit", kind: "info" })
      interrupted.current = Date.now()
    } else {
      const bound = dialog ? undefined : layout?.keys.find((binding) => isKey(key, binding.key))
      if (!bound) return false
      if (bound.id === "toggle_sidebar") setSidebars(!(sidebars ?? width >= WIDE))
      else send({ type: "key", id: bound.id })
    }
    return true
  })
  if (!layout) return null
  if (width < SMALLEST.width || height < SMALLEST.height) return <text fg={color("muted")}>{`minimal needs ${SMALLEST.width}×${SMALLEST.height}; this is ${width}×${height}`}</text>
  const roomy = sidebars ?? width >= WIDE
  const sidebar = roomy && layout.sidebar !== "hidden" ? <Area key="sidebar" name="sidebar" side /> : null
  return (
    <box flexGrow={1}>
      <box flexGrow={1} flexBasis={0} flexDirection="row">
        {roomy ? <Area name="left" side /> : null}
        {layout.sidebar === "left" ? sidebar : null}
        <box flexGrow={1} flexBasis={0}>
          <Area name="top" />
          <Transcript />
          <Area name="bottom" />
          {dialogs.filter(({ kind }) => kind !== "view").map((open) => <Dialog key={open.id} dialog={open} top={open === dialog} />)}
          <Composer hidden={dialog !== undefined} />
        </box>
        {layout.sidebar === "right" ? sidebar : null}
      </box>
      <StatusLine />
      <Area name="footer" />
      {dialogs.filter(({ kind }) => kind === "view").map((open) => <Dialog key={open.id} dialog={open} top={open === dialog} />)}
      <Notices />
    </box>
  )
}

function StatusLine() {
  const color = useColors()
  const { left, right } = useStore((s) => s.status)
  const join = (segments: Styled[], between: string) => segments.map((line, i) => <Fragment key={i}>{i ? <span fg={color("dim")}>{between}</span> : null}<Pieces line={line} /></Fragment>)
  return (
    <box height={1} flexShrink={0} flexDirection="row" paddingLeft={2} paddingRight={2} columnGap={2} backgroundColor={color("status_bg")}>
      <text flexShrink={0} maxWidth="75%" wrapMode="none">{join(left, "  ")}</text>
      <box flexGrow={1} flexShrink={1} flexBasis={0} flexDirection="row" justifyContent="flex-end" overflow="hidden"><text flexShrink={1} wrapMode="none">{join(right, " · ")}</text></box>
    </box>
  )
}

function Notices() {
  const color = useColors()
  const notices = useStore((s) => s.notices)
  const tone = { info: "foreground", warning: "warning", error: "error" }
  return (
    <box position="absolute" top={1} right={2} alignItems="flex-end">
      {notices.map((notice) => <text key={notice.key} bg={color("panel")} fg={color(tone[notice.kind])}> {notice.text} </text>)}
    </box>
  )
}
