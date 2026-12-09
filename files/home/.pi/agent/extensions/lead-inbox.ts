/** Lead session footer: N working · N done · N needs you */

import { closeSync, existsSync, openSync, readFileSync, readdirSync, readSync, realpathSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

const STATUS_KEY = "lead-inbox";
const POLL_MS = 3000;
const MAX_INBOX_BYTES = 1024 * 1024;
const TAIL_BYTES = 256 * 1024;
const DONE_KINDS = new Set(["done", "idle"]);
const NEEDS_KINDS = new Set(["blocked", "error", "exited", "stall"]);

type WorkerReg = { slug: string; lead?: { terminal?: string; cwd?: string } };
type InboxEvent = { kind?: string };

const STATE =
	process.env.WORKTREE_WATCHERS_DIR ?? join(process.env.HOME ?? "~", ".pi/agent/state/worktree-watchers");

let ui: { setStatus(key: string, text: string | undefined): void } | undefined;
let pollTimer: ReturnType<typeof setInterval> | undefined;
let leadTerminal: string | undefined;
let leadCwd: string | undefined;
let lastText: string | undefined;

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

function loadOwnedSlugs(): string[] {
	try {
		if (!existsSync(STATE)) return [];
		const slugs: string[] = [];
		for (const f of readdirSync(STATE)) {
			if (f.startsWith(".") || !f.endsWith(".json")) continue;
			const reg = readJson<WorkerReg>(join(STATE, f));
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
	return readJson<{ state?: string }>(join(STATE, "status", `${slug}.json`))?.state;
}

function loadSeen(): Record<string, number> {
	const key = leadTerminal ?? "default";
	return readJson<Record<string, number>>(join(STATE, "inbox-seen", `${key}.json`)) ?? {};
}

function readInboxText(path: string): { text: string; tailOnly: boolean } | undefined {
	try {
		if (!existsSync(path)) return undefined;
		const size = statSync(path).size;
		if (size <= MAX_INBOX_BYTES) {
			return { text: readFileSync(path, "utf-8"), tailOnly: false };
		}
		const fd = openSync(path, "r");
		const start = Math.max(0, size - TAIL_BYTES);
		const buf = Buffer.alloc(Math.min(TAIL_BYTES, size));
		readSync(fd, buf, 0, buf.length, start);
		closeSync(fd);
		return { text: buf.toString("utf-8"), tailOnly: true };
	} catch {
		return undefined;
	}
}

function inboxFlags(slug: string, seen: Record<string, number>): { done: boolean; needs: boolean } {
	const raw = readInboxText(join(STATE, "inbox", `${slug}.jsonl`));
	if (!raw) return { done: false, needs: false };
	const lines = raw.text.split("\n").filter((l) => l.trim());
	const slice = raw.tailOnly ? lines : lines.slice(seen[slug] ?? 0);
	let done = false;
	let needs = false;
	for (const line of slice) {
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

function summarize(): string | undefined {
	const slugs = loadOwnedSlugs();
	const seen = loadSeen();
	let working = 0;
	let done = 0;
	let needs = 0;
	for (const slug of slugs) {
		if (workerState(slug) === "working") working++;
		const flags = inboxFlags(slug, seen);
		if (flags.done) done++;
		if (flags.needs) needs++;
	}
	const parts: string[] = [];
	if (working) parts.push(`${working} working`);
	if (done) parts.push(`${done} done`);
	if (needs) parts.push(`${needs} needs you`);
	return parts.length ? parts.join(" · ") : undefined;
}

function refresh(): void {
	const text = summarize();
	if (text === lastText) return;
	lastText = text;
	ui?.setStatus(STATUS_KEY, text);
}

export default function (pi: import("@earendil-works/pi-coding-agent").ExtensionAPI) {
	pi.on("session_start", (_event, ctx) => {
		if (ctx.mode !== "tui") return;
		ui = ctx.ui;
		leadTerminal = process.env.HC_TERMINAL_ID;
		leadCwd = ctx.cwd;
		lastText = undefined;
		refresh();
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = setInterval(refresh, POLL_MS);
		(pollTimer as unknown as { unref?: () => void }).unref?.();
	});

	pi.on("session_shutdown", () => {
		if (pollTimer) clearInterval(pollTimer);
		pollTimer = undefined;
		ui?.setStatus(STATUS_KEY, undefined);
		ui = undefined;
		leadTerminal = undefined;
		leadCwd = undefined;
		lastText = undefined;
	});
}
