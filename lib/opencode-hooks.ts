// Rendered with a JSON command list by harness build.
import type { Plugin } from "@opencode-ai/plugin"
const commands: string[][] = __HARNESS_COMMANDS__
const timeoutMs = __HARNESS_TIMEOUT__
export const HarnessHooks: Plugin = async ({ directory }) => {
  const sessions = new Map<string, Promise<string[]>>()
  const context = async (): Promise<string[]> => {
    const output: string[] = []
    for (const command of commands) {
      const proc = Bun.spawn(command, {
        cwd: directory, stdout: "pipe", stderr: "ignore",
        stdin: Buffer.from(JSON.stringify({ hook_event_name: "SessionStart", cwd: directory })),
      })
      const timer = setTimeout(() => proc.kill(), timeoutMs)
      try {
        const text = await new Response(proc.stdout).text()
        if (await proc.exited !== 0) continue
        const value = JSON.parse(text)?.hookSpecificOutput?.additionalContext
        if (typeof value === "string") output.push(value)
      } catch {
        // Optional session context must not block the user's task.
      } finally { clearTimeout(timer) }
    }
    return output
  }
  return {
    "experimental.chat.system.transform": async (input: any, output: any) => {
      if (!input?.sessionID) return
      if (!sessions.has(input.sessionID)) sessions.set(input.sessionID, context())
      output.system.push(...await sessions.get(input.sessionID)!)
    },
  }
}
