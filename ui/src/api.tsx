/**
 * What the `ui.tsx` of an extension imports as `minimal/ui`, besides `react` and the elements of OpenTUI (`<box>`, `<text>`…):
 *
 *     import { Card, useColors, type Drawn } from "minimal/ui"
 *
 *     export function Lanes({ agents, send }: Drawn<{ agents: Agent[] }>) { … }
 *
 * In Python, `minimal.component("Lanes", {"agents": [...]}, on_event)` puts it in a panel or a view.
 */
import type { KeyEvent } from "@opentui/core"
import { createContext, useContext } from "react"
import { useKeys as useAllKeys } from "./keys.ts"

export { isKey } from "./keys.ts"
export { Card, Lines, Pieces, Spinner, useClock, useColors, useSyntax } from "./kit.tsx"
export { Button } from "./node.tsx"
export type { Styled } from "./protocol.gen.ts"
export { Source } from "./transcript.tsx"

/** What every component gets besides the props Python gives it. */
export type Drawn<Props = object> = Props & {
  /** Have Python call the component's `on_event(ctx, value)`. */
  send: (value?: unknown) => void
  /** In a view, close it: `ctx.ui.view` returns `value`. In a panel it does nothing. */
  close: (value?: unknown) => void
  /** Columns, and in a view rows, there are to draw in. */
  width: number
  height: number | undefined
}

/** Whether the component is in a view, which has the keyboard; in a panel the prompt has it. */
export const InView = createContext(false)

/** Take the keys pressed while a view shows the component; `handler` returns whether it used the key. Esc closes the view. */
export function useKeys(handler: (key: KeyEvent) => boolean) {
  const inView = useContext(InView)
  useAllKeys("dialog", (key) => inView && handler(key))
}
