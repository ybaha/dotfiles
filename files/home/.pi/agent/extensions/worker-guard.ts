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
 * Paths are compared as real paths, not as strings: a symlink inside the worktree can point into the
 * main checkout, and a symlinked $HOME or worktree must still match. The guard switches itself off
 * when LEAD_WORKER_MAIN is `/`, $HOME or an ancestor of $HOME — then "inside main" is the whole
 * filesystem (or the whole home) and blocking every write would be worse than the leak it prevents.
 *
 * Bash calls are deliberately not inspected: reading the main checkout is allowed, and a shell
 * command that happens to name that path is not proof of a write.
 */

import { realpathSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve, sep } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

/** The tools that create or change a file; everything else passes through untouched. */
const WRITE_TOOLS = new Set(["write", "edit"]);

/** `~` and `~/x` name the home directory; any other `~user` form is left to the shell's rules. */
export function expandHome(input: string): string {
	if (input === "~") return homedir();
	if (input.startsWith("~/")) return join(homedir(), input.slice(2));
	return input;
}

/** Pi's tools also accept `@path`; the annotation is not part of the path. */
export function stripAt(input: string): string {
	return input.startsWith("@") ? input.slice(1) : input;
}

/**
 * The real path of `input`, or its real path once it exists.
 *
 * A file that is about to be created has no real path yet: resolve the deepest ancestor that exists
 * (through symlinks) and re-attach the missing tail, so `/wt/link/new.ts` is judged by where `link`
 * really points.
 */
export function realPath(input: string): string {
	const missing: string[] = [];
	let current = resolve(input);
	for (;;) {
		try {
			const real = realpathSync(current);
			return missing.length ? join(real, ...missing.reverse()) : real;
		} catch {
			const parent = dirname(current);
			if (parent === current) return resolve(input); // nothing on this path exists: lexical
			missing.push(basename(current));
			current = parent;
		}
	}
}

/** The absolute, `..`-normalized target of a tool's path argument, resolved against the session cwd. */
export function resolveTarget(input: string, cwd: string): string {
	return resolve(cwd, expandHome(stripAt(input)));
}

/** True when `target` is `root` itself or sits below it, on a path boundary. */
export function isInside(root: string, target: string): boolean {
	const base = resolve(root);
	if (target === base) return true;
	return target.startsWith(base.endsWith(sep) ? base : base + sep);
}

/** True when "inside the main checkout" would also mean home or the whole filesystem. */
export function guardDisabled(main: string): boolean {
	const real = realPath(main);
	if (real === sep) return true;
	return isInside(real, realPath(homedir()));
}

/**
 * The block reason for a write, or undefined when the write is allowed.
 *
 * Only a target inside the main checkout and outside the worktree is refused; a path in the
 * worktree, in /tmp or anywhere else is the worker's business. Both roots and the target are
 * compared as real paths, so symlinks cannot route a write around the guard.
 */
export function mainWriteReason(
	input: string,
	cwd: string,
	worktree: string,
	main: string,
): string | undefined {
	if (!worktree || !main || guardDisabled(main)) return undefined;
	const target = realPath(resolveTarget(input, cwd));
	if (!isInside(realPath(main), target)) return undefined;
	if (isInside(realPath(worktree), target)) return undefined;
	return (
		"This is the main checkout (read-only for workers). Write the same relative path inside " +
		`your worktree ${worktree} instead.`
	);
}

export default function install(pi: ExtensionAPI): void {
	const worktree = process.env.LEAD_WORKER_WORKTREE ?? "";
	const main = process.env.LEAD_WORKER_MAIN ?? "";
	if (!worktree || !main || guardDisabled(main)) return;

	pi.on("tool_call", (event, ctx) => {
		if (!WRITE_TOOLS.has(event.toolName)) return undefined;
		const input = event.input as { path?: unknown } | undefined;
		const raw = typeof input?.path === "string" ? input.path : "";
		if (!raw) return undefined;
		const reason = mainWriteReason(raw, ctx.cwd, worktree, main);
		return reason === undefined ? undefined : { block: true, reason };
	});
}
