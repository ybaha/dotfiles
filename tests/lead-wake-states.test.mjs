// Engine-level (real extension + mock Pi + temp state) tests: the wake works in every lead state.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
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
const fakeHcDir = join(here, "../files/home/.pi/agent/skills/lead/tests/bin");
const T0 = 1_800_000_000;
const LEAD = "t1";

function ev(over = {}) {
	return {
		v: 1, id: randomUUID(), ts: T0 + 1, slug: "a", lead: LEAD, kind: "done", summary: "shipped",
		group: null, next: false, question: null, options: [], rec: null, only_you: false,
		sha: null, ahead: null, dirty: null, source: "worker", ...over,
	};
}
const need = (over = {}) => ev({ kind: "need", summary: "q?", question: "Which db?", rec: "sqlite", ...over });

function mockPi() {
	const handlers = {};
	return {
		handlers,
		commands: {},
		sent: [],
		failSend: 0,
		on(event, handler) {
			handlers[event] = handler;
		},
		registerCommand(name, options) {
			this.commands[name] = options;
		},
		sendMessage(message, options) {
			if (this.failSend > 0) {
				this.failSend--;
				throw new Error("stale ctx");
			}
			this.sent.push({ message, options });
		},
	};
}

function mockCtx(cwd) {
	const ctx = {
		idle: true,
		pending: false,
		editor: "",
		mode: "tui",
		cwd,
		isIdle: () => ctx.idle,
		hasPendingMessages: () => ctx.pending,
		ui: { setStatus: () => {}, getEditorText: () => ctx.editor, notify: () => {} },
	};
	return ctx;
}

/** Temp state + env + mocked clock; returns helpers bound to one test. */
async function setup(t, { env = {} } = {}) {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-wake-st-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-wake-cwd-"));
	const vars = { WORKTREE_WATCHERS_DIR: stateDir, HC_TERMINAL_ID: LEAD, LEAD_AUTOWAKE: undefined, LEDGER_DIR: join(stateDir, "ledger"), ...env };
	const prev = {};
	for (const [k, v] of Object.entries(vars)) {
		prev[k] = process.env[k];
		if (v === undefined) delete process.env[k];
		else process.env[k] = v;
	}
	t.after(() => {
		for (const [k, v] of Object.entries(prev)) {
			if (v === undefined) delete process.env[k];
			else process.env[k] = v;
		}
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	});
	t.mock.timers.enable({ apis: ["Date"], now: T0 * 1000 });
	mkdirSync(join(stateDir, "inbox"), { recursive: true });
	const h = {
		stateDir,
		cwd,
		ext: await import(`${pathToFileURL(extensionPath).href}?v=${randomUUID()}`),
		worker(slug, over = {}) {
			writeFileSync(join(stateDir, `${slug}.json`), JSON.stringify({ slug, lead: { terminal: LEAD, cwd }, group: null, next: false, ...over }));
		},
		emit(e, raw = false) {
			appendFileSync(join(stateDir, "inbox", `${e.slug}.jsonl`), raw ? e : `${JSON.stringify(e)}\n`);
		},
		seen(lead = LEAD) {
			try {
				return JSON.parse(readFileSync(join(stateDir, "inbox-seen", `${lead}.json`), "utf-8"));
			} catch {
				return {};
			}
		},
		async session(reason = "startup") {
			const pi = mockPi();
			h.ext.default(pi);
			const ctx = mockCtx(cwd);
			await pi.handlers.session_start({ type: "session_start", reason }, ctx);
			t.after(() => pi.handlers.session_shutdown({}, ctx));
			const at = async (sec, handler = "agent_settled") => {
				t.mock.timers.setTime((T0 + sec) * 1000);
				await pi.handlers[handler]({}, ctx);
			};
			return { pi, ctx, at };
		},
	};
	return h;
}

test("P1-1 truncation: omitted questions stay unseen and wake next time", async (t) => {
	const h = await setup(t);
	const slugs = ["q1", "q2", "q3", "q4", "q5", "q6"];
	for (const slug of slugs) h.worker(slug);
	const { pi, at } = await h.session();
	for (const [i, slug] of slugs.entries()) h.emit(need({ slug, ts: T0 + 1 + i, question: `${slug} ${"long question ".repeat(21)}?`, rec: `use ${"the default ".repeat(9)}${slug}`, options: ["sqlite", "postgres"], only_you: true }));
	await at(8);
	await at(30);
	assert.equal(pi.sent.length, 1);
	const first = pi.sent[0].message.content;
	assert.ok(first.length <= 1200, String(first.length));
	const more = first.match(/\+(\d+) more \(status\.sh --inbox\)/);
	assert.ok(more, first);
	const omitted = Number(more[1]);
	assert.ok(omitted >= 1 && omitted < 6);
	const shownSlugs = slugs.filter((s) => first.includes(`- ${s}: `));
	for (const s of shownSlugs) assert.match(first, new RegExp(`the default ${s}; options: sqlite \\| postgres \\[only the founder can answer\\]`), "rec is never clipped");
	assert.equal(shownSlugs.length, 6 - omitted);
	const seen = h.seen();
	for (const s of slugs) assert.equal(seen[s] ?? 0, shownSlugs.includes(s) ? 1 : 0, s);
	await at(31);
	await at(52); // urgent: 20 s coalesce, no 3 min gap
	assert.equal(pi.sent.length, 2);
	const second = pi.sent[1].message.content;
	for (const s of slugs.filter((x) => !shownSlugs.includes(x))) assert.match(second, new RegExp(`- ${s}: `));
	assert.deepEqual(Object.values(h.seen()), [1, 1, 1, 1, 1, 1]);
});

test("P1-2a /reload keeps startedAt: a need that landed during the reload wakes once", async (t) => {
	const h = await setup(t);
	h.worker("a");
	const s1 = await h.session("startup");
	await s1.at(50);
	await s1.pi.handlers.session_shutdown({}, s1.ctx);
	t.mock.timers.setTime((T0 + 100) * 1000);
	h.emit(need({ ts: T0 + 100 }));
	t.mock.timers.setTime((T0 + 101) * 1000);
	const s2 = await h.session("reload");
	await s2.at(102);
	await s2.at(125);
	await s2.at(400);
	assert.equal(s2.pi.sent.length, 1);
	assert.match(s2.pi.sent[0].message.content, /Which db\?/);
});

test("P1-2b fresh start catches up 30 min of unread wake-worthy events with ONE wake", async (t) => {
	const h = await setup(t);
	h.worker("a");
	h.worker("b");
	h.emit(need({ slug: "a", ts: T0 - 3600, question: "Ancient?" }));
	h.emit(need({ slug: "a", ts: T0 - 600, question: "Ten minutes ago?" }));
	h.emit(ev({ slug: "b", ts: T0 - 300, summary: "b finished while the lead was down" }));
	const { pi, at } = await h.session("startup");
	assert.equal(h.ext.currentWakeEngine().startedAt(), T0 - 1800);
	await at(1);
	await at(25);
	await at(30);
	await at(400);
	assert.equal(pi.sent.length, 1);
	const text = pi.sent[0].message.content;
	assert.match(text, /Ten minutes ago\?/);
	assert.match(text, /b finished while the lead was down/);
	assert.match(text, /Ancient\?/, "older unread lines are shown too (they just cannot trigger a wake)");
});

test("P1-2c fresh start with nothing recent does not wake", async (t) => {
	const h = await setup(t);
	h.worker("a");
	h.emit(need({ ts: T0 - 3600 }));
	const { pi, at } = await h.session("startup");
	for (const s of [1, 30, 400]) await at(s);
	assert.equal(pi.sent.length, 0);
});

test("P1-3 compaction: no wake while compacting, delivered right after", async (t) => {
	const h = await setup(t);
	h.worker("a");
	const { pi, ctx, at } = await h.session();
	h.emit(need({ ts: T0 + 1 }));
	await at(2);
	await at(10, "session_before_compact");
	await at(30);
	await at(60);
	assert.equal(pi.sent.length, 0, "manual /compact while idle must not get a wake");
	await at(61, "session_compact");
	assert.equal(pi.sent.length, 1);
	assert.equal(pi.sent[0].message.display, false);
	// a failed compaction also releases it
	h.emit(need({ ts: T0 + 70, question: "Second?" }));
	await at(71);
	await at(80, "session_before_compact");
	await at(100);
	assert.equal(pi.sent.length, 1);
	await at(101, "session_compact_failed");
	assert.equal(pi.sent.length, 2);
	assert.ok(ctx);
});

test("P1-4 new HC_TERMINAL_ID after a lead restart: adopts dead lead's workers in this cwd, never a live lead's", async (t) => {
	const fake = mkdtempSync(join(tmpdir(), "lead-wake-fakehc-"));
	t.after(() => rmSync(fake, { recursive: true, force: true }));
	// t8 is a live Pi lead; t7 is gone (hc get → not_found); t9 is live but a plain shell now.
	writeFileSync(join(fake, "state.json"), JSON.stringify({
		terminals: {
			t1: { name: "lead-new", status: "idle", app: "pi" },
			t8: { name: "lead-other", status: "idle", app: "pi" },
			t9: { name: "old-shell", status: "idle", app: "zsh" },
		},
	}));
	const h = await setup(t, { env: { FAKE_HC_DIR: fake, PATH: `${fakeHcDir}:${process.env.PATH}` } });
	const otherCwd = mkdtempSync(join(tmpdir(), "lead-wake-other-"));
	t.after(() => rmSync(otherCwd, { recursive: true, force: true }));
	h.worker("a", { lead: { terminal: "t7", cwd: h.cwd } });
	h.worker("b", { lead: { terminal: "t8", cwd: h.cwd } });
	h.worker("c", { lead: { terminal: "t7", cwd: otherCwd } });
	h.worker("d", { lead: { terminal: "t9", cwd: h.cwd } });
	mkdirSync(join(h.stateDir, "inbox-seen"), { recursive: true });
	writeFileSync(join(h.stateDir, "inbox-seen", "t7.json"), JSON.stringify({ a: 1 }));
	h.emit(ev({ slug: "a", lead: "t7", ts: T0 - 7200, summary: "already seen by the old lead" }));
	h.emit(need({ slug: "a", lead: "t7", ts: T0 - 60, question: "Asked while the lead was down?" }));
	h.emit(need({ slug: "b", lead: "t8", ts: T0 - 60, question: "For the other live lead" }));
	const { pi, at } = await h.session("startup");
	const out = await h.ext.pendingAdoption();
	assert.match(out, /adopted: a \(from t7\)/);
	assert.match(out, /adopted: d \(from t9\)/);
	assert.doesNotMatch(out, /adopted: [bc]/);
	const reg = (slug) => JSON.parse(readFileSync(join(h.stateDir, `${slug}.json`), "utf-8"));
	assert.deepEqual([reg("a").lead.terminal, reg("a").adoptedFrom], [LEAD, ["t7"]]);
	assert.equal(reg("b").lead.terminal, "t8");
	assert.equal(reg("c").lead.terminal, "t7");
	assert.equal(h.seen().a, 1, "the old lead's /inbox cursor is carried over");
	await at(1);
	await at(25);
	assert.equal(pi.sent.length, 1);
	const text = pi.sent[0].message.content;
	assert.match(text, /Asked while the lead was down\?/);
	assert.doesNotMatch(text, /already seen by the old lead|For the other live lead/);
});

test("P1-5 mid-turn: no send while streaming, exactly one hidden followUp right after agent_settled", async (t) => {
	const h = await setup(t);
	h.worker("a");
	const { pi, ctx, at } = await h.session();
	ctx.idle = false; // the lead is in a turn the founder started long ago
	h.emit(need({ ts: T0 + 1 }));
	for (const s of [2, 25, 60, 120]) await at(s, "agent_settled"); // poll-like ticks while streaming
	assert.equal(pi.sent.length, 0);
	ctx.idle = true;
	await at(121, "agent_settled");
	assert.equal(pi.sent.length, 1);
	assert.deepEqual(pi.sent[0].options, { deliverAs: "followUp", triggerTurn: true });
	assert.equal(pi.sent[0].message.display, false);
	await at(200);
	assert.equal(pi.sent.length, 1);
});

test("P1-5b mid-turn started by the founder 30 s before it settles: wake waits for the 90 s quiet window", async (t) => {
	const h = await setup(t);
	h.worker("a");
	const { pi, ctx, at } = await h.session();
	t.mock.timers.setTime((T0 + 100) * 1000);
	await pi.handlers.input({ text: "status?", source: "interactive" }, ctx);
	ctx.idle = false;
	h.emit(need({ ts: T0 + 101 }));
	await at(110);
	ctx.idle = true;
	await at(130, "agent_settled");
	assert.equal(pi.sent.length, 0, "founder spoke 30 s ago");
	await at(189);
	assert.equal(pi.sent.length, 0);
	await at(191);
	assert.equal(pi.sent.length, 1);
});

test("P2 partial last line is not counted; Still running from status files; send backoff", async (t) => {
	const h = await setup(t);
	h.worker("a");
	h.worker("r");
	mkdirSync(join(h.stateDir, "status"), { recursive: true });
	writeFileSync(join(h.stateDir, "status", "r.json"), JSON.stringify({ slug: "r", state: "working" }));
	writeFileSync(join(h.stateDir, "status", "a.json"), JSON.stringify({ slug: "a", state: "idle" }));
	const { pi, at } = await h.session();
	h.emit(need({ ts: T0 + 1 }));
	h.emit('{"v":1,"id":"half-writ', true);
	pi.failSend = 2;
	await at(2);
	await at(25); // send throws → backoff 5 s
	assert.equal(pi.sent.length, 0);
	await at(28);
	await at(31); // throws again → backoff 10 s
	await at(35);
	assert.equal(pi.sent.length, 0);
	await at(42);
	assert.equal(pi.sent.length, 1);
	assert.match(pi.sent[0].message.content, /Still running: 1 \(r\)/);
	assert.equal(h.seen().a, 1, "cursor stops before the partial line");
});

test("P2 validSeen drops junk; parsed inbox is cached until the file changes", async (t) => {
	const h = await setup(t);
	assert.deepEqual(h.ext.validSeen({ a: 1, b: -1, c: "2", d: 1.5, e: 0 }), { a: 1, e: 0 });
	assert.deepEqual(h.ext.validSeen([1]), {});
	h.worker("a");
	h.emit(ev());
	const regs = [{ slug: "a", lead: { terminal: LEAD } }];
	const w1 = h.ext.readWakeWorld(h.stateDir, regs, {});
	const w2 = h.ext.readWakeWorld(h.stateDir, regs, {});
	assert.equal(w1.events[0], w2.events[0], "same parsed object while unchanged");
	h.emit(ev({ summary: "second" }));
	const w3 = h.ext.readWakeWorld(h.stateDir, regs, {});
	assert.equal(w3.events.length, 2);
});
