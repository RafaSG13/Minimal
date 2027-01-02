/** The keyboard: one listener that offers each key to the components that want it, in a fixed order. */
import type { CliRenderer, KeyEvent } from "@opentui/core"
import { flushSync } from "@opentui/react"
import { useEffect, useRef } from "react"

/** Who gets a key first. A component that takes it returns `true`, and the next ones do not see it. */
const ORDER = { dialog: 0, prompt: 1, transcript: 2, app: 3 }

type Handler = (key: KeyEvent) => boolean
const handlers: { place: number; run: Handler }[] = []

/** Milliseconds without a key after which the next one is no longer part of what was being typed. */
const PAUSE = 600
let lastKey = 0

/**
 * Whether to let a key through to a question that may have come up under the user's fingers: a letter of the message being
 * typed must not answer it. Make one when the question opens, and ask it about each key.
 */
export function afterTyping(now = Date.now) {
  let before = lastKey
  let typing = now() - before < PAUSE
  return () => {
    typing &&= now() - before < PAUSE
    before = now()
    return !typing
  }
}

/** Take keys while the component is mounted. */
export function useKeys(place: keyof typeof ORDER, handler: Handler) {
  const latest = useRef(handler)
  latest.current = handler
  useEffect(() => {
    const entry = { place: ORDER[place], run: (key: KeyEvent) => latest.current(key) }
    handlers.push(entry)
    handlers.sort((a, b) => a.place - b.place)
    return () => void handlers.splice(handlers.indexOf(entry), 1)
  }, [place])
}

export function listen(renderer: CliRenderer) {
  renderer.keyInput.on("keypress", (key) => {
    // Keys can come several at a time (fast typing over a slow line): each one must see what the one before it did.
    flushSync(() => {
      if (handlers.some((handler) => handler.run(key))) key.preventDefault()
    })
    lastKey = Date.now()
  })
}

/** Whether `event` is the key `name`, written as minimal does: `ctrl+b`, `shift+tab`, `escape`. */
export function isKey(event: KeyEvent, name: string) {
  const parts = name.split("+")
  const key = parts.pop()
  const pressed = event.name === "return" ? "enter" : event.name.toLowerCase()
  const shift = event.shift || (key?.length === 1 && event.name !== pressed) // some terminals send a capital instead
  return (
    pressed === key &&
    event.ctrl === parts.includes("ctrl") &&
    event.meta === (parts.includes("alt") || parts.includes("meta")) &&
    (event.super ?? false) === parts.includes("super") &&
    (shift === parts.includes("shift") || (key?.length === 1 && !parts.length))
  )
}
