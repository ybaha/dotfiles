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
import { basename, dirname, join, resolve } from "node:path";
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
};
type RawInboxLine = { kind?: string };
export type LedgerDoc = { items?: Array<{ kind?: string; status?: string; ref?: string }> };

// ---------------------------------------------------------------------------------------------
// Inbox event v1. Mirrors skills/lead/schemas/inbox-event.v1.json and scripts/events.py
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
} as const;

export type WakeWorker = {
	slug: string;
	group: string | null;
	next: boolean;
	finished: boolean;
	/** The worker itself last reported done/failed (a later exit is not news). */
	reported?: boolean;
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
};
export type WakeReason =
	| "disabled"
	| "nothing"
	| "coalescing"
	| "cap"
	| "min-gap"
	| "busy"
	| "founder-active"
	| "wake";
export type WakeDecision = {
	wake: boolean;
	reason: WakeReason;
	digest: string;
	worthy: InboxEvent[];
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

/** Events of this lead's chat that may wake it: v1, addressed to this lead, newer than extension start. */
export function relevantEvents(events: AnyEvent[], state: Pick<WakeState, "lead" | "startedAt">): InboxEvent[] {
	const out: InboxEvent[] = [];
	for (const e of events) {
		if (isLegacy(e)) continue;
		if (!state.lead || e.lead !== state.lead) continue;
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

function clip(text: string, max: number): string {
	return text.length <= max ? text : `${text.slice(0, Math.max(0, max - 1))}…`;
}

/** Plain digest of every unseen event except progress (older and legacy lines included, marked "earlier"). */
export function buildDigest(events: AnyEvent[], workers: WakeWorker[]): string {
	const finished: string[] = [];
	const needs: string[] = [];
	const problems: string[] = [];
	for (const e of events) {
		const old = isLegacy(e) ? " (earlier)" : "";
		if (e.kind === "done") {
			const git = isLegacy(e) || e.ahead === null ? "" : ` (${e.ahead} ahead, ${e.dirty ?? "?"} dirty)`;
			finished.push(`- ${e.slug}: ${e.summary}${git}${old}`);
		} else if (e.kind === "need" && !isLegacy(e)) {
			const opts = e.options.length ? `; options: ${e.options.join(" | ")}` : "";
			const who = e.only_you ? " [only the founder can answer]" : "";
			needs.push(`- ${e.slug}: ${e.question ?? e.summary} rec: ${e.rec ?? "-"}${opts}${who}`);
		} else if (e.kind !== "progress") {
			const by = !isLegacy(e) && e.source === "watcher" ? " (watcher)" : "";
			problems.push(`- ${e.slug} ${e.kind}${by}: ${e.summary}${old}`);
		}
	}
	const running = workers.filter((w) => !w.finished).map((w) => w.slug);
	const tail = `Still running: ${running.length}${running.length ? ` (${running.slice(0, 6).join(", ")})` : ""}.\n${CLOSING_INSTRUCTION}`;
	const head = "[lead auto-wake] Worker events since you last looked:";
	const sections: string[] = [];
	if (finished.length) sections.push(["Finished:", ...finished].join("\n"));
	if (needs.length) sections.push(["Questions (status.sh --inbox for detail):", ...needs].join("\n"));
	if (problems.length) sections.push(["Problems / quiet:", ...problems].join("\n"));
	const budget = WAKE.digestMax - head.length - tail.length - 2;
	const body = clip(sections.join("\n"), Math.max(0, budget - 1));
	return `${head}\n${body}\n${tail}`.slice(0, WAKE.digestMax);
}

/** Pure wake decision for one tick; `now` in unix seconds. */
export function decideWake(
	events: AnyEvent[],
	workers: WakeWorker[],
	state: WakeState,
	now: number,
): WakeDecision {
	const none = (reason: WakeReason, firstPendingAt: number | null, worthy: InboxEvent[] = [], capHit = false): WakeDecision => ({
		wake: false,
		reason,
		digest: "",
		worthy,
		firstPendingAt,
		capHit,
	});
	if (!state.enabled) return none("disabled", null);
	const batch = relevantEvents(events, state);
	const worthy = batch.filter((e) => isWakeWorthy(e, workers, batch));
	if (!worthy.length) return none("nothing", null);
	const first = state.firstPendingAt ?? now;
	const urgent = worthy.some(isUrgent);
	const windowSec = urgent ? WAKE.urgentCoalesceSec : WAKE.coalesceSec;
	if (now - first < windowSec) return none("coalescing", first, worthy);
	const recent = state.wakeTimes.filter((t) => now - t < 3600);
	if (recent.length >= WAKE.maxPerHour) return none("cap", first, worthy, true);
	if (!urgent && state.lastWakeAt !== null && now - state.lastWakeAt < WAKE.minGapSec) {
		return none("min-gap", first, worthy);
	}
	if (!state.idle || state.pendingMessages) return none("busy", first, worthy);
	if (state.founderActiveAt !== null && now - state.founderActiveAt < WAKE.founderQuietSec) {
		return none("founder-active", first, worthy);
	}
	// Every unseen line is shown (the seen cursor then moves past all of them), progress excepted.
	const shown = events.filter((e) => e.kind !== "progress");
	return { wake: true, reason: "wake", digest: buildDigest(shown, workers), worthy, firstPendingAt: null, capHit: false };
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

export function formatFooterCounts(counts: { needYou: number; running: number; ready: number }): string | undefined {
	const parts: string[] = [];
	if (counts.needYou) parts.push(`${counts.needYou} need you`);
	if (counts.running) parts.push(`${counts.running} running`);
	if (counts.ready) parts.push(`${counts.ready} ready`);
	return parts.length ? parts.join(" · ") : undefined;
}

export type LeadInboxCounts = {
	needsFounder: number;
	running: number;
	unreadReports: number;
};

export function aggregateLeadCounts(input: {
	slugs: string[];
	workerState: (slug: string) => string | undefined;
	inboxFlags: (slug: string, seen: Record<string, number>) => { done: boolean; needs: boolean };
	seen: Record<string, number>;
	ledgerNeedYou: number;
	/** Slugs that already have an open ledger need/only-you item (report.sh need adds one); not counted twice. */
	ledgerRefs?: ReadonlySet<string>;
}): LeadInboxCounts {
	let running = 0;
	let unreadReports = 0;
	let inboxNeeds = 0;
	for (const slug of input.slugs) {
		if (input.workerState(slug) === "working") running++;
		const flags = input.inboxFlags(slug, input.seen);
		if (flags.done) unreadReports++;
		if (flags.needs && !input.ledgerRefs?.has(slug)) inboxNeeds++;
	}
	return {
		needsFounder: inboxNeeds + input.ledgerNeedYou,
		running,
		unreadReports,
	};
}

export function summarizeCounts(input: {
	slugs: string[];
	workerState: (slug: string) => string | undefined;
	inboxFlags: (slug: string, seen: Record<string, number>) => { done: boolean; needs: boolean };
	seen: Record<string, number>;
	ledgerNeedYou: number;
}): string | undefined {
	const c = aggregateLeadCounts(input);
	return formatFooterCounts({ needYou: c.needsFounder, running: c.running, ready: c.unreadReports });
}

export function buildHiddenNote(counts: LeadInboxCounts): string | undefined {
	if (!counts.unreadReports && !counts.needsFounder) return undefined;
	const bits: string[] = [];
	if (counts.unreadReports) {
		const n = counts.unreadReports;
		bits.push(`${n} worker report${n === 1 ? "" : "s"} unread`);
	}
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

function loadSeen(): Record<string, number> {
	const key = leadKey(leadTerminal);
	return readJson<Record<string, number>>(join(stateDir(), "inbox-seen", `${key}.json`)) ?? {};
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
	});
}

function summarize(): string | undefined {
	const c = gatherLeadCounts();
	return formatFooterCounts({ needYou: c.needsFounder, running: c.running, ready: c.unreadReports });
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

/** Non-empty inbox lines with the absolute index of the first one (large files: tail only). */
export function readInboxLines(path: string): { lines: string[]; firstIndex: number; total: number } {
	try {
		if (!existsSync(path)) return { lines: [], firstIndex: 0, total: 0 };
		const st = statSync(path);
		if (st.size <= MAX_INBOX_BYTES) {
			const lines = readFileSync(path, "utf-8").split("\n").filter((l) => l.trim());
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
		let text = buf.toString("utf-8");
		if (start > 0) {
			const nl = text.indexOf("\n");
			if (nl >= 0) text = text.slice(nl + 1);
		}
		const lines = text.split("\n").filter((l) => l.trim());
		return { lines, firstIndex: total - lines.length, total };
	} catch {
		return { lines: [], firstIndex: 0, total: 0 };
	}
}

export type WakeWorld = { events: AnyEvent[]; workers: WakeWorker[]; totals: Record<string, number> };

/** Unseen events of the given workers plus each worker's finished state from its whole history. */
export function readWakeWorld(root: string, regs: WorkerReg[], seen: Record<string, number>): WakeWorld {
	const events: AnyEvent[] = [];
	const workers: WakeWorker[] = [];
	const totals: Record<string, number> = {};
	for (const reg of regs) {
		const { lines, firstIndex, total } = readInboxLines(join(root, "inbox", `${reg.slug}.jsonl`));
		totals[reg.slug] = total;
		const cursor = seen[reg.slug] ?? 0;
		const history: AnyEvent[] = [];
		lines.forEach((line, i) => {
			const e = parseLine(line);
			if (!e) return;
			history.push(e);
			if (firstIndex + i >= cursor) events.push(e);
		});
		workers.push({
			slug: reg.slug,
			group: typeof reg.group === "string" && reg.group ? reg.group : null,
			next: reg.next === true,
			finished: isFinished(history),
			reported: reportedFinal(history),
		});
	}
	events.sort((a, b) => a.ts - b.ts);
	return { events, workers, totals };
}

type WakePersist = { enabled: boolean; wakeTimes: number[]; lastWakeAt: number | null; capNotifiedAt: number | null };

function wakePersistPath(key: string): string {
	return join(stateDir(), "lead-wake", `${key}.json`);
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
	};
}

function writeJsonAtomic(path: string, data: unknown): void {
	mkdirSync(dirname(path), { recursive: true });
	const tmp = `${path}.${process.pid}.tmp`;
	writeFileSync(tmp, JSON.stringify(data));
	renameSync(tmp, path);
}

/** Max-merge into the /inbox cursor, re-read right before the atomic rename (status.sh uses flock; Node has none). */
function advanceSeen(key: string, updates: Record<string, number>): void {
	const path = join(stateDir(), "inbox-seen", `${key}.json`);
	const current = readJson<Record<string, number>>(path) ?? {};
	const merged: Record<string, number> = { ...current };
	for (const [slug, n] of Object.entries(updates)) merged[slug] = Math.max(n, current[slug] ?? 0);
	writeJsonAtomic(path, merged);
}

export type WakeDeps = {
	/** Unix seconds. */
	now: () => number;
	/** Deliver the hidden wake message (pi.sendMessage). */
	send: (digest: string) => void;
	/** One founder alert line (remind notify). */
	notify: (text: string) => void;
};

type WakeCtx = Pick<ExtensionContext, "isIdle" | "hasPendingMessages"> & {
	ui?: { getEditorText?: () => string };
};

export function createWakeEngine(deps: WakeDeps) {
	let lead = "";
	let key = "default";
	let startedAt = 0;
	let ctx: WakeCtx | undefined;
	let persist: WakePersist = { enabled: true, wakeTimes: [], lastWakeAt: null, capNotifiedAt: null };
	let firstPendingAt: number | null = null;
	let founderActiveAt: number | null = null;
	let lastEditorText: string | undefined;
	let capped = false;
	let ticking = false;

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

	return {
		start(terminal: string | undefined, context: WakeCtx): void {
			lead = terminal ?? "";
			key = leadKey(terminal);
			startedAt = deps.now();
			ctx = context;
			persist = loadPersist(key);
			firstPendingAt = null;
			founderActiveAt = null;
			capped = false;
			lastEditorText = editorText();
		},
		stop(): void {
			ctx = undefined;
			lead = "";
		},
		founderInput(): void {
			founderActiveAt = deps.now();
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
		tick(regs: WorkerReg[], seen: Record<string, number>): WakeDecision | undefined {
			if (!lead || !ctx || ticking) return undefined;
			ticking = true;
			try {
				const now = deps.now();
				const text = editorText();
				if (text !== lastEditorText) {
					lastEditorText = text;
					founderActiveAt = now;
				}
				const world = readWakeWorld(stateDir(), regs, seen);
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
					},
					now,
				);
				firstPendingAt = decision.firstPendingAt;
				capped = decision.capHit;
				if (decision.capHit && (persist.capNotifiedAt === null || now - persist.capNotifiedAt >= 3600)) {
					persist = { ...persist, capNotifiedAt: now };
					save();
					deps.notify("lead wake cap hit");
				}
				if (!decision.wake) return decision;
				deps.send(decision.digest);
				persist = {
					...persist,
					lastWakeAt: now,
					wakeTimes: [...persist.wakeTimes.filter((t) => now - t < 3600), now],
				};
				save();
				// Every unseen line was in the digest (progress aside), so move each worker's cursor to its end.
				const delivered: Record<string, number> = {};
				for (const e of world.events) delivered[e.slug] = world.totals[e.slug] ?? 0;
				try {
					advanceSeen(key, delivered);
				} catch {
					// cursor write failed; the next wake repeats these events at worst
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

let engine: ReturnType<typeof createWakeEngine> | undefined;

/** Test hook: the engine of the most recently installed extension instance. */
export function currentWakeEngine(): ReturnType<typeof createWakeEngine> | undefined {
	return engine;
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
		engine.tick(loadOwnedRegs(), loadSeen());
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

	pi.on("session_start", (_event, ctx) => {
		leadTerminal = process.env.HC_TERMINAL_ID;
		leadCwd = ctx.cwd;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
		if (ctx.mode !== "tui") return;
		ui = ctx.ui;
		lastText = undefined;
		if (leadTerminal) local.start(leadTerminal, ctx);
		refresh();
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = setInterval(() => {
			refresh();
			wakeTick();
		}, POLL_MS);
		(pollTimer as unknown as { unref?: () => void }).unref?.();
	});

	pi.on("input", (event) => {
		if (event.source !== "extension") local.founderInput();
		return undefined;
	});

	pi.on("agent_settled", () => {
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
		ui?.setStatus(STATUS_KEY, undefined);
		ui = undefined;
		leadTerminal = undefined;
		leadCwd = undefined;
		lastText = undefined;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
	});
}
