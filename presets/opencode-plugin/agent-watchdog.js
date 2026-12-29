// OpenCode plugin preset for agent-watchdog
// Copy to ~/.config/opencode/plugins/agent-watchdog.js or run:
//   agent-watchdog install --tools opencode
import { spawn } from "node:child_process";

const WATCHDOG_BIN = process.env.AGENT_WATCHDOG_BIN || "agent-watchdog";

export const AgentWatchdogPlugin = async () => {
  return {
    event: async ({ event }) => {
      if (!event || event.type !== "session.idle") return;
      try {
        const child = spawn(WATCHDOG_BIN, ["hook"], {
          stdio: ["ignore", "ignore", "ignore"],
          detached: true,
        });
        // A missing executable is reported asynchronously, outside the try block.
        child.once("error", () => {});
        child.unref();
      } catch {
        // Never disrupt OpenCode on hook failure.
      }
    },
  };
};

export default AgentWatchdogPlugin;
