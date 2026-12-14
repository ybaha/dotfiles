/**
 * worker-guard.ts: a spawned worker's write/edit into the main checkout is blocked, everything else
 * passes. The guard is env-driven, so each case sets (or clears) LEAD_WORKER_WORKTREE / LEAD_WORKER_MAIN
 * around its own `install()` and restores the environment afterwards.
 */
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
const path = join(here, "../files/home/.pi/agent/extensions/worker-guard.ts");
const mod = await import(`${pathToFileURL(path).href}?v=${Date.now()}`);
const {
	mainWriteReason,
	isInside,
	resolveTarget,
	expandHome,
	stripAt,
	realPath,
	guardDisabled,
	default: install,
} = mod;

const WORKTREE = "/home/baha/.herdr/worktrees/dotfiles/spawn-fix";
const MAIN = "/home/baha/code/dotfiles";
const ENV_KEYS = ["LEAD_WORKER_WORKTREE", "LEAD_WORKER_MAIN"];

/** Registers the extension with the given guard env and hands back its `tool_call` handler. */
function guard({ worktree, main, cwd = WORKTREE }) {
	const saved = Object.fromEntries(ENV_KEYS.map((key) => [key, process.env[key]]));
	const values = { LEAD_WORKER_WORKTREE: worktree, LEAD_WORKER_MAIN: main };
	for (const key of ENV_KEYS) {
		if (values[key] === undefined) delete process.env[key];
		else process.env[key] = values[key];
	}
	const handlers = {};
	const pi = { on: (name, handler) => (handlers[name] = handler) };
	try {
		install(pi);
	} finally {
		for (const key of ENV_KEYS) {
			if (saved[key] === undefined) delete process.env[key];
			else process.env[key] = saved[key];
		}
	}
	const call = async (toolName, input, ctxCwd = cwd) => {
		if (!handlers.tool_call) return undefined;
		return handlers.tool_call({ toolName, input }, { cwd: ctxCwd });
	};
	return { handlers, call };
}

test("no guard env: the extension registers nothing (every session is a no-op)", () => {
	const g = guard({ worktree: undefined, main: undefined });
	assert.equal(g.handlers.tool_call, undefined);

	const half = guard({ worktree: WORKTREE, main: undefined });
	assert.equal(half.handlers.tool_call, undefined);
});

test("write into the main checkout is blocked with the worktree path", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	const result = await g.call("write", { path: `${MAIN}/files/home/x.ts` });
	assert.equal(result?.block, true);
	assert.match(result.reason, /main checkout \(read-only for workers\)/);
	assert.ok(result.reason.includes(WORKTREE), result.reason);
});

test("edit of a file in the main checkout is blocked too", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	const result = await g.call("edit", { path: `${MAIN}/README.md` });
	assert.equal(result?.block, true);
});

test("the worktree itself and its files are allowed", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	assert.equal(await g.call("write", { path: `${WORKTREE}/src/x.ts` }), undefined);
	// The same path spelled relatively, from a session whose cwd is the worktree.
	assert.equal(await g.call("write", { path: "src/x.ts" }), undefined);
	assert.equal(await g.call("edit", { path: "./files/a.md" }), undefined);
});

test("a ../ escape out of the worktree into the main checkout is blocked", async () => {
	const main = "/home/baha/code/dotfiles";
	const worktree = `${main}/.worktrees/one`;
	const g = guard({ worktree, main, cwd: worktree });
	// One level out of the worktree lands in the main checkout.
	const escaped = await g.call("write", { path: "../live.ts" });
	assert.equal(escaped?.block, true);
	// From a package subdir, ../.. lands in the main checkout too.
	const upward = await g.call("write", { path: "../../dotfiles/live.ts" }, `${worktree}/pkg`);
	assert.equal(upward?.block, true);
	// The same ../ inside the worktree is fine.
	assert.equal(await g.call("write", { path: "../pkg/x.ts" }, `${worktree}/pkg`), undefined);
});

test("a path outside main is allowed (tmp, home, another repo)", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	assert.equal(await g.call("write", { path: "/tmp/scratch.txt" }), undefined);
	assert.equal(await g.call("write", { path: "~/notes.md" }), undefined);
	assert.equal(await g.call("write", { path: "/home/baha/other-repo/x.ts" }), undefined);
});

test("@path is the path (Pi tools accept the @ annotation)", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	const blocked = await g.call("write", { path: `@${MAIN}/files/home/x.ts` });
	assert.equal(blocked?.block, true);
	assert.equal(await g.call("write", { path: `@${WORKTREE}/src/x.ts` }), undefined);
	assert.equal(stripAt("@@x"), "@x");
});

test("a symlink inside the worktree that points into the main checkout is blocked", () => {
	const base = mkdtempSync(join(tmpdir(), "worker-guard-"));
	try {
		const main = join(base, "main");
		const worktree = join(base, "worktree");
		mkdirSync(join(main, "files"), { recursive: true });
		mkdirSync(worktree, { recursive: true });
		symlinkSync(join(main, "files"), join(worktree, "files"));
		// Lexically the target is in the worktree; really it is a main checkout file.
		assert.match(mainWriteReason("files/x.ts", worktree, worktree, main) ?? "", /main checkout/);
		// A real file of the worktree is still fine.
		writeFileSync(join(worktree, "own.ts"), "x\n");
		assert.equal(mainWriteReason("own.ts", worktree, worktree, main), undefined);
	} finally {
		rmSync(base, { recursive: true, force: true });
	}
});

test("a symlinked home and worktree still match as real paths", () => {
	const base = mkdtempSync(join(tmpdir(), "worker-guard-home-"));
	const savedHome = process.env.HOME;
	try {
		const realHome = join(base, "realhome");
		const linkHome = join(base, "linkhome");
		mkdirSync(join(realHome, "code", "dotfiles"), { recursive: true });
		symlinkSync(realHome, linkHome);
		process.env.HOME = linkHome;
		const main = join(linkHome, "code", "dotfiles"); // the symlinked spelling spawn.sh may pass
		assert.equal(realPath(main), realpathSync(join(realHome, "code", "dotfiles")));
		// main is under $HOME but not an ancestor of it, so the guard stays on and matches by real path.
		const worktree = join(base, "worktree");
		mkdirSync(worktree, { recursive: true });
		assert.equal(guardDisabled(main), false);
		assert.match(mainWriteReason(join(main, "x.ts"), base, worktree, main) ?? "", /main checkout/);
	} finally {
		if (savedHome === undefined) delete process.env.HOME;
		else process.env.HOME = savedHome;
		rmSync(base, { recursive: true, force: true });
	}
});

test("the guard switches off when main is /, $HOME or an ancestor of $HOME", async () => {
	const home = realpathSync(homedir());
	for (const main of ["/", home, dirname(home)]) {
		assert.equal(guardDisabled(main), true, main);
		const g = guard({ worktree: join(home, "wt"), main });
		assert.equal(g.handlers.tool_call, undefined, `guard registered for ${main}`);
		assert.equal(mainWriteReason(join(main, "x.ts"), "/", join(home, "wt"), main), undefined);
	}
	assert.equal(guardDisabled(join(home, "code", "dotfiles")), false);
});

test("~ expands to the home directory", () => {
	assert.equal(expandHome("~"), homedir());
	assert.equal(expandHome("~/a/b"), join(homedir(), "a/b"));
	assert.equal(expandHome("~notme/x"), "~notme/x");
});

test("bash calls are never inspected", async () => {
	const g = guard({ worktree: WORKTREE, main: MAIN });
	const result = await g.call("bash", { command: `rm -rf ${MAIN}/files` });
	assert.equal(result, undefined);
});

test("path helpers: resolve and boundary checks", () => {
	assert.equal(resolveTarget("a/../b", "/tmp/x"), "/tmp/x/b");
	assert.equal(isInside("/a/b", "/a/b"), true);
	assert.equal(isInside("/a/b", "/a/b/c"), true);
	assert.equal(isInside("/a/b", "/a/bc"), false);
	assert.equal(isInside("/a/b", "/a"), false);
});
