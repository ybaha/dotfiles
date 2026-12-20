/**
 * Lead session: footer (N need you · N running · N ready), hidden note on founder messages,
 * and auto-wake: typed worker events (skills/lead/schemas/inbox-event.v1.json) wake this chat
 * with one hidden message only when it matters (decideWake).
 */

import { execFile } from "node:child_process";
import {
	closeSync,
	existsSync,
	mkdirSync,
	openSync,
	readFileSync,
	readdirSync,
	readSync,
	realpathSync,
	renameSync,
	statSync,
	writeFileSync,
} from "node:fs";
import { userInfo } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

const STATUS_KEY = "lead-inbox";
const POLL_MS = 3000;
export const MAX_INBOX_BYTES = 1024 * 1024;
const TAIL_BYTES = 256 * 1024;
const DONE_KINDS = new Set(["done", "idle"]);
// Legacy watcher kinds (blocked, error, stall) plus v1 kinds that need attention.
const NEEDS_KINDS = new Set(["blocked", "error", "exited", "stall", "need", "failed", "stalled"]);
const LINE_COUNT_CHUNK = 64 * 1024;
const lineCountCache = new Map<string, number>();

export type WorkerReg = {
	slug: string;
	lead?: { terminal?: string; cwd?: string };
	group?: string | null;
	next?: boolean;
	/** Earlier lead terminals this worker was adopted from (status.sh --adopt); their events still count. */
	adoptedFrom?: string[];
};
type RawInboxLine = { kind?: string };
export type LedgerDoc = { items?: Array<{ kind?: string; status?: string; ref?: string }> };

// ---------------------------------------------------------------------------------------------
// Inbox event v1. Mirrors skills/lead/schemas/inbox-event.v1.json and lib/events.py
// (tests assert the three agree on fields, enums and limits).
// ---------------------------------------------------------------------------------------------

export const EVENT_VERSION = 1;
export const EVENT_KINDS = ["done", "need", "failed", "stalled", "exited", "idle", "progress"] as const;
export const EVENT_SOURCES = ["worker", "watcher"] as const;
export const EVENT_FIELDS = [
	"v",
	"id",
	"ts",
	"slug",
	"lead",
	"kind",
	"summary",
	"group",
	"next",
	"question",
	"options",
	"rec",
	"only_you",
	"sha",
	"ahead",
	"dirty",
	"source",
] as const;
export const EVENT_LIMITS = {
	slug: 16,
	lead: 64,
	summary: 200,
	group: 32,
	question: 300,
	options: 4,
	option: 60,
	rec: 120,
} as const;
export const EVENT_PATTERNS = {
	slug: "^[a-z0-9]+(-[a-z0-9]+)*$",
	group: "^[a-z0-9][a-z0-9_-]*$",
	sha: "^[0-9a-f]{7,64}$",
	id: "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
	lead: "^[A-Za-z0-9_./:-]*$",
} as const;

export type EventKind = (typeof EVENT_KINDS)[number];
export type EventSource = (typeof EVENT_SOURCES)[number];
export type InboxEvent = {
	v: 1;
	id: string;
	ts: number;
	slug: string;
	lead: string;
	kind: EventKind;
	summary: string;
	group: string | null;
	next: boolean;
	question: string | null;
	options: string[];
	rec: string | null;
	only_you: boolean;
	sha: string | null;
	ahead: number | null;
	dirty: number | null;
	source: EventSource;
};
/** A pre-v1 line (no `v`): readable for footer and finished-state, never wakes. */
export type LegacyEvent = { legacy: true; slug: string; kind: EventKind; ts: number; summary: string };
export type AnyEvent = InboxEvent | LegacyEvent;

const RE = {
	slug: new RegExp(EVENT_PATTERNS.slug),
	group: new RegExp(EVENT_PATTERNS.group),
	sha: new RegExp(EVENT_PATTERNS.sha),
	id: new RegExp(EVENT_PATTERNS.id),
	lead: new RegExp(EVENT_PATTERNS.lead),
	control: /[\u0000-\u001f\u007f]/,
};
const FIELD_SET: ReadonlySet<string> = new Set(EVENT_FIELDS);
const LEGACY_KINDS: Readonly<Record<string, EventKind>> = {
	done: "done",
	idle: "idle",
	blocked: "stalled",
	error: "failed",
	exited: "exited",
	stall: "stalled",
	nudged: "progress",
};

function isRecord(x: unknown): x is Record<string, unknown> {
	return typeof x === "object" && x !== null && !Array.isArray(x);
}
function isKind(x: unknown): x is EventKind {
	return typeof x === "string" && (EVENT_KINDS as readonly string[]).includes(x);
}
function isSource(x: unknown): x is EventSource {
	return typeof x === "string" && (EVENT_SOURCES as readonly string[]).includes(x);
}
/** Length in code points, like Python's len() in events.py (emoji count once). */
export function textLength(x: string): number {
	return [...x].length;
}
function oneLine(x: unknown, max: number): x is string {
	return typeof x === "string" && x.trim().length > 0 && textLength(x) <= max && !RE.control.test(x);
}
function optLine(x: unknown, max: number): x is string | null {
	return x === null || oneLine(x, max);
}
function count(x: unknown): x is number | null {
	return x === null || (typeof x === "number" && Number.isInteger(x) && x >= 0);
}

/** Runtime guard for one v1 event; null for anything that does not match the schema exactly. */
export function parseEvent(x: unknown): InboxEvent | null {
	if (!isRecord(x)) return null;
	const keys = Object.keys(x);
	if (keys.length !== EVENT_FIELDS.length || keys.some((k) => !FIELD_SET.has(k))) return null;
	const { v, id, ts, slug, lead, kind, summary, group, next, question, options, rec, only_you, sha, ahead, dirty, source } = x;
	if (v !== EVENT_VERSION) return null;
	if (typeof id !== "string" || !RE.id.test(id)) return null;
	if (typeof ts !== "number" || !Number.isFinite(ts) || ts < 0) return null;
	if (typeof slug !== "string" || slug.length > EVENT_LIMITS.slug || !RE.slug.test(slug)) return null;
	if (typeof lead !== "string" || lead.length > EVENT_LIMITS.lead || !RE.lead.test(lead)) return null;
	if (!isKind(kind) || !isSource(source)) return null;
	if (!oneLine(summary, EVENT_LIMITS.summary)) return null;
	if (group !== null && (typeof group !== "string" || group.length > EVENT_LIMITS.group || !RE.group.test(group))) return null;
	if (typeof next !== "boolean" || typeof only_you !== "boolean") return null;
	if (!optLine(question, EVENT_LIMITS.question) || !optLine(rec, EVENT_LIMITS.rec)) return null;
	if (!Array.isArray(options) || options.length > EVENT_LIMITS.options) return null;
	const opts: string[] = [];
	for (const o of options as unknown[]) {
		if (!oneLine(o, EVENT_LIMITS.option)) return null;
		opts.push(o);
	}
	if (kind === "need") {
		if (question === null || rec === null) return null;
	} else if (question !== null || rec !== null || opts.length > 0 || only_you) {
		return null;
	}
	if (sha !== null && (typeof sha !== "string" || !RE.sha.test(sha))) return null;
	if (!count(ahead) || !count(dirty)) return null;
	return {
		v: EVENT_VERSION,
		id,
		ts,
		slug,
		lead,
		kind,
		summary,
		group,
		next,
		question,
		options: opts,
		rec,
		only_you,
		sha,
		ahead,
		dirty,
		source,
	};
}

/** One inbox line → v1 event, legacy view, or null (unreadable). */
export function parseLine(line: string): AnyEvent | null {
	let x: unknown;
	try {
		x = JSON.parse(line);
	} catch {
		return null;
	}
	if (!isRecord(x)) return null;
	if ("v" in x) return parseEvent(x);
	const kind = typeof x.kind === "string" ? LEGACY_KINDS[x.kind] : undefined;
	if (!kind) return null;
	return {
		legacy: true,
		slug: typeof x.slug === "string" ? x.slug : "",
		kind,
		ts: typeof x.ts === "number" ? x.ts : 0,
		summary: typeof x.msg === "string" ? x.msg : kind,
	};
}

export function isLegacy(e: AnyEvent): e is LegacyEvent {
	return "legacy" in e;
}

// ---------------------------------------------------------------------------------------------
// Wake policy (pure).
// ---------------------------------------------------------------------------------------------

export const WAKE = {
	coalesceSec: 60,
	urgentCoalesceSec: 20,
	minGapSec: 180,
	maxPerHour: 8,
	founderQuietSec: 90,
	digestMax: 1200,
	/** Each digest line is clipped to this many characters (a need line: question ≤ 100 + rec ≤ 120 + extras). */
	lineMax: 320,
	/** A fresh (non-reload) start catches up on unread events this far back. */
	catchUpSec: 1800,
	/** A compaction that never reports back stops blocking wakes after this long. */
	compactingMaxSec: 600,
	backoffBaseSec: 5,
	backoffMaxSec: 300,
	/** A done the lead already saw, this old and still unreviewed, re-wakes it once (staleDone). */
	staleDoneSec: 900,
	/** At most this many stale done reports go into one digest; the rest are counted in one line. */
	staleMax: 3,
} as const;

/** The worker's latest report; `seen` = the lead's /inbox cursor already passed that line. */
export type LastDone = { id: string; ts: number; seen: boolean };

export type WakeWorker = {
	slug: string;
	group: string | null;
	next: boolean;
	finished: boolean;
	/** The worker itself last reported done/failed (a later exit is not news). */
	reported?: boolean;
	/** Its terminal is working right now (status file); used for "Still running". */
	running?: boolean;
	/** Its latest worker report is a `done` (set by readWakeWorld); the stale-done self-check. */
	lastDone?: LastDone | null;
};
export type WakeState = {
	lead: string;
	startedAt: number;
	enabled: boolean;
	firstPendingAt: number | null;
	lastWakeAt: number | null;
	wakeTimes: number[];
	idle: boolean;
	pendingMessages: boolean;
	founderActiveAt: number | null;
	/** Pi is compacting this session (session_before_compact … session_compact[_failed]). */
	compacting?: boolean;
	/** Earlier lead terminals of adopted workers; events addressed to them count as ours. */
	aliases?: readonly string[];
};
export type WakeReason =
	| "disabled"
	| "nothing"
	| "coalescing"
	| "cap"
	| "min-gap"
	| "busy"
	| "founder-active"
	| "backoff"
	| "wake";
export type WakeDecision = {
	wake: boolean;
	reason: WakeReason;
	digest: string;
	worthy: InboxEvent[];
	/** Events written into the digest; only these (and progress/unreadable lines) are marked seen. */
	shown: AnyEvent[];
	/** Stale done reports written into the digest; the engine remembers exactly these in `reminded`. */
	stale: StaleDone[];
	firstPendingAt: number | null;
	capHit: boolean;
};

/** need, and failed reported by the worker itself; a watcher "failed" (hc error) is treated like stalled. */
function isUrgent(e: AnyEvent): boolean {
	return e.kind === "need" || (e.kind === "failed" && !isLegacy(e) && e.source === "worker");
}
/** done and exited end a worker; failed only when the worker reported it (hc error can be transient). */
function isFinal(e: AnyEvent): boolean {
	return e.kind === "done" || e.kind === "exited" || (e.kind === "failed" && !isLegacy(e) && e.source === "worker");
}
const CLOSING_INSTRUCTION =
	"Continue your plan. Decide reversible things yourself and log them in the ledger. Ask the founder only for only-you items.";

/** Events that may wake this chat: v1, addressed to this lead (or a lead it adopted from), not older than startedAt. */
export function relevantEvents(
	events: AnyEvent[],
	state: Pick<WakeState, "lead" | "startedAt" | "aliases">,
): InboxEvent[] {
	const out: InboxEvent[] = [];
	for (const e of events) {
		if (isLegacy(e)) continue;
		if (!state.lead || (e.lead !== state.lead && !(e.lead && state.aliases?.includes(e.lead)))) continue;
		if (e.ts < state.startedAt) continue;
		out.push(e);
	}
	return out;
}

export function isWakeWorthy(e: InboxEvent, workers: WakeWorker[], batch: InboxEvent[]): boolean {
	switch (e.kind) {
		case "need":
		case "failed":
		case "stalled":
			return true;
		case "exited":
			if (workers.some((w) => w.slug === e.slug && w.reported)) return false;
			return !batch.some((o) => o.slug === e.slug && (o.kind === "done" || (o.kind === "failed" && o.source === "worker")));
		case "done": {
			if (e.next) return true;
			if (!workers.some((w) => !w.finished)) return true;
			if (e.group === null) return true;
			const members = workers.filter((w) => w.group === e.group);
			return members.every((w) => w.finished);
		}
		default:
			return false;
	}
}

// ---------------------------------------------------------------------------------------------
// Verification state, plans and the stale-done self-check (pure policy).
// ---------------------------------------------------------------------------------------------

export type VerifyState = "verified" | "unverified" | "failed" | "running";

const SHA_PREFIX: RegExp = /^[0-9a-f]{7,64}$/;

/** Abbreviated and full ids name the same commit when one is a prefix of the other (git, >= 7 chars). */
function sameCommit(a: string, b: string): boolean {
	if (a === b) return true;
	const shorter = a.length <= b.length ? a : b;
	const longer = shorter === a ? b : a;
	if (shorter.length < 7) return false;
	if (!SHA_PREFIX.test(shorter) || !SHA_PREFIX.test(longer)) return false;
	return longer.startsWith(shorter);
}

/**
 * A done report is trusted only when the verify result describes the same HEAD the worker reported
 * done (`marker.sha`) — an abbreviated id and the full one name the same commit. A result for
 * another head says nothing about this report, and a limited one (no brief header) never verifies.
 */
export function verifyStateOf(result: unknown, marker: unknown, running: boolean): VerifyState {
	if (running) return "running";
	const ok = isRecord(result) ? result.ok : undefined;
	const head = isRecord(result) ? result.head : undefined;
	const reported = isRecord(marker) ? marker.sha : undefined;
	if (typeof ok !== "boolean" || typeof head !== "string" || typeof reported !== "string" || !reported) {
		return "unverified";
	}
	if (!sameCommit(head, reported)) return "unverified";
	if (isRecord(result) && result.limited === true) return "unverified";
	return ok ? "verified" : "failed";
}

const VERIFY_SUFFIX: Readonly<Record<VerifyState, string>> = {
	verified: "verified",
	unverified: "unverified",
	failed: "verify failed",
	running: "verifying",
};

/** Plan file as written by lib/plan.py (schemas/plan.v1.json). */
export type PlanStatus = "pending" | "running" | "done" | "verified" | "merged" | "failed";
export type PlanTask = {
	slug: string;
	brief: string;
	role: string;
	group: string | null;
	blocked_by: string[];
	status: PlanStatus;
};
export type PlanDoc = {
	v: 1;
	project: string;
	name: string;
	repo: string;
	base: string;
	merge_required: boolean;
	tasks: PlanTask[];
};
const PLAN_STATUSES: ReadonlySet<string> = new Set(["pending", "running", "done", "verified", "merged", "failed"]);
const PLAN_TEXT_FIELDS = ["project", "name", "repo", "base"] as const;

function isPlanTask(x: unknown): x is PlanTask {
	if (!isRecord(x)) return false;
	if (typeof x.slug !== "string" || !x.slug) return false;
	if (typeof x.brief !== "string" || typeof x.role !== "string") return false;
	if (x.group !== null && typeof x.group !== "string") return false;
	if (!Array.isArray(x.blocked_by) || x.blocked_by.some((d) => typeof d !== "string")) return false;
	return typeof x.status === "string" && PLAN_STATUSES.has(x.status);
}

export function isPlanDoc(x: unknown): x is PlanDoc {
	if (!isRecord(x)) return false;
	if (x.v !== 1) return false;
	for (const field of PLAN_TEXT_FIELDS) {
		if (typeof x[field] !== "string") return false;
	}
	if (typeof x.merge_required !== "boolean") return false;
	return Array.isArray(x.tasks) && x.tasks.every(isPlanTask);
}

export type PlanHint = { ready: number; blocked: number; line: string };

/**
 * `ready` = pending tasks whose dependencies are done: stored `verified`/`merged`, or a live verify
 * result; with `merge_required` only `merged` counts. Null when no task is pending.
 */
export function planHint(plan: PlanDoc, verified: ReadonlySet<string>): PlanHint | null {
	const status = new Map<string, PlanStatus>();
	for (const task of plan.tasks) status.set(task.slug, task.status);
	const pending = plan.tasks.filter((task) => task.status === "pending");
	if (!pending.length) return null;
	const satisfied = (slug: string): boolean => {
		const stored = status.get(slug);
		if (plan.merge_required) return stored === "merged";
		return stored === "verified" || stored === "merged" || verified.has(slug);
	};
	const ready = pending.filter((task) => task.blocked_by.every(satisfied)).length;
	const blocked = pending.length - ready;
	return {
		ready,
		blocked,
		line: `Plan ${plan.name}: ${ready} ready, ${blocked} blocked. Run \`plan.sh next ${plan.name}\` to start the next ready tasks.`,
	};
}

export type StaleDone = { slug: string; eventId: string; ageSec: number; verified: VerifyState };

/**
 * Self-check for a lead waiting on itself: a done it already saw, `WAKE.staleDoneSec` old, still
 * registered (fix.sh/close.sh remove the marker), no verdict written after it and never reminded.
 * Each done event id re-wakes at most once (the engine persists `reminded`).
 */
export function staleDone(input: {
	workers: Array<{
		slug: string;
		lastDone: LastDone | null;
		markerPresent: boolean;
		verdictMtime: number | null;
	}>;
	reminded: Readonly<Record<string, string>>;
	now: number;
	/** The engine's start: a done from before it is history, not something this lead is waiting on. */
	startedAt?: number;
	verifyState?: (slug: string) => VerifyState;
}): StaleDone[] {
	const out: StaleDone[] = [];
	for (const worker of input.workers) {
		const done = worker.lastDone;
		if (!done || !done.seen || !worker.markerPresent) continue;
		if (input.startedAt !== undefined && done.ts < input.startedAt) continue;
		if (input.reminded[worker.slug] === done.id) continue;
		if (worker.verdictMtime !== null && worker.verdictMtime >= done.ts) continue;
		const ageSec = input.now - done.ts;
		if (ageSec < WAKE.staleDoneSec) continue;
		out.push({ slug: worker.slug, eventId: done.id, ageSec, verified: input.verifyState?.(worker.slug) ?? "unverified" });
	}
	return out;
}

function staleLine(stale: StaleDone): string {
	const minutes = Math.max(1, Math.floor(stale.ageSec / 60));
	const state = stale.verified === "verified" ? "verified" : "unverified";
	return `- ${stale.slug}: done ${minutes} min ago [${state}], not reviewed or merged yet (review-pack.sh ${stale.slug})`;
}

/** One line for the stale done reports that did not fit (they stay unreminded and re-wake later). */
function staleMoreLine(count: number): string {
	return `+${count} more waiting (where.sh)`;
}

function clip(text: string, max: number): string {
	return text.length <= max ? text : `${text.slice(0, Math.max(0, max - 1))}…`;
}

export type Digest = {
	text: string;
	included: AnyEvent[];
	omitted: number;
	/** Stale done reports actually written into the digest; the caller reminds only these. */
	includedStale: StaleDone[];
};

/** Optional inputs of the digest and the wake decision; everything is off when omitted. */
export type DigestExtras = {
	verifyState?: (slug: string) => VerifyState;
	/** One `Plan <name>: …` line per plan with pending tasks (planHint); only called when a digest is built. */
	planHints?: () => string[];
	stale?: StaleDone[];
};

function digestLine(
	e: AnyEvent,
	verifyState?: (slug: string) => VerifyState,
): { section: 0 | 1 | 2; line: string } | null {
	const old = isLegacy(e) ? " (earlier)" : "";
	if (e.kind === "progress") return null;
	if (e.kind === "need" && !isLegacy(e)) {
		// Clip the question, never the recommendation: the lead acts on rec.
		const opts = e.options.length ? `; options: ${clip(e.options.join(" | "), 60)}` : "";
		const who = e.only_you ? " [only the founder can answer]" : "";
		const q = clip(e.question ?? e.summary, 100);
		return { section: 0, line: `- ${e.slug}: ${q} rec: ${e.rec ?? "-"}${opts}${who}` };
	}
	if (e.kind === "done") {
		const git = isLegacy(e) || e.ahead === null ? "" : ` (${e.ahead} ahead, ${e.dirty ?? "?"} dirty)`;
		const verify = isLegacy(e) || !verifyState ? "" : ` [${VERIFY_SUFFIX[verifyState(e.slug)]}]`;
		return { section: 2, line: `- ${e.slug}: ${e.summary}${git}${verify}${old}` };
	}
	const by = !isLegacy(e) && e.source === "watcher" ? " (watcher)" : "";
	return { section: 1, line: `- ${e.slug} ${e.kind}${by}: ${e.summary}${old}` };
}

const SECTION_TITLES = ["Questions:", "Problems / quiet:", "Finished:", "Waiting on you:"] as const;

/**
 * Plain digest (≤ WAKE.digestMax): questions, then problems, then finished workers, then the stale
 * done reports waiting on the lead, each line clipped to WAKE.lineMax. Lines that do not fit are
 * counted as "+N more" and reported as not included, so the caller leaves them unseen for the next
 * wake. Progress is never shown. The head, the "Still running" line and the closing instruction are
 * budgeted first, so they always survive; stale reports are capped at WAKE.staleMax line-wise, and
 * plan hints (read last, and only when a digest is built) are the first thing to drop.
 */
export function buildDigest(events: AnyEvent[], workers: WakeWorker[], extras: DigestExtras = {}): Digest {
	type Item = { section: 0 | 1 | 2; line: string; event: AnyEvent } | { section: 3; line: string; stale: StaleDone };
	const items: Item[] = [];
	for (const e of events) {
		const d = digestLine(e, extras.verifyState);
		if (d) items.push({ section: d.section, line: clip(d.line, WAKE.lineMax), event: e });
	}
	const eventCount = items.length;
	const staleAll = extras.stale ?? [];
	for (const stale of staleAll.slice(0, WAKE.staleMax)) {
		items.push({ section: 3, line: clip(staleLine(stale), WAKE.lineMax), stale });
	}
	items.sort((a, b) => a.section - b.section);
	const running = workers.filter((w) => w.running ?? !w.finished).map((w) => w.slug);
	const head = "[lead auto-wake] Worker events since you last looked:";
	const tail = [
		`Still running: ${running.length}${running.length ? ` (${running.slice(0, 6).join(", ")})` : ""}.`,
		CLOSING_INSTRUCTION,
	].join("\n");
	// Room for the two "+N more" lines: events that did not fit, and the stale reports over the cap.
	// Includes the section title, which is printed even when every stale line is over the cap.
	const staleReserve = staleAll.length ? staleMoreLine(staleAll.length).length + 1 + SECTION_TITLES[3].length + 1 : 0;
	const moreReserve = 40 + staleReserve;
	let budget = WAKE.digestMax - head.length - tail.length - 2 - moreReserve;
	const kept: Item[] = [];
	let lastSection = -1;
	for (const it of items) {
		const cost = it.line.length + 1 + (it.section !== lastSection ? SECTION_TITLES[it.section].length + 1 : 0);
		if (cost > budget) continue;
		budget -= cost;
		kept.push(it);
		lastSection = it.section;
	}
	const shownEvents: Array<{ section: 0 | 1 | 2; line: string; event: AnyEvent }> = [];
	const shownStale: StaleDone[] = [];
	for (const it of kept) {
		if (it.section === 3) shownStale.push(it.stale);
		else shownEvents.push(it);
	}
	const omitted = eventCount - shownEvents.length;
	const staleOmitted = staleAll.length - shownStale.length;
	const lines: string[] = [];
	let current = -1;
	for (const it of shownEvents) {
		if (it.section !== current) {
			lines.push(SECTION_TITLES[it.section]);
			current = it.section;
		}
		lines.push(it.line);
	}
	if (omitted) lines.push(`+${omitted} more (status.sh --inbox)`);
	if (shownStale.length || staleOmitted) {
		lines.push(SECTION_TITLES[3]);
		for (const stale of shownStale) lines.push(clip(staleLine(stale), WAKE.lineMax));
		if (staleOmitted) lines.push(staleMoreLine(staleOmitted));
	}
	const body = lines.join("\n");
	// Plan hints are the first thing to drop: the room left after the event lines and the fixed tail.
	let room = WAKE.digestMax - (head.length + tail.length + 2 + body.length);
	const keptPlans: string[] = [];
	for (const line of (extras.planHints?.() ?? []).map((hint) => clip(hint, WAKE.lineMax))) {
		if (line.length + 1 > room) break;
		room -= line.length + 1;
		keptPlans.push(line);
	}
	const text = `${head}\n${[body, ...keptPlans].filter(Boolean).join("\n")}\n${tail}`;
	return {
		text,
		included: shownEvents.map((it) => it.event),
		omitted,
		includedStale: shownStale,
	};
}

/** Pure wake decision for one tick; `now` in unix seconds. */
export function decideWake(
	events: AnyEvent[],
	workers: WakeWorker[],
	state: WakeState,
	now: number,
	extras: DigestExtras = {},
): WakeDecision {
	const none = (
		reason: WakeReason,
		firstPendingAt: number | null,
		worthy: InboxEvent[] = [],
		capHit = false,
	): WakeDecision => ({
		wake: false,
		reason,
		digest: "",
		worthy,
		shown: [],
		stale: [],
		firstPendingAt,
		capHit,
	});
	if (!state.enabled) return none("disabled", null);
	const batch = relevantEvents(events, state);
	const worthy = batch.filter((e) => isWakeWorthy(e, workers, batch));
	const stale = extras.stale ?? [];
	if (!worthy.length && !stale.length) return none("nothing", null);
	// A stale-only wake is already coalesced by definition: the oldest done is 15 min old.
	const pending = worthy.length ? (state.firstPendingAt ?? now) : null;
	const urgent = worthy.some(isUrgent);
	if (worthy.length) {
		const windowSec = urgent ? WAKE.urgentCoalesceSec : WAKE.coalesceSec;
		if (now - (pending ?? now) < windowSec) return none("coalescing", pending, worthy);
	}
	const recent = state.wakeTimes.filter((t) => now - t < 3600);
	if (recent.length >= WAKE.maxPerHour) return none("cap", pending, worthy, true);
	if (!urgent && state.lastWakeAt !== null && now - state.lastWakeAt < WAKE.minGapSec) {
		return none("min-gap", pending, worthy);
	}
	if (!state.idle || state.pendingMessages || state.compacting) return none("busy", pending, worthy);
	if (state.founderActiveAt !== null && now - state.founderActiveAt < WAKE.founderQuietSec) {
		return none("founder-active", pending, worthy);
	}
	const digest = buildDigest(events, workers, extras);
	return {
		wake: true,
		reason: "wake",
		digest: digest.text,
		worthy,
		shown: digest.included,
		stale: digest.includedStale,
		firstPendingAt: null,
		capHit: false,
	};
}

/** The worker's own latest decisive report (done/failed/need/progress) is done or failed. */
export function reportedFinal(history: AnyEvent[]): boolean {
	for (let i = history.length - 1; i >= 0; i--) {
		const e = history[i];
		if (isLegacy(e) || e.source !== "worker") continue;
		return e.kind === "done" || e.kind === "failed";
	}
	return false;
}

/** A worker is finished when its latest decisive report is done/failed/exited (need or worker progress reopen it). */
export function isFinished(history: AnyEvent[]): boolean {
	for (let i = history.length - 1; i >= 0; i--) {
		const e = history[i];
		if (isFinal(e)) return true;
		if (e.kind === "need") return false;
		if (e.kind === "progress" && !isLegacy(e) && e.source === "worker") return false;
	}
	return false;
}

export const CONTEXT_WARN_DEFAULT_TOKENS = 400_000;
export const CONTEXT_REARM_RATIO = 0.7;

/** Token threshold for the lead context guard (`LEAD_CONTEXT_WARN_TOKENS` overrides the 400k default). */
export function contextWarnThreshold(env: NodeJS.ProcessEnv = process.env): number {
	const raw = env.LEAD_CONTEXT_WARN_TOKENS;
	if (raw !== undefined && raw.trim() !== "") {
		const value = Number(raw);
		if (Number.isFinite(value) && value > 0) return value;
	}
	return CONTEXT_WARN_DEFAULT_TOKENS;
}

export type ContextGuardDecision = { warn: boolean; armed: boolean };

/** Pure guard step: warn once at/above the threshold, re-arm only after usage drops below 70% of it. */
export function decideContextWarn(
	tokens: number | null | undefined,
	armed: boolean,
	threshold: number = CONTEXT_WARN_DEFAULT_TOKENS,
): ContextGuardDecision {
	if (typeof tokens !== "number" || !Number.isFinite(tokens) || tokens < 0) return { warn: false, armed };
	if (!armed) {
		if (tokens < threshold * CONTEXT_REARM_RATIO) return { warn: false, armed: true };
		return { warn: false, armed: false };
	}
	if (threshold > 0 && tokens >= threshold) return { warn: true, armed: false };
	return { warn: false, armed: true };
}

export function contextWarnMessage(tokens: number, threshold: number): string {
	return (
		`[lead context guard] This lead session is at ${Math.round(tokens)} tokens (threshold ${Math.round(threshold)}). ` +
		"Write STATUS.md now, then compact or start a fresh lead for the next phase. " +
		"Leads must never schedule their own periodic wakes."
	);
}

function stateDir(): string {
	return (
		process.env.WORKTREE_WATCHERS_DIR ?? join(process.env.HOME ?? "~", ".pi/agent/state/worktree-watchers")
	);
}

const HIDDEN_NOTE_COOLDOWN_MS = 10 * 60 * 1000;

let ui: { setStatus(key: string, text: string | undefined): void } | undefined;
let pollTimer: ReturnType<typeof setInterval> | undefined;
let leadTerminal: string | undefined;
let leadCwd: string | undefined;
let lastText: string | undefined;
let lastHiddenNoteText: string | undefined;
let lastHiddenNoteAt = 0;

function canonicalPath(path: string): string {
	try {
		return realpathSync(path);
	} catch {
		return resolve(path);
	}
}

function readJson<T>(path: string): T | undefined {
	try {
		return JSON.parse(readFileSync(path, "utf-8")) as T;
	} catch {
		return undefined;
	}
}

function readJsonBounded(path: string, maxBytes: number): LedgerDoc | undefined {
	try {
		if (!existsSync(path)) return undefined;
		const size = statSync(path).size;
		if (size > maxBytes) return undefined;
		return JSON.parse(readFileSync(path, "utf-8")) as LedgerDoc;
	} catch {
		return undefined;
	}
}

/** Refs (worker slugs) of open need/only-you ledger items. */
export function openLedgerRefs(doc: LedgerDoc | undefined): Set<string> {
	const refs = new Set<string>();
	for (const it of doc?.items ?? []) {
		if (it.status === "open" && (it.kind === "need" || it.kind === "only-you") && it.ref) refs.add(it.ref);
	}
	return refs;
}

export function countOpenLedger(doc: LedgerDoc | undefined): number {
	if (!doc?.items) return 0;
	return doc.items.filter((it) => it.status === "open" && (it.kind === "need" || it.kind === "only-you")).length;
}

export function sanitizeLedgerProject(name: string): string {
	const s = name.replace(/[^A-Za-z0-9_.-]/g, "_");
	return s && s !== "." && s !== ".." ? s : "_";
}

/** Basename of the main git repo root for cwd (linked worktrees resolve to common dir). */
export function resolveMainRepoProject(cwd: string, env: NodeJS.ProcessEnv = process.env): string {
	const override = env.LEDGER_PROJECT?.trim();
	if (override) return sanitizeLedgerProject(override);
	let dir = resolve(cwd);
	for (;;) {
		const dotGit = join(dir, ".git");
		if (existsSync(dotGit)) {
			let common = dotGit;
			try {
				if (statSync(dotGit).isFile()) {
					const line = readFileSync(dotGit, "utf-8").split("\n").find((l) => l.startsWith("gitdir:"));
					const gitdir = line?.slice(7).trim();
					if (gitdir) {
						const commondirFile = join(gitdir, "commondir");
						if (existsSync(commondirFile)) {
							const rel = readFileSync(commondirFile, "utf-8").trim();
							common = resolve(gitdir, rel);
						} else {
							common = gitdir;
						}
					}
				}
			} catch {
				return sanitizeLedgerProject(basename(dir));
			}
			return sanitizeLedgerProject(basename(dirname(common)));
		}
		const parent = dirname(dir);
		if (parent === dir) return sanitizeLedgerProject(basename(cwd));
		dir = parent;
	}
}

export function formatFooterCounts(counts: {
	needYou: number;
	running: number;
	ready: number;
	/** Unread done reports whose verify result is missing, failed, running or for another head. */
	unverified?: number;
}): string | undefined {
	const parts: string[] = [];
	if (counts.needYou) parts.push(`${counts.needYou} need you`);
	if (counts.running) parts.push(`${counts.running} running`);
	if (counts.ready) parts.push(`${counts.ready} ready`);
	if (counts.unverified) parts.push(`${counts.unverified} unverified`);
	return parts.length ? parts.join(" · ") : undefined;
}

export type LeadInboxCounts = {
	needsFounder: number;
	running: number;
	/** Unread done reports that verify confirmed (ready means verified). */
	unreadReports: number;
	/** Unread done reports that are not verified (no result, failed, running or another head). */
	unverified: number;
};

export function aggregateLeadCounts(input: {
	slugs: string[];
	workerState: (slug: string) => string | undefined;
	inboxFlags: (slug: string, seen: Record<string, number>) => { done: boolean; needs: boolean };
	seen: Record<string, number>;
	ledgerNeedYou: number;
	/** Slugs that already have an open ledger need/only-you item (report.sh need adds one); not counted twice. */
	ledgerRefs?: ReadonlySet<string>;
	/** Verify state per slug; without it every unread done report counts as ready (pre-verify behaviour). */
	verifyState?: (slug: string) => VerifyState;
}): LeadInboxCounts {
	let running = 0;
	let unreadReports = 0;
	let unverified = 0;
	let inboxNeeds = 0;
	for (const slug of input.slugs) {
		if (input.workerState(slug) === "working") running++;
		const flags = input.inboxFlags(slug, input.seen);
		if (flags.done) {
			if (!input.verifyState || input.verifyState(slug) === "verified") unreadReports++;
			else unverified++;
		}
		if (flags.needs && !input.ledgerRefs?.has(slug)) inboxNeeds++;
	}
	return {
		needsFounder: inboxNeeds + input.ledgerNeedYou,
		running,
		unreadReports,
		unverified,
	};
}

export function summarizeCounts(input: {
	slugs: string[];
	workerState: (slug: string) => string | undefined;
	inboxFlags: (slug: string, seen: Record<string, number>) => { done: boolean; needs: boolean };
	seen: Record<string, number>;
	ledgerNeedYou: number;
	verifyState?: (slug: string) => VerifyState;
}): string | undefined {
	const c = aggregateLeadCounts(input);
	return formatFooterCounts({
		needYou: c.needsFounder,
		running: c.running,
		ready: c.unreadReports,
		unverified: c.unverified,
	});
}

export function buildHiddenNote(counts: LeadInboxCounts): string | undefined {
	if (!counts.unreadReports && !counts.needsFounder && !counts.unverified) return undefined;
	const bits: string[] = [];
	if (counts.unreadReports) {
		const n = counts.unreadReports;
		bits.push(`${n} worker report${n === 1 ? "" : "s"} unread`);
	}
	if (counts.unverified) bits.push(`${counts.unverified} done, unverified`);
	if (counts.needsFounder) {
		const n = counts.needsFounder;
		bits.push(`${n} need${n === 1 ? "s" : ""} the founder`);
	}
	return `hidden: ${bits.join(", ")}; run where.sh for details`;
}

function loadOwnedSlugs(): string[] {
	return loadOwnedRegs().map((r) => r.slug);
}

function ownsWorker(w: WorkerReg): boolean {
	const lead = w.lead;
	if (!lead) return false;
	if (leadTerminal) return lead.terminal === leadTerminal;
	if (!lead.cwd || !leadCwd) return false;
	return canonicalPath(lead.cwd) === canonicalPath(leadCwd);
}

function workerState(slug: string): string | undefined {
	return readJson<{ state?: string }>(join(stateDir(), "status", `${slug}.json`))?.state;
}

/** The /inbox cursor: line counts per slug; anything that is not a non-negative integer is dropped. */
export function validSeen(raw: unknown): Record<string, number> {
	const out: Record<string, number> = {};
	if (!isRecord(raw)) return out;
	for (const [slug, n] of Object.entries(raw)) {
		if (typeof n === "number" && Number.isInteger(n) && n >= 0) out[slug] = n;
	}
	return out;
}

function loadSeen(): Record<string, number> {
	const key = leadKey(leadTerminal);
	return validSeen(readJson<unknown>(join(stateDir(), "inbox-seen", `${key}.json`)));
}

export function flagsFromLines(
	lines: string[],
	firstIndex: number,
	seenCursor: number,
): { done: boolean; needs: boolean } {
	let done = false;
	let needs = false;
	for (let i = 0; i < lines.length; i++) {
		const index = firstIndex + i;
		if (index < seenCursor) continue;
		const line = lines[i].trim();
		if (!line) continue;
		try {
			const ev = JSON.parse(line) as RawInboxLine;
			const kind = ev.kind;
			if (!kind) continue;
			if (DONE_KINDS.has(kind)) done = true;
			if (NEEDS_KINDS.has(kind)) needs = true;
		} catch {
			// skip
		}
	}
	return { done, needs };
}

function countFileLines(path: string, size: number, mtimeMs: number): number {
	const key = `${path}\0${size}\0${mtimeMs}`;
	const cached = lineCountCache.get(key);
	if (cached !== undefined) return cached;
	let total = 0;
	const fd = openSync(path, "r");
	try {
		const buf = Buffer.alloc(LINE_COUNT_CHUNK);
		let pos = 0;
		while (pos < size) {
			const toRead = Math.min(buf.length, size - pos);
			const n = readSync(fd, buf, 0, toRead, pos);
			if (n <= 0) break;
			for (let i = 0; i < n; i++) {
				if (buf[i] === 10) total++;
			}
			pos += n;
		}
	} finally {
		closeSync(fd);
	}
	lineCountCache.set(key, total);
	return total;
}

export function inboxFlagsForFile(
	path: string,
	seen: Record<string, number>,
	slug: string,
): { done: boolean; needs: boolean } {
	try {
		if (!existsSync(path)) return { done: false, needs: false };
		const st = statSync(path);
		if (st.size <= MAX_INBOX_BYTES) {
			const lines = readFileSync(path, "utf-8").split("\n").filter((l) => l.trim());
			return flagsFromLines(lines, 0, seen[slug] ?? 0);
		}
		const total = countFileLines(path, st.size, st.mtimeMs);
		const fd = openSync(path, "r");
		const start = Math.max(0, st.size - TAIL_BYTES);
		const buf = Buffer.alloc(Math.min(TAIL_BYTES, st.size));
		readSync(fd, buf, 0, buf.length, start);
		closeSync(fd);
		let tailText = buf.toString("utf-8");
		if (start > 0) {
			const nl = tailText.indexOf("\n");
			if (nl >= 0) tailText = tailText.slice(nl + 1);
		}
		const tailLines = tailText.split("\n").filter((l) => l.trim());
		const firstIndex = total - tailLines.length;
		return flagsFromLines(tailLines, firstIndex, seen[slug] ?? 0);
	} catch {
		return { done: false, needs: false };
	}
}

function inboxFlags(slug: string, seen: Record<string, number>): { done: boolean; needs: boolean } {
	return inboxFlagsForFile(join(stateDir(), "inbox", `${slug}.jsonl`), seen, slug);
}

function loadLedgerDoc(cwd: string): LedgerDoc | undefined {
	const ledgerDir = process.env.LEDGER_DIR ?? join(process.env.HOME ?? "~", ".pi/agent/state/ledger");
	const project = resolveMainRepoProject(cwd, process.env);
	return readJsonBounded(join(ledgerDir, `${sanitizeLedgerProject(project)}.json`), MAX_INBOX_BYTES);
}

function plansDir(env: NodeJS.ProcessEnv = process.env): string {
	return env.LEAD_PLANS_DIR ?? join(env.HOME ?? "~", ".pi/agent/state/plans");
}

function reviewsDir(): string {
	return process.env.LEAD_REVIEWS_DIR ?? join(process.env.HOME ?? "~", ".pi/agent/state/reviews");
}

/** Verify state of one worker: `.running` while verify.sh runs, else the result against the done marker. */
export function readVerifyState(slug: string): VerifyState {
	const dir = join(stateDir(), "verify");
	return verifyStateOf(
		readJson<unknown>(join(dir, `${slug}.json`)),
		readJson<unknown>(join(stateDir(), "done", `${slug}.json`)),
		existsSync(join(dir, `${slug}.running`)),
	);
}

/** Valid plan files of this cwd's project (`S/plans/<project>/<plan>.json`); unreadable ones are skipped. */
export function readPlans(cwd: string, env: NodeJS.ProcessEnv = process.env): PlanDoc[] {
	const dir = join(plansDir(env), sanitizeLedgerProject(resolveMainRepoProject(cwd, env)));
	let names: string[];
	try {
		names = readdirSync(dir).filter((f) => f.endsWith(".json") && !f.startsWith("."));
	} catch {
		return [];
	}
	const plans: PlanDoc[] = [];
	for (const name of names.sort()) {
		const plan = readJson<unknown>(join(dir, name));
		if (isPlanDoc(plan)) plans.push(plan);
	}
	return plans;
}

/** mtime of the review verdict for a worker, in unix seconds; null when no verdict was written. */
function verdictMtime(slug: string): number | null {
	try {
		return Math.floor(statSync(join(reviewsDir(), slug, "verdict.md")).mtimeMs / 1000);
	} catch {
		return null;
	}
}

/** Digest plan lines: one per plan of this project that still has pending tasks. */
function planLines(cwd: string): string[] {
	const plans = readPlans(cwd);
	const verified = new Set<string>();
	for (const plan of plans) {
		for (const task of plan.tasks) if (readVerifyState(task.slug) === "verified") verified.add(task.slug);
	}
	const lines: string[] = [];
	for (const plan of plans) {
		const hint = planHint(plan, verified);
		if (hint) lines.push(hint.line);
	}
	return lines;
}

/** Stale done reports of the given workers: the reason for a self-check wake. */
function staleOf(
	workers: WakeWorker[],
	reminded: Readonly<Record<string, string>>,
	now: number,
	startedAt: number,
): StaleDone[] {
	const root = stateDir();
	return staleDone({
		workers: workers.map((w) => ({
			slug: w.slug,
			lastDone: w.lastDone ?? null,
			markerPresent: existsSync(join(root, "done", `${w.slug}.json`)),
			verdictMtime: verdictMtime(w.slug),
		})),
		reminded,
		now,
		startedAt,
		verifyState: readVerifyState,
	});
}

function gatherLeadCounts(): LeadInboxCounts {
	const slugs = loadOwnedSlugs();
	const seen = loadSeen();
	const doc = leadCwd ? loadLedgerDoc(leadCwd) : undefined;
	return aggregateLeadCounts({
		slugs,
		workerState,
		inboxFlags,
		seen,
		ledgerNeedYou: countOpenLedger(doc),
		ledgerRefs: openLedgerRefs(doc),
		verifyState: readVerifyState,
	});
}

function summarize(): string | undefined {
	const c = gatherLeadCounts();
	return formatFooterCounts({
		needYou: c.needsFounder,
		running: c.running,
		ready: c.unreadReports,
		unverified: c.unverified,
	});
}

function hiddenNoteForRun(): string | undefined {
	return buildHiddenNote(gatherLeadCounts());
}

// ---------------------------------------------------------------------------------------------
// Auto-wake engine (impure): reads inbox/state files, asks decideWake, delivers one hidden message.
// ---------------------------------------------------------------------------------------------

export function leadKey(id: string | undefined): string {
	return (id || "default").replace(/[^A-Za-z0-9_.-]/g, "_");
}

/**
 * Complete (newline-terminated) inbox lines with the absolute index of the first one; a partial last
 * line being written is left for the next poll. Blank lines count, like `wc -l` in status.sh.
 * Large files: tail only.
 */
export function readInboxLines(path: string): { lines: string[]; firstIndex: number; total: number } {
	try {
		if (!existsSync(path)) return { lines: [], firstIndex: 0, total: 0 };
		const st = statSync(path);
		if (st.size <= MAX_INBOX_BYTES) {
			const lines = readFileSync(path, "utf-8").split("\n");
			lines.pop(); // text after the last newline: partial or ""
			return { lines, firstIndex: 0, total: lines.length };
		}
		const total = countFileLines(path, st.size, st.mtimeMs);
		const fd = openSync(path, "r");
		const start = Math.max(0, st.size - TAIL_BYTES);
		const buf = Buffer.alloc(Math.min(TAIL_BYTES, st.size));
		try {
			readSync(fd, buf, 0, buf.length, start);
		} finally {
			closeSync(fd);
		}
		const parts = buf.toString("utf-8").split("\n");
		parts.pop();
		if (start > 0) parts.shift(); // first line is cut
		return { lines: parts, firstIndex: total - parts.length, total };
	} catch {
		return { lines: [], firstIndex: 0, total: 0 };
	}
}

type ParsedInbox = { size: number; mtimeMs: number; parsed: Array<AnyEvent | null>; firstIndex: number; total: number };
const parsedInboxCache = new Map<string, ParsedInbox>();

/** Parsed inbox lines, re-read only when the file's size or mtime changed. */
function parsedInbox(path: string): ParsedInbox {
	let size = -1;
	let mtimeMs = -1;
	try {
		const st = statSync(path);
		size = st.size;
		mtimeMs = st.mtimeMs;
	} catch {
		parsedInboxCache.delete(path);
		return { size, mtimeMs, parsed: [], firstIndex: 0, total: 0 };
	}
	const hit = parsedInboxCache.get(path);
	if (hit && hit.size === size && hit.mtimeMs === mtimeMs) return hit;
	const { lines, firstIndex, total } = readInboxLines(path);
	const entry = { size, mtimeMs, parsed: lines.map((l) => (l.trim() ? parseLine(l) : null)), firstIndex, total };
	parsedInboxCache.set(path, entry);
	return entry;
}

export type WakeWorld = {
	/** Unseen readable events of all given workers, oldest first. */
	events: AnyEvent[];
	workers: WakeWorker[];
	totals: Record<string, number>;
	/** Unseen line positions per slug (event null = unreadable line). */
	unseen: Record<string, Array<{ index: number; event: AnyEvent | null }>>;
	/** Earlier lead terminals of the given workers (adoption). */
	aliases: string[];
};

/** Latest worker-source report when it is a `done`, with whether the /inbox cursor passed it. */
export function lastDoneOf(parsed: Array<AnyEvent | null>, firstIndex: number, cursor: number): LastDone | null {
	for (let i = parsed.length - 1; i >= 0; i--) {
		const e = parsed[i];
		if (!e || isLegacy(e) || e.source !== "worker") continue;
		if (e.kind !== "done") return null;
		return { id: e.id, ts: e.ts, seen: firstIndex + i < cursor };
	}
	return null;
}

/** Unseen events of the given workers plus each worker's finished state from its whole history. */
export function readWakeWorld(
	root: string,
	regs: WorkerReg[],
	seen: Record<string, number>,
	isRunning: (slug: string) => boolean | undefined = () => undefined,
): WakeWorld {
	const events: AnyEvent[] = [];
	const workers: WakeWorker[] = [];
	const totals: Record<string, number> = {};
	const unseen: WakeWorld["unseen"] = {};
	const aliases = new Set<string>();
	for (const reg of regs) {
		for (const a of reg.adoptedFrom ?? []) if (typeof a === "string" && a) aliases.add(a);
		const { parsed, firstIndex, total } = parsedInbox(join(root, "inbox", `${reg.slug}.jsonl`));
		totals[reg.slug] = total;
		const cursor = seen[reg.slug] ?? 0;
		const history: AnyEvent[] = [];
		const mine: Array<{ index: number; event: AnyEvent | null }> = [];
		parsed.forEach((e, i) => {
			if (e) history.push(e);
			if (firstIndex + i >= cursor) {
				mine.push({ index: firstIndex + i, event: e });
				if (e) events.push(e);
			}
		});
		unseen[reg.slug] = mine;
		workers.push({
			slug: reg.slug,
			group: typeof reg.group === "string" && reg.group ? reg.group : null,
			next: reg.next === true,
			finished: isFinished(history),
			reported: reportedFinal(history),
			running: isRunning(reg.slug),
			lastDone: lastDoneOf(parsed, firstIndex, cursor),
		});
	}
	events.sort((a, b) => a.ts - b.ts);
	return { events, workers, totals, unseen, aliases: [...aliases] };
}

/**
 * New /inbox cursors after a wake: per slug, move past consecutive unseen lines that were shown,
 * are progress, or are unreadable; stop at the first line left out of the digest.
 */
export function cursorsAfterWake(world: WakeWorld, shown: readonly AnyEvent[]): Record<string, number> {
	const shownSet = new Set(shown);
	const out: Record<string, number> = {};
	for (const [slug, lines] of Object.entries(world.unseen)) {
		let cursor: number | null = null;
		for (const { index, event } of [...lines].sort((a, b) => a.index - b.index)) {
			if (event && event.kind !== "progress" && !shownSet.has(event)) break;
			cursor = index + 1;
		}
		if (cursor !== null) out[slug] = cursor;
	}
	return out;
}

type WakePersist = {
	enabled: boolean;
	wakeTimes: number[];
	lastWakeAt: number | null;
	capNotifiedAt: number | null;
	/** Events at or after this time may wake; kept across /reload so nothing landing meanwhile is lost. */
	startedAt: number | null;
	/** Stale done reports already reminded the lead of: slug → the done event id (re-wake once each). */
	reminded: Record<string, string>;
};

function wakePersistPath(key: string): string {
	return join(stateDir(), "lead-wake", `${key}.json`);
}

/** `{slug: eventId}` map of the persisted reminders; anything else is dropped. */
export function validReminded(raw: unknown): Record<string, string> {
	const out: Record<string, string> = {};
	if (!isRecord(raw)) return out;
	for (const [slug, id] of Object.entries(raw)) {
		if (typeof id === "string" && id) out[slug] = id;
	}
	return out;
}

function loadPersist(key: string): WakePersist {
	const raw = readJson<unknown>(wakePersistPath(key));
	const rec = isRecord(raw) ? raw : {};
	const num = (x: unknown): number | null => (typeof x === "number" && Number.isFinite(x) ? x : null);
	return {
		enabled: rec.enabled !== false,
		wakeTimes: Array.isArray(rec.wakeTimes) ? rec.wakeTimes.filter((t): t is number => typeof t === "number") : [],
		lastWakeAt: num(rec.lastWakeAt),
		capNotifiedAt: num(rec.capNotifiedAt),
		startedAt: num(rec.startedAt),
		reminded: validReminded(rec.reminded),
	};
}

/** Where wake-eligibility starts: /reload keeps the earlier start; a fresh start catches up 30 min (or since the last wake). */
export function wakeStartedAt(reason: string | undefined, persisted: number | null, lastWakeAt: number | null, now: number): number {
	if (reason === "reload" && persisted !== null) return persisted;
	return Math.max(lastWakeAt ?? 0, now - WAKE.catchUpSec);
}

/**
 * Real path of `path`, resolving only the part that exists: `resolve()` alone would leave a
 * symlinked ancestor unresolved when the tail is missing, unlike python's `os.path.realpath`.
 */
export function resolveExistingPrefix(path: string): string {
	const absolute = resolve(path);
	const missing: string[] = [];
	let head = absolute;
	for (;;) {
		try {
			return join(realpathSync(head), ...[...missing].reverse());
		} catch {
			const parent = dirname(head);
			if (parent === head) return absolute;
			missing.push(basename(head));
			head = parent;
		}
	}
}

/** The founder's real state root, from the passwd entry: tests fake HOME. */
function realStateRoot(): string {
	return resolveExistingPrefix(join(userInfo().homedir, ".pi", "agent", "state"));
}

/**
 * Refuse a state write into the real `~/.pi/agent/state` while a test run is active
 * (PI_LEAD_TEST=1), mirroring `lib/statepath.py` `guard_write`.
 */
export function assertTestSafe(path: string): void {
	if (process.env.PI_LEAD_TEST !== "1") return;
	const root = realStateRoot();
	const target = resolveExistingPrefix(path);
	if (target === root || target.startsWith(`${root}/`)) {
		throw new Error(
			`refuse: test run (PI_LEAD_TEST=1) tried to write the real state dir: ${path}; point WORKTREE_WATCHERS_DIR, LEDGER_DIR, LEAD_PLANS_DIR, LEAD_REVIEWS_DIR, LEAD_LESSONS_DIR at a temp dir`,
		);
	}
}

function writeJsonAtomic(path: string, data: unknown): void {
	assertTestSafe(path);
	mkdirSync(dirname(path), { recursive: true });
	const tmp = `${path}.${process.pid}.tmp`;
	writeFileSync(tmp, JSON.stringify(data));
	renameSync(tmp, path);
}

/** Max-merge into the /inbox cursor, re-read right before the atomic rename (status.sh uses flock; Node has none). */
function advanceSeen(key: string, updates: Record<string, number>): void {
	const path = join(stateDir(), "inbox-seen", `${key}.json`);
	const current = validSeen(readJson<unknown>(path));
	const merged: Record<string, number> = { ...current };
	for (const [slug, n] of Object.entries(updates)) merged[slug] = Math.max(n, current[slug] ?? 0);
	writeJsonAtomic(path, merged);
}

export type WakeDeps = {
	/** Unix seconds. */
	now: () => number;
	/** Deliver the hidden wake message (pi.sendMessage); may throw or return a promise. */
	send: (digest: string) => unknown;
	/** One founder alert line (remind notify). */
	notify: (text: string) => void;
};

type WakeCtx = Pick<ExtensionContext, "isIdle" | "hasPendingMessages"> & {
	ui?: { getEditorText?: () => string };
};

function isThenable(x: unknown): x is PromiseLike<unknown> {
	return isRecord(x) && typeof x.then === "function";
}

export function createWakeEngine(deps: WakeDeps) {
	let lead = "";
	let key = "default";
	let startedAt = 0;
	let ctx: WakeCtx | undefined;
	let persist: WakePersist = {
		enabled: true,
		wakeTimes: [],
		lastWakeAt: null,
		capNotifiedAt: null,
		startedAt: null,
		reminded: {},
	};
	let firstPendingAt: number | null = null;
	let founderActiveAt: number | null = null;
	let compactingSince: number | null = null;
	let lastEditorText: string | undefined;
	let capped = false;
	let ticking = false;
	let sendFailures = 0;
	let nextSendAt = 0;

	const envOff = (): boolean => process.env.LEAD_AUTOWAKE === "0";
	const save = (): void => {
		try {
			writeJsonAtomic(wakePersistPath(key), persist);
		} catch {
			// state dir unwritable: keep going in memory
		}
	};
	const editorText = (): string | undefined => {
		try {
			return ctx?.ui?.getEditorText?.();
		} catch {
			return undefined;
		}
	};
	const sendFailed = (now: number): void => {
		sendFailures++;
		const delay = Math.min(WAKE.backoffMaxSec, WAKE.backoffBaseSec * 2 ** (sendFailures - 1));
		nextSendAt = now + delay;
	};

	return {
		/** `reason` is session_start's event.reason ("startup" | "reload" | "new" | "resume" | "fork"). */
		start(terminal: string | undefined, context: WakeCtx, reason?: string): void {
			lead = terminal ?? "";
			key = leadKey(terminal);
			ctx = context;
			persist = loadPersist(key);
			startedAt = wakeStartedAt(reason, persist.startedAt, persist.lastWakeAt, deps.now());
			persist = { ...persist, startedAt };
			if (lead) save();
			firstPendingAt = null;
			founderActiveAt = null;
			compactingSince = null;
			capped = false;
			sendFailures = 0;
			nextSendAt = 0;
			lastEditorText = editorText();
		},
		stop(): void {
			ctx = undefined;
			lead = "";
		},
		startedAt(): number {
			return startedAt;
		},
		founderInput(): void {
			founderActiveAt = deps.now();
		},
		setCompacting(on: boolean): void {
			compactingSince = on ? deps.now() : null;
		},
		isCompacting(): boolean {
			if (compactingSince !== null && deps.now() - compactingSince > WAKE.compactingMaxSec) compactingSince = null;
			return compactingSince !== null;
		},
		enabled(): boolean {
			return persist.enabled && !envOff();
		},
		setEnabled(on: boolean): void {
			persist = { ...persist, enabled: on };
			firstPendingAt = null;
			save();
		},
		footerSuffix(): string | undefined {
			if (!lead) return undefined;
			if (!persist.enabled || envOff()) return "autowake off";
			if (capped) return "wake cap hit";
			return undefined;
		},
		tick(
			regs: WorkerReg[],
			seen: Record<string, number>,
			isRunning?: (slug: string) => boolean | undefined,
		): WakeDecision | undefined {
			if (!lead || !ctx || ticking) return undefined;
			ticking = true;
			try {
				const now = deps.now();
				const text = editorText();
				if (text !== lastEditorText) {
					lastEditorText = text;
					founderActiveAt = now;
				}
				if (compactingSince !== null && now - compactingSince > WAKE.compactingMaxSec) compactingSince = null;
				const world = readWakeWorld(stateDir(), regs, seen, isRunning);
				// Reminders only mean something for workers that are still registered.
				const liveSlugs = new Set(regs.map((reg) => reg.slug));
				const keptReminded: Record<string, string> = {};
				let pruned = false;
				for (const [slug, id] of Object.entries(persist.reminded)) {
					if (liveSlugs.has(slug)) keptReminded[slug] = id;
					else pruned = true;
				}
				if (pruned) {
					persist = { ...persist, reminded: keptReminded };
					save();
				}
				const prevFirst = firstPendingAt;
				const decision = decideWake(
					world.events,
					world.workers,
					{
						lead,
						startedAt,
						enabled: persist.enabled && !envOff(),
						firstPendingAt,
						lastWakeAt: persist.lastWakeAt,
						wakeTimes: persist.wakeTimes,
						idle: ctx.isIdle(),
						pendingMessages: ctx.hasPendingMessages(),
						founderActiveAt,
						compacting: compactingSince !== null,
						aliases: world.aliases,
					},
					now,
					{
						verifyState: readVerifyState,
						planHints: () => (leadCwd ? planLines(leadCwd) : []),
						stale: staleOf(world.workers, persist.reminded, now, startedAt),
					},
				);
				firstPendingAt = decision.firstPendingAt;
				capped = decision.capHit;
				if (decision.capHit && (persist.capNotifiedAt === null || now - persist.capNotifiedAt >= 3600)) {
					persist = { ...persist, capNotifiedAt: now };
					save();
					deps.notify("lead wake cap hit");
				}
				if (!decision.wake) return decision;
				if (now < nextSendAt) {
					firstPendingAt = prevFirst ?? now;
					return { ...decision, wake: false, reason: "backoff", firstPendingAt };
				}
				const cursors = cursorsAfterWake(world, decision.shown);
				// Only a delivered wake advances the cursor, records the stale reports it showed and counts
				// against the hourly cap; a failed delivery retries the same events after the backoff.
				const commit = (): void => {
					const reminded: Record<string, string> = { ...persist.reminded };
					for (const stale of decision.stale) reminded[stale.slug] = stale.eventId;
					persist = {
						...persist,
						lastWakeAt: now,
						wakeTimes: [...persist.wakeTimes.filter((t) => now - t < 3600), now],
						reminded,
					};
					save();
					try {
						advanceSeen(key, cursors);
					} catch {
						// cursor write failed; the next wake repeats these events at worst
					}
				};
				let result: unknown;
				try {
					result = deps.send(decision.digest);
				} catch {
					sendFailed(now);
					firstPendingAt = prevFirst ?? now;
					return { ...decision, wake: false, reason: "backoff", firstPendingAt };
				}
				sendFailures = 0;
				nextSendAt = 0;
				if (isThenable(result)) {
					// Async delivery: commit only once Pi accepted it; on failure back off and retry.
					result.then(commit, () => sendFailed(deps.now()));
				} else {
					commit();
				}
				return decision;
			} finally {
				ticking = false;
			}
		},
	};
}

function notifyFounder(text: string): void {
	const cmd = (process.env.LEAD_NOTIFY_CMD ?? "remind notify").split(/\s+/).filter(Boolean);
	const [bin, ...args] = cmd;
	if (!bin) return;
	try {
		execFile(bin, [...args, text], { timeout: 20_000 }, () => undefined);
	} catch {
		// notifier missing: footer still shows the cap
	}
}

export function leadScriptsDir(): string {
	if (process.env.LEAD_SCRIPTS_DIR) return process.env.LEAD_SCRIPTS_DIR;
	try {
		const here = dirname(fileURLToPath(import.meta.url));
		const sibling = resolve(here, "../skills/lead/scripts");
		if (existsSync(join(sibling, "status.sh"))) return sibling;
	} catch {
		// not a file URL (bundled): fall back to the installed location
	}
	return join(process.env.HOME ?? "~", ".pi/agent/skills/lead/scripts");
}

/** After a lead restart (new HC_TERMINAL_ID) take over this cwd's workers whose old lead chat is gone. */
function adoptWorkers(cwd: string, terminal: string): Promise<string> {
	return new Promise((done) => {
		try {
			execFile(
				"bash",
				[join(leadScriptsDir(), "status.sh"), "--adopt"],
				{ cwd, timeout: 30_000, env: { ...process.env, HC_TERMINAL_ID: terminal } },
				(_err, stdout) => done(typeof stdout === "string" ? stdout : ""),
			);
		} catch {
			done("");
		}
	});
}

let engine: ReturnType<typeof createWakeEngine> | undefined;
let adoption: Promise<string> = Promise.resolve("");

/** Test hook: the engine of the most recently installed extension instance. */
export function currentWakeEngine(): ReturnType<typeof createWakeEngine> | undefined {
	return engine;
}

/** Test hook: the adoption run started by the last session_start (stdout of status.sh --adopt). */
export function pendingAdoption(): Promise<string> {
	return adoption;
}

function loadOwnedRegs(): WorkerReg[] {
	try {
		const root = stateDir();
		if (!existsSync(root)) return [];
		const regs: WorkerReg[] = [];
		for (const f of readdirSync(root)) {
			if (f.startsWith(".") || !f.endsWith(".json")) continue;
			const reg = readJson<WorkerReg>(join(root, f));
			if (!reg?.slug || !RE.slug.test(reg.slug) || !ownsWorker(reg)) continue;
			regs.push(reg);
		}
		return regs;
	} catch {
		return [];
	}
}

function refresh(): void {
	const counts = summarize();
	const suffix = engine?.footerSuffix();
	const text = [counts, suffix].filter(Boolean).join(" · ") || undefined;
	if (text === lastText) return;
	lastText = text;
	ui?.setStatus(STATUS_KEY, text);
}

function wakeTick(): void {
	try {
		if (!engine || !leadTerminal) return;
		engine.tick(loadOwnedRegs(), loadSeen(), (slug) => {
			const state = workerState(slug);
			return state === undefined ? undefined : state === "working";
		});
	} catch {
		// never break the session over a wake attempt
	}
}

export default function (pi: ExtensionAPI) {
	const local = createWakeEngine({
		now: () => Date.now() / 1000,
		send: (digest) =>
			pi.sendMessage(
				{ customType: "lead-wake", content: digest, display: false },
				{ deliverAs: "followUp", triggerTurn: true },
			),
		notify: notifyFounder,
	});
	engine = local;
	let contextArmed = true;
	let contextCtx: ExtensionContext | undefined;

	function checkContextGuard(): void {
		if (!contextCtx || !leadTerminal || local.isCompacting()) return;
		let tokens: number | null | undefined;
		try {
			tokens = contextCtx.getContextUsage?.()?.tokens;
		} catch {
			return;
		}
		const threshold = contextWarnThreshold();
		const decision = decideContextWarn(tokens, contextArmed, threshold);
		contextArmed = decision.armed;
		if (!decision.warn || typeof tokens !== "number") return;
		try {
			pi.sendMessage(
				{ customType: "lead-context-guard", content: contextWarnMessage(tokens, threshold), display: false },
				{ deliverAs: "followUp", triggerTurn: true },
			);
		} catch {
			contextArmed = true;
		}
	}

	pi.on("session_start", (event, ctx) => {
		leadTerminal = process.env.HC_TERMINAL_ID;
		leadCwd = ctx.cwd;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
		if (ctx.mode !== "tui") return;
		ui = ctx.ui;
		lastText = undefined;
		if (leadTerminal) {
			contextCtx = ctx;
			contextArmed = true;
			local.start(leadTerminal, ctx, event?.reason);
			const terminal = leadTerminal;
			adoption = adoptWorkers(ctx.cwd, terminal).then((out) => {
				if (out.includes("adopted:")) {
					refresh();
					wakeTick();
				}
				return out;
			});
		}
		refresh();
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = setInterval(() => {
			refresh();
			wakeTick();
			checkContextGuard();
		}, POLL_MS);
		(pollTimer as unknown as { unref?: () => void }).unref?.();
	});

	pi.on("input", (event) => {
		if (event.source !== "extension") local.founderInput();
		return undefined;
	});

	pi.on("agent_settled", () => {
		wakeTick();
		checkContextGuard();
	});

	// Never wake into a compaction; deliver right after it ends.
	pi.on("session_before_compact", () => {
		local.setCompacting(true);
		return undefined;
	});
	pi.on("session_compact", () => {
		local.setCompacting(false);
		wakeTick();
		checkContextGuard();
	});
	pi.on("session_compact_failed", () => {
		local.setCompacting(false);
		wakeTick();
	});

	pi.registerCommand("autowake", {
		description: "Lead auto-wake on worker events: /autowake on|off (no argument: show state)",
		handler: async (args, ctx) => {
			const arg = args.trim().toLowerCase();
			if (arg === "on" || arg === "off") local.setEnabled(arg === "on");
			else if (arg) {
				ctx.ui.notify("usage: /autowake on|off", "warning");
				return;
			}
			const envNote = process.env.LEAD_AUTOWAKE === "0" ? " (forced off by LEAD_AUTOWAKE=0)" : "";
			ctx.ui.notify(`autowake ${local.enabled() ? "on" : "off"}${envNote}`, "info");
			refresh();
		},
	});

	pi.on("before_agent_start", async (event) => {
		try {
			if (event.messageType !== "user") return undefined;
			const content = hiddenNoteForRun();
			if (!content) return undefined;
			const now = Date.now();
			if (
				content === lastHiddenNoteText &&
				now - lastHiddenNoteAt < HIDDEN_NOTE_COOLDOWN_MS
			) {
				return undefined;
			}
			lastHiddenNoteText = content;
			lastHiddenNoteAt = now;
			return {
				message: {
					customType: "lead-inbox-note",
					content,
					display: false,
				},
			};
		} catch {
			return undefined;
		}
	});

	pi.on("session_shutdown", () => {
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = undefined;
		local.stop();
		contextCtx = undefined;
		contextArmed = true;
		ui?.setStatus(STATUS_KEY, undefined);
		ui = undefined;
		leadTerminal = undefined;
		leadCwd = undefined;
		lastText = undefined;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
	});
}
