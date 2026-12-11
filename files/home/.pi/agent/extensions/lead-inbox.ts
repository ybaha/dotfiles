/** Lead session footer: N need you · N running · N ready */

import { closeSync, existsSync, openSync, readFileSync, readdirSync, readSync, realpathSync, statSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";

const STATUS_KEY = "lead-inbox";
const POLL_MS = 3000;
export const MAX_INBOX_BYTES = 1024 * 1024;
const TAIL_BYTES = 256 * 1024;
const DONE_KINDS = new Set(["done", "idle"]);
const NEEDS_KINDS = new Set(["blocked", "error", "exited", "stall"]);
const LINE_COUNT_CHUNK = 64 * 1024;
const lineCountCache = new Map<string, number>();

export type WorkerReg = { slug: string; lead?: { terminal?: string; cwd?: string } };
export type InboxEvent = { kind?: string };
export type LedgerDoc = { items?: Array<{ kind?: string; status?: string }> };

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
}): LeadInboxCounts {
	let running = 0;
	let unreadReports = 0;
	let inboxNeeds = 0;
	for (const slug of input.slugs) {
		if (input.workerState(slug) === "working") running++;
		const flags = input.inboxFlags(slug, input.seen);
		if (flags.done) unreadReports++;
		if (flags.needs) inboxNeeds++;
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
	try {
		const root = stateDir();
		if (!existsSync(root)) return [];
		const slugs: string[] = [];
		for (const f of readdirSync(root)) {
			if (f.startsWith(".") || !f.endsWith(".json")) continue;
			const reg = readJson<WorkerReg>(join(root, f));
			if (!reg?.slug || !ownsWorker(reg)) continue;
			slugs.push(reg.slug);
		}
		return slugs;
	} catch {
		return [];
	}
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
	const key = leadTerminal ?? "default";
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
			const ev = JSON.parse(line) as InboxEvent;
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

function loadLedgerNeedYou(cwd: string): number {
	const ledgerDir = process.env.LEDGER_DIR ?? join(process.env.HOME ?? "~", ".pi/agent/state/ledger");
	const project = resolveMainRepoProject(cwd, process.env);
	const path = join(ledgerDir, `${sanitizeLedgerProject(project)}.json`);
	return countOpenLedger(readJsonBounded(path, MAX_INBOX_BYTES));
}

function gatherLeadCounts(): LeadInboxCounts {
	const slugs = loadOwnedSlugs();
	const seen = loadSeen();
	const ledgerNeedYou = leadCwd ? loadLedgerNeedYou(leadCwd) : 0;
	return aggregateLeadCounts({
		slugs,
		workerState,
		inboxFlags,
		seen,
		ledgerNeedYou,
	});
}

function summarize(): string | undefined {
	const c = gatherLeadCounts();
	return formatFooterCounts({ needYou: c.needsFounder, running: c.running, ready: c.unreadReports });
}

function hiddenNoteForRun(): string | undefined {
	return buildHiddenNote(gatherLeadCounts());
}

function refresh(): void {
	const text = summarize();
	if (text === lastText) return;
	lastText = text;
	ui?.setStatus(STATUS_KEY, text);
}

export default function (pi: import("@earendil-works/pi-coding-agent").ExtensionAPI) {
	pi.on("session_start", (_event, ctx) => {
		leadTerminal = process.env.HC_TERMINAL_ID;
		leadCwd = ctx.cwd;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
		if (ctx.mode !== "tui") return;
		ui = ctx.ui;
		lastText = undefined;
		refresh();
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = setInterval(refresh, POLL_MS);
		(pollTimer as unknown as { unref?: () => void }).unref?.();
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
		ui?.setStatus(STATUS_KEY, undefined);
		ui = undefined;
		leadTerminal = undefined;
		leadCwd = undefined;
		lastText = undefined;
		lastHiddenNoteText = undefined;
		lastHiddenNoteAt = 0;
	});
}
