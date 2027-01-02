/** Loads the `ui.tsx` of the extensions: this program compiles and runs them, with its own React and `minimal/ui`. */
import { ensureRuntimePluginSupport } from "@opentui/react/runtime-plugin-support/configure"
import type { ElementType, ReactElement } from "react"
import { Fragment, jsx } from "react/jsx-runtime"
import * as api from "./api.tsx"
import { send } from "./connection.ts"
import type { Module } from "./protocol.gen.ts"
import { store } from "./store.ts"

/** What a `ui.tsx` exports, by name. */
export type Exports = Record<string, (props: api.Drawn<Record<string, unknown>>) => ReactElement | null>

// Bun compiles the files it loads with the development JSX, which React leaves out of its production build.
const jsxDevelopment = { Fragment, jsxDEV: (type: ElementType, props: object, key?: string) => jsx(type, props, key) }

ensureRuntimePluginSupport({
  additional: { "minimal/ui": { ...api }, "react/jsx-dev-runtime": jsxDevelopment, "@opentui/react/jsx-dev-runtime": jsxDevelopment },
})

/** Load `modules`, each from a path that is new when its content is, and forget the ones that are not among them. */
export async function load(modules: Module[]) {
  const loaded = await Promise.all(
    modules.map(async ({ id, path }) => {
      try {
        return [id, (await import(path)) as Exports] as const // an extension: only known now
      } catch (error) {
        send({ type: "problem", text: `${id}: ui.tsx: ${error instanceof Error ? error.message : error}` })
        return [id, null] as const
      }
    }),
  )
  store.set({ modules: Object.fromEntries(loaded) })
}
