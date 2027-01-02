/** The conversation: what the user said, what the model answers and what its tools do. */
import type { ScrollBoxRenderable } from "@opentui/core"
import { memo, useEffect, useRef, useState } from "react"
import { Area } from "./areas.tsx"
import { send } from "./connection.ts"
import { isKey, useKeys } from "./keys.ts"
import { Card, Lines, Pieces, Spinner, useColors, useSyntax } from "./kit.tsx"
import { Drawn } from "./node.tsx"
import type { Block, CodeBody, DiffBody, LinesBody, TextBlock, ThinkingBlock, ToolBlock } from "./protocol.gen.ts"
import { store, useStore } from "./store.ts"

/** Characters of the reasoning shown while it arrives. */
const THINKING_TAIL = 500
/** Columns at each side of the conversation, and of the model's text inside it. */
const PADDING = 1
const TEXT_PADDING = 2
/** Languages by file extension, where the two differ. */
const LANGUAGES: Record<string, string> = {
  ts: "typescript", tsx: "typescript", mts: "typescript", js: "javascript", jsx: "javascript", mjs: "javascript", md: "markdown",
  py: "python", rs: "rust", sh: "bash", yml: "yaml", rb: "ruby", kt: "kotlin",
}

function counted(n: number, what: string) {
  return `${n} ${what}${n === 1 ? "" : "s"}`
}

function languageOf(path: string) {
  const extension = path.slice(path.lastIndexOf(".") + 1).toLowerCase()
  return LANGUAGES[extension] ?? extension
}

export function Transcript() {
  const color = useColors()
  const blocks = useStore((s) => s.blocks)
  const compact = useStore((s) => s.layout?.compact ?? false)
  const scroll = useRef<ScrollBoxRenderable>(null)
  useEffect(
    () =>
      store.onOrder("scroll.to", ({ id }) => {
        const box = scroll.current
        if (!box) return
        box.stickyScroll = false // stay there while the turn goes on
        box.scrollChildIntoView(`block-${id}`, { align: "start" })
      }),
    [],
  )
  /** At the end, follow it again. */
  const follow = () => {
    const box = scroll.current
    if (box) box.stickyScroll = box.scrollTop >= box.scrollHeight - box.viewport.height
  }
  useKeys("transcript", (key) => {
    const box = scroll.current
    const step = isKey(key, "pageup") ? -1 : isKey(key, "pagedown") ? 1 : 0
    if (!box || !step) return false
    box.scrollBy(step * Math.max(1, box.height - 2))
    follow()
    return true
  })
  return (
    <scrollbox
      ref={scroll} flexGrow={1} flexBasis={0} stickyScroll stickyStart="bottom" focusable={false}
      onMouseScroll={() => queueMicrotask(follow)}
      contentOptions={{ gap: compact ? 0 : 1, padding: PADDING }}
      onSizeChange={() => scroll.current && send({ type: "width", columns: scroll.current.width - 2 * (PADDING + TEXT_PADDING) - 1 })}
      verticalScrollbarOptions={{ trackOptions: { foregroundColor: color("border"), backgroundColor: color("background") } }}
    >
      <Area name="header" otherwise={<Header />} />
      {blocks.map((block) => <Entry key={block.id} block={block} />)}
    </scrollbox>
  )
}

function Header() {
  const color = useColors()
  const header = useStore((s) => s.header)
  if (!header) return null
  const align = { left: "flex-start", center: "center", right: "flex-end" } as const
  return (
    <box flexShrink={0} alignItems={align[header.align]}>
      {header.logo ? (
        <>
          {header.logo.map((row, y) => <text key={y} wrapMode="none">{row.map(([char, fg, bg], x) => <span key={x} fg={fg ? color(fg) : undefined} bg={bg ? color(bg) : undefined}>{char}</span>)}</text>)}
          <text fg={color("dim")}>v{header.version}</text>
        </>
      ) : (
        <>
          <text wrapMode="none"><span fg={color("muted")}>─●─  </span><strong fg={color("accent")}>m i n i m a l</strong><span fg={color("accent")}> ▌</span><span fg={color("muted")}>  ─●─</span></text>
          <text wrapMode="none" fg={color("muted")}>{"     bare by default. yours by config. "}<span fg={color("dim")}>v{header.version}</span></text>
        </>
      )}
    </box>
  )
}

const Entry = memo(function Entry({ block }: { block: Block }) {
  const color = useColors()
  const mark = useStore((s) => s.marks.get(block.id))
  return (
    <box id={`block-${block.id}`} flexShrink={0} {...(mark === undefined ? {} : { border: ["left"], borderStyle: "heavy", borderColor: color("accent") })}>
      {mark ? <text fg={color("accent")}>{mark}</text> : null}
      <Body block={block} />
    </box>
  )
})

/** What the model wrote; once it is finished, with the parts extensions drew in their place. */
function Text({ block }: { block: TextBlock }) {
  const color = useColors()
  const style = useSyntax()
  const parts = useStore((s) => s.parts.get(block.id)) ?? [block.text]
  return (
    <box paddingLeft={TEXT_PADDING} paddingRight={TEXT_PADDING} gap={1}>
      {parts.map((part, i) =>
        typeof part === "string" ? (
          <markdown key={i} content={part} streaming={!block.done} syntaxStyle={style} fg={color("foreground")} conceal tableOptions={{ style: "columns" }} />
        ) : (
          <box key={i}>{Array.isArray(part) ? <Lines lines={part} /> : <Drawn node={part} />}</box>
        ),
      )}
    </box>
  )
}

function Body({ block }: { block: Block }) {
  const color = useColors()
  switch (block.kind) {
    case "user":
      return (
        <box border={["left"]} borderStyle="heavy" borderColor={color("accent")} paddingLeft={1}>
          <text fg={color("accent")}>{block.text}</text>
          {block.steered ? <text fg={color("dim")}>sent while it worked</text> : null}
          {block.notes.map((note, i) => <text key={i} fg={color("muted")}>{note}</text>)}
        </box>
      )
    case "text":
      return <Text block={block} />
    case "thinking":
      return <Thinking block={block} />
    case "tool":
      return <Tool block={block} />
    case "output":
      return <text paddingLeft={2} fg={color("muted")}>{block.text.trimEnd()}</text>
    case "warning":
      return <text paddingLeft={2} fg={color("muted")}><span fg={color("warning")}>⚠ </span>{block.text.trimEnd()}</text>
    case "error":
      return <text paddingLeft={2} fg={color("error")}>✘ {block.text.trimEnd()}</text>
  }
}

function Thinking({ block }: { block: ThinkingBlock }) {
  const color = useColors()
  const [open, setOpen] = useState(false)
  const text = block.text.trim()
  if (!block.done) {
    const tail = text.length > THINKING_TAIL ? `…${text.slice(-THINKING_TAIL)}` : text
    return <box paddingLeft={2}><text fg={color("muted")}>Thinking…</text><text fg={color("dim")}>{tail}</text></box>
  }
  return (
    <box paddingLeft={2} onMouseDown={() => setOpen(!open)}>
      <text fg={color("dim")}>{open ? "▾" : "▸"} thought · {counted(text.split(/\s+/).length, "word")}</text>
      {open ? <text fg={color("dim")}>{text}</text> : null}
    </box>
  )
}

function Tool({ block }: { block: ToolBlock }) {
  const color = useColors()
  const limit = useStore((s) => s.layout?.preview_lines ?? 8)
  const [open, setOpen] = useState(false)
  const icon = {
    writing: <Spinner fg={color("warning")} />,
    running: <Spinner fg={color("warning")} />,
    ok: <span fg={color("success")}>✔</span>,
    error: <span fg={color("error")}>✘</span>,
  }[block.state]
  const title = <>{icon} <Pieces line={block.title} /></>
  const body = block.body
  const quiet = block.quiet ?? false
  if (body?.kind === "drawn") return <box paddingLeft={1}><Card title={title}><Drawn node={body.node} /></Card></box>
  if (!body || (quiet && !open)) {
    const size = body && "total" in body ? ` · ${counted(body.total, "line")}` : ""
    return <box paddingLeft={2} onMouseDown={body ? () => setOpen(true) : undefined}><text wrapMode="none" truncate fg={color("muted")}>{title}{size}</text></box>
  }
  const { total } = body
  const more = total - limit
  const right = body.kind === "diff" ? <Counts diff={body.diff} /> : more > 0 || quiet ? (open ? "click to fold" : `${total} lines`) : undefined
  return (
    <box paddingLeft={1} onMouseDown={more > 0 || quiet ? () => setOpen(!open) : undefined}>
      <Card title={title} right={right}>
        {body.kind === "lines" ? <LinesView body={body} limit={open ? Infinity : limit} /> : <Source body={body} limit={open ? Infinity : limit} />}
      </Card>
    </box>
  )
}

/** Lines a unified diff takes on the screen: all but its two headers and the `@@` ones. */
function rowsOf(diff: string) {
  return diff.trimEnd().split("\n").slice(2).filter((line) => !line.startsWith("@@")).length
}

function Counts({ diff }: { diff: string }) {
  const color = useColors()
  const lines = diff.split("\n").slice(2)
  const added = lines.filter((line) => line.startsWith("+")).length
  const removed = lines.filter((line) => line.startsWith("-")).length
  return <><span fg={color("diff_added")}>+{added}</span> <span fg={color("diff_removed")}>−{removed}</span></>
}

/** Says how many lines of something are not shown, if any. */
function More({ lines, what = "more" }: { lines: number; what?: string }) {
  const color = useColors()
  return lines > 0 ? <text fg={color("dim")}>… {lines} {what} {lines === 1 ? "line" : "lines"}</text> : null
}

function LinesView({ body, limit }: { body: LinesBody; limit: number }) {
  const shown = body.tail && Number.isFinite(limit) ? body.lines.slice(-limit) : body.lines.slice(0, limit)
  const note = <More lines={body.total - shown.length} what={body.tail ? "earlier" : "more"} />
  return <>{body.tail ? note : null}<Lines lines={shown} />{body.tail ? null : note}</>
}

export function Source({ body, limit }: { body: CodeBody | DiffBody; limit: number }) {
  const color = useColors()
  const style = useSyntax()
  const filetype = languageOf(body.path)
  if (body.kind === "diff") {
    const shown = Math.min(limit, rowsOf(body.diff))
    return (
      <>
        <diff
          diff={body.diff} view="unified" filetype={filetype} syntaxStyle={style} wrapMode="none" fg={color("foreground")} showLineNumbers={body.numbers}
          height={shown}
          lineNumberFg={color("dim")} lineNumberBg={color("background")} contextBg={color("background")}
          addedBg={color("success_bg")} removedBg={color("error_bg")} addedLineNumberBg={color("success_bg")} removedLineNumberBg={color("error_bg")}
          addedSignColor={color("diff_added")} removedSignColor={color("diff_removed")}
        />
        <More lines={body.total - shown} />
      </>
    )
  }
  const lines = body.text.split("\n")
  const shown = lines.slice(0, limit)
  return (
    <>
      <line-number fg={color("dim")} bg={color("background")} minWidth={2} paddingRight={1} lineNumberOffset={body.start - 1}>
        <code content={shown.join("\n")} filetype={filetype} syntaxStyle={style} fg={color("foreground")} wrapMode="none" />
      </line-number>
      <More lines={body.total - shown.length} />
      {body.note ? <text fg={color("dim")}>{body.note}</text> : null}
    </>
  )
}
