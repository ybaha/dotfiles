// S7b: verified footer, digest verify tags, plan hints and the stale-done self-check.
import assert from "node:assert/strict";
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
const mod = await import(pathToFileURL(extensionPath).href);

const T0 = 1_800_000_000;
const LEAD = "t1";
const SHA = "a".repeat(40);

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
		sha: SHA,
		ahead: 1,
		dirty: 0,
		source: "worker",
		...over,
	};
}
const w = (slug, finished = true) => ({ slug, group: null, next: false, finished });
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
const after = (sec) => T0 + 1 + sec;

test("verifyStateOf: running first, then the result must describe the done marker's head", () => {
	const marker = { slug: "api", sha: SHA };
	const ok = { v: 1, slug: "api", ok: true, head: SHA };
	const cases = [
		{ name: "no result", result: undefined, marker, running: false, want: "unverified" },
		{ name: "no marker", result: ok, marker: undefined, running: false, want: "unverified" },
		{ name: "ok for this head", result: ok, marker, running: false, want: "verified" },
		{ name: "failed for this head", result: { ...ok, ok: false }, marker, running: false, want: "failed" },
		{ name: "ok for another head", result: { ...ok, head: "b".repeat(40) }, marker, running: false, want: "unverified" },
		{ name: "failed for another head", result: { ...ok, ok: false, head: "b".repeat(40) }, marker, running: false, want: "unverified" },
		{ name: "marker without sha", result: ok, marker: { slug: "api", sha: "" }, running: false, want: "unverified" },
		{ name: "marker sha not a string", result: ok, marker: { sha: 7 }, running: false, want: "unverified" },
		{ name: "short marker sha for this head", result: ok, marker: { slug: "api", sha: SHA.slice(0, 7) }, running: false, want: "verified" },
		{ name: "short result head for this marker", result: { ...ok, head: SHA.slice(0, 12) }, marker, running: false, want: "verified" },
		{
			name: "short marker sha for another head",
			result: { ...ok, head: "b".repeat(40) },
			marker: { slug: "api", sha: SHA.slice(0, 7) },
			running: false,
			want: "unverified",
		},
		{ name: "too short to compare", result: { ...ok, head: SHA.slice(0, 6) }, marker, running: false, want: "unverified" },
		{ name: "not hex, so no prefix match", result: ok, marker: { slug: "api", sha: "zzzzzzzz" }, running: false, want: "unverified" },
		{ name: "limited result never verifies", result: { ...ok, limited: true }, marker, running: false, want: "unverified" },
		{
			name: "limited result for another head",
			result: { ...ok, ok: false, limited: true, head: "b".repeat(40) },
			marker,
			running: false,
			want: "unverified",
		},
		{ name: "not limited still verifies", result: { ...ok, limited: false }, marker, running: false, want: "verified" },
		{ name: "result without ok", marker, running: false, want: "unverified", result: { head: SHA } },
		{ name: "result head not a string", marker, running: false, want: "unverified", result: { ok: true, head: 5 } },
		{ name: "result is a string", result: "nope", marker, running: false, want: "unverified" },
		{ name: "result is an array", result: [ok], marker, running: false, want: "unverified" },
		{ name: "running wins over a failed result", result: { ...ok, ok: false }, marker, running: true, want: "running" },
		{ name: "running wins over no result", result: undefined, marker: undefined, running: true, want: "running" },
	];
	for (const c of cases) assert.equal(mod.verifyStateOf(c.result, c.marker, c.running), c.want, c.name);
});

test("footer: an unread done report is ready only when verified", () => {
	const input = {
		slugs: ["a", "b", "c"],
		workerState: () => "idle",
		inboxFlags: () => ({ done: true, needs: false }),
		seen: {},
		ledgerNeedYou: 0,
	};
	// Without a verify lookup the old behaviour is unchanged: every unread done report is ready.
	assert.deepEqual(mod.aggregateLeadCounts(input), { needsFounder: 0, running: 0, unreadReports: 3, unverified: 0 });
	const states = { a: "verified", b: "failed", c: "running" };
	const counted = mod.aggregateLeadCounts({ ...input, verifyState: (slug) => states[slug] });
	assert.deepEqual(counted, { needsFounder: 0, running: 0, unreadReports: 1, unverified: 2 });
	assert.deepEqual(mod.aggregateLeadCounts({ ...input, verifyState: () => "unverified" }), {
		needsFounder: 0,
		running: 0,
		unreadReports: 0,
		unverified: 3,
	});
	assert.equal(mod.summarizeCounts({ ...input, verifyState: () => "unverified" }), "3 unverified");
	assert.equal(mod.summarizeCounts({ ...input, verifyState: () => "verified" }), "3 ready");

	assert.equal(mod.formatFooterCounts({ needYou: 0, running: 0, ready: 1, unverified: 2 }), "1 ready · 2 unverified");
	assert.equal(mod.formatFooterCounts({ needYou: 0, running: 0, ready: 0, unverified: 2 }), "2 unverified");
	assert.equal(mod.formatFooterCounts({ needYou: 1, running: 2, ready: 1, unverified: 0 }), "1 need you · 2 running · 1 ready");
	assert.equal(mod.formatFooterCounts({ needYou: 0, running: 0, ready: 0 }), undefined);

	assert.match(mod.buildHiddenNote({ unreadReports: 1, needsFounder: 0, running: 0, unverified: 2 }), /2 done, unverified/);
	assert.match(mod.buildHiddenNote({ unreadReports: 0, needsFounder: 0, running: 0, unverified: 1 }), /^hidden: 1 done, unverified/);
	assert.equal(mod.buildHiddenNote({ unreadReports: 0, needsFounder: 0, running: 0, unverified: 0 }), undefined);
});

test("digest: the Finished line carries the verification state when a lookup is given", () => {
	const states = { a: "verified", b: "unverified", c: "failed", d: "running" };
	const events = ["a", "b", "c", "d"].map((slug) => ev({ slug }));
	const workers = ["a", "b", "c", "d"].map((slug) => w(slug));
	const tagged = mod.decideWake(events, workers, st({ firstPendingAt: after(0) }), after(61), {
		verifyState: (slug) => states[slug],
	});
	assert.equal(tagged.reason, "wake");
	assert.match(tagged.digest, /- a: shipped \(1 ahead, 0 dirty\) \[verified\]/);
	assert.match(tagged.digest, /- b: shipped \(1 ahead, 0 dirty\) \[unverified\]/);
	assert.match(tagged.digest, /- c: shipped \(1 ahead, 0 dirty\) \[verify failed\]/);
	assert.match(tagged.digest, /- d: shipped \(1 ahead, 0 dirty\) \[verifying\]/);

	const plain = mod.decideWake(events, workers, st({ firstPendingAt: after(0) }), after(61));
	assert.doesNotMatch(plain.digest, /\[verified\]|\[unverified\]|\[verifying\]|\[verify failed\]/);
	assert.match(plain.digest, /- a: shipped \(1 ahead, 0 dirty\)\n/);

	// Legacy lines never get a tag: they carry no head to compare.
	const legacy = mod.buildDigest(
		[{ legacy: true, slug: "old", kind: "done", ts: after(0), summary: "legacy report" }],
		[],
		{ verifyState: () => "verified" },
	);
	assert.match(legacy.text, /old: legacy report \(earlier\)/);
	assert.doesNotMatch(legacy.text, /\[verified\]/);
});

function planDoc(tasks, over = {}) {
	return {
		v: 1,
		project: "fixture",
		name: "speedrun",
		repo: "/repo",
		base: "0".repeat(40),
		merge_required: false,
		tasks: tasks.map((t) => ({ brief: "b.md", role: "impl", group: null, blocked_by: [], ...t })),
		...over,
	};
}

test("planHint: ready = pending tasks whose dependencies are done", () => {
	const fans = planDoc([
		{ slug: "a", status: "verified" },
		{ slug: "b", status: "pending", blocked_by: ["a"] },
		{ slug: "c", status: "pending", blocked_by: ["a"] },
	]);
	const hint = mod.planHint(fans, new Set());
	assert.deepEqual(hint, {
		ready: 2,
		blocked: 0,
		line: "Plan speedrun: 2 ready, 0 blocked. Run `plan.sh next speedrun` to start the next ready tasks.",
	});

	// A live verify result counts like a stored `verified`, and only deps matter (A itself is ready).
	const live = planDoc([
		{ slug: "a", status: "pending" },
		{ slug: "b", status: "pending", blocked_by: ["a"] },
	]);
	assert.deepEqual(mod.planHint(live, new Set(["a"])), {
		ready: 2,
		blocked: 0,
		line: "Plan speedrun: 2 ready, 0 blocked. Run `plan.sh next speedrun` to start the next ready tasks.",
	});
	assert.deepEqual(mod.planHint(live, new Set()).blocked, 1, "no verify result: a is ready, b waits");

	// merge_required: only `merged` (never `verified`, never a live result) opens the next task.
	const mergeRequired = planDoc(
		[
			{ slug: "a", status: "verified" },
			{ slug: "b", status: "pending", blocked_by: ["a"] },
			{ slug: "c", status: "pending", blocked_by: ["a"] },
		],
		{ merge_required: true },
	);
	assert.deepEqual(mod.planHint(mergeRequired, new Set(["a"])), {
		ready: 0,
		blocked: 2,
		line: "Plan speedrun: 0 ready, 2 blocked. Run `plan.sh next speedrun` to start the next ready tasks.",
	});
	const merged = planDoc(mergeRequired.tasks.map((t) => (t.slug === "a" ? { ...t, status: "merged" } : t)), {
		merge_required: true,
	});
	assert.equal(mod.planHint(merged, new Set()).ready, 2);

	// A chain and unknown dependencies.
	const chain = planDoc([
		{ slug: "a", status: "verified" },
		{ slug: "b", status: "pending", blocked_by: ["a"] },
		{ slug: "c", status: "pending", blocked_by: ["b"] },
		{ slug: "d", status: "pending", blocked_by: ["gone"] },
	]);
	const chainHint = mod.planHint(chain, new Set());
	assert.equal(chainHint.ready, 1, "only b");
	assert.equal(chainHint.blocked, 2, "c waits for b, d for a task that is not in the plan");

	// Nothing pending (running/done/verified/merged/failed all count as not pending) → null.
	assert.equal(mod.planHint(planDoc([{ slug: "a", status: "merged" }, { slug: "b", status: "running" }]), new Set()), null);
});

test("digest: plan hints fill the tail and are dropped before event lines", () => {
	const planLine = `Plan speedrun: 1 ready, 0 blocked. Run \`plan.sh next speedrun\` to start the next ready tasks.`;
	const small = mod.decideWake([ev()], [w("api")], st({ firstPendingAt: after(0) }), after(61), {
		planHints: () => [planLine],
	});
	assert.equal(small.wake, true);
	assert.match(small.digest, /Plan speedrun: 1 ready, 0 blocked/);
	assert.match(small.digest, /Ask the founder only for only-you items\.$/);
	assert.ok(small.digest.indexOf(planLine) < small.digest.indexOf("Still running:"), "plan hint sits before the running line");

	// A full digest keeps every event line it would have kept without plans and drops the plan hint.
	const many = Array.from({ length: 40 }, (_, i) => ev({ slug: `w${i}`, summary: "x".repeat(190) }));
	const workers = many.map((e) => w(e.slug));
	const withoutPlan = mod.decideWake(many, workers, st({ firstPendingAt: after(0) }), after(61));
	const withPlan = mod.decideWake(many, workers, st({ firstPendingAt: after(0) }), after(61), {
		planHints: () => [`Plan ${"x".repeat(300)}`],
	});
	assert.ok(withoutPlan.digest.length <= mod.WAKE.digestMax);
	assert.ok(withPlan.digest.length <= mod.WAKE.digestMax, String(withPlan.digest.length));
	for (const e of withoutPlan.shown) assert.match(withPlan.digest, new RegExp(`- ${e.slug}: `), e.slug);
	assert.equal(withPlan.shown.length, withoutPlan.shown.length, "plan hints never displace events");
	assert.doesNotMatch(withPlan.digest, /Plan x{100}/);
	assert.match(withPlan.digest, /Ask the founder only for only-you items\.$/);
});

test("lastDoneOf: only the latest worker-source report counts, and it must be a done", () => {
	const done = ev();
	const seen = { id: done.id, ts: done.ts, seen: true };
	const legacy = { legacy: true, slug: "api", kind: "done", ts: T0, summary: "old report" };
	const cases = [
		{ name: "a seen done", parsed: [done], firstIndex: 0, cursor: 1, want: seen },
		{ name: "the cursor is past it", parsed: [done], firstIndex: 0, cursor: 2, want: seen },
		{ name: "the cursor sits at the done line", parsed: [done], firstIndex: 0, cursor: 0, want: { ...seen, seen: false } },
		{ name: "absolute index 5, cursor 5", parsed: [done], firstIndex: 5, cursor: 5, want: { ...seen, seen: false } },
		{ name: "absolute index 5, cursor 6", parsed: [done], firstIndex: 5, cursor: 6, want: seen },
		{ name: "later worker progress", parsed: [done, ev({ kind: "progress" })], firstIndex: 0, cursor: 2, want: null },
		{
			name: "later worker need",
			parsed: [done, ev({ kind: "need", question: "which?", rec: "the first" })],
			firstIndex: 0,
			cursor: 2,
			want: null,
		},
		{
			name: "a later watcher line is skipped",
			parsed: [done, ev({ kind: "exited", source: "watcher", summary: "hc says gone" })],
			firstIndex: 0,
			cursor: 2,
			want: seen,
		},
		{ name: "legacy lines are skipped", parsed: [legacy, done], firstIndex: 0, cursor: 2, want: seen },
		{ name: "legacy only", parsed: [legacy], firstIndex: 0, cursor: 1, want: null },
		{ name: "an unreadable line is skipped", parsed: [null, done], firstIndex: 1, cursor: 3, want: seen },
		{ name: "nothing at all", parsed: [], firstIndex: 0, cursor: 0, want: null },
	];
	for (const c of cases) assert.deepEqual(mod.lastDoneOf(c.parsed, c.firstIndex, c.cursor), c.want, c.name);
});

test("readPlans: this project's valid plan files only", (t) => {
	const plansDir = mkdtempSync(join(tmpdir(), "lead-quality-plans-"));
	const cwd = mkdtempSync(join(tmpdir(), "lead-quality-cwd-"));
	t.after(() => {
		rmSync(plansDir, { recursive: true, force: true });
		rmSync(cwd, { recursive: true, force: true });
	});
	const dir = join(plansDir, "fixture");
	mkdirSync(dir, { recursive: true });
	const doc = planDoc([{ slug: "a", status: "pending" }]);
	writeFileSync(join(dir, "speedrun.json"), JSON.stringify(doc));
	writeFileSync(join(dir, "broken.json"), "{not json");
	writeFileSync(join(dir, "invalid.json"), JSON.stringify({ ...doc, v: 2 }));
	writeFileSync(join(dir, "badstatus.json"), JSON.stringify(planDoc([{ slug: "a", status: "what" }])));
	writeFileSync(join(dir, "notes.txt"), "ignored");
	const env = { LEAD_PLANS_DIR: plansDir, LEDGER_PROJECT: "fixture" };
	assert.deepEqual(mod.readPlans(cwd, env), [doc]);
	assert.deepEqual(mod.readPlans(cwd, { ...env, LEDGER_PROJECT: "other" }), []);
	assert.deepEqual(mod.readPlans(cwd, { ...env, LEAD_PLANS_DIR: join(plansDir, "missing") }), []);
	assert.equal(mod.isPlanDoc(doc), true);
	assert.equal(mod.isPlanDoc({ ...doc, tasks: [{ slug: "a" }] }), false);
	assert.equal(mod.isPlanDoc(null), false);
});

test("staleDone: a seen done 15 min old that nobody reviewed re-wakes once", () => {
	const base = {
		workers: [
			{
				slug: "api",
				lastDone: { id: "id-1", ts: after(0), seen: true },
				markerPresent: true,
				verdictMtime: null,
			},
		],
		reminded: {},
		now: after(16 * 60),
	};
	const one = (over = {}, workerOver = {}) => ({
		workers: [{ ...base.workers[0], ...workerOver }],
		reminded: over.reminded ?? {},
		now: over.now ?? base.now,
		...(over.verifyState ? { verifyState: over.verifyState } : {}),
		...(over.startedAt !== undefined ? { startedAt: over.startedAt } : {}),
	});
	const cases = [
		{ name: "16 min old", input: one(), want: 1 },
		{ name: "14 min old", input: one({ now: after(14 * 60) }), want: 0 },
		{ name: "done older than this engine's start", input: one({ startedAt: after(60) }), want: 0 },
		{ name: "startedAt before the done", input: one({ startedAt: after(-3600) }), want: 1 },
		{ name: "not yet seen", input: one({}, { lastDone: { id: "id-1", ts: after(0), seen: false } }), want: 0 },
		{ name: "no done report", input: one({}, { lastDone: null }), want: 0 },
		{ name: "marker removed (fix.sh/close.sh)", input: one({}, { markerPresent: false }), want: 0 },
		{ name: "verdict after the done", input: one({}, { verdictMtime: after(60) }), want: 0 },
		{ name: "verdict before the done", input: one({}, { verdictMtime: after(-60) }), want: 1 },
		{ name: "already reminded for this done id", input: one({ reminded: { api: "id-1" } }), want: 0 },
		{ name: "a new done id re-wakes", input: one({ reminded: { api: "id-0" } }), want: 1 },
	];
	for (const c of cases) assert.equal(mod.staleDone(c.input).length, c.want, c.name);

	const [item] = mod.staleDone(one({ verifyState: () => "verified" }));
	assert.deepEqual(item, { slug: "api", eventId: "id-1", ageSec: 960, verified: "verified" });
	assert.equal(mod.staleDone(one())[0].verified, "unverified", "no lookup falls back to unverified");
});

test("decideWake: a stale-only wake passes every gate and says what waits on the lead", () => {
	const stale = [{ slug: "api", eventId: "id-1", ageSec: 960, verified: "unverified" }];
	const workers = [w("api")];
	const d = mod.decideWake([], workers, st(), after(961), { stale });
	assert.equal(d.reason, "wake");
	assert.equal(d.wake, true);
	assert.deepEqual(d.worthy, []);
	assert.deepEqual(d.shown, []);
	assert.deepEqual(d.stale, stale);
	assert.match(d.digest, /Waiting on you:/);
	assert.match(d.digest, /- api: done 16 min ago \[unverified\], not reviewed or merged yet \(review-pack\.sh api\)/);
	assert.match(d.digest, /Ask the founder only for only-you items\.$/);
	assert.equal(d.firstPendingAt, null, "a stale wake leaves no coalesce window");

	const verified = mod.decideWake([], workers, st(), after(961), {
		stale: [{ ...stale[0], verified: "verified" }],
	});
	assert.match(verified.digest, /\[verified\]/);

	const gates = [
		{ name: "disabled", state: st({ enabled: false }), reason: "disabled" },
		{ name: "hourly cap", state: st({ wakeTimes: Array.from({ length: 8 }, (_, i) => after(600 + i * 30)) }), reason: "cap" },
		{ name: "min gap", state: st({ lastWakeAt: after(900), wakeTimes: [after(900)] }), reason: "min-gap" },
		{ name: "busy", state: st({ idle: false }), reason: "busy" },
		{ name: "pending messages", state: st({ pendingMessages: true }), reason: "busy" },
		{ name: "compacting", state: st({ compacting: true }), reason: "busy" },
		{ name: "founder active 30 s ago", state: st({ founderActiveAt: after(930) }), reason: "founder-active" },
	];
	for (const g of gates) {
		const r = mod.decideWake([], workers, g.state, after(961), { stale });
		assert.equal(r.reason, g.reason, g.name);
		assert.equal(r.wake, false, g.name);
		assert.equal(r.digest, "", g.name);
	}
	const capHit = mod.decideWake([], workers, gates[1].state, after(961), { stale });
	assert.equal(capHit.capHit, true);

	// A stale strike with nothing else stays quiet once the lead is quiet again.
	assert.equal(mod.decideWake([], workers, st({ lastWakeAt: after(-200) }), after(961), { stale }).reason, "wake");
	assert.equal(mod.decideWake([], workers, st(), after(961), { stale: [] }).reason, "nothing");
});

test("engine: one re-wake per stale done, none on the following ticks", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-quality-state-"));
	const reviewsDir = mkdtempSync(join(tmpdir(), "lead-quality-reviews-"));
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevReviews = process.env.LEAD_REVIEWS_DIR;
	process.env.WORKTREE_WATCHERS_DIR = stateDir;
	process.env.LEAD_REVIEWS_DIR = reviewsDir;
	t.after(() => {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevReviews === undefined) delete process.env.LEAD_REVIEWS_DIR;
		else process.env.LEAD_REVIEWS_DIR = prevReviews;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(reviewsDir, { recursive: true, force: true });
	});
	const done = ev({ slug: "api" });
	writeFileSync(join(stateDir, "api.json"), JSON.stringify({ slug: "api", lead: { terminal: LEAD } }));
	mkdirSync(join(stateDir, "inbox"), { recursive: true });
	writeFileSync(join(stateDir, "inbox", "api.jsonl"), `${JSON.stringify(done)}\n`);
	mkdirSync(join(stateDir, "done"), { recursive: true });
	writeFileSync(join(stateDir, "done", "api.json"), JSON.stringify({ slug: "api", sha: SHA, ahead: 1, dirty: 0, at: "2026-01-01T00:00:00Z" }));

	const sent = [];
	let now = T0;
	const engine = mod.createWakeEngine({ now: () => now, send: (digest) => sent.push(digest), notify: () => {} });
	engine.start(LEAD, { isIdle: () => true, hasPendingMessages: () => false, ui: { getEditorText: () => "" } }, "startup");
	const regs = [{ slug: "api", lead: { terminal: LEAD } }];
	const seen = { api: 1 };

	now = after(899);
	assert.equal(engine.tick(regs, seen)?.reason, "nothing", "14 min 59 s: too early");
	now = after(901);
	const first = engine.tick(regs, seen);
	assert.equal(first?.reason, "wake");
	assert.equal(sent.length, 1);
	assert.match(sent[0], /Waiting on you:/);
	assert.match(sent[0], /- api: done 15 min ago \[unverified\], not reviewed or merged yet \(review-pack\.sh api\)/);

	now = after(910);
	assert.equal(engine.tick(regs, seen)?.reason, "nothing", "the next tick is quiet");
	now = after(3600);
	assert.equal(engine.tick(regs, seen)?.reason, "nothing", "each done re-wakes at most once");
	assert.equal(sent.length, 1);

	const persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(persist.reminded, { api: done.id });
	assert.deepEqual(persist.wakeTimes, [after(901)]);
});

test("digest: the Waiting on you block is capped and never pushes out the fixed tail", () => {
	const stale = Array.from({ length: 8 }, (_, i) => ({
		slug: `w${i}`,
		eventId: `id-${i}`,
		ageSec: 960,
		verified: i === 0 ? "verified" : "unverified",
	}));
	const events = [ev({ slug: "a" }), ev({ slug: "b", kind: "need", question: "ship it?", rec: "yes" })];
	const d = mod.decideWake(events, [], st({ firstPendingAt: after(0) }), after(61), { stale });
	assert.equal(d.wake, true);
	assert.ok(d.digest.length <= mod.WAKE.digestMax, String(d.digest.length));
	assert.match(d.digest, /Still running: 0\./);
	assert.match(d.digest, /Ask the founder only for only-you items\.$/);
	assert.match(d.digest, /- a: shipped \(1 ahead, 0 dirty\)/);
	assert.match(d.digest, /Waiting on you:/);
	assert.equal(mod.WAKE.staleMax, 3);
	const staleLines = d.digest.split("\n").filter((line) => /^- w\d: done /.test(line));
	assert.equal(staleLines.length, mod.WAKE.staleMax, "the block is capped");
	assert.match(d.digest, /\n\+5 more waiting \(where\.sh\)\n/);
	assert.deepEqual(d.stale, stale.slice(0, 3), "only the printed stale reports are reminded");
	assert.equal(d.shown.length, 2, "every event line still made it");

	// Long events plus a plan hint still cannot push the closing instruction or the tail out.
	const heavy = Array.from({ length: 40 }, (_, i) => ev({ slug: `e${i}`, summary: "x".repeat(190) }));
	const heavyD = mod.decideWake(heavy, [], st({ firstPendingAt: after(0) }), after(61), {
		stale,
		planHints: () => ["Plan speedrun: 1 ready, 0 blocked. Run `plan.sh next speedrun` to start the next ready tasks."],
	});
	assert.ok(heavyD.digest.length <= mod.WAKE.digestMax, String(heavyD.digest.length));
	assert.match(heavyD.digest, /Ask the founder only for only-you items\.$/);
	assert.match(heavyD.digest, /Still running: 0\./);
	assert.ok(heavyD.stale.length <= mod.WAKE.staleMax);
	for (const s of heavyD.stale) assert.match(heavyD.digest, new RegExp(`- ${s.slug}: done `));

	// A full digest with fewer stale reports than the cap: the summary line still fits the budget.
	const tight = mod.decideWake(heavy, [], st({ firstPendingAt: after(0) }), after(61), { stale: stale.slice(0, 3) });
	assert.ok(tight.digest.length <= mod.WAKE.digestMax, String(tight.digest.length));
	assert.match(tight.digest, /Ask the founder only for only-you items\.$/);
	assert.match(tight.digest, /Still running: 0\./);
});

test("planHints: the getter runs only when a digest is actually built", () => {
	let calls = 0;
	const planHints = () => {
		calls++;
		return ["Plan speedrun: 1 ready, 0 blocked. Run `plan.sh next speedrun` to start the next ready tasks."];
	};
	assert.equal(mod.decideWake([], [], st(), after(0), { planHints }).reason, "nothing");
	assert.equal(calls, 0, "nothing to report: no plan read");
	assert.equal(
		mod.decideWake([ev()], [w("api")], st({ idle: false, firstPendingAt: after(0) }), after(61), { planHints }).reason,
		"busy",
	);
	assert.equal(calls, 0, "busy: no plan read");
	const woken = mod.decideWake([ev()], [w("api")], st({ firstPendingAt: after(0) }), after(61), { planHints });
	assert.equal(woken.reason, "wake");
	assert.equal(calls, 1, "one read per digest");
	assert.match(woken.digest, /Plan speedrun: 1 ready/);
});

test("engine: a capped stale block reminds exactly the reports it printed", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-quality-state-"));
	const reviewsDir = mkdtempSync(join(tmpdir(), "lead-quality-reviews-"));
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevReviews = process.env.LEAD_REVIEWS_DIR;
	process.env.WORKTREE_WATCHERS_DIR = stateDir;
	process.env.LEAD_REVIEWS_DIR = reviewsDir;
	t.after(() => {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevReviews === undefined) delete process.env.LEAD_REVIEWS_DIR;
		else process.env.LEAD_REVIEWS_DIR = prevReviews;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(reviewsDir, { recursive: true, force: true });
	});
	const slugs = Array.from({ length: 8 }, (_, i) => `w${i}`);
	mkdirSync(join(stateDir, "inbox"), { recursive: true });
	mkdirSync(join(stateDir, "done"), { recursive: true });
	const ids = {};
	for (const slug of slugs) {
		const done = ev({ slug });
		ids[slug] = done.id;
		writeFileSync(join(stateDir, `${slug}.json`), JSON.stringify({ slug, lead: { terminal: LEAD } }));
		writeFileSync(join(stateDir, "inbox", `${slug}.jsonl`), `${JSON.stringify(done)}\n`);
		writeFileSync(
			join(stateDir, "done", `${slug}.json`),
			JSON.stringify({ slug, sha: SHA, ahead: 1, dirty: 0, at: "2026-01-01T00:00:00Z" }),
		);
	}

	const sent = [];
	let now = T0;
	const engine = mod.createWakeEngine({ now: () => now, send: (digest) => sent.push(digest), notify: () => {} });
	engine.start(LEAD, { isIdle: () => true, hasPendingMessages: () => false, ui: { getEditorText: () => "" } }, "startup");
	const regs = slugs.map((slug) => ({ slug, lead: { terminal: LEAD } }));
	const seen = Object.fromEntries(slugs.map((slug) => [slug, 1]));

	now = after(901);
	assert.equal(engine.tick(regs, seen)?.reason, "wake");
	assert.equal(sent.length, 1);
	assert.match(sent[0], /\+5 more waiting \(where\.sh\)/);
	let persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(persist.reminded, { w0: ids.w0, w1: ids.w1, w2: ids.w2 });

	// The remaining five wake on a later tick, under the normal min gap.
	now = after(901 + 200);
	assert.equal(engine.tick(regs, seen)?.reason, "wake");
	assert.equal(sent.length, 2);
	persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(Object.keys(persist.reminded), ["w0", "w1", "w2", "w3", "w4", "w5"]);

	now = after(901 + 400);
	assert.equal(engine.tick(regs, seen)?.reason, "wake");
	persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(Object.keys(persist.reminded), slugs);
	now = after(901 + 900);
	assert.equal(engine.tick(regs, seen)?.reason, "nothing", "nothing left to remind");
	assert.equal(sent.length, 3);
});

test("engine: a rejected async send never burns the reminder; the wake retries after the backoff", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-quality-state-"));
	const reviewsDir = mkdtempSync(join(tmpdir(), "lead-quality-reviews-"));
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevReviews = process.env.LEAD_REVIEWS_DIR;
	process.env.WORKTREE_WATCHERS_DIR = stateDir;
	process.env.LEAD_REVIEWS_DIR = reviewsDir;
	t.after(() => {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevReviews === undefined) delete process.env.LEAD_REVIEWS_DIR;
		else process.env.LEAD_REVIEWS_DIR = prevReviews;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(reviewsDir, { recursive: true, force: true });
	});
	const done = ev({ slug: "api" });
	writeFileSync(join(stateDir, "api.json"), JSON.stringify({ slug: "api", lead: { terminal: LEAD } }));
	mkdirSync(join(stateDir, "inbox"), { recursive: true });
	writeFileSync(join(stateDir, "inbox", "api.jsonl"), `${JSON.stringify(done)}\n`);
	mkdirSync(join(stateDir, "done"), { recursive: true });
	writeFileSync(join(stateDir, "done", "api.json"), JSON.stringify({ slug: "api", sha: SHA, ahead: 1, dirty: 0, at: "2026-01-01T00:00:00Z" }));

	const sent = [];
	let attempts = 0;
	let now = T0;
	const engine = mod.createWakeEngine({
		now: () => now,
		send: (digest) => {
			attempts++;
			if (attempts === 1) return Promise.reject(new Error("pi is not ready"));
			sent.push(digest);
			return undefined;
		},
		notify: () => {},
	});
	engine.start(LEAD, { isIdle: () => true, hasPendingMessages: () => false, ui: { getEditorText: () => "" } }, "startup");
	const regs = [{ slug: "api", lead: { terminal: LEAD } }];
	const seen = { api: 1 };

	now = after(901);
	assert.equal(engine.tick(regs, seen)?.reason, "wake");
	await new Promise((resolve) => setImmediate(resolve));
	let persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(persist.reminded, {}, "a rejected send does not consume the reminder");
	assert.deepEqual(persist.wakeTimes, [], "and does not count against the hourly cap");

	now = after(903);
	assert.equal(engine.tick(regs, seen)?.reason, "backoff", "inside the 5 s send backoff");
	now = after(910);
	assert.equal(engine.tick(regs, seen)?.reason, "wake", "the same stale done wakes again");
	assert.equal(sent.length, 1);
	persist = JSON.parse(readFileSync(join(stateDir, "lead-wake", `${LEAD}.json`), "utf-8"));
	assert.deepEqual(persist.reminded, { api: done.id });

	now = after(1300);
	assert.equal(engine.tick(regs, seen)?.reason, "nothing", "and only once");
	assert.equal(sent.length, 1);
});

test("engine: reminders for workers that are gone are pruned when saving", async (t) => {
	const stateDir = mkdtempSync(join(tmpdir(), "lead-quality-state-"));
	const reviewsDir = mkdtempSync(join(tmpdir(), "lead-quality-reviews-"));
	const prevWatchers = process.env.WORKTREE_WATCHERS_DIR;
	const prevReviews = process.env.LEAD_REVIEWS_DIR;
	process.env.WORKTREE_WATCHERS_DIR = stateDir;
	process.env.LEAD_REVIEWS_DIR = reviewsDir;
	t.after(() => {
		if (prevWatchers === undefined) delete process.env.WORKTREE_WATCHERS_DIR;
		else process.env.WORKTREE_WATCHERS_DIR = prevWatchers;
		if (prevReviews === undefined) delete process.env.LEAD_REVIEWS_DIR;
		else process.env.LEAD_REVIEWS_DIR = prevReviews;
		rmSync(stateDir, { recursive: true, force: true });
		rmSync(reviewsDir, { recursive: true, force: true });
	});
	mkdirSync(join(stateDir, "lead-wake"), { recursive: true });
	const persistPath = join(stateDir, "lead-wake", `${LEAD}.json`);
	writeFileSync(
		persistPath,
		JSON.stringify({
			enabled: true,
			wakeTimes: [],
			lastWakeAt: null,
			capNotifiedAt: null,
			startedAt: T0,
			reminded: { gone: "id-gone", api: "id-api" },
		}),
	);
	writeFileSync(join(stateDir, "api.json"), JSON.stringify({ slug: "api", lead: { terminal: LEAD } }));

	const engine = mod.createWakeEngine({ now: () => T0 + 10, send: () => undefined, notify: () => {} });
	engine.start(LEAD, { isIdle: () => true, hasPendingMessages: () => false, ui: { getEditorText: () => "" } }, "reload");
	engine.tick([{ slug: "api", lead: { terminal: LEAD } }], {});
	const persist = JSON.parse(readFileSync(persistPath, "utf-8"));
	assert.deepEqual(persist.reminded, { api: "id-api" }, "the closed worker's reminder is dropped");
});
