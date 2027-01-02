/** The screen: the conversation, the prompt and the status line, and around them what extensions add. */
import type { BoxRenderable } from "@opentui/core"
import { useBlur, useFocus, useRenderer, useSelectionHandler, useTerminalDimensions } from "@opentui/react"
import { Fragment, useEffect, useRef, useState } from "react"
import { Composer } from "./composer.tsx"
import { send } from "./connection.ts"
import { Dialog } from "./dialog.tsx"
import { isKey, useKeys } from "./keys.ts"
import { Card, Pieces, useColors } from "./kit.tsx"
import { PanelContent } from "./node.tsx"
import type { Node, Placement, Styled } from "./protocol.gen.ts"
import { store, useStore } from "./store.ts"
import { Transcript } from "./transcript.tsx"

const SIDEBAR = 40
/** Columns under which the sidebars make room for the conversation. */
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
  const dialog = useStore((s) => s.dialogs.at(-1))
  const [sidebars, setSidebars] = useState(true)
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
      if (bound.id === "toggle_sidebar") setSidebars(!sidebars)
      else send({ type: "key", id: bound.id })
    }
    return true
  })
  if (!layout) return null
  if (width < SMALLEST.width || height < SMALLEST.height) return <text fg={color("muted")}>{`minimal needs ${SMALLEST.width}×${SMALLEST.height}; this is ${width}×${height}`}</text>
  const roomy = sidebars && width >= WIDE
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
          {dialog ? <Dialog key={dialog.id} dialog={dialog} /> : null}
          <Composer hidden={dialog !== undefined} />
        </box>
        {layout.sidebar === "right" ? sidebar : null}
      </box>
      <StatusLine />
      <Area name="footer" />
      <Notices />
    </box>
  )
}

/** The panels of an area; nothing if none has anything to show. */
function Area({ name, side }: { name: string; side?: boolean }) {
  const layout = useStore((s) => s.layout)
  const panels = useStore((s) => s.panels)
  const shown = (layout?.areas[name] ?? []).flatMap((placement) => {
    const content = panels[placement.name]
    return content ? [<Panel key={placement.name} placement={placement} node={content} />] : []
  })
  if (!shown.length) return null
  if (!side) return <box flexShrink={0} paddingLeft={1} paddingRight={1}>{shown}</box>
  return <scrollbox width={layout?.sidebar_width ?? SIDEBAR} flexGrow={0} flexShrink={0} focusable={false} contentOptions={{ gap: 1, paddingTop: 1, paddingRight: 1 }}>{shown}</scrollbox>
}

function Panel({ placement, node }: { placement: Placement; node: Node }) {
  const color = useColors()
  const [open, setOpen] = useState(!placement.collapsed)
  const box = useRef<BoxRenderable>(null)
  const [width, setWidth] = useState(0) // what bars and tables have: known after the first layout
  const content = (
    <box ref={box} height={placement.height ?? undefined} overflow="hidden" onSizeChange={() => setWidth(box.current?.width ?? 0)}>
      {width ? <PanelContent panel={placement.name} node={node} width={width} /> : <text> </text>}
    </box>
  )
  if (!placement.title) return content
  const mark = placement.collapsible ? (open ? "▾ " : "▸ ") : ""
  return (
    <Card title={<span fg={color("muted")}>{mark}{placement.title}</span>} fold={placement.collapsible ? () => setOpen(!open) : undefined}>
      {open ? content : null}
    </Card>
  )
}

function StatusLine() {
  const color = useColors()
  const { left, right } = useStore((s) => s.status)
  const join = (segments: Styled[], between: string) => segments.map((line, i) => <Fragment key={i}>{i ? <span fg={color("dim")}>{between}</span> : null}<Pieces line={line} /></Fragment>)
  return (
    <box height={1} flexShrink={0} flexDirection="row" paddingLeft={2} paddingRight={2} columnGap={2} backgroundColor={color("status_bg")}>
      <text flexGrow={1} flexShrink={1} flexBasis={0} wrapMode="none">{join(left, "  ")}</text>
      <text flexShrink={0} wrapMode="none">{join(right, " · ")}</text>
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
