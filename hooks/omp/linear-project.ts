// Asks which Linear project a session is for, at its first message, so its tokens are counted there.
// The list and the answers are kept by ~/.claude/linear-project/hook.py. Delete this file to stop the question.
import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { promisify } from "node:util";

const hook = (...args: string[]) =>
	promisify(execFile)("/usr/bin/python3", [`${homedir()}/.claude/linear-project/hook.py`, ...args], { timeout: 10_000 });

export default function (pi: any) {
	const asked = new Set<string>();
	pi.on("before_agent_start", async (event: any, ctx: any) => {
		// Not for sub-agents, whose tokens count with this session, or when nobody is there to answer.
		if (ctx.agent.kind !== "main" || ctx.mode !== "tui" || event.reason === "revive") return;
		const session = ctx.sessionManager.getSessionId(), cwd = ctx.cwd;
		if (asked.has(session)) return;
		asked.add(session);
		try {
			const choices = JSON.parse((await hook("choices", session, cwd)).stdout);
			if (!choices.length) return;
			const picked = await ctx.ui.select("Which Linear project is this session for?", choices.map((c: any) => c.label));
			const choice = choices.find((c: any) => c.label === picked);
			if (choice) await hook("set", session, choice.key, cwd);
		} catch (e: any) {
			ctx.ui.notify(`Linear project not saved: ${e.message}`, "warning");
		}
	});
}
