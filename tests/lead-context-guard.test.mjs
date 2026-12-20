// Lead context guard: pure threshold/re-arm logic and the extension integration.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
process.env.PI_LEAD_TEST = "1";
process.env.WORKTREE_WATCHERS_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-watchers-"));
process.env.LEDGER_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-ledger-"));
const extensionPath = join(here, "../files/home/.pi/agent/extensions/lead-inbox.ts");
const mod = await import(pathToFileURL(extensionPath).href);
const {
	CONTEXT_REARM_RATIO,
	CONTEXT_WARN_DEFAULT_TOKENS,
	contextWarnMessage,
	contextWarnThreshold,
	decideContextWarn,
} = mod;

test("threshold defaults to 400000 and honours LEAD_CONTEXT_WARN_TOKENS", () => {
	assert.equal(CONTEXT_WARN_DEFAULT_TOKENS, 400_000);
	assert.equal(contextWarnThreshold({}), 400_000);
	assert.equal(contextWarnThreshold({ LEAD_CONTEXT_WARN_TOKENS: "" }), 400_000);
	assert.equal(contextWarnThreshold({ LEAD_CONTEXT_WARN_TOKENS: "nope" }), 400_000);
	assert.equal(contextWarnThreshold({ LEAD_CONTEXT_WARN_TOKENS: "0" }), 400_000);
	assert.equal(contextWarnThreshold({ LEAD_CONTEXT_WARN_TOKENS: "250000" }), 250_000);
});

test("guard warns once per crossing and re-arms below 70% of the threshold", () => {
	const threshold = 400_000;
	let state = { warn: false, armed: true };
	state = decideContextWarn(100_000, state.armed, threshold);
	assert.deepEqual(state, { warn: false, armed: true });
	state = decideContextWarn(threshold, state.armed, threshold);
	assert.deepEqual(state, { warn: true, armed: false });
	// Still high: never a second message in the same crossing.
	state = decideContextWarn(threshold + 50_000, state.armed, threshold);
	assert.deepEqual(state, { warn: false, armed: false });
	state = decideContextWarn(threshold * CONTEXT_REARM_RATIO, state.armed, threshold);
	assert.deepEqual(state, { warn: false, armed: false });
	state = decideContextWarn(threshold * CONTEXT_REARM_RATIO - 1, state.armed, threshold);
	assert.deepEqual(state, { warn: false, armed: true });
	state = decideContextWarn(threshold + 1, state.armed, threshold);
	assert.deepEqual(state, { warn: true, armed: false });
});

test("unknown or null context usage changes nothing", () => {
	assert.deepEqual(decideContextWarn(null, true, 400_000), { warn: false, armed: true });
	assert.deepEqual(decideContextWarn(undefined, false, 400_000), { warn: false, armed: false });
});

test("warning text names the actions and forbids periodic wakes", () => {
	const text = contextWarnMessage(410_000, 400_000);
	assert.match(text, /STATUS\.md/);
	assert.match(text, /compact or start a fresh lead/);
	assert.match(text, /never schedule their own periodic wakes/);
});

function mockPi() {
	const handlers = {};
	return {
		handlers,
		commands: {},
		sent: [],
		on(event, handler) {
			handlers[event] = handler;
		},
		registerCommand(name, options) {
			this.commands[name] = options;
		},
		sendMessage(message, options) {
			this.sent.push({ message, options });
		},
	};
}

test("lead session gets one hidden message on crossing; non-lead gets none", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-ctx-st-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-ctx-cwd-"));
	const prev = {
		WORKTREE_WATCHERS_DIR: process.env.WORKTREE_WATCHERS_DIR,
		LEDGER_DIR: process.env.LEDGER_DIR,
		HC_TERMINAL_ID: process.env.HC_TERMINAL_ID,
		LEAD_AUTOWAKE: process.env.LEAD_AUTOWAKE,
	};
	process.env.WORKTREE_WATCHERS_DIR = stateDir;
	process.env.LEDGER_DIR = join(stateDir, "ledger");
	process.env.HC_TERMINAL_ID = "t1";
	process.env.LEAD_AUTOWAKE = "off";
	t.after(() => {
		for (const [k, v] of Object.entries(prev)) {
			if (v === undefined) delete process.env[k];
			else process.env[k] = v;
		}
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	});
	const ext = await import(`${pathToFileURL(extensionPath).href}?v=${Date.now()}`);
	const pi = mockPi();
	ext.default(pi);
	const ctx = {
		mode: "tui",
		cwd,
		tokens: 0,
		isIdle: () => true,
		hasPendingMessages: () => false,
		getContextUsage: () => ({ tokens: ctx.tokens, percent: 0, contextWindow: 1_000_000 }),
		ui: { setStatus: () => {}, getEditorText: () => "", notify: () => {} },
	};
	await pi.handlers.session_start({ type: "session_start", reason: "startup" }, ctx);
	ctx.tokens = 450_000;
	await pi.handlers.agent_settled({}, ctx);
	const guards = pi.sent.filter((s) => s.message.customType === "lead-context-guard");
	assert.equal(guards.length, 1);
	assert.equal(guards[0].message.display, false);
	assert.match(guards[0].message.content, /STATUS\.md/);
	await pi.handlers.agent_settled({}, ctx);
	assert.equal(pi.sent.filter((s) => s.message.customType === "lead-context-guard").length, 1);
	ctx.tokens = 100_000; // compaction
	await pi.handlers.agent_settled({}, ctx);
	ctx.tokens = 450_000; // next crossing
	await pi.handlers.agent_settled({}, ctx);
	assert.equal(pi.sent.filter((s) => s.message.customType === "lead-context-guard").length, 2);
	ctx.tokens = 100_000; // re-arm for a third crossing
	await pi.handlers.agent_settled({}, ctx);
	await pi.handlers.session_before_compact({}, ctx);
	ctx.tokens = 450_000; // over the threshold while compaction is in progress
	await pi.handlers.agent_settled({}, ctx);
	assert.equal(pi.sent.filter((s) => s.message.customType === "lead-context-guard").length, 2);
	pi.handlers.session_compact({}, ctx);
	assert.equal(pi.sent.filter((s) => s.message.customType === "lead-context-guard").length, 3);
	pi.handlers.session_shutdown({}, ctx);

	// Non-lead session: no HC_TERMINAL_ID, high usage, nothing sent.
	delete process.env.HC_TERMINAL_ID;
	const pi2 = mockPi();
	ext.default(pi2);
	const ctx2 = { ...ctx, tokens: 900_000, ui: { setStatus: () => {}, getEditorText: () => "", notify: () => {} } };
	await pi2.handlers.session_start({ type: "session_start", reason: "startup" }, ctx2);
	await pi2.handlers.agent_settled({}, ctx2);
	assert.equal(pi2.sent.length, 0);
	pi2.handlers.session_shutdown({}, ctx2);
});
