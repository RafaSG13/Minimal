/** The places around the conversation where the panels of extensions go. */
import { type ReactNode, useEffect, useState } from "react"
import { Card, useColors } from "./kit.tsx"
import { Measured, PanelContent } from "./node.tsx"
import type { Node, Placement } from "./protocol.gen.ts"
import { useStore } from "./store.ts"

/** Columns of a sidebar, unless the user chose. */
const SIDEBAR = 40

/** The panels of an area, or `otherwise` if none has anything to show. */
export function Area({ name, side, otherwise = null }: { name: string; side?: boolean; otherwise?: ReactNode }) {
  const layout = useStore((s) => s.layout)
  const panels = useStore((s) => s.panels)
  const shown = (layout?.areas[name] ?? []).flatMap((placement) => {
    const content = panels[placement.name]
    return content ? [<Panel key={placement.name} placement={placement} node={content} />] : []
  })
  if (!shown.length) return otherwise
  if (!side) return <box flexShrink={0} paddingLeft={1} paddingRight={1}>{shown}</box>
  return <scrollbox width={layout?.sidebar_width ?? SIDEBAR} flexGrow={0} flexShrink={0} focusable={false} contentOptions={{ gap: 1, paddingTop: 1, paddingRight: 1 }}>{shown}</scrollbox>
}

function Panel({ placement, node }: { placement: Placement; node: Node }) {
  const color = useColors()
  const [open, setOpen] = useState(!placement.collapsed)
  useEffect(() => setOpen(!placement.collapsed), [placement.collapsed])
  const rows = placement.height && Math.max(1, placement.height - (placement.title ? 2 : 0)) // the card is part of it
  const content = <Measured height={rows ?? undefined}>{(width) => <PanelContent panel={placement.name} node={node} width={width} />}</Measured>
  if (!placement.title) return content
  const mark = placement.collapsible ? (open ? "▾ " : "▸ ") : ""
  return (
    <Card title={<span fg={color("muted")}>{mark}{placement.title}</span>} fold={placement.collapsible ? () => setOpen(!open) : undefined}>
      {open ? content : null}
    </Card>
  )
}
