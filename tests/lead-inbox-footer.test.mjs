import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
// Test isolation: a test must never write the founder's real ~/.pi/agent/state.
process.env.PI_LEAD_TEST = "1";
process.env.WORKTREE_WATCHERS_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-watchers-"));
process.env.LEDGER_DIR ??= mkdtempSync(join(tmpdir(), "lead-test-ledger-"));
const extensionPath = join(here, "../files/home/.pi/agent/extensions/lead-inbox.ts");
const {
	buildHiddenNote,
	countOpenLedger,
	flagsFromLines,
	formatFooterCounts,
	inboxFlagsForFile,
	MAX_INBOX_BYTES,
	resolveMainRepoProject,
	summarizeCounts,
} = await import(extensionPath);

async function loadLeadInboxExtension() {
	const url = `${pathToFileURL(extensionPath).href}?v=${Date.now()}`;
	return import(url);
}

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

function writeLeadFixture({ stateDir, ledgerDir, terminalId, slug, inboxLines, ledgerItems, cwd }) {
	mkdirSync(join(stateDir, "inbox"), { recursive: true });
	writeFileSync(
		join(stateDir, `${slug}.json`),
		JSON.stringify({ slug, lead: { terminal: terminalId, cwd } }),
	);
	if (inboxLines?.length) {
		writeFileSync(join(stateDir, "inbox", `${slug}.jsonl`), `${inboxLines.join("\n")}\n`);
	}
	if (ledgerItems?.length) {
		const project = process.env.LEDGER_PROJECT ?? "fixture";
		writeFileSync(join(ledgerDir, `${project}.json`), JSON.stringify({ items: ledgerItems }));
	}
}

test("large inbox respects seen line cursor", () => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-inbox-large-"));
	const inbox = join(stateDir, "inbox", "big.jsonl");
	mkdirSync(dirname(inbox), { recursive: true });
	const line = `${JSON.stringify({ kind: "done" })}\n`;
	const pad = "x".repeat(80);
	const lines = [];
	while (Buffer.byteLength(lines.join("") + line + pad) < MAX_INBOX_BYTES + 50000) {
		lines.push(JSON.stringify({ kind: "done", pad }));
	}
	lines.push(JSON.stringify({ kind: "done" }));
	writeFileSync(inbox, `${lines.join("\n")}\n`);
	const total = lines.length;
	assert.equal(inboxFlagsForFile(inbox, { big: total }, "big").done, false);
	assert.equal(inboxFlagsForFile(inbox, { big: total - 1 }, "big").done, true);
	assert.equal(inboxFlagsForFile(inbox, { big: 0 }, "big").done, true);
	try {
		rmSync(stateDir, { recursive: true, force: true });
	} catch {
		// ignore
	}
});

test("flagsFromLines honors firstIndex and seen cursor", () => {
	const lines = [JSON.stringify({ kind: "done" }), JSON.stringify({ kind: "blocked" })];
	assert.deepEqual(flagsFromLines(lines, 10, 10), { done: true, needs: true });
	assert.deepEqual(flagsFromLines(lines, 10, 11), { done: false, needs: true });
	assert.deepEqual(flagsFromLines(lines, 10, 12), { done: false, needs: false });
});

test("countOpenLedger counts open need and only-you only", () => {
	assert.equal(countOpenLedger(undefined), 0);
	assert.equal(
		countOpenLedger({
			items: [
				{ kind: "need", status: "open" },
				{ kind: "only-you", status: "open" },
				{ kind: "need", status: "answered" },
				{ kind: "decided", status: "open" },
			],
		}),
		2,
	);
});

test("formatFooterCounts omits zeros", () => {
	assert.equal(formatFooterCounts({ needYou: 0, running: 0, ready: 0 }), undefined);
	assert.equal(formatFooterCounts({ needYou: 2, running: 0, ready: 1 }), "2 need you · 1 ready");
});

test("summarizeCounts combines inbox needs and ledger", () => {
	const text = summarizeCounts({
		slugs: ["a", "b"],
		workerState: (slug) => (slug === "a" ? "working" : "idle"),
		inboxFlags: () => ({ done: true, needs: false }),
		seen: {},
		ledgerNeedYou: 1,
	});
	assert.equal(text, "1 need you · 1 running · 2 ready");
});

test("bad ledger JSON tolerated via countOpenLedger", () => {
	assert.equal(countOpenLedger({ items: null }), 0);
});

test("resolveMainRepoProject from repo and linked worktree", () => {
	const root = mkdtempSync(join(tmpdir(), "lead-footer-"));
	try {
		execFileSync("git", ["init", "-q", "-b", "main"], { cwd: root });
		writeFileSync(join(root, "marker"), "1");
		execFileSync("git", ["add", "marker"], { cwd: root });
		execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"], { cwd: root });
		const mainName = resolveMainRepoProject(root);
		assert.equal(mainName, root.split("/").pop());

		execFileSync("git", ["branch", "wt"], { cwd: root });
		const wt = mkdtempSync(join(tmpdir(), "lead-footer-wt-"));
		execFileSync("git", ["worktree", "add", "-q", wt, "wt"], { cwd: root });
		assert.equal(resolveMainRepoProject(wt), mainName);
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});

test("buildHiddenNote at most 3 lines and skips zeros", () => {
	assert.equal(buildHiddenNote({ unreadReports: 0, needsFounder: 0, running: 0 }), undefined);
	const text = buildHiddenNote({ unreadReports: 2, needsFounder: 1, running: 0 });
	assert.ok(text?.includes("2 worker reports unread"));
	assert.ok(text?.includes("1 needs the founder"));
	assert.ok(text.split("\n").length <= 3);
});

test("before_agent_start injects hidden note for founder user message", async () => {
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevLedger = process.env.LEDGER_DIR;
	const prevTerm = process.env.HC_TERMINAL_ID;
	const prevProject = process.env.LEDGER_PROJECT;
	const stateDir = mkdtempSync(join(tmpdir(), "lead-inbox-state-"));
	const ledgerDir = mkdtempSync(join(tmpdir(), "lead-inbox-ledger-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-inbox-cwd-"));
	try {
		process.env.WORKTREE_WATCHERS_DIR = stateDir;
		process.env.LEDGER_DIR = ledgerDir;
		process.env.HC_TERMINAL_ID = "lead-term-test";
		process.env.LEDGER_PROJECT = "fixture";
		writeLeadFixture({
			stateDir,
			ledgerDir,
			terminalId: "lead-term-test",
			slug: "w1",
			inboxLines: [JSON.stringify({ kind: "done" }), JSON.stringify({ kind: "blocked" })],
			ledgerItems: [{ kind: "need", status: "open" }],
			cwd,
		});
		const mod = await loadLeadInboxExtension();
		const pi = mockPi();
		mod.default(pi);
		await pi.handlers.session_start({}, { mode: "rpc", cwd });
		const result = await pi.handlers.before_agent_start({ messageType: "user" }, {});
		assert.equal(result?.message?.display, false);
		assert.equal(result?.message?.customType, "lead-inbox-note");
		assert.ok(result?.message?.content);
		assert.equal("systemPrompt" in (result ?? {}), false);
		assert.equal("forceSystemPrompt" in (result ?? {}), false);
		assert.ok(result.message.content.split("\n").length <= 3);
	} finally {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevLedger === undefined) delete process.env.LEDGER_DIR;
		else process.env.LEDGER_DIR = prevLedger;
		if (prevTerm === undefined) delete process.env.HC_TERMINAL_ID;
		else process.env.HC_TERMINAL_ID = prevTerm;
		if (prevProject === undefined) delete process.env.LEDGER_PROJECT;
		else process.env.LEDGER_PROJECT = prevProject;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(ledgerDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	}
});

test("before_agent_start returns undefined when nothing pending", async () => {
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const stateDir = mkdtempSync(join(tmpdir(), "lead-inbox-empty-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-inbox-cwd2-"));
	try {
		process.env.WORKTREE_WATCHERS_DIR = stateDir;
		const mod = await loadLeadInboxExtension();
		const pi = mockPi();
		mod.default(pi);
		await pi.handlers.session_start({}, { mode: "rpc", cwd });
		const result = await pi.handlers.before_agent_start({ messageType: "user" }, {});
		assert.equal(result, undefined);
	} finally {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	}
});

test("before_agent_start skips custom-started runs", async () => {
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const stateDir = mkdtempSync(join(tmpdir(), "lead-inbox-custom-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-inbox-cwd3-"));
	try {
		process.env.WORKTREE_WATCHERS_DIR = stateDir;
		const mod = await loadLeadInboxExtension();
		const pi = mockPi();
		mod.default(pi);
		await pi.handlers.session_start({}, { mode: "rpc", cwd });
		const result = await pi.handlers.before_agent_start({ messageType: "custom", message: {} }, {});
		assert.equal(result, undefined);
	} finally {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	}
});

test("before_agent_start does not repeat identical note within 10 minutes", async () => {
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevLedger = process.env.LEDGER_DIR;
	const prevTerm = process.env.HC_TERMINAL_ID;
	const prevProject = process.env.LEDGER_PROJECT;
	const stateDir = mkdtempSync(join(tmpdir(), "lead-inbox-dedup-"));
	const ledgerDir = mkdtempSync(join(tmpdir(), "lead-inbox-ledger-d-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-inbox-cwd4-"));
	const originalNow = Date.now;
	let now = 1_700_000_000_000;
	Date.now = () => now;
	try {
		process.env.WORKTREE_WATCHERS_DIR = stateDir;
		process.env.LEDGER_DIR = ledgerDir;
		process.env.HC_TERMINAL_ID = "lead-term-dedup";
		process.env.LEDGER_PROJECT = "fixture";
		writeLeadFixture({
			stateDir,
			ledgerDir,
			terminalId: "lead-term-dedup",
			slug: "w1",
			inboxLines: [JSON.stringify({ kind: "idle" })],
			ledgerItems: [],
			cwd,
		});
		const mod = await loadLeadInboxExtension();
		const pi = mockPi();
		mod.default(pi);
		await pi.handlers.session_start({}, { mode: "rpc", cwd });
		const handler = pi.handlers.before_agent_start;
		const first = await handler({ messageType: "user" }, {});
		assert.ok(first?.message?.content);
		const second = await handler({ messageType: "user" }, {});
		assert.equal(second, undefined);
		now += 10 * 60 * 1000;
		const third = await handler({ messageType: "user" }, {});
		assert.ok(third?.message?.content);
	} finally {
		Date.now = originalNow;
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevLedger === undefined) delete process.env.LEDGER_DIR;
		else process.env.LEDGER_DIR = prevLedger;
		if (prevTerm === undefined) delete process.env.HC_TERMINAL_ID;
		else process.env.HC_TERMINAL_ID = prevTerm;
		if (prevProject === undefined) delete process.env.LEDGER_PROJECT;
		else process.env.LEDGER_PROJECT = prevProject;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(ledgerDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	}
});
