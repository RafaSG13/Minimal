/** Draws the components extensions describe in Python (`minimal.api.ui`). */
import type { BoxRenderable } from "@opentui/core"
import { Component, type ReactNode, useRef, useState } from "react"
import { send } from "./connection.ts"
import { Lines, Pieces, useColors, useSyntax } from "./kit.tsx"
import type { ChartNode, ComponentNode, GridNode, Node, ProgressNode, Styled, TableNode } from "./protocol.gen.ts"
import { useStore } from "./store.ts"
import { Source } from "./transcript.tsx"

const BARS = "▁▂▃▄▅▆▇█"
/** Columns between those of a table. */
const GAP = 2

type Act = (action: string, value?: unknown) => void

type Place = { width: number; height?: number; close?: (value?: unknown) => void }

/** `node`, which the panel `panel` shows, in `width` columns; in a view, also in `height` rows, and it can be closed. */
export function PanelContent({ panel, node, ...place }: { panel: string; node: Node } & Place) {
  return <Draw node={node} {...place} act={(action, value = null) => send({ type: "action", panel, action, value })} />
}

/** `node` in the conversation, where nothing in it can be clicked. */
export function Drawn({ node }: { node: Node }) {
  return <Measured>{(width) => <Draw node={node} width={width} act={() => {}} />}</Measured>
}

/** Draws `children` once the layout says how many columns there are for them. */
export function Measured({ height, children }: { height?: number; children: (width: number) => ReactNode }) {
  const box = useRef<BoxRenderable>(null)
  const [width, setWidth] = useState(0)
  return <box ref={box} height={height} overflow="hidden" onSizeChange={() => setWidth(box.current?.width ?? 0)}>{width ? children(width) : <text> </text>}</box>
}

function Draw({ node, act, ...place }: { node: Node; act: Act } & Place) {
  const { width } = place
  const color = useColors()
  const style = useSyntax()
  switch (node.kind) {
    case "lines":
      return <Lines lines={node.lines} />
    case "column":
      return <box>{node.children.map((child, i) => <Draw key={i} node={child} {...place} act={act} />)}</box>
    case "row": {
      const share = Math.floor((width - GAP * (node.children.length - 1)) / node.children.length)
      return <box flexDirection="row" columnGap={GAP}>{node.children.map((child, i) => <box key={i} flexGrow={1} flexBasis={0}><Draw node={child} {...place} width={share} act={act} /></box>)}</box>
    }
    case "progress":
      return <Progress node={node} width={width} />
    case "chart":
      return <Chart node={node} width={width} />
    case "table":
      return <Table node={node} width={width} />
    case "button":
      return <Button label={node.label} press={() => act(node.action)} />
    case "grid":
      return <Grid node={node} act={act} />
    case "component":
      return <Custom node={node} act={act} {...place} />
    case "markdown":
      return <markdown content={node.text} syntaxStyle={style} fg={color("foreground")} conceal tableOptions={{ style: "columns" }} />
    case "code":
    case "diff":
      return <Source body={node} limit={Infinity} />
  }
}

/** A component of an extension's `ui.tsx`. */
function Custom({ node, act, width, height, close }: { node: ComponentNode; act: Act } & Place) {
  const module = useStore((s) => s.modules[node.extension])
  if (module === undefined) return null // it is loading
  if (!module) return <Failed what={`${node.extension}: its ui.tsx did not load`} />
  const Shown = module[node.name]
  const what = `${node.extension}: ${node.name}`
  if (!Shown) return <Failed what={`${what} is not exported by its ui.tsx`} />
  return (
    <Guard key={versionOf(Shown)} what={what}>
      <Shown {...node.props} width={width} height={height} close={close ?? (() => {})} send={(value) => node.action && act(node.action, value)} />
    </Guard>
  )
}

const versions = new WeakMap<object, number>()
let version = 0

/** A number that is another one for another component: after a reload, a component that failed gets a new try. */
function versionOf(component: object) {
  const known = versions.get(component) ?? ++version
  versions.set(component, known)
  return known
}

function Failed({ what }: { what: string }) {
  const color = useColors()
  return <text fg={color("error")}>✘ {what}</text>
}

/** Keeps the mistakes of an extension's component to its own place on the screen. */
class Guard extends Component<{ what: string; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error: unknown) {
    send({ type: "problem", text: `${this.props.what}: ${error instanceof Error ? error.message : error}` })
  }

  render() {
    return this.state.failed ? <Failed what={`${this.props.what} failed`} /> : this.props.children
  }
}

export function widthOf(line: Styled) {
  return line.reduce((n, [text]) => n + Bun.stringWidth(text), 0)
}

/** The full part and the empty one have different characters, so the bar reads without colour. */
function Progress({ node, width }: { node: ProgressNode; width: number }) {
  const size = Math.max(4, width - (node.label ? Bun.stringWidth(node.label) + 1 : 0))
  const full = Math.round(node.value * size)
  return <text wrapMode="none"><Pieces line={[["━".repeat(full), node.style], ["╌".repeat(size - full), "dim"], [node.label && ` ${node.label}`, "muted"]]} /></text>
}

function Chart({ node, width }: { node: ChartNode; width: number }) {
  const size = Math.max(1, width - (node.label ? Bun.stringWidth(node.label) + 1 : 0))
  const values = node.values.slice(-size)
  const low = Math.min(0, ...values)
  const range = Math.max(...values, low + Number.EPSILON) - low
  const bars = values.map((value) => BARS[Math.round(((value - low) / range) * (BARS.length - 1))]).join("")
  return <text wrapMode="none"><Pieces line={[[bars, node.style], [node.label && ` ${node.label}`, "muted"]]} /></text>
}

function Table({ node, width }: { node: TableNode; width: number }) {
  const color = useColors()
  const columns = Math.max(0, ...node.rows.map((row) => row.length))
  const sizes = Array.from({ length: columns }, (_, i) => Math.max(0, ...node.rows.map((row) => widthOf(row[i] ?? []))))
  const others = sizes.slice(1).reduce((n, size) => n + size + GAP, 0)
  const first = Math.max(1, Math.min(sizes[0] ?? 0, width - others))
  return node.rows.map((row, y) => (
    <box key={y} flexDirection="row" height={1} columnGap={GAP}>
      {row.map((cell, x) => (
        <text key={x} width={x ? sizes[x] : first} flexShrink={0} wrapMode="none" fg={color(node.header && !y ? "dim" : "foreground")}><Pieces line={cell} /></text>
      ))}
    </box>
  ))
}

export function Button({ label, press }: { label: string; press: () => void }) {
  const color = useColors()
  const [over, setOver] = useState(false)
  return (
    <box
      alignSelf="flex-start" height={1} paddingLeft={1} paddingRight={1} backgroundColor={color(over ? "accent" : "panel")}
      onMouseOver={() => setOver(true)} onMouseOut={() => setOver(false)} onMouseDown={(event) => { event.stopPropagation(); press() }}
    >
      <text fg={color(over ? "background" : "foreground")}>{label}</text>
    </box>
  )
}

function Grid({ node, act }: { node: GridNode; act: Act }) {
  const { cells, columns, action } = node
  const rows = Array.from({ length: Math.ceil(cells.length / columns) }, (_, y) => cells.slice(y * columns, (y + 1) * columns))
  return rows.map((row, y) => (
    <box key={y} flexDirection="row" height={1} columnGap={1}>
      {row.map((cell, x) => <text key={x} flexShrink={0} onMouseDown={action === null ? undefined : () => act(action, y * columns + x)}><Pieces line={cell} /></text>)}
    </box>
  ))
}
