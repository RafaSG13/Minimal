/** The prompt: a text box that grows, with history, completions and pictures. */
import { decodePasteBytes, type KeyEvent, type TextareaRenderable } from "@opentui/core"
import { usePaste } from "@opentui/react"
import { useEffect, useRef, useState } from "react"
import { send } from "./connection.ts"
import { isKey, useKeys } from "./keys.ts"
import { useClock, useColors } from "./kit.tsx"
import type { Completions } from "./protocol.gen.ts"
import { store, useStore } from "./store.ts"

/** Completions shown at once. */
const ROWS = 8
/** Messages waiting to be sent that are listed; more are counted. */
const QUEUED = 3
const NEWLINES = ["shift+enter", "alt+enter", "ctrl+j", "linefeed"]

/** The index in `text` of its character number `n`: minimal counts characters, JavaScript UTF-16 units. */
function indexOf(text: string, n: number) {
  return [...text].slice(0, n).join("").length
}

export function Composer({ hidden }: { hidden: boolean }) {
  const color = useColors()
  const layout = useStore((s) => s.layout)
  const history = useStore((s) => s.history)
  const box = useRef<TextareaRenderable>(null)
  const [found, setPopup] = useState<Completions | null>(null)
  const [selected, setSelected] = useState(0)
  const applied = useRef(false) // Tab put a completion in the text: Enter does not apply another
  const asked = useRef(0)
  const seen = useRef("") // the text and cursor last looked at
  const fitting = found?.id === asked.current ? found : null // else the text has changed since
  const popup = fitting?.items.length ? fitting : null
  const walk = useRef<{ at: number; draft: string } | null>(null) // while walking the history

  const cursor = () => {
    const editor = box.current!
    return editor.editBuffer.cellOffsetToStringIndex(editor.cursorOffset)
  }
  /** Close the list; the rest of the command stays offered. */
  const close = () => {
    setPopup((popup) => popup && { ...popup, items: [] })
    applied.current = false
  }
  /** Look at what was typed: tell minimal, and ask it what completes it. */
  const changed = () => {
    const editor = box.current
    if (!editor) return
    const text = editor.plainText
    const at = cursor()
    const now = `${at}:${text}`
    if (now === seen.current) return
    if (seen.current.slice(seen.current.indexOf(":") + 1) !== text) send({ type: "draft.changed", text })
    seen.current = now
    applied.current = false
    asked.current += 1
    if (text) send({ type: "complete", id: asked.current, text, cursor: [...text.slice(0, at)].length })
    else close()
  }
  /** Replace the text without asking for completions of it. */
  const put = (text: string, at = text.length) => {
    const editor = box.current!
    asked.current += 1
    seen.current = `${at}:${text}`
    editor.replaceText(text)
    editor.cursorOffset = editor.editBuffer.stringIndexToCellOffset(at)
    send({ type: "draft.changed", text })
  }
  const apply = () => {
    const item = popup?.items[selected]
    if (!popup || item === undefined) return
    const text = box.current!.plainText
    const start = indexOf(text, popup.start)
    put(text.slice(0, start) + item + text.slice(indexOf(text, popup.end)), start + item.length)
    setPopup({ ...popup, id: asked.current, end: popup.start + [...item].length, ghost: "" })
  }
  const enter = () => {
    if (popup?.kind === "mention") {
      if (!applied.current) apply()
      close()
      return
    }
    let text = box.current!.plainText
    if (popup?.kind === "command" && !applied.current) text = popup.items[selected] ?? text
    close()
    if (!text.trim()) return
    walk.current = null
    put("") // at once, so what is typed next is another message; minimal sends back a command it refuses
    send({ type: "submit", text })
  }
  /** Walk the prompt history; `false` if there is nowhere to go. */
  const recall = (step: 1 | -1) => {
    const at = (walk.current?.at ?? history.length) + step
    if (at < 0) return walk.current !== null
    if (at > history.length || !history.length) return false
    const draft = walk.current?.draft ?? box.current!.plainText
    walk.current = at === history.length ? null : { at, draft }
    put(history[at] ?? draft)
    return true
  }

  const ghost = fitting?.ghost && !box.current?.plainText.includes("\n") ? fitting.ghost : ""
  const key = (event: KeyEvent) => {
    const editor = box.current
    if (hidden || !editor) return false
    if (popup) {
      const move = (step: number) => setSelected((selected + step + popup.items.length) % popup.items.length)
      if (isKey(event, "up")) return move(-1), true
      if (isKey(event, "down")) return move(1), true
      if (isKey(event, "escape")) return close(), true
      if (isKey(event, "tab")) {
        apply()
        applied.current = true
        move(1)
        return true
      }
    }
    if (isKey(event, "enter")) return enter(), true
    if (NEWLINES.some((name) => isKey(event, name))) return editor.insertText("\n"), true
    if (isKey(event, "up")) return editor.visualCursor.visualRow + editor.scrollY === 0 && recall(-1)
    if (isKey(event, "down")) return editor.visualCursor.visualRow + editor.scrollY >= editor.virtualLineCount - 1 && recall(1)
    if (ghost && (isKey(event, "right") || isKey(event, "tab"))) return editor.insertText(ghost), true
    if (isKey(event, "ctrl+v")) return send({ type: "paste", text: null }), true
    if (isKey(event, "ctrl+c") && editor.plainText) return put(""), close(), true
    if (isKey(event, "ctrl+d") && !editor.plainText) return send({ type: "quit" }), true
    if (isKey(event, "ctrl+p")) return send({ type: "key", id: "palette" }), true
    return false
  }
  useKeys("prompt", key)
  usePaste((event) => {
    if (hidden) return
    const text = decodePasteBytes(event.bytes)
    if (!/^\s*(\/|~|'|"|file:\/\/)/.test(text) || text.trim().includes("\n")) return
    event.preventDefault() // maybe a dropped picture: minimal looks, and sends the text back if it is not
    send({ type: "paste", text })
  })
  useEffect(() => {
    const stop = [
      store.onOrder("draft", ({ text, how }) => {
        const editor = box.current
        if (!editor) return
        walk.current = null
        if (how === "insert") editor.insertText(text)
        else put(how === "append" ? editor.plainText + text : text)
      }),
      store.onOrder("completions", (answer) => {
        setPopup(answer)
        setSelected(0)
      }),
    ]
    return () => stop.forEach((end) => end())
  }, [])

  const glyph = layout?.prompt_glyph ?? "❯"
  const first = Math.max(0, selected - ROWS + 1)
  return (
    <box flexShrink={0} visible={!hidden}>
      <Queued />
      {popup?.items.slice(first, first + ROWS).map((item, i) => {
        const on = first + i === selected
        return (
          <text key={item} paddingLeft={2} wrapMode="none" fg={color(on ? "accent" : "muted")}>
            {on ? "▸ " : "  "}{on ? <strong>{item}</strong> : item}<span fg={color("dim")}>{popup.notes[first + i] ? `  ${popup.notes[first + i]}` : ""}</span>
          </text>
        )
      })}
      <box flexShrink={0}>
        <box border borderStyle="rounded" borderColor={color("dim")} flexDirection="row" paddingLeft={1} paddingRight={1}>
          <text flexShrink={0} fg={color("accent")}>{glyph} </text>
          <box flexGrow={1} flexShrink={1}>
            <textarea
              ref={box} focused={!hidden} minHeight={1} maxHeight={layout?.composer_lines ?? 8} wrapMode="word"
              placeholder={layout?.placeholder ?? ""} placeholderColor={color("dim")} textColor={color("foreground")} focusedTextColor={color("foreground")}
              backgroundColor={color("background")} focusedBackgroundColor={color("background")} cursorColor={color("accent")}
              selectionBg={color("selection")} onContentChange={changed} onCursorChange={changed}
            />
            {ghost ? <text position="absolute" top={0} left={Bun.stringWidth(box.current?.plainText ?? "")} fg={color("dim")}>{ghost}</text> : null}
          </box>
        </box>
        <Working />
      </box>
    </box>
  )
}

/** In the top rule of the prompt while something runs: for how long, and what it says it is doing. */
function Working() {
  const color = useColors()
  const activity = useStore((s) => s.activity)
  const now = useClock(1, activity.busy)
  if (!activity.busy) return null
  const seconds = Math.max(0, Math.floor((now - activity.since) / 1000))
  const time = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`
  return (
    <text position="absolute" top={0} left={2} right={2} height={1} wrapMode="none" truncate bg={color("background")} fg={color("warning")}>
      {activity.interrupting ? " interrupting… " : ` working · ${time} `}
      <span fg={color("dim")}>{[activity.progress, activity.turn && !activity.interrupting ? "esc interrupts" : ""].filter(Boolean).map((part) => `· ${part} `).join("")}</span>
    </text>
  )
}

function Queued() {
  const color = useColors()
  const queued = useStore((s) => s.activity.queued)
  return queued.slice(0, QUEUED + 1).map((message, i) => (
    <text key={i} paddingLeft={2} wrapMode="none" truncate fg={color("dim")}>
      {i < QUEUED ? `queued: ${message.trim().replace(/\n.*/s, " …")}` : `queued: … and ${queued.length - QUEUED} more`}
    </text>
  ))
}
