import { expect, test } from "bun:test"
import { KeyEvent } from "@opentui/core"
import { matching } from "../src/dialog.tsx"
import { isKey } from "../src/keys.ts"
import { Store } from "../src/store.ts"

const frame = () => Bun.sleep(30)

test("chunks that arrive together are one redraw, in order", async () => {
  const store = new Store()
  let redraws = 0
  store.subscribe(() => redraws++)
  store.apply({ type: "block.put", block: { kind: "text", id: 1, text: "a", done: false } })
  for (const text of ["b", "c", "d"]) store.apply({ type: "block.append", id: 1, text })
  store.apply({ type: "block.done", id: 1 })
  expect(store.snapshot().blocks).toEqual([])
  await frame()
  expect(store.snapshot().blocks).toEqual([{ kind: "text", id: 1, text: "abcd", done: true }])
  expect(redraws).toBe(1)
})

test("a block keeps its place when it is replaced, and after another is dropped", async () => {
  const store = new Store()
  const output = (id: number, text: string) => ({ type: "block.put", block: { kind: "output", id, text } }) as const
  for (const id of [1, 2, 3]) store.apply(output(id, `${id}`))
  store.apply({ type: "block.drop", id: 1 })
  store.apply(output(3, "new"))
  await frame()
  expect(store.snapshot().blocks.map((b) => "text" in b && b.text)).toEqual(["2", "new"])
})

test("the last dialog opened is on top and closing it uncovers the one below", async () => {
  const store = new Store()
  for (const id of [1, 2]) store.apply({ type: "dialog.open", id, kind: "ask", title: `${id}` })
  store.apply({ type: "dialog.close", id: 2 })
  await frame()
  expect(store.snapshot().dialogs.map((d) => d.id)).toEqual([1])
})

test("a list is filtered by every word, whole matches before scattered letters", () => {
  const options = ["reload all", "resume", "rename list", "theme"].map((label) => ({ value: label, label }))
  expect(matching(options, "re l").map((o) => o.label)).toEqual(["reload all", "rename list"])
  expect(matching(options, "rm").map((o) => o.label)).toEqual(["resume", "rename list"])
  expect(matching(options, "zz")).toEqual([])
})

test("keys are compared with their modifiers", () => {
  const key = (name: string, on: Partial<KeyEvent> = {}) =>
    new KeyEvent({ name, ctrl: false, meta: false, shift: false, option: false, sequence: "", number: false, raw: "", eventType: "press", source: "raw", ...on })
  expect(isKey(key("return"), "enter")).toBe(true)
  expect(isKey(key("return", { shift: true }), "enter")).toBe(false)
  expect(isKey(key("tab", { shift: true }), "shift+tab")).toBe(true)
  expect(isKey(key("b", { ctrl: true }), "ctrl+b")).toBe(true)
  expect(isKey(key("b"), "ctrl+b")).toBe(false)
  expect(isKey(key("y", { meta: true }), "alt+y")).toBe(true)
})
