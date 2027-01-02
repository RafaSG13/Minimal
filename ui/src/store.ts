/** What minimal told the interface to show. Messages change it; components read it with `useStore`. */
import { useSyncExternalStore } from "react"
import type { Exports } from "./extensions.ts"
import type {
  Activity,
  Block,
  BlockParts,
  Completions,
  DialogOpen,
  Draft,
  Header,
  Layout,
  Node,
  Notice,
  Status,
  Theme,
  ToInterface,
} from "./protocol.gen.ts"

/** Milliseconds between two redraws while text streams in: many chunks share one. */
const FRAME = 16
/** Milliseconds a notice stays. */
const NOTICE = 4000

export type State = {
  theme: Theme | null
  header: Header | null
  layout: Layout | null
  status: Status
  /** `since`: when what is running started, in `Date.now()` time. */
  activity: Activity & { since: number }
  blocks: readonly Block[]
  marks: ReadonlyMap<number, string>
  /** Finished texts with parts extensions drew, by block id. */
  parts: ReadonlyMap<number, BlockParts["parts"]>
  panels: Readonly<Record<string, Node | null>>
  /** The `ui.tsx` of each extension, by its id, once it is loaded; `null` if it could not be. */
  modules: Readonly<Record<string, Exports | null>>
  /** Open dialogs; the last one is on top. */
  dialogs: readonly DialogOpen[]
  /** The side pane of the `pick` dialog on top. */
  preview: { value: string; text: string } | null
  notices: readonly (Notice & { key: number })[]
  history: readonly string[]
}

/** Messages that are an order to one component, not state. */
export type Order = Draft | Completions | { type: "scroll.to"; id: number }

const START: State = {
  theme: null,
  header: null,
  layout: null,
  status: { type: "status", left: [], right: [] },
  activity: { type: "activity", busy: false, turn: false, interrupting: false, elapsed: 0, progress: null, queued: [], since: 0 },
  blocks: [],
  marks: new Map(),
  parts: new Map(),
  panels: {},
  modules: {},
  dialogs: [],
  preview: null,
  notices: [],
  history: [],
}

export class Store {
  state: State = START
  private where = new Map<number, number>() // block id -> its index in `blocks`
  private listeners = new Set<() => void>()
  private orders = new Map<Order["type"], (order: never) => void>()
  private timer: Timer | null = null
  private shown = START
  private notices = 0

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  /** The state as of the last redraw. */
  snapshot = () => this.shown

  /** Have `handler` take the orders of `type`; returns how to stop. */
  onOrder<T extends Order["type"]>(type: T, handler: (order: Extract<Order, { type: T }>) => void) {
    this.orders.set(type, handler)
    return () => void this.orders.delete(type)
  }

  apply(message: ToInterface) {
    const s = this.state
    switch (message.type) {
      case "theme":
      case "header":
      case "layout":
      case "status":
        this.set({ [message.type]: message })
        break
      case "activity":
        this.set({ activity: { ...message, since: Date.now() - message.elapsed * 1000 } })
        break
      case "panel":
        this.set({ panels: { ...s.panels, [message.name]: message.content } })
        break
      case "transcript.reset":
        this.where = new Map(message.blocks.map((block, index) => [block.id, index]))
        this.set({ blocks: message.blocks, marks: new Map(), parts: new Map() })
        break
      case "block.put": {
        const index = this.where.get(message.block.id)
        if (index === undefined) {
          this.where.set(message.block.id, s.blocks.length)
          this.set({ blocks: [...s.blocks, message.block] })
        } else this.replace(index, message.block)
        break
      }
      case "block.append":
        this.change(message.id, (block) => ("text" in block ? { ...block, text: block.text + message.text } : block))
        break
      case "block.parts":
        this.set({ parts: new Map(s.parts).set(message.id, message.parts) })
        break
      case "block.done":
        this.change(message.id, (block) => ("done" in block ? { ...block, done: true } : block))
        break
      case "block.drop": {
        const blocks = s.blocks.filter((block) => block.id !== message.id)
        this.where = new Map(blocks.map((block, index) => [block.id, index]))
        this.set({ blocks })
        break
      }
      case "marks":
        this.set({ marks: new Map(message.marks) })
        break
      case "dialog.open":
        this.set({ dialogs: [...s.dialogs, message], preview: null })
        break
      case "dialog.preview":
        if (s.dialogs.at(-1)?.id === message.id) this.set({ preview: message })
        break
      case "dialog.close":
        this.closeDialog(message.id)
        break
      case "notice":
        this.notice(message)
        break
      case "history":
        this.set({ history: message.entries })
        break
      case "draft":
      case "completions":
      case "scroll.to":
        this.flush() // the component may need the state that came before the order
        this.orders.get(message.type)?.(message as never)
        break
    }
  }

  closeDialog(id: number) {
    this.set({ dialogs: this.state.dialogs.filter((dialog) => dialog.id !== id), preview: null })
  }

  notice(notice: Omit<Notice, "type">) {
    const key = ++this.notices
    const shown = { type: "notice", ...notice, key } as const
    this.set({ notices: [...this.state.notices, shown].slice(-3) })
    setTimeout(() => this.set({ notices: this.state.notices.filter((n) => n.key !== key) }), NOTICE)
  }

  private change(id: number, change: (block: Block) => Block) {
    const index = this.where.get(id)
    if (index !== undefined) this.replace(index, change(this.state.blocks[index]!))
  }

  private replace(index: number, block: Block) {
    this.set({ blocks: this.state.blocks.with(index, block) })
  }

  set(change: Partial<State>) {
    this.state = { ...this.state, ...change }
    this.timer ??= setTimeout(() => this.flush(), FRAME)
  }

  private flush() {
    clearTimeout(this.timer ?? undefined)
    this.timer = null
    if (this.shown === this.state) return
    this.shown = this.state
    for (const listener of this.listeners) listener()
  }
}

export const store = new Store()

/** The part of the state `select` returns; the component redraws when that changes. */
export function useStore<T>(select: (state: State) => T): T {
  return useSyncExternalStore(store.subscribe, () => select(store.snapshot()))
}
