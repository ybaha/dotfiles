import { execFile, execFileSync } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/**
 * Tell Ovis/herdr-app that pi-subagents are still working while this chat is otherwise idle.
 *
 * pi reports "done" the moment its own turn ends, but background sub-agents keep running and
 * wake the chat again when they finish. The count is kept as the hc terminal label
 * `ovis.subagents` (`hc label <terminal> key=value`; `key=` removes it), which every hc client,
 * on every machine, can read. Best effort only: a failing `hc` never disturbs the chat.
 */
const LABEL = "ovis.subagents";
const DEBOUNCE_MS = 400;

type SubagentEvent = { id?: unknown };

function idOf(data: unknown): string | null {
	const id = (data as SubagentEvent | undefined)?.id;
	return typeof id === "string" && id.length > 0 ? id : null;
}

export default function (pi: ExtensionAPI) {
	const terminal = process.env.HC_TERMINAL_ID;
	if (!terminal) return;

	const running = new Set<string>();
	let shown: number | null = null;
	let timer: ReturnType<typeof setTimeout> | undefined;
	let writing = false;
	let again = false;

	const value = (count: number): string => (count > 0 ? String(count) : "");

	const write = (): void => {
		if (writing) {
			again = true;
			return;
		}
		const count = running.size;
		if (count === shown) return;
		writing = true;
		execFile("hc", ["label", terminal, `${LABEL}=${value(count)}`], { timeout: 5_000 }, (error) => {
			writing = false;
			if (!error) shown = count;
			if (again) {
				again = false;
				schedule();
			}
		});
	};

	const schedule = (): void => {
		if (timer !== undefined) clearTimeout(timer);
		timer = setTimeout(() => {
			timer = undefined;
			write();
		}, DEBOUNCE_MS);
		timer.unref?.();
	};

	const add = (data: unknown): void => {
		const id = idOf(data);
		if (id === null || running.has(id)) return;
		running.add(id);
		schedule();
	};
	const remove = (data: unknown): void => {
		const id = idOf(data);
		if (id === null || !running.delete(id)) return;
		schedule();
	};

	pi.events.on("subagents:created", add);
	pi.events.on("subagents:started", add);
	pi.events.on("subagents:completed", remove);
	pi.events.on("subagents:failed", remove);

	/** A new session (or a reload) starts with none: whatever a gone process left behind is cleared. */
	pi.on("session_start", async () => {
		running.clear();
		shown = null;
		write();
	});

	/** Quitting or switching ends this session's helpers with it. */
	pi.on("session_shutdown", async () => {
		if (timer !== undefined) clearTimeout(timer);
		running.clear();
		try {
			execFileSync("hc", ["label", terminal, `${LABEL}=`], { timeout: 2_000, stdio: "ignore" });
		} catch {
			/* best effort */
		}
	});
}
