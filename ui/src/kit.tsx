/** The pieces the interface is made of. */
import { type CliRenderer, RGBA, SyntaxStyle, TextAttributes } from "@opentui/core"
import { useRenderer } from "@opentui/react"
import { type ReactNode, useEffect, useMemo, useState } from "react"
import type { Styled } from "./protocol.gen.ts"
import { useStore } from "./store.ts"

/** minimal's own colours, until it sends the theme. */
const BARE = { background: "#000000", foreground: "#d4d4d4", accent: "#ffffff", muted: "#8a8a8a", dim: "#5c5c5c", border: "#2a2a2a" }

const ATTRIBUTES: Record<string, number> = {
  bold: TextAttributes.BOLD,
  italic: TextAttributes.ITALIC,
  underline: TextAttributes.UNDERLINE,
  reverse: TextAttributes.INVERSE,
}
const SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

/** The colour of each name of the theme; a `#rrggbb` is itself. */
export function useColors() {
  const theme = useStore((s) => s.theme)
  return useMemo(() => {
    const colors: Record<string, string> = theme?.colors ?? BARE
    return (name: string) => (name.startsWith("#") ? name : (colors[name] ?? colors.foreground ?? BARE.foreground))
  }, [theme])
}

/** A line of `[text, style]` pieces, to put in a `<text>`. */
export function Pieces({ line }: { line: Styled }) {
  const color = useColors()
  return line.map(([text, style], i) => {
    let fg: string | undefined
    let attributes = 0
    for (const token of style.split(" ")) {
      if (token in ATTRIBUTES) attributes |= ATTRIBUTES[token]!
      else if (token) fg = color(token)
    }
    return <span key={i} fg={fg} attributes={attributes}>{text}</span>
  })
}

export function Lines({ lines }: { lines: Styled[] }) {
  const color = useColors()
  return lines.map((line, i) => <text key={i} fg={color("foreground")}>{line.length ? <Pieces line={line} /> : " "}</text>)
}

/** Redraw `fps` times a second; returns the time. */
export function useClock(fps: number, running = true) {
  const [now, tick] = useState(Date.now())
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => tick(Date.now()), 1000 / fps)
    return () => clearInterval(timer)
  }, [fps, running])
  return now
}

export function Spinner({ fg }: { fg: string }) {
  return <span fg={fg}>{SPIN[Math.floor(useClock(10) / 100) % SPIN.length]}</span>
}

/** A box with its title, and something short on the right, in its top rule. */
export function Card(props: { title: ReactNode; right?: ReactNode; fold?: () => void; children?: ReactNode }) {
  const color = useColors()
  return (
    <box flexShrink={0} width="100%">
      <box border={props.children ? true : ["top"]} borderStyle="rounded" borderColor={color("border")} minHeight={1} paddingLeft={1} paddingRight={1}>
        {props.children}
      </box>
      <box position="absolute" top={0} left={2} right={2} height={1} flexDirection="row" justifyContent="space-between" shouldFill={false} onMouseDown={props.fold}>
        <text flexShrink={1} wrapMode="none" truncate bg={color("background")}> {props.title} </text>
        {props.right ? <text flexShrink={0} wrapMode="none" fg={color("dim")} bg={color("background")}> {props.right} </text> : null}
      </box>
    </box>
  )
}

function syntax(renderer: CliRenderer, color: (name: string) => string) {
  // A theme without hues would paint every token the same white: it tells them apart by brightness instead.
  const plain = color("success") === color("accent")
  const pick = (hue: string, bright: string) => ({ fg: RGBA.fromHex(color(plain ? bright : hue)) })
  return SyntaxStyle.fromStyles(
    {
      default: { fg: RGBA.fromHex(color("foreground")) },
      keyword: pick("accent", "accent"),
      string: pick("success", "muted"),
      number: pick("warning", "accent"),
      constant: pick("warning", "accent"),
      comment: { fg: RGBA.fromHex(color("dim")), italic: true },
      function: pick("code", "accent"),
      type: pick("secondary", "foreground"),
      property: pick("foreground", "foreground"),
      operator: pick("muted", "muted"),
      punctuation: pick("muted", "muted"),
      "markup.heading": { fg: RGBA.fromHex(color("accent")), bold: true },
      "markup.strong": { fg: RGBA.fromHex(color("accent")), bold: true },
      "markup.italic": { italic: true },
      "markup.raw": { fg: RGBA.fromHex(color("code")) },
      "markup.link": { fg: RGBA.fromHex(color("accent")), underline: true },
      "markup.list": { fg: RGBA.fromHex(color("accent")) },
      "markup.quote": { fg: RGBA.fromHex(color("muted")), italic: true },
      conceal: { fg: RGBA.fromHex(color("dim")) },
    },
    renderer.nativeScene!,
  )
}

/** The highlighting of code and Markdown in the theme's colours. */
export function useSyntax() {
  const renderer = useRenderer()
  const color = useColors()
  return useMemo(() => {
    let style = styles.get(color)
    if (!style) styles.set(color, (style = syntax(renderer, color)))
    return style
  }, [renderer, color])
}
const styles = new WeakMap<(name: string) => string, SyntaxStyle>()
