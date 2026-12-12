import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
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
const schemaPath = join(here, "../files/home/.pi/agent/skills/lead/schemas/inbox-event.v1.json");
const mod = await import(pathToFileURL(extensionPath).href);
const {
	EVENT_FIELDS,
	EVENT_KINDS,
	EVENT_LIMITS,
	EVENT_PATTERNS,
	EVENT_SOURCES,
	EVENT_VERSION,
	WAKE,
	decideWake,
	isFinished,
	parseEvent,
	parseLine,
} = mod;

const T0 = 1_800_000_000;
const LEAD = "t1";

function ev(over = {}) {
	return {
		v: 1,
		id: randomUUID(),
		ts: T0 + 1,
		slug: "api",
		lead: LEAD,
		kind: "done",
		summary: "shipped",
		group: null,
		next: false,
		question: null,
		options: [],
		rec: null,
		only_you: false,
		sha: "a".repeat(40),
		ahead: 1,
		dirty: 0,
		source: "worker",
		...over,
	};
}
const need = (over = {}) => ev({ kind: "need", summary: "db?", question: "Which db?", rec: "sqlite", ...over });
const w = (slug, finished, group = null, next = false) => ({ slug, group, next, finished });
function st(over = {}) {
	return {
		lead: LEAD,
		startedAt: T0,
		enabled: true,
		firstPendingAt: null,
		lastWakeAt: null,
		wakeTimes: [],
		idle: true,
		pendingMessages: false,
		founderActiveAt: null,
		...over,
	};
}

test("schema, Python and TS agree on fields, enums and limits", () => {
	const schema = JSON.parse(readFileSync(schemaPath, "utf-8"));
	assert.deepEqual(Object.keys(schema.properties), [...EVENT_FIELDS]);
	assert.deepEqual(schema.required, [...EVENT_FIELDS]);
	assert.equal(schema.additionalProperties, false);
	assert.deepEqual(schema.properties.kind.enum, [...EVENT_KINDS]);
	assert.deepEqual(schema.properties.source.enum, [...EVENT_SOURCES]);
	assert.equal(schema.properties.v.const, EVENT_VERSION);
	const p = schema.properties;
	assert.equal(p.summary.maxLength, EVENT_LIMITS.summary);
	assert.equal(p.question.maxLength, EVENT_LIMITS.question);
	assert.equal(p.rec.maxLength, EVENT_LIMITS.rec);
	assert.equal(p.options.maxItems, EVENT_LIMITS.options);
	assert.equal(p.options.items.maxLength, EVENT_LIMITS.option);
	assert.equal(p.slug.maxLength, EVENT_LIMITS.slug);
	assert.equal(p.group.maxLength, EVENT_LIMITS.group);
	assert.equal(p.lead.maxLength, EVENT_LIMITS.lead);
	for (const name of Object.keys(EVENT_PATTERNS)) assert.equal(p[name].pattern, EVENT_PATTERNS[name], name);
	// Text patterns (ECMA-262, as JSON Schema uses them) agree with parseEvent on blank/control text.
	for (const name of ["summary", "question", "rec"]) {
		const re = new RegExp(p[name].pattern, "u");
		for (const bad of ["", "   ", "x\ny", "del\x7f"]) {
			assert.equal(re.test(bad), false, `${name} ${JSON.stringify(bad)}`);
			assert.equal(parseEvent(name === "summary" ? ev({ summary: bad }) : need({ [name]: bad })), null);
		}
		assert.equal(re.test("a b 🚀"), true);
	}
	// Python side: events.py exposes the same names (checked against the same schema file in test_lead_events.py).
	const py = execFileSync(
		"python3",
		["-c", "import sys, json; sys.path.insert(0, sys.argv[1]); import events; print(json.dumps({'fields': list(events.FIELDS), 'kinds': [k.value for k in events.Kind], 'sources': [s.value for s in events.Source], 'limits': events.LIMITS}))", join(here, "../files/home/.pi/agent/skills/lead/lib")],
		{ encoding: "utf-8", timeout: 20_000 },
	);
	const got = JSON.parse(py);
	assert.deepEqual(got.fields, [...EVENT_FIELDS]);
	assert.deepEqual(got.kinds, [...EVENT_KINDS]);
	assert.deepEqual(got.sources, [...EVENT_SOURCES]);
	assert.deepEqual(got.limits, { ...EVENT_LIMITS });
});

test("parseEvent accepts valid v1 events and rejects everything else", () => {
	assert.equal(parseEvent(ev())?.kind, "done");
	assert.deepEqual(parseEvent(need({ options: ["a", "b"], only_you: true }))?.options, ["a", "b"]);
	const bad = [
		{ ...ev(), extra: 1 },
		(() => {
			const x = ev();
			delete x.group;
			return x;
		})(),
		ev({ v: 2 }),
		ev({ kind: "blocked" }),
		ev({ source: "lead" }),
		ev({ summary: "x".repeat(201) }),
		ev({ summary: "two\nlines" }),
		ev({ summary: " " }),
		ev({ ahead: -1 }),
		ev({ dirty: 1.5 }),
		ev({ sha: "XYZ" }),
		ev({ id: "nope" }),
		ev({ slug: "Bad_Slug" }),
		ev({ rec: "x" }),
		need({ rec: null }),
		need({ question: null }),
		need({ options: ["a", "b", "c", "d", "e"] }),
		need({ options: ["o".repeat(61)] }),
		need({ rec: "r".repeat(121) }),
		"not an object",
		null,
		[],
	];
	for (const x of bad) assert.equal(parseEvent(x), null, JSON.stringify(x)?.slice(0, 80));
});

test("parseLine maps legacy lines and never upgrades them", () => {
	const legacy = parseLine(JSON.stringify({ ts: 5, slug: "api", kind: "blocked", msg: "worker t2 blocked" }));
	assert.deepEqual(legacy, { legacy: true, slug: "api", kind: "stalled", ts: 5, summary: "worker t2 blocked" });
	assert.equal(parseLine(JSON.stringify({ kind: "weird" })), null);
	assert.equal(parseLine("{not json"), null);
	assert.equal(parseLine(JSON.stringify({ ...ev(), v: 1, kind: "nope" })), null);
});

test("isFinished uses the latest decisive report", () => {
	assert.equal(isFinished([]), false);
	assert.equal(isFinished([ev()]), true);
	assert.equal(isFinished([ev(), need()]), false);
	assert.equal(isFinished([need(), ev({ kind: "failed", summary: "x" })]), true);
	assert.equal(isFinished([ev(), ev({ kind: "progress", summary: "again" })]), false);
	assert.equal(isFinished([ev(), ev({ kind: "progress", summary: "nudged", source: "watcher" })]), true);
	assert.equal(isFinished([{ legacy: true, slug: "a", kind: "done", ts: 1, summary: "x" }]), true);
});

const after = (sec) => T0 + 1 + sec;

test("decideWake table", () => {
	const g = "phase1";
	const cases = [
		{
			name: "mid-group done does not wake",
			events: [ev({ group: g })],
			workers: [w("api", true, g), w("web", false, g)],
			state: st({ firstPendingAt: T0 }),
			now: after(600),
			reason: "nothing",
		},
		{
			name: "last of group wakes once the window passed",
			events: [ev({ group: g }), ev({ slug: "web", group: g })],
			workers: [w("api", true, g), w("web", true, g), w("other", false)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake",
		},
		{
			name: "last of group still coalescing at 30 s",
			events: [ev({ group: g }), ev({ slug: "web", group: g })],
			workers: [w("api", true, g), w("web", true, g), w("other", false)],
			state: st({ firstPendingAt: after(0) }),
			now: after(30),
			reason: "coalescing",
		},
		{
			name: "done with next wakes mid-group",
			events: [ev({ group: g, next: true })],
			workers: [w("api", true, g, true), w("web", false, g)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake",
		},
		{
			name: "solo done wakes",
			events: [ev()],
			workers: [w("api", true), w("web", false, g)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake",
		},
		{
			name: "done leaving zero running wakes even mid-group",
			events: [ev({ group: g })],
			workers: [w("api", true, g)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake",
		},
		{
			name: "need wakes fast (20 s)",
			events: [need()],
			workers: [w("api", false), w("web", false)],
			state: st({ firstPendingAt: after(0) }),
			now: after(21),
			reason: "wake",
		},
		{
			name: "need ignores the 3 min gap",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), lastWakeAt: after(-30), wakeTimes: [after(-30)] }),
			now: after(21),
			reason: "wake",
		},
		{
			name: "non-urgent within 3 min of last wake waits",
			events: [ev({ kind: "stalled", summary: "quiet", source: "watcher" })],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), lastWakeAt: after(-60), wakeTimes: [after(-60)] }),
			now: after(61),
			reason: "min-gap",
		},
		{
			name: "cap: 8 wakes in the last hour",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), wakeTimes: Array.from({ length: 8 }, (_, i) => after(-3000 + i * 300)) }),
			now: after(30),
			reason: "cap",
			capHit: true,
		},
		{
			name: "cap window slides: old wakes do not count",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), wakeTimes: Array.from({ length: 8 }, (_, i) => after(-7200 + i)) }),
			now: after(30),
			reason: "wake",
		},
		{
			name: "events older than extension start never wake",
			events: [need({ ts: T0 - 10 })],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0) }),
			now: after(600),
			reason: "nothing",
		},
		{
			name: "another lead's events never wake",
			events: [need({ lead: "t9" })],
			workers: [w("api", false)],
			state: st(),
			now: after(600),
			reason: "nothing",
		},
		{
			name: "legacy events never wake",
			events: [{ legacy: true, slug: "api", kind: "failed", ts: after(0), summary: "err" }],
			workers: [w("api", true)],
			state: st(),
			now: after(600),
			reason: "nothing",
		},
		{
			name: "progress and idle never wake",
			events: [ev({ kind: "progress", summary: "x" }), ev({ kind: "idle", summary: "y", source: "watcher" })],
			workers: [w("api", false)],
			state: st(),
			now: after(600),
			reason: "nothing",
		},
		{
			name: "founder typed 30 s ago: deferred",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), founderActiveAt: after(0) }),
			now: after(30),
			reason: "founder-active",
		},
		{
			name: "founder quiet for 91 s: delivered",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), founderActiveAt: after(-61) }),
			now: after(30),
			reason: "wake",
		},
		{
			name: "chat busy: deferred",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), idle: false }),
			now: after(30),
			reason: "busy",
		},
		{
			name: "pending messages: deferred",
			events: [need()],
			workers: [w("api", false)],
			state: st({ firstPendingAt: after(0), pendingMessages: true }),
			now: after(30),
			reason: "busy",
		},
		{
			name: "exited after done is not news",
			events: [ev(), ev({ kind: "exited", summary: "gone", source: "watcher" })],
			workers: [w("api", true), w("web", false, g)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake", // the solo done itself still wakes
			worthyKinds: ["done"],
		},
		{
			name: "exited without a report wakes",
			events: [ev({ kind: "exited", summary: "gone", source: "watcher" })],
			workers: [w("api", true), w("web", false)],
			state: st({ firstPendingAt: after(0) }),
			now: after(61),
			reason: "wake",
		},
		{
			name: "disabled never wakes",
			events: [need()],
			workers: [w("api", false)],
			state: st({ enabled: false, firstPendingAt: after(0) }),
			now: after(600),
			reason: "disabled",
		},
	];
	for (const c of cases) {
		const d = decideWake(c.events, c.workers, c.state, c.now);
		assert.equal(d.reason, c.reason, c.name);
		assert.equal(d.wake, c.reason === "wake", c.name);
		assert.equal(d.capHit, c.capHit === true, c.name);
		if (c.worthyKinds) assert.deepEqual(d.worthy.map((e) => e.kind), c.worthyKinds, c.name);
		if (d.wake) assert.equal(d.firstPendingAt, null, c.name);
	}
});

test("first wake-worthy event starts the coalesce window", () => {
	const d = decideWake([ev()], [w("api", true)], st(), after(5));
	assert.equal(d.reason, "coalescing");
	assert.equal(d.firstPendingAt, after(5));
	const quiet = decideWake([], [w("api", false)], st({ firstPendingAt: after(0) }), after(5));
	assert.equal(quiet.firstPendingAt, null);
});

test("digest: plain, bounded, names questions, rec, only_you, running and the instruction", () => {
	const events = [
		ev({ slug: "api", summary: "api done" }),
		need({ slug: "db", question: "Which db?", rec: "sqlite", options: ["sqlite", "pg"], only_you: true }),
		ev({ slug: "web", kind: "failed", summary: "build broke; tried x" }),
		ev({ slug: "web", kind: "progress", summary: "not shown" }),
	];
	const d = decideWake(events, [w("api", true), w("db", false), w("web", true), w("ops", false)], st({ firstPendingAt: after(0) }), after(30));
	assert.equal(d.wake, true);
	assert.ok(d.digest.length <= WAKE.digestMax);
	assert.match(d.digest, /api: api done \(1 ahead, 0 dirty\)/);
	assert.match(d.digest, /db: Which db\? rec: sqlite; options: sqlite \| pg \[only the founder can answer\]/);
	assert.match(d.digest, /web failed: build broke/);
	assert.doesNotMatch(d.digest, /not shown/);
	assert.match(d.digest, /Still running: 2 \(db, ops\)/);
	assert.match(d.digest, /Continue your plan\. Decide reversible things yourself and log them in the ledger\. Ask the founder only for only-you items\.$/);
	const many = Array.from({ length: 40 }, (_, i) => ev({ slug: `w${i}`, summary: "x".repeat(190) }));
	const big = decideWake(many, many.map((e) => w(e.slug, true)), st({ firstPendingAt: after(0) }), after(61));
	assert.ok(big.digest.length <= WAKE.digestMax, String(big.digest.length));
	assert.match(big.digest, /Ask the founder only for only-you items\.$/);
});

// --- mock Pi: the real extension, real state files, a burst of three done events -------------

function withEnv(vars, fn) {
	const prev = {};
	for (const [k, v] of Object.entries(vars)) {
		prev[k] = process.env[k];
		if (v === undefined) delete process.env[k];
		else process.env[k] = v;
	}
	return Promise.resolve()
		.then(fn)
		.finally(() => {
			for (const [k, v] of Object.entries(prev)) {
				if (v === undefined) delete process.env[k];
				else process.env[k] = v;
			}
		});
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

function mockCtx(cwd, editor = () => "") {
	const statuses = [];
	const notes = [];
	return {
		statuses,
		notes,
		mode: "tui",
		cwd,
		isIdle: () => true,
		hasPendingMessages: () => false,
		ui: {
			setStatus: (key, text) => statuses.push([key, text]),
			getEditorText: editor,
			notify: (text, level) => notes.push([text, level]),
		},
	};
}

test("mock Pi: a burst of 3 done events in one group → exactly one hidden followUp wake", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-wake-state-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-wake-cwd-"));
	t.after(() => {
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	});
	await withEnv(
		{ WORKTREE_WATCHERS_DIR: stateDir, HC_TERMINAL_ID: LEAD, LEAD_AUTOWAKE: undefined, LEDGER_DIR: join(stateDir, "ledger"), LEDGER_PROJECT: "fixture" },
		async () => {
			t.mock.timers.enable({ apis: ["Date"], now: T0 * 1000 });
			const ext = await import(`${pathToFileURL(extensionPath).href}?v=${Date.now()}-burst`);
			const pi = mockPi();
			ext.default(pi);
			const ctx = mockCtx(cwd);
			await pi.handlers.session_start({}, ctx);
			mkdirSync(join(stateDir, "inbox"), { recursive: true });
			for (const [i, slug] of ["a", "b", "c"].entries()) {
				writeFileSync(join(stateDir, `${slug}.json`), JSON.stringify({ slug, lead: { terminal: LEAD, cwd }, group: "g1", next: false }));
				writeFileSync(join(stateDir, "inbox", `${slug}.jsonl`), `${JSON.stringify(ev({ slug, group: "g1", ts: T0 + 1 + i }))}\n`);
			}
			const at = async (sec) => {
				t.mock.timers.setTime((T0 + sec) * 1000);
				await pi.handlers.agent_settled({}, ctx);
			};
			await at(5);
			await at(30);
			assert.equal(pi.sent.length, 0, "coalescing for 60 s");
			await at(70);
			await at(75);
			await at(400);
			assert.equal(pi.sent.length, 1);
			const [{ message, options }] = pi.sent;
			assert.equal(message.customType, "lead-wake");
			assert.equal(message.display, false);
			assert.deepEqual(options, { deliverAs: "followUp", triggerTurn: true });
			assert.match(message.content, /- a: shipped[\s\S]*- b: shipped[\s\S]*- c: shipped/);
			const seen = JSON.parse(readFileSync(join(stateDir, "inbox-seen", `${LEAD}.json`), "utf-8"));
			assert.deepEqual(seen, { a: 1, b: 1, c: 1 });
			// /autowake off persists per lead and shows in the footer
			await pi.commands.autowake.handler("off", ctx);
			assert.equal(JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8")).enabled, false);
			assert.deepEqual(ctx.notes.at(-1), ["autowake off", "info"]);
			assert.match(ctx.statuses.at(-1)[1], /autowake off/);
			await pi.handlers.session_shutdown({}, ctx);
		},
	);
});

test("mock Pi: founder typing defers the wake; LEAD_AUTOWAKE=0 disables it", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-wake-state2-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-wake-cwd2-"));
	t.after(() => {
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	});
	await withEnv({ WORKTREE_WATCHERS_DIR: stateDir, HC_TERMINAL_ID: LEAD, LEAD_AUTOWAKE: undefined, LEDGER_DIR: join(stateDir, "ledger") }, async () => {
		t.mock.timers.enable({ apis: ["Date"], now: T0 * 1000 });
		const ext = await import(`${pathToFileURL(extensionPath).href}?v=${Date.now()}-typing`);
		const pi = mockPi();
		ext.default(pi);
		let draft = "";
		const ctx = mockCtx(cwd, () => draft);
		await pi.handlers.session_start({}, ctx);
		mkdirSync(join(stateDir, "inbox"), { recursive: true });
		writeFileSync(join(stateDir, "a.json"), JSON.stringify({ slug: "a", lead: { terminal: LEAD, cwd } }));
		writeFileSync(join(stateDir, "inbox", "a.jsonl"), `${JSON.stringify(need({ slug: "a", ts: T0 + 1 }))}\n`);
		const at = async (sec) => {
			t.mock.timers.setTime((T0 + sec) * 1000);
			await pi.handlers.agent_settled({}, ctx);
		};
		await at(2);
		draft = "hey, about the";
		await at(25); // editor changed → founder active
		assert.equal(pi.sent.length, 0);
		await pi.handlers.input({ text: "x", source: "interactive" }, ctx);
		await at(100); // sent at T0+25 (input), 75 s ago
		assert.equal(pi.sent.length, 0);
		await at(120);
		assert.equal(pi.sent.length, 1);
		await pi.handlers.session_shutdown({}, ctx);

		process.env.LEAD_AUTOWAKE = "0";
		writeFileSync(join(stateDir, "inbox-seen", `${LEAD}.json`), "{}");
		const pi2 = mockPi();
		ext.default(pi2);
		t.mock.timers.setTime((T0 - 5) * 1000);
		await pi2.handlers.session_start({}, ctx);
		for (const sec of [30, 200, 900]) {
			t.mock.timers.setTime((T0 + sec) * 1000);
			await pi2.handlers.agent_settled({}, ctx);
		}
		assert.equal(pi2.sent.length, 0);
		await pi2.handlers.session_shutdown({}, ctx);
	});
});

test("integration dry run: report.sh → engine (first done of a group: no wake; last: one wake)", () => {
	const out = execFileSync("node", [join(here, "lead-wake-dryrun.mjs")], { encoding: "utf-8", timeout: 60_000 });
	assert.match(out, /dry run OK/);
});

test("review fixes: code-point lengths, watcher failed, exit after a reported failed, full digest, seen key", () => {
	assert.ok(parseEvent(ev({ summary: "🚀".repeat(200) })));
	assert.equal(parseEvent(ev({ summary: "🚀".repeat(201) })), null);
	assert.equal(mod.textLength("🚀a"), 2);

	const watcherFailed = ev({ kind: "failed", summary: "worker terminal reports an error", source: "watcher" });
	assert.equal(isFinished([watcherFailed]), false, "hc error is not a final report");
	assert.equal(isFinished([ev({ kind: "failed", summary: "gave up" })]), true);
	const slow = decideWake([watcherFailed], [w("api", false)], st({ firstPendingAt: after(0) }), after(21));
	assert.equal(slow.reason, "coalescing", "watcher failed waits the normal 60 s");
	assert.equal(decideWake([watcherFailed], [w("api", false)], st({ firstPendingAt: after(0) }), after(61)).reason, "wake");

	const exited = ev({ kind: "exited", summary: "gone", source: "watcher" });
	const reported = { ...w("api", true), reported: true };
	assert.equal(decideWake([exited], [reported, w("web", false)], st({ firstPendingAt: after(0) }), after(61)).reason, "nothing");
	assert.equal(mod.reportedFinal([ev({ kind: "failed", summary: "x" }), exited]), true);
	assert.equal(mod.reportedFinal([ev({ kind: "failed", summary: "x" }), need()]), false);

	const legacy = { legacy: true, slug: "old", kind: "done", ts: 1, summary: "legacy report" };
	const preStart = need({ slug: "db", ts: T0 - 100, question: "Before reload?" });
	const d = decideWake([legacy, preStart, ev({ slug: "api" })], [w("api", true), w("old", true), w("db", false)], st({ firstPendingAt: after(0) }), after(61));
	assert.equal(d.wake, true);
	assert.match(d.digest, /old: legacy report \(earlier\)/);
	assert.match(d.digest, /db: Before reload\? rec: sqlite/);

	assert.equal(mod.leadKey("m1/t1:x"), "m1_t1_x");
	assert.equal(mod.leadKey(undefined), "default");
});
