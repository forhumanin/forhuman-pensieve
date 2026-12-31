// Asks which Linear project a session is for, when its first message is sent, so its tokens are counted there.
// The list and the answers are kept by ~/.claude/linear-project/hook.py. Delete this folder to stop the question.
import { Plugin } from "@opencode/plugin/tui"
import { execFile } from "node:child_process"
import { homedir } from "node:os"
import { promisify } from "node:util"

const hook = (...args: string[]) =>
  promisify(execFile)("/usr/bin/python3", [`${homedir()}/.claude/linear-project/hook.py`, ...args], { timeout: 10_000 })

export default Plugin.define({
  id: "linear-project",
  setup(context: any) {
    const asked = new Set<string>()
    return context.data.on("session.execution.started", async (event: any) => {
      const session = event.data.sessionID, route = context.ui.router.current()
      // Only in the window showing the session, and not for sub-agents, whose tokens count with their parent session.
      if (route.type !== "session" || route.sessionID !== session || asked.has(session)) return
      asked.add(session)
      try {
        if (context.data.session.root(session) !== session) return
        const cwd = context.data.session.get(session)?.location?.directory ?? ""
        const choices = JSON.parse((await hook("choices", session, cwd)).stdout)
        if (!choices.length) return
        const key = await context.ui.dialog.select({
          title: "Which Linear project is this session for?",
          options: choices.map((c: any) => ({ title: c.label, value: c.key })),
        })
        if (key) await hook("set", session, key, cwd)
      } catch (e: any) {
        context.ui.toast.show({ message: `Linear project not saved: ${e.message}`, variant: "error" })
      }
    })
  },
})
