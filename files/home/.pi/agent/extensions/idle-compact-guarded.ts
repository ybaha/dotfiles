/**
 * Guarded replacement for npm:pi-idle-compact (same idea: compact once the provider's prompt cache
 * has died, so the next turn does not pay for a cold full-price conversation).
 *
 * Why a local copy: the package compacted sessions that were already compacted. Pi then raised
 * "Compaction failed: Already compacted" (red error, footer stuck on "Ctx calculating…"), and the
 * input hook treated that as a real failure and HELD the next message, which left workers and
 * leads looking stuck or errored. Guards added here:
 *
 *  1. Never compact when the newest context entry is already a compaction (no assistant turn since),
 *     or when the last compaction is younger than COOLDOWN_MS.
 *  2. Never compact a small context (< MIN_TOKENS); it is cheap to resend and not worth a summary call.
 *  3. One compaction at a time: the idle timer and the input hook share a single in-flight promise,
 *     so they cannot collide ("Another write batch or compaction is already active").
 *  4. "Nothing to compact", "Already compacted" and "already active" are harmless: the pending
 *     message is delivered, never held. Only a real failure holds the message, as before.
 *
 * Summaries still come from minimax-compaction.ts / cheap-compact.ts (session_before_compact hooks).
 * Remove "npm:pi-idle-compact" from settings.json packages when using this file, or both would run.
 */

import type { ExtensionAPI, ExtensionContext, SessionEntry } from "@earendil-works/pi-coding-agent";

type Model = NonNullable<ExtensionContext["model"]>;

export const MIN_TOKENS = 30_000;
export const COOLDOWN_MS = 10 * 60_000;
/** Same grace as the upstream package: covers a slow pi cache refresh. */
const REFRESH_GRACE_MS = 60_000;
/** Codex publishes no cache lifetime; this is a chosen idle time, as upstream. */
export const CODEX_IDLE_SECONDS = 60 * 60;

const BENIGN_ERROR = /nothing to compact|already compacted|already active|single write operations/i;

export function isBenignCompactionError(message: string | undefined): boolean {
	return typeof message === "string" && BENIGN_ERROR.test(message);
}

/** When the provider's prompt cache for `model` dies, or undefined (unknown / nothing used it since compaction). */
export function cacheDeadline(
	model: Model | undefined,
	branch: SessionEntry[],
	retention: string | undefined,
): number | undefined {
	const seconds =
		model?.promptCache?.[retention === "long" ? "long" : "short"] ??
		(model?.provider === "openai-codex" ? CODEX_IDLE_SECONDS : undefined);
	if (model === undefined || seconds === undefined) return undefined;
	let lastUse: number | undefined;
	for (const entry of branch) {
		if (entry.type === "compaction") {
			lastUse = undefined;
		} else if (
			entry.type === "message" &&
			entry.message.role === "assistant" &&
			entry.message.stopReason !== "error" &&
			entry.message.provider === model.provider &&
			entry.message.model === model.id
		) {
			lastUse = entry.message.timestamp;
		} else if (
			(entry as { type?: string }).type === "usage" &&
			(entry as { kind?: string }).kind === "cache_warm" &&
			(entry as { provider?: string }).provider === model.provider &&
			(entry as { model?: string }).model === model.id
		) {
			lastUse = Date.parse(entry.timestamp);
		}
	}
	return lastUse === undefined ? undefined : lastUse + seconds * 1000;
}

/** Why a compaction should be skipped right now, or undefined when it is fine to go ahead. */
export function skipReason(
	branch: SessionEntry[],
	usage: { tokens?: number | null } | undefined,
	now: number,
	opts: { minTokens?: number; cooldownMs?: number } = {},
): string | undefined {
	const minTokens = opts.minTokens ?? MIN_TOKENS;
	const cooldownMs = opts.cooldownMs ?? COOLDOWN_MS;
	let lastCompactionAt: number | undefined;
	let assistantSinceCompaction = false;
	for (const entry of branch) {
		if (entry.type === "compaction") {
			const t = Date.parse(entry.timestamp);
			lastCompactionAt = Number.isFinite(t) ? t : now;
			assistantSinceCompaction = false;
		} else if (entry.type === "message" && entry.message.role === "assistant") {
			assistantSinceCompaction = true;
		}
	}
	if (lastCompactionAt !== undefined && !assistantSinceCompaction) return "already compacted (no assistant turn since)";
	if (lastCompactionAt !== undefined && now - lastCompactionAt < cooldownMs) return "compacted recently";
	const tokens = usage?.tokens;
	if (typeof tokens === "number" && tokens < minTokens) return `context is small (${tokens} tokens)`;
	return undefined;
}

export default function (pi: ExtensionAPI) {
	let timer: ReturnType<typeof setTimeout> | undefined;
	let inflight: Promise<Error | undefined> | undefined;

	const deadline = (ctx: ExtensionContext) =>
		cacheDeadline(ctx.model, ctx.sessionManager.getBranch(), process.env.PI_CACHE_RETENTION);

	const skip = (ctx: ExtensionContext) =>
		skipReason(ctx.sessionManager.getBranch(), safeUsage(ctx), Date.now());

	function safeUsage(ctx: ExtensionContext): { tokens?: number | null } | undefined {
		try {
			return ctx.getContextUsage?.() ?? undefined;
		} catch {
			return undefined;
		}
	}

	/** Single-flight compaction shared by the timer and the input hook. */
	function compactOnce(ctx: ExtensionContext): Promise<Error | undefined> {
		if (inflight) return inflight;
		const run = new Promise<Error | undefined>((resolve) => {
			try {
				ctx.compact({ onComplete: () => resolve(undefined), onError: (e) => resolve(e) });
			} catch (e) {
				resolve(e instanceof Error ? e : new Error(String(e)));
			}
		});
		inflight = run.finally(() => {
			inflight = undefined;
		});
		return inflight;
	}

	function arm(ctx: ExtensionContext, onlyWhileAlive = false) {
		clearTimeout(timer);
		const at = deadline(ctx);
		if (!ctx.hasUI || at === undefined || (onlyWhileAlive && at <= Date.now())) return;
		timer = setTimeout(() => void onDeadline(ctx), Math.max(0, at + REFRESH_GRACE_MS - Date.now()));
	}

	async function onDeadline(ctx: ExtensionContext) {
		const at = deadline(ctx);
		if (at === undefined) return;
		if (Date.now() < at) return arm(ctx);
		if (!ctx.isIdle() || ctx.hasPendingMessages()) return; // agent_settled re-arms
		if (skip(ctx)) return; // nothing worth compacting; stay quiet, no error
		const error = await compactOnce(ctx);
		if (error && !isBenignCompactionError(error.message) && ctx.hasUI) {
			ctx.ui.notify(`Idle compaction failed: ${error.message}`, "warning");
		}
	}

	pi.on("session_start", (_event, ctx) => arm(ctx, true));
	pi.on("model_select", (_event, ctx) => arm(ctx, true));
	pi.on("agent_settled", (_event, ctx) => arm(ctx));
	pi.on("session_shutdown", () => clearTimeout(timer));

	// A message sent after the cache died compacts first, unless that would be pointless.
	// Only a real failure holds the message; harmless outcomes always deliver it.
	pi.on("input", async (event, ctx) => {
		if (event.source === "extension") return { action: "continue" };
		if (inflight) {
			// Another compaction is running: wait for it instead of starting a second one.
			const waited = await inflight;
			if (waited === undefined || isBenignCompactionError(waited.message)) return { action: "continue" };
		}
		const at = deadline(ctx);
		if (!ctx.isIdle() || at === undefined || Date.now() < at || skip(ctx)) return { action: "continue" };
		const error = await compactOnce(ctx);
		if (error === undefined || isBenignCompactionError(error.message)) return { action: "continue" };
		const images = event.images?.length ? ` Attach your ${event.images.length} image(s) again: they can't be put back.` : "";
		const notice = `Message not sent, because compacting first failed: ${error.message}. Press Enter to try again, or run /compact.${images}`;
		if (ctx.hasUI) {
			ctx.ui.notify(notice, "error");
			ctx.ui.setEditorText(event.text);
		} else {
			console.error(notice);
			process.exitCode = 1;
		}
		return { action: "handled" };
	});
}
