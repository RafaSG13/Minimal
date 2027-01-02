/** The terminal interface of minimal. minimal starts it (`src/minimal/ui/launch.py`); it is not run by hand. */
import { createCliRenderer } from "@opentui/core"
import { createRoot } from "@opentui/react"
import { App } from "./app.tsx"
import { connect, send } from "./connection.ts"
import { load } from "./extensions.ts"
import { listen } from "./keys.ts"
import { type ToInterface, VERSION } from "./protocol.gen.ts"
import { store } from "./store.ts"

process.on("SIGINT", () => {}) // Ctrl+C while a command has the terminal is for that command
const renderer = await createCliRenderer({ exitOnCtrlC: false, exitSignals: ["SIGTERM", "SIGHUP"], openConsoleOnError: false, consoleMode: "disabled" })

async function exit(status: number) {
  renderer.destroy()
  await renderer.closed
  process.exit(status)
}

process.on("uncaughtException", (error) => {
  process.stderr.write(`${error.stack}\n`) // minimal shows it once the terminal is its own again
  void exit(1)
})

let terminal = Promise.resolve() // suspending and resuming, one after the other
function receive(message: ToInterface) {
  switch (message.type) {
    case "suspend":
      terminal = terminal.then(() => renderer.suspend()).then(() => send({ type: "suspended" }))
      break
    case "resume":
      terminal = terminal.then(() => renderer.resume())
      break
    case "terminal.write":
      process.stdout.write(message.data)
      break
    case "interfaces":
      void load(message.modules)
      break
    case "copy":
      renderer.copyToClipboardOSC52(message.text)
      break
    case "exit":
      void exit(0)
      break
    default:
      store.apply(message)
  }
}

listen(renderer)
connect(receive, () => void exit(0))
createRoot(renderer).render(<App />)
send({ type: "ready", version: VERSION })
