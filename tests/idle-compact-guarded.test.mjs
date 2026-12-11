import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

const here = dirname(fileURLToPath(import.meta.url));
const path = join(here, "../files/home/.pi/agent/extensions/idle-compact-guarded.ts");
const mod = await import(`${pathToFileURL(path).href}?v=${Date.now()}`);
const { skipReason, cacheDeadline, isBenignCompactionError, default: install, MIN_TOKENS, COOLDOWN_MS } = mod;

const NOW = Date.parse("2026-12-11T20:00:00Z");
const model = { provider: "p", id: "m", promptCache: { short: 300 } };
const asst = (ts) => ({ type: "message", timestamp: new Date(ts).toISOString(), message: { role: "assistant", provider: "p", model: "m", stopReason: "stop", timestamp: ts } });
const user = (ts) => ({ type: "message", timestamp: new Date(ts).toISOString(), message: { role: "user", timestamp: ts } });
const comp = (ts) => ({ type: "compaction", timestamp: new Date(ts).toISOString(), summary: "s", firstKeptEntryId: "x" });
const MIN = 60_000;

test("skip: newest context entry is a compaction (the 'Already compacted' case)", () => {
	const branch = [user(NOW - 90 * MIN), asst(NOW - 80 * MIN), comp(NOW - 60 * MIN)];
	assert.match(skipReason(branch, { tokens: 120_000 }, NOW), /already compacted/);
	assert.match(skipReason(branch, { tokens: null }, NOW), /already compacted/); // "Ctx calculating…"
});

test("skip: compacted recently even with an assistant turn since", () => {
	const branch = [comp(NOW - 5 * MIN), user(NOW - 4 * MIN), asst(NOW - 3 * MIN)];
	assert.match(skipReason(branch, { tokens: 200_000 }, NOW), /recently/);
});

test("skip: small context", () => {
	const branch = [user(NOW - 90 * MIN), asst(NOW - 80 * MIN)];
	assert.match(skipReason(branch, { tokens: MIN_TOKENS - 1 }, NOW), /small/);
});

test("go: big, old, never compacted or compacted long ago", () => {
	assert.equal(skipReason([user(NOW - 90 * MIN), asst(NOW - 80 * MIN)], { tokens: 150_000 }, NOW), undefined);
	assert.equal(skipReason([comp(NOW - 3 * 60 * MIN), user(NOW - 2 * 60 * MIN), asst(NOW - 100 * MIN)], { tokens: 150_000 }, NOW), undefined);
	assert.equal(skipReason([asst(NOW - 80 * MIN)], undefined, NOW), undefined); // unknown usage, no compaction yet
});

test("benign error classification", () => {
	for (const m of ["Compaction failed: Already compacted", "Nothing to compact (session too small)", "Another write batch or compaction is already active (Only a single write operations is allowed at a time)"])
		assert.equal(isBenignCompactionError(m), true, m);
	assert.equal(isBenignCompactionError("429 rate limited"), false);
	assert.equal(isBenignCompactionError(undefined), false);
});

test("cacheDeadline resets at a compaction", () => {
	assert.equal(cacheDeadline(model, [asst(1_000_000)], undefined), 1_000_000 + 300_000);
	assert.equal(cacheDeadline(model, [asst(1_000_000), comp(1_100_000)], undefined), undefined);
});

function harness({ branch, tokens = 150_000, idle = true, compactImpl }) {
	const handlers = {};
	const pi = { on: (n, h) => (handlers[n] = h) };
	install(pi);
	const calls = { compact: 0, notify: [], editor: [] };
	const ctx = {
		model,
		hasUI: true,
		isIdle: () => idle,
		hasPendingMessages: () => false,
		getContextUsage: () => ({ tokens }),
		sessionManager: { getBranch: () => branch },
		ui: { notify: (m, l) => calls.notify.push([m, l]), setEditorText: (t) => calls.editor.push(t) },
		compact: (o) => {
			calls.compact += 1;
			compactImpl(o);
		},
	};
	return { handlers, ctx, calls };
}
const deadBranch = [user(Date.now() - 3_600_000), asst(Date.now() - 3_000_000)];

test("input hook: already-compacted session delivers the message and never calls compact", async () => {
	const h = harness({ branch: [user(NOW), asst(NOW), comp(Date.now() - 3_600_000)], compactImpl: () => assert.fail("must not compact") });
	assert.deepEqual(await h.handlers.input({ source: "interactive", text: "hi" }, h.ctx), { action: "continue" });
	assert.equal(h.calls.compact, 0);
});

test("input hook: benign error still delivers the message (no hold, no editor text)", async () => {
	const h = harness({ branch: deadBranch, compactImpl: (o) => o.onError(new Error("Compaction failed: Already compacted")) });
	assert.deepEqual(await h.handlers.input({ source: "interactive", text: "hi" }, h.ctx), { action: "continue" });
	assert.equal(h.calls.compact, 1);
	assert.deepEqual(h.calls.editor, []);
});

test("input hook: real failure holds the message and restores the editor text", async () => {
	const h = harness({ branch: deadBranch, compactImpl: (o) => o.onError(new Error("provider 500")) });
	assert.deepEqual(await h.handlers.input({ source: "interactive", text: "hello" }, h.ctx), { action: "handled" });
	assert.deepEqual(h.calls.editor, ["hello"]);
	assert.equal(h.calls.notify[0][1], "error");
});

test("input hook: two concurrent inputs share ONE compaction", async () => {
	let finish;
	const h = harness({ branch: deadBranch, compactImpl: (o) => (finish = () => o.onComplete({})) });
	const a = h.handlers.input({ source: "interactive", text: "a" }, h.ctx);
	const b = h.handlers.input({ source: "interactive", text: "b" }, h.ctx);
	await new Promise((r) => setTimeout(r, 10));
	finish();
	assert.deepEqual(await a, { action: "continue" });
	assert.deepEqual(await b, { action: "continue" });
	assert.equal(h.calls.compact, 1);
});

test("input hook: extension messages and busy sessions pass through", async () => {
	const h = harness({ branch: deadBranch, idle: false, compactImpl: () => assert.fail("must not compact") });
	assert.deepEqual(await h.handlers.input({ source: "extension", text: "x" }, h.ctx), { action: "continue" });
	assert.deepEqual(await h.handlers.input({ source: "interactive", text: "x" }, h.ctx), { action: "continue" });
});
