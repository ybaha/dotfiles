/**
 * Worker guard: a spawned worker never writes into the main checkout.
 *
 * The lead's brief says where the worktree is, but a worker that reads an absolute path out of its
 * brief can still edit the main checkout instead of its own worktree (that is how one worker's
 * changes landed in the live tree). spawn.sh exports LEAD_WORKER_WORKTREE and LEAD_WORKER_MAIN on
 * the LAUNCH line; with both set, a `write` or `edit` whose target resolves inside the main checkout
 * and outside the worktree is blocked with the path to use instead. Every other session (the lead,
 * the founder, a plain Pi chat) has neither variable, so this file is a strict no-op there.
 *
 * Bash calls are deliberately not inspected: reading the main checkout is allowed, and a shell
 * command that happens to name that path is not proof of a write.
 */

import { homedir } from "node:os";
import { join, resolve, sep } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** The tools that create or change a file; everything else passes through untouched. */
const WRITE_TOOLS = new Set(["write", "edit"]);

/** `~` and `~/x` name the home directory; any other `~user` form is left to the shell's rules. */
export function expandHome(input: string): string {
	if (input === "~") return homedir();
	if (input.startsWith("~/")) return join(homedir(), input.slice(2));
	return input;
}

/** The absolute, `..`-normalized target of a tool's path argument, resolved against the session cwd. */
export function resolveTarget(input: string, cwd: string): string {
	return resolve(cwd, expandHome(input));
}

/** True when `target` is `root` itself or sits below it, on a path boundary. */
export function isInside(root: string, target: string): boolean {
	const base = resolve(root);
	if (target === base) return true;
	return target.startsWith(base.endsWith(sep) ? base : base + sep);
}

/**
 * The block reason for a write, or undefined when the write is allowed.
 *
 * Only a target inside the main checkout and outside the worktree is refused; a path in the
 * worktree, in /tmp or anywhere else is the worker's business.
 */
export function mainWriteReason(
	input: string,
	cwd: string,
	worktree: string,
	main: string,
): string | undefined {
	const target = resolveTarget(input, cwd);
	if (!isInside(main, target)) return undefined;
	if (isInside(worktree, target)) return undefined;
	return (
		"This is the main checkout (read-only for workers). Write the same relative path inside " +
		`your worktree ${worktree} instead.`
	);
}

export default function install(pi: ExtensionAPI): void {
	const worktree = process.env.LEAD_WORKER_WORKTREE ?? "";
	const main = process.env.LEAD_WORKER_MAIN ?? "";
	if (!worktree || !main) return;

	pi.on("tool_call", (event, ctx) => {
		if (!WRITE_TOOLS.has(event.toolName)) return undefined;
		const input = event.input as { path?: unknown } | undefined;
		const raw = typeof input?.path === "string" ? input.path : "";
		if (!raw) return undefined;
		const reason = mainWriteReason(raw, ctx.cwd, worktree, main);
		return reason === undefined ? undefined : { block: true, reason };
	});
}
