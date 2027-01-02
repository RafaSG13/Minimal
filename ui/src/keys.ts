/** The keyboard: one listener that offers each key to the components that want it, in a fixed order. */
import type { CliRenderer, KeyEvent } from "@opentui/core"
import { flushSync } from "@opentui/react"
import { useEffect, useRef } from "react"

/** Who gets a key first. A component that takes it returns `true`, and the next ones do not see it. */
const ORDER = { dialog: 0, prompt: 1, transcript: 2, app: 3 }

type Handler = (key: KeyEvent) => boolean
const handlers: { place: number; run: Handler }[] = []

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
  })
}

/** Whether `event` is the key `name`, written as minimal does: `ctrl+b`, `shift+tab`, `escape`. */
export function isKey(event: KeyEvent, name: string) {
  const parts = name.split("+")
  const key = parts.pop()
  const pressed = event.name === "return" ? "enter" : event.name
  return (
    pressed === key &&
    event.ctrl === parts.includes("ctrl") &&
    event.meta === parts.includes("alt") &&
    (event.super ?? false) === parts.includes("super") &&
    (event.shift === parts.includes("shift") || (key?.length === 1 && !parts.length))
  )
}
