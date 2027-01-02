/** The socket to minimal: one JSON message per line each way. */
import { Socket } from "node:net"
import { createInterface } from "node:readline"
import { FD_VARIABLE, type FromInterface, type ToInterface } from "./protocol.gen.ts"

let socket: Socket | null = null

/** Connect to the minimal that started this program. `receive` gets its messages and `closed` runs when it is gone. */
export function connect(receive: (message: ToInterface) => void, closed: () => void) {
  const fd = Number(process.env[FD_VARIABLE])
  if (!fd) throw new Error("this is the interface of minimal: run `minimal`")
  socket = new Socket({ fd, readable: true, writable: true })
  socket.on("error", closed)
  createInterface({ input: socket }).on("line", (line) => receive(JSON.parse(line))).on("close", closed)
}

export function send(message: FromInterface) {
  socket?.write(`${JSON.stringify(message)}\n`)
}
